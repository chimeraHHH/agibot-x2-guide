"""店方资料：商品、问答、设施、商户、活动。唯一的事实来源，带版本、校验、热更新。

机器人说出的每个价格、库存、时间、位置都必须能指回这里的一行。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import tables
from .brain import lexicon as L
from .brain import sense
from .brain.nlu import NLU
from .brain.text import clean

FILES = {
    "商品": ("款号", "名称", "品类", "价格"),
    "问答": ("主题", "问法", "回答"),
    "设施": ("名称", "位置说明"),
    "商户": ("名称", "位置说明"),
    "活动": ("编号", "名称", "说明"),
    "读法": ("词", "读法"),
    "库存": ("款号", "尺码", "件数"),  # 可选。每天从收银系统导一份，只更新件数
}
# 店方系统导出的表头五花八门，按这个顺序认，认到就用
HEADS = {
    "款号": "货号 款式编号 款式代码 商品编码 商品编号 货品编号 款式编码 编码 SKU sku",
    "名称": "品名 商品名称 货品名称 款式名称 款名 商品名",
    "品类": "类别 分类 类目 商品类别 商品分类 小类 中类 大类",
    "价格": "吊牌价 原价 标价 牌价 标准价 零售价 售价",
    "活动价": "折后价 促销价 特价 现价 实售价 会员价 售价",
    "颜色": "颜色名称 花色 色系",
    "尺码": "尺寸 码数 规格 尺码名称",
    "件数": "数量 库存 库存数 库存数量 可用库存 现存量 结存",
    "材质": "面料 面料成分 成分",
    "货位": "陈列区 陈列位置 区域 位置",
    "洗护": "洗涤说明 洗涤方式 保养",
    "卖点": "商品描述 描述 介绍",
}
ONE_SIZE = ("包包", "饰品", "配饰")
YES = {"是", "y", "yes", "1", "true", "√", "已核实", "上架"}


@dataclass
class Item:
    sku: str
    name: str
    category: str
    group: str
    price: int
    sale: int | None = None
    colors: list = field(default_factory=list)
    color_name: str = ""
    sizes: dict = field(default_factory=dict)  # 尺码 → 件数；None 表示有这个码但件数未知
    material: str = ""
    tags: dict = field(default_factory=dict)  # fit/season/occasion/style/feature…
    pitch: str = ""
    care: str = ""
    spot: str = ""
    alias: list = field(default_factory=list)
    rank: int = 0
    on: bool = True
    match: list = field(default_factory=list)

    @property
    def now(self) -> int:
        return self.sale if self.sale is not None else self.price

    def stock(self, size: str | None = None) -> int | None:
        if size:
            return self.sizes.get(size, 0) if self.sizes else None
        known = [q for q in self.sizes.values() if q is not None]
        if not self.sizes or (not known and any(q is None for q in self.sizes.values())):
            return None
        return sum(known)

    def available(self) -> list[str]:
        return [s for s, q in self.sizes.items() if q is None or q > 0]


@dataclass
class Fact:
    """问答、设施、商户共用。"""

    key: str
    kind: str
    names: list
    text: str
    point: str = ""  # 可以带到的点位
    hours: str = ""
    extra: dict = field(default_factory=dict)
    verified: bool = True
    until: str = ""


@dataclass
class Promo:
    code: str
    name: str
    text: str
    scope: list
    minimum: int = 0
    off: int = 0
    rate: float = 1.0
    start: str = ""
    end: str = ""
    quota: int = 0
    verified: bool = True

    def active(self, today: date) -> bool:
        return not ((self.start and today < _day(self.start)) or (self.end and today > _day(self.end)))

    def saving(self, lines: list[tuple[Item, int]]) -> int:
        """lines 为 (商品, 件数)，返回能减多少元。"""
        total = sum(i.now * q for i, q in lines if not self.scope or {i.sku, i.category, i.group} & set(self.scope))
        if total <= 0 or total < self.minimum:
            return 0
        return max(0, min(total, self.off if self.off else round(total * (1 - self.rate))))


def _day(s: str) -> date:
    n = [int(x) for x in re.findall(r"\d+", s)]
    if len(n) == 1 and 40000 < n[0] < 80000:  # Excel 把日期存成从 1899-12-30 起的天数
        return date(1899, 12, 30) + timedelta(n[0])
    if len(n) < 3:
        raise ValueError(f"日期“{s}”看不懂，写法示例 2027-01-11")
    return date(*n[:3])


def _money(s: str) -> int:
    """“¥1,899.00”也认。"""
    return round(float(re.sub(r"[¥￥元,，\s]", "", s)))


KNOWN = {w for k, v in HEADS.items() for w in (k, *v.split())}


def sort_out(path: Path) -> tuple[str, list | None]:
    """上传的文件叫什么都行，看内容认：整本资料返回 ("店方资料.xlsx", None)，单张表返回 (标准文件名, 各行)。"""
    if tables.zipfile.is_zipfile(path):
        books = tables.xlsx_rows(path)
        if "商品" in books and len(books.keys() & FILES.keys()) > 1:
            return "店方资料.xlsx", None
        sheets = {k: v for k, v in books.items() if len(v) > 1}
    elif path.suffix.lower() in (".xlsx", ".xls"):
        raise ValueError("不是 .xlsx 文件。旧版 .xls 请用表格软件另存为 .xlsx 或 .csv")
    else:
        sheets = {path.stem: tables.csv_rows(path)}
    for title, rows in sheets.items():
        got = tables._records(rows, KNOWN)
        for name in (n for n in (title, path.stem) if n in FILES):
            return f"{name}.csv", rows
        for name, need in (("商品", FILES["商品"]), ("库存", FILES["库存"])):
            if got and all(any(r.get(k) for r in _heads(name, got)) for k in need):
                return f"{name}.csv", rows
    raise ValueError("认不出这张表。商品表要有款号、名称、品类、价格；库存表要有款号、尺码、件数")


def _heads(name, rows):
    """把表头换成标准写法。已经有标准列的不动；一列只用一次。"""
    if name not in ("商品", "库存") or not rows:
        return rows
    have, used, swap = {k for r in rows for k in r}, set(), {}
    for want, words in HEADS.items():
        if want in have:
            continue
        got = next((w for w in words.split() if w in have and w not in used), None)
        if got:
            used.add(got)
            swap[got] = want
    return [{swap.get(k, k): v for k, v in r.items()} for r in rows] if swap else rows


def has_stock(path: Path) -> bool:
    return any(r.get("尺码库存") or r.get("件数") for r in _heads("商品", tables.read_csv(path, KNOWN)))


def _goods(rows):
    """收银系统常常一行一个颜色尺码，并成一款一色一行；同款不同色拆成两款，名字带上颜色，顾客才分得清。"""
    box, out = {}, []
    for r in rows:
        box.setdefault((r.get("款号", "").upper(), r.get("颜色", "")) if r.get("款号") else r["_row"], []).append(r)
    shades = Counter(k[0] for k in box if isinstance(k, tuple))
    for key, group in box.items():
        one, sized = dict(group[0]), [r for r in group if r.get("尺码")]
        if len(group) > 1 and len(sized) < len(group):
            out += group  # 真的填重了，后面会报出来
            continue
        if sized:
            one["尺码库存"] = " ".join(f"{r['尺码']}:{_count(r['件数'])}" if r.get("件数") else r["尺码"] for r in sized)
        elif not one.get("尺码库存") and one.get("件数"):  # 只有总数。包和配饰就是均码，衣服鞋子不知道各码多少，留给店员核实
            n = _count(one["件数"])
            one["尺码库存"] = f"均码:{n}" if n == 0 or L.group_of(one.get("品类", "")) in ONE_SIZE else ""
        if isinstance(key, tuple) and shades[key[0]] > 1 and key[1]:
            one["款号"] = f"{key[0]}-{key[1]}"
            if key[1] not in one.get("名称", ""):
                one["名称"] = key[1] + one.get("名称", "")
        out.append(one)
    return out


def _count(text) -> int:
    n = int(float(text))
    return max(0, n)  # 系统里偶尔有负库存，当作没有


def _spot(text: str) -> str:
    """位置说明去掉开头的“在”，拼进“某某在……”时不会重复。"""
    return re.sub(r"^(?:就)?(?:在|位于)", "", text.strip("。 "))


def parse_sizes(text: str) -> dict:
    """“S:2 M:3 L:0”“36*1/37*2”“S、M、L”（件数未知）“均码:5” 都接受。"""
    out = {}
    for part in re.split(r"[、,，;；|/\s]+", (text or "").strip()):
        m = re.fullmatch(r"([A-Za-z]{1,4}|\d{2}(?:\.5)?|\d?XL|均码|[大中小]码)(?:码)?(?:[:：*×xX=\-]?(\d+))?", part)
        if not m:
            if part:
                raise ValueError(f"尺码库存“{part}”看不懂，写法示例 S:2 M:3")
            continue
        key = {"大码": "L", "中码": "M", "小码": "S", "2XL": "XXL"}.get(m[1].upper(), m[1].upper())
        out[key] = int(m[2]) if m[2] is not None else None
    return out


def _tags(rec: dict) -> dict:
    """把店方随手写的描述映射到标准标签，写得越随意越好用。"""
    text = clean(" ".join(rec.get(k, "") for k in ("版型", "季节", "场合", "风格", "特点", "材质", "卖点")))
    nlu = _tagger()
    out = {}
    for key, scanner in nlu.tags.items():
        hits = list(dict.fromkeys(h[3] for h in scanner.scan(text)))
        if hits and key != "whom":
            out[key] = hits
    return out


_TAGGER = None


def _tagger() -> NLU:
    global _TAGGER
    _TAGGER = _TAGGER or NLU()
    return _TAGGER


class KB:
    def __init__(self, tables_: dict[str, list[dict]], site=None, source="", demo=False):
        self.issues: list[str] = []
        self.items: dict[str, Item] = {}
        self.faqs: dict[str, Fact] = {}
        self.facilities: dict[str, Fact] = {}
        self.merchants: dict[str, Fact] = {}
        self.promos: dict[str, Promo] = {}
        self.say: dict[str, str] = {}  # 英文和生僻词怎么念
        self.counted: set[str] = set()  # 已经用库存表覆盖过的款
        self.lost: dict[str, int] = {}  # 库存表里认不出的款号
        self.source, self.demo, self.raw = source, demo, tables_
        self.loaded = datetime.now().isoformat(timespec="seconds")
        self.points = (site or {}).get("points", {})
        self.called = self._called()
        digest = hashlib.sha256(repr(sorted((k, [sorted(r.items()) for r in v]) for k, v in tables_.items())).encode())
        self.version = digest.hexdigest()[:10]
        gaps: dict[tuple, list] = {}
        for name, need in FILES.items():
            for rec in tables_.get(name, []):
                missing = [k for k in need if not rec.get(k)]
                if missing:
                    gaps.setdefault((name, "、".join(missing)), []).append(rec.get(need[0]) or f"第{rec.get('_row', '?')}行")
                    continue
                try:
                    getattr(self, "_add_" + {"商品": "item", "问答": "faq", "设施": "facility", "商户": "merchant", "活动": "promo", "读法": "say", "库存": "stock"}[name])(rec)
                except (ValueError, KeyError, TypeError) as e:
                    self._bad(name, rec, str(e))
        for (name, what), rows in gaps.items():
            self.issues.append(f"{name}表有 {len(rows)} 行缺少{what}，没有采用：{'、'.join(rows[:8])}{'……' if len(rows) > 8 else ''}")
        if self.lost:
            self.issues.append(f"库存表里有 {len(self.lost)} 个款号不在商品表，没有采用：{'、'.join(list(self.lost)[:8])}")
        self._link()
        self._check_say((site or {}).get("say", {}))
        self.places = self._places()
        self.nlu = NLU(
            items=[(i.sku, [i.name, i.sku, *i.alias, *self._short(i)]) for i in self.items.values()],
            places=self.places,
            topics=[(f.key, f.names) for f in self.faqs.values()],
            extra_categories={i.category for i in self.items.values()},
            hints=[(rule, key) for word, rule in L.TOPIC_HINT.items() for key in self.faqs if word in key],
        )
        self.sense = sense.bank(self)  # 没装语义模型时是 None，只用规则

    # ---- 逐表解析 ----
    def _bad(self, table, rec, why):
        self.issues.append(f"{table}第{rec.get('_row', '?')}行：{why}")

    def _add_item(self, r):
        sku = r["款号"].upper()
        if sku in self.items:
            raise ValueError(f"款号 {sku} 重复")
        price = _money(r["价格"])
        sale = _money(r["活动价"]) if r.get("活动价") else None
        if price <= 0 or (sale is not None and not 0 < sale <= price):
            raise ValueError("价格或活动价不合理")
        colors = [L.COLOR_WORD.get(clean(c)) or next((L.COLOR_WORD[w] for w in sorted(L.COLOR_WORD, key=len, reverse=True) if len(w) > 1 and w in clean(c)), None) or next((L.COLOR_WORD[w] for w in clean(c) if w in L.COLOR_WORD), c) for c in tables.split(r.get("颜色", ""))]
        alias = tables.split(r.get("别名", ""))
        vague = [a for a in alias if a in L.CATEGORY or a in L.CATEGORY_WORD.values()]
        if vague:  # “手提包”这样的品类名当别名，顾客一说包就只会想到这一款
            self._bad("商品", r, f"别名“{'、'.join(vague)}”是品类名，太笼统，没有采用")
        self.items[sku] = Item(
            sku=sku, name=r["名称"], category=r["品类"], group=L.group_of(r["品类"]), price=price, sale=sale,
            colors=list(dict.fromkeys(colors)), color_name=r.get("颜色", ""), sizes=parse_sizes(r.get("尺码库存", "")),
            material=r.get("材质", ""), tags=_tags(r), pitch=r.get("卖点", "").strip("。 "), care=r.get("洗护", "").strip("。 "),
            spot=r.get("货位", ""), alias=[a for a in alias if a not in vague], rank=int(float(r.get("主推") or 0)),
            on=(r.get("上架") or "是").casefold() in YES, match=[s.upper() for s in tables.split(r.get("搭配款号", ""))],
        )

    def _add_faq(self, r):
        names = [p for p in re.split(r"[|｜；;]+", r["问法"]) if p]
        self.faqs[r["主题"]] = Fact(r["主题"], "faq", [r["主题"], *names], r["回答"].strip(), r.get("带到点位", ""), "", {"then": r.get("后续", "")}, self._ok(r), r.get("有效期至", ""))

    def _add_facility(self, r):
        alias = tables.split(r.get("别名", ""))
        known = L.FACILITY.get(r["名称"], "").split()
        self.facilities[r["名称"]] = Fact(r["名称"], "facility", [r["名称"], *alias, *known], _spot(r["位置说明"]), r.get("带到点位", ""), r.get("开放时间", ""), {}, self._ok(r))

    def _add_merchant(self, r):
        extra = {k: r.get(k, "") for k in ("业态", "楼层", "招牌", "优惠")}
        self.merchants[r["名称"]] = Fact(r["名称"], "merchant", [r["名称"], *tables.split(r.get("别名", ""))], _spot(r["位置说明"]), r.get("带到点位", ""), r.get("营业时间", ""), extra, self._ok(r))

    def _add_promo(self, r):
        value, kind = r.get("优惠值") or "0", r.get("优惠方式") or ""
        p = Promo(r["编号"].upper(), r["名称"], r["说明"].strip("。 "), [s.upper() if s.isascii() else s for s in tables.split(r.get("适用", "")) if s not in ("全场", "全部")], int(float(r.get("门槛") or 0)), start=r.get("开始", ""), end=r.get("结束", ""), quota=int(float(r.get("每日张数") or 0)), verified=self._ok(r))
        if "折" in kind:
            rate = float(value)
            p.rate = rate / 10 if rate >= 1 else rate
            if not 0.1 <= p.rate < 1:
                raise ValueError("折扣写法示例：9 表示九折")
        elif "减" in kind:
            p.off = int(float(value))
        for d in (p.start, p.end):
            if d:
                _day(d)
        self.promos[p.code] = p

    def _add_stock(self, r):
        """库存表里有这一款，就以库存表为准，商品表里填的件数作废。"""
        sku, color = r["款号"].upper(), r.get("颜色", "")
        key = next((k for k in (f"{sku}-{color}", sku) if k in self.items), None)
        if not key:
            self.lost[sku] = self.lost.get(sku, 0) + 1
            return
        size, n = next(iter(parse_sizes(r["尺码"]))), _count(r["件数"])
        i = self.items[key]
        if key not in self.counted:
            self.counted.add(key)
            i.sizes = {}
        i.sizes[size] = (i.sizes.get(size) or 0) + n

    def _add_say(self, r):
        self.say[r["词"]] = r["读法"]

    def _check_say(self, extra):
        from .speech.read import unread

        spoken = [i.name for i in self.items.values() if i.on] + [p.get("name", "") for p in self.points.values()] + [p.name for p in self.promos.values()]
        spoken += [t for g in (self.faqs, self.facilities, self.merchants) for f in g.values() for t in ((f.text,) if g is self.faqs else (f.key, f.text))]
        lack = list(dict.fromkeys(w for t in spoken for w in unread(t, {**extra, **self.say})))
        if lack:
            self.issues.append(f"这些英文没有读法，机器人会逐个字母念，请在“读法”表里补中文念法：{'、'.join(lack[:12])}")

    @staticmethod
    def _ok(r) -> bool:
        return (r.get("已核实") or "否").casefold() in YES

    def _pid(self, text):
        """货位和带到点位既可以填编号，也可以直接填中文名。"""
        text = (text or "").strip()
        if not text or text in self.points:
            return text
        want = clean(text)
        return next((k for k, names in self.called.items() if want in map(clean, names)), text)

    def _called(self) -> dict[str, list[str]]:
        """每个点位的全部叫法：名字、店方填的叫法，再配上常见的叫法。店方填过的归店方那个点。"""
        out = {k: [p["name"], *p.get("aliases", [])] for k, p in self.points.items()}
        taken = {n for names in out.values() for n in names}
        for k, p in self.points.items():
            if p.get("kind") in ("way", "hidden"):
                continue
            for like, words in L.POINT_ALSO.items():
                if re.search(like, p["name"]):
                    more = [w for w in words.split() if w not in taken]
                    out[k] += more
                    taken.update(more)
        return out

    def _link(self):
        said: dict[str, list] = {}  # 同一类问题并成一句，几百款时也看得完
        for i in self.items.values():
            i.spot = self._pid(i.spot)
            if self.points and i.spot not in self.points:
                if i.spot:
                    said.setdefault(f"货位“{i.spot}”不在点位表里，只能口头指引", []).append(i.sku)
                guess = "" if i.spot else self._area(i)
                if guess:
                    said.setdefault(f"没填货位，先按品类带到{self.points[guess]['name']}，请核对", []).append(i.sku)
                elif not i.spot:
                    said.setdefault("没填货位，只能口头指引", []).append(i.sku)
                i.spot = guess
            bad = [m for m in i.match if m not in self.items]
            if bad:
                self.issues.append(f"商品 {i.sku} 的搭配款号不存在：{'、'.join(bad)}")
                i.match = [m for m in i.match if m in self.items]
            if not i.sizes:
                said.setdefault("没有填尺码库存，机器人会说“余量请店员核实”", []).append(i.sku)
            if i.group == "其他":
                said.setdefault(f"品类“{i.category}”机器人不认识，顾客按品类问时找不到，请换成表里的品类", []).append(i.sku)
        for why, skus in said.items():
            self.issues.append(f"商品 {'、'.join(skus[:6])}{f' 等 {len(skus)} 款' if len(skus) > 6 else ''}：{why}")
        for group in (self.faqs, self.facilities, self.merchants):
            for f in group.values():
                f.point = self._pid(f.point)
                if f.point and self.points and f.point not in self.points:
                    self.issues.append(f"{f.key} 的带到点位“{f.point}”不存在，只能口头指引")
                    f.point = ""

    def _area(self, i) -> str:
        """没填货位时，看有没有唯一一个以这个品类命名的区。"""
        for word in dict.fromkeys((i.category, i.group)):
            hit = [k for k, p in self.points.items() if p.get("kind") not in ("way", "hidden") and any(word in n for n in self.called[k])]
            if len(hit) == 1:
                return hit[0]
        return ""

    @staticmethod
    def _short(i: Item) -> list[str]:
        """“驼色双面呢大衣”也允许只说“双面呢大衣”，不够独特时会多个款都命中。"""
        name = clean(i.name)
        out = set()
        for w in sorted(L.COLOR_WORD, key=len, reverse=True):
            if len(w) >= 2 and name.startswith(w):
                name = name[len(w) :]
                out.add(name)
                break
        return [n for n in out if len(n) >= 4 and n not in L.CATEGORY_WORD]

    def _places(self):
        out = []
        for pid, p in self.points.items():
            if p.get("kind") not in ("way", "hidden"):
                out.append((pid, self.called[pid]))
        out += [(f"设施:{f.key}", f.names) for f in self.facilities.values()]
        out += [(f"商户:{f.key}", f.names) for f in self.merchants.values()]
        named = {n for _, names in out for n in names}
        # 店方没填的设施也要听得懂，才能诚实回答“暂时没有资料”
        for k, words in L.FACILITY.items():
            if k in self.facilities:
                continue
            shop = next((f for f in self.merchants.values() if k in tables.split(f.extra.get("业态", ""))), None)
            out.append((f"商户:{shop.key}" if shop else f"未知:{k}", [w for w in (k, *words.split()) if w not in named]))
        return out

    def with_site(self, site) -> KB:
        """资料不变，换一套点位。"""
        return KB(self.raw, site, self.source, self.demo)

    # ---- 查询 ----
    def on_sale(self) -> list[Item]:
        return [i for i in self.items.values() if i.on]

    def place_name(self, pid: str) -> str:
        return self.points.get(pid, {}).get("name", pid.split(":")[-1])

    def summary(self) -> str:
        return f"商品{len(self.on_sale())}款、问答{len(self.faqs)}条、设施{len(self.facilities)}处、商户{len(self.merchants)}家、活动{len(self.promos)}个"


def load(folder: Path, site=None) -> KB:
    """目录里放一个 店方资料.xlsx，或 商品.csv 等单张表；两样都有时单张表优先，每天只传一张 库存.csv 就行。"""
    folder = Path(folder)
    data: dict[str, list[dict]] = {}
    book = next((p for p in sorted(folder.glob("*.xlsx")) if not p.name.startswith("~$")), None)
    if book:
        data = {k: v for k, v in tables.read_xlsx(book, KNOWN).items() if k in FILES}
    for name in FILES:
        p = folder / f"{name}.csv"
        if p.exists():
            data[name] = tables.read_csv(p, KNOWN if name in ("商品", "库存") else ())
    data = {k: _heads(k, v) for k, v in data.items()}
    data["商品"] = _goods(data.get("商品", []))
    if not data.get("商品"):
        raise FileNotFoundError(f"{folder} 里没有商品表")
    return KB(data, site, str(folder), demo=(folder / "示例资料.txt").exists())
