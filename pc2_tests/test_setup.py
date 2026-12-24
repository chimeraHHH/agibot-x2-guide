"""现场调试工具：从空白场地到能带路，全程按手机上的操作顺序走一遍。"""

import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path

from pc2.ops.setup import Setup
from pc2.ops.world import DEMO, World

BLANK = Path(__file__).resolve().parents[1] / "pc2/site_template.json"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def world(self, site=None, **kw):
        site = site or json.loads(BLANK.read_text(encoding="utf8"))
        (self.dir / "site.json").write_text(json.dumps(site, ensure_ascii=False), encoding="utf8")
        w = World(5, site=site, **kw)
        self.addCleanup(w.led.db.close)
        w.setup = Setup(w.sv, self.dir)
        w.run(1)
        return w

    def do(self, w, op, ok=True, **a):
        got = w.sv.staff_setup(op, who="小李", **a)
        self.assertEqual(got["ok"], ok, got)
        return got

    def drive(self, w, x, y, yaw=None):
        """遥控走到某处：先转向再走，每步 0.1 秒。"""
        b = w.body
        while math.dist((b.x, b.y), (x, y)) > 0.02:
            aim = math.atan2(y - b.y, x - b.x)
            turn = math.atan2(math.sin(aim - b.yaw), math.cos(aim - b.yaw))
            w.robot.drive(min(0.05, math.dist((b.x, b.y), (x, y))) if abs(turn) < 0.05 else 0.0, max(-0.4, min(0.4, turn)))
            w.run(0.1)
        if yaw is not None:
            b.yaw = yaw
        w.run(1.5)


class FromBlank(Base):
    def test_blank_store_talks_but_never_walks(self):
        """还没标点时也能开门接客：口头指路、请店员带，绝不自己走。"""
        w = self.world()
        w.walk_in()
        w.run(12)
        self.assertTrue(w.events("greet"))
        said = w.tell("带我去试衣间")
        self.assertNotIn("我带您", said.replace("要请店员带您", ""))
        self.assertIn("店员", said)
        w.run(20)
        self.assertFalse(w.events("nav_start"))
        self.assertEqual(w.body.walked, 0)

    def test_map_mark_walk(self):
        """建图 → 保存 → 标接待点 → 走线标鞋区、试衣间 → 试走 → 验收 → 开门带路。"""
        w = self.world()
        self.do(w, "map_start", ok=False)  # 营业中不许动场地
        w.sv.staff_open(False)
        self.do(w, "map_start")
        w.run(5)
        self.do(w, "mark", ok=False, id="home")  # 建图时没有定位，不能标
        self.do(w, "map_save", ok=False, name="坏 名字")
        self.do(w, "map_save", name="anna_1")
        w.run(12)
        m = w.sv.site["map"]
        self.assertEqual((m["name"], w.robot.state.slam), ("anna_1", 3))
        self.assertEqual(json.loads((self.dir / "site.json").read_text())["map"]["id"], m["id"])

        self.do(w, "mark", id="home")
        self.do(w, "trail", on=True)
        self.drive(w, 3, 0)
        self.drive(w, 3, 2, yaw=0.0)
        self.do(w, "mark", id="shoes")
        self.drive(w, 6, 2, yaw=1.57)
        self.do(w, "mark", id="fitting")
        self.do(w, "trail", on=False)
        paths = w.sv.site["paths"]
        self.assertEqual([p[:2] for p in paths], [["home", "shoes"], ["shoes", "fitting"]])
        via = paths[0][2]["via"]
        self.assertTrue(any(math.dist(v, (3, 0)) < 0.15 for v in via), via)  # 拐角被记下来了
        self.assertLessEqual(len(via), 4)

        self.do(w, "round", rounds=1)
        w.run(200, until=lambda: not w.setup.queue and not w.sv.mover.active)
        w.run(1)
        walks = w.setup.walks
        self.assertEqual([x["goal"] for x in walks], ["shoes", "home", "fitting", "home"])
        self.assertTrue(all(x["ok"] and x["error"] < 0.6 for x in walks), walks)
        self.do(w, "judge", ok=True, cm=12)
        self.assertEqual(w.last("walk_judge")["cm"], 12)

        self.do(w, "versus", ok=False, point="shoes")  # 没选现场布置
        self.do(w, "versus", ok=False, point="home", case="一切正常")
        self.do(w, "versus", point="shoes", case="一切正常", rounds=2)
        w.run(400, until=lambda: not w.setup.queue and not w.sv.mover.active)
        self.assertEqual([(x["goal"], x["plain"]) for x in w.setup.walks[4:]], [("shoes", True), ("shoes", False), ("shoes", False), ("shoes", True)])
        self.assertEqual(w.sv._here(), "home")
        w.setup.look()
        w.run(2)  # 页面数据有人看才更新
        look = w.setup.look()
        self.assertEqual({k: (v["n"], v["ok"]) for k, v in look["versus"]["一切正常"].items()}, {"plain": (2, 2), "ours": (2, 2)})
        self.assertEqual(sum(x["n"] for x in look["sum"].values()), 4)  # 对照那几趟不算进验收表
        from pc2.ops import report
        page = report.html(w.led, 0, w.sv.wall() + 1, w.sv.site, w.sv.kb, "测试")
        for t in ("现场试走", "现场对照测试", "2/2，100%"):
            self.assertIn(t, page)

        w.sv.staff_open(True)
        w.run(2)
        w.walk_in()
        w.run(10)
        self.assertIn("鞋区", w.tell("我想去鞋区"))
        w.tell("好的")
        self.assertTrue(w.run(60, until=lambda: w.events("nav_end")))
        self.assertEqual(w.last("nav_end")["outcome"], "arrived")
        said = w.tell("收银台在哪")  # 这个点位还没标
        self.assertNotRegex(said, "我带您|要我带")

    def test_points_and_undo(self):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        w.sv.staff_open(False)
        n = len(w.sv.site["points"])
        self.do(w, "mark", id="home")
        b = w.body
        w.robot.drive(0.2, 0)
        w.run(0.1)
        self.do(w, "mark", ok=False, id="home")  # 还没停稳
        b.x, b.y = 1.2, 0.6
        w.run(1.5)
        self.do(w, "mark", name="新品 台", say="进门右手")
        pid = next(k for k, p in w.sv.site["points"].items() if p["name"] == "新品台")
        self.do(w, "mark", ok=False, name="又一个")  # 两个点位挨得太近
        self.do(w, "point", id=pid, aliases="新款区，新货", private=False)
        self.assertIn("新款区", w.sv.site["points"][pid]["aliases"])
        self.assertIn(pid, w.sv.kb.nlu.parse("新款区在哪").places)
        self.do(w, "link", a="home", b=pid)
        self.do(w, "unlink", a="home", b=pid)
        self.do(w, "drop", id=pid)
        self.assertNotIn(pid, w.sv.site["points"])
        for _ in range(5):
            self.do(w, "undo")
        self.assertEqual(len(w.sv.site["points"]), n)

    def test_a_point_named_battery_change_is_used_when_low(self):
        """现场标一个“换电点”，低电量时机器人就自己走过去等换电池。"""
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        w.sv.staff_open(False)
        g = w.sv.site["points"]["shoes"]
        w.body.x, w.body.y = g["x"] + 0.9, g["y"]
        w.run(1.5)
        self.do(w, "mark", name="换电点")
        self.assertIn("charge", w.sv.site["points"])
        self.do(w, "link", a="shoes", b="charge")
        w.body.x, w.body.y, w.body.yaw = (w.sv.site["points"]["home"][k] for k in ("x", "y", "yaw"))
        w.sv.staff_open(True)
        w.body.battery = 15
        self.assertTrue(w.run(150, until=lambda: w.sv.mode == "rest" and w.sv._here() == "charge"), (w.sv.mode, w.sv._here()))

    def test_moving_a_point_drops_its_old_paths(self):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        w.sv.staff_open(False)
        had = [p for p in w.sv.site["paths"] if "shoes" in p[:2]]
        self.assertTrue(had)
        g = w.sv.site["points"]["shoes"]
        w.body.x, w.body.y = g["x"] + 0.5, g["y"] + 0.3
        w.run(1.5)
        self.do(w, "mark", id="shoes")
        self.assertFalse([p for p in w.sv.site["paths"] if "shoes" in p[:2]])

    def test_new_map_clears_marks(self):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        w.sv.staff_open(False)
        self.do(w, "map_start")
        self.do(w, "map_save", name="anna_2")
        w.run(12)
        self.assertFalse([p for p in w.sv.site["points"].values() if p.get("x") is not None])
        self.assertEqual(w.sv.site["paths"], [])
        self.assertIn("重新标", w.setup.note)


class Locate(Base):
    def demo(self, **kw):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")), path=str(self.dir / "a.sqlite"), **kw)
        w.body.strict = True
        return w

    def off_at(self, w, point, whole=True):
        """在某个点位没了电（whole=False 只是程序重启），定位也没了。"""
        g = w.sv.site["points"][point]
        w.body.x, w.body.y, w.body.yaw = g["x"], g["y"], g["yaw"]
        w.run(40)  # 位置每 30 秒存一次
        w.power_cut(60, whole)
        w.body.slam = 0

    def test_restart_uses_last_pose(self):
        """在店里别处只是程序重启，直接按原来的位置找自己。"""
        w = self.demo()
        self.off_at(w, "shoes", whole=False)
        w.run(15)
        self.assertEqual((w.robot.state.slam, len(w.events("relocalize"))), (3, 1))
        self.assertLess(w.last("relocalized")["off"], 0.5)
        self.assertEqual(w.sv.doubt, "")

    def test_power_cycle_tries_home_first(self):
        """换电池要断电，人把它推回了接待点：先按接待点找，一次就找到。"""
        w = self.demo()
        self.off_at(w, "fitting")
        h = w.sv.site["points"]["home"]
        w.body.x, w.body.y, w.body.yaw = h["x"], h["y"], h["yaw"]
        w.run(15)
        self.assertEqual((w.robot.state.slam, len(w.events("relocalize"))), (3, 1))
        self.assertLess(w.last("relocalized")["off"], 0.5)

    def test_power_cycle_without_being_moved(self):
        """断电后没人推它：按接待点找不到，自动改按断电前的位置找。"""
        w = self.demo()
        self.off_at(w, "shoes")
        w.run(40)
        self.assertEqual(w.robot.state.slam, 3)
        self.assertEqual(len(w.events("relocalize")), 2)
        self.assertEqual(w.sv.doubt, "")

    def test_wrong_place_blocks_walking(self):
        """定位结果和估计差得远：不敢自己走，等店员核对。"""
        w = self.demo()
        w.body.strict = False
        w.run(40)
        w.power_cut(30)
        w.body.x, w.body.y, w.body.slam = 6.0, 2.0, 0
        w.run(20)
        self.assertTrue(w.sv.doubt)
        self.assertIn(w.sv.doubt, w.sv.mover.blockers())
        self.assertTrue([t for t in w.led.tickets() if "位置正确" in t["detail"]])
        w.sv.staff_place_ok("小李")
        w.run(1)
        self.assertNotIn("核对", "".join(w.sv.mover.blockers()))

    def test_staff_says_where_it_is(self):
        w = self.demo()
        g = w.sv.site["points"]["shoes"]
        w.body.x, w.body.y, w.body.slam = g["x"], g["y"], 0
        w.sv.staff_open(False)
        w.run(1)
        self.assertTrue(w.sv.staff_locate("小李", "shoes") is None)
        w.run(3)
        self.assertEqual(w.robot.state.slam, 3)

    def test_probe_finds_yaw_sign(self):
        w = self.demo()
        w.sv.staff_open(False)
        self.do(w, "probe", ok=False)  # 朝向和起点一样，测不出来
        w.body.yaw = 1.2
        w.run(1.5)
        self.do(w, "probe")
        w.run(20)
        self.assertIn("通过", w.setup.note)
        self.assertEqual(json.loads((self.dir / "site.json").read_text())["map"]["yaw_sign"], 1)

    def test_stays_closed_after_remote(self):
        """停业时用遥控器挪机器人，松手后仍是停业，不会自己开始营业或走动。"""
        w = self.demo()
        w.sv.staff_open(False)
        w.body.faults.remote = "rc"
        w.run(3)
        self.assertEqual(w.sv.mode, "manual")
        w.body.x = 2.0
        w.body.faults.remote = ""
        w.run(20)
        self.assertEqual(w.sv.mode, "closed")
        self.assertFalse(w.sv.mover.active)


class Exam(Base):
    def heard(self, w, *texts, snr=20.0):
        w.voice.events.append({"type": "heard", "text": texts[0], "texts": list(texts), "near": True, "snr": snr, "ms": 400, "play": False, "ended": w.clock(), "began": w.clock()})
        w.run(0.3)

    def test_listening_exam(self):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        self.do(w, "exam", ok=False)
        w.sv.staff_open(False)
        self.do(w, "exam", speaker="小王", group="武汉话")
        x = w.setup.exam
        n = len(x["items"])
        self.heard(w, x["items"][0]["say"])
        self.assertEqual((x["i"], x["done"][0]["first"]), (1, True))
        self.heard(w, "嗯嗯嗯")  # 没听懂，留在这一题
        self.assertEqual((x["i"], x["tries"]), (1, 1))
        self.heard(w, x["items"][1]["say"])
        self.assertEqual((x["i"], x["done"][1]["ok"], x["done"][1]["first"]), (2, True, False))
        self.do(w, "exam", action="skip")
        self.assertIn("一次听懂 1/3，重说后 2/3", w.setup._exam_text())
        self.heard(w, "嗯", x["items"][3]["say"])  # 主识别器没听清，副识别器听清了
        self.assertEqual([(e["ok"], e["first"], e["solo"], e["tries"]) for e in w.events("exam_done")], [(True, True, True, 1), (True, False, False, 2), (False, False, False, 0), (True, True, False, 1)])
        from pc2.ops.stats import field
        got = field(w.led, 0, 9e12)["heard"]["武汉话"]
        self.assertEqual((got["n"], got["first"], got["ok"], got["solo"], got["speakers"]), (4, 2, 3, 1, {"小王"}))
        self.do(w, "exam", action="stop")
        self.assertEqual(len(w.events("exam")), 4)
        self.assertEqual(w.last("exam")["speaker"], "小王")
        self.assertGreater(n, 15)
        self.assertFalse(w.events("heard"))  # 测试的话不算顾客咨询

    def test_near_threshold_saved(self):
        w = self.world()
        w.sv.staff_open(False)
        self.do(w, "near", snr=12)
        self.assertEqual(json.loads((self.dir / "site.json").read_text())["speech"]["near_snr"], 12)

    def test_view(self):
        w = self.world(json.loads((DEMO / "site.json").read_text(encoding="utf8")))
        w.setup.look()
        w.run(0.5)
        v = w.setup.look()
        json.dumps(v, ensure_ascii=False)
        self.assertEqual(v["at"], "home")
        self.assertTrue(v["sim"])


if __name__ == "__main__":
    unittest.main()
