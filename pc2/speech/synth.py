"""离线语音合成：真人录音语音包 → 磁盘缓存 → 本地模型。都是 16k 单声道 int16。"""

from __future__ import annotations

import hashlib
import threading
import wave
from pathlib import Path

import numpy as np

from .read import reading, sentences

RATE = 16000


def read_wav(path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path} 不是 16 位录音")
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, w.getnchannels()).mean(1)
        sr = w.getframerate()
    if sr != RATE:
        a = np.interp(np.arange(0, len(a), sr / RATE), np.arange(len(a)), a)
    return a.astype(np.int16)


def write_wav(path, pcm):
    tmp = Path(str(path) + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.asarray(pcm, np.int16).tobytes())
    tmp.replace(path)


def level(x: np.ndarray, target=0.11) -> np.ndarray:
    """统一响度，录音和合成音听起来一样大。x 为浮点。"""
    loud = np.abs(x) > 0.02 * (np.abs(x).max() + 1e-9)
    rms = float(np.sqrt(np.mean(x[loud] ** 2))) if loud.any() else 0
    if rms < 1e-5:
        return np.zeros(len(x), np.int16)
    y = x * (target / rms)
    over = np.abs(y) > 0.7
    y[over] = np.sign(y[over]) * (0.7 + 0.28 * np.tanh((np.abs(y[over]) - 0.7) / 0.28))
    return (y * 32767).astype(np.int16)


class Synth:
    def __init__(self, models, store, speed=1.08, threads=3, names=None):
        self.models, self.store = Path(models), Path(store)
        self.cache = self.store / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.speed, self.threads, self.names = speed, threads, names or {}
        self.lock = threading.Lock()
        self.engine = None
        self.pack = self._pack()
        self.made = self.hit = 0

    def load(self):
        import sherpa_onnx as so

        d = self.models / "matcha"
        need = ["model-steps-3.onnx", "vocos-16khz-univ.onnx", "lexicon.txt", "tokens.txt"]
        lack = [n for n in need if not (d / n).exists()]
        if lack:
            raise FileNotFoundError(f"缺少合成模型文件：{'、'.join(lack)}")
        m = so.OfflineTtsMatchaModelConfig(acoustic_model=str(d / need[0]), vocoder=str(d / need[1]), lexicon=str(d / need[2]), tokens=str(d / need[3]), data_dir=str(d / "espeak-ng-data"))
        self.engine = so.OfflineTts(so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(matcha=m, num_threads=self.threads), max_num_sentences=1))
        self._make("您好。")  # 预热

    def _pack(self) -> dict:
        """voice/pack/index.tsv：一行一句，“原文<Tab>文件名”。武汉话等真人录音放这里。"""
        out, f = {}, self.store / "pack" / "index.tsv"
        if f.exists():
            for line in f.read_text(encoding="utf-8-sig").splitlines():
                text, _, name = line.partition("\t")
                p = f.parent / name.strip()
                if name.strip() and p.exists():
                    out[self._key(text)] = p
        return out

    @staticmethod
    def _key(text):
        return "".join(c for c in text if c.isalnum())

    def path(self, sentence) -> Path:
        say = reading(sentence, self.names)
        return self.cache / (hashlib.sha1(f"matcha|{self.speed}|{say}".encode()).hexdigest()[:20] + ".wav")

    def ready(self, sentence) -> bool:
        return self._key(sentence) in self.pack or self.path(sentence).exists()

    def get(self, sentence) -> np.ndarray:
        rec = self.pack.get(self._key(sentence))
        if rec:
            return level(read_wav(rec).astype(np.float32) / 32768)
        p = self.path(sentence)
        if p.exists():
            self.hit += 1
            return read_wav(p)
        pcm = self._make(reading(sentence, self.names))
        write_wav(p, pcm)
        return pcm

    def _make(self, say) -> np.ndarray:
        if not self.engine:
            raise RuntimeError("合成模型没有加载")
        with self.lock:
            a = self.engine.generate(say, sid=0, speed=self.speed)
        self.made += 1
        x = np.asarray(a.samples, np.float32)
        if a.sample_rate != RATE:
            x = np.interp(np.arange(0, len(x), a.sample_rate / RATE), np.arange(len(x)), x).astype(np.float32)
        on = np.nonzero(np.abs(x) > 0.01)[0]
        if len(on):  # 去掉首尾静音，停顿由播放端统一加
            x = x[max(0, on[0] - 400) : on[-1] + 800]
        return level(x)

    def parts(self, text) -> list[str]:
        """首句没有缓存时切短一点，让第一声更快出来。"""
        out = sentences(text)
        if out and len(out[0]) > 22 and not self.ready(out[0]):
            out[:1] = sentences(out[0], 20)
        return out
