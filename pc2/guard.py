"""Operator-supervised, single-leg PNC transfer. No simulated clock or position."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass

from guide.facts import current, require, text_fields

from .site import LABELS, read


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def load_routes(path, site):
    require(site.get("approved") is True, "仅允许已核准门店")
    v = read(path)
    try:
        require(
            set(v) == {"site", "reviewer", "surveyed", "valid_until", "map_id", "poses", "legs"}
            and v["site"] == site["title"]
            and v["surveyed"] is True
            and current(v),
            "缺少实测路线审核",
        )
        text_fields(v, "site reviewer")
        require(type(v["map_id"]) is int and 0 < v["map_id"] < 2**64, "地图编号无效")
        poses = v["poses"]
        require(
            isinstance(poses, dict) and {"S0", "S1"} <= poses.keys() <= set(LABELS),
            "至少需要 S0 与 S1",
        )
        for row in poses.values():
            require(
                isinstance(row, dict)
                and set(row) == {"x_m", "y_m", "yaw_rad"}
                and all(number(r) for r in row.values())
                and abs(row["yaw_rad"]) <= math.pi,
                "必须使用地图米制位置和弧度朝向",
            )
        require(isinstance(v["legs"], list) and v["legs"], "缺少核准路段")
        for a, b in v["legs"]:
            require(
                [a, b] in (["S0", "S1"], ["S1", "S0"], ["S1", "S2"], ["S2", "S1"])
                and a in poses
                and b in poses,
                "只支持单段定向行程",
            )
            require(0.9 <= math.dist(xy(poses[a]), xy(poses[b])) <= 15.0, "路段长度超出演示限制")
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("路线资料格式不正确") from exc
    return v


def xy(row):
    return row["x_m"], row["y_m"]


def offset(p, a, b):
    vx, vy = b[0] - a[0], b[1] - a[1]
    u = min(1, max(0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / (vx * vx + vy * vy)))
    return math.dist(p, (a[0] + u * vx, a[1] + u * vy))


@dataclass
class Job:
    uid: int
    start: str
    goal: str
    since: float
    status: str = "starting"
    changed: float = 0
    reason: str = ""
    warned: bool = False
    sent_stop: float = 0.0


class Guard:
    """All methods run on the ROS spin thread. Failure is latched until process restart."""

    def __init__(self, routes, send, ready, clock=time.monotonic):
        self.cfg = routes
        self.send = send
        self.ready = ready
        self.clock = clock
        self.master = None
        self.seen = {}
        self.poses = deque(maxlen=15)
        self.job = None
        self.latched = False
        self.last_id = 0

    def monitor(self, key, good):
        self.seen[key] = self.clock() if good else -math.inf
        if not good and self.job:
            self.stop(key + " 状态异常", fault=True)

    def position(self, x, y, yaw, valid):
        valid = valid and all(map(number, (x, y, yaw)))
        self.monitor("pose", valid)
        if not valid:
            self.poses.clear()
            return
        now = self.clock()
        if self.poses and now - self.poses[-1][0] > 0.35:
            self.poses.clear()
        self.poses.append((now, (x, y), yaw))
        if self.job:
            a, b = [xy(self.cfg["poses"][k]) for k in (self.job.start, self.job.goal)]
            if offset((x, y), a, b) > 0.45:
                self.stop("偏离核准直线走廊", fault=True)

    def at_rest(self, since=0.0):
        if not self.poses or self.clock() - self.poses[-1][0] > 0.35:
            return False
        end, p, yaw = self.poses[-1]
        few = [row for row in self.poses if row[0] >= max(end - 0.85, since)]
        return (
            len(few) >= 5
            and end - few[0][0] >= 0.55
            and all(
                math.dist(q, p) <= 0.025 and abs(math.remainder(a - yaw, 2 * math.pi)) <= 0.045
                for _, q, a in few
            )
        )

    def ok(self):
        return (
            not self.latched
            and current(self.cfg)
            and self.ready()
            and all(
                self.clock() - self.seen.get(k, -math.inf) <= age
                for k, age in (
                    ("map", 2.5),
                    ("power", 3),
                    ("alerts", 0.6),
                    ("diagnostics", 0.6),
                    ("pose", 0.45),
                )
            )
        )

    def origin(self, goal):
        if self.job or self.master != 0 or not self.ok() or not self.at_rest():
            return None
        starts = [
            a
            for a, b in self.cfg["legs"]
            if b == goal and math.dist(self.poses[-1][1], xy(self.cfg["poses"][a])) <= 0.30
        ]
        return starts[0] if len(starts) == 1 else None

    def start(self, goal):
        a = self.origin(goal)
        require(a, "路线、位置、停稳、遥测或 PNC 接口未通过核对")
        self.last_id = max(self.last_id + 1, time.time_ns() // 1_000_000)
        self.job = Job(self.last_id, a, goal, self.clock(), changed=self.clock())
        self.send(1, self.job)

    def pause(self):
        require(self.job and self.job.status == "running", "当前不能暂停")
        self.job.status = "pausing"
        self.job.changed = self.clock()
        self.send(3, self.job)

    def resume(self):
        require(
            self.job
            and self.job.status == "paused"
            and self.ok()
            and self.at_rest(self.job.changed),
            "请核实暂停反馈、停稳和状态",
        )
        self.job.status = "starting"
        self.job.changed = self.clock()
        self.send(4, self.job)

    def stop(self, reason="人工取消", *, fault=False):
        if fault:
            self.latched = True
        j = self.job
        if not j or j.status == "stopping":
            return
        j.status = "stopping"
        j.reason = reason
        j.changed = self.clock()
        j.sent_stop = j.changed
        self.send(2, j)

    def feedback(self, uid, map_id, state):
        j = self.job
        if not j or j.uid != uid or j.status == "stopping":
            return
        if self.cfg["map_id"] != map_id:
            self.stop("回执地图不一致", fault=True)
            return
        transitions = {
            (1, "starting"): "running",
            (3, "running"): "paused",
            (3, "pausing"): "paused",
            (4, "running"): "settling",
        }
        next_state = transitions.get((state, j.status))
        if next_state:
            j.status = next_state
            j.changed = self.clock()
        elif (state, j.status) not in {(1, "running"), (3, "paused"), (4, "settling")}:
            self.stop("任务失败或回执顺序异常", fault=True)

    def tick(self):
        j = self.job
        if not j:
            return None
        if not self.ok() or self.clock() - j.since > 120:
            self.stop("任务超时或监测中断", fault=True)
        age = self.clock() - j.changed
        if j.status in ("starting", "pausing") and age > 3:
            self.stop("未收到及时回执", fault=True)
        if j.status == "settling":
            if self.at_rest(j.changed) and self.master == 0 and self.seen.get("map", 0) > j.changed:
                if math.dist(self.poses[-1][1], xy(self.cfg["poses"][j.goal])) <= 0.35:
                    self.job = None
                    return ("arrived", j.goal)
                self.stop("终点超差", fault=True)
            elif age > 5:
                self.stop("未核实终点停稳", fault=True)
        if j.status == "stopping":
            if self.master == 0 and self.seen.get("map", 0) > j.changed and self.at_rest(j.changed):
                self.job = None
                return ("halted", j.reason)
            # STOP is idempotent by task ID. Never re-issue START on a timeout.
            if self.clock() - j.sent_stop >= 0.5 and self.clock() - j.changed <= 3:
                self.send(2, j)
                j.sent_stop = self.clock()
            if self.clock() - j.changed > 3 and not j.warned:
                self.latched = True
                j.warned = True
                return ("uncertain", "停稳未确认，请现场接管")
        return None
