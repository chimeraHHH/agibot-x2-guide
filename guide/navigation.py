"""A logical, bidirectional route graph with a virtual clock. Units are drawing pixels."""

from __future__ import annotations

from collections import deque
from math import dist
from typing import Protocol


class MotionPort(Protocol):
    """A future driver must gate progress on observed feedback, not on elapsed time."""

    def plan(self, pose: dict, target: str) -> list[str] | None: ...
    def advance(self, pose: dict, job: dict, seconds: int) -> bool: ...


def inflate(rect, margin):
    """Conservative square footprint for the schematic simulation, in drawing units."""
    x, y, w, h = rect
    return [x - margin, y - margin, w + 2 * margin, h + 2 * margin]


def crosses_box(a, b, rect):
    """Closed segment vs closed rectangle, including touching its boundary."""
    x, y, w, h = rect
    lo, hi = 0.0, 1.0
    for origin, end, left, right in zip(a, b, [x, y], [x + w, y + h]):
        step = end - origin
        if not step:
            if not left <= origin <= right:
                return False
            continue
        q, r = sorted(((left - origin) / step, (right - origin) / step))
        lo, hi = max(lo, q), min(hi, r)
    return lo <= hi


class SimMap:
    def __init__(self, layout):
        self.layout = layout
        self.points = layout["points"]
        self.links = {p: [] for p in self.points}
        for edge in layout["edges"]:
            a, b = edge["a"], edge["b"]
            if edge["enabled"]:
                self.links[a].append(b)
                self.links[b].append(a)

    def at(self, point="S0"):
        return {"node": point, "edge": None, "xy": list(self.points[point]["xy"])}

    def plan(self, pose, target):
        if target not in self.points:
            return None
        # Mid-segment cancellations preserve the physical position. Only proceed
        # towards one of the two ends of the already-authorised segment.
        if pose["edge"]:
            a, b = pose["edge"]
            if b not in self.links.get(a, []):
                return None
            paths = deque([[a], [b]])
        else:
            paths = deque([[pose["node"]]])
        seen = set()
        while paths:
            path = paths.popleft()
            cur = path[-1]
            if cur == target:
                return path if pose["edge"] else path[1:]
            if cur in seen:
                continue
            seen.add(cur)
            paths.extend(path + [neighbor] for neighbor in self.links[cur] if neighbor not in seen)
        return None

    def advance(self, pose, job, seconds):
        remaining = seconds * self.layout["speed"]
        while remaining > 0 and job["path"]:
            nxt = job["path"][0]
            if not pose["edge"]:
                if nxt not in self.links[pose["node"]]:
                    raise ValueError("路径未开放")
                pose["edge"] = [pose["node"], nxt]
            elif nxt not in pose["edge"]:
                raise ValueError("模拟位置偏离已核准边")
            xy = pose["xy"]
            dest = self.points[nxt]["xy"]
            distance = dist(xy, dest)
            if remaining < distance:
                pose["xy"] = [
                    round(x + (y - x) * remaining / distance, 4) for x, y in zip(xy, dest)
                ]
                return False
            remaining -= distance
            pose.update(self.at(nxt))
            job["path"].pop(0)
        return not job["path"]
