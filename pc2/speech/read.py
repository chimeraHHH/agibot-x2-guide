"""播报文本 → 读法。合成模型对数字、尺码、符号处理不一，统一在这里转成汉字，换模型也不会漏读。"""

from __future__ import annotations

import re

D = "零一二三四五六七八九"
# 尺码按门店里最常见的说法念，中文音色念字母不稳定
SIZE = {"XS": "加小", "S": "小", "M": "中", "L": "大", "XL": "加大", "XXL": "加加大", "XXXL": "三个加大", "F": "均"}
LETTER = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "诶 必 西 弟 易 艾弗 吉 艾尺 爱 杰 开 艾欧 艾姆 恩 欧 皮 酷 阿 艾斯 替 优 微 达不留 艾克斯 歪 贼".split()))
# 合成模型念不出英文单词，会整个跳过，所以常用的都给中文读法；店方资料的“读法”表可以改和补
WORDS = {
    "ANNA ABIGAL": "安娜艾比盖尔", "URBAN REVIVO": "优阿", "HEYTEA": "喜茶", "APPLE PAY": "苹果支付", "POLO": "波罗", "OVERSIZE": "宽松版", "VINTAGE": "复古", "TENCEL": "天丝",
    "LOGO": "标志", "ONLY": "昂利", "ZARA": "飒拉", "MUJI": "无印良品", "UNIQLO": "优衣库", "STARBUCKS": "星巴克", "KFC": "肯德基", "WIFI": "无线网", "WI-FI": "无线网", "SALE": "特价",
    "SHOW": "秀", "PLUS": "加大", "FREE": "均", "SIZE": "尺码", "COACH": "蔻驰", "NIKE": "耐克", "ADIDAS": "阿迪达斯", "SPA": "水疗", "AMOLED": "屏", "APP": "应用", "CBD": "西必弟", "OK": "欧开",
}
MEASURE = "件条双款套个位米元块天次层只顶副对种折百千万人排间步分秒小时岁楼"


def integer(n: int, measure: bool = False) -> str:
    """整数的中文读法。measure：后面跟量词，单独的 2 念“两”。"""
    if n == 2 and measure:
        return "两"
    if n < 10:
        return D[n]
    out, s = "", str(n)
    if n >= 100000000:
        return "".join(D[int(c)] for c in s)
    if n >= 10000:
        head, tail = divmod(n, 10000)
        out = ("两" if head == 2 else integer(head)) + "万"
        return out + ("" if not tail else ("零" if tail < 1000 else "") + integer(tail))
    zero = False
    for i, c in enumerate(s):
        k, d = len(s) - 1 - i, int(c)
        if d == 0:
            zero = True
            continue
        if zero and out:
            out += "零"
        zero = False
        out += ("两" if d == 2 and k >= 2 else "" if d == 1 and k == 1 and not out else D[d]) + ["", "十", "百", "千"][k]
    return out


def digits(s: str, gap: str = "") -> str:
    return gap.join(D[int(c)] for c in s)


def _num(m):
    whole, frac, after = m[1], m[2], m[3] or ""
    if len(whole) > 1 and whole[0] == "0" or len(whole) > 8:
        return digits(whole) + after
    text = integer(int(whole), measure=not frac and after in MEASURE and after not in "楼层分")
    if after in "楼层" and int(whole) == 2:
        text = "二"
    return text + ("点" + digits(frac[1:]) if frac else "") + after


def _known(text, names):
    table = {**WORDS, **{k.upper(): v for k, v in (names or {}).items()}}
    for k in sorted(table, key=len, reverse=True):
        edge = ("(?<![A-Za-z])", "(?![A-Za-z])") if k.isascii() else ("", "")
        text = re.sub(edge[0] + re.escape(k).replace(r"\ ", r"\s*") + edge[1], lambda _, k=k: table[k], text, flags=re.I)
    return text


def unread(text: str, names: dict | None = None) -> list[str]:
    """没有读法的英文单词：机器人只能逐个字母念，要请店方补。"""
    return list(dict.fromkeys(w for w in re.findall(r"[A-Za-z]{4,}", _known(text, names))))


def reading(text: str, names: dict | None = None) -> str:
    """names：品牌、款名等专有读法，来自门店资料。"""
    t = _known(text, names)
    t = re.sub(r"(取货码|订单号|优惠码|领券码|券码|验证码|编号|电话|手机号)([是为：:]?\s*)(\d{3,})", lambda m: m[1] + m[2] + "，" + digits(m[3], "，"), t)
    t = re.sub(r"(?<![A-Za-z0-9])([A-Za-z]{1,3})(\d{2,6})(?!\d)", lambda m: "".join(LETTER[c] for c in m[1].upper()) + digits(m[2]).replace("一", "幺") + "，", t)  # 款号逐位念
    t = re.sub(r"(\d{1,2})[:：](\d{2})", lambda m: integer(int(m[1])) + "点" + ("" if m[2] == "00" else ("零" if m[2][0] == "0" else "") + integer(int(m[2])) + "分"), t)
    t = re.sub(r"(?<=[点分\d])\s*[-—~～至]+\s*(?=[\d一二三四五六七八九十])", "到", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", t)
    t = re.sub(r"(?<![A-Za-z])(X{0,3}L|XS|S|M|F|L)(?=码)", lambda m: SIZE.get(m[1].upper(), m[1]), t, flags=re.I)
    sizes = r"(?<![A-Za-z])(XXXL|XXL|XL|XS|S|M|L|F)(?![A-Za-z])"
    if re.search(r"[码号]", t):  # “S、M和L码”这类并列写法
        t = re.sub(sizes, lambda m: SIZE[m[1].upper()] + "码", t)
        t = re.sub(r"码码", "码", t)
    t = re.sub(r"(?<!\d)([1-9])([1-9])折", lambda m: D[int(m[1])] + D[int(m[2])] + "折", t)
    t = re.sub(r"第(\d+)", lambda m: "第" + integer(int(m[1])), t)
    t = re.sub(r"(\d+)(\.\d+)?([一-鿿])?", _num, t)
    t = re.sub(r"[A-Za-z]+", lambda m: "".join(LETTER[c] for c in m[0].upper()), t)
    t = re.sub(r"[，、](?=[，。、！？；])", "", t)
    return re.sub(r"\s+", " ", t).strip()


_END = re.compile(r"(?<=[。！？!?；;])")


def sentences(text: str, longest: int = 46) -> list[str]:
    """切成适合逐句合成的短句：先按句号，太长再按逗号。短碎片并到前一句。"""
    out: list[str] = []
    for s in filter(None, (x.strip() for x in _END.split(text))):
        if len(s) > longest:
            part = ""
            for piece in re.split(r"(?<=[，,、：:])", s):
                if part and len(part) + len(piece) > longest:
                    out.append(part)
                    part = ""
                part += piece
            s = part
        if s:
            if out and len(s) < 4 and len(out[-1]) + len(s) <= longest:
                out[-1] += s
            else:
                out.append(s)
    return out
