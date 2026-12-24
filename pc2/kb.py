"""店方资料：商品、问答、设施、商户、活动。唯一的事实来源，带版本、校验、热更新。

机器人说出的每个价格、库存、时间、位置都必须能指回这里的一行。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import tables
from .brain import lexicon as L
from .brain.nlu import NLU
from .brain.text import clean

FILES = {
    "商品": ("款号", "名称", "品类", "价格"),
    "问答": ("主题", "问法", "回答"),
    "设施": ("名称", "位置说明"),
    "商户": ("名称", "位置说明"),
    "活动": ("编号", "名称", "说明"),
    "读法": ("词", "读法"),
}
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
    y, m, d = (int(x) for x in re.findall(r"\d+", s)[:3])
    return date(y, m, d)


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
        self.source, self.demo, self.raw = source, demo, tables_
        self.loaded = datetime.now().isoformat(timespec="seconds")
        self.points = (site or {}).get("points", {})
        digest = hashlib.sha256(repr(sorted((k, [sorted(r.items()) for r in v]) for k, v in tables_.items())).encode())
        self.version = digest.hexdigest()[:10]
        for name, need in FILES.items():
            for rec in tables_.get(name, []):
                missing = [k for k in need if not rec.get(k)]
                if missing:
                    self._bad(name, rec, "缺少" + "、".join(missing))
                    continue
                try:
                    getattr(self, "_add_" + {"商品": "item", "问答": "faq", "设施": "facility", "商户": "merchant", "活动": "promo", "读法": "say"}[name])(rec)
                except (ValueError, KeyError, TypeError) as e:
                    self._bad(name, rec, str(e))
        self._link()
        self._check_say((site or {}).get("say", {}))
        self.nlu = NLU(
            items=[(i.sku, [i.name, i.sku, *i.alias, *self._short(i)]) for i in self.items.values()],
            places=self._places(),
            topics=[(f.key, f.names) for f in self.faqs.values()],
            extra_categories={i.category for i in self.items.values()},
            hints=[(rule, key) for word, rule in L.TOPIC_HINT.items() for key in self.faqs if word in key],
        )

    # ---- 逐表解析 ----
    def _bad(self, table, rec, why):
        self.issues.append(f"{table}第{rec.get('_row', '?')}行：{why}")

    def _add_item(self, r):
        sku = r["款号"].upper()
        if sku in self.items:
            raise ValueError(f"款号 {sku} 重复")
        price = int(float(r["价格"]))
        sale = int(float(r["活动价"])) if r.get("活动价") else None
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
        return next((k for k, p in self.points.items() if want in (clean(p["name"]), *map(clean, p.get("aliases", [])))), text)

    def _link(self):
        for i in self.items.values():
            i.spot = self._pid(i.spot)
            if self.points and i.spot not in self.points:
                self.issues.append(f"商品 {i.sku} 的货位“{i.spot or '空'}”不在点位表里，只能口头指引")
                i.spot = ""
            bad = [m for m in i.match if m not in self.items]
            if bad:
                self.issues.append(f"商品 {i.sku} 的搭配款号不存在：{'、'.join(bad)}")
                i.match = [m for m in i.match if m in self.items]
            if not i.sizes:
                self.issues.append(f"商品 {i.sku} 没有填尺码库存，机器人会说“余量请店员核实”")
        for group in (self.faqs, self.facilities, self.merchants):
            for f in group.values():
                f.point = self._pid(f.point)
                if f.point and self.points and f.point not in self.points:
                    self.issues.append(f"{f.key} 的带到点位“{f.point}”不存在，只能口头指引")
                    f.point = ""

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
                out.append((pid, [p["name"], *p.get("aliases", [])]))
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
    """目录里放一个 店方资料.xlsx，或 商品.csv 等五张表。"""
    folder = Path(folder)
    data: dict[str, list[dict]] = {}
    book = next((p for p in sorted(folder.glob("*.xlsx")) if not p.name.startswith("~$")), None)
    if book:
        data = {k: v for k, v in tables.read_xlsx(book).items() if k in FILES}
    for name in FILES:
        p = folder / f"{name}.csv"
        if p.exists():
            data[name] = tables.read_csv(p)
    if not data.get("商品"):
        raise FileNotFoundError(f"{folder} 里没有商品表")
    return KB(data, site, str(folder), demo=(folder / "示例资料.txt").exists())
