"""仿真机体：按 SDK 的状态码模拟定位、导航、行人、电量和各种故障。

用虚拟时钟推进，几分钟就能跑完几十小时的服务；ROS 联测节点也复用这一份机体。
这是运动学模型，不代表真机的步态、避障和定位精度。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from . import base as B


class SimClock:
    """虚拟时钟。wall 给日志用，mono 给逻辑用。"""

    def __init__(self, wall=1_798_100_000.0):
        self.mono, self._wall0 = 1000.0, wall - 1000.0

    def __call__(self) -> float:
        return self.mono

    def wall(self) -> float:
        return self._wall0 + self.mono

    def advance(self, dt):
        self.mono += dt


@dataclass
class Walker:
    """一个行人：站着、走路或跟随机器人。坐标为地图系。"""

    x: float
    y: float
    mode: str = "stand"  # stand / walk / follow / leave
    to: tuple | None = None
    speed: float = 0.9
    until: float = 1e18
    yields: bool = True  # 听到“借过”会不会让开
    vx: float = 0.0
    vy: float = 0.0
    key: str = ""


@dataclass
class Faults:
    drop_request: float = 0.0  # 导航请求丢包率
    drop_response: float = 0.0  # 导航反馈丢包率
    nav_dead: bool = False  # 导航进程不响应
    lost: bool = False  # 定位丢失
    estop: bool = False
    fallen: bool = False
    remote: str = ""  # 遥控接管的输入源名
    hot: bool = False  # 关节过温（系统限高负载，不停机）
    stop_deaf: bool = False  # 停止请求无效（最坏情况）
    fake_finish: bool = False  # 没到就报完成
    mute: bool = False  # 语音播放失败
    stubborn: bool = False  # 被东西挡住后一直报“受阻”，不自己恢复也不报走不通


@dataclass
class Body:
    """机体与 PNC 行为。"""

    clock: SimClock
    x: float = 0.0
    y: float = 0.0
    yaw: float = 0.0
    battery: float = 95.0
    rng: random.Random = field(default_factory=lambda: random.Random(7))
    faults: Faults = field(default_factory=Faults)
    people: list = field(default_factory=list)
    obstacles: list = field(default_factory=list)  # (x, y, 半径)
    mode: str = "STAND_DEFAULT"
    slam: int = 3
    charging: bool = False
    has_rear: bool = True
    strict: bool = False  # 重定位要求估计位置大致正确
    planner: object = None  # 不带指引线时的全局规划：(起点, 终点) → 折线

    def __post_init__(self):
        self.task = None
        self.status = 0
        self.outbox: list = []  # 待发布的导航反馈 (task, status)
        self.speed = 0.0
        self.blocked_t = None
        self.walked = 0.0
        self.touched = False
        self.lied = 0  # 谎报过几次到达
        self.log: list = []

    # ---- 导航请求 ----
    def request(self, action: int, task: dict, lossy=True):
        f = self.faults
        if f.nav_dead or (lossy and self.rng.random() < f.drop_request):
            return
        self.log.append((round(self.clock(), 2), B.ACTION_NAME[action], task["task"]))
        same = self.task and self.task["task"] == task["task"]
        if action == B.START:
            if same and self.status not in (B.FAILED, B.FINISHED, 0):
                self._publish(self.status, force=True)
                return
            if self.slam != 3 or self.mode not in B.WALKABLE or f.estop or f.fallen:
                self.task = {**task, "line": []}
                self._set(B.FAILED)
                return
            line = [tuple(p) for p in task["line"]] or (self.planner and self.planner((self.x, self.y), (task["x"], task["y"]))) or [(self.x, self.y), (task["x"], task["y"])]
            self.task = {**task, "path": line, "i": 0, "free": not task["line"]}
            self.blocked_t = None
            self._set(B.RUNNING)
        elif not same:
            return
        elif action == B.STOP:
            if f.stop_deaf:
                return
            self.speed = 0.0
            self._set(self.rng.choice((B.UNKNOWN, B.FAILED)))
        elif action == B.PAUSE and self.status not in (B.FINISHED, B.FAILED, 0):
            if f.stop_deaf:
                return
            self.speed = 0.0
            self._set(B.PAUSED)
        elif action == B.RESUME and self.status == B.PAUSED:
            self.blocked_t = None
            self._set(B.RUNNING)
        elif action == B.QUERY:
            self._publish(self.status, force=True)

    def _set(self, status):
        if status != self.status:
            self.status = status
            self._publish(status)

    def _publish(self, status, force=False):
        if self.task and self.rng.random() >= self.faults.drop_response:
            self.outbox.append((self.task["task"], status))

    @property
    def busy(self) -> bool:
        return bool(self.task) and self.status not in (0, B.FAILED, B.FINISHED)

    # ---- 推进 ----
    def step(self, dt: float):
        f = self.faults
        drain = (48 if self.speed > 0.05 else 20) / 3600  # %/秒，按两小时连续行走折算
        self.battery = min(100.0, self.battery + 65 / 3600 * dt) if self.charging else max(0.0, self.battery - drain * dt)
        self._move_people(dt)
        if f.lost:
            self.slam = 0
        if f.fallen or f.estop:
            self.speed = 0.0
            if self.busy:
                self._set(B.FAILED)
            return
        if not self.busy or self.status == B.PAUSED or f.remote or self.slam != 3:
            self.speed = 0.0
            if self.busy and f.remote:
                self._set(B.FAILED)
            return
        self._walk(dt)

    def _walk(self, dt):
        t, now = self.task, self.clock()
        path, i = t["path"], t["i"]
        while i < len(path) and math.dist((self.x, self.y), path[i]) < 0.12:
            i += 1
        t["i"] = i
        if i >= len(path) or math.dist((self.x, self.y), (t["x"], t["y"])) < 0.12:
            turn = (t["yaw"] - self.yaw + math.pi) % (2 * math.pi) - math.pi
            self.speed = 0.0
            if abs(turn) > 0.1:
                self.yaw += math.copysign(min(abs(turn), 1.0 * dt), turn)
            else:
                self._set(B.FINISHED)
            return
        if self.faults.fake_finish and i > len(path) // 3:
            self.speed, self.lied = 0.0, self.lied + 1
            self._set(B.FINISHED)
            return
        tx, ty = path[i]
        aim = math.atan2(ty - self.y, tx - self.x)
        human, thing = self._ahead(aim)
        if human or thing:
            self.speed = 0.0
            if self.blocked_t is None:
                self.blocked_t = now
            waited = now - self.blocked_t
            gx = math.dist((self.x, self.y), (t["x"], t["y"]))
            if human:
                self._set(B.GOAL_WAIT if gx < 1.0 else 15)
            elif t["free"]:
                self._detour(thing)
            elif waited < 6 or self.faults.stubborn:
                self._set(12)
            elif waited < 12:
                self._set(21)
            else:
                self._set(B.PATH_BLOCK)
            return
        if self.blocked_t is not None:
            self.blocked_t = None
        self._set(B.RUNNING)
        turn = (aim - self.yaw + math.pi) % (2 * math.pi) - math.pi
        self.yaw += math.copysign(min(abs(turn), 1.2 * dt), turn)
        if abs(turn) > 0.9:
            self.speed = 0.0
            return
        self.speed = t["speed"]
        d = min(self.speed * dt, math.dist((self.x, self.y), (tx, ty)))
        self.x += math.cos(aim) * d
        self.y += math.sin(aim) * d
        self.walked += d

    def _ahead(self, aim, reach=0.75):
        def near(px, py, r):
            dx, dy = px - self.x, py - self.y
            fwd = dx * math.cos(aim) + dy * math.sin(aim)
            side = abs(-dx * math.sin(aim) + dy * math.cos(aim))
            return 0 < fwd < reach + r and side < 0.35 + r

        human = next((p for p in self.people if p.mode != "follow" and near(p.x, p.y, 0.2)), None)
        thing = next((o for o in self.obstacles if near(*o)), None)
        return human, thing

    def _detour(self, thing):
        """不带指引线时由全局规划绕开障碍。"""
        t = self.task
        ox, oy, r = thing
        side = 1 if self.rng.random() < 0.5 else -1
        aim = math.atan2(t["y"] - self.y, t["x"] - self.x)
        t["path"] = [(ox - math.sin(aim) * side * (r + 0.7), oy + math.cos(aim) * side * (r + 0.7)), (t["x"], t["y"])]
        t["i"] = 0

    def _move_people(self, dt):
        now = self.clock()
        for p in list(self.people):
            if now > p.until:
                self.people.remove(p)
                continue
            to = p.to
            if p.mode == "follow":
                to = (self.x - math.cos(self.yaw) * 1.1, self.y - math.sin(self.yaw) * 1.1)
                if math.dist((p.x, p.y), to) < 0.25:
                    to = None
            p.vx = p.vy = 0.0
            if to:
                d = math.dist((p.x, p.y), to)
                if d < 0.06:
                    p.to = None
                    if p.mode == "leave":
                        self.people.remove(p)
                    elif p.mode == "walk":
                        p.mode = "stand"
                else:
                    v = min(p.speed, d / dt)
                    p.vx, p.vy = (to[0] - p.x) / d * v, (to[1] - p.y) / d * v
                    p.x += p.vx * dt
                    p.y += p.vy * dt

    def heard_polite(self):
        """机器人说“借过”后，肯让的人往旁边挪。"""
        for p in self.people:
            if p.mode in ("stand", "walk") and p.yields and math.dist((p.x, p.y), (self.x, self.y)) < 1.6:
                a = self.yaw + math.pi / 2
                p.mode, p.to, p.speed = "walk", (p.x + 1.2 * math.cos(a), p.y + 1.2 * math.sin(a)), 0.8

    def seen_people(self, fov=1.05, reach=4.5) -> list[B.Person]:
        """前方视野内的人，机器人坐标系。"""
        out = []
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        for n, p in enumerate(self.people):
            dx, dy = p.x - self.x, p.y - self.y
            fx, fy = dx * c + dy * s, -dx * s + dy * c
            if math.hypot(fx, fy) < reach and abs(math.atan2(fy, fx)) < fov:
                out.append(B.Person(fx, fy, p.vx * c + p.vy * s, -p.vx * s + p.vy * c, p.key or str(n)))
        return out

    def follower(self) -> bool:
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        for p in self.people:
            dx, dy = p.x - self.x, p.y - self.y
            fx, fy = dx * c + dy * s, -dx * s + dy * c
            if -3.0 < fx < 0.3 and abs(fy) < 1.5:
                return True
        return False


class SimRobot(B.Robot):
    """给编排层用的仿真适配器。"""

    def __init__(self, body: Body, site=None):
        super().__init__(site)
        self.body = body
        self.drawing, self.stored = False, {}
        if self.site.get("map", {}).get("name"):
            self.stored[self.site["map"]["name"]] = (str(self.site["map"].get("id")), 0.0)
        self.gestures: list = []
        self.faces: list = []
        self.lights: list = []
        self.maps: list = []
        self._people_t = -1.0

    def nav(self, action, task):
        self.body.request(action, task)

    def gesture(self, name):
        self.gestures.append((self.body.clock(), name))
        self.maps.append({"type": "log", "kind": "gesture", "data": {"name": name, "ok": True, "code": 0}})

    def face(self, name):
        self.faces.append(name)

    def light(self, name):
        self.lights.append(name)

    def relocalize(self, pose=None):
        """给的估计位置离真实位置太远时定位不上，和真机一样。"""
        b = self.body
        g = pose or (0.0, 0.0, 0.0)
        if not b.faults.lost and (not b.strict or math.hypot(b.x - g[0], b.y - g[1]) < 2.0):
            b.slam = 3

    def mapping(self, on, name=""):
        """仿真里地图形状不变，只走流程：建图 → 按名字保存 → 过一会儿才查得到。"""
        b = self.body
        if on:
            b.slam, self.drawing = 2, True
        elif self.drawing:
            b.slam, self.drawing = 0, False
            self.stored[name] = (str(9000 + len(self.stored)), b.clock() + 4)

    def fetch_map(self, name):
        got = self.stored.get(name)
        ok = bool(got and self.body.clock() >= got[1])
        grid = {k: self.site.get("map", {}).get(k, d) for k, d in (("res", 20.0), ("u0", 60.0), ("v0", 120.0), ("w", 320), ("h", 240))}
        self.maps.append({"type": "map", "name": name, "ok": ok, "png": b"", "map": {"id": got[0], "name": name, "walls": 0, "from": "file", **grid} if ok else None})

    def drive(self, ahead, turn):
        """代替遥控器推着机器人走一小步，练习标点用。"""
        b = self.body
        b.yaw = math.atan2(math.sin(b.yaw + turn), math.cos(b.yaw + turn))
        b.x, b.y = b.x + ahead * math.cos(b.yaw), b.y + ahead * math.sin(b.yaw)

    def stand(self):
        if not self.body.faults.fallen:
            self.body.mode = "STAND_DEFAULT"

    def poll(self):
        b, s, now = self.body, self.state, self.body.clock()
        f = b.faults
        s.battery, s.charging, s.mode = round(b.battery), b.charging, "DAMPING_DEFAULT" if f.estop else b.mode
        s.source, s.body = f.remote or ("pnc" if b.speed > 0 else ""), 6 if f.fallen else 1
        s.slam, s.task_state, s.speed = b.slam, 5 if b.busy else 0, b.speed
        s.map_id, s.map_name = (str(self.site.get("map", {}).get("id", "")), self.site.get("map", {}).get("name", "")) if b.slam == 3 else ("", "")
        if b.slam == 3:
            s.pose = B.Pose(b.x, b.y, b.yaw, now)
        if f.fallen:
            s.health = B.Health("stop", "机器人摔倒", ("52",))
        elif f.estop:
            s.health = B.Health("stop", "急停按下", ("17",))
        elif f.hot:
            s.health = B.Health("hot", "腿部关节过热", ("131",))
        else:
            s.health = B.Health()
        events = [{"type": "nav", "task": t, "status": st} for t, st in b.outbox] + self.maps
        self.maps = []
        if b.touched:
            b.touched = False
            events.append({"type": "touch"})
        b.outbox.clear()
        if now - self._people_t >= 0.2:
            self._people_t = now
            s.people, s.people_t = b.seen_people(), now
            if b.has_rear:
                s.follower, s.follower_t = b.follower(), now
        return events


class SimVoice:
    """仿真语音：按字数估时长，说完发事件。"""

    RATE = 4.6  # 字/秒

    def __init__(self, body: Body):
        self.body, self.clock = body, body.clock
        self.queue: list = []
        self.said: list = []
        self.current = None
        self.events: list = []

    @property
    def speaking(self) -> bool:
        return self.current is not None or bool(self.queue)

    @property
    def text(self) -> str:
        return self.current[0] if self.current else ""

    def say(self, text, token=None, cut=False, prio=5):
        if cut:
            self.hush()
        self.queue.append((text, token))

    def close(self): ...

    def hush(self):
        for _, token in ([self.current[:2]] if self.current else []) + self.queue:
            self.events.append({"type": "spoken", "token": token, "ok": False, "cut": True})
        self.current, self.queue = None, []

    def poll(self):
        now = self.clock()
        if self.current and now >= self.current[2]:
            self.events.append({"type": "spoken", "token": self.current[1], "ok": not self.body.faults.mute})
            self.current = None
        if not self.current and self.queue:
            text, token = self.queue.pop(0)
            self.current = (text, token, now + (0.4 if self.body.faults.mute else 0.5 + len(text) / self.RATE))
            if not self.body.faults.mute:
                self.said.append((round(now, 1), text))
                if "借过" in text or "让一" in text:
                    self.body.heard_polite()
        out, self.events = self.events, []
        return out
