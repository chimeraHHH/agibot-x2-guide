"""嘴巴：排队、合成、流式播放。独立进程运行，崩了不影响导航和安全逻辑。

python3 -m pc2.speech.voice --models 目录 --store 目录 [--out ros|null|wav:文件]
"""

from __future__ import annotations

import argparse
import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .pipe import Port
from .synth import RATE, Synth

CHUNK = RATE // 10  # 每次送 100 毫秒
LEAD = 0.28  # 预先送出的音频时长，也就是打断后最多还会响多久


class NullOut:
    """不出声，只按时间走。用于测试；给了文件名就存成 wav。"""

    def __init__(self, path=None):
        self.path, self.data = path, []
        self.lost = False
        self.heard = True

    def open(self):
        return True

    def close(self):
        if self.path and self.data:
            from .synth import write_wav

            write_wav(self.path, np.concatenate(self.data))

    def write(self, pcm):
        if self.path:
            self.data.append(pcm.copy())


class RosOut:
    """推流到机器人喇叭。先申请音频焦点；系统的安全告警优先级更高，会把我们打断。"""

    NAME, PRIORITY = "x2shop", 7

    def __init__(self):
        import rclpy
        from aimdk_msgs.msg import AudioPlayback, FocusResponse, PlayStateChange
        from aimdk_msgs.srv import AbandonAudioFocus, RequestAudioFocus
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy

        rclpy.init(args=[])
        self.rclpy, self.Msg = rclpy, AudioPlayback
        self.node = rclpy.create_node("x2shop_voice")
        rel = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE)
        be = QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT, durability=DurabilityPolicy.VOLATILE)
        self.pub = self.node.create_publisher(AudioPlayback, "/aima/hal/audio/playback", rel)
        self.node.create_subscription(FocusResponse, "/aima/hal/audio/focus_response", self._focus, rel)
        self.node.create_subscription(PlayStateChange, "/aima/hal/audio/play_state", self._state, be)
        self.ask, self.quit = RequestAudioFocus, AbandonAudioFocus
        self.c_ask = self.node.create_client(RequestAudioFocus, "/aimdk_5Fmsgs/srv/RequestAudioFocus")
        self.c_quit = self.node.create_client(AbandonAudioFocus, "/aimdk_5Fmsgs/srv/AbandonAudioFocus")
        self.lost, self.heard, self.have = False, False, False
        threading.Thread(target=lambda: rclpy.spin(self.node), daemon=True).start()

    def _focus(self, m):
        if m.pkg_name == self.NAME and not m.focus_gain:
            self.lost, self.have = True, False

    def _state(self, m):
        if m.pkg_name == self.NAME and m.state.value == 1:
            self.heard = True

    def _call(self, client, kind):
        r = kind.Request()
        r.focus_requester.pkg_name, r.focus_requester.priority, r.focus_requester.priority_weight = self.NAME, self.PRIORITY, 0
        if not client.wait_for_service(timeout_sec=0.5):
            return None
        done, sent = threading.Event(), []
        for _ in range(3):  # 跨板服务偶尔丢应答：最多等半秒，不能让顾客干等
            r.request.header.stamp = self.node.get_clock().now().to_msg()
            f = client.call_async(r)
            f.add_done_callback(lambda _: done.set())
            sent.append(f)
            if done.wait(0.17):
                break
        got = next((f.result() for f in sent if f.done() and not f.exception()), None)
        for f in sent:
            if not f.done():
                client.remove_pending_request(f)
        return got

    def open(self):
        """拿到焦点返回 True。服务没有应答时也照常推流（官方说明推流本身不检查焦点）。"""
        if self.have and not self.lost:
            return True
        r = self._call(self.c_ask, self.ask)
        self.lost = False
        self.have = r is None or bool(r.focus_response.focus_gain)
        self.heard = False
        return self.have

    def close(self):
        if self.have:
            self._call(self.c_quit, self.quit)
        self.have = False

    def write(self, pcm):
        m = self.Msg()
        m.stamps = self.node.get_clock().now().to_msg()
        m.info.channels, m.info.sample_rate = 1, RATE
        m.info.sample_format, m.info.coding_format = "S16LE", "PCM"
        m.data.data = pcm.astype("<i2").tobytes()
        m.pkg_name = m.token_id = self.NAME
        self.pub.publish(m)


class Player:
    HOLD = 15.0  # 一轮对话里不反复申请和归还音频焦点

    def __init__(self, synth, out, send):
        self.synth, self.out, self.send = synth, out, send
        self.queue: list = []  # (token, text, [句子], [合成任务])
        self.cond = threading.Condition()
        self.pool = ThreadPoolExecutor(1)
        self.epoch = 0  # 每次打断加一，正在播的看到变化就停
        self.gain, self.duck = 1.0, 1.0
        self.silent = 0  # 连续几句没有收到“开始播放”
        self.alive = True
        threading.Thread(target=self._run, daemon=True).start()

    def say(self, token, text, cut=False):
        parts = self.synth.parts(text)
        with self.cond:
            if cut:
                self._drop()
            jobs = [self.pool.submit(self.synth.get, p) for p in parts]
            self.queue.append((token, text, parts, jobs))
            self.cond.notify()

    def _drop(self):
        self.epoch += 1
        for token, _, _, jobs in self.queue:
            for j in jobs:
                j.cancel()
            self.send("spoken", token=token, ok=False, cut=True)
        self.queue.clear()

    def hush(self):
        with self.cond:
            self._drop()
            self.cond.notify()

    def _run(self):
        idle = None
        while self.alive:
            with self.cond:
                if not self.queue:
                    self.cond.wait(0.5)
                if not self.queue:
                    if idle and time.monotonic() - idle > self.HOLD:
                        idle = None
                        self.out.close() if not isinstance(self.out, NullOut) else None
                    continue
                token, text, parts, jobs = self.queue.pop(0)
                epoch = self.epoch
            try:
                ok, cut = self._play(token, text, parts, jobs, epoch)
            except Exception as e:
                self.send("log", kind="voice_error", data={"why": str(e)[:200], "text": text[:40]})
                ok, cut = False, False
            self.send("spoken", token=token, ok=ok, cut=cut)
            idle = time.monotonic()

    def _play(self, token, text, parts, jobs, epoch):
        began, sent, first = None, 0.0, time.monotonic()
        waited = 0.0
        i = 0
        while i < len(parts):
            pcm = jobs[i].result(timeout=30)
            pause = 0.16 if parts[i][-1:] in "。！？!?；;" else 0.06
            pcm = np.concatenate([np.zeros(int(0.03 * RATE), np.int16), pcm, np.zeros(int(pause * RATE), np.int16)])
            if epoch != self.epoch:
                return False, True
            if not self.out.open():
                # 系统正在播更重要的内容，等它说完；等太久就放弃这句
                time.sleep(0.4)
                waited += 0.4
                if waited > 8 or epoch != self.epoch:
                    return False, True
                continue
            if began is None:
                began = time.monotonic()
                self.send("begin", token=token, text=text, wait=round(began - first, 2))
            self.send("line", token=token, text=parts[i])
            lost = False
            for k in range(0, len(pcm), CHUNK):
                if epoch != self.epoch:
                    return False, True
                if self.out.lost:
                    lost = True
                    break
                now = time.monotonic()
                if now - began > sent + 0.05:  # 断流过，重新对时
                    began = now - sent
                self.out.write(self._gain(pcm[k : k + CHUNK]))
                sent += min(CHUNK, len(pcm) - k) / RATE
                while sent - (time.monotonic() - began) > LEAD and epoch == self.epoch and not self.out.lost:
                    time.sleep(0.01)
            if lost:
                self.send("log", kind="voice_preempted", data={"text": parts[i]})
                self.out.lost = False
                began, sent = None, 0.0
                time.sleep(0.6)
                waited += 0.6
                continue  # 被系统告警打断，重说这一句
            i += 1
        left = sent - (time.monotonic() - began) if began else 0
        end = time.monotonic() + max(0.0, left)
        while time.monotonic() < end and epoch == self.epoch:
            time.sleep(0.02)
        self.silent = 0 if self.out.heard else self.silent + 1
        if self.silent == 3:
            self.send("log", kind="voice_silent", data={"why": "连续三句没有收到机器人的播放状态"})
        return epoch == self.epoch, epoch != self.epoch

    def _gain(self, pcm):
        """顾客插话时把自己的声音压低，渐变避免咔嗒声。"""
        if self.gain == self.duck == 1.0:
            return pcm
        ramp = np.linspace(self.gain, self.duck, len(pcm), dtype=np.float32)
        self.gain = self.duck
        return (pcm * ramp).astype(np.int16)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--store", required=True)
    ap.add_argument("--out", default="ros")
    ap.add_argument("--speed", type=float, default=1.08)
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--names", default="{}")
    a = ap.parse_args()
    port, t0 = Port(), time.monotonic()
    synth = Synth(a.models, a.store, a.speed, a.threads, json.loads(a.names))
    synth.load()
    out = RosOut() if a.out == "ros" else NullOut(a.out[4:] if a.out.startswith("wav:") else None)
    player = Player(synth, out, port.send)
    port.send("ready", seconds=round(time.monotonic() - t0, 1))
    beat, warm, job = time.monotonic(), [], None
    while True:
        # 预先合成只在没话说的时候做，一次一句，不挡正在进行的对话
        if warm and not player.queue and (job is None or job.done()):
            job = player.pool.submit(synth.get, warm.pop(0))
        try:
            m = port.inbox.get(timeout=0.1 if warm else 2.0)
        except queue.Empty:
            m = {}
        op = m.get("op")
        if op == "say":
            player.say(m["token"], m["text"], m.get("cut", False))
        elif op == "hush":
            player.hush()
        elif op == "duck":
            player.duck = float(m.get("gain", 0.25)) if m.get("on") else 1.0
        elif op == "names":
            synth.names = m["names"]
        elif op == "warm":
            warm += [p for t in m["texts"] for p in synth.parts(t) if not synth.ready(p)]
        elif op == "quit":
            player.hush()
            out.close()
            return
        if time.monotonic() - beat > 2:
            beat = time.monotonic()
            port.send("beat", made=synth.made, hit=synth.hit, warm=len(warm))


if __name__ == "__main__":
    main()
