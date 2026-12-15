"""Product and facility answers use a versioned fixture. No model invents facts."""

from __future__ import annotations

import re

from . import dialogue as d
from .facts import current

UNKNOWN = "样例资料中没有可靠答案，需要我帮您联系店员吗？"
NOTE = "尺码和余量需店员核实。"


def say(kind, text, **extra):
    return {"kind": kind, "text": text, **extra}


class Shop:
    def __init__(self, state, cfg, motion, single_turn=False):
        self.s = state
        self.cfg = cfg
        self.motion = motion
        self.single_turn = single_turn
        self.index = {g["sku"]: g for g in cfg["catalog"]["items"]}

    def reachable(self, target):
        return current(self.cfg["layout"]) and self.motion.plan(self.s["pose"], target) is not None

    def nearby(self, path):
        selected = self.index.get(self.s["selected"])
        category = selected["category"] if selected else self.s["slots"].get("category")
        return "".join(
            tip["description"]
            for tip in self.cfg["layout"].get("nearby", [])
            if tip["via"] in path and category in tip["categories"]
        )

    def propose(self, target):
        if not current(self.cfg["layout"]) or "lost" in self.s["locks"]:
            return say("unknown", "地图或当前位置待核实，暂时不能引导，请咨询店员。")
        s = self.s
        point = self.cfg["layout"]["points"][target]
        selected = self.index.get(s["selected"])
        subject = selected["name"] if selected and selected["point"] == target else point["name"]
        if not self.reachable(target):
            s["pending"] = None
            return say(
                "directions", f"去{point['name']}的路线未开放，不能自动带路。{point['hint']}。"
            )
        if not s["pose"]["edge"] and s["pose"]["node"] == target and not s["locks"]:
            s["phase"] = "arrived"
            return say(
                "here",
                f"您就在{point['name']}。" + (d.brief(selected) + "。" + NOTE if selected else ""),
            )
        s.update(phase="confirm", pending=target)
        intro = f"您选的是{subject}。" if selected else ""
        return say("proposal", intro + f"目的地是{point['name']}。确认由我带路吗？", target=target)

    def directions(self, target):
        s = self.s
        m = self.cfg["layout"]
        if "lost" in s["locks"] or not current(m):
            return say("unknown", "当前位置未核实。请先恢复定位，或联系店员。")
        point = m["points"][target]
        if not s["pose"]["edge"] and s["pose"]["node"] == target:
            return say("here", f"当前就在{point['name']}。")
        start = "通道中途" if s["pose"]["edge"] else m["points"][s["pose"]["node"]]["name"]
        tip = "需要我带路吗？" if self.reachable(target) else "此处仅提供方向指引。"
        if self.reachable(target):
            s.update(phase="confirm", pending=target)
        return say("directions", f"您目前在{start}。{point['hint']}。{tip}", target=target)

    def _facility(self, text, topic=None):
        faq = self.cfg["faq"]
        s = self.s
        choosing = s.get("choosing")
        s["choosing"] = None
        hits = d.topic(text, faq)
        if not hits and choosing:
            hits = [
                q
                for q in faq["items"]
                if q["id"] == choosing and any(d.has(text, opt["keys"]) for opt in q["options"])
            ]
        inferred = not hits and topic is not None
        if inferred:
            hits = [q for q in faq["items"] if q["id"] == topic]
        if not hits:
            return None
        if not current(faq):
            return say("unknown", UNKNOWN)
        if len(hits) > 1:
            return say("clarify", "您更想先了解哪一项？可以单独说目的地或问题。")
        match = hits[0]
        answer = match["answer"]
        if "options" in match:
            options = [opt for opt in match["options"] if d.has(text, opt["keys"])]
            if len(options) != 1:
                s["choosing"] = match["id"]
                places = "、".join(opt["name"] for opt in match["options"])
                return say("clarify", answer + "请确认您要去哪里，" + places + "？")
            match = {**match, "route": options[0]["route"]}
        if "route" in match:
            if "lost" in s["locks"] or not current(self.cfg["layout"]):
                return say("unknown", "暂时无法确认您的起点，请联系店员核对路线。")
            point = self.cfg["layout"]["points"][s["pose"]["node"]]
            if not s["pose"]["edge"]:
                answer = f"您在{point['name']}。" + answer
                if s["pose"]["node"] != "S0" and match["id"] not in ("checkout", "fitting"):
                    answer += "请先沿主通道返回入口。"
            else:
                answer = "您在店内通道中途，请先沿主通道回到入口。" + answer
            answer += match["route"]
            if d.has(text, d.MOVE):
                answer += "这里只能提供口头指引。"
        return say(
            "faq", answer, topic=match["id"], **({"semantic": "设施与问答"} if inferred else {})
        )

    def select(self, g, move):
        s = self.s
        if not current(g) or not current(self.cfg["catalog"]):
            s.update(selected=None, offers=[], basket=[])
            return say("unknown", "该商品资料已过期，无法核实价格和位置。请联系店员。")
        if g["stock"] == "sold_out":
            s.update(selected=None, offers=[], basket=[])
            s["slots"]["category"] = g["category"]
            return self.recommend(prefix="该款在样例中标记为缺货。")
        if move and g["price"] > s["slots"].get("budget", float("inf")):
            return say("clarify", "该款超过您给的预算，请先核对预算再选款。")
        s.update(selected=g["sku"], basket=[g["sku"]], clarifying=False)
        if move:
            return self.propose(g["point"])
        loc = self.cfg["layout"]["points"][g["point"]]["name"]
        place = f"。陈列在{loc}。" if current(self.cfg["layout"]) else "。货位待核实。"
        return say("product", d.brief(g) + place + NOTE, skus=[g["sku"]])

    def recommend(self, prefix=""):
        s = self.s
        hits = d.rank(self.index.values(), s["slots"], self.reachable)
        s.update(offers=[g["sku"] for g in hits], selected=None, basket=[])
        if not hits:
            return say(
                "none", prefix + "当前样例里没有全部符合的款式，您愿意调整预算或其他条件吗？"
            )
        items = "。".join(f"第{i}款，" + d.brief(g) for i, g in enumerate(hits, 1))
        return say("offer", prefix + items + "。" + NOTE + "想看哪一款？", skus=s["offers"])

    def bundle(self, inputs):
        s = self.s
        base = self.index.get(s["basket"][0] if s["basket"] else None)
        if not base or not current(base) or base["stock"] == "sold_out":
            return say("clarify", "请先选定一件主商品，再告诉我想搭配什么。")
        if "budget" in inputs:
            s["slots"]["budget"] = inputs["budget"]
        budget = s["slots"].get("budget")
        if budget is None:
            s["supplement"] = inputs
            return say("clarify", "两件合计的预算是多少？")
        s["supplement"] = None
        extra = {"category": inputs.get("category", "包"), "budget": budget - base["price"]}
        for k in ("color", "fit", "occasion", "size", "excluded_colors"):
            if k in inputs:
                extra[k] = inputs[k]
        hits = d.rank(
            [g for g in self.index.values() if g["sku"] != base["sku"]], extra, self.reachable
        )
        s.update(selected=base["sku"], basket=[base["sku"]], offers=[])
        if not hits:
            return say("none", f"总预算 {budget} 元内暂时配不齐两件，不建议超支。")
        g = hits[0]
        total = base["price"] + g["price"]
        if "unknown" in (base["stock"], g["stock"]):
            return say(
                "none",
                f"总预算 {budget} 元内没有库存明确的搭配。备选是{base['name']}和{g['name']}（{g['sku']}），合计 {total} 元，库存待核实。"
                + NOTE,
                total=total,
                skus=[base["sku"], g["sku"]],
                stock_check=True,
            )
        s.update(selected=g["sku"], basket=[base["sku"], g["sku"]], offers=[g["sku"]])
        return say(
            "bundle",
            f"{base['name']} {base['price']} 元，搭配{d.brief(g)}。合计 {total} 元。" + NOTE,
            total=total,
            skus=s["basket"],
        )

    def compare(self, ref=None):
        rows = [self.index[sku] for sku in self.s["offers"]]
        if len(rows) != 2 or any(not current(g) or g["stock"] == "sold_out" for g in rows):
            return say("clarify", "请先挑选两款有效商品，我就能帮您比较。")
        cheap, expensive = sorted(rows, key=lambda g: g["price"])
        difference = expensive["price"] - cheap["price"]
        if ref:
            match = [g for g in rows if g["fit"] == ref]
            if ref in ("第一", "第二"):
                match = [rows[int(ref == "第二")]]
            if ref in ("便宜", "贵") and difference:
                match = [cheap if ref == "便宜" else expensive]
            if len(match) == 1:
                return {**self.select(match[0], False), "semantic": "指代选款"}
            return say("clarify", "这两款无法按该条件区分。想看第一件还是第二件？")
        text = "。".join(d.brief(g) + "，" + g["fit"] + "版型" for g in rows)
        text += "。" + (f"{cheap['name']}便宜 {difference} 元。" if difference else "两款同价。")
        return say(
            "compare",
            text + NOTE,
            skus=self.s["offers"],
            difference=difference,
            semantic="商品比较",
        )

    def answer(self, text, meaning=None):
        meaning = meaning or {}
        s = self.s
        move = d.has(text, d.MOVE)
        destinations = d.locations(text)
        inputs = d.constraints(text)
        if s["supplement"] is not None:
            amount = d.budget_reply(text)
            if amount is not None:
                inputs = {"budget": amount}
        g = d.find_sku(text, self.index.values())
        # Supersede the outstanding offer on a changed intent. No delayed "yes"
        # may execute a previously discussed destination.
        s.update(phase="chat", pending=None)
        if d.has(
            text,
            (
                "政策",
                "报销",
                "退款期限",
                "几折能",
                "保证有",
                "肯定有",
                "银行卡",
                "手机号",
                "几点免费",
                "免费停车",
                "收费标准",
                "停车费",
                "收费吗",
                "价格保证",
                "天气",
                "汇率",
                "退换规则",
                "几折券",
                "积分",
                "加盟",
            ),
        ):
            return say("unknown", UNKNOWN)
        if d.has(text, ("停车", "车库", "车位")) and d.has(
            text, ("多少钱", "几块", "收钱", "免费", "收费", "费用", "价格", "计费")
        ):
            return say("unknown", UNKNOWN)
        if not g and re.search(r"(?<![a-z0-9])[a-z]\d{2,}(?![a-z0-9])", text):
            return say("unknown", "未找到这个款号，请核实编号或咨询店员。")
        if d.has(
            text,
            (
                "电话",
                "维修",
                "招聘要求",
                "店里招聘",
                "招聘吗",
                "招不招人",
                "几点免费",
                "充电费",
                "调价",
                "免单",
                "能退吗",
                "退换货期限",
                "营业到哪天",
            ),
        ):
            return say("unknown", UNKNOWN)
        facility = self._facility(text, meaning.get("topic") if not g and not inputs else None)
        if facility:
            return facility
        if len(destinations) > 1:
            return say("clarify", "您想先去哪个区域？请只说一个目的地。")
        if destinations:
            dest = destinations[0]
            if "category" in inputs:
                s["slots"]["category"] = inputs["category"]
            if s["selected"] and self.index[s["selected"]]["point"] != dest:
                s.update(selected=None, basket=[], offers=[])
            return self.propose(dest) if move else self.directions(dest)
        if not current(self.cfg["catalog"]):
            return say("unknown", "商品表已过期，暂不报价，请联系店员。")
        if self.single_turn:
            s.update(slots={}, basket=[], selected=None, offers=[], clarifying=False)
        extra = s.get("supplement")
        s["supplement"] = None
        if g:
            if "budget" in inputs:
                s["slots"]["budget"] = inputs["budget"]
            return self.select(g, move)
        if "budget" in inputs and (d.ordinal(text) is not None or meaning.get("reference")):
            s["slots"]["budget"] = inputs["budget"]
            if any(self.index[k]["price"] > inputs["budget"] for k in s["offers"]):
                s["slots"].update(inputs)
                return self.recommend(prefix="预算已更新，原候选中有超预算的款式。")
        if meaning.get("compare") or (meaning.get("reference") and d.ordinal(text) is None):
            return self.compare(meaning.get("reference"))
        additions = {k: v for k, v in meaning.get("fields", {}).items() if k not in inputs}
        # The model can supply an implied cut for layering, but a size alone
        # or an occasion is insufficient evidence of a preference for a cut.
        if "fit" in additions and not re.search(
            r"叠|松|宽|大一|肥|余量|藏肉|贴身|紧|多穿|多套|能穿|能套|打底|塞|厚|毛衣|自在|oversize|多加|层|廓形|合身|显瘦|收腰|跟高|鞋跟|版型",
            text,
        ):
            additions.pop("fit")
        if "excluded_colors" in inputs:
            additions.pop("color", None)
        inputs.update(additions)
        if not self.single_turn and extra is not None and "budget" in inputs:
            return self.bundle({**extra, **inputs})
        if re.search(r"第(?:[三四五六七八九十]|[3-9]|[0-9]{2,})", text):
            return say("clarify", "每次最多推荐两款，请确认款号。")
        idx = d.ordinal(text)
        if idx is not None or d.has(text, ("换一件", "换一款", "另一件", "下一款")):
            if idx is None:
                idx = int(bool(s["offers"]) and s["selected"] == s["offers"][0])
            if idx >= len(s["offers"]):
                return say("clarify", "请先确认商品，可以告诉我款号或想看的品类。")
            return self.select(self.index[s["offers"][idx]], move)
        if meaning.get("bundle") and s["basket"] and not d.has(text, d.BUNDLE):
            return {**self.bundle(inputs), "semantic": "搭配意图"}
        if d.has(text, d.BUNDLE) and (
            s["basket"] or d.has(text, ("再配", "再搭", "配一个", "加个"))
        ):
            return self.bundle(inputs)
        if d.has(text, ("带我回", "回去", "返回门口")):
            return self.propose("S0")
        if not inputs and s["selected"]:
            if move:
                if text not in (
                    "带我去",
                    "带我看看",
                    "带我过去",
                    "领我去",
                    "请带路",
                    "带路",
                ) and not d.has(text, ("这款", "这件", "那款", "那件")):
                    return say("unknown", UNKNOWN)
                return self.propose(self.index[s["selected"]]["point"])
            if d.has(
                text, ("多少钱", "介绍", "库存", "价格", "有货", "尺码", "多少元", "这款", "这件")
            ):
                return self.select(self.index[s["selected"]], False)
        if d.has(text, ("不限", "都行", "随便", "无所谓", "不挑")) and s["clarifying"]:
            inputs = {"category": s["slots"].get("category", "外套")}
        if not inputs and not d.has(text, d.BUY) and "预算不限" not in text:
            if text in ("你好", "您好", "嗨", "hello"):
                return say("greet", "您好，想问路、挑衣服，还是需要店员帮忙？")
            return say("unknown", UNKNOWN)
        if "category" in inputs and s["slots"].get("category") not in (None, inputs["category"]):
            s.update(offers=[], clarifying=False, selected=None, basket=[])
            s["slots"] = {k: v for k, v in s["slots"].items() if k in ("budget", "occasion")}
        if "预算不限" in text:
            s["slots"].pop("budget", None)
        slots = s["slots"]
        if "excluded_colors" in inputs:
            if slots.get("color") in inputs["excluded_colors"]:
                slots.pop("color")
            inputs["excluded_colors"] = sorted(
                set(slots.get("excluded_colors", [])) | set(inputs["excluded_colors"])
            )
        if "color" in inputs:
            excluded = inputs.get("excluded_colors", slots.get("excluded_colors", []))
            if inputs["color"] in excluded:
                inputs["excluded_colors"] = [c for c in excluded if c != inputs["color"]]
        s["slots"].update(inputs)
        if not s["slots"].get("category"):
            s.update(offers=[], selected=None, basket=[])
            return say("clarify", "您想看外套、衬衫、裙子，还是鞋包？")
        if move and not any(k in inputs for k in ("color", "fit", "size", "budget", "occasion")):
            s.update(selected=None, offers=[], basket=[])
            return self.propose("S2" if inputs.get("category") in ("包", "鞋") else "S1")
        if (
            not self.single_turn
            and s["slots"]["category"] in ("外套", "衬衫", "半裙", "针织衫")
            and not s["clarifying"]
            and not s["offers"]
            and not {"size", "fit"}.intersection(s["slots"])
        ):
            s.update(offers=[], basket=[], selected=None, clarifying=True)
            return say("clarify", "您平时穿什么尺码，或喜欢哪种版型？不挑也可以。")
        s["clarifying"] = False
        result = self.recommend()
        if additions:
            result["semantic"] = "偏好补充"
            if result["kind"] == "offer":
                result["text"] = (
                    "按您提到的" + "、".join(additions.values()) + "来挑。" + result["text"]
                )
        return result
