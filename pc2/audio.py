"""In-memory speech segmentation. Workers see PCM bytes, never operator commands."""

import os
import subprocess
import sys
import time

from guide.facts import require

from .site import ROOT

PYTHON = ROOT / ".local" / "x2-asr" / "bin" / "python"
MAX = 16 * 32000


class Segments:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self):
        self.stream = None
        self.last = None
        self.buf = bytearray()

    def feed(self, stream, state, data):
        now = self.clock()
        if state == 1:
            self.reset()
            self.stream = stream
        if (
            stream != self.stream
            or state not in (1, 2, 3)
            or (self.last is not None and now - self.last > 0.8)
            or len(data) % 2
            or len(data) + len(self.buf) > MAX
        ):
            self.reset()
            return None
        self.last = now
        self.buf.extend(data)
        if state == 3:
            pcm = bytes(self.buf)
            self.reset()
            return pcm if len(pcm) >= 6400 else None


def ready():
    try:
        probe = subprocess.run(
            [
                str(PYTHON),
                "-c",
                'from faster_whisper import WhisperModel; WhisperModel("base",device="cpu",compute_type="int8",local_files_only=True)',
            ],
            cwd=ROOT,
            env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONPATH": ""},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=35,
            check=False,
        )
        return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def recognize(pcm):
    p = subprocess.run(
        [str(PYTHON), "-m", "pc2.audio"],
        cwd=ROOT,
        env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""},
        input=pcm,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=25,
    )
    require(p.returncode == 0, "转写失败，请检查离线模型和依赖")
    return p.stdout.decode().strip()


def transcribe(pcm):
    import numpy as np
    from faster_whisper import WhisperModel

    require(len(pcm) <= MAX and len(pcm) % 2 == 0, "PCM 长度不正确")
    samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    if not samples.size or np.max(np.abs(samples)) < 0.005:
        return ""
    model = WhisperModel(
        "base", device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
    )
    parts, _ = model.transcribe(
        samples,
        language="zh",
        initial_prompt="以下为简体中文女装门店对话。附近、营业、面试、试穿、尺码、颜色、品牌、店员、收银台。",
        beam_size=3,
    )
    return "".join(s.text for s in parts if s.no_speech_prob < 0.8).strip()


if __name__ == "__main__":
    print(transcribe(sys.stdin.buffer.read(MAX + 1)))
