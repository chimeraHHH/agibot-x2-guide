from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from guide.data import ROOT, load_demo
from guide.engine import Engine
from guide.navigation import crosses_box
from guide.replay import replay
from tests.support import SimCase


class TestMotion(SimCase):
    def test_T07_route_requires_confirmation_and_stop(self):
        self.assertEqual(self.send("confirm")["kind"], "clarify")
        task = self.start()
        self.assertEqual(self.send("confirm")["kind"], "clarify")
        self.assertEqual(self.tick(7)["pose"], [178, 129])
        result = self.tick()
        self.assertEqual(
            (result["kind"], result["pose"], result["task"]), ("arrived", [178, 110], task)
        )
        self.assertEqual(self.tick()["kind"], "tick")
        self.assertEqual(self.say("带我去服饰区")["kind"], "here")
        self.assertIsNone(self.state["nav"])
        self.say("带我回入口")
        self.assertNotEqual(self.say("确认")["task"], task)
        self.assertEqual(self.tick(8)["target"], "S0")

    def test_T08_obstacles_never_restart(self):
        task = self.start()
        xy = self.tick(3)["pose"]
        self.fault("obstacle")
        self.fault("lag")
        self.assertEqual(self.tick(120)["pose"], xy)
        self.fault("obstacle", False)
        self.assertEqual(self.say("继续")["kind"], "locked")
        self.fault("lag", False)
        self.assertEqual(self.tick(30)["pose"], xy)
        self.assertEqual(self.say("继续")["task"], task)
        self.assertEqual(self.tick(5)["kind"], "arrived")

    def test_T08_validate_closed_boundaries(self):
        rect = [1, 1, 2, 2]
        for a, b, expected in [
            ([0, 0], [1, 1], True),
            ([0, 1], [5, 1], True),
            ([1, 1], [1, 1], True),
            ([0, 0], [0, 4], False),
            ([0, 0], [4, 4], True),
            ([0, 1], [1, 0], False),
        ]:
            self.assertEqual(crosses_box(a, b, rect), expected)
        for rect in [[178, 200, 80, 10], [120, 90, 65, 80]]:
            cfg = load_demo()
            cfg["layout"]["forbidden"].append({"label": "临时展架", "rect": rect})
            with self.assertRaisesRegex(ValueError, "禁区"):
                self.publish(cfg)
            self.assertEqual(self.state["serial"], 0)

    def test_T09_late_feedback_and_map_mismatch(self):
        task = self.start()
        expected = {
            "map_id": "demo-anna-photo-v2",
            "task": task,
            "time": 0,
            "stationary": True,
            "status": "FINISHED",
        }
        for override in [
            {},
            {"task": "other"},
            {"map_id": "bad", "status": "FAILED"},
            {"time": 10, "status": "PAUSED"},
            {"stationary": False},
        ]:
            self.assertEqual(self.send("feedback", **{**expected, **override})["kind"], "ignored")
            self.assertEqual(self.state["phase"], "moving")
        self.tick(8)
        self.assertEqual(self.send("feedback", **expected)["kind"], "ignored")
        self.assertEqual(self.engine.summary()["events"]["arrived"], 1)

    def test_T09_failed_and_stale(self):
        task = self.start()
        self.send("feedback", map_id="demo-anna-photo-v2", task=task, time=0, status="FAILED")
        self.assertEqual(self.state["phase"], "paused")
        self.fault("stale")
        self.fault("fault", False)
        self.assertEqual(self.send("resume")["kind"], "locked")
        self.assertEqual(self.tick(200)["pose"], [178, 374])

    def test_T10_cancel_redirect_no_teleport(self):
        task = self.start()
        xy = self.tick(2)["pose"]
        self.assertEqual(self.say("等我一下")["kind"], "pause")
        self.assertEqual(self.tick(30)["pose"], xy)
        self.assertEqual(self.say("改去鞋包区")["stopped"], task)
        self.assertEqual(self.send("resume")["kind"], "ignored")
        self.assertEqual(self.say("带我回入口")["target"], "S0")
        self.assertEqual(self.tick(10)["pose"], xy)
        self.assertNotEqual(self.send("confirm")["task"], task)
        self.assertEqual(self.tick(2)["pose"], [178, 374])

    def test_T10_unrelated_question_voids_confirmation(self):
        self.say("带我去服饰区")
        self.say("几点开门")
        self.assertEqual(self.say("好")["kind"], "clarify")
        self.start()
        self.assertEqual(self.say("不要带路")["kind"], "cancel")
        self.assertIsNone(self.state["nav"])

    def test_T14_manual_takeover(self):
        self.start()
        xy = self.tick()["pose"]
        self.say("人工接管")
        self.assertEqual(self.say("带我去门口")["kind"], "locked")
        self.assertEqual(self.say("帮我找店员")["kind"], "locked")
        self.fault("manual", False)
        self.assertEqual(self.tick(60)["pose"], xy)
        self.assertEqual(self.say("继续")["kind"], "resume")

    def test_T15_no_dispatch_after_alarm(self):
        for fault in ["low", "fault", "lag", "offline", "stale", "lost"]:
            self.say("带我去服饰区")
            self.assertEqual(self.fault(fault)["reason"], fault)
            self.assertEqual(self.send("confirm")["kind"], "locked")
            self.fault(fault, False)
            self.assertIsNone(self.state["pending"])
            self.assertEqual(self.send("confirm")["kind"], "clarify")

    def test_T16_restart_disk_state(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "shop.sqlite"
            e = Engine(db)
            try:
                e.dispatch({"cmd": "say", "text": "带我去服饰区"})
                req = {"cmd": "confirm", "event_id": "issue-1"}
                task = e.dispatch(req)["task"]
                xy = e.dispatch({"cmd": "tick", "seconds": 2})["pose"]
            finally:
                e.close()
            restarted = Engine(db)
            try:
                self.assertTrue(restarted.dispatch(req)["duplicate"])
                self.assertEqual(restarted.dispatch({"cmd": "tick", "seconds": 80})["pose"], xy)
                self.assertEqual(restarted.dispatch({"cmd": "resume"})["kind"], "locked")
                restarted.dispatch({"cmd": "fault", "name": "restart", "active": False})
                self.assertEqual(restarted.dispatch({"cmd": "resume"})["task"], task)
                self.assertEqual(
                    restarted.dispatch({"cmd": "tick", "seconds": 6})["kind"], "arrived"
                )
                self.assertEqual(restarted.summary()["events"]["start"], 1)
            finally:
                restarted.close()

    def test_T21_no_hot_swapping_routes(self):
        cfg = load_demo()
        cfg["layout"]["edges"][1]["enabled"] = True
        self.start()
        self.tick()
        with self.assertRaises(ValueError):
            self.publish(cfg)
        self.send("end")
        with self.assertRaises(ValueError):
            self.publish(cfg)
        self.send("reset")
        self.assertEqual(self.publish(cfg)["revision"], 2)

    def test_T25_position_loss(self):
        task = self.start()
        xy = self.tick(5)["pose"]
        self.fault("lost")
        self.assertEqual(self.tick(20)["pose"], xy)
        self.assertEqual(self.say("继续")["kind"], "locked")
        self.fault("lost", False)
        self.assertEqual(self.tick(120)["pose"], xy)
        self.say("继续")
        self.assertEqual(self.tick(3)["task"], task)


class TestEvents(SimCase):
    def test_T13_ticket_statuses(self):
        for text, category in [("吊牌有问题", "商品"), ("机器人坏了", "设备"), ("找店员", "服务")]:
            r = self.say(text)
            self.assertEqual(self.tickets[0]["category"], category)
            self.assertEqual(r["status"], "pending")
            self.assertEqual(self.say(text)["kind"], "ticket_exists")
            self.send("receipt", id=r["ticket"], status="declined")
            with self.assertRaises(ValueError):
                self.send("receipt", id=r["ticket"], status="accepted")
        self.assertEqual(self.engine.summary()["tickets"], {"declined": 3})

    def test_T13_timeout_late_ack(self):
        self.say("找店员")
        self.tick(44)
        self.assertEqual(self.tickets[0]["status"], "pending")
        self.assertEqual(self.tick()["expired"], [1])
        self.send("receipt", id=1, status="retry")
        with self.assertRaisesRegex(ValueError, "轮次"):
            self.send("receipt", id=1, status="accepted", attempt=1)
        self.assertEqual(self.tickets[0]["status"], "pending")
        self.send("receipt", id=1, status="accepted", attempt=2, staff="导购B")
        self.assertEqual(self.tickets[0]["receipt"], "导购B")

    def test_T20_previous_receipt(self):
        old = self.say("找店员")
        self.say("谢谢")
        current = self.say("你好")
        reply = self.send("receipt", id=old["ticket"], status="accepted")
        self.assertEqual(reply["sid"], old["sid"])
        self.assertNotEqual(reply["sid"], current["sid"])
        self.assertEqual(self.state["sid"], current["sid"])

    def test_T21_invalid_import_rolls_back_everything(self):
        for bad in [None, {}, 42, {"layout": []}]:
            with self.assertRaises(ValueError):
                self.publish(bad)
        cfg = load_demo()
        cfg["catalog"]["items"][0]["price"] = -1
        with self.assertRaises(ValueError):
            self.publish(cfg)
        self.assertEqual(self.engine.snapshot()["revision"], 1)
        self.assertEqual(self.state["serial"], 0)

    def test_T23_queued_reconnect(self):
        self.fault("offline")
        self.assertEqual(self.say("找店员")["status"], "queued")
        self.tick(3600)
        self.assertEqual(self.tickets[0]["status"], "queued")
        with self.assertRaises(ValueError):
            self.send("receipt", id=1, status="accepted")
        self.assertEqual(self.fault("offline", False)["resent"], [1])
        self.assertEqual(self.tickets[0]["status"], "pending")
        self.assertEqual(self.fault("offline", False)["kind"], "ignored")
        self.assertEqual(self.tick(45)["kind"], "timeout")

    def test_T24_concurrent_duplicates(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: self.say("找店员", event_id="e1"), range(20)))
        self.assertEqual(len(self.tickets), 1)
        self.assertEqual(sum(r.get("duplicate", False) for r in results), 19)
        with self.assertRaisesRegex(ValueError, "同编号"):
            self.say("试穿", event_id="e1")
        self.assertEqual(self.state["serial"], 1)

    def test_T24_clock_and_input_validation(self):
        self.tick(at=0)
        for req in [
            {"cmd": "tick", "at": 0},
            {"cmd": "tick", "seconds": True},
            {"cmd": "say", "text": ""},
            {"cmd": "unknown"},
            {"cmd": "presence", "dwell_ms": -1},
            {"cmd": "fault", "name": "low", "active": 1},
        ]:
            with self.assertRaises(ValueError):
                self.engine.dispatch(req)
        self.assertEqual(self.state["serial"], 1)

    def test_T30_replay_and_export(self):
        files = list((ROOT / "scenarios").glob("*.json"))
        self.assertGreaterEqual(len(files), 4)
        for path in files:
            run = replay(path)
            self.assertTrue(all(row["passed"] for row in run["checks"]), path.name)
            self.assertEqual(run["state"]["serial"], len(run["events"]))
            self.assertEqual(sum(run["summary"]["events"].values()), len(run["events"]))
            self.assertEqual(len({e["event_id"] for e in run["events"]}), len(run["events"]))

    def test_T20_previous_ticket_timeout_silent(self):
        self.say("找店员")
        self.send("end")
        self.say("想看衣服")
        reply = self.tick(45)
        self.assertEqual(reply["expired"], [1])
        self.assertEqual(reply["text"], "")
        self.assertEqual(self.tickets[0]["status"], "timeout")

    def test_T30_verify_export(self):
        from guide.replay import verify_export

        self.publish(load_demo())
        self.send("rollback", base=2, version=1)
        self.start()
        self.tick(8)
        self.say("我想试穿")
        record = self.engine.export()
        self.assertEqual(verify_export(record), 6)
        record["events"][1]["text"] = "修改了一条结果"
        with self.assertRaisesRegex(ValueError, "事件不一致"):
            verify_export(record)

    def test_T30_verify_all_scripts(self):
        from guide.replay import verify_export

        for path in (ROOT / "scenarios").glob("*.json"):
            record = replay(path)
            self.assertEqual(verify_export(record), len(record["events"]))
