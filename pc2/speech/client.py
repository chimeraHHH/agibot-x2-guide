"""主进程一侧的语音：看护两个子进程，对编排层提供 say / hush / poll。

本地合成不可用时自动改用机器人自带的 PlayTts，不会变成哑巴。
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import deque
from pathlib import Path

from .pipe import Child


class Speech:
    def __init__(self, home, site, robot=None, clock=time.monotonic, src="ros", out="ros", ears=True, voice=True):
        home, cfg = Path(home), site.get("speech", {})
        models, py = home / "models", [sys.executable, "-m"]
        root = str(Path(__file__).resolve().parents[2])
        env = {"PYTHONPATH": os.pathsep.join(filter(None, [root, os.environ.get("PYTHONPATH")])), "OMP_NUM_THREADS": str(cfg.get("threads", 3)), "PYTHONUNBUFFERED": "1"}
        (home / "logs").mkdir(parents=True, exist_ok=True)
        self.robot, self.clock, self.cfg = robot, clock, cfg
        self.events: deque = deque()
        log = lambda kind, **d: self.events.append({"type": "log", "kind": kind, "data": d})
        self.read_as = dict(site.get("say", {}))
        names = json.dumps(self.read_as, ensure_ascii=False)
        t = [str(cfg.get("threads", 3))]
        # 启动错开：官方要求站立时每秒新起的 ROS 节点不超过 2 个
        self.voice = Child("voice", py + ["pc2.speech.voice", "--models", str(models), "--store", str(home / "voice"), "--out", out, "--speed", str(cfg.get("speed", 1.08)), "--names", names, "--threads", *t], clock, log, env, 0.5, err=home / "logs/voice.log") if voice else None
        self.ears = Child("ears", py + ["pc2.speech.ears", "--models", str(models), "--in", src, "--threads", *t, "--end", str(cfg.get("end_s", 0.6)), "--near", str(cfg.get("near_snr", 9.0))], clock, log, env, 3.0, err=home / "logs/ears.log") if ears else None
        self.pending: list = []  # [token, text, 截止时间]
        self.text_now = ""
        self.backup = deque()
        self.backup_end = None
        self.broken = 0
        self.mic_ok = None
        self.info: dict = {}
        self.warm_texts: list = []
        self.tuned: dict = {}

    # ---- 编排层接口 ----
    @property
    def speaking(self) -> bool:
        return bool(self.pending or self.backup or self.backup_end)

    @property
    def text(self) -> str:
        return self.text_now

    def say(self, text, token=None, cut=False, prio=5):
        if cut:
            self.hush()
        if self.voice and self.voice.ready and self.broken < 3 and self.voice.send(op="say", token=token, text=text):
            self.pending.append([token, text, self.clock() + 12 + 0.6 * len(text)])
            if len(self.pending) == 1:
                self.text_now = text
        else:
            self.backup.append((token, text))

    def hush(self):
        if self.pending and self.voice:
            self.voice.send(op="hush")
            for token, *_ in self.pending:
                self.events.append({"type": "spoken", "token": token, "ok": False, "cut": True})
            self.pending.clear()
        for token, _ in self.backup:
            self.events.append({"type": "spoken", "token": token, "ok": False, "cut": True})
        self.backup.clear()
        if self.backup_end:
            self.events.append({"type": "spoken", "token": self.backup_end[0], "ok": False, "cut": True})
            self.backup_end = None
        self.text_now = ""

    def duck(self, on: bool):
        if self.voice and self.pending:
            self.voice.send(op="duck", on=on)

    def names(self, table):
        """专有名词的读法，资料更新后重新下发。"""
        self.read_as = dict(table)
        if self.voice and self.voice.ready:
            self.voice.send(op="names", names=self.read_as)

    def warm(self, texts):
        self.warm_texts = list(texts)
        if self.voice and self.voice.ready:
            self.voice.send(op="warm", texts=self.warm_texts)

    def tune(self, near=None, keep=None):
        """现场调收音门槛；keep 给目录时把听力测试的声音存下来，给空字符串停止保存。"""
        if near is not None:
            self.tuned["near"] = float(near)
        if keep is not None:
            self.tuned["keep"] = str(keep)
        if self.ears:
            self.ears.send(op="tune", **self.tuned)

    def poll(self) -> list[dict]:
        now = self.clock()
        if self.voice:
            for ev in self.voice.poll():
                self._from_voice(ev)
        if self.ears:
            for ev in self.ears.poll():
                self._from_ears(ev)
        for p in [p for p in self.pending if now > p[2]]:  # 子进程没有回音，按失败处理
            self.pending.remove(p)
            self.broken += 1
            self.events.append({"type": "spoken", "token": p[0], "ok": False})
        self._backup(now)
        out = list(self.events)
        self.events.clear()
        return out

    def close(self):
        for c in (self.ears, self.voice):
            if c:
                c.stop()

    # ---- 内部 ----
    def _from_voice(self, ev):
        kind = ev["type"]
        if kind == "spoken":
            p = next((p for p in self.pending if p[0] == ev["token"]), None)
            if p:
                self.pending.remove(p)
                self.broken = 0 if ev["ok"] else self.broken + (not ev.get("cut"))
                self.events.append(ev)
            if not self.pending:
                self.text_now = ""
        elif kind == "begin":
            self.text_now = ev["text"]
            self.events.append({"type": "begin", "token": ev["token"], "wait": ev.get("wait")})
        elif kind == "ready":
            self.broken = 0
            if self.read_as:
                self.voice.send(op="names", names=self.read_as)
            if self.warm_texts:
                self.voice.send(op="warm", texts=self.warm_texts)
        elif kind == "down":
            for token, *_ in self.pending:
                self.events.append({"type": "spoken", "token": token, "ok": False})
            self.pending.clear()
            self.text_now = ""
        elif kind == "beat":
            self.info["voice"] = {k: v for k, v in ev.items() if k != "type"}
        elif kind == "log":
            if ev["kind"] == "voice_silent":
                self.broken = 3  # 推流没有声音，改用机器人自带播报
            self.events.append(ev)

    def _from_ears(self, ev):
        kind = ev["type"]
        if kind == "vad":
            self.duck(ev["on"])  # 听到有人插话，先把自己的声音压低
            self.events.append(ev)
        elif kind == "beat":
            self.info["ears"] = {k: v for k, v in ev.items() if k != "type"}
            if ev["ok"] != self.mic_ok:
                self.mic_ok = ev["ok"]
                self.events.append({"type": "mic", "ok": ev["ok"]})
        elif kind == "ready":
            if self.tuned:  # 子进程重启后要重新告诉它
                self.ears.send(op="tune", **self.tuned)
        elif kind == "down":
            self.mic_ok = None
        elif kind in ("heard", "log"):
            self.events.append(ev)

    def _backup(self, now):
        if self.backup_end and now >= self.backup_end[1]:
            self.events.append({"type": "spoken", "token": self.backup_end[0], "ok": self.backup_end[2]})
            self.backup_end = None
            if not self.pending:
                self.text_now = ""
        if self.backup and not self.backup_end:
            token, text = self.backup.popleft()
            tts = getattr(self.robot, "tts", None)
            if tts:
                tts(text)
                self.text_now = text
                self.events.append({"type": "begin", "token": token, "wait": 0.0})
            self.backup_end = (token, now + (0.8 + len(text) / 4.4 if tts else 0.2), bool(tts))
