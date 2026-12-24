"""服务编排：唯一的决策线程。

输入：听到的话、行人、导航反馈、机体健康、店员操作。
输出：说话、动作、带路、订单与工单。每件事都进账本，断电重启后能接着营业。
"""

from __future__ import annotations

import queue
import random
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from ..brain.dialog import Dialog, Reply
from ..brain.fuzzy import syllables
from ..brain.pick import choose
from ..brain.text import clean, spoken, yuan
from ..ledger import CN, ROBOT, STATE_NAME
from ..robot.base import OWN, WALKABLE
from .mover import Mover
from .route import Router

DEFAULT = {
    "greet_far": 2.6, "greet_near": 0.55, "greet_gap": 18.0, "greet_same": 75.0, "greet_left": 5.0, "dwell_s": 1.2,
    "first_wait": 8.0, "second_wait": 9.0, "silence_ask": 32.0, "silence_end": 58.0, "left_end": 12.0,
    "ease_factor": 3.0, "fitting_wait": 360.0, "expect_ttl": 45.0, "ticket_call": (30.0, 90.0, 240.0),
    "battery_warn": 25, "battery_rest": 18, "battery_ok": 40, "manual_back_s": 6.0, "fault_clear_s": 5.0,
    "order_minutes": 40, "back_retry": 3, "tour_wait": 40.0, "lead_delay": 4.0, "locate_doubt": 1.5,
}
FACE = {"idle": "blink", "talk": "smile", "lead": "happy", "back": "blink", "manual": "serious", "fault": "error", "rest": "sleep", "boot": "blink", "closed": "sleep"}
LIGHT = {"idle": "breathe", "talk": "listen", "lead": "move", "back": "move", "manual": "manual", "fault": "alarm", "rest": "low", "boot": "breathe", "closed": "off"}
MODE_NAME = {"boot": "启动中", "idle": "待机迎宾", "talk": "接待中", "lead": "带路中", "back": "返回接待点", "manual": "人工接管", "fault": "故障停机", "rest": "低电待换电", "closed": "停止营业"}

_MAYBE_STOP = re.compile(r"^(?:[听林零行醒挺廷亭定顶灵铃]一?[下哈]|[听挺亭]|别[走着]了?|站[住柱]|等[等下]?)$")


@dataclass
class Visit:
    """一次接待。"""

    sid: int
    source: str
    begun: float
    heard: float = 0.0  # 最近一次听到有效内容
    active: float = 0.0  # 最近一次双方有动静
    turns: int = 0
    prompted: int = 0
    ease: bool = False
    wait_until: float = 0.0
    seen: float = 0.0  # 最近一次看到面前有人
    topics: list = field(default_factory=list)
    guided: int = 0
    guide_ok: int = 0
    orders: list = field(default_factory=list)
    tour: list = field(default_factory=list)
    tour_t: float | None = None


class Service:
    def __init__(self, site, kb, ledger, robot, voice, clock, *, rng=None, wall=None, version="", power=""):
        self.site, self.kb, self.led, self.robot, self.voice = site, kb, ledger, robot, voice
        self.now, self.rng, self.version = clock, rng or random.Random(), version
        self.wall = wall or getattr(clock, "wall", ledger.wall)
        self.cfg = {**DEFAULT, **site.get("service", {})}
        self.router = Router(site["points"], site["paths"], site.get("nav", {}).get("speed", 0.4))
        self.setup = self.skills = None  # 现场调试工具和技能包，由主程序装上
        self.mover = Mover(robot, self.router, site.get("nav"), now=clock, say=self._nav_say, log=self._nav_log, stamp=lambda: int(self.wall() * 1000))
        store = site.get("store", {})
        self.dialog = Dialog(kb, ledger.stock, coupon=self._coupon, today=lambda: datetime.fromtimestamp(self.wall(), CN).date(), rng=self.rng, robot=store.get("robot_name", "小安"), store=store.get("say_name") or store.get("name", "本店"), reach=self._reach)
        self.home = next(k for k, p in site["points"].items() if p.get("kind") == "home")
        self.inbox: queue.Queue = queue.Queue()
        self.mode, self.mode_t = "boot", clock()
        self.visit: Visit | None = None
        self.quiet = False
        self.shop_open = True
        self.token = 0
        self.gate: dict | None = None  # 等“请跟在我后面”说完再起步
        self.greeted: list = []  # [问候的时间, x, y, 最后一次看到那里有人]
        self.watch: dict = {}  # 行人 key → 首次停留时间
        self.last_greet = -1e9
        self.back_fail = 0
        self.back_t = 0.0
        self.manual_t = self.fault_t = None
        self.clear_t = None
        self.unstood = None  # 从什么时候起没有站立
        self.noticed: dict = {}
        self.need_ok = False  # 摔倒等情况要店员确认才恢复
        self.locate_t, self.locate_n = -1e9, 0
        self.guess: tuple | None = None  # 重定位时用的估计位置
        self.last_pose = None  # 上次运行时最后知道的位置
        self.power, self.cold = power, False  # 本次开机的编号；cold：整机断过电，人多半已把它推回接待点
        self.doubt = ""  # 定位结果和估计差得远，等店员核对
        self.mover.bars = self._bars([])
        self.called: dict = {}
        self.troubles: dict = dict(ledger.get("troubles") or {})  # 机器人自己的毛病 → 工单号
        self.deaf = None
        self.fine_t = None
        self.battery_told = 0
        self.beat_t = -1e9
        self.volume = site.get("voice", {}).get("volume", 70)
        self.snapshot: dict = {}
        self._signal_state = None
        self.spoke: deque = deque()  # 最近几秒自己说过的话，用来认回声
        self.broken: dict | None = None  # 被打断、还没走完的带路
        self._ended = self._first = None  # 顾客说完的时刻；等着开口的那句回答
        self._heard_log: list = []
        self._recover()

    # ================= 启动与断电恢复 =================
    def _recover(self):
        """上次没有正常收尾，说明是断电或崩溃：补记中断，未完成订单继续有效。"""
        last = self.led.get("alive")
        if last and last.get("map") == self.site.get("map", {}).get("id"):
            self.last_pose = last.get("pose")  # 换过地图的话，旧坐标没有意义
            self.cold = last.get("power", self.power) != self.power
        if last and not last.get("clean"):
            gap = round(self.wall() - last["ts"], 1)
            open_ = self.led.db.execute("select id from session where ended is null").fetchall()
            for r in open_:
                self.led.db.execute("update session set ended=?,outcome=? where id=?", (last["ts"], '{"result": "断电中断"}', r["id"]))
            self.led.event("power_back", gap=gap, sessions=len(open_), orders=len(self.led.orders(("confirmed", "paid"))), mode=last.get("mode"))
            walk = self.led.events(("nav_start", "nav_end"), limit=1)
            if walk and walk[0]["kind"] == "nav_start":
                self.mover.adopt(walk[0]["task"])
        self.led.event("boot", version=self.version, kb=self.kb.version, demo=self.kb.demo)
        self.led.sync_stock(self.kb)

    def close(self, clean=True):
        if self.mover.active:
            self.mover.cancel("程序退出")
        if self.visit:
            self._end("shutdown", go=False)
        self._beat(clean)
        self.led.event("shutdown", clean=clean)

    # ================= 主循环 =================
    def step(self):
        for ev in [*self.robot.poll(), *self.voice.poll()]:
            if not (self.setup and self.setup.on(ev)):
                self.handle(ev)
        if self.setup:
            self.setup.tick()
        if self.voice.speaking and (not self.spoke or self.spoke[-1][1] != self.voice.text or self.now() - self.spoke[-1][0] > 1):
            self.spoke.append((self.now(), self.voice.text))
        self._drain()
        self._guard()
        job = self.mover.tick()
        if job:
            self._moved(job)
        if self.skills:
            self.skills.tick()
        self._gate()
        self._left()
        getattr(self, "_in_" + self.mode, lambda: None)()
        self._desk()
        self._signal()
        if self.now() - self.beat_t >= 30:
            self._beat()

    def handle(self, ev: dict):
        kind = ev["type"]
        if kind == "nav":
            self.mover.on_nav(ev["task"], ev["status"])
        elif kind == "begin":
            if self._first and ev["token"] == self._first[0]:
                self.led.event("latency", self._sid, s=round(self.now() - self._first[1], 2))
                self._first = None
        elif kind == "spoken":
            if self.gate and ev["token"] == self.gate["token"]:
                self.gate["at"] = self.now()
            if not ev["ok"] and not ev.get("cut"):
                self.led.event("speech_failed", token=ev["token"])
            if self.visit:
                self.visit.active = self.now()
        elif kind == "heard":
            texts = ev.get("texts") or [ev["text"]]
            text, conf, which = choose(self.kb.nlu, texts, expect=self.dialog.expect)
            if len(texts) > 1:
                self.led.event("asr", self._sid, texts=texts, pick=which, conf=conf, snr=ev.get("snr"), play=ev.get("play"), ms=ev.get("ms"))
            self._ended = ev.get("ended")
            self.hear(text, near=ev.get("near", True), tts=ev.get("play", False), conf=conf, ms=ev.get("ms"), began=ev.get("began"))
            self._ended = None
        elif kind == "vad":
            if self.visit and ev["on"]:
                self.visit.active = self.now()  # 顾客正在说话，别抢话
        elif kind == "mic":
            self.led.event("mic", ok=ev["ok"])
            self.deaf = not ev["ok"]
            if self.deaf:
                self._trouble("mic", "收不到麦克风声音，机器人暂时听不见，请用手机台或重启交互程序", self._here() or "", True)
        elif kind == "touch":
            self._touched()
        elif kind == "log":
            self.led.event(ev["kind"], **ev.get("data", {}))

    def _touched(self):
        """摸头：走路时立刻停下，再摸一次继续；平时当作叫了一声。"""
        self.led.event("touch", self._sid, mode=self.mode, moving=self.mover.active)
        if self.mover.active:
            if "touch" in self.mover.job.hold:
                self.mover.resume("touch")
                self.say("好的，继续走。", cut=True, kind="控制")
            else:
                self.gate = None
                self.mover.pause("touch")
                self.say("我停下了。再摸一下头就继续走。", cut=True, kind="控制")
        elif self.voice.speaking:
            self.voice.hush()
        elif self.mode == "idle" and not self.visit:
            self._open("touch")
            self.say("我在呢，想看衣服还是找地方？", kind="迎宾")

    def _set(self, mode, why=""):
        if mode != self.mode:
            self.led.event("mode", self._sid, was=self.mode, now=mode, seconds=round(self.now() - self.mode_t, 1), why=why)
            self.mode, self.mode_t = mode, self.now()

    @property
    def _sid(self):
        return self.visit.sid if self.visit else None

    def _beat(self, clean=False):
        s = self.robot.state
        self.beat_t = self.now()
        self.led.put("alive", {"ts": self.wall(), "mode": self.mode, "clean": clean, "pose": self.last_pose, "map": self.site.get("map", {}).get("id"), "power": self.power})
        self.led.event("beat", mode=self.mode, battery=s.battery, at=self.dialog.here if self.visit else self._here())

    # ================= 说话 =================
    def say(self, text, cut=False, kind=""):
        self.token += 1
        if self._ended is not None:  # 回答顾客的第一句，记下从说完到开口用了多久
            self._first, self._ended = (self.token, self._ended), None
        self.voice.say(spoken(text), self.token, cut=cut)
        self.led.event("said", self._sid, text=text, topic=kind)
        return self.token

    def _nav_say(self, text, key=""):
        if key == "thanks" and self.voice.speaking:
            return
        self.say(text, kind="带路")

    def _nav_log(self, kind, **kw):
        self.led.event(kind, self._sid, **kw)

    def _gesture(self, name):
        """有人贴得很近时不挥手臂。走路时不做动作。"""
        if not name or self.mover.active:
            return
        if any(p.distance < 0.7 for p in self._people()):
            self.led.event("gesture_skipped", self._sid, name=name, why="有人太近")
            return
        self.robot.gesture(name)

    def _people(self):
        s = self.robot.state
        return s.people if self.now() - s.people_t < 1.0 else []

    def _signal(self):
        key = self.mode if not self.quiet else "closed"
        if key != self._signal_state:
            self._signal_state = key
            self.robot.face(FACE.get(key, "smile"))
            self.robot.light(LIGHT.get(key, "breathe"))

    # ================= 听到顾客说话 =================
    def hear(self, text: str, near=True, tts=False, conf=1.0, ms=None, call=False, began=None, **_):
        """near：近处说话；tts：机器人正在播报时听到的；call：叫了机器人的名字。"""
        text = (text or "").strip()
        if not text or self.mode in ("boot",):
            return
        m = self.dialog.read(text, fresh=not self.visit)
        named = call or any(n in text for n in (self.dialog.robot, "机器人"))
        urgent = m.has("emergency", "stop")
        if self.mover.active and not urgent and _MAYBE_STOP.search(m.text):
            # 走路时听到“听一下、林一下”这类短句，多半是“停一下”。停错了无妨，漏停不行
            m.intents.insert(0, "stop")
            urgent = True
        if self._echo(text) and not urgent:
            self.led.event("ignored", self._sid, text=text, why="自己的回声")
            return
        if tts and conf < 0.75 and not (urgent or named):
            # 自己正在说话，两个识别器又对不上：没有实在内容就当是没消干净的回声。“好”也不算数，免得误出发
            r = self.kb.nlu.parse(text)
            if not (r.intents or r.skus or r.places or r.topics or r.slots):
                self.led.event("ignored", self._sid, text=text, why="播报时的残音")
                return
        aside = m.has("aside")  # 同伴之间说话，听懂了也不搭腔
        useful = not m.empty and not aside and (m.intents or m.skus or m.places or m.slots or m.topics or m.yes or m.no or (m.soft and self.dialog.expect))
        if self.quiet and not (named or urgent):
            return
        if not self.visit:
            # 没在接待时，旁人聊天不插话：叫了名字，或人就在面前说店里的事，或近处明确在问路、找人、问价
            front = near and any(p.distance < 2.2 for p in self._people())
            about = bool(m.places or m.skus or m.slots.get("category"))
            asks = m.has("where", "guide", "price", "fitting", "recommend", "pay", "order", "stock") and about
            asks = asks or m.has("staff", "style_test", "help", "greet", "hours", "coupon", "tour", "lost", "worry") or (about and len(m.text) <= 6)
            if not (named or m.has("emergency") or (near and asks) or (front and useful)):
                self.led.event("ignored", text=text, why="没有对机器人说")
                return
            if not (useful or named):
                return
            self._open("voice")
        elif not useful and not named and (aside or not near or self.mover.active):
            self.led.event("ignored", self._sid, text=text, why="像是在跟别人说话" if aside else "行走中或远处的闲聊")
            return
        v = self.visit
        v.heard = v.active = self.now()
        v.turns += 1
        v.prompted = 0
        v.ease = False
        self.led.event("heard", self._sid, text=text, plain=m.text, dialect=m.dialect, fixes=[f"{a}→{b}" for a, b in m.fixes], ms=ms, conf=round(conf, 2))
        if self.mover.active and self._while_moving(m):
            return
        if v.tour_t is not None and (m.has("go_on") or m.yes):
            v.tour_t = None
            self._next_stop()
            return
        self._answer(self._think(text), ms)

    def _echo(self, text) -> bool:
        """识别结果的读音和自己刚才说的话高度重合，是回声。按读音比，识别错字也认得出。"""
        now = self.now()
        if self.voice.speaking:
            self.spoke.append((now, self.voice.text))
        while self.spoke and now - self.spoke[0][0] > 3:
            self.spoke.popleft()
        a = syllables(clean(text))
        if len(a) < 3:
            return False
        for mine in {t for _, t in self.spoke if t}:
            b = "".join(f"[{x}]" for x in syllables(clean(mine)))
            grams = [f"[{x}][{y}]" for x, y in zip(a, a[1:])]
            if sum(g in b for g in grams) >= 0.7 * len(grams):
                return True
        return False

    def _while_moving(self, m) -> bool:
        """边走边说：停、继续、不去了直接执行；其他问题照常回答，不影响行走。"""
        back = self.mode == "back"
        if m.has("stop", "wait") or (m.no and not self.dialog.expect):
            if back:
                self.mover.cancel("顾客叫停")
                self._set("talk", "返程被叫住")
                self.say("好的，我在这里。您需要什么？", cut=True)
                return True
            self.mover.pause("customer")
            self.say("好的，我停下了。要接着走就说继续。", cut=True, kind="控制")
            self.gate = None
            return True
        if back:
            self.mover.cancel("途中有顾客需要帮助")
            self._set("talk", "返程中接待")
            self.dialog.here = self._here() or "way"
            return False
        if m.has("go_on") or (m.yes and "customer" in self.mover.job.hold):
            self.mover.resume("follow")
            self.say("好的，咱们继续。" if self.mover.resume("customer") else "好的，请跟紧我。", cut=True, kind="控制")
            return True
        if m.has("cancel_guide"):
            self.visit.tour = []
            self.gate = None
            self.mover.cancel("顾客不去了")
            self.say("好的，那我们就停在这里。还需要什么？", cut=True, kind="控制")
            return True
        if re.search(r"还有多远|多久能到|到了没|快到了吗|还要多久", m.text):
            p = self.robot.state.pose
            left = self.mover.job.plan.left(p.x, p.y) if p else 0
            self.say(f"快到了，还有{max(1, round(left))}米左右。", cut=True, kind="带路")
            return True
        return False

    def _think(self, text) -> Reply:
        """对话层万一出错也不能影响行走和安全：记下来，请店员帮忙，会话继续。"""
        try:
            return self.dialog.hear(text)
        except Exception as e:
            import traceback

            self.led.event("dialog_error", self._sid, text=text, why=f"{type(e).__name__}: {e}"[:200], where=traceback.format_exc()[-400:])
            self.dialog.expect = None
            return Reply("不好意思，这个问题我没处理好。我请店员过来帮您。", "ticket", "转人工", mood="sorry").act("ticket", kind="转人工", detail=f"机器人没答上：{text}", place=self._here() or "")

    # ================= 执行回答 =================
    def _answer(self, r: Reply, ms=None):
        v = self.visit
        v.topics.append(r.topic)
        self.led.event("answer", self._sid, reply=r.kind, topic=r.topic, skus=r.skus, asked=getattr(getattr(r, "meaning", None), "raw", ""), acts=[a["act"] for a in r.do])
        if any(a["act"] == "order" for a in r.do):
            r = self._place_order(r, next(a for a in r.do if a["act"] == "order"))
        for a in r.do:
            if a["act"] == "ticket":
                self._ticket(a["kind"], a["detail"], a.get("place") or self.dialog.here, a.get("urgent", False))
        token = self.say(r.text, cut=True, kind=r.topic) if r.text else None
        if r.mood in ("sorry", "serious"):
            self.robot.face(r.mood)
        self._gesture(r.gesture)
        for a in r.do:
            act = a["act"]
            if act == "guide":
                v.tour = []
                self._lead(a["point"], a.get("sku"), a.get("then", ""), token)
            elif act == "halt":
                v.tour = []
                self.gate = None
                if self.mode == "lead":
                    self._set("talk", a.get("why", "碰到人"))
                self.mover.cancel(a.get("why", "碰到人"), "interrupted")
            elif act == "tour":
                v.tour = list(a["stops"])
                self._next_stop(token)
            elif act == "volume":
                self.volume = max(20, min(100, self.volume + a["delta"]))
                self.robot.volume(self.volume)
            elif act == "end":
                self._end("bye")
            elif act == "ease":
                v.ease = True
            elif act == "nudge":
                self._ticket(a["what"], f"取货码 {self.dialog.order['code']}" if self.dialog.order else "顾客说已经付款", self.dialog.here, True)
            elif act == "cancel":
                o = self.led.order_by_code(a["code"])
                if o:
                    self.led.move_order(o["id"], "cancelled", "顾客")
            elif act == "point" and a.get("side"):
                self._gesture("point_" + a["side"])
        if r.kind == "arrived" and self.site["points"].get(self.dialog.here, {}).get("private"):
            v.ease, v.wait_until = True, self.now() + self.cfg["fitting_wait"]

    def _place_order(self, r, a):
        order, why = self.led.create_order(self._sid, a["lines"], a["total"], a["discount"], a["promo"])
        done = self.dialog.ordered(order, why)
        if order:
            self.visit.orders.append(order["id"])
            names = "、".join(f"{x['name']}{x['size'] if x['size'] != '均码' else ''}×{x['qty']}" for x in a["lines"])
            self._ticket("备货", f"取货码 {order['code']}：{names}，应付{order['due']}元", "cashier" if "cashier" in self.site["points"] else self.dialog.here, False)
        return done

    def _ticket(self, kind, detail, place="", urgent=False, session=None):
        name = self.site["points"].get(place, {}).get("name", place)
        tid = self.led.open_ticket(kind, detail, name, urgent, session or self._sid)
        self.called.setdefault(tid, 0)
        return tid

    def _trouble(self, key, detail, place="", urgent=False):
        """机器人自己的毛病：开工单。好了由 _mended 自己办结，免得还在喊店员。"""
        old = self.troubles.get(key)
        if old and any(t["id"] == old and t["detail"] == detail for t in self.led.tickets()):
            return
        self._solved(key, "情况有变，另开了工单")
        self.troubles[key] = self._ticket("设备问题", detail, place, urgent)
        self.led.put("troubles", self.troubles)

    def _solved(self, key, how):
        tid = self.troubles.pop(key, None)
        if tid:
            self.led.move_ticket(tid, "done", ROBOT, how)
            self.led.put("troubles", self.troubles)

    def _mended(self):
        s, t = self.robot.state, self.now()
        self.fine_t = (self.fine_t or t) if s.health.level == "ok" else None
        good = {
            "mic": (self.deaf is False, "又收到声音了"),
            "fault": (self.mode not in ("fault", "boot"), "已恢复运行"),
            "locate": (s.slam == 3 and s.pose is not None and not self.locate_n, "已找回位置"),
            "doubt": (not self.doubt, "店员核对过位置"),
            "back": (self._here() == self.home, "已回到接待点"),
            "battery": (s.battery is not None and (s.charging or s.battery > self.cfg["battery_warn"] + 5), "电量已恢复"),
            "health": (self.fine_t is not None and t - self.fine_t > 30, "告警消失"),  # 告警会时有时无，稳住半分钟才算
        }
        for key in [k for k in self.troubles if good.get(k, (True, ""))[0]]:
            self._solved(key, good.get(key, (True, "已恢复"))[1])

    def _coupon(self, promo):
        p = self.kb.promos.get(promo)
        return self.led.issue_coupon(promo, self._sid, p.quota if p else 0)

    # ================= 会话开始与结束 =================
    def _open(self, source):
        self.dialog.reset()
        self.dialog.here = self._here() or self.home
        t = self.now()
        self.visit = Visit(self.led.open_session(source), source, t, active=t, seen=t)
        if self.mode in ("idle", "rest"):
            self._set("talk", source) if self.mode == "idle" else None

    def _end(self, result, go=True, say=""):
        v = self.visit
        if not v:
            return
        if say:
            self.say(say)
        self.led.close_session(v.sid, v.turns, {"result": result, "source": v.source, "seconds": round(self.now() - v.begun, 1), "topics": v.topics, "guided": v.guided, "guide_ok": v.guide_ok, "orders": v.orders})
        self.visit = None
        self.gate = self.broken = None
        self.watch.clear()
        for p in self._people():  # 刚服务完的人还没走远，不要马上又打招呼
            self._remember(p)
        if self.mode in ("talk", "lead") and go:
            self._settle(result)

    @property
    def mobile(self):
        """接待点和路线都标好了没有。没标好就是原地导购：口头指路，请店员带。"""
        return bool(self.site.get("nav", {}).get("enabled", True) and self.home in self.router.points and self.router.edges)

    def _here(self):
        if not self.mobile:
            return self.home
        p = self.robot.state.pose
        return self.router.at(p.x, p.y) if p else None

    def _reach(self, point):
        """现在能不能自己走到这个点位。电量低到该换电池时不再接新的带路，改口头指路。"""
        p = self.robot.state.pose
        return bool(p and not self.battery_rest and (self.mover.active or not self.mover.blockers()) and self.router.reach(p.x, p.y, point))

    def _bars(self, tickets):
        out = [] if self.mobile else ["还没有标好路线"]
        if any(x["kind"] == "安全隐患" for x in tickets):
            out.append("现场有安全隐患，等店员处理好")
        if self.doubt:
            out.append(self.doubt)
        return out

    def _settle(self, why=""):
        """没有顾客了：在接待点就待机，不在就回去。"""
        if not self.shop_open:
            self._set("closed", why)
        elif self._here() == self.home or self.mover.bars:
            self.back_fail = 0
            self._set("idle", why)
        elif self.mover.active:
            pass
        else:
            self._set("back", why)
            self.back_t = self.now() + 3

    # ================= 各状态 =================
    def _in_boot(self):
        s = self.robot.state
        if s.pose or self.now() - self.mode_t > 20:
            self._set("idle" if self.shop_open else "closed", "就绪" if s.pose else "没有定位，先做原地服务")
            if self.shop_open:
                self.say(f"{self.dialog.robot}准备好了，开始营业。")
            if s.pose and self._here() != self.home:
                self._settle("开机不在接待点")

    def _in_idle(self):
        if self.visit or self.quiet:
            return
        t = self.now()
        if t - self.last_greet < self.cfg["greet_gap"] or self.voice.speaking:
            return
        seen = set()
        for p in self._people():
            key = p.key or f"{round(p.x)}:{round(p.y)}"
            seen.add(key)
            if not self.cfg["greet_near"] < p.distance < self.cfg["greet_far"] or self._recent(p):
                self.watch.pop(key, None)
                continue
            speed = (p.vx**2 + p.vy**2) ** 0.5
            # 按当前方向走下去，最近会离我多远：擦身而过的不算走过来
            miss = abs(p.x * p.vy - p.y * p.vx) / speed if speed > 0.05 else 0.0
            coming = p.closing > 0.15 and miss < 0.8
            if speed > 0.4 and not coming:
                self.watch.pop(key, None)  # 路过的人不打扰
                continue
            since = self.watch.setdefault(key, t)
            if t - since >= (0.5 if coming else self.cfg["dwell_s"]):
                self._greet(p)
                return
        for k in [k for k in self.watch if k not in seen]:
            self.watch.pop(k)

    def _map_xy(self, p):
        import math

        q = self.robot.state.pose
        if not q:
            return p.x, p.y
        c, s = math.cos(q.yaw), math.sin(q.yaw)
        return q.x + p.x * c - p.y * s, q.y + p.x * s + p.y * c

    def _remember(self, p):
        self.greeted.append([self.now(), *self._map_xy(p), self.now()])

    def _recent(self, p):
        x, y = self._map_xy(p)
        return any((x - a) ** 2 + (y - b) ** 2 < 1.0 for _, a, b, _ in self.greeted)

    def _left(self):
        """问候过的位置空了几秒，说明上一位走了，下一位站到同一处也要问候。感知偶尔漏一两拍不算。"""
        if not self.greeted:
            return
        t, here = self.now(), [self._map_xy(p) for p in self._people()]
        for g in self.greeted:
            if any((x - g[1]) ** 2 + (y - g[2]) ** 2 < 1.5 for x, y in here):
                g[3] = t
        self.greeted = [g for g in self.greeted if t - g[3] < self.cfg["greet_left"] and t - g[0] < self.cfg["greet_same"]][-20:]

    def _greet(self, p):
        self.last_greet = self.now()
        self._remember(p)
        self._open("greet")
        hour = datetime.fromtimestamp(self.wall(), CN).hour
        part = "早上好" if hour < 11 else "中午好" if hour < 13 else "下午好" if hour < 18 else "晚上好"
        name, store = self.dialog.robot, self.dialog.store
        promo = next((f"今天{x.name}，" for x in self.dialog._promos() if not x.quota), "")
        line = self.rng.choice((
            f"{part}，欢迎光临{store}！我是{name}，想找什么可以直接告诉我。",
            f"您好，欢迎光临！我是{name}，可以帮您挑衣服、带路、查尺码。",
            f"{part}！{promo}想看外套、裙子还是鞋包？我来帮您找。",
        ))
        self.led.event("greet", self._sid, distance=round(p.distance, 2))
        self._gesture("wave")
        self.say(line, kind="迎宾")

    def _in_talk(self):
        v, t, c = self.visit, self.now(), self.cfg
        if not v:
            self._settle()
            return
        front = any(p.distance < 2.5 for p in self._people())
        if front:
            v.seen = t
        if self.voice.speaking:
            v.active = t
            return
        if self.dialog.expect and t - v.active > c["expect_ttl"]:
            self.dialog.expect = None
        if v.tour_t is not None and t - v.tour_t > c["tour_wait"]:
            v.tour_t = None
            self._next_stop()
            return
        if t < v.wait_until:
            return
        idle = t - v.active
        k = c["ease_factor"] if v.ease or v.wait_until else 1.0
        if v.source == "greet" and v.turns == 0:
            if idle > c["first_wait"] and v.prompted == 0 and front:
                v.prompted, v.active = 1, t
                self.say("想看衣服、问路，还是找店员？直接跟我说就行。", kind="迎宾")
            elif idle > c["second_wait"] or (not front and idle > 4):
                self._end("no_reply")
            return
        if not front and idle > c["left_end"] * k and t - v.seen > 6:
            self._end("left")
        elif idle > c["silence_end"] * k:
            self._end("quiet", say="我先去忙啦，需要帮忙随时叫我。")
        elif idle > c["silence_ask"] * k and v.prompted == 0 and not v.ease:
            v.prompted = 1
            keep, v_active = self.dialog.expect, v.active
            self.say("还有什么想看的吗？", kind="询问")
            self.dialog.expect, v.active = keep, v_active

    def _in_lead(self):
        v = self.visit
        if not self.mover.active and not self.gate:
            self._set("talk", "带路结束")
        if v:
            v.active = v.seen = self.now()

    def _in_back(self):
        if self.visit or self.mover.active or self.now() < self.back_t:
            return
        if self.battery_rest and "charge" in self.site["points"] and self._here() == "charge":
            self._set("rest", "到达换电点")
            return
        goal = "charge" if self.battery_rest and "charge" in self.site["points"] else self.home
        if self._here() == goal:
            self._settle("已在接待点")
            return
        job, why = self.mover.go(goal, purpose="返回")
        if not job:
            self._back_failed(why)

    def _back_failed(self, why):
        self.back_fail += 1
        self.back_t = self.now() + 15 * self.back_fail
        self.led.event("back_failed", why=why, times=self.back_fail)
        if self.back_fail >= self.cfg["back_retry"]:
            self._trouble("back", f"机器人停在{self._name(self._here())}，回不了接待点：{why}。请清开通道或推回接待点", self._here() or "", True)
            self.back_fail = 0
            self.back_t = self.now() + 120
            self._set("idle", "原地服务，等待协助")

    def _in_rest(self):
        s = self.robot.state
        if s.battery is not None and s.battery >= self.cfg["battery_ok"] and not s.charging:
            self.battery_told = 0
            self._set("idle", "电量恢复")
            self.say("我充好电啦，继续为您服务。")
            self._settle("换电完成")

    @property
    def battery_rest(self):
        b = self.robot.state.battery
        return b is not None and b <= self.cfg["battery_rest"]

    # ================= 带路 =================
    def _lead(self, point, sku, then, token):
        """先把“请跟在我后面”说完，再起步。"""
        self.gate = {"token": token, "at": None, "since": self.now(), "point": point, "sku": sku, "then": then}
        self._set("lead", self._name(point))

    def _name(self, pid):
        return self.site["points"].get(pid, {}).get("name", "途中") if pid else "途中"

    def _gate(self):
        g = self.gate
        if not g or (g["at"] is None and self.now() - g["since"] < self.cfg["lead_delay"] + 6):
            return
        self.gate = None
        v = self.visit
        if not v:
            return
        if self.mover.active:
            self.mover.cancel("改去别处", "changed")
            self.gate = g
            g["since"], g["at"] = self.now(), None
            return
        if self._here() == g["point"]:
            self._arrive(g["point"], g["sku"], g["then"])
            return
        job, why = (None, "电量低，要先换电池") if self.battery_rest else self.mover.go(g["point"], follow=True, purpose="带路")
        self.lead_info = g
        if job:
            v.guided += 1
            return
        self.led.event("guide_refused", self._sid, goal=g["point"], why=why)
        self._cannot(g, why)

    def _cannot(self, g, why):
        """走不了也要把顾客送到：口述路线 + 叫店员。"""
        p = self.site["points"][g["point"]]
        self._ticket("转人工", f"请带顾客去{p['name']}（机器人：{why}）", self._here() or "", False)
        self._set("talk", "改为口头指引")
        self.dialog.expect = None
        self.say(f"我这会儿不方便走过去。{p['name']}在{p.get('say') or '店里'}，我已经请店员过来带您。", kind="带路")

    def _moved(self, job):
        """一段路走完了，按真实结果说话。"""
        v, g = self.visit, getattr(self, "lead_info", None) or {}
        ok = job.outcome in ("arrived", "near")
        if job.purpose == "试走":
            self.setup.walked(job)
            return
        if job.purpose == "返回":
            if ok:
                self.back_fail = 0
                if self.mode == "back":
                    self._set("rest" if job.goal == "charge" else "idle", "回到接待点")
            elif self.mode == "back" and job.outcome in ("failed", "interrupted"):
                self._back_failed(job.why)
            return
        if not v:
            if self.mode == "lead":
                self._settle("带路结束")
            return
        if ok:
            v.guide_ok += 1
            self._arrive(job.goal, g.get("sku"), g.get("then", ""), near=job.outcome == "near")
        elif job.outcome == "lost":
            self.say("看来您先去别处逛了，我先回门口，需要时再叫我。", kind="带路")
            self._end("lost")
        elif job.outcome == "failed":
            self._cannot(g or {"point": job.goal}, job.why)
        elif job.outcome == "runaway":
            self._fault("停止请求没有生效", ("runaway",))
        elif job.outcome == "changed":
            pass
        elif job.outcome == "interrupted":
            self.broken = {"point": job.goal, "sku": g.get("sku"), "then": g.get("then", ""), "at": self.now()}
            if self.mode == "lead":  # 不是接管也不是停机，而是电量、过温这类原因走不了
                self._cannot(self.broken, job.why)
        elif self.mode == "lead":
            self.dialog.here = self._here() or "way"
            self._set("talk", job.why)

    def _take_up(self, say=""):
        """被接管或故障打断的那段路，恢复后接着办：已经到了就直接讲解，没到就问要不要继续。"""
        g, self.broken = self.broken, None
        if not self.visit or not g or self.now() - g["at"] > 240:
            if say:
                self.say(say, kind="故障")
            return
        self.visit.active = self.now()
        if self._here() == g["point"]:
            if say:
                self.say(say, kind="故障")
            self.led.event("take_up", self._sid, goal=g["point"], how="已经在目的地")
            self._arrive(g["point"], g["sku"], g["then"])
            return
        self.led.event("take_up", self._sid, goal=g["point"], how="询问是否继续")
        self.dialog.expect = {"kind": "guide", "point": g["point"], "sku": g["sku"], "then": g["then"]}
        self.say(f"{say}刚才去{self._name(g['point'])}的路还没走完，要接着带您过去吗？", kind="带路")

    def _arrive(self, point, sku, then, near=False):
        v = self.visit
        self._set("talk", "到达" + self._name(point))
        r = self.dialog.arrived(point, sku, then)
        if near:
            r.text = "前面有人，我们先停在这里。" + r.text
        if v.tour:
            r.text += "想接着往下逛就说继续。"
            v.tour_t = self.now()
        elif v.tour_t is None and getattr(v, "touring", False):
            r.text += "这一圈就到这里啦。"
            v.touring = False
        self._answer(r)

    def _next_stop(self, token=None):
        v = self.visit
        if not v.tour:
            return
        v.touring = True
        stop = v.tour.pop(0)
        if token is None:
            token = self.say(f"好的，下一站{self._name(stop)}，请跟我来。", cut=True, kind="路线推荐")
        self._lead(stop, None, "", token)

    # ================= 健康、接管、电量 =================
    def _guard(self):
        s, t, c = self.robot.state, self.now(), self.cfg
        remote = s.source not in OWN
        if remote and self.mode != "manual":
            self.manual_t = t
            self.gate = None
            self.mover.cancel("遥控接管", "interrupted")
            self.led.event("manual_on", self._sid, source=s.source, was=self.mode)
            self._set("manual", s.source)
            self.clear_t = None
        elif self.mode == "manual":
            if remote:
                self.clear_t = None
            elif self.clear_t is None:
                self.clear_t = t
            elif t - self.clear_t >= c["manual_back_s"]:
                self.led.event("manual_off", self._sid, seconds=round(t - self.manual_t, 1))
                self._set("talk" if self.visit else "idle" if self.shop_open else "closed", "人工接管结束")
                if self.visit:
                    self._take_up()
                else:
                    self._settle("人工接管结束")
        # 站立之外的模式短暂出现是正常切换，持续几秒才算没站好
        if s.mode and s.mode not in WALKABLE and not remote:
            self.unstood = self.unstood if self.unstood is not None else t
        else:
            self.unstood = None
        limp = self.unstood is not None and t - self.unstood > 4 and self.mode not in ("boot", "closed")
        bad = s.health.level == "stop" or s.body in (2, 3, 6) or limp
        if bad and self.mode != "fault":
            text = s.health.text if s.health.level == "stop" else "机器人摔倒了" if s.body in (2, 3, 6) else f"机器人没有站立（{s.mode}），请扶稳后让它站起来"
            self._fault(text, s.health.codes, need_ok=s.body in (2, 3, 6))
        elif s.health.level in ("warn", "hot", "nowalk") and t - self.noticed.get(s.health.text, -1e9) > 1800:
            self.noticed[s.health.text] = t
            self.led.event("health", level=s.health.level, text=s.health.text, codes=list(s.health.codes))
            self._trouble("health", f"机器人提醒：{s.health.text}" + ("，暂时只做原地服务" if s.health.level != "warn" else ""), self._here() or "", s.health.level == "nowalk")
        elif self.mode == "fault":
            if bad or self.need_ok:
                self.clear_t = None
            elif self.clear_t is None:
                self.clear_t = t
            elif t - self.clear_t >= c["fault_clear_s"]:
                self._recovered("自动恢复")
        if s.slam == 3 and s.pose and not self.locate_n:
            self.last_pose = [round(s.pose.x, 3), round(s.pose.y, 3), round(s.pose.yaw, 4)]
        held = self.mover.job.hold.get("locate") if self.mover.active else None
        walking = held is not None and t - held > 1.5  # 走到一半丢了，已经停住。人没动，就按刚才的位置找
        lost = s.slam != 3 and (walking or self.mode in ("idle", "talk") or (self.mode == "boot" and t - self.mode_t > 3))
        if lost and (walking or not self.mover.active) and self.site.get("map", {}).get("id"):
            wait = (0, 8, 40, 90)[min(self.locate_n, 3)] if walking else (0, 15, 40, 90)[min(self.locate_n, 3)]
            if t - self.locate_t > wait and self.locate_n < 6:
                self.locate_t = t
                self.locate_n += 1
                self._locate(self.locate_n, walking)
                if self.locate_n == 3:
                    self._trouble("locate", "机器人找不到自己的位置，请推回接待点并面向店外", "", True)
        elif s.slam == 3 and self.locate_n and not (s.pose and s.pose.t < self.locate_t):  # 等到新的位置再核对
            p, g = s.pose, self.guess
            off = round(p.to(g[0], g[1]), 2) if p and g else None
            self.led.event("relocalized", times=self.locate_n, seconds=round(t - self.locate_t, 1), off=off)
            self.locate_n, self.locate_t, self.cold = 0, -1e9, False
            if off is not None and off > self.cfg["locate_doubt"]:
                self.doubt = "定位结果和预想差得较远，请店员在手机上核对"
                self._trouble("doubt", f"机器人觉得自己在{self._name(self._here())}，和上次的位置差 {off} 米。请核对，对就点“位置正确”，不对就重新定位", self._here() or "", True)
        self._battery(s, c)

    def _locate(self, n, walking=False):
        """第一次按最后知道的位置找，不行再按接待点、建图起点找；整机断过电就先按接待点找。走在半路上只按最后的位置找。"""
        home = self.site["points"][self.home]
        tries = [self.last_pose, [home["x"], home["y"], home.get("yaw", 0.0)] if home.get("x") is not None else None, None]
        if self.cold:
            tries[0], tries[1] = tries[1], tries[0]
        tries = [g for i, g in enumerate(tries) if g is None or g not in tries[:i]]
        if len(tries) > 1 and tries[0] is None:
            tries = tries[1:]
        self.guess = self.last_pose if walking and self.last_pose else tries[(n - 1) % len(tries)]
        self.led.event("relocalize", times=n, guess=self.guess)
        self.robot.relocalize(self.guess)

    def _battery(self, s, c):
        b = s.battery
        if b is None or self.mode in ("boot", "closed", "manual", "fault"):
            return
        if s.charging or b > c["battery_warn"] + 5:
            self.battery_told = 0
        elif b <= c["battery_rest"] and self.battery_told < 2:
            self.battery_told = 2
            self._trouble("battery", f"电量 {b}%，请马上更换电池", self._here() or "", True)
        elif b <= c["battery_warn"] and self.battery_told < 1:
            self.battery_told = 1
            self._trouble("battery", f"电量 {b}%，请准备更换电池", self._here() or "", False)
        if b <= c["battery_rest"] and self.mode == "idle" and not self.visit:
            self._set("back" if "charge" in self.site["points"] and self._here() != "charge" else "rest", "低电量")
            self.back_t = self.now()

    def _fault(self, text, codes=(), need_ok=False):
        self.fault_t, self.clear_t, self.need_ok = self.now(), None, need_ok
        self.gate = None
        self.mover.cancel(text, "interrupted")
        self.led.event("fault_on", self._sid, text=text, codes=list(codes), was=self.mode)
        self._trouble("fault", f"机器人停机：{text}", self._here() or "", True)
        self._set("fault", text)
        self.say("请大家先不要靠近我，店员马上来处理。" if need_ok else "我需要检查一下，请稍等，店员马上过来。", cut=True, kind="故障")

    def _recovered(self, how):
        self.led.event("fault_off", self._sid, seconds=round(self.now() - (self.fault_t or self.now()), 1), how=how)
        self.need_ok = False
        self._set("talk" if self.visit else "idle" if self.shop_open else "closed", how)
        if not self.shop_open:
            return
        if self.visit:
            self._take_up("我恢复好了。" if self.broken else "我恢复好了，继续为您服务。")
        else:
            self.say("我恢复好了，继续为您服务。", kind="故障")
            self._settle(how)

    # ================= 工单与订单跟进 =================
    def _desk(self):
        t = self.now()
        if int(t * 2) == getattr(self, "_desk_t", None):
            return
        self._desk_t = int(t * 2)
        self._hazards()
        self._mended()
        for x in self.led.tickets(("open",)):
            n = self.called.get(x["id"], 0)
            steps = self.cfg["ticket_call"]
            if x["urgent"] and n < len(steps) and self.wall() - x["created"] > steps[n]:
                self.called[x["id"]] = n + 1
                self.led.event("ticket_call", x["session"], ticket=x["id"], times=n + 1)
                if not self.voice.speaking:
                    self.say("请附近的店员过来一下，这里需要帮忙。", kind="呼叫店员")
        if int(t) % 20 == 0:
            for o in self.led.expire_orders(self.cfg["order_minutes"]):
                if self.dialog.order and self.dialog.order["id"] == o["id"]:
                    self.dialog.order = {**self.dialog.order, "state": "expired"}
        if int(t) % 2 == 0:
            self.snapshot = self._snap()

    def _hazards(self):
        """地上有水、有碎玻璃这类隐患，店员处理好之前机器人不自己走。"""
        had, self.mover.bars = bool(self.mover.bars), self._bars(self.led.tickets())
        if self.mover.bars and self.mode == "back":
            self.mover.cancel(self.mover.bars[0])
            self._set("idle", f"{self.mover.bars[0]}，原地服务")
        elif had and not self.mover.bars:
            self.led.event("hazard_clear")
            if self.mode == "idle" and not self.visit:
                self._settle("可以走了")
            elif self.mode == "talk" and self.broken:
                self._take_up("那边已经处理好了。")

    def _order_moved(self, order):
        """店员点了收款或交付：如果是眼前这位顾客，当面告诉他。"""
        mine = self.visit and order["id"] in self.visit.orders
        if mine:
            self.dialog.order = order
            self.visit.active = self.now()
        code = " ".join(order["code"])
        if order["state"] == "paid":
            self.say(f"收款{yuan(order['due'])}已确认，取货码{code}。店员正在备货，请核对款式和尺码后取走。", kind="下单")
        elif order["state"] == "delivered" and mine:
            self.say("商品已经交给您啦，谢谢光临，欢迎下次再来！", kind="下单")
            self._gesture("bye")
        elif order["state"] == "cancelled" and mine:
            self.say("这张订单已经取消。", kind="下单")

    # ================= 店员操作 =================
    def call(self, name: str, wait=4.0, **args):
        """给网页线程用：把操作交给决策线程执行并等结果。"""
        box: dict = {}
        done = threading.Event()
        self.inbox.put((name, args, box, done))
        if not done.wait(wait):
            return {"ok": False, "why": "机器人程序没有响应"}
        return box

    def _drain(self):
        while True:
            try:
                name, args, box, done = self.inbox.get_nowait()
            except queue.Empty:
                return
            try:
                fn = getattr(self, "staff_" + name, None)
                out = fn(**args) if fn else {"ok": False, "why": "不支持的操作"}
                box.update({"ok": True} if out is None else out)
            except Exception as e:  # 店员输错不能影响机器人运行
                box.update({"ok": False, "why": str(e)})
                self.led.event("staff_error", name=name, why=str(e))
            done.set()
            self.snapshot = self._snap()

    def staff_order(self, oid, state, who="", note=""):
        ok, why = self.led.move_order(int(oid), state, who, note)
        if ok:
            self._order_moved(self.led.order(int(oid)))
            for x in self.led.tickets(("open", "taken")):
                code = self.led.order(int(oid))["code"]
                if x["kind"] in ("备货", "收款核对") and code in x["detail"] and state in ("delivered", "cancelled") or (x["kind"] == "收款核对" and state == "paid"):
                    self.led.move_ticket(x["id"], "done", who, STATE_NAME[state])
        return {"ok": ok, "why": why}

    def staff_ticket(self, tid, state, who="", result=""):
        ok = self.led.move_ticket(int(tid), state, who, result)
        if ok and state == "taken" and self.visit:
            t = self.led.db.execute("select * from ticket where id=?", (int(tid),)).fetchone()
            if t["session"] == self.visit.sid and t["kind"] not in ("备货",) and not self.voice.speaking:
                self.visit.active = self.now()
                self.say("店员已经接到，马上过来。", kind="转人工")
        return {"ok": ok, "why": "" if ok else "这张单已经处理过"}

    def staff_pause(self, who=""):
        self.gate = None
        ok = self.mover.pause("staff")
        self.led.event("staff_pause", self._sid, who=who, moving=ok)
        return {"ok": True, "why": "" if ok else "机器人本来就没有在走"}

    def staff_resume(self, who=""):
        j = self.mover.job
        if self.mover.active:
            for why in ("staff", "external", "customer", "follow", "touch"):
                if why in j.hold:
                    self.mover.resume(why)
        self.led.event("staff_resume", self._sid, who=who)
        if self.mode == "fault":
            s = self.robot.state
            if s.health.level == "stop" or s.body in (2, 3, 6):
                return {"ok": False, "why": s.health.text or "机器人还没有站好"}
            self._recovered(f"{who or '店员'}确认恢复")
        return {"ok": True}

    def staff_stop(self, who=""):
        """软件停车。真正的紧急情况用遥控器或无线急停。"""
        self.gate = None
        self.mover.cancel("店员停止", "cancelled")
        self.led.event("staff_stop", self._sid, who=who)
        self.voice.hush()

    def staff_go(self, point, who=""):
        if point not in self.site["points"]:
            return {"ok": False, "why": "没有这个点位"}
        if self.visit and self.mover.active:
            return {"ok": False, "why": "正在带顾客，请先停止"}
        job, why = self.mover.go(point, purpose="返回" if point == self.home else "调度")
        self.led.event("staff_go", self._sid, who=who, goal=point, why=why)
        if job:
            self._set("back" if point == self.home else "lead", "店员调度")
        return {"ok": bool(job), "why": why}

    def staff_quiet(self, on, who=""):
        self.quiet = bool(on)
        self.led.event("staff_quiet", on=self.quiet, who=who)

    def staff_open(self, on, who=""):
        self.shop_open = bool(on)
        self.led.event("staff_open", on=self.shop_open, who=who)
        if on and self.mode == "closed":
            self._set("idle", "开始营业")
            self._settle("开始营业")
        elif not on:
            if self.visit:
                self._end("closed", go=False)
            self.mover.cancel("结束营业")
            self._set("closed", "结束营业")

    def staff_say(self, text, who=""):
        text = str(text).strip()[:120]
        if text:
            self.say(text, kind="店员喊话")
            self.led.event("staff_say", self._sid, who=who, text=text)

    def staff_volume(self, value, who=""):
        self.volume = max(20, min(100, int(value)))
        self.robot.volume(self.volume)

    def staff_locate(self, who="", point=""):
        """重新定位。point：机器人现在实际站在哪个点位，朝向要和标点时一致；不填就按上次的位置找。"""
        p = self.site["points"].get(point, {})
        if point and p.get("x") is None:
            return {"ok": False, "why": "这个点位还没标坐标"}
        if self.mover.active:
            return {"ok": False, "why": "机器人正在走，请先停下"}
        self.guess = [p["x"], p["y"], p.get("yaw", 0.0)] if point else self.last_pose
        self.locate_n, self.locate_t, self.doubt = 1, self.now(), ""
        self.robot.relocalize(self.guess)
        self.led.event("relocalize", who=who, point=point, guess=self.guess)

    def staff_place_ok(self, who=""):
        """店员核对过，机器人显示的位置和实际一致。"""
        self.doubt = ""
        self.led.event("staff_place_ok", who=who, at=self._here())

    def staff_site(self, site, who=""):
        """点位或路线改了，重新载入。对话中的资料一起更新。"""
        if self.mover.active:
            return {"ok": False, "why": "机器人正在走，请先停下"}
        if not any(p.get("kind") == "home" for p in site["points"].values()):
            return {"ok": False, "why": "要有一个接待点"}
        router = Router(site["points"], site["paths"], site.get("nav", {}).get("speed", 0.4))
        self.site = self.robot.site = site
        self.router = self.mover.router = router
        self.home = next(k for k, p in site["points"].items() if p.get("kind") == "home")
        self.kb = self.kb.with_site(site)
        self.dialog.update_kb(self.kb)
        self.mover.bars = self._bars(self.led.tickets())
        self.led.event("site_update", who=who, points=len(router.points), paths=len(router.edges))

    def staff_setup(self, op, who="", **args):
        if not self.setup:
            return {"ok": False, "why": "这台机器没有打开调试功能"}
        return self.setup.do(op, who, **args)

    def staff_skill(self, skill, args=None, who=""):
        """单独调用一个技能，返回编号；结果用编号来查。"""
        if not self.skills:
            return {"ok": False, "why": "技能包没有装上"}
        return self.skills.start(skill, args, who)

    def staff_stand(self, who=""):
        self.robot.stand()
        self.led.event("staff_stand", who=who)

    def staff_stock(self, sku, size, qty, who=""):
        if sku not in self.kb.items:
            return {"ok": False, "why": "没有这个款号"}
        self.led.set_stock(sku, size, None if qty in (None, "") else int(qty), who)

    def staff_coupon(self, code, who=""):
        ok, why = self.led.use_coupon(str(code).strip(), who)
        return {"ok": ok, "why": why}

    def staff_note(self, text, who=""):
        """人工介入、返工、异常说明，验收时要如实提供。"""
        self.led.event("staff_note", self._sid, who=who, text=str(text)[:300])

    def staff_finish(self, who=""):
        if self.visit:
            self.mover.cancel("店员结束接待")
            self._end("staff")

    def staff_remember(self, tokens):
        """网页登录凭证存进账本，机器人程序重启后店员不用重新登录。"""
        self.led.put("web_tokens", tokens)

    def staff_ask(self, text, who=""):
        """店员在手机上替顾客打字提问，等同于对机器人说话。"""
        self.hear(str(text)[:100], near=True, call=True)

    def staff_reload(self, kb=None, who="", fresh=False):
        """fresh：刚收到新的件数。哪怕和上次一模一样也以它为准，中间卖掉的可能已经补货。"""
        if kb is None:
            return {"ok": False, "why": "没有新资料"}
        if not kb.on_sale():
            return {"ok": False, "why": "新资料里没有上架商品，已保留旧资料"}
        old, self.kb = self.kb.version, kb
        self.dialog.update_kb(kb)
        self.led.sync_stock(kb, fresh)
        self.led.event("kb_update", was=old, now=kb.version, items=len(kb.on_sale()), issues=len(kb.issues), who=who)
        return {"ok": True, "version": kb.version, "issues": kb.issues[:50], "summary": kb.summary()}

    # ================= 看板快照 =================
    def _snap(self):
        s, v = self.robot.state, self.visit
        job = self.mover.job if self.mover.active else None
        return {
            "ts": self.wall(), "mode": self.mode, "mode_name": MODE_NAME.get(self.mode, self.mode), "quiet": self.quiet, "open": self.shop_open,
            "battery": s.battery, "charging": s.charging, "health": s.health.level, "health_text": s.health.text, "source": s.source,
            "pose": [round(s.pose.x, 2), round(s.pose.y, 2), round(s.pose.yaw, 2)] if s.pose else None, "located": s.slam == 3,
            "at": self._name(self._here()), "goal": self._name(job.goal) if job else "", "hold": list(job.hold) if job else [],
            "blockers": self.mover.blockers(), "doubt": self.doubt, "speaking": self.voice.text if self.voice.speaking else "", "volume": self.volume,
            "visit": {"id": v.sid, "turns": v.turns, "seconds": round(self.now() - v.begun)} if v else None,
            "kb": self.kb.version, "demo": self.kb.demo, "version": self.version,
            "speech": {n: bool(c.ready) for n, c in (("听声", getattr(self.voice, "ears", None)), ("播报", getattr(self.voice, "voice", None))) if c is not None},
        }
