"""从机器人自带感知里取出行人位置和速度。

语义点云给出“这是人”，动态障碍物给出速度；两路任缺一路都能工作。
只用位置，不看脸、不存图。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .base import Person, Pose

PERSON_RGB = {0x30AC77, 0x77AC30}  # 文档给的是 BGR[119,172,48]，两种字节序都认


def pedestrian_points(msg, reach=5.0):
    """PointCloud2 → 行人点的 (x, y) 数组，机器人坐标系。"""
    import numpy as np

    off = {f.name: f.offset for f in msg.fields}
    if not {"x", "y", "rgb"} <= set(off) or not msg.width:
        return None
    raw = np.frombuffer(bytes(msg.data), np.uint8)
    n = min(msg.width * msg.height, len(raw) // msg.point_step)
    raw = raw[: n * msg.point_step].reshape(n, msg.point_step)
    rgb = raw[:, off["rgb"] : off["rgb"] + 4].copy().view(np.uint32).ravel() & 0xFFFFFF
    pick = np.isin(rgb, list(PERSON_RGB))
    if not pick.any():
        return np.zeros((0, 2), np.float32)
    part = raw[pick]
    xy = np.stack([part[:, off[k] : off[k] + 4].copy().view(np.float32).ravel() for k in ("x", "y")], 1)
    return xy[np.isfinite(xy).all(1) & (np.hypot(xy[:, 0], xy[:, 1]) < reach)]


def clusters(xy, cell=0.25, least=6):
    """相邻格子连成一片算一个人，返回中心点。"""
    import numpy as np

    if xy is None or len(xy) < least:
        return []
    keys = np.floor(xy / cell).astype(int)
    grid: dict = {}
    for k, p in zip(map(tuple, keys), xy):
        grid.setdefault(k, []).append(p)
    out, seen = [], set()
    for k in grid:
        if k in seen:
            continue
        stack, pts = [k], []
        seen.add(k)
        while stack:
            a, b = stack.pop()
            pts += grid[(a, b)]
            for n in ((a + i, b + j) for i in (-1, 0, 1) for j in (-1, 0, 1)):
                if n in grid and n not in seen:
                    seen.add(n)
                    stack.append(n)
        if len(pts) >= least:
            out.append(tuple(float(v) for v in np.median(np.array(pts), 0)))
    return out


def moving_obstacles(msg):
    """MarkerArray → [(x, y, vx, vy)]，地图坐标系。每帧自带全部障碍物。"""
    centre, speed = {}, {}
    for m in msg.markers:
        if m.action != 0:
            continue
        if m.ns == "cylinder":
            centre[m.id] = (m.pose.position.x, m.pose.position.y)
        elif m.ns == "arrow":
            q = m.pose.orientation
            yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
            speed[m.id] = (m.scale.x * math.cos(yaw), m.scale.x * math.sin(yaw))
    if centre and not set(centre) & set(speed) and len(centre) == len(speed):
        speed = dict(zip(centre, speed.values()))  # 编号不通用时按顺序配对
    return [(*p, *speed.get(k, (0.0, 0.0))) for k, p in centre.items()]


@dataclass
class Track:
    key: str
    x: float
    y: float
    t: float
    vx: float = 0.0
    vy: float = 0.0
    hits: int = 1


class Tracker:
    """最近邻跟踪，给每个人一个稳定编号，并平滑速度。地图坐标系。"""

    def __init__(self, gate=0.7, keep=1.2):
        self.gate, self.keep = gate, keep
        self.tracks: list[Track] = []
        self._n = 0

    def update(self, points, t):
        """points: [(x, y)] 或 [(x, y, vx, vy)]。"""
        free = list(points)
        for tr in sorted(self.tracks, key=lambda k: -k.hits):
            dt = max(1e-3, t - tr.t)
            px, py = tr.x + tr.vx * dt, tr.y + tr.vy * dt
            best = min(free, key=lambda p: math.hypot(p[0] - px, p[1] - py), default=None)
            if best is None or math.hypot(best[0] - px, best[1] - py) > self.gate:
                continue
            free.remove(best)
            if len(best) >= 4:
                vx, vy = best[2], best[3]
            else:
                vx, vy = (best[0] - tr.x) / dt, (best[1] - tr.y) / dt
            a = min(1.0, dt / 0.5)
            tr.vx += a * (vx - tr.vx)
            tr.vy += a * (vy - tr.vy)
            tr.x, tr.y, tr.t, tr.hits = best[0], best[1], t, tr.hits + 1
        for p in free:
            self._n += 1
            v = p[2:4] if len(p) >= 4 else (0.0, 0.0)
            self.tracks.append(Track(f"p{self._n}", p[0], p[1], t, *v))
        self.tracks = [k for k in self.tracks if t - k.t < self.keep]
        return self.tracks

    def people(self, pose: Pose, t, reach=5.0, least=2) -> list[Person]:
        c, s = math.cos(pose.yaw), math.sin(pose.yaw)
        out = []
        for k in self.tracks:
            if k.hits < least or t - k.t > 0.6:
                continue
            dx, dy = k.x - pose.x, k.y - pose.y
            p = Person(dx * c + dy * s, -dx * s + dy * c, k.vx * c + k.vy * s, -k.vx * s + k.vy * c, k.key)
            if p.distance < reach:
                out.append(p)
        return out


def to_map(points, pose: Pose):
    c, s = math.cos(pose.yaw), math.sin(pose.yaw)
    return [(pose.x + x * c - y * s, pose.y + x * s + y * c) for x, y in points]


def fuse(humans, moving, gate=0.6):
    """行人位置配上最近动态障碍物的速度，都是地图坐标系。"""
    out = []
    for x, y in humans:
        near = min(moving, key=lambda m: math.hypot(m[0] - x, m[1] - y), default=None)
        out.append((x, y, near[2], near[3]) if near and math.hypot(near[0] - x, near[1] - y) < gate else (x, y))
    return out
