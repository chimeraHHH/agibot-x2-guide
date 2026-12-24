"""导购机器人主程序与命令行。

python3 -m pc2 run      在机器人上运行（平时由看护进程拉起）
python3 -m pc2 sim      电脑上练习：仿真机器人 + 真实的对话、网页和账本
python3 -m pc2 doctor   体检        python3 -m pc2 --help 看全部
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path

from . import VERSION
from .home import BadSite, init, read_site, read_store, set_pin, where

TICK = 0.05
# 运行日志里显示哪些事件，怎么写
SHOW = {
    "heard": lambda d: f"顾客  {d['text']}", "said": lambda d: f"机器人  {d['text']}", "mode": lambda d: f"状态  {d['was']} → {d['now']} {d['why']}",
    "nav_start": lambda d: f"出发  {d['goal']} {d['length']} 米", "nav_end": lambda d: f"到达  {d['goal']} {d['outcome']} {d['why']} {d['seconds']} 秒", "nav_block": lambda d: f"挡路  {d['goal']}",
    "ticket_open": lambda d: f"工单  {d['category']} {d['detail']}", "fault_on": lambda d: f"故障  {d['text']}", "fault_off": lambda d: f"恢复  {d['how']}",
    "crash": lambda d: f"程序异常  {d['why']}\n{d['where']}",
}
QUIET = {"beat", "touch", "vad", "nav_status", "nav_ack", "asr", "answer", "ignored", "latency", "session_open", "session_close"}


def now_text():
    return datetime.now().strftime("%H:%M:%S")


def show(kind, d):
    try:
        if kind in SHOW:
            print(now_text(), SHOW[kind](d), flush=True)
        elif kind not in QUIET:
            print(now_text(), f"{kind}  {json.dumps(d, ensure_ascii=False)}"[:300], flush=True)
    except Exception:  # 日志写不出来不能影响营业
        pass


class Heart:
    """每半秒向看护进程报一次平安，带上正在走的任务。"""

    def __init__(self):
        fd = os.environ.pop("X2_WATCH_FD", "")
        self.f = os.fdopen(int(fd), "w", encoding="utf8", buffering=1) if fd else None
        self.t = 0.0

    def beat(self, sv, now=False):
        if not self.f or (not now and time.monotonic() - self.t < 0.5):
            return
        self.t, m = time.monotonic(), sv.mover
        nav = {**m._packet(m.job), "line": [], "map": sv.robot.state.map_id or sv.site.get("map", {}).get("id")} if m.active else None
        try:
            self.f.write(json.dumps({"nav": nav}) + "\n")
        except (OSError, ValueError):
            self.f = None  # 看护进程没了就自己接着跑


class Loop:
    """固定节拍地推进编排层。偶发异常记下来继续；一分钟内三次就退出，由看护进程重新拉起。"""

    def __init__(self, sv, home, heart=None, tick=TICK, most=3):
        self.sv, self.home, self.heart, self.tick, self.most = sv, Path(home), heart or Heart(), tick, most
        self.stop = False
        self.errors: deque = deque(maxlen=most)
        self.slow_t = -1e9
        self.day = self.kb = None
        self.lines: list = []

    def end(self, *_):
        self.stop = True

    def once(self):
        t = time.monotonic()
        try:
            self.sv.step()
        except Exception as e:
            self.errors.append(t)
            self.sv.led.event("crash", self.sv._sid, why=f"{type(e).__name__}: {e}"[:200], where=traceback.format_exc()[-1500:], times=len(self.errors))
            if len(self.errors) == self.most and t - self.errors[0] < 60:
                raise SystemExit(3) from e
        self.heart.beat(self.sv)
        used = time.monotonic() - t
        if used > 0.5 and t - self.slow_t > 60:
            self.slow_t = t
            self.sv.led.event("slow_tick", seconds=round(used, 2), mode=self.sv.mode)
        return max(0.0, self.tick - used)

    def run(self):
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, self.end)
        while not self.stop:
            time.sleep(self.once())
            self.nightly()
            self.rehearse()
        self.sv.mover.cancel("程序退出")
        end = time.monotonic() + 4
        while self.sv.mover.active and time.monotonic() < end:  # 确认停稳再退
            time.sleep(self.once())
        self.sv.close()
        self.heart.beat(self.sv, now=True)  # 告诉看护进程已经没有在走了

    def nightly(self):
        """结束营业后自动存日报、备份账本。每天一次，重新开门再打烊会更新。"""
        key = (datetime.now().strftime("%Y-%m-%d"), self.sv.shop_open)
        if key == self.day:
            return
        self.day, was = key, self.day
        if was and was[1] and not key[1]:
            threading.Thread(target=self._save, daemon=True).start()

    def rehearse(self):
        """开机和资料更新后，把常说的话先合成好。想词在后台做，下发仍由主循环做。"""
        if self.lines:
            self.sv.voice.warm(self.lines.pop())
        if self.kb is self.sv.kb or not hasattr(self.sv.voice, "warm"):
            return
        self.kb = self.sv.kb
        self.sv.voice.names({**self.sv.site.get("say", {}), **self.kb.say})
        from .ops import warm

        threading.Thread(target=lambda: self.lines.append(warm.lines(self.sv)), daemon=True).start()

    def _save(self):
        try:
            print(now_text(), "日报", *save_day(self.home, self.sv.led.reader(), self.sv.site, self.sv.kb), flush=True)
        except Exception as e:
            print(now_text(), "日报没有存成功：", e, flush=True)


def save_day(home, led, site, kb, day=None):
    """日报 + 账本备份，返回文件路径。"""
    from .ops import report, stats

    day = day or datetime.now().strftime("%Y-%m-%d")
    out = Path(home) / "reports"
    out.mkdir(parents=True, exist_ok=True)
    try:
        page = out / f"运营日报_{day}.html"
        page.write_text(report.html(led, *stats.day_range(day), site, kb, day), encoding="utf8")
        db = out / f"账本_{day}.sqlite"
        led.backup(db)
    finally:
        led.db.close()
    for old in sorted(out.glob("账本_*.sqlite"))[:-14]:
        old.unlink()
    return page, db


def start(home, sv, port, host="0.0.0.0"):
    """装上调试工具和网页。端口被占用就往后找。"""
    from .ops.setup import Setup
    from .web.server import Web

    Setup(sv, home)
    for p in range(port, port + 10):
        try:
            web = Web(sv, home, p, host).start()
            sv.web_port = web.port
            (Path(home) / "logs").mkdir(parents=True, exist_ok=True)
            (Path(home) / "logs/port").write_text(str(web.port), encoding="utf8")  # 命令行从这里知道实际端口
            return web
        except OSError as e:
            last = e
    raise BadSite(f"网页端口 {port} 到 {port + 9} 都被占用：{last}")


# ================= 子命令 =================
def cmd_run(a, home):
    import random

    from .flow.service import Service
    from .ledger import Ledger
    from .ops.doctor import addresses
    from .speech.client import Speech

    init(home)
    site = read_site(home)
    kb, note = read_store(home, site)
    import rclpy
    from rclpy.signals import SignalHandlerOptions

    rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)  # 收到退出信号后还要靠它停车
    from .robot.ros import RosRobot

    led = Ledger(home / "shop.sqlite")
    led.tap = show
    robot = RosRobot(site)
    voice = Speech(home, site, robot, ears=not a.deaf)
    sv = Service(site, kb, led, robot, voice, time.monotonic, rng=random.Random(), version=VERSION)
    if note:
        led.event("store_fallback", why=note)
        sv._ticket("设备问题", f"店方资料有问题：{note}", "", True)
    web = start(home, sv, site.get("web", {}).get("port", 8080))
    print(now_text(), f"导购机器人 {VERSION} 已启动，网页端口 {web.port}，本机地址 {'、'.join(addresses()) or '只有机器人内部网'}", flush=True)
    loop = Loop(sv, home)
    try:
        loop.run()
    finally:
        voice.close()
        web.close()
        robot.close()
        led.close()


def cmd_sim(a, home):
    """电脑上练习。--home 指定目录就能练建图标点，不指定用示例门店。"""
    import tempfile

    from .ops.world import DEMO, World
    from .robot.sim import SimClock

    with tempfile.TemporaryDirectory(prefix="x2sim_") as tmp:
        if a.fresh:
            init(tmp)
            site, store, folder = read_site(tmp), Path(tmp) / "store", Path(tmp)
        else:
            site, store, folder = json.loads((DEMO / "site.json").read_text(encoding="utf8")), DEMO / "store", Path(tmp)
            init(folder)
        w = World(seed=a.seed, path=str(folder / "shop.sqlite"), site=site, store=store, clock=SimClock(wall=time.time()))
        w.led.tap = show
        if a.fresh:
            w.sv.staff_open(False)
        web = start(folder, w.sv, a.port, a.host)
        print(f"店员台 http://127.0.0.1:{web.port}/ 口令 {site['staff']['pin']}　看板 /board　现场调试 /setup\n直接打字当顾客说话；“来人”走近一位顾客，“走开”让他离开，“退出”结束。", flush=True)
        lines, people = deque(), []
        threading.Thread(target=lambda: [lines.append(x.strip()) for x in sys.stdin], daemon=True).start()
        try:
            while True:
                t = time.monotonic()
                while lines:
                    x = lines.popleft()
                    if x == "退出":
                        return
                    if x == "来人":
                        people.append(w.walk_in())
                    elif x == "走开" and people:
                        w.leave(people.pop())
                    elif x:
                        w.sv.hear(x, near=True, call=True)
                w.run(0.1)
                time.sleep(max(0.0, 0.1 - (time.monotonic() - t)))
        except KeyboardInterrupt:
            pass
        finally:
            web.close()
            w.led.close()


class Remote:
    """连到正在运行的机器人程序。命令行和网页用的是同一套接口。"""

    def __init__(self, home):
        self.site = read_site(home)
        try:
            port = int((Path(home) / "logs/port").read_text(encoding="utf8"))
        except (OSError, ValueError):
            port = self.site.get("web", {}).get("port", 8080)
        self.base = f"http://127.0.0.1:{port}"
        self.cookie = ""

    def ask(self, path, data=None, wait=8):
        req = urllib.request.Request(self.base + path, None if data is None else json.dumps(data).encode(), {"X-Shop": "1", "Cookie": self.cookie})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=wait) as r:
                self.cookie = (r.getheader("Set-Cookie") or self.cookie).split(";")[0]
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return {"ok": False, "why": json.loads(e.read() or b"{}").get("why", str(e))}

    def login(self):
        got = self.ask("/api/login", {"pin": self.site["staff"]["pin"], "name": "命令行"})
        if not got.get("ok"):
            raise BadSite(f"登录不了：{got.get('why')}")
        return self


def cmd_doctor(a, home):
    from .ops import doctor

    rows = []
    if not a.offline:
        try:
            rows = Remote(home).login().ask("/api/doctor")
        except (OSError, BadSite):
            print("机器人程序没有在运行，只检查环境和文件。")
    if not rows:
        rows = doctor.before(home)
    print(json.dumps(rows, ensure_ascii=False, indent=1) if a.json else doctor.text(rows))
    raise SystemExit(1 if doctor.worst(rows) == "bad" else 0)


def cmd_status(a, home):
    try:
        s = Remote(home).login().ask("/api/state")
    except OSError:
        print("机器人程序没有在运行")
        raise SystemExit(1) from None
    if a.json:
        print(json.dumps({k: v for k, v in s.items() if k != "talk"}, ensure_ascii=False, indent=1))
        return
    print(f"{s['mode_name']}{'' if s['open'] else '（停止营业）'}　在{s['at']}　电量 {s['battery']}%{'，充电中' if s['charging'] else ''}")
    for text in [s["health_text"], s["doubt"], *([f"现在不能走：{'、'.join(s['blockers'])}"] if s["blockers"] else [])]:
        if text:
            print("  " + text)
    print(f"待办 {len(s['tickets'])} 件，进行中的订单 {len(s['orders'])} 张")
    for t in s["tickets"][:10]:
        print(f"  {'!' if t['urgent'] else ' '} {t['kind']}：{t['detail']}")


def cmd_init(a, home):
    made = init(home)
    if "site" in made:
        s = made["site"]["staff"]
        print(f"已生成 {home}/site.json\n店员口令 {s['pin']}（能操作）　查看口令 {s['view_pin']}（只能看）\n请记下来，只告诉店员和现场队员。")
    else:
        print(f"{home}/site.json 已经有了，没有改动。")
    if made.get("store"):
        print("放入了虚构的示例资料，营业前要换成店方资料。")


def cmd_pin(a, home):
    s = set_pin(home, a.pin, a.view)
    print(f"店员口令 {s['pin']}　查看口令 {s['view_pin']}\n重启机器人程序后生效。")


def cmd_report(a, home):
    from .ledger import Ledger

    site = read_site(home)
    led = Ledger(home / "shop.sqlite")
    try:
        page, db = save_day(home, led.reader(), site, read_store(home, site)[0], a.day)
    finally:
        led.close()
    print(page, db, sep="\n")


def cmd_restore(a, home):
    """把自带语音助手还给机器人。"""
    import rclpy
    from aimdk_msgs.srv import MigrateSystemState

    rclpy.init(args=[])
    node = rclpy.create_node("x2shop_restore")
    c = node.create_client(MigrateSystemState, "/aimdk_5Fmsgs/srv/MigrateSystemState")
    ok = False
    if c.wait_for_service(timeout_sec=5):
        for _ in range(3):
            r = MigrateSystemState.Request()
            r.header.header.stamp, r.state = node.get_clock().now().to_msg(), "Ready"
            f = c.call_async(r)
            rclpy.spin_until_future_complete(node, f, timeout_sec=5)
            if f.done() and f.result() is not None:
                ok = f.result().header.status.value == 1
                break
    node.destroy_node()
    rclpy.shutdown()
    print("已请求恢复，几十秒后自带语音助手会回来。" if ok else "机器人没有答应。重启机器人也能恢复。")
    raise SystemExit(0 if ok else 1)


def main(argv=None):
    os.environ.setdefault("TZ", "Asia/Shanghai")
    time.tzset()
    ap = argparse.ArgumentParser(prog="x2", description=f"ANNA ABIGAL 导购机器人 {VERSION}")
    ap.add_argument("--home", help="数据目录，默认 ~/x2shop")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="命令")

    def add(name, fn, text):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        return p

    add("run", cmd_run, "在机器人上运行").add_argument("--deaf", action="store_true", help="不开麦克风")
    p = add("sim", cmd_sim, "电脑上练习：仿真机器人、真实的对话和网页")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--fresh", action="store_true", help="从没标点的空场地开始，练习现场调试")
    p = add("doctor", cmd_doctor, "体检")
    p.add_argument("--json", action="store_true")
    p.add_argument("--offline", action="store_true", help="不连正在运行的程序，只查环境")
    add("status", cmd_status, "看现在的状态").add_argument("--json", action="store_true")
    add("init", cmd_init, "生成场地文件和口令")
    p = add("pin", cmd_pin, "换口令")
    p.add_argument("--pin", default="")
    p.add_argument("--view", default="")
    add("report", cmd_report, "生成某天的日报和账本备份").add_argument("day", nargs="?", help="例如 2027-01-11，默认今天")
    add("restore", cmd_restore, "恢复机器人自带的语音助手")
    a = ap.parse_args(argv)
    try:
        a.fn(a, where(a.home))
    except BadSite as e:
        print(e, file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
