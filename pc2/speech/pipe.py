"""子进程与主进程之间的一行一条 JSON 通信，以及子进程的看护。"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time


class Port:
    """子进程一侧。标准输出只走协议，第三方库的打印全部改到标准错误。"""

    def __init__(self):
        self.out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
        os.dup2(2, 1)
        self.lock = threading.Lock()
        self.inbox: queue.Queue = queue.Queue()
        self.closed = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in sys.stdin:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                continue
        self.closed.set()  # 主进程没了，子进程跟着退出
        self.inbox.put({"op": "quit"})

    def send(self, event, /, **data):
        with self.lock:
            try:
                self.out.write(json.dumps({"type": event, **data}, ensure_ascii=False) + "\n")
                self.out.flush()
            except (OSError, ValueError):
                self.closed.set()


class Child:
    """主进程一侧。子进程退出或长时间没有心跳就重启，间隔逐次拉长。"""

    def __init__(self, name, argv, clock=time.monotonic, log=None, env=None, delay=0.0, quiet_s=15.0, err=None):
        self.name, self.argv, self.clock, self.log = name, argv, clock, log or (lambda *a, **k: None)
        self.env, self.err = {**os.environ, **(env or {})}, err
        self.quiet_s, self.fails, self.starts = quiet_s, 0, 0
        self.proc = None
        self.ready = False
        self.inbox: queue.Queue = queue.Queue()
        self.next_t = clock() + delay
        self.beat = clock()

    def _start(self):
        self.starts += 1
        self.beat, self.ready = self.clock(), False
        out = open(self.err, "ab") if self.err else None
        try:
            self.proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=out, env=self.env, text=True, encoding="utf-8", bufsize=1)
        finally:
            if out:
                out.close()
        threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()

    def _pump(self, proc):
        try:
            for line in proc.stdout:
                try:
                    self.inbox.put((proc.pid, json.loads(line)))
                except ValueError:
                    continue
        except (OSError, ValueError):
            pass  # 停止时管道已关闭

    def send(self, **data) -> bool:
        if not self.proc or self.proc.poll() is not None:
            return False
        try:
            self.proc.stdin.write(json.dumps(data, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def poll(self) -> list[dict]:
        now, out = self.clock(), []
        if self.proc is None:
            if now >= self.next_t:
                self._start()
            return out
        while True:
            try:
                pid, ev = self.inbox.get_nowait()
            except queue.Empty:
                break
            if pid != self.proc.pid:
                continue
            self.beat = now
            if ev.get("type") == "ready":
                self.ready = True
                self.log("child_ready", name=self.name, starts=self.starts, seconds=ev.get("seconds"))
            out.append(ev)
        if self.ready and now - self.beat < 1 and self.fails and now - self.next_t > 120:
            self.fails = 0
        dead = self.proc.poll() is not None
        # 加载模型时没有心跳，给足时间
        if dead or now - self.beat > (self.quiet_s if self.ready else 90):
            self.log("child_down", name=self.name, code=self.proc.poll(), why="退出" if dead else "没有心跳")
            self.stop(0.5)
            self.fails += 1
            self.next_t = now + min(60.0, 1.5 * 2 ** min(self.fails, 5))
            self.proc, self.ready = None, False
            out.append({"type": "down", "name": self.name})
        return out

    def stop(self, wait=2.0):
        if not self.proc:
            return
        self.send(op="quit")
        try:
            self.proc.wait(wait)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except OSError:
                pass
