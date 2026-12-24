"""看护进程：主程序退出或卡住时，先让机器人停下，再把主程序拉起来。

python3 -m pc2.watch -- 主程序的参数

主程序每半秒从管道报一次平安，并带上正在走的导航任务。看护进程自己有一个小节点，
主程序没了它也能对着那个任务发停止请求。真正的急停永远是机身按钮和遥控器。
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

QUIET_MOVING, QUIET_STILL, QUIET_START = 4.0, 20.0, 90.0  # 多久没有平安信号算卡住
STOP = 2  # PncTaskRequest 的“停止”


def say(text):
    print(time.strftime("%H:%M:%S"), "看护", text, flush=True)


class Brake:
    """只会发停止请求。没有 ROS 的电脑上什么也不做。"""

    def __init__(self, on=True):
        self.pub = None
        if not on:
            return
        try:
            import rclpy
            from aimdk_msgs.msg import PncTaskRequest
            from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
            from rclpy.signals import SignalHandlerOptions

            rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)  # 收到退出信号时还要用它停车
            self.node, self.kind = rclpy.create_node("x2shop_watch"), PncTaskRequest
            self.pub = self.node.create_publisher(PncTaskRequest, "/aima/te/pnc_task_request", QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT, durability=DurabilityPolicy.VOLATILE))
        except Exception as e:
            say(f"停车通道没有建立：{e}")

    def stop(self, nav):
        if not self.pub:
            return
        from .robot.ros import fill_nav

        for n in range(10):  # 尽力而为的话题，多发几次
            self.pub.publish(fill_nav(self.kind(), self.node.get_clock().now().to_msg(), n + 1, STOP, nav, nav.get("map")))
            time.sleep(0.12)


class Watch:
    def __init__(self, argv, brake=None, quiet=(QUIET_MOVING, QUIET_STILL, QUIET_START), backoff=(1, 2, 5, 10, 30)):
        self.argv, self.brake, self.quiet, self.backoff = argv, brake or Brake(), quiet, backoff
        self.proc = None
        self.quit = threading.Event()
        self.starts = 0

    def _spawn(self):
        r, w = os.pipe()
        self.starts += 1
        self.beats: queue.Queue = queue.Queue()
        self.proc = subprocess.Popen(self.argv, env={**os.environ, "X2_WATCH_FD": str(w)}, pass_fds=(w,), stdin=subprocess.DEVNULL)
        os.close(w)
        threading.Thread(target=self._read, args=(r, self.beats), daemon=True).start()

    @staticmethod
    def _read(fd, box):
        with os.fdopen(fd, encoding="utf8") as f:
            for line in f:
                try:
                    box.put(json.loads(line))
                except ValueError:
                    continue

    def _guard(self):
        """看着这一次运行，返回（退出码, 原因, 最后的导航任务）。"""
        last, nav, seen = time.monotonic(), None, False
        while True:
            try:
                b = self.beats.get(timeout=0.1)
                last, nav, seen = time.monotonic(), b.get("nav"), True
                continue
            except queue.Empty:
                pass
            code = self.proc.poll()
            if code is not None:
                return code, f"退出（{code}）", nav
            limit = self.quiet[2] if not seen else self.quiet[0] if nav else self.quiet[1]
            if time.monotonic() - last > limit:
                self.proc.kill()
                self.proc.wait(10)
                return -9, f"{limit:g} 秒没有回应", nav

    def run(self):
        fails = 0
        while not self.quit.is_set():
            began = time.monotonic()
            self._spawn()
            code, why, nav = self._guard()
            if nav:
                say("机器人还在走，发停止请求")
                self.brake.stop(nav)
            if self.quit.is_set() or code == 0:
                return code
            if code == 2:  # 参数或场地文件有错，重启也没用
                say("主程序因为设置有误退出，请按上面的提示处理")
                return code
            fails = 0 if time.monotonic() - began > 300 else fails + 1
            wait = self.backoff[min(fails, len(self.backoff) - 1)]
            say(f"主程序{why}，{wait} 秒后重新启动")
            self.quit.wait(wait)
        return 0

    def end(self, *_):
        """请主程序自己收尾；8 秒还没走就强行结束。"""
        self.quit.set()
        p = self.proc
        if p and p.poll() is None:
            p.send_signal(signal.SIGTERM)
            late = threading.Timer(8, lambda: p.poll() is None and p.kill())
            late.daemon = True
            late.start()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    argv = argv[1:] if argv[:1] == ["--"] else argv
    w = Watch([sys.executable, "-m", "pc2", "run", *argv], Brake("--sim" not in argv))
    signal.signal(signal.SIGTERM, w.end)
    signal.signal(signal.SIGINT, w.end)
    if Path("/run/.containerenv").exists():
        # 官方要求容器共用机器人的进程表，容器没了里面的程序不会自动消失。让系统在上级进程退出时通知这里收尾
        ctypes.CDLL(None).prctl(1, signal.SIGTERM)
    raise SystemExit(w.run())


if __name__ == "__main__":
    main()
