"""对照测试：同样的机体、同样的故障、同样的随机数，本程序和“照官方示例直接用导航接口”各走一遍。

python3 -m pc2.ops.compare [--runs 40] [--json 文件]

基线：智元文档里的导航示例，任务请求发一次，之后只看反馈，成功、失败或 150 秒超时为止。
判定：两边用同一把尺子，看仿真机体的真实位置，离目标 0.6 米以内才算走到；报了“到达”但没到算误报。
机体、行人和通信是仿真的，结论只说明恢复逻辑起不起作用，真机上的数字用手机“试走”页的对照测试来量。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from multiprocessing import Pool
from pathlib import Path

from ..flow.mover import PLAIN_MAX, Mover
from ..robot.sim import Walker
from .world import STEP, World

REACH, WITH = 0.6, 3.0  # 走到的标准，顾客还跟着的标准，米
GOALS = ("shoes", "bags", "fitting", "cashier", "pants", "shirt")


def _ahead(w, plan, rng):
    """路线中段随机一点，机器人还没走到。"""
    line, at = plan.line, rng.uniform(0.35, 0.65) * plan.length
    for a, b in zip(line, line[1:]):
        d = math.dist(a, b)
        if at <= d:
            return a[0] + (b[0] - a[0]) * at / d, a[1] + (b[1] - a[1]) * at / d
        at -= d
    return line[-1]


# 每种情况：开走前布置什么，走到一半发生什么。后者是 [(第几秒或什么条件, 做什么)]
def _person(w, plan, rng, p):
    x, y = _ahead(w, plan, rng)
    w.body.people.append(Walker(x, y, "stand", until=w.clock() + 15 + rng.uniform(20, 240)))  # 自己逛够了才走


def _box(w, plan, rng, p):
    w.body.obstacles.append((*_ahead(w, plan, rng), 0.3))


def _loss(w, plan, rng, p):
    w.body.faults.drop_request = w.body.faults.drop_response = 0.4


def _lost(w, plan, rng, p):
    t = rng.uniform(4, 9)
    return [(t, lambda: setattr(w.body.faults, "lost", True)), (t + 3, lambda: setattr(w.body.faults, "lost", False))]


def _dead(w, plan, rng, p):
    w.body.faults.nav_dead = True
    return [(rng.uniform(5, 15), lambda: setattr(w.body.faults, "nav_dead", False))]


def _lie(w, plan, rng, p):
    w.body.faults.fake_finish = True
    return [(lambda: w.body.lied, lambda: setattr(w.body.faults, "fake_finish", False))]  # 只骗一次


def _browse(w, plan, rng, p):
    t = rng.uniform(3, 6)
    return [(t, lambda: setattr(p, "mode", "stand")), (t + rng.uniform(12, 25), lambda: setattr(p, "mode", "follow"))]


CASES = {
    "正常": (lambda *a: None, "没有任何异常，用来确认两边起点一样"),
    "有人站在路上": (_person, "顾客站在过道里看衣服，自己逛够才走；听到“借过”会让开"),
    "过道有障碍物": (_box, "路线中间放一个半径 0.3 米的箱子"),
    "通信丢包": (_loss, "导航请求和反馈各丢 40%"),
    "定位丢失": (_lost, "走到一半定位丢 3 秒，机器人站住；之后要重新发定位请求才会恢复"),
    "导航短时无响应": (_dead, "出发时导航模块 5 到 15 秒不响应"),
    "没到却报到达": (_lie, "第一次任务走了三分之一就反馈“已完成”"),
    "顾客半路停下": (_browse, "跟着的顾客中途停 12 到 25 秒看衣服；到的时候人在 3 米内才算带到"),
}


def trip(job):
    """走一趟。返回（谁走的, 情况, 走到没有, 误报没有, 秒）。"""
    name, seed, plain = job
    rng = random.Random(f"{name}{seed}")
    w = World(seed=seed)
    goal, follow = rng.choice(GOALS), name == "顾客半路停下"
    w.run(4)  # 开机就绪
    r = w.sv.router
    w.body.planner = lambda a, b: r.plan(*a, next(k for k, g in r.points.items() if (g.get("x"), g.get("y")) == b)).line  # 仿真里没有墙，让两边走一样长的路
    p = Walker(w.body.x - 1.0, w.body.y, "follow", yields=False)
    if follow:
        w.body.people.append(p)
    todo = CASES[name][0](w, w.sv.mover._plan(goal, set()), rng, p) or []
    if plain:  # 只有导航接口，没有编排层
        mover = Mover(w.robot, r, w.sv.mover.cfg, now=w.clock, stamp=lambda: int(w.clock() * 1000))
        j, why = mover.go(goal, plain=True)
    else:
        mover = w.sv.mover
        j, why = mover.go(goal, follow, "对照")
        w.sv._set("lead", "对照")
    if not j:
        raise RuntimeError(f"没有出发：{why}")
    began, beside = w.clock(), True
    while mover.job.state != "done" and w.clock() - began < 400:
        for x in [x for x in todo if (x[0]() if callable(x[0]) else w.clock() - began >= x[0])]:
            todo.remove(x)
            x[1]()
        if plain:
            w.clock.advance(STEP)
            w.body.step(STEP)
            for e in w.robot.poll():
                if e["type"] == "nav":
                    mover.on_nav(e["task"], e["status"])
            mover.tick()
        else:
            w.run(STEP)
        if mover.job is not j:
            break
    g = w.site["points"][goal]
    if follow:
        beside = math.dist((p.x, p.y), (w.body.x, w.body.y)) <= WITH
    said = j.outcome in ("arrived", "near")
    there = math.dist((w.body.x, w.body.y), (g["x"], g["y"])) <= REACH
    w.led.db.close()
    return name, plain, said and there and beside, said and not there, round(j.ended - began, 1)


def compare(runs=40, jobs=4):
    todo = [(name, seed, plain) for name in CASES for seed in range(runs) for plain in (True, False)]
    with Pool(jobs) as pool:
        got = pool.map(trip, todo, chunksize=8)
    out = {}
    for name in CASES:
        row = {"说明": CASES[name][1]}
        for plain, who in ((True, "基线"), (False, "本程序")):
            r = [x for x in got if x[0] == name and x[1] == plain]
            ok = [x[4] for x in r if x[2]]
            row[who] = {"次数": len(r), "走到": len(ok), "误报": sum(x[3] for x in r), "用时中位秒": round(statistics.median(ok), 1) if ok else None}
        out[name] = row
    return out


def text(out):
    pct = lambda r: f"{r['走到']}/{r['次数']} {100 * r['走到'] / r['次数']:.0f}%" + (f"（误报 {r['误报']}）" if r["误报"] else "")
    sec = lambda r: "—" if r["用时中位秒"] is None else f"{r['用时中位秒']} 秒"
    lines = ["| 情况 | 基线走到 | 本程序走到 | 基线用时 | 本程序用时 |", "|---|---|---|---|---|"]
    lines += [f"| {n} | {pct(r['基线'])} | {pct(r['本程序'])} | {sec(r['基线'])} | {sec(r['本程序'])} |" for n, r in out.items()]
    bad = [r for n, r in out.items() if n != "正常"]
    all_ = lambda who: sum(r[who]["走到"] for r in bad) / sum(r[who]["次数"] for r in bad)
    return "\n".join(lines) + f"\n\n{len(bad)} 类异常合计：基线 {100 * all_('基线'):.1f}%，本程序 {100 * all_('本程序'):.1f}%，相差 {100 * (all_('本程序') - all_('基线')):.1f} 个百分点。基线等满 {PLAIN_MAX} 秒算失败。"


def main():
    ap = argparse.ArgumentParser(description="和官方示例用法的对照测试（仿真机体）")
    ap.add_argument("--runs", type=int, default=40, help="每种情况走几趟")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    out = compare(a.runs)
    print(text(out))
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf8")


if __name__ == "__main__":
    main()
