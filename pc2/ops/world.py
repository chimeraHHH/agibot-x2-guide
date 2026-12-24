"""仿真世界：真实的编排、对话和账本 + 仿真机体 + 虚拟时钟。

供 `./x2 sim`、自动化测试、长稳压测和对照测试共用。
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from .. import kb as kbmod
from ..flow.service import Service
from ..ledger import Ledger
from ..robot.sim import Body, SimClock, SimRobot, SimVoice, Walker

DEMO = Path(__file__).resolve().parents[1] / "demo"
STEP = 0.1


class World:
    def __init__(self, seed=1, path=":memory:", site=None, store=None, clock=None, show=None, **service):
        self.site = site or json.loads((DEMO / "site.json").read_text(encoding="utf8"))
        if service:
            self.site["service"] = {**self.site.get("service", {}), **service}
        self.kb = kbmod.load(store or DEMO / "store", self.site)
        self.rng = random.Random(seed)
        self.clock = clock or SimClock()
        home = next(p for p in self.site["points"].values() if p.get("kind") == "home")
        self.body = Body(self.clock, home.get("x", 0.0), home.get("y", 0.0), home.get("yaw", 0.0), rng=random.Random(seed + 1))
        self.robot, self.voice = SimRobot(self.body, self.site), SimVoice(self.body)
        self.path, self.show, self.powered = path, show, 1
        self.led = Ledger(path, wall=self.clock.wall, rng=random.Random(seed + 2))
        self.sv = self._service()

    def _service(self):
        return Service(self.site, self.kb, self.led, self.robot, self.voice, self.clock, rng=random.Random(self.rng.random()), version="sim", power=str(self.powered))

    # ---- 推进 ----
    def run(self, seconds, until=None):
        end = self.clock() + seconds
        while self.clock() < end - 1e-9:
            said, mode = len(self.voice.said), self.sv.mode
            self.clock.advance(STEP)
            self.body.step(STEP)
            self.sv.step()
            if self.show:
                for t, text in self.voice.said[said:]:
                    self.show("机", text, t)
                if self.sv.mode != mode:
                    self.show("态", f"{mode} → {self.sv.mode}", self.clock())
            if until and until():
                return True
        return bool(until and until())

    def hush(self, most=30):
        """等机器人把话说完。"""
        self.run(most, until=lambda: not self.voice.speaking)

    def tell(self, text, wait=0.4, cut=False):
        """顾客说一句话；默认等机器人说完再说。返回机器人的回答。"""
        if not cut:
            self.hush()
            self.run(wait)
        last = self.led.event("tell", text=text)
        if self.show:
            self.show("客", text, self.clock())
        self.sv.hear(text, near=True)
        self.run(0.2)
        return " ".join(e["text"] for e in self.led.events(("said",), after=last))

    # ---- 人 ----
    def front(self, distance=1.3, side=0.0):
        """机器人正前方某处的地图坐标。"""
        b = self.body
        c, s = math.cos(b.yaw), math.sin(b.yaw)
        return b.x + distance * c - side * s, b.y + distance * s + side * c

    def walk_in(self, start=2.8, stop=1.2, **kw):
        """一位顾客从前方走近。"""
        p = Walker(*self.front(start), "walk", to=self.front(stop), **kw)
        self.body.people.append(p)
        return p

    def leave(self, p, distance=5.0):
        p.mode, p.to = "leave", (p.x + distance * math.cos(self.body.yaw), p.y + distance * math.sin(self.body.yaw))

    # ---- 断电重启 ----
    def power_cut(self, seconds=30.0, whole=True):
        """不做任何收尾，直接换一个进程。whole=False：只是程序没了，机体照旧把上一个任务走下去。"""
        self.led.db.close()
        b = self.body
        if whole:
            self.clock.advance(seconds)
            self.powered += 1
            b.task, b.status, b.speed = None, 0, 0.0
        else:
            for _ in range(round(seconds / STEP)):
                self.clock.advance(STEP)
                b.step(STEP)
        b.outbox.clear()
        self.robot, self.voice = SimRobot(b, self.site), SimVoice(b)
        self.led = Ledger(self.path, wall=self.clock.wall, rng=random.Random(9))
        self.sv = self._service()

    # ---- 查询 ----
    def events(self, *kinds):
        return self.led.events(kinds or None)

    def last(self, kind):
        got = self.led.events((kind,), limit=1)
        return got[0] if got else None

    @property
    def said(self):
        return [t for _, t in self.voice.said]
