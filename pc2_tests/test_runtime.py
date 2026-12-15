from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj

from pc2 import audio
from pc2.__main__ import operate
from pc2.conversation import Desk
from pc2.guard import Guard, load_routes
from pc2.ros import pnc_request, tts_request
from pc2.site import site_data


def fake_routes():
    return {
        "site": "测试",
        "valid_until": "2099-12-31",
        "reviewer": "测试员",
        "surveyed": True,
        "map_id": 4321,
        "poses": {
            "S0": {"x_m": 0, "y_m": 0, "yaw_rad": 0},
            "S1": {"x_m": 3, "y_m": 0, "yaw_rad": math.pi / 2},
        },
        "legs": [["S0", "S1"]],
    }


class DeskTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.d = Desk(site_data(rehearsal=True), clock=lambda: self.now)
        self.addCleanup(self.d.close)

    def test_basic_cannot_quote(self):
        d = Desk(site_data())
        self.addCleanup(d.close)
        self.assertEqual(d.ask("C01多少钱")["kind"], "unknown")
        self.assertEqual(d.ask("确认")["kind"], "ticket")
        self.assertFalse(d.target)

    def test_practice_is_stationary(self):
        d = self.d
        d.ask("深色外套，一千以内")
        self.assertEqual(d.ask("中码")["skus"], ["C01", "C02"])
        self.assertEqual(d.ask("带我看第二件", lambda _: True)["kind"], "directions")
        self.assertEqual(d.ask("确认")["kind"], "clarify")
        self.assertEqual(d.ask("再配个包，总价也不能超")["total"], 978)
        a = d.ask("我想试穿外套")
        b = d.ask("我想试穿外套")
        self.assertEqual((a["ticket"], a["sku"]), (b["ticket"], "C02"))
        self.assertTrue(d.accept(a["ticket"]))
        with self.assertRaises(ValueError):
            d.accept(b["ticket"])

    def test_reset_and_timeout(self):
        n = self.d.ask("请帮我找店员")["ticket"]
        self.now = 91
        self.assertFalse(self.d.accept(n))
        self.assertEqual(self.d.orders(), [])
        self.d.ask("C01")
        self.now = 190
        self.assertFalse(self.d.ask("第二件").get("skus"))

    def test_site_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            original = site_data(rehearsal=True)
            path.write_text(json.dumps(original))
            with self.assertRaises(ValueError):
                site_data(path)
            for item in ("catalog", "faq"):
                original[item].pop("simulation")
            original["approved"] = True
            original["reviewer"] = "主管"
            original.pop("rehearsal")
            original["title"] = "店铺"
            original["catalog"].update(
                items=[dict(original["catalog"]["items"][0], stock="listed")],
                source="店铺",
                stock_source="门店",
            )
            original["faq"].update(
                items=[{"id": "store", "keys": ["品牌"], "answer": "店铺"}], source="店铺"
            )
            path.write_text(json.dumps(original))
            self.assertEqual(site_data(path)["title"], "店铺")
            original["layout"]["points"]["S0"]["xy"] = [5, 5]
            path.write_text(json.dumps(original))
            with self.assertRaises(ValueError):
                site_data(path)

    def test_segments_and_expiry(self):
        vad = audio.Segments(lambda: self.now)
        data = b"xx" * 2000
        self.assertIsNone(vad.feed(1, 3, data))
        vad.feed(1, 1, data)
        self.assertEqual(vad.feed(1, 3, data), data * 2)
        vad.feed(1, 1, data)
        self.assertIsNone(vad.feed(2, 3, data))
        vad.feed(1, 1, data)
        self.now += 1
        self.assertIsNone(vad.feed(1, 3, data))
        self.assertIsNone(vad.feed(1, 1, b"x" * (audio.MAX + 1)))

    def test_low_priority_voice(self):
        req = tts_request(
            Obj(Request=lambda: Obj(tts_req=Obj(priority_level=Obj()))), "您好"
        ).tts_req
        self.assertEqual(req.priority_level.value, 4)
        self.assertFalse(req.is_interrupted)
        self.assertTrue(req.trace_id)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.now = 100.0
        self.g = Guard(
            fake_routes(), lambda a, j: self.sent.append((a, j.uid)), lambda: True, lambda: self.now
        )

    def samples(self, x=0.0):
        for _ in range(9):
            self.now += 0.1
            self.g.master = 0
            for k in ("alerts", "map", "diagnostics", "power"):
                self.g.monitor(k, True)
            self.g.position(x, 0.0, 0.0, True)

    def test_invalid_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "map.json"
            config = fake_routes()
            site = {"title": "测试", "approved": True}
            p.write_text(json.dumps(config))
            self.assertEqual(load_routes(p, site)["map_id"], 4321)
            with self.assertRaises(ValueError):
                load_routes(p, site_data(rehearsal=True))
            for key, v in (
                ("map_id", "demo-1"),
                ("surveyed", False),
                ("poses", {"S0": [178, 374]}),
                ("valid_until", "2020-01-01"),
            ):
                p.write_text(json.dumps({**config, key: v}))
                with self.assertRaises(ValueError):
                    load_routes(p, site)

    def test_needs_fresh_telemetry(self):
        with self.assertRaises(ValueError):
            self.g.start("S1")
        self.samples()
        self.now += 0.6
        with self.assertRaises(ValueError):
            self.g.start("S1")
        self.assertFalse(self.sent)

    def test_only_operator_can_start(self):
        cfg = site_data(rehearsal=True)
        cfg.pop("rehearsal")
        desk = Desk(cfg, clock=lambda: self.now)
        self.addCleanup(desk.close)
        bus = Obj(guard=self.g, pending=None, playing=False, mute_until=0)
        self.samples()
        desk.ask("带我去服饰区", self.g.origin)
        with self.assertRaises(ValueError):
            operate("/go S1", desk, bus)
        self.assertEqual(desk.ask("确认", self.g.origin)["kind"], "handoff")
        self.assertFalse(self.sent)
        with self.assertRaises(ValueError):
            operate("/go S2", desk, bus)
        operate("/go S1", desk, bus)
        self.assertEqual(self.sent[0][0], 1)
        with self.assertRaises(ValueError):
            operate("/go S1", desk, bus)

    def test_safety_stop_latches(self):
        self.samples()
        self.g.start("S1")
        self.g.monitor("map", False)
        self.assertEqual([1, 2], [k for k, _ in self.sent])
        self.assertTrue(self.g.latched)
        self.samples()
        self.assertEqual(self.g.tick()[0], "halted")
        self.assertIsNone(self.g.origin("S1"))

    def test_finish_needs_stillness(self):
        self.samples()
        self.g.start("S1")
        task = self.g.job.uid
        self.g.feedback(task + 1, 4321, 4)
        self.assertEqual(self.g.job.status, "starting")
        self.g.feedback(task, 4321, 1)
        self.g.feedback(task, 4321, 4)
        self.assertIsNone(self.g.tick())
        self.samples(3.0)
        self.assertEqual(self.g.tick(), ("arrived", "S1"))

    def test_wrong_map_and_off_route(self):
        self.samples()
        self.g.start("S1")
        self.g.position(1, 1.5, 0.0, True)
        self.assertEqual(self.g.job.status, "stopping")
        self.g.feedback(self.g.job.uid, 1234, 4)
        self.assertTrue(self.g.latched)

    def test_pause_resume_stop(self):
        self.samples()
        self.g.start("S1")
        uid = self.g.job.uid
        self.g.feedback(uid, 4321, 1)
        self.g.pause()
        with self.assertRaises(ValueError):
            self.g.resume()
        self.g.feedback(uid, 4321, 3)
        self.samples()
        self.g.resume()
        self.g.stop()
        self.assertEqual(self.sent, [(a, uid) for a in (1, 3, 4, 2)])

    def test_stale_heartbeat(self):
        self.samples()
        self.g.start("S1")
        self.now += 1
        self.g.tick()
        self.assertTrue(self.g.latched)
        self.assertEqual(self.sent[-1][0], 2)

    def test_fault_latch_still_reports_unconfirmed_stop(self):
        self.samples()
        self.g.start("S1")
        self.g.monitor("power", False)
        self.now += 0.6
        self.g.tick()
        self.assertEqual([k for k, _ in self.sent], [1, 2, 2])
        self.now += 3
        self.assertEqual(self.g.tick()[0], "uncertain")
        self.assertTrue(self.g.latched)
        self.assertIsNotNone(self.g.job)
        self.assertIsNone(self.g.tick())

    def test_wrong_map_during_trip(self):
        self.samples()
        self.g.start("S1")
        self.g.feedback(self.g.job.uid, 999, 1)
        self.assertTrue(self.g.latched)
        self.assertEqual(self.sent[-1][0], 2)

    def test_packet(self):
        self.samples()
        self.g.start("S1")
        pose = Obj(position=Obj(), orientation=Obj())
        packet = pnc_request(
            lambda: Obj(header=Obj(), target_pose=Obj(header=Obj(), pose=pose)),
            123,
            self.g.cfg,
            1,
            self.g.job,
        )
        self.assertEqual(packet.map_id, 4321)
        self.assertEqual(packet.target_pose.header.frame_id, "map")
        self.assertEqual(packet.pnc_mode, 0)
        self.assertAlmostEqual(pose.position.x, 3)
        self.assertAlmostEqual(pose.orientation.z, math.sqrt(0.5))
