"""真实 aimdk_msgs 联测：适配层 + 编排层 对接同名话题与服务的模拟机器人。

在装有 ROS 2 Humble 和 aimdk_msgs 的环境运行：python3 -m pc2_tests.ros_contract
"""

import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class QuickVoice:
    """不出声的语音，时长缩短，让联测在一分钟左右完成。"""

    def __init__(self):
        self.queue, self.said, self.current, self.events = [], [], None, []

    @property
    def speaking(self):
        return bool(self.current or self.queue)

    @property
    def text(self):
        return self.current[0] if self.current else ""

    def say(self, text, token=None, cut=False, prio=5):
        if cut:
            self.hush()
        self.queue.append((text, token))

    def hush(self):
        for _, token in ([self.current[:2]] if self.current else []) + self.queue:
            self.events.append({"type": "spoken", "token": token, "ok": False, "cut": True})
        self.current, self.queue = None, []

    def poll(self):
        now = time.monotonic()
        if self.current and now > self.current[2]:
            self.events.append({"type": "spoken", "token": self.current[1], "ok": True})
            self.current = None
        if not self.current and self.queue:
            text, token = self.queue.pop(0)
            self.current = (text, token, now + 0.6)
            self.said.append(text)
        out, self.events = self.events, []
        return out


def main():
    import rclpy
    from std_msgs.msg import String

    from pc2 import kb as kbmod
    from pc2.flow.service import Service
    from pc2.ledger import Ledger
    from pc2.ops.setup import Setup
    from pc2.robot.ros import RosRobot

    site = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
    site.setdefault("map", {})["id"] = 7
    site["nav"] = {**site.get("nav", {}), "speed": 0.6, "speed_max": 0.6}
    site["service"] = {"greet_gap": 2, "manual_back_s": 2.0, "fault_clear_s": 1.5}
    home = Path(tempfile.mkdtemp(prefix="x2contract_"))
    path = home / "mock_site.json"
    path.write_text(json.dumps(site, ensure_ascii=False), encoding="utf8")
    mock = subprocess.Popen([sys.executable, "-m", "pc2.robot.mock", str(path)], cwd=ROOT)
    results, wait_total = [], time.monotonic()
    try:
        rclpy.init()
        robot = RosRobot(site)
        ctl = robot.node.create_publisher(String, "/x2mock/control", 10)
        send = lambda **kw: ctl.publish(String(data=json.dumps(kw)))
        seen = {}
        robot.node.create_subscription(String, "/x2mock/state", lambda m: seen.update(json.loads(m.data)), 10)
        voice, led = QuickVoice(), Ledger(":memory:")
        sv = Service(site, kbmod.load(ROOT / "pc2/demo/store", site), led, robot, voice, time.monotonic, rng=random.Random(1), wall=time.time)

        def run(sec, until=None):
            end = time.monotonic() + sec
            while time.monotonic() < end:
                sv.step()
                if until and until():
                    return True
                time.sleep(0.03)
            return bool(until and until())

        def check(name, ok, note=""):
            results.append((name, bool(ok)))
            print(f"{'通过' if ok else '失败'}  {name}  {note}", flush=True)

        def tell(text):
            run(8, lambda: not voice.speaking)
            sv.hear(text)
            run(0.2)

        ev = lambda *k: led.events(k)
        check("收到定位、电量、运控、任务状态", run(8, lambda: robot.state.pose and robot.state.battery and robot.state.mode and robot.state.slam == 3), robot.state.seen.keys())
        check("注册自有输入源", run(15, lambda: robot.registered))
        check("请自带语音助手让出麦克风", run(12, lambda: robot.state.system == "Develop_Audio_ROS"), ev("system_ask")[-1:])
        send(walk_in=True)
        check("看到走近的顾客并主动迎宾", run(8, lambda: ev("greet")), [round(p.distance, 1) for p in robot.state.people])
        check("挥手动作被接受", run(4, lambda: any(e.get("name") == "wave" and e["ok"] for e in ev("gesture"))))
        tell("带我去鞋区")
        tell("好的")
        send(people="follow")
        check("起步并收到 PNC 确认", run(8, lambda: ev("nav_ack")), ev("nav_ack")[-1:])
        run(2.5)
        send(person=[4.8, 2.2])
        check("有人挡路时停下并礼貌请让", run(14, lambda: any("借过" in t for t in voice.said)), seen.get("status"))
        send(people="follow")
        run(6, lambda: robot.state.speed > 0.1)
        run(1.0)
        send(faults={"lost": True})
        run(1.5)
        send(faults={"lost": False})
        check("走到一半丢定位，原地找回后接着走", run(12, lambda: ev("relocalized") and ev("nav_resume")[-1:] and ev("nav_resume")[-1]["why"] == "locate"), ev("relocalized")[-1:])
        check("没定位时的暂停请求也带着本店地图编号", seen.get("bad") == 0, seen.get("bad"))
        check("带到鞋区并核验位置", run(25, lambda: ev("nav_end")) and ev("nav_end")[-1]["outcome"] == "arrived", ev("nav_end")[-1:])
        tell("带我去试衣间")
        tell("好")
        run(6, lambda: sv.mover.active)
        run(1.5)
        send(touch=True)
        check("摸头立刻停下", run(3, lambda: sv.mover.active and "touch" in sv.mover.job.hold and robot.state.speed < 0.1))
        send(faults={"remote": "rc"})
        check("遥控接管后不再控制", run(4, lambda: sv.mode == "manual"), robot.state.source)
        send(faults={"remote": ""})
        check("遥控停手后自动恢复服务", run(9, lambda: sv.mode == "talk"), robot.source_name)
        send(faults={"estop": True})
        check("急停识别并停机", run(4, lambda: sv.mode == "fault"), robot.state.health)
        send(faults={"estop": False})
        check("急停解除后恢复", run(9, lambda: sv.mode != "fault"), robot.state.health)
        send(faults={"lost": True})
        run(2.5, lambda: robot.state.slam != 3)
        send(faults={"lost": False})
        n = len(ev("relocalized"))
        check("定位丢失后自动重定位", run(14, lambda: robot.state.slam == 3 and len(ev("relocalized")) > n))
        run(3, lambda: robot.state.mode == "STAND_DEFAULT")
        base = list(robot.calls.stats.get("SetMcPresetMotion", (0, 0, 0)))
        send(late_service=0.7)
        run(0.3)
        robot.gesture("show")
        run(2.5, lambda: robot.calls.stats["SetMcPresetMotion"][1] > base[1])
        ok, all_, slow = robot.calls.stats["SetMcPresetMotion"]
        check("应答迟到 0.7 秒仍能收到", ok - base[0] == 1, f"{ok - base[0]}/{all_ - base[1]}")
        send(late_service=0, drop_service=2)
        run(0.3)
        base = [ok, all_]
        for g in ("show", "heart", "wave"):
            robot.gesture(g)
            run(2, lambda: robot.calls.stats["SetMcPresetMotion"][1] > all_)
            ok, all_, slow = robot.calls.stats["SetMcPresetMotion"]
        check("每 3 次只应答 1 次时靠重试成功", ok - base[0] == 3, f"{ok - base[0]}/{all_ - base[1]} 最长{slow:.1f}秒")
        send(drop_service=0, forget_source=True)
        run(0.5)
        n = len(ev("gesture"))
        robot.gesture("show")
        run(4, lambda: len(ev("gesture")) > n)
        refused = not ev("gesture")[-1]["ok"]
        back = run(12, lambda: robot.registered)
        robot.gesture("show")
        run(4, lambda: len(ev("gesture")) > n + 1)
        check("运控重启后重新注册输入源，动作恢复", refused and back and ev("gesture")[-1]["ok"], ev("gesture")[-1:])
        send(battery=15, drop_service=0)
        check("低电量报给店员", run(4, lambda: any("电量" in t["detail"] for t in led.tickets())))
        send(battery=80)
        setup = Setup(sv, home)
        sv.staff_open(False)
        run(1)
        do = lambda op, **a: sv.staff_setup(op, who="测试", **a)
        send(pose=[0, 0, 0])
        do("map_start")
        run(1.5, lambda: robot.state.slam == 2)
        got = do("map_save", name="contract_map")
        check("建图、保存并在新地图里定位", run(25, lambda: sv.site["map"].get("name") == "contract_map" and robot.state.slam == 3 and robot.state.map_id == sv.site["map"]["id"]), (got, sv.site["map"], setup.note))
        png = home / "map.png"
        check("取到地图图片", png.exists() and png.read_bytes()[:4] == b"\x89PNG", png.exists() and png.stat().st_size)
        run(1.5)
        got = do("mark", id="home")
        check("在新地图里标点", got["ok"] and abs(sv.site["points"]["home"]["x"] - robot.state.pose.x) < 0.05, got)
        check("账本完整", led.verify()[0], led.verify())
        sv.close()
        robot.close()
        rclpy.shutdown()
    finally:
        mock.terminate()
        mock.wait(5)
        shutil.rmtree(home, ignore_errors=True)
    bad = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过，用时 {time.monotonic() - wait_total:.0f} 秒")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
