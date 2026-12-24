"""店员台与看板的服务端：登录、权限、操作、资料更新与回滚、导出。"""

import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

from pc2.ops import report, stats
from pc2.ops.setup import Setup, save_site
from pc2.ops.world import DEMO, World
from pc2.web.server import Web


class Site:
    """仿真机器人在后台线程里跑，网页照常访问。"""

    def __init__(self, tmp):
        self.home, self.go, self.ready = Path(tmp), True, threading.Event()
        shutil.copytree(DEMO / "store", self.home / "store")
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        self.ready.wait(10)
        self.web = Web(self.w.sv, self.home, 0, "127.0.0.1").start()
        self.jar = ""

    def _loop(self):
        self.w = World(path=str(self.home / "shop.sqlite"), store=self.home / "store")
        self.w.site["staff"]["view_pin"] = "1111"
        self.w.run(5)
        self.ready.set()
        while self.go:
            self.w.run(0.2)
            time.sleep(0.005)
        self.w.led.db.close()

    def close(self):
        self.web.close()
        self.go = False
        self.thread.join(5)

    def ask(self, method, path, body=None, head=True, raw=False):
        c = http.client.HTTPConnection("127.0.0.1", self.web.port, timeout=10)
        h = {"Cookie": self.jar}
        if head:
            h["X-Shop"] = "1"
        data = body if raw or body is None else json.dumps(body)
        c.request(method, path, data, h)
        r = c.getresponse()
        got = r.read()
        if r.getheader("Set-Cookie"):
            self.jar = r.getheader("Set-Cookie").split(";")[0]
        c.close()
        kind = r.getheader("Content-Type", "")
        return r.status, json.loads(got) if "json" in kind else got.decode()

    def login(self, pin="2468"):
        return self.ask("POST", "/api/login", {"pin": pin, "name": "小李"})

    def do(self, name, **args):
        return self.ask("POST", "/api/do", {"name": name, "args": args})

    def until(self, fn, seconds=8):
        end = time.time() + seconds
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.05)
        return False


class WebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Site(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.s.close)

    def test_nothing_is_visible_without_login(self):
        for p in ("/api/state", "/api/kpi", "/api/items", "/api/export?what=events", "/api/store", "/api/verify"):
            self.assertEqual(self.s.ask("GET", p)[0], 401, p)
        self.assertEqual(self.s.do("pause")[0], 401)
        self.assertEqual(self.s.ask("GET", "/")[0], 200)
        self.assertEqual(self.s.ask("GET", "/../server.py")[0], 404)

    def test_wrong_pin_locks(self):
        self.assertEqual([self.s.login("0000")[0] for _ in range(6)], [403] * 5 + [429])
        self.assertEqual(self.s.login()[0], 429)

    def test_view_only_pin_cannot_operate(self):
        self.assertEqual(self.s.login("1111")[1]["role"], "view")
        self.assertEqual(self.s.ask("GET", "/api/kpi")[0], 200)
        self.assertEqual(self.s.do("say", text="你好")[0], 403)
        self.assertEqual(self.s.ask("POST", "/api/publish", {})[0], 403)

    def test_other_sites_cannot_forge_requests(self):
        self.s.login()
        self.assertEqual(self.s.ask("POST", "/api/do", {"name": "stop"}, head=False)[0], 403)

    def test_only_listed_operations(self):
        self.s.login()
        self.assertEqual(self.s.do("remember", tokens={})[0], 400)
        self.assertEqual(self.s.do("reload")[0], 400)
        self.assertEqual(self.s.do("go", point="nowhere")[1]["ok"], False)

    def test_order_is_paid_and_handed_over_once(self):
        self.s.login()
        for t in ("我想买件大衣，一千六以内的", "就要第一件M码", "好的，下单", "确认"):
            self.assertTrue(self.s.do("ask", text=t)[1]["ok"], t)
            time.sleep(0.1)
        self.assertTrue(self.s.until(lambda: self.s.ask("GET", "/api/state")[1]["orders"]))
        o = self.s.ask("GET", "/api/state")[1]["orders"][0]
        self.assertEqual(o["state"], "confirmed")
        self.assertFalse(self.s.do("order", oid=o["id"], state="delivered")[1]["ok"])  # 没付款不能交付
        self.assertTrue(self.s.do("order", oid=o["id"], state="paid")[1]["ok"])
        self.assertFalse(self.s.do("order", oid=o["id"], state="paid")[1]["ok"])  # 重复点击不会重复收款
        self.assertTrue(self.s.do("order", oid=o["id"], state="delivered")[1]["ok"])
        self.assertFalse(self.s.do("order", oid=o["id"], state="delivered")[1]["ok"])  # 不会重复出货
        k = self.s.ask("GET", "/api/kpi?span=all")[1]
        self.assertEqual((k["paid"], k["revenue"]), (1, o["due"]))

    def test_login_survives_restart_of_the_program(self):
        self.s.login()
        old = self.s.web
        self.s.web = Web(self.s.w.sv, self.s.home, 0, "127.0.0.1").start()
        old.close()
        self.assertEqual(self.s.ask("GET", "/api/state")[0], 200)

    def _file(self, edit):
        text = (DEMO / "store" / "商品.csv").read_text(encoding="utf-8-sig")
        return edit(text).encode()

    def _put(self, data, name="商品.csv"):
        return self.s.ask("POST", f"/api/file?name={quote(name)}", data, raw=True)

    def test_new_prices_need_confirmation_and_can_be_rolled_back(self):
        s = self.s
        s.login()
        code, r = self._put(self._file(lambda t: t.replace(",1899,1599,", ",1899,1399,", 1)))
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertEqual(r["diff"]["改价"], ["D101 1599→1399"])
        self.assertEqual(s.w.sv.kb.items["D101"].now, 1599)  # 没确认前不生效
        self.assertTrue(s.ask("POST", "/api/publish", {})[1]["ok"])
        self.assertEqual(s.w.sv.kb.items["D101"].now, 1399)
        stamp = s.ask("GET", "/api/store")[1]["history"][0]
        self.assertTrue(s.ask("POST", "/api/rollback", {"stamp": stamp})[1]["ok"])
        self.assertEqual(s.w.sv.kb.items["D101"].now, 1599)
        self.assertIn(",1599,", (s.home / "store" / "商品.csv").read_text(encoding="utf-8-sig"))
        self.assertEqual(s.ask("POST", "/api/rollback", {"stamp": "../store"})[0], 404)

    def test_broken_file_never_replaces_the_store(self):
        self.s.login()
        for data in (b"\xff\xfe\x00garbage", "款号,名称\nA,B\n".encode(), b""):
            code, r = self._put(data)
            self.assertFalse(r["ok"], r)
            self.assertEqual(self.s.ask("POST", "/api/publish", {})[0], 400)
        self.assertEqual(self._put(b"x", "../../evil.csv")[0], 400)
        self.assertEqual(self._put(b"x", "site.json")[0], 400)
        self.assertTrue(self.s.w.sv.kb.on_sale())

    def test_blank_template_can_be_downloaded_and_is_understood(self):
        s = self.s
        self.assertEqual(s.ask("GET", "/api/template", raw=True)[0], 401)
        s.login()
        c = http.client.HTTPConnection("127.0.0.1", s.web.port, timeout=10)
        c.request("GET", "/api/template", headers={"Cookie": s.jar})
        got = c.getresponse()
        self.assertEqual((got.status, got.read()[:2]), (200, b"PK"))
        c.close()

    def test_daily_stock_from_the_till_changes_counts_only(self):
        """收银系统导出的库存表：文件名随意、表头不同、上面有标题行、带制表符，都要认得，而且只动件数。"""
        s = self.s
        s.login()
        s.w.sv.led.set_stock("D101", "S", 0)
        before = {k: (i.name, i.now, i.pitch) for k, i in s.w.sv.kb.items.items()}
        text = "库存明细表\n导出时间\t2027-01-11\n货号\t颜色\t尺码\t可用库存\nD101\t驼色\tS\t7\nD101\t驼色\tM\t0\n合计\t\t\t7\n"
        code, r = self._put(text.encode("gb18030"), "库存明细20270111.csv")
        self.assertEqual((code, r["ok"], r["files"]), (200, True, ["库存.csv"]), r)
        self.assertTrue(s.ask("POST", "/api/publish", {})[1]["ok"])
        self.assertEqual([s.w.sv.led.stock("D101", z) for z in "SML"], [7, 0, 0])
        self.assertEqual({k: (i.name, i.now, i.pitch) for k, i in s.w.sv.kb.items.items()}, before)
        # 第二天的表和昨天一样，说明卖掉的已经补上，要以新表为准
        s.w.sv.led.set_stock("D101", "S", 5)
        self._put(text.encode("gb18030"), "库存明细20270112.csv")
        s.ask("POST", "/api/publish", {})
        self.assertEqual(s.w.sv.led.stock("D101", "S"), 7)

    def test_unknown_upload_says_what_is_missing(self):
        self.s.login()
        code, r = self._put("姓名,电话\n甲,1\n".encode(), "会员.csv")
        self.assertEqual(code, 400)
        self.assertIn("款号、尺码、件数", r["why"])
        code, r = self._put(b"\xd0\xcf\x11\xe0old", "商品.xls")
        self.assertEqual(code, 400)
        self.assertIn("另存为", r["why"])

    def test_exports(self):
        self.s.login()
        self.s.do("note", text="=1+1 试试公式")
        self.s.do("go", point="shoes")
        for t in report.TABLES:
            code, text = self.s.ask("GET", f"/api/export?what={t}&span=all")
            self.assertEqual(code, 200)
            self.assertTrue(text.startswith("\ufeff"), t)
        code, text = self.s.ask("GET", "/api/export?what=exceptions")
        self.assertIn("'=1+1 试试公式", text)
        self.assertIn("去鞋区（小李）", text)
        code, page = self.s.ask("GET", "/api/export?what=report")
        self.assertIn("账本核验：完整", page)
        self.assertIn("不代表真实经营", page)
        self.assertEqual(self.s.ask("GET", "/api/export?what=../x")[0], 404)

    def test_hostile_text_is_escaped_in_report(self):
        self.s.login()
        self.s.do("note", text="<script>alert(1)</script>")
        self.assertNotIn("<script>alert", self.s.ask("GET", "/api/export?what=report")[1])


    def test_setup_page_needs_staff(self):
        s = self.s
        for path in ("/setup", "/base.css", "/base.js"):
            self.assertEqual(s.ask("GET", path)[0], 200)
        for path in ("/api/setup", "/api/doctor", "/api/map.png"):
            self.assertEqual(s.ask("GET", path)[0], 401, path)
        s.login("1111")
        self.assertEqual(s.ask("GET", "/api/setup")[0], 403)
        self.assertEqual(s.do("setup", op="map_start")[0], 403)

    def test_setup_over_http(self):
        s = self.s
        s.login()
        self.assertEqual(s.ask("GET", "/api/setup")[0], 404)  # 没装调试工具时说清楚
        save_site(s.home / "site.json", s.w.site)
        Setup(s.w.sv, s.home)
        self.assertTrue(s.until(lambda: s.ask("GET", "/api/setup")[1].get("points")))
        self.assertFalse(s.do("setup", op="trail", on=True)[1]["ok"])  # 营业中不许动场地
        self.assertTrue(s.do("open", on=False)[1]["ok"])
        self.assertTrue(s.do("setup", op="point", id="shoes", aliases="鞋子那边，鞋台")[1]["ok"])
        self.assertIn("鞋子那边", json.loads((s.home / "site.json").read_text())["points"]["shoes"]["aliases"])
        self.assertFalse(s.do("setup", op="_store", site={})[1]["ok"])
        rows = s.ask("GET", "/api/doctor")[1]
        self.assertTrue(any(r["name"] == "资料" and r["level"] == "bad" for r in rows))  # 示例资料不能真营业
        self.assertTrue(all({"part", "level", "name", "text", "fix"} <= r.keys() for r in rows))


class StatsTest(unittest.TestCase):
    """口径用手算的例子固定住，免得以后改代码悄悄改了指标。"""

    def test_time_accounting(self):
        w = World()
        w.run(5)
        t0 = w.led.wall()
        w.run(600)
        w.body.faults.estop = True
        w.run(60)
        w.body.faults.estop = False
        w.run(30)
        w.body.faults.remote = "rc"
        w.run(120)
        w.body.faults.remote = ""
        w.run(600)
        k = stats.kpi(w.led, t0, w.led.wall())
        self.assertAlmostEqual(k["time"]["fault"], 66, delta=8)
        self.assertAlmostEqual(k["time"]["manual"], 124, delta=8)
        total = w.led.wall() - t0
        self.assertAlmostEqual(sum(k["time"].values()), total, delta=1)
        serve = total - k["time"]["fault"] - k["time"]["manual"]
        self.assertAlmostEqual(k["availability"], serve / (serve + k["time"]["fault"]), places=2)  # 接管不算故障
        self.assertAlmostEqual(k["service_rate"], serve / total, places=2)  # 但要算进整体可服务率
        self.assertEqual((k["faults"], k["restarts"]), (1, 0))

    def test_power_loss_counts_as_offline(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        w = World(path=str(Path(tmp.name) / "a.sqlite"))
        self.addCleanup(lambda: w.led.db.close())
        w.run(300)
        w.power_cut(90)
        w.run(300)
        k = stats.kpi(w.led, 0, 1e18)
        self.assertEqual(k["restarts"], 1)
        self.assertTrue(90 <= k["time"]["offline"] <= 125, k["time"])  # 从断电前最后一次心跳算起，宁多勿少
        self.assertLess(k["steady_h"], 0.1)

    def test_assisted_walk_is_not_first_time_right(self):
        w = World()
        w.run(5)
        p = w.walk_in()
        w.run(8)
        w.tell("带我去看鞋子")
        w.tell("好的")
        p.mode = "follow"
        w.run(4, lambda: w.body.speed > 0.1)
        w.sv.staff_pause("小李")
        w.run(3)
        w.sv.staff_resume("小李")
        w.run(60)
        k = stats.kpi(w.led, 0, 1e18)
        self.assertEqual((k["guides"], k["guide_ok"], k["guide_first"]), (1, 1, 0))
        self.assertIn("带路返工", [e["what"] for e in stats.exceptions(w.led, 0, 1e18)])


if __name__ == "__main__":
    unittest.main()
