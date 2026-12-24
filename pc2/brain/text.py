"""中文口语的清洗与数字、金额解析。"""

from __future__ import annotations

import re
import unicodedata

DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")}
DIGIT.update({"两": 2, "俩": 2, "〇": 0, "幺": 1, "仨": 3})
CN_DIGIT = "零一二三四五六七八九"
UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}
CN = "零〇一二两三四五六七八九十百千万"
NUM = rf"(?:\d{{1,6}}(?:\.\d+)?|[{CN}]+)"

# 只删不影响意思的口头语，句中的“那个/这个”可能是指代，保留。
FILLER = re.compile(r"^(?:嗯+|呃+|额+|啊+|哦+|唉+|诶+|哎+|喂+|那个|就是说|就是|我想问一?下|请问一?下|请问|麻烦问一?下|问一?下|打扰一?下)+")
PUNCT = re.compile(r"[\s，,。.！!?？、；;:：~～…“”\"'‘’（）()《》<>【】\[\]\-—_/\\]+")


def clean(raw: str) -> str:
    """全角转半角、去标点和句首口头语。小数点和款号里的字母数字保留。"""
    text = unicodedata.normalize("NFKC", raw or "").casefold().strip()
    text = re.sub(r"(?<=\d)[,，](?=\d{3})", "", text)
    text = re.sub(r"(?<=\d)\.(?=\d)", "·", text)
    text = re.sub(rf"(?<=[\d{CN}])[\s,，、/](?=[\d{CN}])", "|", text)  # “1米6，98斤”不能粘成一个数
    text = re.sub(r"(?<=[a-z0-9])[\s,，、/\-]+(?=[a-z0-9])", "|", text)  # “D101 M码”、英文单词之间同理
    text = PUNCT.sub("", text).replace("·", ".")
    return FILLER.sub("", text) or text


def number(s: str) -> int | None:
    """一千二 → 1200，两百五 → 250，一万五 → 15000，十五 → 15。"""
    s = s.strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return int(float(s))
    if any(c not in CN and c not in DIGIT for c in s):
        return None
    if not any(c in UNIT for c in s):
        value = int("".join(str(DIGIT[c]) for c in s))
        return value
    total = section = 0
    last = None
    unit = 1
    zero = False
    for c in s:
        if c == "万":
            section = (section + (last or 0)) or 1
            total += section * 10000
            section, last, unit, zero = 0, None, 10000, False
        elif c in UNIT:
            unit = UNIT[c]
            section += (1 if last is None else last) * unit
            last, zero = None, False
        elif c in "零〇":
            zero = True
        else:
            last = DIGIT[c]
    if last is not None:
        section += last * (unit // 10 if unit >= 100 and not zero else 1)
    return total + section


_UNITS = r"(?:元钱|块钱|元|块|圆|rmb)?"
_PAIR = re.compile(r"([一二两三四五六七八九])([二两三四五六七八九])([十百千万])" + _UNITS)
_RANGE = re.compile(rf"({NUM}){_UNITS}(?:到|至|~|-)({NUM}){_UNITS}")
_LOOSE = {"千把": 1000, "百把": 100, "万把": 10000, "千来": 1000, "百来": 100, "上千": 1000, "上百": 100}
_BUDGET = [
    # 有明确上限说法
    (rf"(?:(?:不要|不能|别|莫|不想|不可以)超过?|不超过|最多花?|顶多|上限|不超|不高于|不多于|控制在|封顶|撑死){_UNITS}({NUM})", "max"),
    (rf"({NUM}){_UNITS}(?:以内|之内|以下|内|封顶|打止|里头|里面)", "max"),
    (rf"(?:低于|少于|不到|没到)({NUM})", "below"),
    (rf"({NUM}){_UNITS}(?:的|这个)?(?:预算|价位|搞定|够不够|够吗|(?:能|可以|够)?(?:配|搭)(?:一|个|整)*(?:套|身))", "max"),
    # 明确下限
    (rf"({NUM}){_UNITS}(?:以上|往上|起步|朝上)", "min"),
    (rf"(?:高于|不低于|至少|起码)({NUM}){_UNITS}(?!件|双|条|个|套|米|公分|厘米|斤)", "min"),
    # 预算、手里有多少
    (rf"(?:预算|总共|一共|总价|合计|加起来|拢共|只有|只能花|只想花|准备花|打算花|想花|花|出|带了)(?:就|只|大概|大约|差不多|改成|改到|调到|提到|加到|降到|是|在|为|到|有)*({NUM}){_UNITS}(?!件|双|条|个|套|米|公分|厘米|斤|码|号|岁|楼|点)", "max"),
    (rf"({NUM})(?:元钱|块钱|元|块|圆)(?:左右|上下|的样子|出头|多)?", "about"),
    (rf"({NUM}){_UNITS}(?:左右|上下|的样子|出头)(?!码|号)", "about"),
    (rf"({NUM}){_UNITS}的(?:(?:一|整)*(?:套|身)|(?!那|这).{{0,4}}(?:衣|裙|裤|鞋|包|外套|西装|围巾|帽))", "about"),
]
_BUDGET = [(re.compile(p), k) for p, k in _BUDGET]


def money(text: str) -> dict:
    """抽取预算，返回 {min,max}；没有就返回空。左右类放宽一成。"""
    m = re.search(rf"({NUM})([来多])(?:块|元)", text)
    if m and (number(m[1]) or 0) >= 50:  # “三百来块”是三百上下，“三百多块”不到四百
        v = number(m[1])
        unit = 10 ** (len(str(v)) - 1)
        return {"max": int(v * 1.1), "about": v} if m[2] == "来" else {"max": v + unit - 1, "about": v + unit // 3}
    for word, value in _LOOSE.items():
        text = text.replace(word, f"{value}")
    text = re.sub(r"(?<=\d)k(?![a-z0-9])", "000", text)
    text = re.sub(r"(?<!\d)(\d)(?=[百千万])", lambda m: CN_DIGIT[int(m[1])], text)  # “2千5”
    text = re.sub(r"(?<=[百千万])(\d)(?!\d)", lambda m: CN_DIGIT[int(m[1])], text)
    m = _PAIR.search(text)
    if m:
        u = UNIT[m[3]]
        lo, hi = DIGIT[m[1]] * u, DIGIT[m[2]] * u
        if u >= 100 and lo < hi:
            return {"min": lo, "max": hi}
    m = _RANGE.search(text)
    if m:
        lo, hi = number(m[1]), number(m[2])
        # “五到八百”里的五指五百
        if lo is not None and hi and lo < 10 <= hi:
            lo *= 10 ** (len(str(hi)) - 1)
        if lo and hi and 50 <= lo < hi:
            return {"min": lo, "max": hi}
    for pat, kind in _BUDGET:
        for m in pat.finditer(text):
            v = number(m[1])
            if v is None or v < 50:
                continue
            if kind == "below":
                return {"max": v - 1}
            if kind == "min":
                return {"min": v}
            if kind == "about":
                return {"max": int(v * 1.1), "about": v}
            return {"max": v}
    return {}


def count(s: str | None) -> int:
    n = number(s) if s else None
    return n if n and 0 < n < 100 else 1


def yuan(v: int | float) -> str:
    return f"{int(v)}元"


def join(items, last="和") -> str:
    items = [str(i) for i in items if i]
    if len(items) < 2:
        return "".join(items)
    return "、".join(items[:-1]) + last + items[-1]


def spoken(text: str) -> str:
    """播报前整理：去掉括号里的编号，避免合成音念出符号。"""
    text = re.sub(r"[（(][^（）()]*[）)]", "", text)
    text = re.sub(r"(\d+(?:\.\d+)?)%", r"百分之\1", text)
    text = text.replace("/", "、").replace("~", "到").replace("&", "和").replace("×", "乘")
    text = re.sub(r"([。！？])[。，；、]+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()
