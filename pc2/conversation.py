"""Single-guest store dialogue. Operator commands never pass through speech recognition."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from guide import dialogue as d
from guide.facts import current, require
from guide.language import REJECT, resolve
from guide.shop import Shop, say


class StationaryShop(Shop):
    def reachable(self, target):
        # The language path can only propose a named handoff.
        return False

    def propose(self, target):
        return self.directions(target)

    def directions(self, target):
        if not current(self.cfg["layout"]):
            return say("unknown", "位置信息需要重新核实，请咨询店员。")
        point = self.cfg["layout"]["points"][target]
        return say("directions", f"{point['name']}。{point['hint']}。", target=target)

    def _facility(self, text, topic=None):
        answer = super()._facility(text, topic)
        if answer and answer["kind"] == "faq":
            # Spoken instructions have a named anchor, never a guessed current pose.
            start = self.cfg["layout"]["points"]["S0"]["name"]
            answer["text"] = answer["text"].replace(f"您在{start}。", f"从{start}出发，")
        return answer


class Desk:
    """An on-device queue. Persist only order number, time, category, SKU and status."""

    def __init__(self, config, interpreter=None, db=":memory:", clock=time.monotonic):
        self.cfg = config
        self.nlu = interpreter
        self.clock = clock
        if db != ":memory:":
            Path(db).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(db)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, created INTEGER, category TEXT, sku TEXT, accepted INTEGER)"
        )
        self.reset()

    def reset(self):
        self.state = {
            "sid": 1,
            "visitor": "one",
            "slots": {},
            "offers": [],
            "selected": None,
            "clarifying": False,
            "basket": [],
            "phase": "chat",
            "nav": None,
            "locks": [],
            "pending": None,
            "supplement": None,
            "choosing": None,
            "unknown": False,
            "pose": {"node": "S0", "edge": None},
        }
        self.shop = StationaryShop(self.state, self.cfg, None)
        self.pending_order = None
        self.last = self.clock()
        self.target = None
        self.approved_until = 0.0
        self.last_ticket = None

    def expire(self):
        if self.clock() - self.last >= 90:
            self.reset()

    def orders(self):
        return self.db.execute(
            "SELECT id,category,sku FROM orders WHERE accepted IS NULL ORDER BY id"
        ).fetchall()

    def accept(self, idx):
        with self.db:
            n = self.db.execute(
                "UPDATE orders SET accepted=? WHERE id=? AND accepted IS NULL",
                (int(time.time()), idx),
            ).rowcount
            require(n == 1, "工单已接单或不存在")
        self.expire()
        return self.last_ticket == idx

    def _ticket(self, category, raw):
        sku = self.state["selected"]
        if category == "商品":
            wanted = d.constraints(raw).get("category")
            candidate = d.find_sku(raw, self.shop.index.values())
            if candidate:
                sku = candidate["sku"]
            elif wanted or "试穿" in raw:
                candidates = [
                    k
                    for k in self.state["basket"]
                    if (
                        self.shop.index[k]["category"] == wanted
                        if wanted
                        else self.shop.index[k]["category"] != "包"
                    )
                ]
                sku = next(iter(candidates), None)
        key = (category, sku)
        if self.pending_order != key or not any(i == self.last_ticket for i, _, _ in self.orders()):
            with self.db:
                self.last_ticket = self.db.execute(
                    "INSERT INTO orders(created,category,sku) VALUES(?,?,?)",
                    (int(time.time()), category, sku),
                ).lastrowid
            self.pending_order = key
        return say(
            "ticket",
            f"已在本机登记{category}需求，编号 {self.last_ticket}，等待现场店员确认。",
            ticket=self.last_ticket,
            sku=sku,
        )

    def ask(self, raw, route_ready=None):
        require(isinstance(raw, str) and 0 < len(raw.strip()) <= 320, "请输入 1 到 320 字")
        self.expire()
        self.last = self.clock()
        text = d.clean(raw)
        previous = self.target
        self.target = None
        self.approved_until = 0.0
        unknown = self.state["unknown"]
        self.state["unknown"] = False
        if text in d.END:
            self.reset()
            return say("end", "谢谢光临，再见。")
        if d.has(text, d.STOP + d.WAIT) or text in ("停", "不", "不要", "否", "不对"):
            return say("cancel", "已取消本次请求。")
        if d.has(text, REJECT):
            self.state["unknown"] = True
            return say("unknown", "这项信息无法核实，需要我为您登记店员协助吗？")
        if (
            text in d.CONFIRM
            and previous
            and not all(current(self.cfg[k]) for k in ("layout", "catalog", "faq"))
        ):
            self.reset()
            return say("unknown", "门店资料已过期，请咨询店员。")
        if text in d.CONFIRM:
            if unknown:
                return self._ticket("服务", text)
            if previous and route_ready and route_ready(previous):
                self.target = previous
                self.approved_until = self.clock() + 15
                return say("handoff", "收到，请等待现场工作人员复核路线。", target=previous)
            return say("clarify", "请告诉我您想找的商品或地点。")
        category = d.ticket_type(text)
        if category:
            return self._ticket(category, text)
        if text in {"你好", "您好", "嗨", "hello"}:
            return say("greet", f"您好，欢迎来到{self.cfg['title']}。您想了解什么？")
        if self.cfg.get("basic"):
            self.state["unknown"] = True
            return say("unknown", "这里可以登记服务需求。商品和路线资料尚未核准，需要店员协助吗？")
        if not all(current(self.cfg[k]) for k in ("layout", "catalog", "faq")):
            self.reset()
            return say("unknown", "门店资料已过期，请直接咨询店员。")
        req = {"cmd": "say", "text": raw}
        info = self.nlu.interpret(req, self.state, self.cfg) if self.nlu else None
        meaning = resolve(info, req, self.state)
        r = (
            say("unknown", "需要我为您登记店员协助吗？")
            if meaning.get("help")
            else self.shop.answer(text, meaning)
        )
        self.state["unknown"] = r["kind"] == "unknown"
        if (
            r["kind"] == "directions"
            and not self.cfg.get("rehearsal")
            and route_ready
            and route_ready(r["target"])
        ):
            self.target = r["target"]
            r["text"] += "需要带路吗？请先确认。"
        if not self.cfg.get("rehearsal"):
            r["text"] = r["text"].replace("样例", "门店")
        if info:
            r["processing"] = info["status"]
        return r

    def close(self):
        self.db.close()
