"""多轮对话：听懂一句话，决定说什么、做什么。

输出 Reply：要说的话 + 要编排层执行的动作（带路、建单、转人工……）。
价格、库存、位置、时间只取自店方资料；没有依据就说不知道并转人工。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

from . import answer
from . import lexicon as L
from .nlu import Meaning
from .sense import CHAT
from .shop import ONE, SHOE, Shop, size_fits, suggest_size
from .text import NUM, join, number, yuan

SOFT = ("fit", "effect", "material", "occasion", "style", "season", "warm", "feature", "whom")
KEEP_ON_SWITCH = ("budget", "occasion", "whom", "no_color", "size", "season", "warm")
ASPECT = ("price", "stock", "size", "size_range", "material", "care", "why", "intro")
LADDER = ["XS", "S", "M", "L", "XL", "XXL", *map(str, range(33, 45)), "均码"]
# 店方资料里没有这个主题时，用来开口的说法
ABOUT = {"退换": "退换规则", "会员": "会员的事", "付款": "付款方式", "裤脚": "改衣服务", "调货": "调货和预留", "包装": "礼品包装", "拍照": "店里能不能拍照", "宠物": "宠物进店的规定", "品牌": "品牌资料"}
OTHERS = (("男装", r"男|老公|爸|父亲|儿子|公公|爷爷|外公|岳父|弟弟|哥哥"), ("童装", r"童|小孩|孩子|小朋友|宝宝|婴儿"), ("内衣", r"内衣|内裤|文胸|胸罩"), ("泳衣", r"泳"), ("睡衣", r"睡衣|家居服"), ("化妆品", r"化妆|护肤|香水"))


@dataclass
class Reply:
    text: str
    kind: str
    topic: str = "其他"
    skus: list = field(default_factory=list)
    do: list = field(default_factory=list)
    mood: str = "smile"
    gesture: str = ""

    def act(self, name, **kw):
        self.do.append({"act": name, **kw})
        return self


@dataclass
class Line:
    sku: str
    size: str | None = None
    qty: int = 1


class Dialog:
    def __init__(self, kb, stock=None, *, coupon=None, today=None, rng=None, robot="小安", store="本店", reach=None):
        self.kb, self.shop = kb, Shop(kb, stock)
        self.coupon = coupon or (lambda promo: "0000")  # 发券回调，返回券码
        self.today = today
        self.reach = reach or (lambda point: True)  # 现在能不能自己走到这个点位
        self.rng = rng or random.Random()
        self.robot, self.store = robot, store
        self.reset()

    def reset(self):
        self.want: dict = {}
        self.offers: list[str] = []
        self.focus: str | None = None
        self.seen: list[str] = []
        self.cart: list[Line] = []
        self.expect: dict | None = None
        self.last: Reply | None = None
        self.promo: str | None = None  # 已领取的活动编号
        self.order: dict | None = None  # 编排层回填 {"code":..,"state":..}
        self.here = "home"
        self.turns = self.misses = 0
        self.asked: set = set()
        self.test: dict = {}
        self.sizes: dict = {}  # wear / shoe
        self.plan: dict = {}  # 顾客给一组里每件说过的尺码、件数

    def update_kb(self, kb):
        """营业中更新资料，不打断正在进行的对话；下架的款从候选里去掉。"""
        self.kb = kb
        self.shop.kb = kb
        alive = {i.sku for i in kb.on_sale()}
        self.offers = [s for s in self.offers if s in alive]
        self.cart = [c for c in self.cart if c.sku in alive]
        self.focus = self.focus if self.focus in alive else None

    # ================= 入口 =================
    def read(self, raw: str, fresh=False) -> Meaning:
        """听懂一句话：先按规则，规则没把握时由语义定夺。编排层判断“是不是在跟我说话”也用它。

        fresh：还没有开始接待，上一位顾客留下的话题不算数。
        """
        m = self.kb.nlu.parse(raw)
        if not fresh:
            self._by_word(m)
        self._by_price(m, fresh)
        self._by_traits(m)
        e = None if fresh else self.expect
        if self.kb.sense and not (e and answer.read(e["kind"], m)):
            self.kb.sense.settle(m, bool(e), not fresh and bool(self.offers or self.cart or self.want), fresh)
        return m

    def hear(self, raw: str) -> Reply:
        m = self.read(raw)
        self.turns += 1
        asked = self.expect
        reply = self._route(m)
        if reply.kind == "unknown" and asked and not asked.get("again") and self._again(asked):
            self.expect = {**asked, "again": True}
            reply.text = "不好意思没听清。" + self._again(asked)
        e = self.expect
        if e and e.get("kind") in ("guide", "tour") and not self.reach(e["point"] if e["kind"] == "guide" else e["stops"][0]):
            reply = self._stay(reply)
        if reply.kind == "unknown":
            self.misses += 1
        elif reply.kind not in ("repeat",):
            self.misses = 0
        if reply.kind != "repeat":
            self.last = reply
        reply.meaning = m
        return reply

    _OFFER = re.compile(r"[^。！？]*(?:我带您|我可以带您|可以出发|要我带|带您走一圈)[^。！？]*[。！？](?:不想看哪个区可以告诉我。)?")

    def _stay(self, r: Reply) -> Reply:
        """现在自己走不过去：不承诺带路，把位置说清楚；顾客点名要带路时请店员带。"""
        e, self.expect = self.expect, None
        text = self._OFFER.sub("", r.text)
        if e["kind"] == "tour":
            r.text = text + "您可以按这个顺序慢慢逛，看中哪件随时问我。"
            return r
        p = self.kb.points.get(e["point"], {})
        name, way = p.get("name", "那里"), p.get("say", "")
        if way and way not in text:
            text += f"{name}在{way}。"
        if r.kind == "propose" or not way:
            self.expect = {"kind": "staff", "why": f"请带顾客去{name}"}
            text += "我现在不方便走过去，要请店员带您吗？" if way else "要请店员带您过去吗？"
        r.text = text or f"{name}在店里，我请店员带您过去更稳妥。"
        return r

    def _route(self, m: Meaning) -> Reply:
        if m.has("emergency"):
            self.expect = None
            return Reply("我马上叫工作人员过来！请您先待在安全的地方，不要着急。", "emergency", "紧急求助", mood="serious").act("ticket", kind="紧急", detail=m.raw, urgent=True)
        if m.has("bump"):
            self.expect = None
            return Reply("非常抱歉！我先停在这里不动。您有没有受伤？我马上叫店员过来。", "bump", "设备问题", mood="sorry").act("halt").act("ticket", kind="紧急", detail=f"机器人碰到人：{m.raw}", place=self.here, urgent=True)
        if m.has("hazard"):
            self.expect = None
            return Reply("谢谢您提醒！请先绕开那里，小心脚下。我马上叫店员来处理，处理好之前我就停在这里不走动。", "hazard", "安全隐患", mood="serious").act("halt", why="现场有安全隐患").act("ticket", kind="安全隐患", detail=m.raw, place=self.here, urgent=True)
        if m.has("worry"):
            self.expect = {"kind": "staff", "why": f"可能有紧急情况：{m.raw}", "urgent": True}
            return Reply("您是不是需要帮忙？我已经请店员留意这边了。要是着急就说救命，我马上叫人过来。", "ask_help", "紧急求助", mood="serious").act("ticket", kind="转人工", detail=f"可能需要帮忙，请留意：{m.raw}", place=self.here)
        if m.english and not m.yes and not m.no and not m.has("greet", "thanks", "bye"):
            return Reply("Sorry, I only speak Chinese. A staff member is coming to help you.", "ticket", "转人工").act("ticket", kind="转人工", detail=f"外语顾客：{m.raw}", place=self.here)
        if m.has("lost"):
            return self._lost(m)
        if m.has("repeat"):
            return Reply(self.last.text if self.last else self._greet_text(), "repeat", "重复")
        if m.has("louder", "quieter"):
            up = m.has("louder")
            return Reply("好的，我大声一点。这样听得清吗？" if up else "好的，我小声一点。", "volume", "音量").act("volume", delta=15 if up else -15)
        if self.cart and self._done(m):
            return self._confirm()  # 清单里有东西，又看了几款之后说“就这些”
        if self.expect:
            r = self._expected(m)
            if r:
                return r
        issue = m.slots.get("issue")
        if issue and not m.has("care", "size", "staff") and not (m.has("recommend") and (issue[1] in ("起球", "掉色") or issue[0] == "设备" and m.slots.get("category"))):
            r = self._issue(m, *issue)
            if r:
                return r
        for name in ("other_store", "not_ours", "staff", "bye", "paid", "order_status", "style_test", "cancel_order", "remove", "change", "wait", "ack"):
            if m.has(name):
                r = getattr(self, "_" + name)(m)
                if r:
                    return r
        # 位置类：明确说了地点
        if m.places and (m.has("where", "guide", "fitting", "pay") or self._bare(m)):
            return self._place(m)
        if m.has("hours") and not m.skus:
            return self._hours(m)
        if m.has("fitting") and not m.has("order"):
            return self._fitting(m)
        if m.has("order"):
            return self._order(m)
        if m.has("no_fact"):
            return self._no_fact(ABOUT.get(m.about, m.about))
        if m.has("pay") and not (m.topics and re.search(r"能|可以|支持|吗", m.text) and not m.has("guide", "where")):
            return self._pay(m)
        if m.topics and not m.skus and not m.has("recommend", "compare", "match", "price", "stock"):
            return self._faq(m)
        if m.has("coupon"):
            return self._coupon(m)
        if m.has("tour"):
            return self._tour(m)
        if m.has("compare"):
            return self._compare(m)
        if m.has("match"):
            return self._match(m)
        if m.has("merchant") and not m.places:
            return self._merchants(m)
        if re.search(r"最(?:贵|便宜|低价|高价)", m.text) and not m.skus and not (self.offers and not m.slots.get("category")):
            r = self._extreme(m)
            if r:
                return r
        item = self._pick(m)
        if item and m.has(*ASPECT):
            return self._about(m, item)
        if m.has("size_range") and not item and not m.slots.get("category"):
            return self._all_sizes()
        if not item and self.offers and m.has("intro") and not (m.has("price", "stock", "material", "care", "recommend") or m.slots.get("category")):
            return self._after_yes()  # “介绍一下”：先讲第一款
        shoe_size = m.has("size") and L.group_of((m.slots.get("category") or [""])[0]) == SHOE
        if not item and m.has(*ASPECT) and not m.has("recommend", "more", "cheaper", "intro") and "body" not in m.slots and not shoe_size:
            r = self._each(m) or self._which(m)
            if r:
                return r
            if m.ref and not self.offers and not m.has("size"):
                return self._need_item(m)  # 顾客手里拿着衣服问“这件”，机器人看不到是哪件
        if m.has("size") or set(m.slots) & {"body", "foot", "waist"}:
            return self._size_advice(m)
        if m.has("guide"):
            return self._guide(m, item)
        if item and (m.skus or m.ordinal or m.ref) and not m.has("more", "cheaper", "pricier"):
            return self._about(m, item)
        now = self.kb.items.get(self.focus or "")
        if now and now.on and m.slots.get("size") and set(m.slots) <= {"size", "sizes"} and not m.intents and size_fits(now, m.slots["size"]):
            return self._about(m, now)  # 正说着这一款，顾客只报了个码
        if m.has("where"):
            return self._where(m, item)
        if m.has("recommend", "more", "cheaper", "pricier") or self._prefs(m) or (m.dontcare and self.want):
            return self._recommend(m)
        if m.has(*ASPECT):
            return self._need_item(m)
        for name in ("chat", "outside", "who", "help", "photo", "wave", "shake", "clap", "dance", "sing", "joke", "weather", "time", "wifi", "dialect", "praise", "thanks", "greet", "stop", "go_on", "cancel_guide"):
            if m.has(name):
                return self._social(name, m)
        if m.topics:
            return self._faq(m)
        if m.places:
            return self._place(m)
        if m.yes:
            return self._after_yes()
        if m.no:
            return Reply("好的。您先慢慢看，有需要随时叫我。", "ok", "确认")
        return self._unknown(m)

    @staticmethod
    def _bare(m):
        return not m.intents and not (set(m.slots) - {"issue"}) and not m.skus

    @staticmethod
    def _prefs(m):
        return bool(set(m.slots) & {"category", "no_category", "color", "no_color", "size", "budget", *SOFT, "no_style", "no_material", "no_fit"}) or m.dontcare

    # ================= 等待回答 =================
    def _expected(self, m: Meaning) -> Reply | None:
        e, kind = self.expect, self.expect["kind"]
        self.expect = None
        said = answer.read(kind, m)
        return getattr(self, "_on_" + kind)(m, e, said)

    def _on_guide(self, m, e, said):
        if said == "yes" or m.has("go_on") or (m.has("guide") and not m.places and not self._prefs(m) and not m.skus and said != "no"):
            return self._go(e)
        if said == "no" or m.has("cancel_guide"):
            return Reply(f"好的，那就不带了。{e.get('say', '')}您慢慢看，需要时叫我。", "declined", "位置导引")
        return None

    def _on_tour(self, m, e, said):
        if re.search(r"先(?:看|去|逛|到)", m.text) and (m.slots.get("category") or m.places):
            r = self._tour(m, first=True)
            r.text = "好的，" + r.text
            return r
        drop = [p for p in e["stops"] if p in m.places or any(L.group_of(c) in e["about"].get(p, ()) for c in m.slots.get("category", ()))]
        if m.slots.get("no_category") or (drop and (m.no or m.has("remove") or re.search(r"不(?:看|去|要|想)", m.text))):
            m.slots.setdefault("no_category", []).extend(g for p in drop for g in e["about"].get(p, ()))
            m.slots.pop("category", None)
            r = self._tour(m)
            r.text = "好的，去掉了。" + r.text
            return r
        if said == "yes" or m.has("go_on", "guide"):
            return Reply("好的，请跟在我后面，想停就说停一下。", "go", "路线推荐").act("tour", stops=e["stops"])
        if said == "no":
            return Reply("没问题。您想直接看哪一类，外套、裙子还是鞋包？", "declined", "路线推荐")
        return None

    def _on_size(self, m, e, said):
        i = self.kb.items[e["sku"]]
        size = next((x for x in m.slots.get("sizes", ()) if size_fits(i, x)), None) or self._from_body(m, i) or self._size_word(m, i, said)
        if size:
            for x in m.slots.get("sizes", ()):  # “M码，鞋子38”一次说全
                self.sizes["shoe" if x[:2].isdigit() else "wear"] = x
            return self._add(e["sku"], size, e["qty"], e.get("rest"))
        if m.slots.get("size"):
            self.expect = e
            return Reply(f"这款没有{SIZE_SAY(m.slots['size'])}，{self.shop.stock_say(i)}，您要哪个码？", "ask_size", "尺码", [i.sku])
        if m.no and re.search(r"不要|算了|没有", m.text):
            rest = e.get("rest")
            if rest:
                return self._add(*rest[0], rest[1:])
            return self._cart_say(f"{i.name}先不要。") if self.cart else Reply("好的，先不要了。您再看看别的。", "declined", "下单")
        if said or m.dontcare or m.yes or m.no:
            self.expect = e
            stock = self.shop.stock_say(i)
            if said in ("list", "bigger", "smaller"):
                return Reply(f"{i.name}{stock}，您要哪个码？", "ask_size", "尺码", [i.sku])
            if i.group == SHOE:
                return Reply(f"{stock}，按您平时的鞋码说就行，比如三十八。", "ask_size", "尺码")
            return Reply(f"{stock}。不确定的话，告诉我身高和体重，我帮您估一个码。", "ask_size", "尺码")
        return None

    def _size_word(self, m, i, said):
        """“最大的”“大一点的”，以及拿鞋码、号型报衣服码的说法。"""
        left = [s for s in i.sizes if self.shop.stock(i.sku, s) != 0]
        if said in ("max", "min") and left:
            return left[-1 if said == "max" else 0]
        now = self._known_size(i)
        if said in ("bigger", "smaller") and now in i.sizes:
            ladder = list(i.sizes)
            n = ladder.index(now) + (1 if said == "bigger" else -1)
            return ladder[n] if 0 <= n < len(ladder) else None
        word = re.fullmatch(r"(?:我要|要|拿|穿|来)?(加加大|特大|加大|加小|特小|大|中|小)(?:码|号|的)*(?:吧|啊|呀)?", m.text)
        if word and i.group != SHOE:
            size = {"加加大": "XXL", "特大": "XL", "加大": "XL", "加小": "XS", "特小": "XS", "大": "L", "中": "M", "小": "S"}[word[1]]
            return size if size in i.sizes else None
        if i.group not in (SHOE, *ONE):
            got = re.search(r"(?<!\d)(155|160|165|170|175|3[4-9]|4[0-4])(?!\d)", f"{m.slots.get('size', '')} {m.text}")
            size = {"34": "XS", "36": "S", "38": "M", "40": "L", "42": "XL", "44": "XXL", "155": "S", "160": "M", "165": "L", "170": "XL", "175": "XXL"}.get(got[1]) if got else None
            return size if size in i.sizes else None
        return None

    def _on_confirm(self, m, e, said):
        r = self._fix_size(m)
        if r:
            return r
        if said == "quit":
            return self._cancel_order(m)
        if said == "hold":
            return self._hold()
        if said == "no" and not m.has("remove", "change"):
            return Reply("好的，先不下单。要改尺码、换款，还是先再看看？", "declined", "下单")
        if said == "yes" or m.has("order", "pay") and not m.skus and not m.slots:
            return self._submit()
        return None

    def _on_more_or_order(self, m, e, said):
        r = self._fix_size(m)
        if r:
            return r
        if said == "quit":
            return self._cancel_order(m)
        if said == "hold":
            return self._hold()
        if said == "done" or m.yes or m.no or m.has("pay", "order") and not (m.skus or m.ordinal or m.slots.get("category")):
            return self._confirm()
        return None

    def _fix_size(self, m):
        """核对清单时只说了一个码或颜色，是要改刚才那件。"""
        if (m.slots.get("size") or m.slots.get("color")) and not (m.skus or m.slots.get("category") or m.has("recommend", "more", "stock", "price")):
            return self._change(m)
        return None

    def _hold(self):
        return Reply("好的，不着急，清单给您留着。想好了说下单就行。", "wait", "下单").act("ease")

    def _on_which(self, m, e, said):
        hits = [self.kb.items[x] for x in e["skus"]]
        colors = m.slots.get("color")
        left = [i for i in hits if colors and set(i.colors) & set(colors)] or [i for i in hits if i.sku in m.skus]
        ref = m.ref if m.ref in ("cheap", "dear") else said
        if m.ordinal and 0 < m.ordinal <= len(hits):
            left = [hits[m.ordinal - 1]]
        elif ref in ("cheap", "dear"):
            left = [(min if ref == "cheap" else max)(hits, key=lambda i: i.now)]
        elif not left and (said in ("first", "last") or m.ordinal == -1):
            left = [hits[-1 if said == "last" or m.ordinal == -1 else 0]]
        if not left:
            return None
        asked = Meaning(m.raw, m.text, intents=[x for x in e["ask"] if x not in m.intents] + m.intents, slots={k: v for k, v in {**e["slots"], **m.slots}.items() if k in ("size", "sizes", "material", "body")}, skus=[left[0].sku])
        self.offers, self.focus = [i.sku for i in left], left[0].sku
        return self._order(asked) if asked.has("order") else self._fitting(asked) if asked.has("fitting") else self._about(asked, left[0])

    def _on_style(self, m, e, said):
        return self._style_step(m, e, said)

    def _on_staff(self, m, e, said):
        if said == "yes" and e.get("urgent"):
            return Reply("好的，我马上叫工作人员过来！请您先待在安全的地方，不要着急。", "emergency", "紧急求助", mood="serious").act("ticket", kind="紧急", detail=e["why"], urgent=True)
        if said == "yes":
            return self._staff(m, e.get("why", "顾客需要人工"))
        if said == "no":
            return Reply("好的，那您有别的想了解的直接问我。", "declined", "转人工")
        return None

    def _on_issue(self, m, e, said):
        return self._ticket(e["issue"], f"{e['detail']}；补充：{m.raw}")

    def _on_transfer(self, m, e, said):
        if said == "yes":
            return self._transfer(e)
        if said == "no":
            return Reply("好的。要不要看看相近的款？", "declined", "调货")
        return None

    def _transfer(self, e):
        i = self.kb.items[e["sku"]]
        return Reply(f"好的，我请店员帮您查{i.name}{e['size']}码的调货，马上过来跟您确认。", "ticket", "调货").act("ticket", kind="调货", detail=f"{i.sku} {i.name} {e['size']}码")

    def _on_alt(self, m, e, said):
        """刚说了缺货并推荐了另一款：看这款，还是等原来那款。"""
        if said == "transfer":
            return self._transfer(e)
        if said == "no":
            return Reply("好的。您先慢慢看，有需要随时叫我。", "ok", "确认")
        if said == "yes":
            i = self.kb.items[e["alt"]]
            return self._guide(Meaning("", ""), i) if i.spot not in ("", self.here) else self._about(Meaning("", ""), i)
        return None

    _ASK = {"size": "您平时穿什么码？比如M码，说身高体重也行。", "budget": "您大概什么预算，比如一千以内？说什么场合穿也行。", "what": "衣服、裙子、鞋子还是包，您先想看哪样？", "shoe": "您平时穿多大的鞋码？比如三十七。"}

    def _on_ask(self, m, e, said):
        """刚问过偏好：把“随便、不知道”当作不限制。"""
        i = self._pick(m) if e.get("buy") and (m.ordinal or m.ref or m.skus) and not m.has(*ASPECT, "guide", "where", "fitting", "compare", "more", "cheaper") else None
        if i:  # “再要一个黑色手袋”之后从推荐里挑中了，直接记进清单
            return self._add(i.sku, m.slots.get("size") or self._known_size(i), m.qty or 1)
        if m.ordinal or m.ref or m.skus or m.has("price", "stock", "material", "care", "why", "order", "guide", "where", "fitting", "compare", "match", "staff", "coupon", "tour", "change", "hours", "bye", "style_test"):
            return None
        if said == "free":
            m.slots["budget"] = {}
        elif said == "no":
            return Reply("好的，您先看看。想了解哪款，直接跟我说就行。", "ok", "确认")
        elif said == "yes" and e.get("of") and not e.get("again") and not self._prefs(m):
            self.expect = {**e, "again": True}
            return Reply(self._ASK[e["of"]], "clarify", "商品推荐")
        if said or m.dontcare or self._prefs(m) or "body" in m.slots:
            if "body" in m.slots and not m.slots.get("size"):
                size = suggest_size(**self._body(m))
                if size:
                    m.slots["size"] = size
            return self._recommend(m, asked=True)
        return None

    def _again(self, e) -> str:
        """没听清回答时，把刚才的问题换个更好答的问法再问一次。"""
        kind = e["kind"]
        if kind == "guide":
            return f"要我带您去{self.kb.place_name(e['point'])}吗？说好，或者说不用。"
        if kind == "size":
            i = self.kb.items[e["sku"]]
            return f"{i.name}{self.shop.stock_say(i)}，您要哪个码？"
        if kind == "ask":
            return self._ASK.get(e.get("of"), "您可以说颜色、预算，或者什么场合穿。")
        return {
            "tour": "要我带您走一圈吗？说好，或者说不用。", "confirm": "这一单要下吗？说确认，或者说不要。", "more_or_order": "还要看别的吗？说就这些，我就给您下单。",
            "staff": "要我叫店员过来吗？说好，或者说不用。", "transfer": "要请店员帮您查调货吗？说好，或者说不用。", "which": "您说的是哪一款？说颜色，或者说第几款。",
            "alt": "想看刚说的这款，还是请店员调货？",
        }.get(kind, "")

    # ================= 商品定位 =================
    def _pick(self, m: Meaning):
        """这句话说的是哪一款。"""
        items = self.kb.items
        if m.skus:
            live = [s for s in m.skus if items[s].on]
            if len(live) == 1:
                return items[live[0]]
            near = [s for s in live if s in self.offers] or live
            colors = m.slots.get("color")
            if colors:
                near = [s for s in near if set(items[s].colors) & set(colors)] or near
            return items[near[0]] if near else None
        if not self.offers and self.focus and m.ordinal in (1, -1):
            return items[self.focus]
        if self.offers and m.ordinal:
            n = len(self.offers) if m.ordinal == -1 else m.ordinal
            return items[self.offers[n - 1]] if n <= len(self.offers) else None
        if m.ref == "other":
            pool = self.offers if len(self.offers) > 1 else self.seen[-2:]
            rest = [s for s in pool if s != self.focus and items[s].on]
            return items[rest[0]] if rest else None
        if self.offers and m.ref in ("cheap", "dear"):
            return (min if m.ref == "cheap" else max)((items[s] for s in self.offers), key=lambda i: i.now)
        cats, colors = m.slots.get("category"), m.slots.get("color")
        if cats or colors:
            # “那件大衣”“黑色那件”“这条裙子”：在刚聊过的款里找
            pool = list(dict.fromkeys([*([self.focus] if self.focus else []), *self.offers, *[c.sku for c in self.cart]]))
            hit = [items[s] for s in pool if (not cats or self.shop._category(items[s], {"category": cats})) and (not colors or set(items[s].colors) & set(colors))]
            if hit and (m.ref == "this" or m.has(*ASPECT, "order", "fitting", "guide", "where") and not m.has("recommend")):
                return hit[0]
            if cats and (m.ref == "this" and not self.focus or m.has(*ASPECT, "order", "fitting", "guide", "where", "match", "size")) and not m.has("more", "cheaper"):
                whole = self._in_store(m, cats[:1] if m.has("match") else cats)
                if len(whole) == 1:
                    return whole[0]
            if cats and m.ref != "this":
                return None
        if m.ref == "this" or m.has(*ASPECT, "order", "fitting", "guide", "where", "match", "change"):
            if self.focus and colors and m.ref != "this" and not m.has("change", "match") and not set(items[self.focus].colors) & set(colors):
                return None  # 说的颜色和刚才那款对不上，不能硬套
            if self.focus:
                return items[self.focus]
            if len(self.offers) == 1:
                return items[self.offers[0]]
        return None

    def _done(self, m) -> bool:
        kind = (self.expect or {}).get("kind", "ask")
        return answer.read("more_or_order", m) == "done" and (kind == "ask" or kind == "guide" and bool(re.search(r"就?这些|就这样|没有?(?:别的|其他的?)?了$|没别的|不要别的", m.text)))

    def _by_word(self, m):
        """刚介绍过两款，顾客只用其中一款独有的字眼来指：“链条那个”“收腰的”。"""
        if len(self.offers) < 2 or m.skus or m.ordinal or m.ref in ("cheap", "dear", "other") or len(m.text) > 12:
            return
        items, e = self.kb.items, self.expect or {}
        if e.get("buy") and set(m.slots) <= {"color", "said"} and not m.intents:  # 正在挑要买哪个，只说颜色也算
            same = [s for s in self.offers if set(items[s].colors) & set(m.slots.get("color", ()))]
            if len(same) == 1:
                m.skus = same
                return
        names = {s: items[s].name + " " + " ".join(items[s].alias) for s in self.offers}
        shared = lambda w: sum(w in n for n in names.values()) > 1 or w in L.CATEGORY_WORD or w in L.COLOR_WORD
        hit = {s for s, n in names.items() for k in range(len(m.text) - 1) if (w := m.text[k:k + 2]) in n and not shared(w)}
        if len(hit) == 1:
            m.skus = [hit.pop()]
            m.slots.pop("category", None)

    def _by_price(self, m, fresh=False):
        """“五百九十九的那件”：用价钱指款。先看刚介绍过的，没有再看全店。"""
        got = None if m.skus or m.ordinal else re.search(rf"({NUM})(?:元|块钱|块)?(?:的)?(?:那|这)|({NUM})(?:元|块钱|块)?的(?:[件款条双个]|$)", m.text)
        v = number(got[1] or got[2]) if got else 0
        if not v or v < 50:
            return
        priced = lambda pool: [i.sku for i in pool if v in (i.now, i.price) and (not m.slots.get("category") or self.shop._category(i, m.slots))]
        hits = [] if fresh else priced(self.kb.items[s] for s in self.offers)
        if not hits and v % 100:  # 整百的多半是在说预算
            hits = priced(self.kb.on_sale())
        if len(hits) == 1:
            m.skus = hits
            m.slots.pop("budget", None)
            m.slots.pop("category", None)

    def _by_traits(self, m):
        """“米白那件羊羔毛的还有吗”：没报品类，用颜色和料子指款。全店只有一款对得上才算。"""
        want = {k: set(m.slots[k]) for k in ("color", "material") if m.slots.get(k)}
        if not want or m.skus or m.ordinal or m.ref in ("cheap", "dear", "other") or m.slots.get("category") or not re.search(r"[那这][件款个双条只]", m.text):
            return
        ok = lambda i: want.get("color", set(i.colors)) & set(i.colors) and want.get("material", {""}) & {"", *i.tags.get("material", ())}
        hits = [i.sku for i in self.kb.on_sale() if ok(i)]
        if len(hits) == 1:
            m.skus = hits

    def _in_store(self, m, cats=None) -> list:
        """没聊过具体款时，按顾客说的品类、颜色、材质在全店找。"""
        cats, colors, stuff = cats or m.slots.get("category"), m.slots.get("color"), m.slots.get("material")
        if not cats and not (stuff and m.has("material", "care", "price", "stock")):
            return []
        hits = [i for i in self.kb.on_sale() if not cats or self.shop._category(i, {"category": cats})]
        for test in (
            lambda i: any(w not in L.CATEGORY and w in i.name + "".join(i.alias) for w in m.slots.get("said", ())),
            lambda i: colors and set(i.colors) & set(colors),
            lambda i: stuff and set(i.tags.get("material", ())) & set(stuff),
        ):
            hits = [i for i in hits if test(i)] or hits
        return hits

    def _extreme(self, m) -> Reply | None:
        """“最贵的大衣多少”“你们最便宜的是哪件”：在说的那一类里直接找出来。"""
        dear = bool(re.search(r"最(?:贵|高价)", m.text))
        pool = [i for i in (self._in_store(m) if m.slots.get("category") else self.kb.on_sale()) if self.shop.stock(i.sku) != 0]
        if not pool:
            return None
        self._merge(m)
        i = (max if dear else min)(pool, key=lambda i: (i.now, i.sku))
        self.offers, self.focus = [i.sku], i.sku
        name = join(m.slots.get("category", ())) or "店里"
        return Reply(f"{name}{'里' if name != '店里' else ''}最{'贵' if dear else '便宜'}的是{i.name}，{self.shop.price(i)}。{i.pitch}。{self._offer_lead(i)}", "item", "价格", [i.sku])

    def _all_sizes(self) -> Reply:
        """没说哪一款，只问店里都有什么码。"""
        have = lambda shoe: [s for s in LADDER if s != "均码" and any((i.group == SHOE) == shoe and s in i.sizes and self.shop.stock(i.sku, s) != 0 for i in self.kb.on_sale())]
        wear, shoe = have(False), have(True)
        parts = [f"{n}从{x[0]}到{x[-1]}码" for n, x in (("衣服", wear), ("鞋子", shoe)) if x]
        if not parts:
            return Reply("尺码以店里现货为准，我请店员帮您看一下。", "item", "尺码").act("ticket", kind="转人工", detail="询问尺码范围", place=self.here)
        self.expect = {"kind": "ask", "of": "size"}
        return Reply(f"现在店里{'，'.join(parts)}，不同款的码不一样全。告诉我身高和体重，我帮您估一个码。", "item", "尺码")

    def _each(self, m) -> Reply | None:
        """刚说了两三款，顾客没说是哪款就问价格、料子、洗护：一次答全，不反问。"""
        if not 2 <= len(self.offers) <= 4 or m.slots.get("category") or m.has("stock", "size", "why"):
            return None
        items = [self.kb.items[s] for s in self.offers]
        if m.has("price"):
            self.expect = {"kind": "which", "skus": list(self.offers), "ask": [], "slots": {}}
            return Reply("；".join(f"{i.name}{self.shop.price(i)}" for i in items) + "。您看中的是哪一款？", "item", "价格", list(self.offers))
        r = self._for_all(m, items, "这几款" if len(items) > 2 else "这两款")
        if r:
            self.expect = {"kind": "which", "skus": list(self.offers), "ask": list(m.intents), "slots": dict(m.slots)}
        return r

    def _which(self, m) -> Reply | None:
        """“这个大衣多少钱”但店里有好几款：给出范围，再请顾客说颜色。"""
        hits = self._in_store(m)
        if len(hits) == 1 and not self.offers:
            return self._about(m, hits[0])
        if len(hits) < 2 or self.offers and not m.slots.get("category"):
            return None
        name = join(m.slots.get("category") or [f"{x}的" for x in m.slots["material"]])
        r = self._for_all(m, hits, name)
        if r:
            return r
        if len(hits) > 8 and not m.has("price"):
            return Reply(f"{name}有{len(hits)}款，您看中的是哪一款？说颜色加款式就行，比如{hits[0].colors[0]}{hits[0].category}。", "clarify", "商品咨询")
        colors = list(dict.fromkeys(i.colors[0] for i in hits if i.colors))
        self.expect = {"kind": "which", "skus": [i.sku for i in hits], "ask": list(m.intents), "slots": dict(m.slots)}
        ask = f"您看中的是{'、'.join(colors[:-1])}还是{colors[-1]}的？" if len(colors) > 1 else f"是{join([i.name for i in hits[:3]], '，还是')}？"
        if m.has("price"):
            lo, hi = min(i.now for i in hits), max(i.now for i in hits)
            return Reply(f"{name}有{len(hits)}款，{lo}元到{hi}元。{ask}", "clarify", "价格", [i.sku for i in hits])
        return Reply(f"{name}有{len(hits)}款，{ask}", "clarify", "商品咨询", [i.sku for i in hits])

    def _for_all(self, m, hits, name) -> Reply | None:
        """问的是这一类：几款的情况一样或只有两三种，直接说全，不反问是哪款。"""
        if m.has("price", "stock", "size", "why"):
            return None
        if m.has("size_range"):
            left = [s for s in LADDER if any(s in i.sizes and self.shop.stock(i.sku, s) != 0 for i in hits)]
            return Reply(f"{name}有{len(hits)}款，尺码有{join(left)}。看中哪一款，我再帮您查有没有货。", "item", "尺码", [i.sku for i in hits]) if left else None
        worry = re.search(r"起球|掉色|掉毛|缩水|变形|起皱", m.text)
        if m.has("care") and worry and not any(worry[0] in i.care + i.pitch for i in hits):
            care = list(dict.fromkeys(i.care for i in hits if i.care))
            tail = f"。洗护上{care[0]}" if len(care) == 1 else ""
            lead = "" if name.startswith("这") else f"{name}有{len(hits)}款，"
            return Reply(f"{lead}{worry[0]}的情况我没有确认过的资料，不敢保证{tail}。您可以现场摸一摸，想看哪一款？", "item", "洗护", [i.sku for i in hits])
        feel = re.search(r"扎|痒|刺|静电|透气|闷", m.text)
        if m.has("material") and feel:
            known = [f"{i.name}{i.pitch}" for i in hits if re.search(r"扎|痒|刺|静电|透气|闷", i.pitch)][:2]
            return Reply(("；".join(known) + "。其他款的" if known else "") + "贴身感觉每个人不一样，建议您摸一摸或者试穿一下。想看哪一款？", "item", "材质", [i.sku for i in hits])
        for what, topic, get in (("care", "洗护", lambda i: i.care.split("，")[0]), ("material", "材质", lambda i: i.material.replace(" ", "加"))):
            if not m.has(what) or what == "care" and worry:
                continue
            box = {}
            for i in hits:
                box.setdefault(get(i), []).append(i.name)
            if "" in box or len(box) > 3:
                return None
            if len(box) == 1:
                return Reply(f"{name if name.startswith('这') else f'{name}有{len(hits)}款，'}都是{next(iter(box))}。想看哪一款？", "item", topic, [i.sku for i in hits])
            return Reply("；".join(f"{join(v)}{'是' if what == 'material' else ''}{k}" for k, v in box.items()) + "。您看中的是哪一款？", "item", topic, [i.sku for i in hits])
        return None

    def _merchants(self, m) -> Reply:
        """沿线商户：只说资料里有的。"""
        near = next((w for w in ("对面", "隔壁", "旁边") if w in m.text), "")
        pool = [f for f in self.kb.merchants.values() if not near or near in f.text] or list(self.kb.merchants.values())
        if not pool:
            return self._no_fact("附近商户")
        say = "；".join(f"{f.key}，{f.extra.get('招牌') or f.extra.get('业态') or ''}，在{f.text}".replace("，，", "，") for f in pool[:3])
        self.expect = {"kind": "guide", "point": pool[0].point, "sku": None, "then": f"{pool[0].key}往这边走，{pool[0].text}。"} if pool[0].point and pool[0].point != self.here else None
        return Reply(f"{near or '附近'}有{say}。" + ("要我带您到门口指一下方向吗？" if self.expect else ""), "facility", "商户介绍")

    def _need_item(self, m):
        if self.offers:
            names = join([self.kb.items[s].name for s in self.offers], "，还是")
            return Reply(f"您问的是{names}？说第一款或第二款就行。", "clarify", "商品咨询", self.offers)
        return Reply("您想了解哪一款？可以说款号、颜色加品类，比如黑色大衣。", "clarify", "商品咨询")

    # ================= 商品问答 =================
    def _about(self, m, i) -> Reply:
        self.focus = i.sku
        size = m.slots.get("size")
        if size and size_fits(i, size):
            self.want["size"] = size
        size = size or self.want.get("size")
        parts, topic = [], "商品介绍"
        if m.has("price"):
            parts.append(f"{i.name}{self.shop.price(i)}")
            topic = "价格"
        if m.has("stock") or (m.slots.get("size") and not m.has("size", "price", "material", "care", "why", "intro")):
            topic = "库存"
            say = self.shop.stock_say(i, size)
            parts.append(say if parts else f"{i.name}{say}")
            if size and size_fits(i, size) and self.shop.stock(i.sku, size) == 0:
                return self._short(i, size, "。".join(parts))
        if m.has("size"):
            topic = "尺码"
            parts.append(self._size_say(m, i))
        if m.has("size_range"):
            topic = "尺码"
            parts.append(f"{i.name}{self.shop.stock_say(i)}")
        if m.has("material"):
            topic = "材质"
            asked = m.slots.get("material")
            if asked and i.material:
                has = bool(set(asked) & set(i.tags.get("material", ())))
                parts.append(("是的，" if has else f"不是{asked[0]}，") + f"材质是{i.material.replace(' ', '加')}")
            else:
                parts.append(f"材质是{i.material.replace(' ', '加')}" if i.material else "材质以吊牌为准，我请店员帮您看一下")
            if re.search(r"扎|静电|透气|闷|厚", m.text) and not re.search(r"扎|静电|透气|闷|厚", i.pitch):
                parts.append("贴身的感觉每个人不一样，建议您摸一摸或者试穿一下")
            elif i.pitch and re.search(r"扎|静电|透气|闷|厚", m.text):
                parts.append(i.pitch)
        if m.has("care"):
            topic = "洗护"
            worry = re.search(r"起球|掉色|掉毛|缩水|变形|起皱", m.text)
            if worry and worry[0] not in i.care + i.pitch:
                parts.append(f"{worry[0]}的情况我没有确认过的资料，不敢保证" + (f"，洗护上{i.care}" if i.care else ""))
            else:
                parts.append(i.care or "洗护方式以水洗标为准")
        if m.has("why"):
            topic = "推荐理由"
            why = self.shop.reasons(self.shop._score(i, self.want), self.want, 3)
            parts.append(f"推荐{i.name}是因为{why or i.pitch}，价格{yuan(i.now)}")
        if not parts:
            parts = [f"{i.name}，{self.shop.price(i)}", i.pitch, self.shop.stock_say(i, size)]
        text = "。".join(p for p in parts if p) + "。"
        if len(text) < 60 and topic in ("价格", "库存", "材质", "洗护", "尺码"):
            text += self._nudge(i)
        elif topic in ("商品介绍", "推荐理由"):
            text += "想上身看看的话，我可以带您去试衣间。" if i.group not in (SHOE, *ONE) and self.here == i.spot else self._offer_lead(i)
        return Reply(text, "item", topic, [i.sku])

    def _nudge(self, i):
        if self.here != i.spot and i.spot:
            self.expect = {"kind": "guide", "point": i.spot, "sku": i.sku}
            return "要我带您过去看吗？"
        return "喜欢的话可以说就要这件。" if i.group not in (SHOE, "包包") else "喜欢的话可以直接说我要了。"

    def _offer_lead(self, i):
        if not i.spot or self.here == i.spot:
            return "喜欢的话可以直接告诉我尺码。"
        self.expect = {"kind": "guide", "point": i.spot, "sku": i.sku}
        return f"它在{self.kb.place_name(i.spot)}，要我带您过去吗？"

    def _short(self, i, size, lead) -> Reply:
        """缺货：说明 → 给出替代并讲理由 → 或者登记调货。"""
        alt = self.shop.substitutes(i, {**self.want, "size": size})
        self.want["size"] = size
        if alt:
            a = alt[0].item
            same = self.shop.reasons(alt[0], {}, 2)
            diff = a.now - i.now
            gap = "价格一样" if not diff else f"{'便宜' if diff < 0 else '贵'}{yuan(abs(diff))}"
            self.offers, self.focus = [a.sku], a.sku
            self.seen.append(a.sku)
            self.expect = {"kind": "alt", "sku": i.sku, "size": size, "alt": a.sku}
            return Reply(f"{lead}。可以看看{a.name}，{yuan(a.now)}，{size}码有货，同样{same or '好搭'}，{gap}。想看这款，还是让店员帮您调货？", "substitute", "缺货替代", [a.sku])
        self.expect = {"kind": "transfer", "sku": i.sku, "size": size}
        return Reply(f"{lead}。需要我请店员帮您查一下调货吗？", "out", "库存", [i.sku])

    @staticmethod
    def _gone(i, size):
        return f"{i.name}{SIZE_SAY(size)}暂时没有了" if size in i.sizes else f"{i.name}没有{SIZE_SAY(size)}"

    # ---- 尺码 ----
    @staticmethod
    def _body(m):
        b = m.slots.get("body", {})
        return {"height": b.get("height"), "weight": b.get("weight")}

    def _from_body(self, m, i):
        if i.group in (SHOE, *ONE) or "body" not in m.slots:
            return None
        return suggest_size(**self._body(m), fit=i.tags.get("fit", ()))

    def _size_say(self, m, i):
        if i.group in ONE:
            return f"{i.name}是均码，不用挑尺码"
        if i.group == SHOE:
            return f"{i.name}按您平时的鞋码选就行，{self.shop.stock_say(i)}"
        size = self._from_body(m, i)
        if size:
            self.want["size"] = size
            loose = "版型偏宽松，喜欢利落可以小一码。" if "宽松" in i.tags.get("fit", ()) else ""
            return f"按您的身高体重，建议先试{size}码。{loose}{self.shop.stock_say(i, size)}，最终以试穿为准"
        self.expect = {"kind": "ask", "of": "size"}
        return "告诉我身高和体重，我帮您估一个码，比如一米六、一百零五斤"

    def _size_advice(self, m):
        s = m.slots
        if "foot" in s:
            self.sizes["shoe"] = self.want["size"] = s["size"]
            self.want["category"] = ["鞋子"]
            self.expect = {"kind": "ask"}
            return Reply(f"脚长{s['foot']:g}厘米一般穿{s['size']}码，每个人脚型不一样，最好现场试一下。要我挑几双{s['size']}码有货的吗？", "size", "尺码")
        if "waist" in s:
            self.sizes["wear"] = self.want["size"] = s["size"]
            self.want["category"] = ["裤子"]
            self.expect = {"kind": "ask"}
            return Reply(f"裤子{s['waist']}码大致对应{s['size']}码，各家裁剪不同，最好现场试一下。要我挑两条{s['size']}码有货的吗？", "size", "尺码")
        if s.get("size") and "body" not in s and not s["size"][:2].isdigit():
            self.sizes["wear"] = self.want["size"] = s["size"]
            self.expect = {"kind": "ask", "of": "what"}
            return Reply(f"那先按{s['size']}码试，宽松的款可以小一码，最终以试穿为准。您想看外套、裙子还是裤子？", "size", "尺码")
        size = suggest_size(**self._body(m)) if "body" in m.slots else None
        if not size and m.slots.get("category") and L.group_of(m.slots["category"][0]) == SHOE:
            self._merge(m)
            self.expect = {"kind": "ask", "of": "shoe"}
            return Reply("鞋子按您平时的鞋码选就行，每个人脚型不同，最好现场试一下。您平时穿多大码？", "ask_size", "尺码")
        if not size:
            self.expect = {"kind": "ask", "of": "size"}
            return Reply("告诉我身高和体重，我帮您估一个码，比如一米六、一百零五斤。", "ask_size", "尺码")
        self.want["size"] = self.sizes["wear"] = size
        if self.want.get("category") or self.want.get("occasion") or self._prefs(m):
            m.slots["size"] = size
            r = self._recommend(m, asked=True)
            r.text = f"按您的身高体重，衣服建议先试{size}码。" + r.text
            r.topic = "尺码"
            return r
        self.expect = {"kind": "ask", "of": "what"}
        return Reply(f"按您的身高体重，衣服建议先试{size}码，最终以试穿为准。您想看外套、裙子还是裤子？", "size", "尺码")

    # ================= 推荐 =================
    def _merge(self, m):
        """把这句话的条件并进已知偏好；换品类时只保留通用条件。"""
        s, w = m.slots, self.want
        cats = s.get("category")
        if cats and w.get("category") and {L.group_of(c) for c in cats} != {L.group_of(c) for c in w["category"]}:
            old = L.group_of(w["category"][0])
            self.want = w = {k: v for k, v in w.items() if k in KEEP_ON_SWITCH}
            if "size" in w and (old == SHOE) != (L.group_of(cats[0]) == SHOE):
                w.pop("size")
            self.offers, self.focus = [], None
        if cats:
            w["category"] = cats
        if s.get("narrow"):
            w["narrow"] = s["narrow"]
        elif cats:
            w.pop("narrow", None)
        for key in ("size", *SOFT):
            if key in s:
                w[key] = s[key]
        if "budget" in s:
            w["budget"] = s["budget"]
            if not s["budget"]:
                w.pop("budget")
        for key in ("no_color", "no_category", "no_style", "no_material", "no_fit"):
            if key in s:
                w[key] = sorted(set(w.get(key, [])) | set(s[key]))
        if "color" in s:
            w["color"] = s["color"]
            w["no_color"] = [c for c in w.get("no_color", []) if c not in s["color"]]
        if "no_color" in s and set(w.get("color", [])) & set(s["no_color"]):
            w["color"] = [c for c in w["color"] if c not in s["no_color"]]
        if w.get("no_color"):
            for k in ("color",):
                if not w.get(k):
                    w.pop(k, None)

    def _recommend(self, m, asked=False, then="") -> Reply:
        """then：给完推荐接着问什么，不填就自己挑一个最有用的问题。"""
        if m.has("cheaper") and not m.slots.get("budget") and (self.focus or self.offers):
            return self._cheaper(m)
        if m.has("pricier") and self.offers:
            self.want["budget"] = {"min": max(self.kb.items[s].now for s in self.offers) + 1}
        self._merge(m)
        w = self.want
        if len(m.slots.get("category", ())) >= 2 and not m.has("more"):
            return self._several(m)
        known = [k for k in w if k not in ("narrow",) and w[k]]
        if not w.get("category"):
            if not asked and not set(known) - {"budget", "size"} and "what" not in self.asked:
                self.asked.add("what")
                self.expect = {"kind": "ask", "of": "what"}
                tail = f"预算{w['budget']['max']}元以内记下了。" if w.get("budget", {}).get("max") else ""
                return Reply(f"{tail}您想看衣服、裙子、鞋子还是包？也可以告诉我什么场合穿。", "clarify", "商品推荐")
        fresh = m.has("more", "pricier")
        r = self.shop.find(w, exclude=set(self.seen) if m.has("more") else set(self.offers) if fresh else set())
        lead = ""
        if (r.relaxed or not r.picks) and w.get("category") and "category" not in m.slots and not fresh:
            # 条件是后来才加的，原来的品类满足不了：换个品类，并说清楚为什么
            other = self.shop.find({k: v for k, v in w.items() if k not in ("category", "narrow")})
            if other.picks and not other.relaxed:
                lead = f"{self._what(w)}没有合适的，换个思路。"
                w.pop("category")
                w.pop("narrow", None)
                r = other
        if not r.picks and m.has("more") and self.seen:
            self.seen = []
            return Reply("符合条件的款刚才都给您看过了。要不要放宽一点颜色或预算？", "exhausted", "商品推荐")
        if not r.picks:
            self.expect = {"kind": "staff", "why": f"找款：{m.raw}"}
            return Reply("店里资料中没有找到合适的款。要我请店员帮您找找吗？", "none", "商品推荐")
        return self._offer(r, w, m, lead, then)

    def _offer(self, r, w, m, lead="", then="") -> Reply:
        old, self.offers = self.offers, [p.item.sku for p in r.picks]
        self.focus = self.offers[0] if len(self.offers) == 1 else None
        self.seen += [s for s in self.offers if s not in self.seen]
        size = m.slots.get("size")
        if old == self.offers and not r.relaxed and not lead:
            # 还是那几款，只说新条件，不必再念一遍
            both = "这款" if len(old) == 1 else "这两款"
            top = w.get("budget", {}).get("max") if "budget" in m.slots else None
            bits = ([f"都在{top}元以内" if len(old) > 1 else f"在{top}元以内"] if top else []) + ([f"{size}码有货"] if size else [])
            text = f"{both}{'，'.join(bits) or '最符合您说的'}。"
        else:
            text = lead + self._pitch(r, w, bool(lead))
        return Reply(text + (then or self._follow(r, w)), "offer", "缺货替代" if r.relaxed else "商品推荐", list(self.offers), gesture="show")

    def _cheaper(self, m) -> Reply:
        """嫌贵：在同类里找更便宜的；没有就直说已经是最低，再给别的品类。"""
        self._merge(m)
        shown = [self.kb.items[s] for s in ([self.focus] if self.focus else self.offers)]
        if not shown:  # 还没看过哪款就说想便宜点
            self.want["cheap"] = True
            m.intents = [x for x in m.intents if x != "cheaper"]
            return self._recommend(m)
        low = min(i.now for i in shown)
        group = self.want.get("category") or [shown[0].group]
        keep = {k: v for k, v in self.want.items() if k not in ("budget", "category", "narrow")}
        r = self.shop.find({**keep, "category": group, "budget": {"max": low - 1}}, exclude={i.sku for i in shown})
        if r.picks and not r.relaxed:
            self.want["budget"] = {"max": low - 1}
            return self._offer(r, self.want, m, "有更实惠的。")
        cheapest = min(shown, key=lambda i: i.now)
        if len(shown) > 1:
            self.focus, self.offers = cheapest.sku, [cheapest.sku]
            return Reply(f"{cheapest.name}{yuan(cheapest.now)}，已经是符合条件里最实惠的了。" + self._offer_lead(cheapest), "offer", "商品推荐", [cheapest.sku])
        other = self.shop.find({**keep, "budget": {"max": low - 1}}, exclude={i.sku for i in shown})
        if other.picks and not other.relaxed:
            self.want.pop("category", None)
            self.want["budget"] = {"max": low - 1}
            return self._offer(other, self.want, m, f"{join(group)}里这款已经最实惠了，别的品类可以看看。")
        return Reply(f"{cheapest.name}已经是这类里最实惠的了。也可以问问有没有活动，我帮您算。", "exhausted", "商品推荐", [cheapest.sku])

    def _what(self, w):
        """顾客要的条件，用来开头复述，让顾客知道听懂了。"""
        bits = []
        if w.get("budget", {}).get("max"):
            bits.append(f"{w['budget']['max']}元以内")
        if w.get("whom") and w["whom"] != ["自己"]:
            bits.append(f"送{w['whom'][0]}")
        if w.get("occasion"):
            bits.append(TAG(w["occasion"][0]))
        bits += w.get("color", [])[:1] + w.get("effect", [])[:1]
        name = join(w["category"], "和") if w.get("category") else "款"
        return "、".join(bits) + ("的" if bits else "") + name

    def _pitch(self, r, w, led=False):
        lead, out = "", []
        narrow = [n for n in w.get("narrow", ()) if not any(n in i.name + "".join(i.alias) + i.pitch for i in self.kb.on_sale())]
        if narrow:
            lead = f"没有单独的{narrow[0]}，相近的有："
        elif "category" in r.relaxed:
            lead = f"暂时没有{join(w['category'])}，相近的有："
        elif r.relaxed:
            lead = f"{self._what(w)}没有完全符合的，最接近的是："
        elif not led and self._what(w) != "款":
            lead = f"{self._what(w)}，给您挑了{'这款' if len(r.picks) == 1 else '两款'}："
        for n, p in enumerate(r.picks):
            i = p.item
            head = "" if len(r.picks) == 1 else ("第一款，", "第二款，", "第三款，")[n]
            why = []
            if "color" in p.miss:
                why.append(f"是{i.color_name.split()[0] if i.color_name else i.colors[0]}")
            if "budget" in p.miss:
                why.append(f"超出预算{yuan(p.miss['budget'])}")
            if "size" in p.miss:
                why.append(self.shop.stock_say(i, p.miss["size"]))
            said = {*w.get("occasion", [])[:1], *w.get("effect", [])[:1]}
            good = self.shop.reasons(p, w, 1 if why else 2, said)
            out.append(head + "，".join(x for x in (i.name, f"{'活动价' if i.sale is not None else ''}{yuan(i.now)}", *why, good) if x))
        return lead + "。".join(out) + "。"

    def _follow(self, r, w):
        """给完推荐再问一个最有用的问题，或提议带过去。"""
        top = r.picks[0].item
        many = len(r.picks) > 1
        wearable = top.group not in (SHOE, *ONE)
        if wearable and not w.get("size") and "size" not in self.asked:
            self.asked.add("size")
            self.expect = {"kind": "ask", "of": "size"}
            return "您平时穿什么码？我帮您查有没有货。"
        if not w.get("budget") and not w.get("occasion") and "budget" not in self.asked:
            self.asked.add("budget")
            self.expect = {"kind": "ask", "of": "budget"}
            return "您大概的预算，或者准备什么场合穿？我可以挑得更准。"
        spots = {p.item.spot for p in r.picks if p.item.spot}
        if len(spots) == 1 and self.here not in spots:
            spot = spots.pop()
            self.expect = {"kind": "guide", "point": spot, "sku": None if many else top.sku}
            return f"都在{self.kb.place_name(spot)}，要我带您过去看吗？" if many else f"在{self.kb.place_name(spot)}，要我带您过去看吗？"
        return "想看哪一款，说第一款或第二款。" if many else self._offer_lead(top)

    def _several(self, m, parts=None) -> Reply:
        """一句话要好几样：每样各带自己的颜色、尺码、件数，在总预算内配齐。"""
        parts = parts or self.kb.nlu.goods(m.raw)
        if len(parts) < 2:  # 没拆开（“大衣毛衣各一件”）：品类各算一样，颜色按靠得近的归
            parts, size = [], m.slots.get("size")
            for c in m.slots["category"]:
                g, at = {"category": [c]}, m.text.find(c)
                near = [k for k in m.slots.get("color", ()) if at >= 0 and any(v in m.text[max(0, at - 5) : at] for v in (k, k[0]))]
                if near:
                    g["color"] = near
                if size:
                    g["size"] = size
                parts.append(Meaning("", "", slots=g, qty=m.qty))
        picked = [self._exact(p) for p in parts]
        if m.has("order") and all(picked):  # 每样都说得很清楚，直接记单
            rest = [(i.sku, p.slots.get("size"), p.qty or 1) for i, p in zip(picked, parts)]
            return self._add(*rest[0], rest[1:])
        budget = m.slots.get("budget", self.want.get("budget", {})).get("max")
        base = {k: v for k, v in self.want.items() if k not in ("category", "budget", "narrow", "size", "color")}
        wants = []
        for p in parts:
            w = {**base, **{k: p.slots[k] for k in ("color", "said", "narrow") if k in p.slots}, "qty": p.qty or 1, "skus": p.skus}
            w["category"] = p.slots.get("category") or [self.kb.items[p.skus[0]].category]
            size = p.slots.get("size")
            if size and (L.group_of(w["category"][0]) == SHOE) == size[:2].isdigit():
                w["size"] = size
            wants.append(w)
        name, swap = join(dict.fromkeys(c for w in wants for c in w["category"][:1])), []
        for w in wants:  # 店里没有的品类，用用途最接近的顶上，并说清楚
            if not w["skus"] and not any(self.shop._category(i, w) for i in self.kb.on_sale()):
                near = [n for c in w["category"] for n in L.NEAR_CATEGORY.get(c, ())]
                near = [n for n in near if any(self.shop._category(i, {"category": [n]}) for i in self.kb.on_sale())]
                if near:
                    swap += [x for x in w.get("said", w["category"]) if x not in swap]
                    w.update(category=near, narrow=[], said=[])
        items = self.shop.bundle(wants, budget)
        if not items:
            loose = self.shop.bundle(wants, None)
            if not loose:
                return Reply("这几样暂时配不齐。您先告诉我最想要哪一件？", "none", "组合购买")
            cost = lambda got: sum(i.now * w["qty"] for i, w in zip(got, wants))
            low = min((cost(got) for t in range((budget or 0) + 100, 12000, 200) if (got := self.shop.bundle(wants, t))), default=cost(loose))
            return Reply(f"{budget}元内配不齐{name}，最低要{yuan(low)}。要不要放宽预算，或者先选一件？", "none", "组合购买")
        lack = swap + [n for i, w in zip(items, wants) for n in w.get("narrow", ()) if n not in i.name + "".join(i.alias) + i.pitch]
        note = f"没有单独的{join(lack)}，用相近的代替。" if lack else ""
        return self._show_set(items, budget, "组合购买", f"{note}{name}一起，", {i.sku: (w.get("size"), w["qty"]) for i, w in zip(items, wants)})

    def _exact(self, p):
        """这一样说得够清楚、店里只有一款对得上时，返回那一款。"""
        items = self.kb.items
        hits = [items[x] for x in p.skus if items[x].on] or self._in_store(p)
        colors = p.slots.get("color")
        hits = [i for i in hits if not colors or set(i.colors) & set(colors)]
        lack = [n for n in p.slots.get("narrow", ()) if hits and n not in hits[0].name + "".join(hits[0].alias)]
        return hits[0] if len(hits) == 1 and not lack else None

    def _show_set(self, items, budget, topic, lead="", plan=None) -> Reply:
        self.offers, self.plan = [i.sku for i in items], plan or {}
        self.focus = None
        self.seen += [i.sku for i in items if i.sku not in self.seen]
        lines = [Line(i.sku, *self.plan.get(i.sku, (None, 1))) for i in items]
        total = sum(self.kb.items[c.sku].now * c.qty for c in lines)
        saving, promo = self._saving(lines)
        body = "；".join(f"{self._line_say(c)}{yuan(self.kb.items[c.sku].now * c.qty)}" for c in lines)
        text = f"{lead}给您配了{len(items)}件：{body}。一共{yuan(total)}"
        if saving:
            text += f"，按{promo.name}可以再减{yuan(saving)}"
        elif budget:
            text += f"，在{yuan(budget)}预算内"
        self.expect = None
        return Reply(text + "。喜欢就说都要，或者告诉我想换哪一件。", "set", topic, list(self.offers), gesture="show")

    # ================= 比较与搭配 =================
    def _compare(self, m) -> Reply:
        self._merge_soft(m)
        items = self.kb.items
        parts = [self._exact(p) or next(iter(self._in_store(p)), None) for p in self.kb.nlu.goods(m.raw)[:2]]
        named = [i for i in parts if i] if len(parts) == 2 and all(parts) and parts[0] is not parts[1] else [items[s] for s in m.skus if items[s].on]
        pool = named if len(named) >= 2 else []
        if len(pool) < 2 and len(m.slots.get("category", ())) >= 2:
            for c in m.slots["category"][:2]:
                hit = next((items[s] for s in self.offers if self.shop._category(items[s], {"category": [c]})), None)
                if not hit:
                    r = self.shop.find({**{k: v for k, v in self.want.items() if k != "category"}, "category": [c]}, limit=1)
                    hit = r.picks[0].item if r.picks else None
                pool += [hit] if hit else []
        colors = m.slots.get("color", [])
        if len(pool) < 2 and len(m.slots.get("category", ())) == 1 and len(colors) >= 2:
            # “驼色大衣和黑色大衣”：每个颜色各取一款
            for c in colors[:2]:
                r = self.shop.find({"category": m.slots["category"], "color": [c]}, limit=1)
                pool += [r.picks[0].item] if r.picks and not r.relaxed and r.picks[0].item not in pool else []
        whole = self._in_store(m) if len(pool) < 2 and m.slots.get("category") else []
        near = [i for i in whole if i.sku in self.offers]
        if len(whole) >= 2 and len(near) < 2:  # “两条围巾选哪条”：店里就两款，直接比；多了先比最合适的两款
            pool = whole if len(whole) == 2 else [p.item for p in self.shop.find({**self.want, "category": m.slots["category"]}).picks]
        if len(pool) < 2:
            pool = [items[s] for s in self.offers][:2]
        if len(pool) < 2 and self.focus:
            other = next((s for s in reversed(self.seen) if s != self.focus), None)
            pool = [items[self.focus], items[other]] if other else pool
        if len(pool) < 2 and re.search(r"你.{0,6}(?:买|选|挑)哪", m.text):
            return self._recommend(m)  # 还没看过款就问“你要是我你买哪个”
        if len(pool) < 2:
            return Reply("您想比较哪两款？可以说品类或款名，比如大衣和羽绒服。", "clarify", "商品比较")
        asked = [t for k in ("effect", "warm", "feature", "occasion") for t in m.slots.get(k, ())]
        text, best = self.shop.compare(pool[0], pool[1], self.want, asked)
        self.offers = [pool[0].sku, pool[1].sku]
        self.focus = best.sku if best else None
        return Reply(text + ("" if best else "您更看重保暖、显瘦还是价格？"), "compare", "商品比较", list(self.offers))

    def _merge_soft(self, m):
        for k in ("effect", "warm", "occasion", "season", "style", "budget", "size", "feature"):
            if m.slots.get(k):
                self.want[k] = m.slots[k]

    _WEAR = (("上衣", r"里面|里头|内搭|打底|上面|上身"), ("外套", r"外面|外头|外搭"), ("裤子 裙子", r"下面|下身|下半身|底下"), ("鞋子", r"脚上|脚下"), ("配饰 饰品", r"脖子|点缀"))

    def _match(self, m) -> Reply:
        self._merge_soft(m)
        cats = [c for c in m.slots.get("category", ())]
        total = m.slots.get("budget", self.want.get("budget", {})).get("max")
        main = self._pick(m) if not cats or m.ref or m.ordinal else None
        whole = re.search(r"一身|一?整?套|从头到脚|全套", m.text)
        if not main and cats and not whole:
            main, cats = self._base(m, cats)
        main = main or (self.kb.items[self.focus] if self.focus else self.kb.items[self.offers[0]] if len(self.offers) == 1 else self.kb.items[self.cart[-1].sku] if self.cart else None)
        want = {**self.want, **{k: v for k, v in m.slots.items() if k in ("color", "size")}}
        want.pop("category", None)
        if not main or (whole and not m.ref):
            if not main and not total and not any(self.want.get(k) for k in ("occasion", "style", "season", "warm", "effect")):
                self.expect = {"kind": "ask"}
                self.want.pop("category", None)
                return Reply("您准备什么场合穿，总预算大概多少？我帮您配一整套。", "clarify", "搭配")
            items = self.shop.look(want, total)
            if not items:
                return Reply("按这个预算暂时配不出一整套，要不要先选一件主要的？", "none", "搭配")
            return self._show_set(items, total, "搭配")
        if set(want.get("color", ())) & set(main.colors):
            want.pop("color")  # 说的是手上这件的颜色
        cats = cats or [g for words, rule in self._WEAR if re.search(rule, m.text) for g in words.split() if g != main.group][:1]
        if cats:
            groups = [c for c in cats if L.group_of(c) != main.group] or cats
            got = [i for g in groups for i in self.shop.match([main], want, [g], total)]
        else:
            got = self.shop.match([main], {k: v for k, v in want.items() if k != "color"}, None, total, 2)
        if not got:
            tail = f"{total}元总预算内" if total else ""
            return Reply(f"{main.name}{yuan(main.now) if main.sku else ''}，{tail}暂时没有合适的搭配，不建议硬凑。要放宽预算吗？", "none", "搭配", [main.sku] if main.sku else [])
        if main.sku:
            return self._show_set([main, *got], total, "搭配")
        self.offers, self.focus = [i.sku for i in got], got[0].sku if len(got) == 1 else None
        self.seen += [x for x in self.offers if x not in self.seen]
        say = "；".join(f"{i.name}{yuan(i.now)}，{i.pitch}" for i in got)
        return Reply(f"配{main.name}，可以看看{say}。" + (self._offer_lead(got[0]) if len(got) == 1 else "想看哪一件？"), "offer", "搭配", list(self.offers), gesture="show")

    def _base(self, m, cats):
        """“酒红裙子配双鞋”“我有件驼色大衣里面穿什么”：找出拿来搭的那件，返回（那件，还要配的品类）。"""
        spots = [(a, c) for a, _, _, c in self.kb.nlu.cat.scan(m.text) if c in cats]
        if not spots:
            return None, cats
        at = 0
        if len(spots) >= 2 and re.search(r"(?:配|搭)(?:我的?|这[件条双个]|那[件条双个])?$", m.text[: spots[1][0]]) and re.search(r"有(?:没有|什么)|想买|想要|推荐|找", m.text[: spots[1][0]]):
            at = 1  # “有什么裙子可以配大衣”
        base = spots[at][1]
        rest = [c for c in cats if c != base]
        p = next((g for g in self.kb.nlu.goods(m.raw) if base in g.slots.get("category", ())), m)
        if not rest and re.search(r"(?:配|搭).{0,2}(?:一|个|条|双|件)", m.text[: spots[at][0]]) and not re.search(r"(?:我|有|买).{0,6}$", m.text[: spots[at][0]]):
            return None, cats  # “配条裙子”：说的是还缺什么
        if re.search(r"我.{0,3}(?:有|买了|买的|穿|自己)|家里有|买了", m.text):
            from ..kb import Item

            color = p.slots.get("color", [])
            own = Item("", f"您的{(color or [''])[0]}{base}", base, L.group_of(base), 0, colors=color, tags={k: v for k, v in self.want.items() if k in ("occasion", "season", "style")})
            return own, rest
        hits = self._in_store(p, [base])
        if len(hits) > 1:
            best = self.shop.find({**self.want, **{k: v for k, v in p.slots.items() if k in SOFT or k == "color"}, "category": [base]}, limit=1)
            hits = [x.item for x in best.picks]
        return (hits[0], rest) if hits else (None, cats)

    # ================= 位置与带路 =================
    def _place(self, m) -> Reply:
        pid = m.places[0]
        if m.has("stock") or m.has("hours"):
            pass
        kind, _, key = pid.partition(":")
        if kind == "未知":
            self.expect = {"kind": "staff", "why": f"询问{key}"}
            return Reply(f"{key}的位置我手上没有确认过的资料，不想给您指错路。要我请店员来告诉您吗？", "no_data", "设施位置")
        if kind in ("设施", "商户"):
            f = (self.kb.facilities if kind == "设施" else self.kb.merchants)[key]
            return self._outside(m, f)
        p = self.kb.points[pid]
        if pid == self.here:
            return Reply(f"这里就是{p['name']}。{self._at_point(pid)}", "here", "位置导引")
        way = p.get("say", "")
        extra = "人多时可能要稍等。" if p.get("private") else ""
        self.expect = {"kind": "guide", "point": pid, "sku": None, "say": f"{p['name']}在{way}。" if way else ""}
        if m.has("guide"):
            return Reply(f"好的，我带您去{p['name']}，在{way}。可以出发吗？" if way else f"好的，我带您去{p['name']}。可以出发吗？", "propose", "带路", mood="happy")
        return Reply(f"{p['name']}在{way or '店里'}。{extra}要我带您过去吗？", "where", "位置导引")

    def _outside(self, m, f) -> Reply:
        topic = "商户介绍" if f.kind == "merchant" else "设施位置"
        parts = []
        if m.has("hours") and f.hours:
            parts.append(f"{f.key}的营业时间是{f.hours}")
        parts.append(f.text if f.text.startswith(f.key) or re.match(r"(?:想|要|吃|喝|请|可以|您|先|去|坐|走)", f.text) else f"{f.key}在{f.text}")
        if f.kind == "merchant":
            if f.extra.get("招牌"):
                parts.append(f"招牌是{f.extra['招牌']}")
            if f.hours and not m.has("hours"):
                parts.append(f"营业时间{f.hours}")
        text = "。".join(parts) + "。"
        if not f.verified:
            text += "这条资料还没经店员核实，以现场指示牌为准。"
        if f.point and f.point != self.here:
            self.expect = {"kind": "guide", "point": f.point, "sku": None, "then": f"{f.key}往这边走，{f.text}。"}
            text += f"我可以带您到{self.kb.place_name(f.point)}再给您指方向，需要吗？"
        return Reply(text, "facility", topic)

    def _go(self, e) -> Reply:
        name = self.kb.place_name(e["point"])
        return Reply(self.rng.choice((f"好的，去{name}，请跟在我后面。", f"没问题，咱们去{name}，请跟紧我。")), "go", "带路", [e["sku"]] if e.get("sku") else [], mood="happy").act("guide", point=e["point"], sku=e.get("sku"), then=e.get("then", ""))

    def _guide(self, m, item) -> Reply:
        if re.search(r"(?:[二三四五六七八九十]|\b[2-9]|负[一二三\d])(?:楼|层)|楼上|楼下|出商场", m.text):
            f = self.kb.facilities.get("扶梯") or self.kb.facilities.get("电梯")
            way = f"{f.key}在{f.text}。" if f else ""
            self.expect = {"kind": "guide", "point": f.point, "sku": None, "then": f"{f.key}在{f.text}。"} if f and f.point and f.point != self.here else None
            return Reply(f"我只在店里和店门口带路，不能上下楼。{way}" + ("要我带您到门口指一下方向吗？" if self.expect else ""), "boundary", "带路")
        if item and item.spot:
            self.focus = item.sku
            if self.here == item.spot:
                return self._arrived_item(item)
            self.expect = {"kind": "guide", "point": item.spot, "sku": item.sku}
            return Reply(f"好的，我带您去看{item.name}，在{self.kb.place_name(item.spot)}。可以出发吗？", "propose", "带路", [item.sku], mood="happy")
        if m.slots.get("category") or self._prefs(m):
            self._merge(m)
            r = self.shop.find(self.want)
            if r.picks and r.picks[0].item.spot:
                i = r.picks[0].item
                self.offers = [p.item.sku for p in r.picks if p.item.spot == i.spot]
                self.focus = i.sku if len(self.offers) == 1 else None
                self.seen += [s for s in self.offers if s not in self.seen]
                self.expect = {"kind": "guide", "point": i.spot, "sku": i.sku}
                note = "没有完全符合的，先看最接近的。" if r.relaxed else ""
                return Reply(f"{self._what(self.want)}在{self.kb.place_name(i.spot)}。{note}我带您过去，先看{i.name}，可以出发吗？", "propose", "带路", list(self.offers), mood="happy")
        if self.offers:
            return self._need_item(m)
        if self.order and self.order.get("state") == "confirmed":
            return self._pay(m)
        return Reply("好的，您想去哪里？比如外套区、鞋区、试衣间或收银台。", "clarify", "带路")

    def _where(self, m, item) -> Reply:
        if item and item.spot:
            self.focus = item.sku
            p = self.kb.points[item.spot]
            if self.here == item.spot:
                return self._arrived_item(item)
            self.expect = {"kind": "guide", "point": item.spot, "sku": item.sku}
            return Reply(f"{item.name}在{p['name']}，{p.get('say', '')}。要我带您过去吗？", "where", "位置导引", [item.sku])
        cats = m.slots.get("category")
        if cats:
            spots = {}
            for i in self.kb.on_sale():
                if i.spot and self.shop._category(i, {"category": cats}):
                    spots[i.spot] = spots.get(i.spot, 0) + 1
            if spots:
                pid = max(spots, key=spots.get)
                self._merge(m)
                p = self.kb.points[pid]
                self.expect = {"kind": "guide", "point": pid, "sku": None}
                if pid == self.here:
                    self.expect = None
                    return self._recommend(m, asked=True)
                return Reply(f"{join(cats)}在{p['name']}，{p.get('say', '')}。要我带您过去吗？", "where", "位置导引")
        if self.offers:
            return self._need_item(m)
        name = re.sub(r"(?<=[^问要想有去是].)(?:在?哪[里儿边]?|怎么走|怎么去|往哪|在什么地方).*$|(?<=^[^请你我想要].)(?:在?哪[里儿边]?|怎么走|怎么去).*$", "", m.text)  # “镜子在哪里我想照一下”只取“镜子”
        name = re.sub(r"请问|可以|能不能|能|你们|这里|这边|这层楼?|这栋楼?|楼上|楼下|万象城|商场|里面|附近|旁边|周围|有没有|有|在|是|哪里|哪儿|哪边|哪个|哪|[几二三四五六七八九]楼|什么地方|怎么走|怎么去|位置|的|吗|啊|呢|一下|我想|我要|想去|要去|去|找|到|往|走|多远", "", name)
        if 2 <= len(name) <= 6 and not re.search(r"[|a-z\d]", name):
            self.expect = {"kind": "staff", "why": f"询问{name}"}
            return Reply(f"{name}的位置我手上没有确认过的资料，不想给您指错路。要我请店员来告诉您吗？", "no_data", "设施位置")
        return Reply("您想找哪个位置？比如试衣间、收银台、鞋区，或者卫生间。", "clarify", "位置导引")

    def _at_point(self, pid) -> str:
        items = [i for i in self.kb.on_sale() if i.spot == pid]
        if items:
            tops = sorted(items, key=lambda i: -i.rank)[:2]
            groups = {i.group for i in items}
            if not {L.group_of(c) for c in self.want.get("category", ())} & groups:  # 站在鞋区问“有什么推荐”，说的就是鞋
                self.want = {**{k: v for k, v in self.want.items() if k in KEEP_ON_SWITCH}, "category": sorted(groups)}
            self.offers, self.focus = [i.sku for i in tops], tops[0].sku if len(tops) == 1 else None
            return f"主推的有{join([i.name for i in tops])}，想了解哪一款？"
        return "有需要随时叫我。"

    def _arrived_item(self, i) -> Reply:
        p = self.kb.points.get(i.spot, {})
        return Reply(f"就在这里。{i.name}，{self.shop.price(i)}。{i.pitch}。", "item", "商品介绍", [i.sku]).act("point", side=p.get("side", ""))

    def arrived(self, point: str, sku: str | None = None, then: str = "") -> Reply:
        """编排层确认真的到了，才会调用这里。"""
        self.here = point
        p = self.kb.points[point]
        side = p.get("side", "")
        if then:
            return Reply(f"到{p['name']}了。{then}", "arrived", "带路", gesture="point_" + side if side else "show")
        if sku and self.kb.items.get(sku):
            i = self.kb.items[sku]
            self.focus = sku
            where = {"left": "在我左手边", "right": "在我右手边"}.get(side, "就在这里")
            return Reply(f"{p['name']}到了，{i.name}{where}。{i.pitch}。{self.shop.price(i)}，{self.shop.stock_say(i, self.want.get('size'))}。想试穿、比较还是搭配，都可以问我。", "arrived", "商品讲解", [sku], gesture="point_" + side if side else "show")
        shown = [self.kb.items[s] for s in self.offers if self.kb.items[s].spot == point]
        if shown:
            # 有两款时先讲最合适的一款并把它当作“这件”，顾客不用报款名
            i = shown[0]
            self.focus = i.sku
            size = self._known_size(i)
            stock = f"，{self.shop.stock_say(i, size)}" if size else ""
            text = f"{p['name']}到了。先看{i.name}，{i.pitch}，{self.shop.price(i)}{stock}。"
            if len(shown) > 1:
                text += f"旁边还有{shown[1].name}，{yuan(shown[1].now)}，想听就说另一款。"
            text += "喜欢的话说就要这件，也可以先试穿。" if i.group not in (SHOE, *ONE) else "喜欢的话说就要这个。"
            return Reply(text, "arrived", "商品讲解", [x.sku for x in shown], gesture="point_" + side if side else "show")
        if point == "cashier":
            if self.order:
                return Reply(f"收银台到了。您的取货码是{' '.join(self.order['code'])}，报给店员就可以付款取货。", "arrived", "下单")
            return Reply("收银台到了，付款找店员就可以。", "arrived", "带路")
        if p.get("private"):
            return Reply("试衣间到了，我在外面等您。要换尺码的话，出来跟我说就行。", "arrived", "试衣")
        if p.get("kind") == "exit":
            return Reply("到店门口了，欢迎下次再来。", "arrived", "带路")
        return Reply(f"{p['name']}到了。{self._at_point(point)}", "arrived", "带路", gesture="show")

    # ---- 逛店路线 ----
    def _tour(self, m, first=False) -> Reply:
        """按偏好挑 2-4 个区域，再按走动最少排序，并带上顺路的商户。first：顾客指定先看哪一类。"""
        self._merge(m)
        w = {k: v for k, v in self.want.items() if k not in ("category", "narrow")}
        score, about = {}, {}
        for i in self.kb.on_sale():
            if not i.spot or self.shop._excluded(i, w) or any(c in (i.category, i.group) for c in w.get("no_category", ())):
                continue
            s = self.shop._score(i, w).score + (3 if self.want.get("category") and self.shop._category(i, self.want) else 0)
            score[i.spot] = max(score.get(i.spot, -9), s)
            about.setdefault(i.spot, set()).add(i.group)
        can = {p for p in score if self.reach(p)}
        if can:  # 有走得到的就只排走得到的；一个都走不到时照样给建议，顾客自己逛
            score = {p: s for p, s in score.items() if p in can}
        stops = sorted(score, key=lambda p: -score[p])[:3]
        if not stops:
            return Reply("您想看哪一类，外套、裙子还是鞋包？我带您过去。", "clarify", "路线推荐")
        lead = next((p for p in score if p in m.places or self.want.get("category") and {L.group_of(c) for c in self.want["category"]} & about[p]), None) if first else None
        stops = [lead, *self._shortest([p for p in stops if p != lead][:2], lead)] if lead else self._shortest(stops)
        names = join([self.kb.place_name(p) for p in stops], "，最后到")
        why = []
        if self.want.get("occasion"):
            why.append(TAG(self.want["occasion"][0]))
        near = next((f for f in self.kb.merchants.values() if f.point), None)
        tail = f"出门口就是{near.key}，逛完可以过去坐坐。" if near and near.extra.get("业态") in ("饮品", "餐饮", "咖啡") and near.verified else ""
        lead = f"按您{why[0]}的需求，" if why else ""
        self.expect = {"kind": "tour", "stops": stops, "about": {k: sorted(v) for k, v in about.items()}}
        return Reply(f"{lead}建议先看{names}，走下来大概三五分钟。{tail}要我带您走一圈吗？不想看哪个区可以告诉我。", "tour", "路线推荐", gesture="show")

    def _shortest(self, stops, start=None):
        """点位很少，直接枚举顺序取总直线距离最短。start：从哪个点位开始算。"""
        from itertools import permutations
        from math import hypot

        pts = self.kb.points
        here = pts.get(start or self.here) or next(iter(pts.values()))
        if any(p.get("x") is None or p.get("y") is None for p in (here, *(pts[s] for s in stops))):
            return list(stops)  # 还没在现场标点，算不出远近

        def cost(order):
            path = [here, *(pts[p] for p in order)]
            return sum(hypot(a["x"] - b["x"], a["y"] - b["y"]) for a, b in zip(path, path[1:]))

        return list(min(permutations(stops), key=cost))

    # ================= 营业信息与常见问题 =================
    def _hours(self, m) -> Reply:
        f = self.kb.faqs.get("营业时间")
        if f:
            return Reply(f.text, "faq", "营业信息")
        return self._no_fact("营业时间")

    def _faq(self, m) -> Reply:
        f = self.kb.faqs[m.topics[0]]
        text, r = f.text, None
        if not f.verified and not re.search(r"店员|为准", text):
            text += "具体以店员答复为准。"
        r = Reply(text, "faq", f.key)
        then = f.extra.get("then", "")
        if then.startswith("转人工"):
            why = then.split(":")[-1].split("：")[-1]
            self.expect = {"kind": "staff", "why": why}
            if "店员" not in f.text:
                r.text += "需要我叫店员过来吗？"
            elif not r.text.endswith("？"):
                r.text += "现在叫店员过来可以吗？"
        elif f.point and f.point != self.here:
            self.expect = {"kind": "guide", "point": f.point, "sku": None}
            r.text += f"要我带您去{self.kb.place_name(f.point)}吗？"
        return r

    def _no_fact(self, what) -> Reply:
        self.expect = {"kind": "staff", "why": f"询问{what}"}
        return Reply(f"{what}我手上没有确认过的资料，不想说错。要我请店员来答复您吗？", "no_data", what)

    # ================= 优惠 =================
    def _promos(self):
        return [p for p in self.kb.promos.values() if p.verified and (self.today is None or p.active(self.today()))]

    def _saving(self, lines):
        """在有效活动里取减得最多的一个，不叠加。"""
        best, chosen = 0, None
        pairs = [(self.kb.items[c.sku], c.qty) for c in lines]
        for p in self._promos():
            if p.quota and p.code != self.promo:
                continue  # 限量券要先领到才能用
            v = p.saving(pairs)
            if v > best:
                best, chosen = v, p
        return best, chosen

    def _coupon(self, m) -> Reply:
        live = self._promos()
        if not live:
            return Reply("目前我这里没有登记可用的优惠，具体可以问收银台的店员。", "no_promo", "活动优惠")
        if re.search(r"领|券|红包|礼品", m.text) and not self.promo:
            limited = next((p for p in live if p.quota), None)
            if limited:
                return self._issue_coupon(limited)
        say = "；".join(f"{p.name}，{p.text.removeprefix('示例：')}" for p in live[:2])
        saving, promo = self._saving(self.cart) if self.cart else (0, None)
        tail = f"您选的这些按{promo.name}可以减{yuan(saving)}。" if saving else "想领券就说我要领券，做个三十秒的风格测试也可以领。" if any(p.quota for p in live) and not self.promo else ""
        return Reply(f"现在有{len(live)}个活动：{say}。{tail}", "promo", "活动优惠")

    def _issue_coupon(self, p) -> Reply:
        code = self.coupon(p.code)
        if not code:
            return Reply("今天的券已经领完了，其他活动价还在，我帮您算最划算的。", "no_promo", "活动优惠")
        self.promo = p.code
        return Reply(f"给您发一张{p.name}，{p.text.removeprefix('示例：')}。券码是{' '.join(code)}，下单时我会自动帮您用上。", "coupon", "领券", mood="happy", gesture="heart").act("coupon", promo=p.code, code=code)

    # ================= 购物车与订单 =================
    def _order(self, m) -> Reply:
        size, qty = m.slots.get("size"), m.qty or 1
        if re.search(r"都要|都买|都拿|两件都|全要|全部要", m.text) and len(self.offers) > 1:
            return self._add_many(list(self.offers), m)
        if self.cart and not (m.skus or m.ordinal or m.ref or m.slots.get("category")) and re.search(r"下单|包起来|开单|就这些|就这样", m.text):
            return self._confirm()
        parts = self.kb.nlu.goods(m.raw)
        if len(parts) >= 2:
            return self._several(m, parts)
        i = self._pick(m)
        if not i and m.slots.get("category"):
            if len(m.slots["category"]) >= 2:
                return self._several(m)
            if m.ref == "this":
                r = self._which(m)
                if r:
                    return r
            self._merge(m)
            r = self._recommend(m, asked=True)
            if r.kind == "offer":
                self.expect = {**(self.expect if (self.expect or {}).get("kind") == "ask" else {"kind": "ask"}), "buy": True}
            return r
        if not i and self.offers:
            return self._need_item(m)
        if not i:
            return Reply("您想要哪一款？告诉我款名、颜色或者品类都可以。", "clarify", "下单")
        return self._add(i.sku, size or self._known_size(i) or self._from_body(m, i), qty)

    def _known_size(self, i):
        """这位顾客报过的尺码：衣服和鞋分开记。"""
        size = self.sizes.get("shoe" if i.group == SHOE else "wear") or self.want.get("size")
        return size if size_fits(i, size) else None

    def _add_many(self, skus, m) -> Reply:
        """“都要”：缺哪几个尺码一次问全，不逐件盘问。"""
        for x in m.slots.get("sizes", ()):
            self.sizes["shoe" if x[:2].isdigit() else "wear"] = x
        lines = [(s, *self.plan.get(s, (None, 1))) for s in skus]
        need = [self.kb.items[s] for s, size, _ in lines if not size and self.kb.items[s].group not in ONE and not self._known_size(self.kb.items[s])]
        r = self._add(*lines[0], lines[1:])
        if r.kind == "ask_size" and len({i.group == SHOE for i in need}) == 2:
            r.text = "好的，都给您记下。衣服要什么码，鞋子穿多大？"
        return r

    def _cart_say(self, lead="") -> Reply:
        self.expect = {"kind": "more_or_order"}
        total = sum(self.kb.items[c.sku].now * c.qty for c in self.cart)
        lines = "、".join(self._line_say(c) for c in self.cart)
        return Reply(f"{lead}记下了：{lines}，一共{yuan(total)}。还要看别的吗？没有的话我就下单。", "cart", "下单", [c.sku for c in self.cart])

    def _add(self, sku, size, qty=1, rest=None) -> Reply:
        """加入购物车。缺尺码先问，缺货先说清楚，都确定了再问下一件。"""
        i = self.kb.items[sku]
        self.focus = sku
        if i.group in ONE:
            size = next(iter(i.sizes), None)
        elif not size or not size_fits(i, size):
            size = self._known_size(i)
            if not size:
                self.expect = {"kind": "size", "sku": sku, "qty": qty, "rest": rest}
                return Reply(f"{i.name}{self.shop.stock_say(i)}，您要哪个码？", "ask_size", "下单", [sku])
        have = self.shop.stock(sku, size)
        already = sum(c.qty for c in self.cart if c.sku == sku and c.size == size)
        if have is not None and have < qty + already:
            if rest:  # 一次报了好几样：先把其他的记下，这样另外说明
                r = self._add(*rest[0], rest[1:])
                r.text = (f"{self._gone(i, size)}，这件先不记。" if have == 0 else f"{i.name}{size}码只剩{have}件，这件先不记。") + r.text
                return r
            if have == 0:
                return self._short(i, size, self._gone(i, size))
            return Reply(f"{i.name}{size}码只剩{have}件，要按{have}件记吗？可以说改成{have}件。", "short", "下单", [sku])
        line = next((c for c in self.cart if c.sku == sku and c.size == size), None)
        if line:
            line.qty += qty
        else:
            self.cart.append(Line(sku, size, qty))
        if size_fits(i, size):
            self.sizes["shoe" if i.group == SHOE else "wear"] = size
            if i.group != SHOE or L.group_of((self.want.get("category") or ["外套"])[0]) == SHOE:
                self.want["size"] = size
        if rest:
            return self._add(*rest[0], rest[1:])
        return self._cart_say()

    def _line_say(self, c):
        i = self.kb.items[c.sku]
        size = "" if c.size in (None, "均码") else f"{c.size}码"
        return f"{i.name}{size}" + (f"{c.qty}件" if c.qty > 1 else "")

    def _confirm(self) -> Reply:
        if not self.cart:
            return Reply("购物清单还是空的。您想要哪一款？", "clarify", "下单")
        total = sum(self.kb.items[c.sku].now * c.qty for c in self.cart)
        saving, promo = self._saving(self.cart)
        lines = "；".join(f"{self._line_say(c)}，{yuan(self.kb.items[c.sku].now * c.qty)}" for c in self.cart)
        text = f"跟您核对一下：{lines}。"
        text += f"合计{yuan(total)}，{promo.name}减{yuan(saving)}，应付{yuan(total - saving)}。" if saving else f"合计{yuan(total)}。"
        self.expect = {"kind": "confirm"}
        return Reply(text + "确认下单吗？", "confirm", "下单", [c.sku for c in self.cart])

    def _submit(self) -> Reply:
        saving, promo = self._saving(self.cart)
        lines = [{"sku": c.sku, "name": self.kb.items[c.sku].name, "size": c.size, "qty": c.qty, "price": self.kb.items[c.sku].now} for c in self.cart]
        total = sum(x["price"] * x["qty"] for x in lines)
        return Reply("", "submit", "下单", [c.sku for c in self.cart]).act("order", lines=lines, total=total, discount=saving, promo=promo.code if promo else "")

    def ordered(self, order: dict | None, why="") -> Reply:
        """编排层落库后回来告诉顾客结果。"""
        if not order:
            self.expect = {"kind": "staff", "why": "下单失败"}
            return Reply(f"这一单没有记成功，{why}。要我叫店员过来处理吗？", "order_failed", "下单", mood="sorry")
        self.order, self.cart = order, []
        code = " ".join(order["code"])
        self.expect = {"kind": "guide", "point": "cashier", "sku": None} if "cashier" in self.kb.points and self.here != "cashier" else None
        tail = "我带您去收银台付款，可以出发吗？" if self.expect else "请找店员付款取货。"
        return Reply(f"下单成功，应付{yuan(order['due'])}，取货码是{code}。店员已经收到，正在备货。{tail}", "ordered", "下单", mood="happy", gesture="clap")

    def _pay(self, m) -> Reply:
        if self.cart:
            return self._confirm()
        if "cashier" not in self.kb.points:
            return Reply("付款请找店员，我不经手钱款。", "pay", "付款")
        self.expect = {"kind": "guide", "point": "cashier", "sku": None}
        code = f"您的取货码是{' '.join(self.order['code'])}。" if self.order else ""
        if self.here == "cashier":
            self.expect = None
            return Reply(f"{code}在这里找店员付款就可以，我不经手钱款。", "pay", "付款")
        return Reply(f"付款在收银台，{self.kb.points['cashier'].get('say', '')}。{code}要我带您过去吗？", "pay", "付款")

    def _paid(self, m) -> Reply:
        if self.order and self.order.get("state") in ("paid", "delivered"):
            return Reply("收款已经确认了，请核对商品后取走。", "paid", "付款", mood="happy")
        return Reply("好的，我请店员核对一下收款。店员确认后我会告诉您。", "paid_check", "付款").act("nudge", what="收款核对")

    def _order_status(self, m) -> Reply:
        if not self.order:
            return Reply("我这边没有查到您的订单。请把取货码告诉收银台的店员。", "no_order", "订单查询")
        state = {"confirmed": "等待付款，付款后就能取货", "paid": "已经付款，店员正在备货", "delivered": "已经交付", "cancelled": "已经取消", "expired": "超时没有付款，已经释放"}.get(self.order.get("state"), "处理中")
        return Reply(f"取货码{' '.join(self.order['code'])}的订单{state}。", "order_status", "订单查询")

    def _cancel_order(self, m) -> Reply:
        self.cart = []
        if self.order and self.order.get("state") == "confirmed":
            code = self.order["code"]
            self.order = {**self.order, "state": "cancelled"}
            return Reply("好的，订单已经取消，不用付款。想再看看别的随时叫我。", "cancelled", "取消订单").act("cancel", code=code)
        if self.order and self.order.get("state") == "paid":
            return self._staff(m, "已付款订单要取消")
        return Reply("好的，不下单了。您再慢慢看看。", "cancelled", "取消订单")

    def _remove(self, m) -> Reply | None:
        if not self.cart:
            return None
        i = None
        if m.ordinal and 0 < m.ordinal <= len(self.cart):
            i = self.kb.items[self.cart[m.ordinal - 1].sku]
        elif m.slots.get("category") or m.skus or m.slots.get("no_category"):
            cats = m.slots.get("category") or m.slots.get("no_category")
            i = next((self.kb.items[c.sku] for c in self.cart if c.sku in m.skus or (cats and self.shop._category(self.kb.items[c.sku], {"category": cats}))), None)
        if not i and (m.slots.get("category") or m.skus) and m.ref != "this":
            return Reply(f"清单里没有这件。现在有{'、'.join(self._line_say(c) for c in self.cart)}，要去掉哪一件？", "clarify", "修改订单", [c.sku for c in self.cart])
        i = i or self.kb.items[self.cart[-1].sku]
        self.cart = [c for c in self.cart if c.sku != i.sku]
        if not self.cart:
            return Reply(f"{i.name}去掉了，清单空了。还想看什么？", "cart", "修改订单")
        self.expect = {"kind": "more_or_order"}
        total = sum(self.kb.items[c.sku].now * c.qty for c in self.cart)
        return Reply(f"{i.name}去掉了。现在是{'、'.join(self._line_say(c) for c in self.cart)}，一共{yuan(total)}。还要别的吗？", "cart", "修改订单", [c.sku for c in self.cart])

    def _change(self, m) -> Reply | None:
        """换码、换色、改数量。试衣间里喊“换大一码”也走这里。"""
        size, color = m.slots.get("size"), m.slots.get("color")
        line = None
        if self.cart:
            cats = m.slots.get("category")
            line = next((c for c in self.cart if cats and self.shop._category(self.kb.items[c.sku], {"category": cats})), None) or next((c for c in self.cart if c.sku == self.focus), self.cart[-1])
        sku = line.sku if line else self.focus or (self.offers[0] if self.offers and re.search(r"颜色|别的色", m.text) else None)
        step = re.search(r"(大|小)一?(?:点的?)?(?:码|号)|换(大|小)", m.text)
        if not sku:
            if not step:
                return Reply("您想换哪一款？告诉我品类或者款名，我来查有没有别的颜色。", "clarify", "商品推荐") if re.search(r"换.{0,4}(?:颜色|色)", m.text) and not set(m.slots) & {"category", "no_color", "color"} else None
            i = self._pick(m)
            if not i:
                return Reply("您看中的是哪一款？说颜色加款式就行，比如黑色大衣，我帮您查有没有合适的码。", "clarify", "尺码")
            self.offers, self.focus = [i.sku], i.sku
            return Reply(f"{i.name}{self.shop.stock_say(i)}，您现在穿的是哪个码？", "item", "库存", [i.sku])
        i = self.kb.items[sku]
        if not size and step:
            ladder = list(i.sizes)
            now = (line.size if line else None) or self.want.get("size")
            if now in ladder:
                n = ladder.index(now) + (1 if (step[1] or step[2]) == "大" else -1)
                size = ladder[n] if 0 <= n < len(ladder) else None
                if size is None:
                    return Reply(f"{i.name}没有更{step[1] or step[2]}的码了，有{join(ladder)}。", "size", "尺码", [sku])
        n = re.search(r"(?:改成|改为|换成|变成|数量改)([一两二三四五六七八九\d])(?:件|双|个|条)", m.text)
        if n and line:
            from .text import count

            want, have = count(n[1]), self.shop.stock(sku, line.size)
            if have is not None and want > have:
                self.expect = {"kind": "more_or_order"}
                return Reply(f"{self._line_say(line)}只剩{have}件，先按{line.qty}件记着。要改几件跟我说。", "short", "修改订单", [sku])
            line.qty = want
            return self._confirm()
        if size and size_fits(i, size):
            if self.shop.stock(sku, size) == 0:
                return self._short(i, size, self._gone(i, size))
            self.want["size"] = size
            if line:
                line.size = size
                r = self._confirm()
                r.text = f"好的，换成{size}码。" + r.text
                return r
            r = Reply(f"好的，{i.name}{self.shop.stock_say(i, size)}。我请店员给您拿{size}码过来。", "ticket", "试衣换码", [sku])
            return r.act("ticket", kind="试衣换码", detail=f"{i.sku} {i.name} {size}码", place=self.here)
        if color:
            r = self.shop.find({"category": [i.category], "color": color, "size": self.want.get("size")}, exclude={sku}, limit=1)
            if r.picks and not r.relaxed:
                a = r.picks[0].item
                self.offers, self.focus = [a.sku], a.sku
                return Reply(f"这款没有{color[0]}，{color[0]}的有{a.name}，{yuan(a.now)}。想换成这款吗？可以说就要这件。", "offer", "修改订单", [a.sku])
            return Reply(f"这款只有{i.color_name or join(i.colors)}，暂时没有{color[0]}。", "no_color", "修改订单", [sku])
        if re.search(r"颜色|别的色", m.text):  # 没说要什么颜色：把同类里有的颜色报出来
            same = [x for x in self.kb.on_sale() if x.category == i.category and x.sku != sku and not set(x.colors) & set(i.colors) and self.shop.stock(x.sku) != 0][:3]
            if not same:
                return Reply(f"{i.name}只有{i.color_name or join(i.colors)}，同类里暂时没有别的颜色。", "no_color", "修改订单", [sku])
            self.offers, self.focus = [x.sku for x in same], None
            return Reply(f"这款是{i.color_name or join(i.colors)}。换颜色的话有" + "，".join(("" if any(c in x.name for c in (x.color_name, *x.colors) if c) else f"{x.color_name or join(x.colors)}的") + f"{x.name}{yuan(x.now)}" for x in same) + "。喜欢哪一款？", "offer", "商品推荐", list(self.offers))
        return None

    # ================= 试衣 =================
    def _fitting(self, m) -> Reply:
        i = self._pick(m)
        if not i and m.slots.get("category"):  # “拿件M码的大衣试试”：先把符合的说出来，再问试哪一款
            r = self._recommend(m, asked=True, then="想试哪一款？说第几款就行，我请店员拿过来。")
            if len(self.offers) != 1 or r.kind != "offer":
                if r.kind == "offer":
                    self.expect = {"kind": "which", "skus": list(self.offers), "ask": ["fitting"], "slots": {k: m.slots[k] for k in ("size", "sizes") if k in m.slots}}
                    r.topic = "试衣"
                return r
            i = self.kb.items[self.offers[0]]
        pid = next((k for k, p in self.kb.points.items() if p.get("private")), None)
        if i and i.group in (SHOE, *ONE):
            size = m.slots.get("size") or self.want.get("size")
            self.focus = i.sku
            if i.group == SHOE and not (size and size_fits(i, size)):
                self.expect = {"kind": "ask", "of": "shoe"}
                return Reply(f"{i.name}可以现场试。您穿多大码？{self.shop.stock_say(i)}。", "ask_size", "试衣", [i.sku])
            text = f"{i.name}可以现场试，我请店员拿{size + '码' if i.group == SHOE else ''}给您，旁边沙发可以坐着试。"
            return Reply(text, "ticket", "试衣", [i.sku]).act("ticket", kind="试穿取货", detail=f"{i.sku} {i.name} {size or ''}", place=self.here)
        if not pid:
            return self._staff(m, "顾客想试穿")
        r = Reply("", "fitting", "试衣", [i.sku] if i else [])
        if i:
            self.focus = i.sku
            size = m.slots.get("size") or self.want.get("size") or self._from_body(m, i)
            if size and size_fits(i, size) and self.shop.stock(i.sku, size) == 0:
                return self._short(i, size, self._gone(i, size))
            tag = f"{size}码" if size and size_fits(i, size) else ""
            r.text = f"好的，我请店员把{i.name}{tag}送到试衣间。"
            r.act("ticket", kind="试衣取货", detail=f"{i.sku} {i.name} {tag}", place=pid)
        if self.here == pid:
            r.text += "试衣间就在这里，我在外面等您。"
            return r
        self.expect = {"kind": "guide", "point": pid, "sku": None}
        r.text += f"试衣间在{self.kb.points[pid].get('say', '店里')}，要我带您过去吗？"
        return r

    # ================= 转人工与问题受理 =================
    def _staff(self, m, why="") -> Reply:
        self.expect = None
        return Reply("好的，我已经通知店员，请在这里稍等一下。", "ticket", "转人工").act("ticket", kind="转人工", detail=why or m.raw, place=self.here)

    def _issue(self, m, kind, word) -> Reply | None:
        if re.search(r"(?:能|可以|怎么|多久|几天|支持|包)(?:不能|不可以)?.{0,2}(?:退|换|拿回)|退换(?:货)?(?:政策|规则|吗|期)|怎么办|手续|流程|凭证|要带|运费|到账|^退?换?货$", m.text) and m.topics:
            return self._faq(m)
        if kind == "服务" and re.search(r"不一样|不对|不符|对不上|不一致|有出入", word):
            r = self._ticket(kind, m.raw)
            r.text = "不好意思，价格以吊牌和收银台为准。我请店员马上过来跟您核对，请在这里稍等。"
            return r
        if kind == "服务" and word in ("经理", "店长", "发票", "排队"):
            return self._faq(m) if m.topics else self._staff(m, m.raw)
        if kind == "设备" and word in ("设备", "没电") and not re.search(r"坏|不|故障|卡", m.text):
            return None
        if kind != "设备" and len(m.text) <= 6 and not m.ref and not m.slots.get("category"):
            # 只说了“我要投诉”“有问题”，补问一句再登记，工作人员才好处理
            self.expect = {"kind": "issue", "issue": kind, "detail": m.raw}
            ask = "能简单说一下是什么事吗？我直接转给店长。" if kind == "服务" else "能说一下是哪件商品、什么情况吗？我登记后马上转给店员。"
            return Reply("不好意思给您添麻烦了。" + ask, "ask_issue", f"{kind}问题", mood="sorry")
        return self._ticket(kind, m.raw)

    def _ticket(self, kind, detail) -> Reply:
        who = {"商品": "负责售后的店员", "设备": "负责设备的同事", "服务": "店长"}.get(kind, "店员")
        return Reply(f"实在抱歉。我已经登记为{kind}问题，转给{who}了，请在这里稍等，马上有人来处理。", "ticket", f"{kind}问题", mood="sorry").act("ticket", kind=f"{kind}问题", detail=detail, place=self.here, urgent=kind == "服务")

    def _lost(self, m) -> Reply:
        """丢了东西或捡到东西：登记下来请店员处理，有商场服务台的资料就一并告诉。"""
        self.expect = None
        if re.search(r"捡到", m.text) and not re.search(r"有没有|有人|谁|是不是", m.text):
            return Reply("谢谢您！请把东西交给店员，我已经通知店员过来了。", "ticket", "失物招领").act("ticket", kind="失物", detail=m.raw, place=self.here)
        f = self.kb.facilities.get("失物招领") or self.kb.facilities.get("服务台")
        tail = f"也可以问问商场{f.key}，{f.text}。" if f else ""
        return Reply(f"您别着急，我已经请店员过来帮您找，请在这里稍等。{tail}", "ticket", "失物招领", mood="sorry").act("ticket", kind="失物", detail=m.raw, place=self.here)

    def _not_ours(self, m) -> Reply | None:
        word = next((n for n, p in OTHERS if re.search(p, m.text)), "这一类")
        goods = self.kb.on_sale()
        if any(word in i.name + i.category + "".join(i.alias) for i in goods):
            return None
        groups = sorted({i.group for i in goods}, key=lambda g: -sum(i.group == g for i in goods))[:4]
        self.expect = {"kind": "ask", "of": "what"}
        return Reply(f"我这里登记的商品里没有{word}，主要是女装，{join(groups)}都有。您想看哪一类？", "none", "商品咨询")

    def _other_store(self, m) -> Reply:
        text, cats = "别家的价格和活动我没有资料，不敢乱说。", m.slots.get("category")
        hits = self._in_store(m) if cats else []
        if not hits:
            return Reply(text + "我们店里的款式和价格，您随便问。", "boundary", "超出范围")
        self._merge(m)
        self.expect = {"kind": "ask"}
        return Reply(f"{text}我们店也有{join(cats)}，要我挑两款给您看看吗？", "boundary", "超出范围", [i.sku for i in hits])

    # ================= 风格测试 =================
    _STYLE = [
        ("第一个问题：周末您更想，一去看展喝咖啡，二和朋友聚会，三出门旅行？", {"看展 咖啡 第一 一 安静": {"style": ["简约", "优雅"], "occasion": ["日常"]}, "聚会 朋友 第二 二 热闹": {"style": ["时髦"], "occasion": ["聚会"]}, "旅行 旅游 出门 第三 三 出去": {"occasion": ["旅行"], "feature": ["舒适"]}}),
        ("第二个问题：选一个颜色，一黑白灰，二大地色，三红绿蓝这样的亮色？", {"黑 白 灰 第一 一": {"color": ["黑色", "白色", "灰色"]}, "大地 驼 米 咖 棕 第二 二": {"color": ["驼色", "米色", "棕色"]}, "亮 红 绿 蓝 彩 粉 第三 三": {"color": ["红色", "蓝色", "绿色", "金色"]}}),
        ("最后一个：穿衣服您最在意，一显瘦显高，二暖和舒服，三特别好看？", {"瘦 高 第一 一": {"effect": ["显瘦", "显高"]}, "暖 舒服 第二 二": {"warm": ["保暖"], "feature": ["舒适"]}, "好看 特别 美 第三 三": {"style": ["优雅", "时髦"]}}),
    ]
    _TYPES = {("黑色", "effect"): "利落都市风", ("黑色", "warm"): "松弛极简风", ("黑色", "style"): "冷感高级风", ("驼色", "effect"): "知性利落风", ("驼色", "warm"): "温柔大地风", ("驼色", "style"): "法式优雅风", ("红色", "effect"): "明艳气场风", ("红色", "warm"): "元气活力风", ("红色", "style"): "复古浪漫风"}

    def _style_test(self, m) -> Reply:
        self.test = {}
        self.expect = {"kind": "style", "step": 0}
        return Reply("好呀，三个问题，三十秒测出您的穿搭风格。" + self._STYLE[0][0], "style", "风格测试", mood="happy", gesture="cheer")

    def _style_step(self, m, e, said="") -> Reply | None:
        step = e["step"]
        if m.has("staff", "bye"):
            return None
        if said == "quit" or m.no:
            return Reply("好的，不测了。想看什么、想去哪里，直接跟我说。", "ok", "风格测试")
        options = list(self._STYLE[step][1].values())
        pick = options[int(said) - 1] if said in ("1", "2", "3") else None
        if pick is None:
            pick = next((v for words, v in self._STYLE[step][1].items() if any(w in m.text for w in words.split() if w not in "第一第二第三")), None)
        if pick is None and (m.dontcare or m.yes):
            pick = options[0]
        if pick is None:
            if e.get("again"):
                pick = options[0]
            else:
                self.expect = {**e, "again": True}
                return Reply("说一、二或三就行。" + self._STYLE[step][0].split("：")[1], "style", "风格测试")
        for k, v in pick.items():
            self.test[k] = list(dict.fromkeys([*self.test.get(k, []), *v]))
        if step + 1 < len(self._STYLE):
            self.expect = {"kind": "style", "step": step + 1}
            return Reply("好的。" + self._STYLE[step + 1][0], "style", "风格测试")
        return self._style_result(next(iter(pick)))

    def _style_result(self, last) -> Reply:
        color = self.test.get("color", ["黑色"])[0]
        name = self._TYPES.get((color, last if last in ("effect", "warm") else "style"), "百搭简约风")
        for k in ("occasion", "style", "effect", "warm", "color"):
            if self.test.get(k):
                self.want[k] = self.test[k]
        items = self.shop.look(self.want, self.want.get("budget", {}).get("max"))
        self.want.pop("color", None)
        r = self._show_set(items, self.want.get("budget", {}).get("max"), "风格测试") if items else Reply("", "style_done", "风格测试")
        r.kind, r.mood, r.gesture = "style_done", "happy", "heart"
        r.text = f"测出来啦，您是{name}！" + r.text
        limited = next((p for p in self._promos() if p.quota), None)
        if limited and not self.promo:
            c = self._issue_coupon(limited)
            if c.kind == "coupon":
                r.text += c.text
                r.do += c.do
        return r

    # ================= 寒暄与其他 =================
    def _greet_text(self):
        return f"您好，我是导购机器人{self.robot}。找衣服、问路、试穿都可以问我。"

    def _social(self, name, m) -> Reply:
        talk = {
            "who": (f"我是{self.robot}，{self.store}的导购机器人。我可以推荐搭配、带路、查尺码和活动。", "自我介绍", "wave"),
            "help": ("我可以帮您挑衣服、比较和搭配、查价格库存，带您去货架和试衣间，还能帮您下单叫店员。您想先试哪一样？", "自我介绍", ""),
            "photo": ("好呀，我摆好姿势啦，三、二、一！", "互动合影", "heart"),
            "wave": ("您好呀！", "互动", "wave"),
            "shake": ("很高兴认识您！", "互动", "shake"),
            "clap": ("好嘞！", "互动", "clap"),
            "dance": ("店里人多，我就不跳大动作了，给您打个气！", "互动", "cheer"),
            "sing": ("我嗓子一般，还是帮您挑衣服更在行。想看点什么？", "闲聊", ""),
            "joke": (self.rng.choice(("为什么衣服总嫌衣柜小？因为它们都想出来见见您。", "我每天在店里走来走去，却从来不用买鞋，您说羡不羡慕？")), "闲聊", ""),
            "weather": ("我看不到实时天气。如果您觉得冷，我可以帮您挑保暖的外套。", "闲聊", ""),
            "time": ("时间您可以看一下手机，我怕报错。本店营业信息可以问我。", "闲聊", ""),
            "wifi": ("无线网我没有确认过的信息，可以问一下收银台的店员。", "网络", ""),
            "chat": (CHAT[int(m.about)][1] if m.about.isdigit() else "", "闲聊", ""),
            "outside": ("这个我帮不上忙，不想误导您。挑衣服、找位置、试衣下单这些我在行，您想先看哪样？", "超出范围", ""),
            "dialect": ("武汉话我听得懂一些，您尽管说。", "闲聊", ""),
            "praise": ("谢谢夸奖！我继续加油。还想看点什么？", "闲聊", "heart"),
            "thanks": ("不客气！还需要什么随时叫我。", "致谢", ""),
            "greet": (self._greet_text() if self.turns <= 1 else "我在呢，您说。", "问候", "wave"),
            "stop": ("好的，我不动。", "控制", ""),
            "go_on": ("好的。您想去哪里，或者想看什么？", "控制", ""),
            "cancel_guide": ("好的，不去了。需要时再叫我。", "控制", ""),
        }
        text, topic, gesture = talk[name]
        return Reply(text, "social", topic, mood="happy", gesture=gesture)

    def _bye(self, m) -> Reply:
        return Reply("好的，慢走，欢迎下次再来！", "bye", "告别", mood="happy", gesture="bye").act("end")

    def _ack(self, m) -> Reply | None:
        if len(m.intents) > 1:
            return None
        return Reply("好的，还需要什么随时跟我说。", "ok", "确认")

    def _wait(self, m) -> Reply:
        return Reply("好的，您慢慢看，我就在旁边。需要的时候叫我就行。", "wait", "自行浏览").act("ease")

    def _after_yes(self) -> Reply:
        if self.focus and self.kb.items[self.focus].spot not in ("", self.here):
            return self._guide(Meaning("", ""), self.kb.items[self.focus])
        if self.offers:
            i = self.kb.items[self.offers[0]]
            r = self._about(Meaning("", ""), i)
            r.text = ("先说第一款，" if len(self.offers) > 1 else "") + r.text
            return r
        return Reply("好的。您想看衣服、问路，还是找店员？", "clarify", "确认")

    def _unknown(self, m) -> Reply:
        if self.misses >= 1:
            self.expect = {"kind": "staff", "why": f"机器人没听懂：{m.raw}"}
            return Reply("这个我答不准，不想误导您。要我叫店员过来吗？", "unknown", "未识别")
        return Reply("不好意思，我没听明白。您可以说想买什么、想去哪里，比如，推荐一件外套，或者，试衣间在哪。", "unknown", "未识别")


def SIZE_SAY(size):
    return size if size.endswith("码") else f"{size}码"


def TAG(occasion):
    return {"通勤": "上班穿", "正式": "正式场合穿", "宴会": "参加宴会", "节日": "过节穿", "旅行": "出门旅行", "约会": "约会穿", "日常": "平时穿"}.get(occasion, occasion)
