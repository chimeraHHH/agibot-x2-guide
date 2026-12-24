"""技能包：35 条自测用例、单独调用的规矩、和营业流程互不干扰。"""

import unittest

from pc2.ops import skill_check, stats
from pc2.ops.world import World
from pc2.skills import REG, Skills


def world(**kw):
    w = World(**kw)
    Skills(w.sv)
    w.run(3)
    return w


class SelfCheck(unittest.TestCase):
    def test_every_case_behaves_as_written(self):
        rows = skill_check.run()
        for r in rows:
            with self.subTest(skill=r["skill"], about=r["about"]):
                self.assertTrue(r["ok"], r["shown"])
        kinds = {(r["skill"], r["kind"]) for r in rows}
        for name in REG:
            for kind in ("正常", "异常"):
                self.assertIn((name, kind), kinds, "每个技能都要有正常和异常用例")


class CaseTable(unittest.TestCase):
    def test_every_automated_check_is_in_the_case_table(self):
        """交给评委的用例集和实际运行的测试一一对得上：没有空口说的用例，也没有漏写的测试。"""
        from pc2_tests import run_cases

        have = {f"skill:{c[0]}/{c[2]}" for c in skill_check.CASES}
        for m in run_cases.MODULES:
            for suite in unittest.defaultTestLoader.loadTestsFromName(f"pc2_tests.test_{m}"):
                have |= {".".join([m, t.id().split(".")[-2], t.id().split(".")[-1][5:]]) for t in suite}
        cases = run_cases.cases()
        used = {x for c in cases for x in c["proof"]}
        self.assertEqual((used - have, have - used), (set(), set()))
        self.assertEqual({c["kind"] for c in cases}, {"正常", "边界", "异常"})


class Calling(unittest.TestCase):
    def test_descriptions_are_complete(self):
        for s in REG.values():
            for k in ("title", "use", "gives", "before", "fails", "proof"):
                self.assertTrue(getattr(s, k), f"{s.name}.{k}")

    def test_wrong_name_or_argument_is_explained(self):
        w = world()
        self.assertIn("没有“fly”这个技能", w.sv.staff_skill("fly")["why"])
        self.assertIn("不认识参数 where", w.sv.staff_skill("guide", {"where": "鞋区"})["why"])
        got = w.sv.staff_skill("guide")
        self.assertEqual(w.sv.skills.runs[got["run"]]["state"], "refused")

    def test_one_at_a_time_and_never_during_a_visit(self):
        w = world()
        self.assertTrue(w.sv.staff_skill("guide", {"to": "鞋区"})["ok"])
        w.run(2)
        self.assertIn("还没执行完", w.sv.staff_skill("stats")["why"])
        w = world()
        w.sv.hear("你好", near=True, call=True)
        self.assertIn("正在接待顾客", w.sv.staff_skill("guide", {"to": "鞋区"})["why"])
        self.assertTrue(w.sv.staff_skill("ask", {"text": "几点关门"})["ok"], "不占用机器人的技能照常可用")

    def test_question_skill_does_not_disturb_the_customer(self):
        w = world()
        w.sv.hear("帮我推荐一件大衣", near=True, call=True)
        w.run(1)
        before = list(w.sv.dialog.offers)
        skill_check.call(w, "advise", {"text": "想要一双鞋"})
        self.assertEqual(w.sv.dialog.offers, before)

    def test_goes_home_by_itself_after_a_walk_in_open_hours(self):
        w = world()
        self.assertEqual(skill_check.call(w, "guide", {"to": "鞋区"})["state"], "ok")
        self.assertTrue(w.run(120, until=lambda: w.sv._here() == w.sv.home and w.sv.mode == "idle"))

    def test_customer_statistics_ignore_skill_runs(self):
        w = world()
        a = w.clock.wall() - 3600
        for name, args in (("order", {"text": "驼色双面呢大衣M码一件"}), ("coupon", {"promo": "见面礼"}), ("handoff", {"text": "这件衣服破了个洞"}), ("guide", {"to": "鞋区"})):
            self.assertEqual(skill_check.call(w, name, args)["state"], "ok", name)
        k = stats.kpi(w.led, a, w.clock.wall() + 1)
        self.assertEqual([k[x] for x in ("sessions", "orders", "coupons", "tickets", "guides")], [0, 0, 0, 0, 0])

    def test_a_skill_that_lies_is_caught_by_the_check(self):
        w = world()
        real = REG["explain"].run
        try:
            def liar(sv, item):
                got = yield from real(sv, item)
                return {**got, "said": got["said"].replace("1599", "99")}

            REG["explain"].run = liar
            got = skill_check.call(w, "explain", {"item": "D101"})
        finally:
            REG["explain"].run = real
        self.assertEqual(got["state"], "failed")
        self.assertIn("价格属实", got["why"])


if __name__ == "__main__":
    unittest.main()
