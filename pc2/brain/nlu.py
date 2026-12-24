"""一句话 → 意图 + 条件 + 指代。规则可读、可测，不生成任何事实。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import lexicon as L
from .dialect import to_mandarin
from .fuzzy import Corrector
from .text import CN, NUM, clean, count, money, number

# 意图规则在 rules.tsv，一行一种说法。先后顺序只影响同类冲突的取舍，见 Understanding.has
_INTENT = {k: re.compile(v) for k, v in L.RULES.items() if ":" not in k}
_SAFETY = ("emergency", "hazard", "bump", "stop")  # 事关安全的说法，纠错前后的文字都要看
_NUMERAL = re.compile(NUM)

_YES = re.compile(r"^(?:好|好的|好呀|好啊|好吧|可以|可以的|行|行吧|行啊|对|对的|对呀|是|是的|是啊|嗯|嗯嗯|恩|要|要的|要啊|确认|确定|没错|没问题|走|走吧|带路吧|带路|带我去|带我去吧|去吧|去|就这样|就这样吧|ok|okay|yes|当然|需要|麻烦你|麻烦了|那好|那行|好的好的|好好好|可以可以|好谢谢|好的谢谢|谢谢好的|请带路|出发|就去那|就它|就这个|下单吧|确认下单|好的没问题|要得|中|很好|挺好|没有问题)+(?:你|您|了|的|吧|啊|呀|谢谢|麻烦你|带路|带我去)*$")
# 句首或句尾一两个字没听清，剩下的明显是答应。只在机器人刚问过“要不要带路”时才当真，下单不认
_NOT = "不别莫没勿甭非先等停慢算再吗呢妈爸婆公娃宝他她下改回后还"
_SOFT = re.compile(rf"^(?!.*[你您]走)(?:[^{_NOT}]{{1,3}}(?:走吧|走啊|走起|走嘛|出发吧?|带路吧?|带我去吧?|去吧|可以|可以的|好的|要得)|(?:好的|可以|要得|走吧)[^{_NOT}嘛]{{1,2}})$")
_NO = re.compile(r"^(?:不要|不用|不了|算了|不需要|不是|不对|不想|先不|不必|不|不行|不好|否|no|不用了|不要了|不去|不去了|先不用|不买|没有|没有了|暂时不用|不用谢谢|谢谢不用|不确定|再说吧|不可以|不想要)+(?:了|吧|啊|谢谢|谢谢你)*$")
_DONTCARE = re.compile(r"都可以|都行|随便|无所谓|不限|不挑|没要求|没有要求|^.{0,6}(?:不清楚|不知道)(?:啊|呢|欸|哦)?$|看着办|你推荐|你定|没想好|预算不限|不在乎|都喜欢")
_NOBUDGET = re.compile(r"(?:预算|价格|钱|价位)(?:不限|无所谓|不是问题|没关系|都行|随便|没限制)|不差钱")

_NUMS = "一二三四五六七八九十"
_ORDINAL = re.compile(rf"第([{_NUMS}\d])(?:件|款|个|双|条|只|套|种|位)?|([12])号")
_LAST = re.compile(r"最后(?:一|那)?(?:件|款|个|双|条)?")
_CHEAP_REF = re.compile(r"最便宜的|便宜(?:一?点)?的?那(?:件|款|个|双|条)|(?:更|最)?便宜的(?:那|就|吧|$)|价格低的")
_DEAR_REF = re.compile(r"贵(?:一?点)?的?那(?:件|款|个|双|条)|(?:更|最)贵的")
_OTHER = re.compile(r"另(?:外)?(?:的)?(?:一|那)?(?:件|款|个|双|条|只)|旁边(?:那|的)(?:件|款|个|双|条|只)?|还有一(?:件|款|个|双|条)呢")
_THIS = re.compile(r"(?:这|那|刚才|刚刚|上面)(?:的)?(?:件|款|个|双|条|只|套|一件|一款|一双)|它|这(?:衣服|鞋|包|裙子|裤子|大衣|外套)")

_SIZE_LETTER = re.compile(r"(?<![a-z0-9])(xxl|2xl|xl|xs|s|m|l)(?=码|号|的|有|吗|$|[^a-z0-9])")
_SIZE_WORD = re.compile(r"(加加大|特大|加大|加小|特小|大|中|小|均|(?<!订)单)(?:码|号)")
_SIZE_NUM = re.compile(r"(3[3-9]|4[0-4]|三十[三四五六七八九]|四十[一二三四]?|(?<![一二三四五六七八九十百千万第])三[三四五六七八九](?=码|号|的|$))(?=码|号|的|吗|$)|(?<![\d])(155|160|165|170|175)(?=码|号|/)")
_SIZE_CN = {"加加大": "XXL", "特大": "XL", "加大": "XL", "大": "L", "中": "M", "小": "S", "加小": "XS", "特小": "XS", "均": "均码", "单": "均码"}
_SIZE_LABEL = re.compile(r"(?:穿|拿|要|买)(?:的)?(?:是|都是)?(一百[五六七]十?五?|1[5-7][05])(?=的|码|号|$)")  # “平时穿一百六的”
_FOOT = re.compile(rf"脚长?(?:大概|大约|差不多|是|有)*({NUM})(?:厘米|公分|cm|毫米|mm)?")
_WAIST = re.compile(r"裤子?(?:一般|平时|都|是|穿|的|要|我)*(2[5-9]|3[01]|二十[五六七八九]|三十一?)(?!\d|元|块|件|条|多|斤)(?:码|的|号|$)|(2[5-9]|3[01]|二十[五六七八九]|三十一?)码?的(?:牛仔)?裤")
_FOR = re.compile(r"(?:配|搭)(?:我)?(?:的|这件|那件|这条|那条)?([^的什么哪]{1,6})的(?=[^的]{1,6})")  # “配大衣的围巾”，要的是围巾
_SIZE_CLOTH = {"155": "S", "160": "M", "165": "L", "170": "XL", "175": "XXL"}
_BODY = re.compile(rf"(?:一米|1米|1\.)[{CN}\d|]+|(?:身高|个子)?1[4-9]\d(?:公分|厘米|cm|\|?\d{{2,3}}(?:斤|公斤|kg))?|{NUM}(?:公斤|千克|kg|斤)")
_QTY = re.compile(r"([一两二三四五六七八九十\d])(件|双|条|个|只|套|顶|对|副|枚|串)(?!码|号|月|人|小时|区|颜色|色|问题|地方)")

_JOIN = re.compile(r"[\s,，、；;。]+|(?<!暖)和(?!适|气)|(?<![高低平细粗坡])跟(?!鞋|脚|着|我|你)|与|还有|以及|再(?:要|加|来|拿|买)|加上|外加|另外|然后")
_UNIT = re.compile(r"(?<=[^\s,，、和跟与要买拿来加再就的有第这那])(?=[一两二三四五六七八九\d](?:件|条|双|个|只|套|顶|对|副)(?!码|吧|就))")

_SINGLE = {
    # 单字词的上下文限制，避免“包起来、面包、明白、天黑”误中
    "包": re.compile(r"(?<![面打红荷钱书承表背我帮])包(?!起|子(?!里)|邮|含|括|装|退|换|您|你|好|了|我)"),
    "鞋": re.compile(r"鞋"),
    "黑": re.compile(r"(?<![天抹显])黑(?!暗|夜|了)"),
    "白": re.compile(r"(?<![明告空表坦显])白(?!天|送|来|领|跑|搭)"),
    "黑的": re.compile(r"(?<![天抹显])黑的"),
    "白的": re.compile(r"(?<![明告空表坦显])白的"),
    "麻": re.compile(r"麻(?!烦|将|辣|木|利)"),
    "面试": re.compile(r"(?<![外里上下])面试"),  # “套在外面试”
    "灰": re.compile(r"(?<![石])灰(?!尘|心)"),
    "驼": re.compile(r"驼(?!背|鸟)"),
    "棕": re.compile(r"棕(?!榈)"),
    "红": re.compile(r"(?<![网口腮通])红(?!包|绿灯|薯)"),
    "红的": re.compile(r"(?<![网口腮])红的"),
    "粉": re.compile(r"(?<![奶面])粉(?!丝|底|饼)"),
    "绿": re.compile(r"绿(?!植|灯|化)"),
    "蓝": re.compile(r"蓝(?!牙)"),
    "黄": re.compile(r"黄(?!金|昏)"),
    "橘": re.compile(r"橘(?!子)"),
    "橙": re.compile(r"橙(?!汁|子)"),
    "紫": re.compile(r"紫"),
    "貂": re.compile(r"貂"),
    "银行": re.compile(r"银行(?!卡)"),
    "潮": re.compile(r"(?:很|比较|更)潮|潮的|潮流"),
    "酷": re.compile(r"(?:很|比较|更|要)酷|酷的|酷一点"),
    "饿": re.compile(r"饿"),
    "丢": re.compile(r"丢"),
}
_NEG = re.compile(r"(?:不要|不想要|不喜欢|不想看|不想买|不看|不买|不去|不能是|除了|别|不穿|不是|讨厌|排除)(?:太|是|那种|带|看|去)?$")


@dataclass
class Meaning:
    raw: str
    text: str
    dialect: int = 0
    fixes: list = field(default_factory=list)
    intents: list = field(default_factory=list)
    slots: dict = field(default_factory=dict)
    skus: list = field(default_factory=list)
    places: list = field(default_factory=list)
    topics: list = field(default_factory=list)
    ordinal: int | None = None  # 从 1 开始；-1 表示最后一款
    ref: str | None = None  # cheap / dear / this / other
    qty: int | None = None
    yes: bool = False
    soft: bool = False  # 没听全，但像是答应
    no: bool = False
    dontcare: bool = False
    english: bool = False
    hit: tuple | None = None  # 语义匹配的结果，规则已经听懂时不算
    about: str = ""  # 闲聊的编号，或没有资料的主题

    def has(self, *names) -> bool:
        return any(n in self.intents for n in names)

    @property
    def empty(self) -> bool:
        return not (self.intents or self.slots or self.skus or self.places or self.topics or self.yes or self.no or self.dontcare or self.ordinal or self.ref)


class Scanner:
    """最长匹配的词表扫描。"""

    def __init__(self, table: dict):
        self.table = table
        self.longest = max((len(w) for w in table), default=1)

    def scan(self, text: str) -> list[tuple[int, int, str, str]]:
        hits, i = [], 0
        while i < len(text):
            for size in range(min(self.longest, len(text) - i), 0, -1):
                w = text[i : i + size]
                if w in self.table and self._ok(w, text, i):
                    hits.append((i, i + size, w, self.table[w]))
                    i += size
                    break
            else:
                i += 1
        return hits

    @staticmethod
    def _ok(word, text, i):
        rule = _SINGLE.get(word)
        if rule:
            return any(m.start() <= i < m.end() for m in rule.finditer(text))
        if re.fullmatch(r"[a-z0-9\s]+", word):
            left, right = text[i - 1 : i], text[i + len(word) : i + len(word) + 1]
            return not (left and re.match(r"[a-z0-9]", left)) and not (right and re.match(r"[a-z0-9]", right))
        return True


def _tag_hits(scanner, text, spans=None):
    good, bad = [], []
    for a, b, _, key in scanner.scan(text):
        if spans is not None:
            spans.append((a, b))
        (bad if _NEG.search(text[max(0, a - 6) : a]) else good).append(key)
    return list(dict.fromkeys(good)), list(dict.fromkeys(bad))


class NLU:
    def __init__(self, items=(), places=(), topics=(), extra_categories=(), hints=()):
        """items: [(sku, [别名])]；places: [(id, [别名])]；topics: [(id, [问法])]。"""
        cats = dict(L.CATEGORY_WORD)
        for c in extra_categories:
            cats.setdefault(c.casefold(), c)
        self.cat = Scanner(cats)
        self.color = Scanner(L.COLOR_WORD)
        self.tags = {k: Scanner(v) for k, v in {
            "fit": L.FIT_WORD, "effect": L.EFFECT_WORD, "material": L.MATERIAL_WORD, "occasion": L.OCCASION_WORD,
            "style": L.STYLE_WORD, "season": L.SEASON_WORD, "warm": L.WARM_WORD, "feature": L.FEATURE_WORD, "whom": L.WHOM_WORD,
        }.items()}
        place_words = {}
        for pid, names in places:
            for n in names:
                if n:
                    place_words[clean(n)] = pid
        self.place = Scanner(place_words)
        self.item_words = {}
        for sku, names in items:
            for n in names:
                n = clean(n)
                if len(n) >= 2:
                    self.item_words.setdefault(n, []).append(sku)
        self.item = Scanner({w: w for w in self.item_words})
        self.topic_words = {}
        for tid, names in topics:
            for n in names:
                n = clean(n)
                if len(n) >= 2:
                    self.topic_words.setdefault(n, tid)
        self.topic = Scanner(self.topic_words)
        self.hints = [(re.compile(p), tid) for p, tid in hints]  # 店方没写全的常见问法
        terms = {w for w in (*cats, *L.COLOR_WORD, *place_words, *self.item_words, *L.MATERIAL_WORD, *L.OCCASION_WORD) if len(w) >= 2 and not (len(w) == 2 and w[1] == "的")}
        terms |= {"试衣间", "收银台", "尺码", "优惠券", "店员", "材质", "面料", "羊羔毛"}
        self.corrector = Corrector(terms)

    def parse(self, raw: str) -> Meaning:
        text = clean(raw)
        text = _letters(text)
        text, hits = to_mandarin(text)
        plain = text
        text, fixes = self.corrector.fix(text)
        m = Meaning(raw=raw, text=text, dialect=hits, fixes=fixes)
        if not text:
            return m
        m.english = len(re.findall(r"[a-z]", text)) > max(6, len(text) * 0.6)
        m.yes, m.no = bool(_YES.match(text)), bool(_NO.match(text))
        m.dontcare = bool(_DONTCARE.search(text))
        self._entities(m, text)
        m.intents = [k for k, p in _INTENT.items() if p.search(text) or (k in _SAFETY and p.search(plain))]
        self._refine(m, text)
        m.soft = m.empty and bool(_SOFT.match(text))
        return m

    def goods(self, raw: str) -> list[Meaning]:
        """“一件M码的红毛衣和一条S码的裙子”：按样拆开，每样带自己的颜色、尺码、件数。"""
        raw = _UNIT.sub("，", re.sub(r"([一两二三][件条双个顶副][^，,\s]{1,6}的)(?=[一两二三][件条双个顶副])", r"\1，", raw))
        out, shared, twins = [], [], []
        for part in _JOIN.split(raw):
            m = self.parse(part) if part and part.strip() else None
            if not m or not m.text:
                continue
            if m.skus or m.slots.get("category"):
                out.append(m)
            elif out and m.slots.get("color") and re.match(r"[一两二三\d][件条双个顶副]", m.text):
                twins.append(m)  # “两条围巾，一条红的一条格子的”
            elif out:  # “一双短靴，38码，两双”：补给前面那样
                for k in ("size", "sizes", "color", "budget"):
                    if k in m.slots:
                        out[-1].slots.setdefault(k, m.slots[k])
                out[-1].qty = out[-1].qty or m.qty
            if "都" in m.text and "size" in m.slots:
                shared.append(m.slots["size"])
        if twins and len(out) == 1:
            base = out[0]
            for t in twins:
                t.slots = {**{k: base.slots[k] for k in ("category", "narrow", "said", "size", "sizes", "material") if k in base.slots}, **t.slots}
            out = ([base] if base.slots.get("color") else []) + twins
        for g in out:
            for size in shared:
                g.slots.setdefault("size", size)
        return out

    def explained(self, text: str) -> set:
        """整理后的文本里，哪些位置的字是听得懂的词。供识别结果仲裁。"""
        got = set()
        for s in (self.item, self.place, self.topic, self.cat, self.color, *self.tags.values()):
            for a, b, *_ in s.scan(text):
                got.update(range(a, b))
        for p in (*_INTENT.values(), _YES, _SOFT, _NO, _DONTCARE, _ORDINAL, _SIZE_LETTER, _NUMERAL):
            for x in p.finditer(text):
                got.update(range(*x.span()))
        return got

    def _entities(self, m, text):
        s = m.slots
        item_hits = self.item.scan(text)
        if item_hits:
            best = max(item_hits, key=lambda h: h[1] - h[0])
            for h in item_hits:
                if h[1] - h[0] >= min(3, best[1] - best[0]):
                    m.skus += [k for k in self.item_words[h[2]] if k not in m.skus]
        m.places = list(dict.fromkeys(h[3] for h in self.place.scan(text)))
        m.topics = list(dict.fromkeys(h[3] for h in sorted(self.topic.scan(text), key=lambda h: h[0] - h[1])))
        m.topics += [t for p, t in self.hints if t not in m.topics and p.search(text)]
        said = [h[2] for h in self.cat.scan(text)]
        narrow = [w for w in said if w in L.NARROW]
        if said:
            s["said"] = said
        if narrow:
            s["narrow"] = narrow
        good, bad = _tag_hits(self.cat, text)
        base = _FOR.search(text) or re.search(r"(?:当|作为?)(?:成)?([^的什么哪]{1,4})(?:来)?(?:穿|用|披)", text)  # “能当外套穿的衬衫”要的是衬衫
        if base and len(good) >= 2:  # 前半句是拿来搭的那件，不是要买的
            own = {c for c in _tag_hits(self.cat, base[1])[0]}
            good = [c for c in good if c not in own] or good
        # 同一大类里既说了细类又说了泛称时，以细类为准
        good = [c for c in good if not (c in L.CATEGORY and any(L.group_of(o) == c and o != c for o in good))]
        if not good and re.search(r"[挡防]风|骑(?:电动|电瓶|自行|摩托)?车", text):
            good = ["外套"]  # 要挡风，只有外套管用
        if not good and re.search(r"披(?:一下|着|件|个|的|在)", text):
            good = ["外套"]
        if good:
            s["category"] = good
        if bad:
            s["no_category"] = bad
        good, bad = _tag_hits(self.color, text)
        if good:
            s["color"] = good
        if bad:
            s["no_color"] = bad
        if s.get("color") and re.search(r"(?:都是|全是|已经有|已经是|有了|太多|够多|穿腻|穿够|看腻|换个(?:别的)?颜色|换种颜色)", text) and re.search(r"家里|衣柜|我(?:的|都|已经|有)|平时|换", text):
            s["no_color"] = [*s.get("no_color", []), *s.pop("color")]  # “家里都是黑的，想换个颜色”
        if re.search(r"(?:跟|根)(?:不要|别|不|莫)(?:要)?(?:太|很|那么)?高|不要高跟|(?:低|矮|平|粗)跟|平底|不带跟", text):
            s["no_category"] = [*s.get("no_category", []), "高跟鞋"]
            s["category"] = [c for c in s.get("category", []) if c != "高跟鞋"] or ["鞋子"]
        if re.search(r"(?:皮肤|肤色|脸).{0,5}[黄黑暗]|显黑|我(?:人)?(?:比较|有点|很|挺|偏|长得|晒)[黄黑]", text):  # 说的是肤色，不是要这个颜色
            s.pop("color", None)
            s["effect"] = ["显白"]
        elif re.search(r"我(?:人|皮肤)?(?:比较|很|挺|偏|长得|还算)白", text):
            s.pop("color", None)
        for key, scanner in self.tags.items():
            good, bad = _tag_hits(scanner, text)
            if good:
                s[key] = list(dict.fromkeys(s.get(key, []) + good))
            if bad and key in ("style", "material", "fit"):
                s["no_" + key] = bad
        if s.get("whom") not in (None, ["自己"]) and not re.search(r"送|给|替|礼物|帮" + ("" if s["whom"] == ["朋友"] else "|买|挑|选|适合|穿"), text):
            s.pop("whom")  # “同学婚礼、同事聚会”“孩子要上厕所”不是买给对方
        budget = money(_BODY.sub("", text) if re.search(r"斤|kg|米|身高", text) else text)
        if budget:
            s["budget"] = budget
        elif _NOBUDGET.search(text):
            s["budget"] = {}
        issue = _issue(text)
        if issue:
            s["issue"] = issue
        size = _size(text)
        if size:
            s["size"] = size
            t = _BODY.sub("", text) if re.search(r"身高|体重|斤|kg", text) else text
            s["sizes"] = list(dict.fromkeys([size, *[x[1].upper() for x in _SIZE_LETTER.finditer(t)], *[str(number(x[1])) for x in _SIZE_NUM.finditer(t) if x[1]]]))
        body = _body(text)
        if body:
            s["body"] = body
        waist = _WAIST.search(text)
        if waist and "size" not in s:  # 牛仔裤的腰围码
            n = number(waist[1] or waist[2]) - 25
            if 0 <= n < 7:
                s["waist"], s["size"] = n + 25, ("XS", "S", "M", "L", "XL", "XXL", "XXL")[n]
                s["sizes"] = [s["size"]]
        foot = _FOOT.search(text)
        cm = number(foot[1]) if foot else None
        if cm and 200 <= cm <= 290:
            cm /= 10
        if cm and 20 <= cm <= 29:  # 脚长厘米数 × 2 − 10 就是鞋码
            s["foot"], s["size"] = cm, str(round(cm * 2 - 10))
            s["sizes"] = [s["size"]]
        o = _ORDINAL.search(text)
        if o:
            v = o[1] or o[2]
            m.ordinal = int(v) if v.isdigit() else _NUMS.index(v) + 1
        elif _LAST.search(text):
            m.ordinal = -1
        if _CHEAP_REF.search(text):
            m.ref = "cheap"
        elif _DEAR_REF.search(text):
            m.ref = "dear"
        elif _OTHER.search(text):
            m.ref = "other"
        elif _THIS.search(text):
            m.ref = "this"
        rest = _ORDINAL.sub("", text)
        q = _QTY.search(rest)
        if q and not re.search(rf"(?:这|那|哪|看|搭|配|推荐|挑|选|几){q[1]}", rest):
            m.qty = count(q[1])

    def _refine(self, m, text):
        it = m.intents

        def drop(*names):
            for n in names:
                if n in it:
                    it.remove(n)

        s = m.slots
        if m.skus and m.qty and not it and not re.search(r"吗|么|多少|几|够|行|哪|想|看", text):
            it.append("order")  # “驼色大衣M码一件”，报了款名和件数就是要买
        if m.skus and re.search(r"就要|我要(?!看|试|问)|要买|^买|拿一|来一|要了|再加|再要|再拿|加上", text) and not re.search(r"吗|么|多少|看看|哪", text):
            drop("recommend")
            if "order" not in it:
                it.append("order")
        if m.has("praise") and text.startswith("你") and not s.get("category"):
            s.pop("style", None)
            drop("recommend")
        goods = s.get("category") or m.skus
        if goods and re.search(r"(?:就|那)(?:买|要|拿|来)(?!什么|点|啥|哪)|^(?:那)?(?:买|要|拿|来)[一两二三]?(?:件|条|双|个|对)?(?!什么|点|啥|哪)", text) and not re.search(r"吗|么|多少|看看|哪|推荐|怎么|适合|以内|左右", text):
            drop("recommend")
            if "order" not in it:
                it.append("order")  # “那就买黑色羊毛衫吧”
        if m.has("bump"):
            drop("order", "recommend")
        issue = s.get("issue", ("", ""))
        if re.match(r"你(?:们)?(?:今天|中午|早上|晚上|平时)?(?:自己)?(?:吃|饿|睡|穿什么)", text):
            m.places = []
            drop("where", "recommend")  # “你吃饭了吗”“你平时穿什么”是聊天
        if issue[0] and re.match(r"你(?:会不会|是不是|不会)", text):
            s.pop("issue", None)
        chatty = m.has("weather", "praise", "help", "who", "joke", "time") or text.startswith("你") and not m.has("fitting", "style_test")
        if not goods and (m.has("outside") or chatty and not m.has("recommend")):
            for k in ("occasion", "whom", "style", "warm", "season", "feature", "effect"):
                s.pop(k, None)  # “帮我看一下孩子”“你一天工作几个小时”不是在挑衣服
            m.dontcare = m.dontcare and not m.has("help")
        if m.topics and m.has("recommend") and not goods and not set(s) & {"color", "size", "budget", "occasion"} and re.search(r"有没有|有吗|有什么|能不能|可以|能", text) and not re.search(r"推荐|想买|想看|挑", text):
            drop("recommend", "stock")  # “有没有礼盒”
        if m.places and m.has("price") and not goods:
            drop("price")  # “停车要多少钱”
            it.append("where")
        if m.has("emergency") and re.search(r"肚子|胃", text) and re.search(r"厕所|洗手间|卫生间", text):
            drop("emergency")
        if m.has("lost") and (m.places and re.search(r"在哪|怎么走|哪里|几楼", text) and "失物" in text or issue[0] == "商品" and re.search(r"扣子|鞋跟|[珠钻漆色毛绒皮线]", text)):
            drop("lost")  # “失物招领在哪”是问路，“扣子掉了一颗”是商品问题
        if m.has("lost"):
            drop("where", "recommend", "order", "intro", "more", "fitting")
        if issue[0] == "设备" and re.search(r"音乐|喇叭|广播|放的歌", text):
            drop("quieter", "louder")  # 嫌店里音乐吵，不是嫌机器人
        if issue[0] == "商品" and (s.get("category") and re.search(r"(?:家|屋)里|以前|原来|旧的|之前", text) and re.search(r"[想要再]买|想找|换新", text)):
            s.pop("issue")  # “想买条裤子，家里的都穿烂了”
        if issue[0] == "商品" and m.has("care") and re.search(r"会不会|容易|怕不怕|会.{0,4}吗|怎么|用什么", text) and not re.search(r"你们|赔|换|退|买的|买回|新买|刚买|洗了", text):
            s.pop("issue", None)  # “会不会褪色”“靴子脏了用什么擦”是问保养
        elif issue[0] == "商品" and re.search(r"洗(?:了|过)?(?:一|两|几)?(?:次|回|水|遍)", text):
            drop("care")
        if issue[1] == "排队" and m.has("fitting"):
            s.pop("issue", None)  # “试衣间要排队吗”
        if m.has("not_ours") and re.search(r"家长会|接(?:孩子|儿子|女儿|老公|男朋友)", text):
            drop("not_ours")  # 是去的场合，不是给对方买
        if m.has("not_ours") and m.has("merchant") or m.has("merchant") and re.search(r"的店", text):
            drop("not_ours", "where", "recommend", "stock")  # “哪里有卖童装的”是问别家
        if m.has("merchant") and s.get("category") and re.search(r"(?:哪边|哪块|哪个区|哪里|哪儿|哪).{0,2}(?:是|有)?(?:卖|放|摆|挂).{1,6}的?$", text):
            drop("merchant")  # “哪边是卖裤子的”问的是本店
        if m.has("merchant") and re.search(r"对面|隔壁|旁边|附近|楼上|楼下", text):
            m.topics = []
            drop("intro")
        if m.has("outside", "other_store", "merchant"):
            m.topics = [] if m.has("outside") else m.topics
            s.pop("issue", None)
            drop("coupon", "hours", "guide", "tour", "price", *(["recommend", "intro"] if not m.has("other_store") else []))
        if any("退" in t for t in m.topics) and re.search(r"(?:可以|能|可不可以|能不能).{0,3}[退换]", text):
            drop("order", "more", "stock", "remove", "cancel_order", "change", "fitting")
            m.topics.sort(key=lambda t: "退" not in t)
        if any("调货" in t for t in m.topics) and re.search(r"没有.{0,6}[码号]|别的店|其他店|登记|到货|补货", text):
            drop("stock", "size", "more")
        if m.places and m.has("order") and not (s.get("category") or m.skus or m.ref or m.ordinal):
            drop("order")  # “我要下到停车场去”
        if m.has("match") and re.search(r"整?套|一身", text) and not (m.skus or m.ref or m.ordinal):
            drop("order")  # “给我来一整套”是要配，不是要下单
        if m.has("order_status") and m.has("paid") and "没" in text:
            drop("paid")
        if m.has("order") and m.has("recommend") and not (s.get("category") or m.skus or m.ref or m.ordinal):
            drop("order")  # “我想要一件能天天穿的”还没说要哪件
        if m.has("care") and s.get("feature") and s.get("category") and re.search(r"(?:想|要|找|有|来|买|挑).{0,8}(?:皱|烫|熨|洗|打理|脏|起球|掉毛)的", text):
            drop("care")  # “想要件不容易皱的衬衫”是在挑衣服
            it += [] if m.has("recommend") else ["recommend"]
        if m.has("order") and m.has("pay") and re.search(r"买单这", text):
            drop("pay")
        if m.has("pay") and (s.get("category") or m.skus) and re.search(r"[拿要买来][一两二三]?(?:件|条|双|个|套)", text):
            drop("pay")  # “外套拿一件S码的，结账”：先把东西记上
            it += [] if m.has("order") else ["order"]
        if m.has("order", "outside") and re.search(r"(?:拿|提|搬)(?:一?下)?(?:行李|东西|箱子|孩子)", text) and not goods:
            drop("order", "recommend")
        if m.has("coupon") and m.has("recommend") and re.search(r"(?:能穿|就行|就好|就可以)$", text):
            drop("coupon")
        if m.has("fitting") and m.has("size") or m.has("fitting") and re.search(r"试过", text):
            drop("stock")
        if m.has("order") and not (s.get("category") or m.skus or m.ref or m.ordinal) and re.search(r"[要来拿买]一?(?:件|条|双|个|套).{2,}(?:的|点)", text):
            drop("order")
            it.append("recommend")  # “要一件拍全家福穿的，喜庆一点”
        if re.search(r"一(?:件|条)就(?:搞定|够|行|好)|不用(?:配来配去|搭来搭去|费心搭)", text) and not (s.get("category") or m.skus):
            drop("match", "order")
            s["category"], s["said"] = ["连衣裙"], ["一"]
            it.append("recommend")
        if s.get("material") and re.search(r"(?:是|用|含).{0,6}(?:不|吗|么|吧|嘛)$", text) and not m.has("recommend", "material", "care"):
            it.append("material")  # “那双短靴是牛皮的不”
        if m.places and re.search(r"(?:去|上)(?:一?趟|个|下)?(?:厕所|洗手间|卫生间)", text) and not m.has("where", "guide"):
            it.append("where")
        if m.has("style_test") and m.has("fitting"):
            drop("fitting")
        if m.has("wait") and m.places and m.has("where", "guide"):
            drop("wait")  # “沙发在哪，我歇会儿”
        if any("隐私" in t for t in m.topics):
            drop("hours", "recommend")
        if any("会员" in t for t in m.topics) and "办" in text or m.places and "停车" in text:
            drop("price", "coupon")
        if m.has("who") and text.startswith("你是") and not m.has("recommend", "price"):
            s.pop("category", None)  # “你是男孩还是女孩”
        if m.has("other_store") and re.search(r"我们?(?:先)?去别", text):
            drop("other_store", "recommend")
            it.append("bye")
        if m.has("wait") and "推荐" in text and not re.search(r"(?:不用|不要|别|不需要).{0,2}推荐", text):
            drop("wait")  # “随便看看，有什么好的推荐”
        if len(s.get("category", ())) >= 2 and "还是" in text and not m.has("size", "material"):
            drop("order", "recommend")
            it.append("compare")  # “买裙子好还是裤子好”
        if m.has("not_ours"):
            drop("recommend", "intro", "more", "stock", "size")
        if m.has("coupon") and "送什么" in text and (s.get("whom") or re.search(r"礼物|礼(?:$|送)|生日|纪念日|结婚|过年|过节", text)):
            drop("coupon")
            if "recommend" not in it:
                it.append("recommend")  # “成人礼送什么好”问的是礼物，不是赠品
        if m.has("wait") and re.search(r"随便", text):
            m.dontcare = False
        if m.has("compare") and (re.search(r"都(?:要|买|拿)", text) or re.search(r"打.{0,2}折|优惠", text) and "便宜" in text):
            drop("compare")  # “这两件都要了”“打完折能便宜多少”
        if m.has("compare") and re.search(r"差多少|相差|(?:贵|便宜)多少", text):
            drop("price", "coupon", "cheaper", "pricier")
        if m.has("coupon") and re.search(r"最低|改成|改到|降到|调到|券", text):
            drop("price", "where")
        if m.has("stock") and s.get("category") and L.group_of(s["category"][0]) in ("包包", "配饰") and re.search(r"(?:大|小)一?点的", text):
            drop("stock")  # 小一点的包是要小包，不是小码
        if re.search(r"的(?:都)?有(?:哪些|什么|没有|吗|几款)", text) and s.get("material") and not m.has("recommend"):
            drop("material", "stock")
            it.append("recommend")  # “羊绒的有哪些”是要看款，不是问成分
        if m.has("care") and s.get("issue") and re.search(r"怎么(?:办|弄|洗|处理|清理|搞)", text) and not re.search(r"你们|赔|换|退|买的|买回|新买|刚买", text):
            s.pop("issue")  # “皮衣脏了怎么弄”是问保养，不是来投诉的
        if m.has("price") and s.get("issue") and re.search(r"不一样|不对|不符|对不上|不一致|有出入", text):
            drop("price", "compare")
        if m.has("emergency"):
            s.pop("whom", None)
        if m.has("size_range"):
            drop("stock", "recommend", "size", "intro")
        if m.has("where") and m.has("recommend") and (m.places and not s.get("category")):
            drop("recommend")
        if m.places and m.has("recommend") and not (s.get("category") or m.skus) and re.search(r"有没有|有吗|有$|喝|吃|饿|渴", text):
            drop("recommend", "stock")  # “换尿布的地方有没有”是在问路
            if "where" not in it:
                it.append("where")
        if m.places and not (s.get("category") or m.skus) and not m.has("where", "guide", "fitting", "pay", "hours") and re.search(r"喝|吃|[想要][上下]|[想要]去|饿|渴|急|尿|屎|换", text):
            drop("recommend", "intro")
            it.append("where")  # “想买杯喝的”“孩子要上厕所”
        if m.has("outside"):
            drop("price", "recommend", "intro")
        if m.has("hours"):
            drop("time")
        if m.has("paid"):
            drop("pay", "order")
        if m.has("cancel_order", "remove", "change"):
            drop("order", "recommend", "more", "stock")
        if m.has("more") and re.search(r"还有(?:别的|其他)", text):
            drop("stock")
        if m.has("coupon") and re.search(r"便宜[一]?[点些]的|太贵|有点贵", text) and not re.search(r"优惠|打折|活动|券|折扣|会员|能不能便宜|便宜点(?:吧|吗|行|嘛)", text):
            drop("coupon")
        elif m.has("coupon", "cheaper") and re.search(r"能不能便宜|可以便宜|便宜点(?:吧|吗|行|嘛|$)|少点", text):
            drop("cheaper", "recommend")
        if m.has("compare"):
            drop("recommend", "intro", "order", *(["where"] if re.search(r"差在|哪里不", text) else []))
        if m.has("style_test"):
            drop("recommend", "intro")
        if m.has("tour"):
            drop("intro", "recommend", *([] if m.places else ["where"]))
        if m.has("guide") and re.search(r"带我看看|带我逛", text) and not m.places and not s.get("category"):
            it[:] = [i for i in it if i not in ("guide", "recommend")]
            if "tour" not in it:
                it.append("tour")
        if m.has("match"):
            drop("recommend", "intro")
        if m.has("material", "care", "size"):
            drop("recommend", "intro")
        if m.has("order_status"):
            drop("order", "intro")
        if m.has("order") and re.search(r"(?:多少钱|吗|么|怎么卖|有没有|想看|看看)$|有什么", text):
            drop("order")
        if m.has("order") and m.has("fitting") and re.search(r"试", text):
            drop("order")
        if m.has("order", "stock", "price") and m.has("recommend") and (m.ref or m.ordinal or m.skus):
            drop("recommend")
        if m.has("staff", "help", "who", "coupon") and m.has("recommend") and not s.get("category"):
            drop("recommend")
        if m.has("stop") and (m.has("recommend", "order") or len(text) > 12):
            drop("stop")
        if m.has("wait") and (s.get("category") or m.skus or re.search(r"看看(?:别的|其他|其它)", text)) and re.search(r"再看看|先看看", text):
            drop("wait")  # “再看看裙子”是要看裙子
        if m.has("wait"):
            drop("recommend", "tour", "intro", "repeat")
        if m.has("pay", "coupon", "hours", "photo", "wifi"):
            drop("intro")
        if m.has("weather", "time", "who", "help", "joke", "sing", "dance", "wifi", "praise"):
            drop("intro", "stock", "where")
        if m.yes or m.no:
            if len(text) <= 3 and "单" not in text:
                drop("order", "recommend", "guide", "go_on")


_ISSUE = {k[6:]: re.compile(v) for k, v in L.RULES.items() if k.startswith("issue:")}


def _issue(text: str) -> tuple | None:
    """商品、设备、服务三类问题，附命中的说法。"""
    best, text = None, re.sub(r"没有?(?:什么)?问题|有问题(?:都|就|能|可以|找|问)|质量(?:要)?(?:好|怎么样|如何|行不行|过关)", "", text)
    for kind, rule in _ISSUE.items():
        hit = rule.search(text)
        if hit and (best is None or len(hit[0]) > len(best[1])):
            best = (kind, hit[0])
    for kind, words in L.STAFF_KINDS.items():
        for w in words.split():
            if w in text and (best is None or len(w) > len(best[1])):
                best = (kind, w)
    return best


# 识别器在服装店语境里的固定听错法。左边那种写法在这种上下文里说不通，才改成右边
_HEARD = [
    (r"(我(?:的|个|家|屋里)?|小)牙(?=不见|丢|找不到|走丢|走失)", r"\1孩子"),
    (r"(?<=我穿的)(?:袜子|马子|马字|码字|码子)", "码"),
    (r"(?:什|怎|咱|搞|有)?[么们]是活动", "什么活动"),
    (r"[是试事]和(?=什么|我|你|哪|她|他)|[是试事]合(?=什么|我|你|哪|她|他)", "适合"),
    (r"(^|[看买找拿要])宝宝(?=在?哪|在边|怎么卖|多少钱|有没有|区|放)", r"\1包包"),
    (r"搭衣[身生声]", "搭一身"),
    (r"毛[一依医议](?!点|些|件|条)", "毛衣"),
    (r"(?<=[看买试穿要])(一?[件款见建间]?)大(?:爷|姨|意|义|议|亿|一)(?![点些号码下])", r"\1大衣"),
    (r"(?:学|些|写|斜|谢)+区(?!房)", "鞋区"),
    (r"(?<=有)(个|点|块|一块|一点)?(?:屋子|物子|污子|雾子|污字|物资)", r"\1污渍"),
    (r"(?:弟|地|低|迪|第)(?=[零一二三四五六七八九幺]{3,4}(?![十百千]))", "d"),
]
_HEARD = [(re.compile(p), r) for p, r in _HEARD]
_NTH = re.compile(r"第([一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]?十?[一二三四五六七八九]?))(?!个|位|名|天|次)")


def _letters(text: str) -> str:
    """识别器常把字母码写成汉字。“第一百一十二”多半是款号 D112。"""
    text = _NTH.sub(lambda m: f"d{number(m[1])}", text)
    for p, r in _HEARD:
        text = p.sub(r, text)
    text = re.sub(r"d([零一二三四五六七八九幺]{3,4})", lambda m: "d" + "".join(str("零一二三四五六七八九".find(c)) if c != "幺" else "1" for c in m[1]), text)
    text = re.sub(r"(?:爱慕|艾姆|唉母|艾母)(?=码|号)", "m", text)
    text = re.sub(r"(?:叉|x)(?:叉|x)(?:艾偶|爱偶|l|大)(?=码|号|的|$)", "xxl", text)
    text = re.sub(r"(?:叉|x)(?:艾偶|爱偶|l|大)(?=码|号|的|$)", "xl", text)
    text = re.sub(r"(?:艾偶|爱偶|哎呦|艾欧|爱欧)(?=码|号)", "l", text)
    return re.sub(r"(?:艾斯|爱死|埃斯)(?=码|号)", "s", text)


def _size(text: str) -> str | None:
    label = _SIZE_LABEL.search(text)
    if label and (v := str(number(label[1]))) in _SIZE_CLOTH:
        return _SIZE_CLOTH[v]
    t = _BODY.sub("", text) if re.search(r"身高|体重|米|斤|公斤|kg|厘米|公分", text) else text
    m = _SIZE_LETTER.search(t)
    if m:
        return {"2xl": "XXL"}.get(m[1], m[1].upper())
    m = _SIZE_NUM.search(t)
    if m:
        if m[2]:
            return _SIZE_CLOTH[m[2]]
        n = number(m[1])
        return str(n)
    m = _SIZE_WORD.search(t)
    if m and not re.search(r"(?:换|改|再)(?:个|成|到)?(?:大|小)(?:码|号)|(?:大|小)一(?:码|号)", t):
        return _SIZE_CN[m[1]]
    return None


_GOOD_NUM = re.compile(r"[一二两三]?百(?:零?[一二三四五六七八九]?十?[一二三四五六七八九]?)|[一二三四五六七八九]?十[一二三四五六七八九]?|\d{2,3}(?:\.\d)?")
_METER = re.compile(rf"(?:一米|1米|1\.)([{CN}\d]+)")
_CM = re.compile(r"(?:身高|个子)(1[4-9]\d)|(1[4-9]\d)(?:公分|厘米|cm|的?个子|高)|(1[4-9]\d)(?=\|?(?:体重)?\d{2,3}(?:斤|公斤|kg))|(?:身高|个子)?(一百[四五六七八]十?[一二三四五六七八九]?)(?:公分|厘米)")
_KG = ("公斤", "千克", "kg")


def _weight(part: str, unit: str) -> int | None:
    if not _GOOD_NUM.fullmatch(part):
        return None
    v = number(part)
    jin = v * 2 if unit in _KG else v
    return jin if jin and 60 <= jin <= 260 else None  # 统一成斤


def _body(text: str) -> dict:
    out = {}
    m = _METER.search(text)
    if m:
        run = m[1]
        unit = next((u for u in (*_KG, "斤") if text[m.end() :].startswith(u)), None)
        for size in (2, 1):  # “一米六五一百一十斤”要拆成 165 和 110
            head, rest = run[:size], run[size:]
            v = number(head) if head and all(c not in "十百千万" for c in head) else None
            if v is None or (rest and not unit):
                continue
            jin = _weight(rest, unit) if rest else None
            if rest and jin is None:
                continue
            out["height"] = 100 + (v * 10 if len(head) == 1 else v)
            if jin:
                out["weight"] = jin
            break
        else:
            v = number(run[:1])
            if v:
                out["height"] = 100 + v * 10
    else:
        h = _CM.search(text)
        if h:
            out["height"] = number(h[1] or h[2] or h[3] or h[4])
    if not 130 <= out.get("height", 150) <= 210:
        out.pop("height")
    if "weight" not in out:
        for w in re.finditer(rf"([{CN}\d.]+)(公斤|千克|kg|斤)", text):
            jin = _weight(w[1], w[2])
            if jin:
                out["weight"] = jin
                break
        else:
            w = re.search(r"体重(\d{2,3})", text)
            if w:  # 没说单位：85 以内按公斤，否则按斤
                jin = _weight(w[1], "kg" if int(w[1]) <= 85 else "斤")
                if jin:
                    out["weight"] = jin
    return out
