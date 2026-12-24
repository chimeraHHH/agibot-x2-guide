"""整机程序联测：看护进程 + 主程序 + 网页，对接模拟机器人。行走途中强杀、卡死主程序，机器人都要停下并自动恢复。

在装有 ROS 2 Humble 和 aimdk_msgs 的环境运行：python3 -m pc2_tests.ros_service
"""

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from pc2.__main__ import Remote
from pc2.ledger import Ledger

ROOT = Path(__file__).resolve().parents[1]


def main():
    import rclpy
    from std_msgs.msg import String

    home = Path(tempfile.mkdtemp(prefix="x2service_"))
    site = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
    site["service"] = {"greet_gap": 600}
    site["staff"], site["web"] = {"pin": "7351", "view_pin": "9462"}, {"port": 18080}
    (home / "site.json").write_text(json.dumps(site, ensure_ascii=False), encoding="utf8")
    env = {**os.environ, "X2_HOME": str(home)}
    mock = subprocess.Popen([sys.executable, "-m", "pc2.robot.mock", str(home / "site.json")], cwd=ROOT)
    rclpy.init()
    node, seen, results, began = rclpy.create_node("x2service_test"), {}, [], time.monotonic()
    node.create_subscription(String, "/x2mock/state", lambda m: seen.update(json.loads(m.data)), 10)
    ctl = node.create_publisher(String, "/x2mock/control", 10)
    threading.Thread(target=lambda: rclpy.spin(node), daemon=True).start()
    time.sleep(2)
    log = open(home / "run.log", "w", encoding="utf8")
    watch = subprocess.Popen([sys.executable, "-m", "pc2.watch", "--", "--deaf"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    r = Remote(home)

    def wait(sec, fn):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            try:
                got = fn()
                if got:
                    return got
            except (OSError, KeyError, IndexError):
                pass
            time.sleep(0.05)
        return None

    def check(name, ok, note=""):
        results.append((name, bool(ok)))
        print(f"{'通过' if ok else '失败'}  {name}  {note}", flush=True)

    def child():
        """主程序的进程号：看护进程的子进程里命令行带 pc2 run 的那个。"""
        for p in Path("/proc").glob("[0-9]*"):
            try:
                cmd = (p / "cmdline").read_bytes().split(b"\0")
                if b"run" in cmd and b"pc2" in cmd and int((p / "stat").read_text().rsplit(")", 1)[1].split()[1]) == watch.pid:
                    return int(p.name)
            except (OSError, ValueError, IndexError):
                continue
        return None

    def ready():
        r.cookie = ""
        r.login()
        s = r.ask("/api/state")
        return s if s.get("located") and s["mode"] not in ("boot",) else None

    def still():
        """机器人真的停了多久。"""
        a = (seen["x"], seen["y"])
        time.sleep(0.6)
        return math.dist(a, (seen["x"], seen["y"])) < 0.03

    def depart(point):
        got = r.ask("/api/do", {"name": "go", "args": {"point": point}})
        x, y = seen["x"], seen["y"]
        return got.get("ok") and wait(8, lambda: math.dist((x, y), (seen["x"], seen["y"])) > 0.6)

    try:
        check("开机后网页可用并完成定位", wait(25, ready), (r.ask("/api/state") or {}).get("mode_name"))
        check("本地合成没装好时改用自带播报", wait(10, lambda: any("PlayTts" in str(c) for c in seen.get("calls", [])) or "TTS" in str(seen)), seen.get("calls", [])[-3:])
        check("出发去鞋区", depart("shoes"))
        first = child()
        os.kill(first, signal.SIGKILL)
        t = time.monotonic()
        check("主程序被强杀后机器人停下", wait(6, still), f"{time.monotonic() - t:.1f} 秒内停稳")
        check("看护进程重新拉起主程序", wait(20, ready) and child() != first, f"{time.monotonic() - t:.1f} 秒后恢复营业")
        ev = Ledger(home / "shop.sqlite").reader().events(("power_back", "boot"))
        check("账本记下这次中断", any(e["kind"] == "power_back" for e in ev), ev[-1:])
        wait(12, lambda: r.ask("/api/do", {"name": "stop"})["ok"] and not r.ask("/api/state")["goal"])
        check("再次出发", depart("coat"))
        second = child()
        os.kill(second, signal.SIGSTOP)
        t = time.monotonic()
        check("主程序卡死后机器人停下", wait(12, lambda: child() != second and still()), f"{time.monotonic() - t:.1f} 秒内停稳")
        check("卡死后也能自动恢复", wait(20, ready), f"{time.monotonic() - t:.1f} 秒后恢复营业")
        wait(12, lambda: r.ask("/api/do", {"name": "stop"})["ok"] and not r.ask("/api/state")["goal"])
        check("第三次出发", depart("shoes"))
        t = time.monotonic()
        watch.terminate()
        check("收到关机信号先停稳再退出", wait(12, lambda: watch.poll() is not None) and still(), f"用时 {time.monotonic() - t:.1f} 秒，退出码 {watch.poll()}")
        led = Ledger(home / "shop.sqlite")
        ev = led.events(("nav_end", "shutdown"))
        check("正常收尾写进账本", ev and ev[-1]["kind"] == "shutdown" and ev[-1]["clean"] and led.verify()[0], ev[-2:])
        check("没有程序异常", not led.events(("crash",)), led.events(("crash",))[-1:])
        led.close()
    finally:
        for p in (watch, mock):
            if p.poll() is None:
                p.kill()
        c = child()
        if c:
            os.kill(c, signal.SIGKILL)
        log.close()
    bad = [n for n, ok in results if not ok]
    if bad:
        print((home / "run.log").read_text(encoding="utf8")[-3500:])
    shutil.rmtree(home, ignore_errors=True)
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过，用时 {time.monotonic() - began:.0f} 秒", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    main()
