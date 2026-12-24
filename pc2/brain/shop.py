"""导购算法：条件过滤、打分、放宽、搭配、比较。所有理由都来自商品表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

from . import lexicon as L
from .text import join, yuan

WEIGHT = {"occasion": 3.0, "style": 2.0, "effect": 2.0, "material": 2.0, "warm": 1.5, "fit": 1.5, "feature": 1.5, "season": 1.0}
TAG_SAY = {
    "通勤": "上班能穿", "正式": "正式场合得体", "约会": "约会好看", "宴会": "宴会撑得住", "聚会": "聚会亮眼", "旅行": "出门方便",
    "日常": "平时好搭", "节日": "过节喜庆", "见长辈": "见长辈大方", "冬": "冬天能穿", "保暖": "保暖", "轻薄": "轻便",
    "舒适": "走路舒服", "容量大": "能装", "显瘦": "显瘦", "显高": "显高", "显白": "显气色", "显年轻": "减龄",
}
# 主件 → 适合一起搭的大类（按优先顺序）
PARTNER = {
    "外套": ("上衣", "裤子", "裙子", "鞋子", "配饰", "包包"),
    "上衣": ("裤子", "裙子", "外套", "鞋子", "饰品"),
    "裙子": ("外套", "鞋子", "饰品", "包包", "上衣"),
    "裤子": ("上衣", "外套", "鞋子", "包包"),
    "套装": ("上衣", "鞋子", "包包", "饰品"),
    "鞋子": ("裤子", "裙子", "外套", "包包"),
    "包包": ("外套", "裙子", "鞋子", "饰品"),
    "饰品": ("裙子", "上衣", "外套"),
    "配饰": ("外套", "上衣", "包包"),
}
PARTNER_OF = {"连衣裙": ("外套", "鞋子", "饰品", "包包", "配饰")}  # 细类有特殊搭法的优先
SHOE, ONE = "鞋子", ("包包", "饰品", "配饰")


@dataclass
class Pick:
    item: object
    score: float = 0
    hits: list = field(default_factory=list)
    miss: dict = field(default_factory=dict)


@dataclass
class Result:
    picks: list = field(default_factory=list)
    relaxed: list = field(default_factory=list)  # 放宽了哪些条件，要讲给顾客听


def size_fits(item, size: str | None) -> bool:
    """顾客报的是衣服码时不拿去卡鞋子，反之亦然。"""
    if size == "均码":
        return size in item.sizes
    return bool(size) and (item.group == SHOE) == size[:2].isdigit() and item.group not in ONE


class Shop:
    def __init__(self, kb, stock=None):
        self.kb = kb
        self.stock = stock or (lambda sku, size=None: kb.items[sku].stock(size))

    # ---- 过滤 ----
    def _category(self, i, want):
        cats = want.get("category")
        if any(c in (i.category, i.group) for c in want.get("no_category", ())):
            return False
        return not cats or any(c == i.category or c == i.group or (c in L.CATEGORY and L.group_of(i.category) == c) for c in cats)

    def _excluded(self, i, want):
        small, big = ("小巧" in want.get("feature", ())), "容量大" in want.get("feature", ())
        if small != big and ("容量大" if small else "小巧") in i.tags.get("feature", ()) and ("小巧" if small else "容量大") not in i.tags.get("feature", ()):
            return True  # 要小包就不推大包
        return bool(set(i.colors) & set(want.get("no_color", ()))) or any(set(i.tags.get(k, ())) & set(want.get("no_" + k, ())) for k in ("style", "material", "fit"))

    def _has_size(self, i, want):
        size = want.get("size")
        if not size_fits(i, size):
            return self.stock(i.sku) != 0
        q = self.stock(i.sku, size)
        return q is None or q > 0

    def _budget(self, i, want, slack=1.0):
        top = want.get("budget", {}).get("max")
        return top is None or i.now <= top * slack

    def _score(self, i, want) -> Pick:
        p = Pick(i, i.rank * 0.3)
        for key, w in WEIGHT.items():
            for tag in want.get(key, ()):
                if tag in i.tags.get(key, ()):
                    p.score += w
                    p.hits.append(tag)
        if "正式" in want.get("occasion", ()) and "正式" not in i.tags.get("occasion", ()) and "通勤" in i.tags.get("occasion", ()):
            p.score += 1.0  # 没有专门的正装时，上班穿的也说得过去
        if set(want.get("color", ())) & set(i.colors):
            p.score += 3
            p.hits.append("color")
        whom = want.get("whom", [])
        if "妈妈" in whom:
            p.score += 1.5 * bool({"见长辈", "节日"} & set(i.tags.get("occasion", ()))) + 1.0 * ("保暖" in i.tags.get("warm", ()))
        gift = whom and whom != ["自己"]
        if gift and i.group in ("配饰", "饰品", "包包"):
            p.score += 1.2  # 送礼不挑尺码的更稳妥
        elif not gift and not want.get("category") and i.group in ("外套", "裙子", "套装", "上衣"):
            p.score += 1.6  # 没说品类时先看主件，不先推小件
        low, top = want.get("budget", {}).get("min"), want.get("budget", {}).get("max")
        if low and i.now < low:
            p.score -= 2.5
        if top and not low:
            p.score += 0.8 * min(1.0, i.now / top)  # 不要在千元预算里总推最便宜的
        if i.sale is not None:
            p.score += 0.4
        if want.get("cheap"):  # 顾客说想便宜点：同类里越便宜越靠前
            dear = max((x.now for x in self.kb.on_sale() if x.group == i.group), default=i.now)
            p.score += 4 * (1 - i.now / dear)
        return p

    def _miss(self, i, want) -> dict:
        """没满足哪些硬条件，差多少。"""
        out, top, colors = {}, want.get("budget", {}).get("max"), want.get("color", [])
        if top and i.now > top:
            out["budget"] = i.now - top
        if colors and not set(i.colors) & set(colors):
            out["color"] = any(c in L.NEAR_COLOR.get(w, ()) for w in colors for c in i.colors)
        if not self._has_size(i, want):
            out["size"] = want.get("size")
        return out

    def find(self, want: dict, exclude=(), limit=2) -> Result:
        """先找全部符合的；没有就按“差得最少”给出最接近的，并标明差在哪。"""
        base = [i for i in self.kb.on_sale() if i.sku not in exclude and self._category(i, want) and not self._excluded(i, want) and self.stock(i.sku) != 0]
        exact = [i for i in base if not self._miss(i, want)]
        if exact:
            return Result(self._diverse([self._score(i, want) for i in exact], limit))
        cats = want.get("category")
        if not base:
            near = [n for c in cats or () for n in L.NEAR_CATEGORY.get(c, ())]
            if near:
                r = self.find({**{k: v for k, v in want.items() if k != "narrow"}, "category": near}, exclude, limit)
                if r.picks:
                    return Result(r.picks, ["category", *r.relaxed])
            wider = sorted({L.group_of(c) for c in cats or ()} - {"其他"})
            if wider and wider != sorted(cats):
                r = self.find({**want, "category": wider}, exclude, limit)
                return Result(r.picks, ["category", *r.relaxed])
            return Result()
        top = want.get("budget", {}).get("max")
        ranked = []
        for i in base:
            miss = self._miss(i, want)
            cost = 4 * miss.get("budget", 0) / (top or 1) + {True: 1.0, False: 2.0, None: 0}[miss.get("color")] + 2.5 * ("size" in miss)
            p = self._score(i, want)
            p.miss = miss
            ranked.append((cost - 0.15 * p.score, i.now, i.sku, p))
        ranked.sort(key=lambda r: r[:3])
        picks = [ranked[0][3]]
        # 第二款换一种取舍，例如一款守预算、一款守颜色
        other = next((r[3] for r in ranked[1:] if set(r[3].miss) != set(picks[0].miss)), None)
        if limit > 1 and other:
            picks.append(other)
        return Result(picks, sorted({k for p in picks for k in p.miss}))

    @staticmethod
    def _diverse(picks, limit):
        """第一款选最匹配的；后面的款式要有区别，顾客才好做比较。"""
        picks.sort(key=lambda p: (-p.score, p.item.now, p.item.sku))
        out = picks[:1]
        while len(out) < limit and len(out) < len(picks):
            rest = [p for p in picks if p not in out]

            def gain(p):
                same = sum((p.item.category == o.item.category) * 0.4 + bool(set(p.item.colors) & set(o.item.colors)) * 0.5 + (abs(p.item.now - o.item.now) < 0.1 * o.item.now) * 0.3 for o in out)
                return p.score - same

            out.append(max(rest, key=lambda p: (gain(p), -p.item.now, p.item.sku)))
        return out

    # ---- 说法 ----
    def reasons(self, pick: Pick, want: dict, most=2, said=()) -> str:
        """推荐理由。said 是开场已复述过的条件，不再重复，改讲新的卖点。"""
        i, out = pick.item, []
        say = {**TAG_SAY, "通勤": "上班能用", "冬": "冬天能用"} if i.group in ONE else TAG_SAY
        for tag in pick.hits:
            if tag in said:
                continue
            if tag in say and say[tag] not in out:
                out.append(say[tag])
            elif tag not in ("color",) and tag not in TAG_SAY and tag not in out:
                out.append(tag)
        if said and len(out) < most:
            out += [say[t] for k in ("effect", "warm", "feature") for t in i.tags.get(k, ()) if t in say and t not in said and say[t] not in out]
        out = out[:most]
        size = want.get("size")
        if size_fits(i, size):
            q = self.stock(i.sku, size)
            if q and "size" not in pick.miss:
                out.append(f"有{size}码")
        if not out:
            extra = [say[t] for k in ("effect", "warm", "feature", "occasion") for t in i.tags.get(k, ()) if t in say]
            out = extra[:most]
        return "，".join(out[: most + 1])

    def price(self, i) -> str:
        return f"活动价{yuan(i.sale)}，原价{yuan(i.price)}" if i.sale is not None and i.sale < i.price else yuan(i.price)

    def stock_say(self, i, size=None) -> str:
        if size and size_fits(i, size):
            q = self.stock(i.sku, size)
            if size not in i.sizes and i.sizes:
                return f"这款没有{size}码，有{join(i.available())}"
            if q is None:
                return f"{size}码的余量要请店员核实"
            if q == 0:
                left = [s for s in i.sizes if self.stock(i.sku, s) != 0]
                return f"{size}码暂时没有了" + (f"，还有{join(left)}码" if left else "")
            return f"{size}码有货" + ("，只剩最后一件" if q == 1 else "")
        q = self.stock(i.sku)
        if q is None:
            return "余量要请店员核实"
        if q == 0:
            return "目前缺货"
        left = [s for s in i.sizes if self.stock(i.sku, s) != 0]
        return "有现货" if left == ["均码"] else f"目前有{join(left)}码"

    def substitutes(self, item, want: dict, limit=1) -> list[Pick]:
        """缺货替代：同大类、尺码有货、价格和用途接近。"""
        w = {"category": [item.group], "size": want.get("size"), "no_color": want.get("no_color", [])}
        out = []
        for i in self.kb.on_sale():
            if i.sku == item.sku or not self._category(i, w) or self._excluded(i, w) or not self._has_size(i, w):
                continue
            same = sum(len(set(i.tags.get(k, ())) & set(item.tags.get(k, ()))) for k in ("occasion", "style", "effect", "warm"))
            top = want.get("budget", {}).get("max")
            score = same + 2.0 * (i.category == item.category) + 1.5 * bool(set(i.colors) & set(item.colors)) - 4 * abs(i.now - item.now) / max(item.now, 1) - (6 if top and i.now > top else 0)
            hits = [t for k in ("occasion", "effect", "warm") for t in i.tags.get(k, ()) if t in item.tags.get(k, ())]
            out.append(Pick(i, score, hits))
        return sorted(out, key=lambda p: (-p.score, p.item.sku))[:limit]

    # ---- 比较 ----
    def compare(self, a, b, want: dict, asked=()) -> tuple[str, object | None]:
        """返回 (讲解, 更推荐的一款)。不同品类也能比：看用途和花费。asked 是顾客点名要比的方面。"""
        parts, warmth = [], {i.sku: 2 * ("羽绒" in i.tags.get("material", ())) + ("保暖" in i.tags.get("warm", ())) for i in (a, b)}
        for tag in asked:
            has = [i for i in (a, b) if any(tag in v for v in i.tags.values())]
            if tag == "保暖" and warmth[a.sku] != warmth[b.sku]:
                parts.append(f"论保暖，{max((a, b), key=lambda i: warmth[i.sku]).name}更强")
                continue
            word = TAG_SAY.get(tag, tag)
            if len(has) == 1:
                parts.append(f"论{tag}，选{has[0].name}")
            elif has:
                parts.append(f"两款都{'' if word.startswith(('显', '保', '减')) else '是'}{word}")
        if a.now != b.now:
            lo, hi = sorted((a, b), key=lambda i: i.now)
            parts.append(f"{lo.name}便宜{yuan(hi.now - lo.now)}")
        else:
            parts.append(f"两款都是{yuan(a.now)}")
        for i, o in ((a, b), (b, a)):
            mine = [TAG_SAY.get(t, t) for k in ("effect", "warm", "feature", "occasion", "fit") for t in i.tags.get(k, ()) if t not in o.tags.get(k, ())][:2]
            text = "、".join(mine)
            if i.material:
                text += ("，" if text else "") + f"材质是{i.material.replace(' ', '加')}"
            if text:
                parts.append(f"{i.name}{text}")
        sa, sb = self._score(a, want), self._score(b, want)
        for i, s in ((a, sa), (b, sb)):
            top = want.get("budget", {}).get("max")
            if top and i.now > top:
                s.score -= 5
            if want.get("size") and size_fits(i, want["size"]) and self.stock(i.sku, want["size"]) == 0:
                s.score -= 5
            if "保暖" in want.get("warm", ()):
                s.score += warmth[i.sku]
        best = None
        told = set(want) - {"category", "no_category", "said", "qty"}  # 顾客还没说过看重什么，就不替TA拿主意
        if told and abs(sa.score - sb.score) >= 1:
            best = a if sa.score > sb.score else b
            why = self.reasons(sa if best is a else sb, want, 1)
            parts.append(f"按您刚才说的，我更建议{best.name}" + (f"，{why}" if why else ""))
        return "。".join(parts) + "。", best

    # ---- 搭配 ----
    def _harmony(self, a, b) -> float:
        if set(a.colors) & set(b.colors):
            return 0.6 if set(a.colors) & set(L.NEUTRAL) else 0.2
        neutral = bool(set(a.colors) & set(L.NEUTRAL)) + bool(set(b.colors) & set(L.NEUTRAL))
        return (0.0, 0.8, 1.0)[neutral] if neutral else -1.0

    def _pair(self, a, b) -> float:
        tags = sum(0.8 * len(set(a.tags.get(k, ())) & set(b.tags.get(k, ()))) for k in ("occasion", "style"))
        season = set(a.tags.get("season", ())) & set(b.tags.get("season", ()))
        return 2.5 * (b.sku in a.match or a.sku in b.match) + min(tags, 2.4) + self._harmony(a, b) + (0.5 if season else -0.5)

    def match(self, main: list, want: dict, groups=None, total: int | None = None, count=1) -> list:
        """给已选的主件找搭配。total 是整套总预算（含主件）。返回商品列表，凑不出返回空。"""
        have = {i.group for i in main}
        spare = None if total is None else total - sum(i.now for i in main)
        order = groups or [g for g in PARTNER_OF.get(main[0].category, PARTNER.get(main[0].group, ())) if g not in have]
        cands = []
        for i in self.kb.on_sale():
            if i.group in have or i in main or self._excluded(i, want) or not self._has_size(i, want):
                continue
            if groups and not any(g in (i.group, i.category) for g in groups):
                continue
            if not groups and i.group not in order:
                continue
            if spare is not None and i.now > spare:
                continue
            if groups and want.get("color") and not set(want["color"]) & set(i.colors):
                continue
            score = sum(self._pair(m, i) for m in main) / len(main) + self._score(i, want).score * 0.7
            if not groups:
                score -= 0.5 * order.index(i.group)
            cands.append((score, i))
        cands.sort(key=lambda c: (-c[0], c[1].now, c[1].sku))
        if count == 1:
            return [cands[0][1]] if cands else []
        chosen, left = [], spare
        for _, i in cands:
            if i.group in {c.group for c in chosen} or (left is not None and i.now > left):
                continue
            if {"裤子", "裙子"} & {i.group} and {"裤子", "裙子", "套装"} & ({c.group for c in chosen} | have):
                continue
            worn = [*main, *chosen]  # 连衣裙自带上身，不再配毛衣衬衫
            if i.category == "连衣裙" and any(c.group == "上衣" for c in worn) or i.group == "上衣" and any(c.category == "连衣裙" for c in worn):
                continue
            chosen.append(i)
            left = None if left is None else left - i.now
            if len(chosen) == count:
                break
        return chosen

    def look(self, want: dict, total: int | None = None) -> list:
        """从零配一身：先定主件，再配两件，整套不超预算。"""
        w = {k: v for k, v in want.items() if k not in ("category", "budget", "color")}
        color = want.get("color", [])
        anchors = []
        for i in self.kb.on_sale():
            if i.group not in ("外套", "裙子", "套装") or self._excluded(i, w) or not self._has_size(i, w) or (total and i.now > total * 0.8):
                continue
            s = self._score(i, w).score + (2 if set(color) & set(i.colors) else 0)
            anchors.append((s, i))
        anchors.sort(key=lambda a: (-a[0], a[1].now, a[1].sku))
        best, best_score = [], -1e9
        for s, a in anchors[:5]:
            rest = self.match([a], w, None, total, 2)
            score = 1.5 * s + sum(self._pair(a, r) + 0.7 * self._score(r, w).score for r in rest) + 3 * len(rest)
            if rest and score > best_score:
                best, best_score = [a, *rest], score
        return best

    def bundle(self, wants: list[dict], total: int | None) -> list:
        """顾客点名多个品类和一个总预算时，枚举组合选总分最高且不超预算的一组。"""
        pools = []
        for w in wants:
            w = {k: v for k, v in w.items() if k != "budget"}
            words = [x for x in w.get("said", ()) if x not in L.CATEGORY]
            hits = [self._score(i, w) for i in self.kb.on_sale() if self._category(i, w) and not self._excluded(i, w) and self._has_size(i, w) and (not w.get("color") or set(i.colors) & set(w["color"]))]
            named = [p for p in hits if p.item.sku in w.get("skus", ()) or any(x in p.item.name + "".join(p.item.alias) for x in words)]
            hits = named or hits  # 点名“百褶裙”就只在百褶裙里挑
            hits.sort(key=lambda p: (-p.score, p.item.now, p.item.sku))
            cheap = sorted(hits, key=lambda p: p.item.now)[:4]
            pools.append(list({p.item.sku: p for p in hits[:8] + cheap}.values()))
        best, best_score, many = [], -1e9, [w.get("qty", 1) for w in wants]
        for combo in product(*pools):
            items = [p.item for p in combo]
            if len({i.sku for i in items}) < len(items) or (total and sum(i.now * q for i, q in zip(items, many)) > total):
                continue
            score = sum(p.score for p in combo) + sum(self._pair(a, b) for n, a in enumerate(items) for b in items[n + 1 :])
            if score > best_score:
                best, best_score = items, score
        return best


def suggest_size(height: int | None, weight: int | None, fit=()) -> str | None:
    """按身高体重（斤）给衣服尺码参考。只给建议，以试穿为准。"""
    if not weight:
        return {True: "S"}.get(bool(height and height < 156), "M" if height and height < 166 else "L" if height else None)
    table = ["XS", "S", "M", "L", "XL", "XXL"]
    n = next((k for k, top in enumerate((84, 100, 112, 124, 138)) if weight <= top), 5)
    if height:
        n += (height >= 170 and n <= 2) - (height < 155 and n >= 3)  # 高个子怕短，小个子怕长
    if "修身" in fit and weight in (99, 100, 111, 112, 123, 124):
        n += 1
    return table[max(0, min(5, n))]
