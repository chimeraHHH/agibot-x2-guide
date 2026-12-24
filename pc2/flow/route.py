"""安全路线：只走店方确认过的通道，用折线图规划。"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass


class RouteError(ValueError):
    pass


@dataclass
class Plan:
    goal: str
    line: list  # [(x, y)]，从当前位置到目标点
    length: float
    nodes: list
    speed: float

    def left(self, x, y) -> float:
        """沿路线还剩多少米。"""
        best, rest = (1e9, 0.0), 0.0
        for (ax, ay), (bx, by) in zip(reversed(self.line[:-1]), reversed(self.line[1:])):
            d, t = _project(x, y, ax, ay, bx, by)
            seg = math.hypot(bx - ax, by - ay)
            if d < best[0]:
                best = (d, rest + seg * (1 - t))
            rest += seg
        return best[1]


def _project(x, y, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / n))
    return math.hypot(x - ax - t * dx, y - ay - t * dy), t


def marked(p) -> bool:
    """这个点位有没有在现场标过坐标。"""
    return p.get("x") is not None and p.get("y") is not None


class Router:
    def __init__(self, points: dict, paths: list, speed: float = 0.4, join: float = 1.8):
        self.points, self.speed, self.join = {k: p for k, p in points.items() if marked(p)}, speed, join
        self.edges: dict = {}
        self.graph: dict = {p: {} for p in self.points}
        for row in paths:
            a, b, opt = row[0], row[1], (row[2] if len(row) > 2 else {})
            if a not in points or b not in points:
                raise RouteError(f"路线 {a}-{b} 用到了不存在的点位")
            if a not in self.points or b not in self.points:
                continue  # 还没标坐标的点位先不参与规划，只能口头指引
            line = [self._xy(a), *[tuple(map(float, v)) for v in opt.get("via", ())], self._xy(b)]
            size = sum(math.dist(p, q) for p, q in zip(line, line[1:]))
            if size < 1e-3:
                raise RouteError(f"路线 {a}-{b} 长度为零")
            edge = {"key": (a, b), "line": line, "len": size, "speed": float(opt.get("speed", speed))}
            self.edges[(a, b)] = edge
            self.graph[a][b] = (edge, False)
            if not opt.get("oneway"):
                self.graph[b][a] = (edge, True)

    def _xy(self, p):
        return float(self.points[p]["x"]), float(self.points[p]["y"])

    def nearest(self, x, y):
        """离当前位置最近的路段：(距离, 路段, 段内点)。"""
        best = None
        for e in self.edges.values():
            for (a, b) in zip(e["line"], e["line"][1:]):
                d, t = _project(x, y, *a, *b)
                if best is None or d < best[0]:
                    best = (d, e, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        return best

    def at(self, x, y, within=0.8) -> str | None:
        """当前在哪个点位附近。"""
        name, d = min(((p, math.dist((x, y), self._xy(p))) for p in self.points), key=lambda v: v[1], default=(None, 1e9))
        return name if d <= within else None

    def reach(self, x, y, goal) -> bool:
        try:
            self.plan(x, y, goal)
            return True
        except RouteError:
            return False

    def plan(self, x, y, goal: str, avoid=frozenset()) -> Plan:
        if goal not in self.points:
            raise RouteError(f"没有点位 {goal}")
        near = self.nearest(x, y)
        if near is None or near[0] > self.join:
            raise RouteError("机器人不在已确认的通道上")
        _, edge, foot = near
        a, b = edge["key"]
        # 从落脚点出发，先到所在路段的两端之一
        start = []
        for node, line in ((b, _tail(edge["line"], foot)), (a, _tail(edge["line"][::-1], foot))):
            if node == a and edge["key"][1] not in self.graph or (node == a and a not in self.graph[b]):
                continue
            start.append((sum(math.dist(p, q) for p, q in zip(line, line[1:])), node, line))
        dist, prev, heap, n = {}, {}, [], 0
        for size, node, line in start:
            heapq.heappush(heap, (size, n, node, None, line))
            n += 1
        while heap:
            d, _, node, before, line = heapq.heappop(heap)
            if node in dist:
                continue
            dist[node], prev[node] = d, (before, line)
            if node == goal:
                break
            for other, (e, back) in self.graph[node].items():
                if other in dist or e["key"] in avoid:
                    continue
                step = e["line"][::-1] if back else e["line"]
                heapq.heappush(heap, (d + e["len"], n, other, node, step))
                n += 1
        if goal not in dist:
            raise RouteError(f"没有通往 {self.points[goal]['name']} 的可用通道")
        lines, nodes, node = [], [], goal
        while node is not None:
            before, line = prev[node]
            lines.append(line)
            nodes.append(node)
            node = before
        pts = [(x, y)]
        for line in reversed(lines):
            for p in line:
                if math.dist(pts[-1], p) > 0.05:
                    pts.append(p)
        if len(pts) == 1:
            pts.append(self._xy(goal))
        nodes.reverse()
        speeds = [self.graph[a][b][0]["speed"] for a, b in zip(nodes, nodes[1:])] + [edge["speed"]]
        return Plan(goal, pts, sum(math.dist(p, q) for p, q in zip(pts, pts[1:])), nodes, min(speeds))


def _tail(line, foot):
    """折线上从落脚点到终点的一段。"""
    best = min(range(len(line) - 1), key=lambda i: _project(*foot, *line[i], *line[i + 1])[0])
    return [foot, *line[best + 1 :]]


def thin(line, eps=0.08):
    """把实际走过的密集轨迹简化成折线，偏差不超过 eps 米。"""
    if len(line) < 3:
        return list(line)
    a, b = line[0], line[-1]
    d, i = max((_project(*p, *a, *b)[0], n) for n, p in enumerate(line[1:-1], 1))
    if d <= eps:
        return [a, b]
    return thin(line[: i + 1], eps)[:-1] + thin(line[i:], eps)


def audit(points: dict, paths: list) -> list[tuple[str, str]]:
    """点位与路线体检：[(级别 bad/warn, 说明)]。"""
    out, name = [], lambda k: points[k].get("name", k)
    homes = [k for k, p in points.items() if p.get("kind") == "home"]
    if len(homes) != 1:
        return [("bad", "要有且只有一个接待点")]
    left = [name(k) for k, p in points.items() if not marked(p) and p.get("kind") != "way"]
    if left:
        out.append(("bad" if name(homes[0]) in left else "warn", f"还没标坐标，只能口头指引：{'、'.join(left)}"))
    try:
        r = Router(points, paths)
    except RouteError as e:
        return [*out, ("bad", str(e))]
    if homes[0] not in r.points:
        return out
    x, y = r._xy(homes[0])
    if r.edges:
        near = r.nearest(x, y)
        if near[0] > r.join:
            out.append(("bad", "接待点不在任何路线上"))
        cut = [name(k) for k in r.points if k != homes[0] and not r.reach(x, y, k)]
        if cut:
            out.append(("bad", f"从接待点走不到：{'、'.join(cut)}"))
    else:
        out.append(("bad", "还没有走线，机器人不会自己走"))
    keys = [k for k in r.points if points[k].get("kind") != "way"]
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            d = math.dist(r._xy(a), r._xy(b))
            if d < 0.5:
                out.append(("warn", f"{name(a)}和{name(b)}只隔 {d:.1f} 米，到达后可能分不清"))
    return out


def dense(line, step=0.3):
    """给 PNC 的指引线：按固定间距加密。"""
    out = [line[0]]
    for a, b in zip(line, line[1:]):
        n = max(1, math.ceil(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(1, n + 1)]
    return out
