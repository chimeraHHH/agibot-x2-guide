"""Deterministic Chinese intent/slot extraction for the offline fixtures."""

from __future__ import annotations

import re
import unicodedata

from .facts import current

CATEGORIES = {
    "外套": "外套",
    "西装": "外套",
    "大衣": "外套",
    "风衣": "外套",
    "夹克": "外套",
    "包": "包",
    "鞋": "鞋",
    "衬衫": "衬衫",
    "半裙": "半裙",
    "裙子": "半裙",
    "针织": "针织衫",
}
COLOR = {
    "深色": "深色",
    "浅色": "浅色",
    "黑": "黑",
    "米白": "白",
    "白": "白",
    "蓝": "蓝",
    "灰": "灰",
    "红": "红",
    "粉": "粉",
    "棕": "棕",
    "米色": "米色",
    "绿": "绿",
    "紫": "紫",
}
DIGITS = {ch: n for n, ch in enumerate("零一二三四五六七八九")}
DIGITS.update({"两": 2, "〇": 0})
UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
LIMIT = r"(\d{1,6}|[零一二两三四五六七八九十百千万]+)"
BUY = ("帮我挑", "推荐", "买", "找件", "看看", "想要", "选一", "选个", "挑一", "挑个")
MOVE = ("带我", "带路", "领我", "领路", "带一下", "过去看看", "领一下", "出发去", "带去")
BUNDLE = ("再配", "搭配个", "再搭", "一起买", "加个", "再加", "总价", "总预算", "一共", "配一个")
CONFIRM = {
    "可以",
    "好的",
    "好",
    "好啊",
    "好呀",
    "对",
    "是的",
    "确认",
    "确认带路",
    "走",
    "走吧",
    "出发",
    "确认出发",
    "是",
    "带我去吧",
    "继续带路",
}
RESUME = {"继续", "恢复", "继续走", "恢复导引", "继续带路", "继续前进", "走吧", "可以走了"}
END = {"再见", "结束", "结束服务", "谢谢", "谢谢你", "不用了", "拜拜"}
STOP = ("不用带", "不用去了", "不想去", "不去了", "取消", "别带", "不要带", "停止带路", "算了")
WAIT = ("等一下", "等一等", "等我", "请停", "暂停", "停一下", "停下", "别走", "慢点", "停住")


def clean(text):
    text = unicodedata.normalize("NFKC", text).strip()
    return re.sub(r"[\s，,。！!?？、；~～]", "", text).casefold()


def has(text, words):
    return any(w in text for w in words)


def number(s):
    if s.isdigit():
        return int(s)
    total = 0
    unit = 1
    last = None
    zero = False
    for c in s:
        if c in UNITS:
            unit = UNITS[c]
            total += (last if last is not None else 1) * unit
            last, zero = None, False
        elif c in ("零", "〇"):
            zero = True
        else:
            last = DIGITS[c]
    if last is not None:
        total += last * (unit // 10 if not zero and unit >= 100 else 1)
    return total


def size_only(text):
    """A standalone size reply cannot imply a cut, color or new category."""
    return bool(
        re.fullmatch(
            r"(?:我|本人)?(?:平时|平常|通常|一般|大多)?(?:都)?(?:穿|是|要|穿的是|尺码是|的尺码是)?"
            r"(?:(?:xxl|xl|xs|s|m|l|3[5-9]|4[0-4])(?:码|号)?|[大中小]码)",
            text,
        )
    )


def budget_reply(text):
    """Only called while waiting for a combined purchase budget."""
    m = re.fullmatch(r"(?:大约|就|大概)?" + LIMIT + r"(?:元|块钱|块|左右|以内)?(?:吧|好了)?", text)
    return number(m[1]) if m else None


NEGATIVE_COLOR = re.compile(
    r"(?:不要|不喜欢|不考虑|不想要?|不选|不穿|别要|去掉|排除|除了|不要再|别推荐)(?:穿|看|买|选|推荐|那件|那款)?"
    r"(" + "|".join(map(re.escape, COLOR)) + r")色?"
)


def constraints(text):
    out = {}
    budget = re.search(
        r"(?:不超过|不能超过|最多(?:花|出)?|预算(?:改成|改到|是|在|为|到)?|上限|不超|低于|不到|控制在|改到|改成|共计|总价|不高于|不多于|别超(?:过)?|只(?:想|能)?花|我只有|手头只有)"
        + LIMIT
        + r"(?![0-9零一二两三四五六七八九十百千万件个双码号])",
        text,
    ) or re.search(LIMIT + r"(?:元|块钱|块|以内|以下|左右|封顶|之内|内)", text)
    if budget:
        out["budget"] = number(budget[1])
        if has(text, ("低于", "不到")):
            out["budget"] -= 1
    excluded = [COLOR[m[1]] for m in NEGATIVE_COLOR.finditer(text)]
    if excluded:
        out["excluded_colors"] = sorted(set(excluded))
    for key, values in (("category", CATEGORIES), ("color", COLOR)):
        source = NEGATIVE_COLOR.sub("", text) if key == "color" else text
        match = next((v for k, v in values.items() if k in source), None)
        if match:
            out[key] = match
    for k, choices in [
        ("fit", ["宽松", "修身", "直筒", "平底"]),
        ("occasion", ["面试", "通勤", "旅行"]),
    ]:
        value = next((w for w in choices if w in text), None)
        if value:
            out[k] = value
    size = re.search(r"(?<![a-z0-9])(xxl|xl|xs|s|m|l|3[5-9]|4[0-4])(?:码|号|$)(?![a-z0-9])", text)
    if size:
        out["size"] = size[1].upper()
    for token, label in (("中码", "M"), ("大码", "L"), ("小码", "S")):
        if token in text:
            out["size"] = label
    return out


def color_ok(color, value):
    if value == "深色":
        return has(color, ("藏青", "黑", "深"))
    if value == "浅色":
        return has(color, ("浅", "米", "白"))
    return value in color or value == "蓝" and color == "藏青"


def rank(items, slots, reachable):
    candidates = []
    for g in items:
        if (
            not current(g)
            or g["stock"] == "sold_out"
            or g["price"] > slots.get("budget", float("inf"))
            or slots.get("category", g["category"]) != g["category"]
            or ("color" in slots and not color_ok(g["color"], slots["color"]))
            or any(color_ok(g["color"], v) for v in slots.get("excluded_colors", []))
            or ("size" in slots and g["sizes"] and slots["size"] not in g["sizes"])
            or slots.get("fit", g["fit"]) != g["fit"]
        ):
            continue
        candidates.append(g)
    # Keep an unverified item only when the catalog has no confirmed sample alternative.
    known = [g for g in candidates if g["stock"] != "unknown"]
    return sorted(
        known or candidates,
        key=lambda g: (
            g["stock"] == "unknown",
            slots.get("occasion") not in g["tags"],
            not reachable(g["point"]),
            g["price"],
            g["sku"],
        ),
    )[:2]


def brief(item):
    caution = "，库存待核实" if item["stock"] == "unknown" else ""
    return f"{item['name']}（{item['sku']}）{item['price']} 元，{item['feature']}{caution}"


def find_sku(text, items):
    return next(
        (
            g
            for g in items
            if g["name"] in text
            or re.search(r"(?<![a-z0-9])" + re.escape(g["sku"].lower()) + r"(?![a-z0-9])", text)
        ),
        None,
    )


def ordinal(text):
    if has(text, ("第二", "第2", "后者", "后一件", "后面那件")):
        return 1
    if has(text, ("第一", "第1", "前者", "前一件", "前面那件")):
        return 0
    return None


def topic(text, faq):
    hits = [row for row in faq["items"] if has(text, [k.casefold() for k in row["keys"]])]
    if len(hits) > 1 and has(text, ("anna", "abigal", "武昌万象城")):
        hits = [row for row in hits if row["id"] != "store"]
    return hits


def locations(text):
    # A named origin must not silently override an explicit destination.
    if "从" in text:
        pair = re.split(r"(?:带我去|领我去|到|前往|去)", text.split("从", 1)[1], maxsplit=1)
        if len(pair) == 2:
            text = pair[1]
    hits = []
    for dest, words in (
        ("S0", ("入口", "门口", "迎宾点", "服务点", "s0")),
        ("S1", ("服饰区", "衣服区", "服装区", "外套区", "s1")),
        ("S2", ("鞋包区", "包包区", "鞋区", "s2")),
    ):
        if has(text, words[:-1]) or re.search(r"(?<![a-z0-9])" + words[-1] + r"(?![a-z0-9])", text):
            hits.append(dest)
    return hits


def ticket_type(text):
    # “面试穿的外套” is an occasion, not a try-on request.
    text = text.replace("面试穿", "面试用")
    if has(text, ("机器人坏", "机器故障", "屏幕坏", "设备", "机器坏", "机器人出问题", "麦克风坏")):
        return "设备"
    if has(
        text,
        (
            "试穿",
            "质量",
            "吊牌",
            "退货",
            "换货",
            "破损",
            "售后",
            "瑕疵",
            "查货",
            "查库存",
            "查尺码",
        ),
    ):
        return "商品"
    if has(
        text,
        (
            "人工",
            "转接",
            "投诉",
            "找店员",
            "叫店员",
            "找导购",
            "联系店员",
            "请店员",
            "服务问题",
            "丢了",
            "失物招领",
        ),
    ):
        return "服务"
    return None
