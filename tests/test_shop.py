from guide.data import load_demo
from guide.dialogue import constraints, number
from tests.support import SimCase


class TestStore(SimCase):
    def test_T01_dwell_repeat_cooldown(self):
        for t, out in [(1999, "ignored"), (2000, "greet"), (8000, "ignored")]:
            self.assertEqual(self.send("presence", dwell_ms=t)["kind"], out)
        self.say("谢谢")
        self.tick(19)
        self.assertEqual(self.send("presence", dwell_ms=2500)["kind"], "ignored")
        self.tick()
        self.assertEqual(self.send("presence", dwell_ms=2500)["kind"], "greet")

    def test_T02_faq_conflicts(self):
        self.assertEqual(self.say("ANNA ABIGAL 几点关门？")["topic"], "hours")
        self.assertEqual(self.say("有什么促销")["topic"], "campaign")
        self.assertEqual(self.say("厕所和停车场在哪？")["kind"], "clarify")

    def test_T03_unverified_details(self):
        for text in ["客服电话", "停车费", "可以保证有货吗", "天气如何", "会员积分"]:
            self.assertEqual(self.say(text)["kind"], "unknown")
        self.say("好的")
        self.assertEqual(self.tickets[0]["detail"], "会员积分")
        self.assertEqual(self.tickets[0]["category"], "服务")

    def test_T03_expired_sources(self):
        for key, text in [
            ("catalog", "C01多少钱"),
            ("faq", "开门时间"),
            ("layout", "带我去服饰区"),
        ]:
            self.send("end")
            cfg = load_demo()
            cfg[key]["valid_until"] = "2010-01-02"
            self.publish(cfg, self.engine.snapshot()["revision"])
            self.assertEqual(self.say(text)["kind"], "unknown")
            self.assertIsNone(self.state["pending"])

    def test_T04_directions(self):
        for text, word in [
            ("卫生间呢", "东侧"),
            ("停车场呢", "地下一层"),
            ("餐厅呢", "三层"),
            ("商场开放时间", "10:30"),
        ]:
            self.assertIn(word, self.say(text)["text"])
            self.assertIsNone(self.state["pending"])

    def test_T05_homonyms_and_position(self):
        for pos, choice in [("门内迎宾点", "东区"), ("服饰区", "西区")]:
            result = self.say("带我去服务台")
            self.assertEqual(result["kind"], "clarify")
            r = self.say(choice)
            self.assertIn(pos, r["text"])
            self.assertIn(choice + "服务台", r["text"])
            self.assertIsNone(self.state["pending"])
            if pos == "门内迎宾点":
                self.start()
                self.tick(8)
        self.fault("lost")
        self.assertEqual(self.say("西边服务台")["kind"], "unknown")

    def test_T06_verbal_only(self):
        for text in [
            "带我去鞋包区",
            "带我去洗手间",
            "领我去试衣间",
            "带我去火车站",
            "带我去收银台",
        ]:
            self.say(text)
            self.assertIsNone(self.state["pending"])
            self.assertNotEqual(self.send("confirm")["kind"], "start")
            self.assertEqual(self.tick(20)["pose"], [178, 374])

    def test_T11_checkout(self):
        self.assertIn("ANNA ABIGAL", self.say("你们是什么店")["text"])
        self.assertIn("不能收款", self.say("我要付款")["text"])
        self.assertIn("核实", self.say("B03库存")["text"])

    def test_T12_price_and_source(self):
        self.assertIn("699 元", self.say("C01多少钱")["text"])
        self.assertIn("759 元", self.say("c02")["text"])
        self.assertEqual(self.say("C99多少钱")["kind"], "unknown")
        self.assertNotIn("199", self.say("C06多少钱")["text"])
        out = self.say("C05")
        self.assertIn("缺货", out["text"])
        self.assertNotIn("C05", out["skus"])

    def test_T17_constraints_and_tryon(self):
        intro = self.say("面试穿的深色外套，一千以内")
        self.assertEqual(intro["kind"], "clarify")
        self.assertEqual(len(self.tickets), 0)
        self.assertEqual(self.say("M码")["skus"], ["C01", "C02"])
        self.assertEqual(self.say("第三件")["kind"], "clarify")
        self.assertEqual(self.say("带我看看第二件")["target"], "S1")
        self.assertEqual(self.tick(80)["pose"], [178, 374])
        self.say("好")
        self.assertIn("C02", self.tick(8)["text"])
        self.assertEqual(self.say("再配个包，总价也不能超")["total"], 978)
        self.say("想试穿外套")
        self.assertEqual((self.tickets[0]["sku"], self.tickets[0]["location"]), ("C02", "S1"))

    def test_T17_preferences(self):
        self.assertEqual(self.say("外套宽松，预算八百")["skus"], ["C02"])
        self.assertEqual(self.say("改到六百")["kind"], "none")
        self.assertEqual(self.say("带我看C04")["kind"], "clarify")
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.say("预算不限")["skus"], ["C02", "C03"])
        self.assertEqual(self.say("XXL码")["kind"], "none")

    def test_T06_unknown_destination_after_selection(self):
        self.say("C01")
        self.assertEqual(self.say("带我去火车站")["kind"], "unknown")
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.say("带我去服饰区和鞋包区")["kind"], "clarify")
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.say("从门口带我去服饰区")["target"], "S1")

    def test_T17_size_before_category(self):
        self.assertEqual(self.say("我穿XL码，深色，预算900")["kind"], "clarify")
        self.assertEqual(self.say("外套")["skus"], ["C02"])

    def test_T17_numbers(self):
        for value, expected in [
            ("一千二", 1200),
            ("两千零五", 2005),
            ("一百五十", 150),
            ("十", 10),
            ("1200", 1200),
        ]:
            self.assertEqual(number(value), expected)
        self.assertEqual(constraints("低于699元")["budget"], 698)

    def test_T18_switch_product(self):
        self.say("看深色外套M码")
        self.assertEqual(self.say("第一件")["skus"], ["C01"])
        self.assertIn("短款轻呢", self.say("换一件")["text"])
        self.assertEqual(self.say("换一件")["skus"], ["C01"])

    def test_T19_contextual_route(self):
        cfg = load_demo()
        cfg["layout"]["edges"][1]["enabled"] = True
        self.publish(cfg)
        self.say("带我去看外套")
        self.assertIn("通勤装", self.say("好")["text"])
        self.tick(2)
        self.assertEqual(self.say("改带我去鞋包区")["kind"], "proposal")
        out = self.say("好")
        self.assertIn("配饰", out["text"])
        self.assertNotIn("通勤装", out["text"])
        self.assertEqual(self.tick(30)["target"], "S2")

    def test_T20_queue_isolation(self):
        self.say("千元以内的外套", visitor="A")
        self.assertEqual(self.say("想买个包", visitor="B")["kind"], "queued")
        self.assertEqual(self.say("第二件", visitor="B")["kind"], "ignored")
        self.assertEqual(self.state["slots"]["category"], "外套")
        self.assertEqual(self.say("再见", visitor="A")["sid"], 1)
        self.assertEqual(self.state["visitor"], "B")
        self.assertEqual(self.state["slots"], {})
        self.assertEqual(self.state["offers"], [])
        self.assertEqual(self.say("第二件")["kind"], "clarify")
        with self.assertRaises(ValueError):
            self.say("确认", session=1)

    def test_T21_reprice_and_rollback(self):
        self.say("带我去看C01")
        bundle = load_demo()
        bundle["catalog"]["items"][0].update(price=789, point="S2")
        self.publish(bundle)
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.say("确认")["kind"], "clarify")
        self.say("谢谢")
        self.assertIn("789 元", self.say("C01")["text"])
        self.assertEqual(self.say("带我去看C01")["kind"], "directions")
        with self.assertRaises(ValueError):
            self.send("rollback", base=1, version=1)
        self.send("rollback", base=2, version=1)
        self.assertIn("699 元", self.say("C01")["text"])
        self.assertEqual(self.engine.snapshot()["revision"], 3)

    def test_T22_recalculate_pair_after_stock_change(self):
        self.say("C01")
        self.assertEqual(self.say("再配个包")["kind"], "clarify")
        self.assertEqual(self.say("一千以内")["total"], 918)
        cfg = load_demo()
        next(i for i in cfg["catalog"]["items"] if i["sku"] == "B01")["stock"] = "sold_out"
        r = self.publish(cfg)
        self.assertIn("缺货", r["text"])
        self.assertEqual(r["replacement"]["skus"], ["C01", "B03"])
        self.assertEqual(r["replacement"]["total"], 888)
        self.assertIn("需店员核实", r["text"])
        self.assertIsNone(self.state["pending"])

    def test_T17_spoken_budget_and_revised_selection(self):
        self.assertEqual(self.say("我只有三百，想看外套中码")["kind"], "none")
        self.assertEqual(self.say("改成一千，深色的")["skus"], ["C01", "C02"])
        self.assertEqual(self.say("第二件，最多五百元，带我去看")["kind"], "none")
        self.assertIsNone(self.state["pending"])
        self.assertEqual(self.state["slots"]["budget"], 500)

    def test_T17_exclusions_and_reversal(self):
        self.assertEqual(self.say("黑色外套M码")["skus"], ["C01", "C04"])
        self.assertEqual(self.say("别要黑色了")["skus"], ["C02", "C03"])
        self.assertEqual(self.say("还是要黑色的")["skus"], ["C01", "C04"])
        self.assertEqual(self.say("不要黑色了，换成浅色")["skus"], ["C03"])

    def test_T22_bare_budget_and_unverified_alternative(self):
        self.say("C01")
        self.say("再配个包")
        reply = self.say("900")
        self.assertTrue(reply["stock_check"])
        self.assertEqual(reply["total"], 888)
        self.assertIn("库存待核实", reply["text"])
        self.assertEqual(self.state["basket"], ["C01"])
        self.assertEqual(self.say("再配个包，总预算一千")["total"], 918)
        self.assertEqual(self.state["basket"], ["C01", "B01"])

    def test_T03_unsupported_requests(self):
        for q in ["扫码可以吗", "有没有店员的私人微信", "车库每小时多少钱", "车位收费吗"]:
            self.assertEqual(self.say(q)["kind"], "unknown")
        self.assertFalse(self.tickets)

    def test_T22_reject_over_budget(self):
        self.say("C02")
        self.assertEqual(self.say("再配个包，总价900以内")["kind"], "none")
        self.assertEqual(self.state["basket"], ["C02"])
