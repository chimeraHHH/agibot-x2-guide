"""对照测试本身要公平：同一把尺子、同样的开局、同一个随机数出同一个结果。"""

import unittest

from pc2.ops import compare as C
from pc2.ops.stats import versus


class Compare(unittest.TestCase):
    def test_both_sides_start_equal_when_nothing_goes_wrong(self):
        for seed in range(3):
            for plain in (True, False):
                got = C.trip(("正常", seed, plain))
                self.assertTrue(got[2], got)

    def test_the_same_seed_gives_the_same_trip(self):
        for plain in (True, False):
            self.assertEqual(C.trip(("有人站在路上", 5, plain)), C.trip(("有人站在路上", 5, plain)))

    def test_reported_arrival_is_checked_against_the_true_position(self):
        name, plain, ok, false_alarm, _ = C.trip(("没到却报到达", 1, True))
        self.assertEqual((ok, false_alarm), (False, True))
        name, plain, ok, false_alarm, _ = C.trip(("没到却报到达", 1, False))
        self.assertEqual((ok, false_alarm), (True, False))

    def test_a_gap_is_only_claimed_over_the_abnormal_cases(self):
        row = lambda a, b: {"说明": "", "基线": {"次数": 4, "走到": a, "误报": 0, "用时中位秒": 1.0}, "本程序": {"次数": 4, "走到": b, "误报": 0, "用时中位秒": 1.0}}
        text = C.text({"正常": row(4, 0), "定位丢失": row(1, 3)})
        self.assertIn("1 类异常合计：基线 25.0%，本程序 75.0%，相差 50.0 个百分点", text)

    def test_field_walks_judged_bad_by_a_person_do_not_count(self):
        walk = lambda plain, ok, judge=None, sec=10: {"case": "有人站在路上", "plain": plain, "ok": ok, "judge": judge, "seconds": sec}
        got = versus([walk(True, True), walk(True, False), walk(False, True, True, 12), walk(False, True, False), {"case": None, "ok": True, "seconds": 3}])
        self.assertEqual(got, {"有人站在路上": {"plain": {"n": 2, "ok": 1, "s": 10}, "ours": {"n": 2, "ok": 1, "s": 12}}})


if __name__ == "__main__":
    unittest.main()
