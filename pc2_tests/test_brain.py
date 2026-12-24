"""导购大脑：听懂、推荐、比价、搭配、下单、转人工。"""

import json
import random
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pc2 import kb as kbmod
from pc2 import tables
from pc2.brain import lexicon as L
from pc2.brain.dialect import to_mandarin
from pc2.brain.dialog import Dialog
from pc2.brain.shop import suggest_size
from pc2.brain.text import clean, count, money, number, spoken

from . import score

ROOT = Path(__file__).resolve().parents[1]
SITE = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
KB = kbmod.load(ROOT / "pc2/demo/store", SITE)


class Text(unittest.TestCase):
    def test_numbers(self):
        for s, n in {"一千二": 1200, "两百五": 250, "一万五": 15000, "十五": 15, "二十": 20, "一千零五十": 1050, "三八": 38, "1599": 1599}.items():
            self.assertEqual(number(s), n, s)

    def test_money(self):
        self.assertEqual(money("一千五以内")["max"], 1500)
        self.assertEqual(money("五百到八百")["min"], 500)
        self.assertEqual(money("五百到八百")["max"], 800)
        self.assertFalse(money("两件"))

    def test_counts_and_speech(self):
        self.assertEqual(count("两"), 2)
        self.assertNotIn("%", spoken("羊毛80%"))
        self.assertEqual(clean("  请问，鞋子在哪？"), "鞋子在哪")

    def test_dialect(self):
        for s, want in {"这个几多钱": "多少钱", "有冇得": "有没有", "把我看哈": "给我看一下", "带我克": "去", "厚滴": "厚", "蛮好看": "很好看"}.items():
            self.assertIn(want, to_mandarin(clean(s))[0], s)

    def test_dialect_keeps_ordinary_words(self):
        for s in ("什么时候开门", "怎么走", "给孩子买双袜子", "这么贵", "我想买羊羔毛的"):
            got, hits = to_mandarin(clean(s))
            self.assertEqual((got, hits), (clean(s), 0), s)

    def test_corrector(self):
        fix = KB.nlu.corrector.fix
        self.assertEqual(fix("是衣间在哪")[0], "试衣间在哪")
        self.assertEqual(fix("有没有域融服")[0], "有没有羽绒服")
        for s in ("我想试一件", "买大一点的", "给孩子买", "我们先看看", "这个是什么"):
            self.assertEqual(fix(s)[0], s)


class Understanding(unittest.TestCase):
    def slots(self, text):
        return KB.nlu.parse(text).slots

    def test_half_heard_yes(self):
        for s in ("跑的走吧", "套的走吧", "好的揍吧", "那就走吧"):
            m = KB.nlu.parse(s)
            self.assertTrue(m.soft and not m.yes, s)
        for s in ("不走吧", "先不走吧", "等下走吧", "你走吧", "下次可以", "算了走吧", "妈妈走吧", "可以吗", "好的再见", "带我去看鞋子"):
            self.assertFalse(KB.nlu.parse(s).soft, s)

    def test_half_heard_yes_starts_guiding_but_never_places_an_order(self):
        d = Dialog(KB, rng=random.Random(1), reach=lambda p: True)
        d.hear("带我去鞋区")
        self.assertEqual(d.hear("跑的走吧").kind, "go")
        d = Dialog(KB, rng=random.Random(1), reach=lambda p: True)
        d.hear("我要买驼色双面呢大衣M码一件")
        d.hear("就这些")
        self.assertEqual(d.expect["kind"], "confirm")
        self.assertNotEqual(d.hear("跑的可以").kind, "submit")

    def test_conditions(self):
        s = self.slots("想买一件上班穿的黑色大衣，一千八以内，M码，不要太紧")
        self.assertEqual((s["category"], s["color"], s["size"], s["budget"]["max"]), (["大衣"], ["黑色"], "M", 1800))
        self.assertIn("通勤", s["occasion"])

    def test_negation(self):
        s = self.slots("裙子不要黑色的")
        self.assertEqual((s["category"], s["no_color"]), (["裙子"], ["黑色"]))
        self.assertNotIn("color", s)

    def test_body(self):
        for text, want in {"一米六五一百一十斤": (165, 110), "身高158体重48公斤": (158, 96), "1米6，98斤": (160, 98)}.items():
            b = self.slots(text)["body"]
            self.assertEqual((b["height"], b["weight"]), want, text)

    def test_single_characters_need_context(self):
        self.assertNotIn("category", self.slots("帮我包起来"))
        self.assertNotIn("color", self.slots("我明白了"))

    def test_size_advice(self):
        self.assertEqual(suggest_size(160, 98), "S")
        self.assertEqual(suggest_size(165, 110), "M")
        self.assertEqual(suggest_size(170, 130), "XL")


class Shopping(unittest.TestCase):
    def setUp(self):
        self.stock = {}
        self.d = Dialog(KB, self.left, today=lambda: date(2026, 12, 24), rng=random.Random(1), coupon=lambda p: "1234")

    def left(self, sku, size=None):
        if (sku, size) in self.stock:
            return self.stock[(sku, size)]
        return KB.items[sku].stock(size)

    def say(self, *lines):
        for x in lines:
            r = self.d.hear(x)
        return r

    def test_every_offer_meets_the_stated_conditions(self):
        rng = random.Random(5)
        cats = ["大衣", "羽绒服", "毛衣", "连衣裙", "裤子", "鞋子", "包包", "围巾"]
        colors = ["黑色", "白色", "米色", "红色", "棕色", "蓝色"]
        bad = []
        for _ in range(300):
            c, col, top = rng.choice(cats), rng.choice(colors), rng.choice([300, 500, 800, 1200, 2000])
            self.d.reset()
            r = self.d.hear(f"想买{col}的{c}，{top}以内")
            if r.kind != "offer" or r.topic == "缺货替代":
                continue
            for sku in r.skus:
                i = KB.items[sku]
                if i.now > top or col not in i.colors or c not in (i.category, i.group):
                    bad.append((c, col, top, sku))
        self.assertEqual(bad, [])

    def test_prices_in_replies_come_from_the_catalogue(self):
        import re

        known = {i.now for i in KB.items.values()} | {i.price for i in KB.items.values()}
        for text in ("推荐一件大衣", "驼色大衣多少钱", "有什么裙子", "鞋子有哪些", "D112多少钱"):
            self.d.reset()
            for n in re.findall(r"(\d+)元", self.d.hear(text).text):
                self.assertIn(int(n), known, text)

    def test_says_how_the_closest_item_differs(self):
        r = self.say("想要一件五百块以内的红色大衣")
        self.assertEqual(r.topic, "缺货替代")
        self.assertIn("没有完全符合", r.text)
        self.assertRegex(r.text, "超出预算|是蓝色|是驼色|是黑色")

    def test_multi_turn_preferences_accumulate(self):
        r = self.say("想看外套", "上班穿", "一千五以内", "不要黑色")
        for sku in r.skus:
            i = KB.items[sku]
            self.assertEqual(i.group, "外套")
            self.assertLessEqual(i.now, 1500)
            self.assertNotIn("黑色", i.colors)

    def test_switching_category_keeps_general_preferences(self):
        self.say("想买上班穿的大衣，两千以内")
        r = self.say("还是看看鞋子吧")
        self.assertTrue(all(KB.items[s].group == "鞋子" for s in r.skus))
        self.assertEqual(self.d.want["budget"]["max"], 2000)

    def test_out_of_stock_offers_a_reasoned_substitute(self):
        self.stock[("D101", "M")] = 0
        r = self.say("D101有M码吗")
        self.assertEqual(r.kind, "substitute")
        self.assertIn("暂时没有", r.text)
        self.assertNotEqual(r.skus, ["D101"])

    def test_compare_gives_a_recommendation(self):
        r = self.say("我怕冷，羽绒服和大衣哪个好")
        self.assertEqual(r.kind, "compare")
        self.assertIn("羽绒服", r.text.split("更建议")[-1])

    def test_outfit_stays_within_budget(self):
        for top in (1200, 1500, 2000, 3000):
            self.d.reset()
            r = self.say(f"帮我配一整套上班穿的，{top}以内")
            if r.kind == "set":
                self.assertLessEqual(sum(KB.items[s].now for s in r.skus), top)
                groups = [KB.items[s].group for s in r.skus]
                self.assertEqual(len(groups), len(set(groups)))

    def test_order_needs_explicit_confirmation(self):
        r = self.say("就要D101 M码")
        self.assertEqual(r.kind, "cart")
        r = self.say("没有了")
        self.assertEqual(r.kind, "confirm")
        self.assertEqual(r.do, [])
        r = self.say("确认")
        order = r.do[0]
        self.assertEqual((order["act"], order["total"], order["lines"][0]["size"]), ("order", 1599, "M"))

    def test_two_sizes_in_one_sentence(self):
        self.say("大衣和靴子一起买，三千以内", "都要")
        r = self.say("衣服M码，鞋子37")
        self.assertEqual(r.kind, "cart")
        self.assertEqual({c.size for c in self.d.cart}, {"M", "37"})

    def test_discount_is_never_stacked(self):
        self.say("我要领券", "就要D103 M码", "就要D502 37码", "没有了")
        r = self.d.last
        self.assertEqual(r.kind, "confirm")
        self.assertIn("减50元", r.text)
        self.assertIn(f"应付{KB.items['D103'].now + KB.items['D502'].now - 50}元", r.text)

    def test_limited_coupon_only_after_claiming(self):
        self.say("就要D103 M码")
        self.assertNotIn("减50", self.say("没有了").text)

    def test_change_and_remove(self):
        self.say("就要D101 M码", "没有了")
        self.assertIn("L码", self.say("换大一码").text)
        self.say("再加D607")
        r = self.say("把围巾去掉")
        self.assertEqual([c.sku for c in self.d.cart], ["D101"])
        self.assertIn("去掉了", r.text)

    def test_arrival_makes_this_one_unambiguous(self):
        self.say("想买上班穿的大衣", "M码")
        self.d.arrived("coat")
        r = self.say("就要这件")
        self.assertEqual(r.kind, "cart")
        first = self.d.cart[0].sku
        self.d.arrived("coat")
        self.assertNotEqual(self.say("另一款多少钱").skus, [first])

    def test_which_one_then_answer(self):
        r = self.say("这个大衣多少钱")
        self.assertEqual((r.kind, r.topic), ("clarify", "价格"))
        self.assertIn("1699", self.say("黑色的").text)

    def test_unknown_facts_go_to_staff(self):
        r = self.say("充电宝在哪借")
        self.assertIn("没有确认过", r.text)
        self.assertEqual(self.say("好的").do[0]["kind"], "转人工")

    def test_unknown_twice_offers_staff(self):
        self.say("帮我算一下这个月工资")
        self.assertIn("叫店员", self.say("宇宙有多大呢").text)

    def test_never_claims_success_without_the_ledger(self):
        self.say("就要D101 M码", "没有了")
        r = self.say("确认")
        self.assertEqual(r.text, "")
        self.assertIn("没有记成功", self.d.ordered(None, "库存不足").text)

    def test_collision_report_is_urgent(self):
        r = self.say("你撞到我了")
        self.assertEqual({a["act"] for a in r.do}, {"halt", "ticket"})

    def test_style_test_ends_with_a_real_outfit_and_coupon(self):
        self.say("我想测一下风格", "二", "一")
        r = self.say("一")
        self.assertEqual(r.kind, "style_done")
        self.assertTrue(r.skus)
        self.assertEqual(r.do[0]["act"], "coupon")

    def test_catalogue_update_drops_removed_items(self):
        self.say("想买上班穿的大衣")
        import copy

        new = copy.copy(KB)
        new.items = {k: v for k, v in KB.items.items() if k != self.d.offers[0]}
        gone = self.d.offers[0]
        self.d.update_kb(new)
        self.assertNotIn(gone, self.d.offers)


# 场景 → 机器人问出这句话之前的对话。@ 表示走到了某个点位
SCENES = {
    "要带您过去吗": ["鞋子在哪里"], "还要别的吗": ["我要买驼色双面呢大衣M码一件"], "确认下单吗": ["我要买驼色双面呢大衣M码一件", "就这样"], "要叫店员吗": ["寄存处在哪"],
    "要什么码": ["我要买黑色收腰羊毛大衣"], "要多大的鞋": ["我要买深棕色毛里乐福鞋"], "您穿什么码": ["帮我推荐一件大衣"], "要看这款还是调货": ["燕麦色茧型羊绒大衣有L码吗"],
    "还要一条围巾": ["我要买驼色双面呢大衣M码一件", "再要一条围巾"], "还要一个手袋": ["驼色双面呢大衣M码一件", "再要一个黑色手袋"], "两件大衣挑哪件": ["推荐两件大衣"], "看了裙子之后": ["我要买驼色双面呢大衣M码一件", "再看看裙子"],
    "要带您走一圈吗": ["带我逛一圈"], "周末想做什么": ["测一下我适合什么风格"], "鞋区到了": ["带我去鞋区", "好", "@shoes"],
}


class ShortReplies(unittest.TestCase):
    """机器人反问之后的短句，见 replies.tsv。"""

    def test_every_reply_is_understood_in_context(self):
        n = 0
        for line in (Path(__file__).parent / "replies.tsv").read_text(encoding="utf8").splitlines():
            if not line or line.startswith("#"):
                continue
            scene, kinds, must, answers = line.split("\t")
            for text in answers.split():
                n += 1
                d = Dialog(KB, rng=random.Random(1), reach=lambda p: True)
                for x in SCENES[scene]:
                    d.arrived(x[1:]) if x[0] == "@" else d.hear(x)
                r = d.hear(text)
                with self.subTest(scene=scene, text=text):
                    self.assertIn(r.kind, kinds.split("|"), r.text)
                    self.assertTrue(re.search(must, r.text), f"缺“{must}”：{r.text}")
        self.assertGreater(n, 230)

    def test_the_question_is_asked_again_once_then_a_person_is_offered(self):
        d = Dialog(KB, rng=random.Random(1), reach=lambda p: True)
        d.hear("鞋子在哪里")
        self.assertIn("带您去鞋区吗", d.hear("咕噜咕噜").text)
        self.assertEqual(d.expect["kind"], "guide", "没听清时问题还在")
        self.assertIn("店员", d.hear("呱唧呱唧").text)

    def test_quantity_changes_respect_stock(self):
        d = Dialog(KB, rng=random.Random(1), reach=lambda p: True)
        d.hear("我要买驼色双面呢大衣M码一件")
        self.assertIn("只剩3件", d.hear("改成九件").text)
        self.assertEqual(d.cart[0].qty, 1)


class Corpus(unittest.TestCase):
    def test_development_corpus(self):
        bad = []
        for n, _, text, topics, must, never in score.rows(ROOT / "pc2_tests/corpus.tsv"):
            r, why = score.check(KB, text, topics, must, never)
            if why:
                bad.append(f"{n} {text}: {why} → {r.topic} {r.text}")
        self.assertEqual(bad, [])


class Catalogue(unittest.TestCase):
    def test_bad_rows_are_reported_and_skipped(self):
        k = kbmod.KB({"商品": [
            {"款号": "A1", "名称": "黑色大衣", "品类": "大衣", "价格": "999", "颜色": "黑色", "尺码库存": "S:1", "货位": "coat", "_row": 2},
            {"款号": "A1", "名称": "重复", "品类": "大衣", "价格": "1", "_row": 3},
            {"款号": "A2", "名称": "活动价高于原价", "品类": "大衣", "价格": "100", "活动价": "200", "_row": 4},
            {"款号": "A3", "名称": "", "品类": "大衣", "价格": "1", "_row": 5},
            {"款号": "A4", "名称": "尺码写错", "品类": "大衣", "价格": "10", "尺码库存": "S二件", "_row": 6},
            {"款号": "A5", "名称": "货位不存在", "品类": "大衣", "价格": "10", "尺码库存": "M:1", "货位": "moon", "_row": 7},
        ]}, SITE)
        self.assertEqual(sorted(k.items), ["A1", "A5"])
        self.assertEqual(len(k.issues), 5, k.issues)
        for row in ("第3行", "第4行", "A3", "第6行", "A5"):  # 每一处问题都能找回原来的那一行
            self.assertTrue(any(row in x for x in k.issues), row)

    def test_till_export_with_one_row_per_size(self):
        """收银系统的表：表头叫法不同，一行一个颜色尺码。同款不同色拆成两款，货位按品类推断并请人核对。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "商品.csv").write_text(
                "商品明细\n货号,品名,小类,颜色,尺码,吊牌价(元),售价,库存数量,面料\n"
                'A1,双面呢大衣,大衣,驼色,S,"1,899.00",1599,2,羊毛\nA1,双面呢大衣,大衣,驼色,M,"1,899.00",1599,3,羊毛\n'
                "A1,双面呢大衣,大衣,黑色,M,1899,1599,-1,羊毛\nB1,链条包,斜挎包,黑色,,599,,4,牛皮\nC1,神秘单品,杂项,红色,,99,,1,\n",
                encoding="utf8",
            )
            k = kbmod.load(p, SITE)
        self.assertEqual({s: (i.name, i.price, i.now, i.sizes, i.spot) for s, i in k.items.items()}, {
            "A1-驼色": ("驼色双面呢大衣", 1899, 1599, {"S": 2, "M": 3}, "coat"),
            "A1-黑色": ("黑色双面呢大衣", 1899, 1599, {"M": 0}, "coat"),
            "B1": ("链条包", 599, 599, {"均码": 4}, "bags"),
            "C1": ("神秘单品", 99, 99, {}, ""),
        })
        self.assertTrue(any("请核对" in x for x in k.issues))
        self.assertTrue(any("杂项" in x and "不认识" in x for x in k.issues))

    def test_dates_written_by_spreadsheets(self):
        self.assertEqual({kbmod._day(x) for x in ("2027-01-11", "2027/1/11", "2027年1月11日", "46398")}, {date(2027, 1, 11)})

    def test_blank_template_matches_the_program(self):
        """模板的表名、必填列、下拉选项都要和程序对得上；预置的空行只提示，不当作资料。"""
        book = tables.read_xlsx(ROOT / "docs/机器人/店方资料模板.xlsx")
        self.assertEqual(kbmod.FILES.keys() - book.keys(), set())
        rows = {n: next(r for r in tables.xlsx_rows(ROOT / "docs/机器人/店方资料模板.xlsx")[n] if r[0]) for n in kbmod.FILES}
        for name, need in kbmod.FILES.items():
            self.assertLessEqual(set(need), set(rows[name]), name)
        site = json.loads((ROOT / "pc2/site_template.json").read_text(encoding="utf8"))
        picks = {k: [r[k] for r in book["选项"] if r.get(k)] for k in ("品类", "货位和点位")}
        self.assertEqual({p["name"] for p in site["points"].values() if p.get("kind") not in ("way", "home")}, set(picks["货位和点位"]))
        self.assertNotIn("其他", {L.group_of(c) for c in picks["品类"]})
        book["商品"] = [{"款号": f"X{n}", "名称": f"样品{n}号", "品类": c, "价格": "100", "尺码库存": "M:1", "_row": n} for n, c in enumerate(picks["品类"], 4)]
        k = kbmod.KB(book, site)
        self.assertEqual(len(k.on_sale()), len(picks["品类"]))
        self.assertEqual(list(k.faqs), ["隐私"])  # 其余都要等店方填
        self.assertTrue(any("缺少回答" in x for x in k.issues))

    def test_demo_catalogue_is_clean_and_marked_as_demo(self):
        self.assertEqual(KB.issues, [])
        self.assertTrue(KB.demo)


class SmallTalkInTheShop(unittest.TestCase):
    """长稳压测里没听懂或出错过的说法。"""

    def setUp(self):
        from pc2.ops.world import World

        self.w = World()
        self.w.run(5)
        self.w.walk_in()
        self.w.run(8)

    def topic(self, *lines):
        for x in lines:
            self.w.tell(x)
        return self.w.last("answer")

    def test_asking_for_cheaper_before_seeing_anything(self):
        self.assertNotEqual(self.topic("便宜点")["reply"], "unknown")
        self.assertIsNone(self.w.last("dialog_error"))

    def test_acknowledging_is_not_a_question(self):
        self.assertEqual(self.topic("好的知道了")["reply"], "ok")

    def test_call_them_after_a_failed_answer(self):
        self.assertEqual(self.topic("帮我订张机票", "叫吧")["topic"], "转人工")

    def test_buying_what_was_just_picked(self):
        self.assertEqual(self.topic("想买双走路舒服的鞋", "就要第一件", "37码", "好，就买这些")["reply"], "confirm")

    def test_other_colours_come_from_stock(self):
        a = self.topic("想买件上班穿的大衣", "换个颜色")
        self.assertEqual(a["reply"], "offer")
        self.assertTrue(a["skus"])

    def test_garment_defects_become_tickets(self):
        for x in ("这件衣服上有个洞", "扣子少了一颗", "那条裤子勾丝了"):
            self.setUp()
            self.assertEqual(self.topic(x)["topic"], "商品问题", x)

    def test_a_bug_in_the_dialogue_never_stops_the_service(self):
        self.w.sv.dialog._route = lambda m: 1 / 0
        self.w.tell("带我去鞋区")
        self.assertEqual(self.w.last("dialog_error")["why"], "ZeroDivisionError: division by zero")
        self.assertTrue(self.w.led.tickets())


if __name__ == "__main__":
    unittest.main()
