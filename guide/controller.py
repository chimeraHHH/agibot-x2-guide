"""Session state machine. The only actuator supported here is a local simulation."""

from __future__ import annotations

from . import dialogue as d
from .facts import current, require
from .language import REJECT
from .navigation import MotionPort
from .shop import NOTE, Shop, say
from .tickets import Inbox

LOCKS = {
    "obstacle": "前方有障碍",
    "lost": "定位丢失",
    "offline": "模拟网络断开",
    "low": "模拟低电量",
    "manual": "人工接管",
    "lag": "顾客掉队",
    "fault": "模拟设备故障",
    "stale": "反馈超时",
    "restart": "重启待核对",
}


def blank():
    return {
        "sid": 0,
        "visitor": None,
        "phase": "idle",
        "offers": [],
        "selected": None,
        "basket": [],
        "slots": {},
        "clarifying": False,
        "pending": None,
        "nav": None,
        "unknown": False,
        "last_unknown": None,
        "choosing": None,
        "supplement": None,
    }


def initial(motion):
    return {
        **blank(),
        "serial": 0,
        "session_counter": 0,
        "t": 0,
        "pose": motion.at(),
        "locks": [],
        "waiting": [],
        "last_greeting": None,
        "next_task": 1,
    }


class Controller:
    def __init__(self, db, s, cfg, motion: MotionPort, single_turn=False):
        self.s = s
        self.meaning = {}
        self.layout = cfg["layout"]
        self.motion = motion
        self.shop = Shop(s, cfg, motion, single_turn)
        self.inbox = Inbox(db, s)

    def handle(self, req):
        op = req["cmd"]
        s = self.s
        if op == "presence":
            dwell = req.get("dwell_ms")
            require(type(dwell) is int and dwell >= 0, "需要非负驻足时长")
            guest = self.visitor(req)
            if dwell < 2000 or s["pose"]["node"] != "S0" or s["pose"]["edge"] or s["locks"]:
                return say("ignored", "未触发迎宾。")
            if s["sid"]:
                return self.enqueue(guest, None)
            if s["last_greeting"] is not None and s["t"] - s["last_greeting"] < 20:
                return say("ignored", "迎宾冷却中。")
            self.begin(guest)
            s["last_greeting"] = s["t"]
            return say("greet", "您好，欢迎来到 ANNA ABIGAL。需要问路，还是一起挑一套衣服？")
        if op == "say":
            text = req.get("text")
            require(
                isinstance(text, str) and 0 < len(text.strip()) <= 320, "请输入 1 至 320 个字符"
            )
            guest = self.visitor(req)
            if not s["sid"]:
                self.begin(guest)
            if guest != s["visitor"]:
                return self.enqueue(guest, text)
            result = self.respond(text.strip())
            if result["kind"] not in ("end", "dequeued"):
                s["unknown"] = result["kind"] == "unknown"
            return result
        if op in ("confirm", "resume", "pause", "cancel"):
            return self.control(op)
        if op == "tick":
            seconds = req.get("seconds", 1)
            require(type(seconds) is int and 1 <= seconds <= 3600, "模拟时间步长应为 1 至 3600 秒")
            if "at" in req:
                require(req["at"] == s["t"], "虚拟时间已变更")
            return self.step(seconds)
        if op == "fault":
            return self.fault(req.get("name"), req.get("active"))
        if op == "feedback":
            return self.feedback(req)
        if op == "receipt":
            return self.inbox.receipt(req)
        if op == "restart":
            if s["nav"]:
                return self.fault("restart", True)
            return say("restart", "已重新读取本地状态，没有待恢复的移动任务。")
        if op == "end":
            return self.end()
        if op == "reset":
            serial, sessions, next_task, t = (
                s["serial"],
                s["session_counter"],
                s["next_task"],
                s["t"],
            )
            pushed = self.inbox.reconnect()
            s.update(
                initial(self.motion),
                serial=serial,
                session_counter=sessions,
                next_task=next_task,
                t=t,
            )
            return say("reset", "已重置模拟位置和会话，历史与工单仍保留。", resent=pushed)
        raise ValueError("未知事件类型")

    def visitor(self, req):
        v = req.get("visitor", self.s["visitor"] or "A")
        require(isinstance(v, str) and 0 < len(v.strip()) <= 32, "请输入临时访客代号")
        return v

    def begin(self, guest):
        s = self.s
        s["session_counter"] += 1
        s.update(blank())
        s.update(sid=s["session_counter"], visitor=guest, phase="chat")

    def enqueue(self, guest, text):
        s = self.s
        if guest == s["visitor"] or any(q["guest"] == guest for q in s["waiting"]):
            return say("ignored", "该顾客已在服务或排队中。")
        require(len(s["waiting"]) < 20, "等候队列已满，请找店员")
        s["waiting"].append({"guest": guest, "text": text})
        return say("queued", "当前正在服务其他顾客，已为您排队。", visitor=guest)

    def end(self):
        s = self.s
        closed = s["sid"]
        stopped = self.stop()
        s.update(blank())
        if s["waiting"]:
            q = s["waiting"].pop(0)
            self.begin(q["guest"])
            return say(
                "dequeued",
                "已切换到下一位顾客，请重新确认需求。",
                closed=closed,
                queued_text=q["text"],
                stopped=stopped,
                visitor=q["guest"],
            )
        return say("end", "本次服务已结束，谢谢光临。", closed=closed, stopped=stopped)

    def stop(self):
        s = self.s
        job = s["nav"]
        s.update(nav=None, pending=None, phase="chat" if s["sid"] else "idle")
        return job["id"] if job else None

    def respond(self, raw):
        text = d.clean(raw)
        s = self.s
        if text in d.END:
            return self.end()
        if d.has(text, d.STOP) or text in ("不", "不要", "停", "否", "不对"):
            return self.control("cancel")
        if d.has(text, d.WAIT):
            return self.control("pause")
        if "人工接管" in text:
            return self.fault("manual", True)
        if d.has(text, REJECT):
            if s["nav"]:
                self.control("pause")
            s["pending"] = None
            if s["phase"] == "confirm":
                s["phase"] = "chat"
            s["last_unknown"] = raw
            return say("unknown", "该请求没有核实依据。需要我联系店员吗？")
        category = d.ticket_type(text)
        if not category and self.meaning.get("help"):
            # Require the visitor to confirm any implicit model-detected handoff.
            self.stop()
            s["last_unknown"] = raw
            return say("unknown", "需要我把这条需求转给店员吗？", semantic="询问转接")
        if "manual" in s["locks"]:
            return say("locked", "已由人工接管，等待交还控制。")
        if category or (s["unknown"] and text in d.CONFIRM):
            stopped = self.stop()
            s["phase"] = "handoff"
            detail = raw if category else s["last_unknown"]
            if category == "服务" and s["unknown"]:
                detail = s["last_unknown"]
            if category == "商品":
                wanted = d.constraints(text).get("category")
                chosen = d.find_sku(text, self.shop.index.values())
                options = [self.shop.index[x] for x in s["basket"]]
                if chosen:
                    s["selected"] = chosen["sku"]
                elif wanted:
                    s["selected"] = next(
                        (g["sku"] for g in options if g["category"] == wanted), None
                    )
                elif "试穿" in text and options:
                    s["selected"] = next((g["sku"] for g in options if g["category"] != "包"), None)
            return {**self.inbox.create(category or "服务", detail), "stopped": stopped}
        if s["nav"] and text in d.RESUME:
            return self.control("resume")
        if text in d.CONFIRM:
            return self.control("confirm")
        if s["nav"]:
            if not (
                d.has(text, d.MOVE) or d.has(text, ("改", "换", "想去", "想看", "想买", "返回"))
            ):
                return say("busy", "当前正在导引，可以说“暂停”“取消”或更换目的地。")
            cancelled = self.stop()
        else:
            cancelled = None
        answer = self.shop.answer(text, self.meaning)
        if answer["kind"] == "unknown":
            s["last_unknown"] = raw
        if cancelled:
            answer.update(stopped=cancelled, text="已停止原导引。" + answer["text"])
        return answer

    def control(self, action):
        s = self.s
        nav = s["nav"]
        if action == "cancel":
            return say("cancel", "已取消，保持当前位置。", stopped=self.stop())
        if action == "pause":
            if not nav:
                s["pending"] = None
                if s["phase"] == "confirm":
                    s["phase"] = "chat"
                return say("idle", "当前没有移动任务。")
            s["phase"] = "paused"
            return say("pause", "已暂停，确认后才继续。")
        if s["locks"] or not current(self.layout):
            reasons = "、".join(LOCKS[k] for k in s["locks"]) or "地图已过期"
            return say("locked", reasons + "，无法移动。")
        if action == "resume":
            if not nav or s["phase"] != "paused":
                return say("ignored", "没有可恢复的暂停任务。")
            if nav["map_id"] != self.layout["map_id"] or not self.shop.reachable(nav["target"]):
                return say("locked", "请重新核对路线和地图。")
            s["phase"] = "moving"
            return say("resume", "已确认，继续同一段导引。")
        if nav or s["phase"] != "confirm" or not s["pending"]:
            return say("clarify", "当前没有待确认路线，请先说明目的地。")
        target = s["pending"]
        path = self.motion.plan(s["pose"], target)
        if not path:
            self.stop()
            return say("locked", "没有可用的导引路线。")
        if s["selected"] and not (
            current(self.shop.cfg["catalog"]) and current(self.shop.index[s["selected"]])
        ):
            self.stop()
            return say("locked", "商品资料已过期，请重新选款。")
        s["nav"] = {
            "id": f"N{s['next_task']:05d}",
            "map_id": self.layout["map_id"],
            "target": target,
            "path": path,
            "started": s["t"],
        }
        s["next_task"] += 1
        s.update(phase="moving", pending=None)
        side = self.shop.nearby(path)
        return say(
            "start",
            "请跟我来，前往" + self.layout["points"][target]["name"] + "。" + side,
            target=target,
        )

    def fault(self, name, active):
        require(
            isinstance(name, str) and name in LOCKS and type(active) is bool, "故障类型或开关无效"
        )
        s = self.s
        if active == (name in s["locks"]):
            return say("ignored", "状态未变化。")
        if active:
            s["locks"].append(name)
            if s["nav"]:
                s["phase"] = "paused"
            if s["pending"]:
                s.update(pending=None, phase="chat")
            note = (
                "请通知现场人员核查。"
                if name in ("low", "fault", "lost", "stale", "restart")
                else ""
            )
            return say("lock", LOCKS[name] + "，已锁定移动。" + note, reason=name)
        s["locks"].remove(name)
        ids = self.inbox.reconnect() if name == "offline" else []
        msg = "已核对并解除此项限制。"
        if s["locks"]:
            msg += "还有其他限制，禁止移动。"
        elif s["nav"]:
            msg += "保持暂停，请确认后继续。"
        if ids:
            msg += f"已按原号补发 {len(ids)} 项，等待接单。"
        return say("clear", msg, reason=name, resent=ids)

    def step(self, seconds):
        s = self.s
        s["t"] += seconds
        expired, notify_current = self.inbox.expire()
        job = s["nav"]
        response = say("tick", "")
        if job and s["phase"] == "moving" and not s["locks"]:
            if not current(self.layout) or (
                s["selected"]
                and not (
                    current(self.shop.cfg["catalog"]) and current(self.shop.index[s["selected"]])
                )
            ):
                response = self.fault("stale", True)
            elif self.motion.advance(s["pose"], job, seconds):
                response = self.feedback(
                    {
                        "task": job["id"],
                        "map_id": job["map_id"],
                        "status": "FINISHED",
                        "stationary": True,
                        "time": s["t"],
                    }
                )
        if expired:
            if response["kind"] == "tick" and notify_current:
                response = say("timeout", "店员未在时限内确认，可按原工单号重发。")
            response["expired"] = expired
        return response

    def feedback(self, req):
        s = self.s
        job = s["nav"]
        if (
            not job
            or req.get("map_id") != job["map_id"]
            or req.get("task") != job["id"]
            or req.get("time") != s["t"]
        ):
            return say("ignored", "已忽略过时或不匹配的导航反馈。")
        status = req.get("status")
        if status == "FAILED":
            return self.fault("fault", True)
        if status == "PAUSED":
            return self.control("pause")
        if (
            status != "FINISHED"
            or req.get("stationary") is not True
            or s["phase"] != "moving"
            or s["locks"]
            or job["path"]
            or s["pose"]["edge"]
            or s["pose"]["node"] != job["target"]
        ):
            return say("ignored", "未满足任务、到点和停稳条件。")
        target = job["target"]
        s.update(nav=None, phase="arrived")
        msg = "已到达" + self.layout["points"][target]["name"] + "。"
        g = self.shop.index.get(s["selected"])
        if g and g["point"] == target and current(g) and current(self.shop.cfg["catalog"]):
            msg += d.brief(g) + "。" + NOTE
        return say("arrived", msg, task=job["id"], target=target, duration=s["t"] - job["started"])
