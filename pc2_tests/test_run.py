"""把程序跑起来的那一层：数据目录、看护进程、主循环、中断后的收尾。"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pc2 import kb as kbmod
from pc2.__main__ import Heart, Loop, Remote, only_one, save_day, start
from pc2.home import BadSite, heal_site, init, new_pin, read_site, read_store, set_pin
from pc2.ops import warm
from pc2.ops.world import DEMO, World
from pc2.speech.read import reading, unread
from pc2.watch import Watch


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "x2shop"


class Home(Folder):
    def test_first_use_makes_a_private_folder_with_random_pins(self):
        made = init(self.home)
        site = read_site(self.home)
        self.assertEqual(oct(os.stat(self.home).st_mode & 0o777), "0o700")
        self.assertRegex(site["staff"]["pin"], r"^\d{6}$")
        self.assertNotEqual(site["staff"]["pin"], site["staff"]["view_pin"])
        self.assertTrue(made["store"] and read_store(self.home, site)[0].demo, "示例资料要标明是示例")

    def test_running_it_again_changes_nothing(self):
        init(self.home)
        before = (self.home / "site.json").read_bytes()
        (self.home / "store/商户.csv").unlink()
        self.assertEqual(init(self.home), {})
        self.assertEqual((self.home / "site.json").read_bytes(), before)
        self.assertFalse((self.home / "store/商户.csv").exists(), "店方删掉的表不能又冒出来")

    def test_pins_are_not_easy_to_guess(self):
        for _ in range(300):
            p = new_pin()
            self.assertGreaterEqual(len(set(p)), 4)
            self.assertNotIn(p, "0123456789")

    def test_bad_site_files_say_what_to_do(self):
        for text, want in ((None, "install"), ("{", "site_history"), ('{"points":{}}', "接待点")):
            self.home.mkdir(exist_ok=True)
            (self.home / "site.json").unlink(missing_ok=True)
            if text is not None:
                (self.home / "site.json").write_text(text, encoding="utf8")
            with self.assertRaisesRegex(BadSite, want):
                read_site(self.home)

    def test_a_broken_site_file_falls_back_to_the_last_good_one(self):
        init(self.home)
        set_pin(self.home, "7391", "2846")
        set_pin(self.home, "5162", "2846")
        good = read_site(self.home)
        self.assertEqual(heal_site(self.home), (good, ""))
        (self.home / "site_history/00009.json").write_text("也坏了", encoding="utf8")
        (self.home / "site.json").write_text('{"points": ', encoding="utf8")
        site, note = heal_site(self.home)
        self.assertEqual(site["staff"]["pin"], "7391", "用的是最近一份能读的旧版")
        self.assertIn("已自动换回", note)
        self.assertEqual(read_site(self.home), site)
        self.assertEqual(len(list(self.home.glob("site_坏_*.json"))), 1, "坏的要留着")
        for p in (self.home / "site_history").glob("*.json"):
            p.unlink()
        (self.home / "site.json").write_text("坏", encoding="utf8")
        with self.assertRaises(BadSite):
            heal_site(self.home)

    def test_a_broken_price_list_falls_back_to_the_last_good_one(self):
        init(self.home)
        site = read_site(self.home)
        (self.home / "store_history").mkdir()
        (self.home / "store").rename(self.home / "store_history/20270111_090000")
        (self.home / "store").mkdir()
        (self.home / "store/店方资料.xlsx").write_bytes(b"not a workbook")
        kb, note = read_store(self.home, site)
        self.assertTrue(kb.on_sale() and "20270111_090000" in note, note)

    def test_set_pin(self):
        init(self.home)
        set_pin(self.home, "2468", "1357")
        s = read_site(self.home)["staff"]
        self.assertEqual((s["pin"], s["view_pin"]), ("2468", "1357"))
        with self.assertRaises(BadSite):
            set_pin(self.home, "abc")


class FakeBrake:
    def __init__(self):
        self.stopped = []

    def stop(self, nav):
        self.stopped.append(nav["task"])


class Watching(Folder):
    def watch(self, code, **kw):
        """code：主程序替身。N 是第几次启动。"""
        self.home.mkdir(exist_ok=True)
        flag = self.home / "n"
        head = (
            "import json,os,sys,time,signal,pathlib\n"
            f"p=pathlib.Path({str(flag)!r}); N=len(p.read_text()) if p.exists() else 0; p.write_text('x'*(N+1))\n"
            "f=os.fdopen(int(os.environ['X2_WATCH_FD']),'w',buffering=1)\n"
            "beat=lambda nav=None: f.write(json.dumps({'nav':nav})+'\\n')\n"
        )
        brake = FakeBrake()
        w = Watch([sys.executable, "-c", head + code], brake, **{"quiet": (0.6, 1.5, 5), "backoff": (0.05,), **kw})
        return w, brake

    def test_clean_exit_ends_the_watch(self):
        w, brake = self.watch("beat()")
        self.assertEqual((w.run(), w.starts, brake.stopped), (0, 1, []))

    def test_bad_settings_are_not_retried(self):
        w, _ = self.watch("sys.exit(2)")
        self.assertEqual((w.run(), w.starts), (2, 1))

    def test_a_crash_while_walking_stops_the_robot_then_restarts(self):
        w, brake = self.watch("beat({'task':77}) if N==0 else beat(); time.sleep(.1); os._exit(9 if N==0 else 0)")
        self.assertEqual((w.run(), w.starts, brake.stopped), (0, 2, [77]))

    def test_a_freeze_while_walking_is_caught_quickly(self):
        w, brake = self.watch("beat({'task':5}) if N==0 else sys.exit(0); time.sleep(60)")
        t = time.monotonic()
        self.assertEqual((w.run(), brake.stopped), (0, [5]))
        self.assertLess(time.monotonic() - t, 3)

    def test_a_freeze_before_the_first_sign_of_life(self):
        w, brake = self.watch("N==0 and time.sleep(60)", quiet=(0.6, 1.5, 0.8))
        self.assertEqual((w.run(), w.starts, brake.stopped), (0, 2, []))

    def test_shutdown_lets_the_program_finish(self):
        w, brake = self.watch("signal.signal(signal.SIGTERM, lambda *_: (beat(), sys.exit(0))); beat({'task':3})\nfor _ in range(200): beat({'task':3}); time.sleep(.05)")
        threading.Timer(0.8, w.end).start()
        self.assertEqual((w.run(), w.starts, brake.stopped), (0, 1, []))


class Interrupted(unittest.TestCase):
    """只是程序没了，机器人还在走。"""

    def test_a_restarted_program_stops_the_old_walk(self):
        with tempfile.TemporaryDirectory() as d:
            w = World(path=d + "/a.sqlite")
            self.addCleanup(lambda: w.led.close())
            w.run(5)
            w.walk_in()
            w.run(8, until=lambda: w.sv.visit is not None)
            w.tell("带我去鞋区")
            w.tell("好")
            w.run(20, until=lambda: w.body.speed > 0.1)
            w.power_cut(3, whole=False)
            self.assertTrue(w.body.busy, "程序没了，机体还在走")
            w.run(3)
            self.assertFalse(w.body.busy, "重启后要先叫停上一个任务")
            self.assertLess(w.body.speed, 0.01)
            w.run(60, until=lambda: w.sv.mode == "idle")
            self.assertEqual(w.sv.mode, "idle", "之后照常营业")

    def test_a_finished_walk_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            w = World(path=d + "/a.sqlite")
            self.addCleanup(lambda: w.led.close())
            w.run(5)
            n = len(w.body.log)
            w.power_cut(3, whole=False)
            w.run(5)
            self.assertEqual(len(w.body.log), n, "没有未完成的任务就不发停止")


class Looping(Folder):
    def loop(self):
        w = World()
        self.addCleanup(lambda: w.led.close())
        w.run(3)
        return w, Loop(w.sv, self.home, tick=0.0)

    def test_one_error_is_logged_and_survived(self):
        w, lo = self.loop()
        step, w.sv.step = w.sv.step, lambda: 1 / 0
        lo.once()
        w.sv.step = step
        lo.once()
        self.assertIn("ZeroDivisionError", w.last("crash")["why"])

    def test_repeated_errors_hand_over_to_the_watchdog(self):
        w, lo = self.loop()
        w.sv.step = lambda: 1 / 0
        with self.assertRaises(SystemExit) as e:
            for _ in range(5):
                lo.once()
        self.assertEqual(e.exception.code, 3)
        self.assertEqual(len(w.events("crash")), 3)

    def test_shutdown_on_the_way_home_does_not_set_off_again(self):
        w = World()
        self.addCleanup(lambda: w.led.close())
        g, lo = w.site["points"]["shoes"], Loop(w.sv, self.home, tick=0.0)
        w.body.x, w.body.y = g["x"], g["y"]  # 开机时不在接待点，会自己往回走
        w.run(40, until=lambda: w.sv.mode == "back" and w.body.speed > 0.1)
        self.assertEqual(w.sv.mode, "back")
        lo.stop, lo.once = True, lambda: w.run(0.05) and 0.0 or 0.0  # 用虚拟时钟推进
        w.sv.close = lambda: None
        lo.run()
        w.run(20)
        self.assertEqual([e["outcome"] for e in w.events("nav_end")], ["cancelled"])
        self.assertEqual(len(w.events("nav_start")), 1, "停下之后不能又自己出发")
        self.assertLess(w.body.speed, 0.01)

    def test_sign_of_life_carries_the_walk(self):
        w, lo = self.loop()
        r, out = os.pipe()
        os.environ["X2_WATCH_FD"] = str(out)
        lo.heart = Heart()
        self.assertNotIn("X2_WATCH_FD", os.environ, "不能漏给子进程")
        lo.once()
        w.sv.mover.go("shoes")
        lo.heart.t = -9
        lo.once()
        first, second = os.read(r, 4096).decode().splitlines()
        os.close(r)
        self.assertIsNone(json.loads(first)["nav"])
        self.assertEqual(json.loads(second)["nav"]["task"], w.sv.mover.job.task)

    def test_without_a_watchdog_it_stops_the_robot_and_leaves(self):
        w, lo = self.loop()
        r, out = os.pipe()
        os.environ["X2_WATCH_FD"] = str(out)
        lo.heart = Heart()
        w.sv.mover.go("shoes")
        lo.once()
        self.assertFalse(lo.stop)
        os.close(r)
        lo.heart.t = -9
        lo.once()
        self.assertTrue(lo.stop, "看护进程没了就不能继续无人看管地走")

    @unittest.skipUnless(sys.platform == "linux", "抽象地址只有 Linux 有")
    def test_only_one_program_may_command_the_robot(self):
        name = f"x2test{os.getpid()}"
        first = only_one(name)
        self.assertIsNone(only_one(name, wait=0.3))
        threading.Timer(0.3, first.close).start()
        second = only_one(name, wait=5)
        self.assertIsNotNone(second, "前一个退出后要能马上接上")
        second.close()

    def test_daily_report_and_backup(self):
        with tempfile.TemporaryDirectory() as d:
            w = World(path=d + "/a.sqlite")
            self.addCleanup(lambda: w.led.close())
            w.run(3)
            day = time.strftime("%Y-%m-%d", time.localtime(w.clock.wall()))
            page, db = save_day(d, w.led.reader(), w.site, w.kb, day)
            self.assertIn("运营", page.read_text(encoding="utf8"))
            self.assertGreater(db.stat().st_size, 10000)

    def test_the_command_line_finds_the_real_port(self):
        w = World()
        self.addCleanup(lambda: w.led.close())
        init(self.home)
        w.site["staff"] = read_site(self.home)["staff"]
        a = start(self.home, w.sv, 18410, "127.0.0.1")
        b = start(self.home, w.sv, 18410, "127.0.0.1")  # 端口被占用，自动往后找
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.assertEqual((a.port, b.port), (18410, 18411))
        self.assertTrue(Remote(self.home).base.endswith(":18411"))


class Drill(Folder):
    """整个程序真的跑起来，弄死主程序，看护进程要把它拉回来。"""

    def test_the_whole_program_comes_back_after_a_kill_and_a_freeze(self):
        from pc2.ops.drill import drill

        probe = only_one(wait=0)
        if not probe:
            self.skipTest("这台电脑上正有一个导购程序在跑")
        probe.close()
        init(self.home)
        env = {**os.environ, "X2_HOME": str(self.home), "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        with open(self.home / "logs/run.log", "w", encoding="utf8") as log:
            p = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "pc2.watch", "--sim"], env=env, stdout=log, stderr=log)
        self.addCleanup(lambda: (p.terminate(), p.wait(20)))
        end = time.monotonic() + 40
        while not (self.home / "logs/port").exists() and time.monotonic() < end:
            time.sleep(0.1)
        time.sleep(1)
        for kind in ("主程序", "卡死"):
            took = drill(self.home, Remote(self.home), kind, most=60, say=lambda *_: None)
            self.assertIsNotNone(took, (kind, (self.home / "logs/run.log").read_text(encoding="utf8")[-800:]))
        with self.assertRaises(RuntimeError):  # 仿真安装没有语音进程
            drill(self.home, Remote(self.home), "听声", say=lambda *_: None)


class Spoken(unittest.TestCase):
    def test_rehearsal_covers_the_shop_and_leaves_no_trace(self):
        w = World()
        self.addCleanup(lambda: w.led.close())
        w.run(3)
        n = len(w.led.events())
        got = warm.lines(w.sv)
        self.assertGreater(len(got), 150)
        self.assertTrue(any("双面呢" in t for t in got) and any("试衣间" in t for t in got))
        self.assertEqual(len(w.led.events()), n, "预演不能写进账本")
        self.assertIsNone(w.sv.dialog.expect)

    def test_english_is_never_skipped(self):
        self.assertEqual(reading("欢迎光临ANNA ABIGAL"), "欢迎光临安娜艾比盖尔")
        self.assertEqual(reading("anna  abigal", {"ANNA ABIGAL": "安娜"}), "安娜", "店方的读法优先")
        for t in ("Polo衫", "GORETEX面料", "支持Apple Pay", "UR在对面"):
            self.assertNotRegex(reading(t), r"[A-Za-z]", t)
        self.assertEqual(unread("GORETEX面料和Polo衫"), ["GORETEX"])

    def test_store_can_teach_a_reading(self):
        site = json.loads((DEMO / "site.json").read_text(encoding="utf8"))
        raw = dict(kbmod.load(DEMO / "store", site).raw)
        raw["商品"] = [{**raw["商品"][0], "名称": "GORETEX冲锋衣"}]
        self.assertIn("GORETEX", "".join(kbmod.KB(raw, site).issues))
        raw["读法"] = [{"词": "GORETEX", "读法": "戈尔特斯", "_row": 2}]
        kb = kbmod.KB(raw, site)
        self.assertEqual((kb.say, "GORETEX" in "".join(kb.issues)), ({"GORETEX": "戈尔特斯"}, False))


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    unittest.main()
