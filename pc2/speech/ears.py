"""耳朵：原始麦克风 → 回声消除 → 断句 → 多麦对齐 → 两个识别器。不需要唤醒词。

python3 -m pc2.speech.ears --models 目录 [--in ros|wav:文件]
"""

from __future__ import annotations

import argparse
import queue
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .front import BLOCK, RATE, Canceller, Floor, align, level, split
from .pipe import Port

HOP = BLOCK / RATE
# 说到这些词就不等句子结束，立刻送出
URGENT = ("停", "别走", "别动", "站住", "等一下", "等下", "救命", "慢点", "小心")


class Vad:
    WINDOW = 512

    def __init__(self, model, threshold=0.5):
        import sherpa_onnx as so

        c = so.VadModelConfig(silero_vad=so.SileroVadModelConfig(model=str(model), threshold=threshold, min_silence_duration=0.1, min_speech_duration=0.06, window_size=self.WINDOW), sample_rate=RATE, num_threads=1)
        self.m = so.VadModel.create(c)
        self.buf = np.zeros(0, np.float32)
        self.on = False

    def __call__(self, x) -> bool:
        self.buf = np.concatenate([self.buf, x])
        while len(self.buf) >= self.WINDOW:
            self.on = self.m.is_speech(self.buf[: self.WINDOW])
            self.buf = self.buf[self.WINDOW :]
        return self.on


class Asr:
    """主识别器带西南官话训练数据；副识别器来自另一套数据，错法不同，便于互相印证。"""

    def __init__(self, models, threads=3):
        import sherpa_onnx as so

        models = Path(models)
        R = so.OfflineRecognizer
        self.engines = []
        d = models / "paraformer-chuan"
        self.engines.append(("para", R.from_paraformer(paraformer=str(d / "model.int8.onnx"), tokens=str(d / "tokens.txt"), num_threads=threads)))
        d = models / "sensevoice"
        if (d / "model.int8.onnx").exists():
            self.engines.append(("sense", R.from_sense_voice(model=str(d / "model.int8.onnx"), tokens=str(d / "tokens.txt"), num_threads=threads, use_itn=False, language="zh")))
        self.pool = ThreadPoolExecutor(len(self.engines))
        for f in self.start(np.zeros(RATE, np.float32)):
            f.result()

    def _one(self, engine, x):
        s = engine.create_stream()
        s.accept_waveform(RATE, x)
        engine.decode_stream(s)
        return s.result.text.strip()

    def start(self, x):
        return [self.pool.submit(self._one, e, x) for _, e in self.engines]

    def texts(self, x, patience=0.45):
        """主识别器出结果后，副识别器最多再等 patience 秒。"""
        jobs = self.start(x)
        out = [jobs[0].result(timeout=20)]
        for j in jobs[1:]:
            try:
                out.append(j.result(timeout=patience))
            except Exception:
                j.cancel()
        return out


def loudness(x, target=0.09):
    s = np.abs(x) > 0.1 * (np.abs(x).max() + 1e-9)
    rms = float(np.sqrt(np.mean(x[s] ** 2))) if s.any() else 0
    return np.clip(x * min(80.0, target / rms), -1, 1).astype(np.float32) if rms > 1e-6 else x


class Ears:
    PRE = 0.36  # 句首多留一点，免得吃掉第一个字
    PRE_PLAY = 0.9  # 自己正在播报时要攒够证据才算有人插话，所以回看更久
    PROOF = 0.15  # 至少这么久的声音不能用回声解释，才认定是真人
    FADE = 5.0  # 回声估计每帧最多回落几分贝，容纳混响尾巴
    SURE_GAP = -4.0  # 剩余声音比回声估计高出多少分贝才算证据
    LEARN = 12.0  # 开机后先听自己说够这么久，回声消除学好了才允许插话

    def __init__(self, asr, vad, send, end_s=0.6, peek_s=0.24, near_snr=9.0, longest=14.0, clock=time.monotonic, sync=False):
        self.asr, self.vad, self.send, self.clock = asr, vad, send, clock
        self.end_s, self.peek_s, self.near_snr, self.longest = end_s, peek_s, near_snr, longest
        self.aec = None
        self.floor = Floor()
        self.past: deque = deque(maxlen=int(self.PRE_PLAY / HOP))
        self.seg: list = []
        self.talk = 0.0  # 本句里确实有人声的时长
        self.still = 0.0
        self.played = 0
        self.hot = deque(maxlen=4)
        self.proof = deque(maxlen=20)  # 最近 0.6 秒里哪些帧肯定是真人
        self.real = 0.0
        self.echo_db = -90.0
        self.on = False
        self.version = 0
        self.guess = None  # (版本, 结果)
        self.peeked = False
        self.jobs: queue.Queue = queue.Queue()
        self.blocks = 0
        self.keep = ""  # 听力测试时把每句话存到这个目录，平时不存
        self.sync = sync  # 离线评测：识别就地完成，不开线程
        if not sync:
            threading.Thread(target=self._decode, daemon=True).start()

    # ---- 每 30 毫秒一帧 ----
    def feed(self, mic, ref):
        if self.aec is None or self.aec.C != len(mic):
            self.aec = Canceller(len(mic))
        self.blocks += 1
        clean, playing = self.aec(mic, ref)
        mono = clean.mean(0)
        db = level(mono)
        voiced = self.vad(mono)
        # 店里的音乐也可能被当成人声，所以还要明显高过底噪
        above = db - self.floor.db
        self.echo_db = max(level(self.aec.y_old.mean(0)), self.echo_db - self.FADE) if playing else -90.0
        if not playing:
            self.floor.add(mono)  # 取低分位，所以说话时也照记，不会被卡在错误的底噪上
        voiced = voiced and above > 5
        sure = voiced
        if playing:
            # 消完回声还剩这么响，而估计出的回声没这么响：只能是有人在说话
            gap = db - self.echo_db
            sure = voiced and self._person(gap) and above > 10
            voiced = voiced and gap > -18
        self.hot.append(voiced)
        self.proof.append(sure)
        if not self.on:
            self.past.append((clean, playing))
            if sum(self.proof) * HOP >= self.PROOF if playing else sum(self.hot) >= 3:
                self._begin(playing)
            return
        self.seg.append(clean)
        self.played += playing
        self.real += HOP * sure
        if voiced:
            self.talk += HOP
            if self.still >= self.peek_s:
                self.peeked, self.version = False, self.version + 1  # 又接着说了，刚才的预判作废
            self.still = 0.0
        else:
            self.still += HOP
        if self.still >= self.peek_s and not self.peeked:
            self.peeked = True
            self._put((self.version, self._audio()))
        if self.still >= self.end_s or len(self.seg) * HOP > self.longest or (self.still >= self.peek_s and self._urgent()):
            self._finish()

    def _person(self, gap):
        """自己正在说话时，剩余声音比回声估计高出 gap 分贝，能不能断定是别人在说话。"""
        good = self.aec.erle  # 回声消得越差，剩下的越可能是自己的声音，要求就越高
        return self.aec.trained * HOP > self.LEARN and good > 5 and gap > max(self.SURE_GAP, 13 - good)

    def _begin(self, playing):
        self.on, self.talk, self.still, self.peeked = True, 0.12, 0.0, False
        self.version += 1
        self.guess = None
        keep = list(self.past)[-int((self.PRE_PLAY if playing else self.PRE) / HOP) :]
        self.seg = [c for c, _ in keep]
        self.played = sum(p for _, p in keep)
        self.real = sum(self.proof) * HOP
        self.past.clear()
        self.proof.clear()
        self.t0 = self.clock() - len(self.seg) * HOP
        self.send("vad", on=True, play=bool(playing))

    def _audio(self):
        return np.concatenate(self.seg, 1)

    def _urgent(self):
        g = self.guess
        return bool(g and g[0] == self.version and len(g[1][0]) <= 8 and any(w in t for t in g[1] for w in URGENT))

    def _finish(self):
        self.on = False
        self.hot.clear()
        now = self.clock()
        play = self.played > 0.3 * len(self.seg)
        info = {"dur": round(len(self.seg) * HOP, 2), "talk": round(self.talk, 2), "real": round(self.real, 2), "play": play, "began": round(self.t0, 2), "ended": round(now - self.still, 2)}
        if self.talk < 0.18:
            self.send("vad", on=False)
            return
        if not self.peeked:
            self._put((self.version, self._audio()))
        self._put((self.version, info))

    def _put(self, job):
        self._work(*job) if self.sync else self.jobs.put(job)

    # ---- 识别线程 ----
    def _decode(self):
        while True:
            version, x = self.jobs.get()
            if isinstance(x, dict) or version == self.version or any(isinstance(j[1], dict) and j[0] == version for j in list(self.jobs.queue)):
                self._work(version, x)

    def _work(self, version, x):
        if isinstance(x, dict):
            return self._emit(version, x)
        try:
            mono, _ = align(x)
            if self.keep:
                self._save(mono)
            texts = self.asr.texts(loudness(mono), 5.0 if self.sync else 0.45)
            cut = int(self.PRE * RATE * 0.8)
            self.guess = (version, texts, level(mono[cut:] if len(mono) > 2 * cut else mono))
        except Exception as e:
            self.send("log", kind="asr_error", data={"why": str(e)[:200]})

    def tune(self, near=None, keep=None, **_):
        if near is not None:
            self.near_snr = float(near)
        if keep is not None:
            self.keep = keep

    def _save(self, mono):
        from .synth import write_wav

        d = Path(self.keep)
        d.mkdir(parents=True, exist_ok=True)
        write_wav(d / f"{time.strftime('%Y%m%d_%H%M%S')}_{self.version:05d}.wav", np.clip(mono * 32767, -32768, 32767).astype(np.int16))

    def _emit(self, version, info):
        g = self.guess
        self.send("vad", on=False)
        if not g or g[0] != version or not any(g[1]):
            return
        snr = g[2] - self.floor.db
        self.send("heard", texts=g[1], text=g[1][0], level=round(g[2], 1), snr=round(snr, 1), near=snr >= self.near_snr and (not info["play"] or self.real >= 0.2), ms=round((self.clock() - info["ended"]) * 1000), **info)


class RosIn:
    """原始采集为主；收不到时退回机器人自带的降噪音频（那一路需要先唤醒一次）。"""

    def __init__(self, feed, send):
        import rclpy
        from aimdk_msgs.msg import AudioCapture, ProcessedAudioOutput
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy

        rclpy.init(args=[])
        self.feed, self.send = feed, send
        self.q: queue.Queue = queue.Queue(maxsize=200)
        self.last = time.monotonic() + 9  # 刚启动时发现话题要几秒，先不报没有声音
        self.shape = None
        node = rclpy.create_node("x2shop_ears")
        node.create_subscription(AudioCapture, "/aima/hal/audio/capture", self._raw, QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE))
        node.create_subscription(ProcessedAudioOutput, "/agent/process_audio_output", self._clean, QoSProfile(depth=500, reliability=ReliabilityPolicy.BEST_EFFORT, durability=DurabilityPolicy.VOLATILE))
        threading.Thread(target=lambda: rclpy.spin(node), daemon=True).start()

    def _raw(self, m):
        self.last = time.monotonic()
        shape = (int(m.mic_channels), int(m.ref_channels))
        if shape != self.shape:
            self.shape = shape
            self.send("log", kind="mic", data={"mics": shape[0], "refs": shape[1], "rate": int(m.info.sample_rate), "bytes": len(m.data.data)})
        self._put((shape, bytes(m.data.data)))

    def _clean(self, m):
        if time.monotonic() - self.last > 3:
            self._put(((1, 0), bytes(m.audio_data)))

    def _put(self, item):
        try:
            self.q.put_nowait(item)
        except queue.Full:  # 处理不过来时丢最旧的，不能越积越慢
            try:
                self.q.get_nowait()
                self.q.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass

    def run(self, port):
        rest, shape, beat = b"", None, time.monotonic()
        while not port.closed.is_set():
            try:
                s, raw = self.q.get(timeout=0.5)
                if s != shape:
                    rest, shape = b"", s
                rest += raw
                size = BLOCK * 2 * sum(shape)
                while len(rest) >= size:
                    self.feed(*split(rest[:size], *shape))
                    rest = rest[size:]
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - beat > 2:
                beat = now
                yield now - self.last < 3


def _orders(port, ears):
    while not port.closed.is_set():
        m = port.inbox.get()
        if m.get("op") == "tune":
            ears.tune(**{k: v for k, v in m.items() if k != "op"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--in", dest="src", default="ros")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--end", type=float, default=0.6)
    ap.add_argument("--near", type=float, default=9.0)
    ap.add_argument("--vad", type=float, default=0.5)
    a = ap.parse_args()
    port, t0 = Port(), time.monotonic()
    ears = Ears(Asr(a.models, a.threads), Vad(Path(a.models) / "vad" / "silero_vad.onnx", a.vad), port.send, end_s=a.end, near_snr=a.near)
    port.send("ready", seconds=round(time.monotonic() - t0, 1))
    if a.src.startswith("wav:"):
        import wave

        with wave.open(a.src[4:], "rb") as w:
            n, raw = w.getnchannels(), w.readframes(w.getnframes())
        refs = 2 if n == 6 else 1 if n == 2 else 0
        size = BLOCK * 2 * n
        for i in range(0, len(raw) - size, size):
            ears.feed(*split(raw[i : i + size], n - refs, refs))
            time.sleep(HOP * 0.9)
        time.sleep(1.5)
        return
    src = RosIn(ears.feed, port.send)
    threading.Thread(target=_orders, args=(port, ears), daemon=True).start()
    for ok in src.run(port):
        port.send("beat", ok=ok, floor=round(ears.floor.db, 1), erle=round(ears.aec.erle, 1) if ears.aec else 0, blocks=ears.blocks, lag=src.q.qsize())


if __name__ == "__main__":
    main()
