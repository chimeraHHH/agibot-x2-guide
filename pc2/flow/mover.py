"""原子技能：自主带路。

把“去某个点位”做成闭环：起步检查 → 下发并确认 → 盯进度 → 挡路礼让 → 丢人等待 →
换路重试 → 到点核验。PNC 话题是 BEST_EFFORT，请求可能丢，所以每个请求都要看到效果才算数。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..robot import base as B
from .route import Router, RouteError, dense

DEFAULT = {
    "speed": 0.4, "speed_max": 0.6, "radius": 0.35, "goal_tol": 0.6, "near_tol": 1.3,
    "ack_s": 1.2, "resend": 4, "block_say_s": (2.0, 9.0, 20.0), "block_max_s": 35.0, "thing_max_s": 10.0, "recover_max_s": 40.0,
    "still_s": 10.0, "retries": 2, "follow_lost_s": 4.0, "follow_wait_s": 30.0, "pose_stale_s": 1.5,
    "slow_factor": 4.0, "use_line": True, "battery_min": 12, "locate_s": 25.0,
}
PLAIN_MAX = 150  # 基线等多久算失败，秒
POLITE = ("不好意思，借过一下，谢谢。", "麻烦让一下，机器人要通过，谢谢您。", "前面过不去了，请帮忙让一让，谢谢。")


@dataclass
class Job:
    goal: str
    follow: bool
    purpose: str
    begun: float
    plan: object = None
    task: int = 0
    state: str = "start"  # start / run / hold / retry / stop / done
    tries: int = 0
    sent: float = 0.0
    sends: int = 0
    acked: bool = False
    status: int = 0
    status_t: float = 0.0
    hold: dict = field(default_factory=dict)  # 暂停原因 → 开始时间
    block_t: float | None = None
    polite: int = 0
    still_t: float | None = None
    last_xy: tuple | None = None
    lost_t: float | None = None
    asked: int = 0
    walked: float = 0.0
    avoid: set = field(default_factory=set)
    outcome: str = ""
    why: str = ""
    ended: float = 0.0
    blocks: int = 0
    use_line: bool = True
    retry_t: float = 0.0
    stop_out: tuple | None = None
    paused_s: float = 0.0
    plain: bool = False  # 对照测试的基线走法
    resumed: float = -1e9  # 上次我们自己请求继续的时间


class Mover:
    def __init__(self, robot, router: Router, cfg=None, *, now, say=None, log=None, stamp=None):
        self.robot, self.router, self.now = robot, router, now
        self.cfg = {**DEFAULT, **(cfg or {})}
        self.say = say or (lambda text, key="": None)
        self.log = log or (lambda kind, **kw: None)
        self.stamp = stamp or (lambda: int(now() * 1000))
        self.job: Job | None = None
        self.bars: list[str] = []  # 外部给的禁行理由，例如地上有水
        self.closed = False  # 程序正在退出，不再出发
        self._last_task = 0
        self.stale: dict | None = None  # 上次运行没有收尾的任务，要先让它停下

    # ---------------- 对外 ----------------
    @property
    def active(self) -> bool:
        return self.job is not None and self.job.state != "done"

    @property
    def moving(self) -> bool:
        return self.active and self.job.state in ("start", "run") and not self.job.hold

    def blockers(self, starting=True) -> list[str]:
        """为什么现在不能走。空列表表示可以走。starting：还没起步，要求更严。"""
        s, now, out = self.robot.state, self.now(), list(self.bars)
        if s.health.level in ("stop", "nowalk"):
            out.append(s.health.text or "机器人有故障")
        elif s.health.level == "hot" and starting:
            out.append(f"{s.health.text}，要先歇一会儿")
        if s.body in (2, 3, 6):
            out.append("机器人没有站好")
        if s.mode and s.mode not in B.WALKABLE:
            out.append(f"运控模式是 {s.mode}")
        if s.source not in B.OWN:
            out.append("正在被遥控")
        if s.charging:
            out.append("正在充电")
        if s.battery is not None and s.battery < self.cfg["battery_min"]:
            out.append(f"电量只有 {s.battery}%")
        if s.slam != 3:
            out.append("还没有定位" if s.slam != -1 else "当前定位用的不是本店地图")
        if s.pose is None or now - s.pose.t > self.cfg["pose_stale_s"]:
            out.append("收不到当前位置")
        return out

    def go(self, goal: str, follow=False, purpose="", plain=False) -> tuple[Job | None, str]:
        """plain：对照测试的基线，照智元官方示例直接用导航接口，不加本程序的任何补救。"""
        if self.active:
            return None, "正在走另一段路"
        if self.closed:
            return None, "程序正在退出"
        why = self.blockers()
        if why:
            return None, "、".join(why)
        try:
            plan = self._plan(goal, set())
        except RouteError as e:
            return None, str(e)
        self.stale = None  # 新任务会顶掉旧任务
        self.job = Job(goal, follow, purpose, self.now(), plan, use_line=self.cfg["use_line"] and not plain, plain=plain)
        self._launch()
        return self.job, ""

    def pause(self, why: str) -> bool:
        j = self.job
        if not self.active or j.state == "stop":
            return False
        first = not j.hold
        j.hold.setdefault(why, self.now())
        if first:
            self._send(B.PAUSE)
            j.state = "hold"
            self.log("nav_pause", goal=j.goal, why=why)
        return True

    def resume(self, why: str) -> bool:
        j = self.job
        if not self.active or why not in j.hold:
            return False
        began = j.hold.pop(why)
        if j.hold:
            return False
        blocked = self.blockers(starting=False)
        if blocked:
            j.hold[why] = began
            return False
        j.paused_s += self.now() - began
        j.state, j.block_t, j.still_t, j.lost_t, j.resumed = "run", None, None, None, self.now()
        self._send(B.RESUME)
        self.log("nav_resume", goal=j.goal, why=why, waited=round(self.now() - began, 1))
        return True

    def cancel(self, why: str, outcome="cancelled") -> None:
        if self.active and self.job.state != "stop":
            self._stop(outcome, why)

    def on_nav(self, task: int, status: int) -> None:
        j = self.job
        if not self.active or task != j.task:
            return
        if not j.acked:
            j.acked = True
            self.log("nav_ack", goal=j.goal, delay=round(self.now() - j.sent, 2), sends=j.sends)
        if status != j.status:
            self.log("nav_status", goal=j.goal, status=status, name=B.STATUS_NAME.get(status, "?"))
        j.status, j.status_t = status, self.now()

    # ---------------- 循环 ----------------
    def tick(self) -> Job | None:
        """返回刚刚结束的任务，否则 None。"""
        if self.stale:
            self._sweep()
        if not self.active:
            return None
        j, now = self.job, self.now()
        self._track(j)
        if j.state == "stop":
            return self._stopping(j, now)
        if j.state == "retry":
            if now >= j.retry_t:
                self._relaunch()
            return None
        why = self.blockers(starting=False)
        hard = [w for w in why if "定位" not in w and "位置" not in w]
        if hard:
            self._stop("interrupted", "、".join(hard))
            return None
        if j.plain:
            return self._bare(j, now)
        if why:
            if j.state != "hold":
                self.pause("locate")
                self.say("请稍等，我确认一下位置。", "locate")
        elif "locate" in j.hold:
            self.resume("locate")
        if "locate" in j.hold and now - j.hold["locate"] > self.cfg["locate_s"]:  # 这段时间里编排层会原地重新定位
            self._stop("failed", "定位丢失")
            return None
        if j.state == "hold":
            return self._holding(j, now)
        if not j.acked:
            return self._unacked(j, now)
        return self._running(j, now)

    def _bare(self, j, now):
        """基线：请求只发一次，之后只看反馈。不请人让路、不重试、不核对位置；急停、摸头、遥控接管照常有效。"""
        if j.state == "hold":
            return self._holding(j, now)
        if j.status == B.FINISHED:
            return self._finish("arrived", "")
        if j.status == B.FAILED:
            return self._finish("failed", B.STATUS_NAME[B.FAILED])
        if now - j.begun - j.paused_s > PLAIN_MAX:
            self._stop("failed", f"{PLAIN_MAX} 秒没有走到")
        return None

    def _running(self, j, now):
        st, pose, c = j.status, self.robot.state.pose, self.cfg
        gx, gy = self.router._xy(j.goal)
        d = pose.to(gx, gy) if pose else 99
        if st == B.FINISHED:
            if d <= c["goal_tol"]:
                return self._finish("arrived", "")
            return self._again(j, f"PNC 报告完成但离目标还有 {d:.1f} 米")
        if st in (B.GOAL_WAIT, B.GOAL_ABORT) and d <= c["near_tol"]:
            if st == B.GOAL_ABORT or now - j.status_t > 5:
                self._stop("near", "目标位置有人，停在旁边")
                return None
        elif st == B.GOAL_ABORT:
            return self._again(j, "目标点被占用")
        if st == B.PAUSED and now - j.resumed < 5:  # 刚请求过继续，反馈还没变。请求可能丢了，补发
            if now - j.sent > 0.8:
                self._send(B.RESUME)
            return None
        if st == B.PAUSED:
            # 不是我们暂停的：有人在 App 或遥控器上暂停
            j.hold["external"] = now
            j.state = "hold"
            self.log("nav_pause", goal=j.goal, why="external")
            return None
        if st in (B.FAILED, B.LOCAL_FAIL) or st in B.RECOVER_FAIL:
            return self._again(j, B.STATUS_NAME[st])
        if st == B.PATH_BLOCK:
            return self._again(j, "这条路走不通", block=True)
        if st in B.RECOVERING:
            if now - j.status_t > c["recover_max_s"]:
                return self._again(j, "自主恢复超时", block=True)
            return self._watch_follow(j, now)
        stuck = st in B.BLOCK or st in B.BLOCK_HUMAN or (j.still_t is not None and now - j.still_t > c["still_s"])
        if stuck:
            return self._blocked(j, now, st, d)
        if j.block_t is not None and j.still_t is None:
            self.log("nav_unblock", goal=j.goal, waited=round(now - j.block_t, 1))
            if j.polite:
                self.say("谢谢您！", "thanks")
            j.block_t, j.polite = None, 0
        limit = (j.plan.length / max(0.1, j.plan.speed)) * c["slow_factor"] + 45 + j.paused_s
        if now - j.begun > limit * (j.tries + 1):
            return self._again(j, "行走超时")
        if d <= c["radius"] and j.still_t is not None and now - j.still_t > 3:
            # 可能丢了“已完成”这条反馈：主动查询，任务引擎已空闲就算到达
            if self.robot.state.task_state == 0:
                return self._finish("arrived", "按位置核验")
            self._ask(j, now)
        return self._watch_follow(j, now)

    def _blocked(self, j, now, st, d):
        c = self.cfg
        if j.block_t is None:
            j.block_t = now if st in B.BLOCK_HUMAN or st in B.BLOCK else j.still_t
            j.blocks += 1
            self.log("nav_block", goal=j.goal, status=st)
        waited = now - j.block_t
        human = st in B.BLOCK_HUMAN or any(0 < p.x < 1.8 and abs(p.y) < 0.7 for p in self.robot.state.people)
        if j.polite < len(POLITE) and waited >= c["block_say_s"][j.polite]:
            self.say(POLITE[j.polite] if human else ("前面有东西挡住了，我再试一下。", "我绕一下路，请稍等。", "我过不去了，请店员帮忙看一下通道。")[j.polite], "polite")
            j.polite += 1
        if st == B.UNKNOWN or st == B.RUNNING:
            self._ask(j, now)
        if waited > c["thing_max_s" if st in B.BLOCK and not human else "block_max_s"]:  # 人会让开，东西不会，早点换路
            if d <= c["near_tol"]:
                self._stop("near", "目标旁边有人或物，停在旁边")
                return None
            return self._again(j, "通道长时间被挡住", block=True)
        return None

    def _watch_follow(self, j, now):
        s, c = self.robot.state, self.cfg
        if not j.follow or s.follower is None or now - s.follower_t > 3:
            j.lost_t = None
            return None
        if s.follower:
            j.lost_t = None
        elif j.lost_t is None:
            j.lost_t = now
        elif now - j.lost_t > c["follow_lost_s"] and j.plan.left(s.pose.x, s.pose.y) > 1.5:
            self.pause("follow")
            self.log("follow_lost", goal=j.goal)
            self.say("您还在吗？我在这里等您，跟上来就继续走。", "follow")
            j.asked = 1
        return None

    def _holding(self, j, now):
        s, c = self.robot.state, self.cfg
        if j.status != B.PAUSED and s.speed > 0.08 and now - j.sent > 0.5 and j.sends < 8:
            self._send(B.PAUSE)  # 还在动，说明暂停没收到
        if "external" in j.hold and j.status == B.RUNNING:
            j.hold.pop("external")
            j.state = "run"
            return None
        if "follow" in j.hold:
            if s.follower and now - s.follower_t < 1:
                if self.resume("follow"):
                    self.say("好的，咱们继续走。", "follow")
                return None
            waited = now - j.hold["follow"]
            if j.asked == 1 and waited > c["follow_wait_s"] * 0.5:
                j.asked = 2
                self.say("还需要我带路吗？需要的话请走到我身后，或者说继续。", "follow")
            if waited > c["follow_wait_s"]:
                self._stop("lost", "顾客没有跟上")
        for why in ("customer", "staff", "external", "touch"):
            if why in j.hold and now - j.hold[why] > 120:
                self._stop("cancelled", "暂停太久")
        return None

    def _unacked(self, j, now):
        c = self.cfg
        if now - j.sent < c["ack_s"]:
            return None
        if self.robot.state.task_state == 5 and self.robot.state.speed > 0.05:
            # 反馈丢了但机器人确实在走
            j.acked, j.status, j.status_t = True, B.RUNNING, now
            return None
        if j.sends >= 2 * c["resend"]:
            return self._again(j, "导航没有响应")
        self._send(B.QUERY if j.sends % 2 else B.START)
        return None

    # ---------------- 动作 ----------------
    def _plan(self, goal, avoid):
        p = self.robot.state.pose
        plan = self.router.plan(p.x, p.y, goal, frozenset(avoid))
        plan.speed = max(0.15, min(plan.speed, self.cfg["speed"], self.cfg["speed_max"]))
        return plan

    def _launch(self):
        j = self.job
        self._last_task = max(self._last_task + 1, self.stamp())
        j.task, j.state, j.acked, j.status, j.sends = self._last_task, "start", False, 0, 0
        j.block_t = j.still_t = j.lost_t = None
        j.polite = 0
        self.log("nav_start", goal=j.goal, task=j.task, length=round(j.plan.length, 1), nodes=j.plan.nodes, attempt=j.tries + 1, line=j.use_line)
        self._send(B.START)

    def _relaunch(self):
        j = self.job
        why = self.blockers()
        if why:
            self._stop("interrupted", "、".join(why))
            return
        try:
            j.plan = self._plan(j.goal, j.avoid)
        except RouteError:
            try:
                j.plan = self._plan(j.goal, set())  # 没有别的路，不再带指引线，让导航自己绕开
                j.use_line = False
            except RouteError as e:
                self._finish("failed", str(e))
                return
        self._launch()

    def _again(self, j, why, block=False):
        """本次任务失败：停下，换路或换下发方式再试；次数用完就如实上报。"""
        self.log("nav_trouble", goal=j.goal, why=why, attempt=j.tries + 1)
        self.robot.nav(B.STOP, self._packet(j))
        if j.tries >= self.cfg["retries"]:
            j.why = why
            return self._finish("failed", why)
        j.tries += 1
        if block:
            j.avoid |= self._edge_ahead(j)
        if j.tries == self.cfg["retries"]:
            j.use_line = False  # 最后一次不带指引线，交给全局规划
        j.state, j.retry_t = "retry", self.now() + 1.5
        return None

    def _edge_ahead(self, j):
        p = self.robot.state.pose
        near = self.router.nearest(p.x, p.y)
        return {near[1]["key"]} if near and len(j.plan.nodes) > 1 else set()

    def _packet(self, j):
        g = self.router.points[j.goal]
        return {
            "task": j.task, "x": float(g["x"]), "y": float(g["y"]), "yaw": float(g["yaw"]), "radius": max(0.25, self.cfg["radius"]),
            "speed": j.plan.speed, "line": dense(j.plan.line) if j.use_line else [],
        }

    def _send(self, action):
        j = self.job
        j.sent = self.now()
        j.sends += 1
        self.robot.nav(action, self._packet(j))

    def _ask(self, j, now):
        if now - j.sent > 2:
            self._send(B.QUERY)

    def _stop(self, outcome, why):
        j = self.job
        j.state, j.stop_out, j.sends = "stop", (outcome, why, self.now()), 0
        self._send(B.STOP)

    def _stopping(self, j, now):
        outcome, why, began = j.stop_out
        s = self.robot.state
        settled = s.speed < 0.05 and now - began > 0.4
        idle = s.task_state != 5 or j.status in (0, B.FAILED, B.FINISHED)
        if settled and (idle or now - began > 3):
            return self._finish(outcome, why)
        if now - j.sent > 0.3 and j.sends < 12:
            self._send(B.STOP)
        if now - began > 5 and not settled:
            self.log("nav_stop_failed", goal=j.goal, speed=round(s.speed, 2))
            return self._finish("runaway", "停止请求没有生效")
        if now - began > 8:
            return self._finish(outcome, why)
        return None

    def adopt(self, task):
        """程序中途没了，机器人可能还在走完上一个任务。记下来，等能通信了就叫停。"""
        self.stale = {"task": task, "x": 0.0, "y": 0.0, "yaw": 0.0, "radius": 0.35, "speed": 0.3, "line": [], "n": 0, "t": -1e9}
        self._last_task = max(self._last_task, int(task))

    def _sweep(self):
        q, now = self.stale, self.now()
        if now - q["t"] < 0.4:
            return
        q["t"], q["n"] = now, q["n"] + 1
        self.robot.nav(B.STOP, q)
        if q["n"] >= 8:  # 请求可能丢包，也要等通信建立，所以连发几秒
            self.stale = None

    def _finish(self, outcome, why):
        j = self.job
        j.state, j.outcome, j.why, j.ended = "done", outcome, why, self.now()
        p = self.robot.state.pose
        gx, gy = self.router._xy(j.goal)
        self.log("nav_end", goal=j.goal, purpose=j.purpose, outcome=outcome, why=why, seconds=round(j.ended - j.begun, 1), meters=round(j.walked, 1),
                 attempts=j.tries + 1, blocks=j.blocks, error=round(p.to(gx, gy), 2) if p else None)
        return j

    def _track(self, j):
        """累计里程、判断有没有真的在走。"""
        s = self.robot.state
        if not s.pose:
            return
        xy, now = (s.pose.x, s.pose.y, s.pose.yaw), self.now()
        if j.last_xy is None:
            j.last_xy = xy
        step = math.dist(xy[:2], j.last_xy[:2])
        turn = abs((xy[2] - j.last_xy[2] + math.pi) % (2 * math.pi) - math.pi)
        if step > 0.08 or turn > 0.15:
            j.walked += step
            j.last_xy = xy
            j.still_t = None
        elif j.still_t is None:
            j.still_t = now
