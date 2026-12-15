"""Transactional event processing for the local simulator."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .controller import Controller, initial
from .data import load_demo, validate
from .facts import current, require
from .language import resolve
from .navigation import SimMap
from .shop import Shop


def dump(value):
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS versions(
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS machine(
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
    seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, at TEXT NOT NULL,
    sim_s INTEGER NOT NULL, sid INTEGER NOT NULL, revision INTEGER NOT NULL,
    cmd TEXT NOT NULL, kind TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS kind_idx ON events(kind);
CREATE INDEX IF NOT EXISTS session_idx ON events(sid);
CREATE TABLE IF NOT EXISTS tickets(
    id INTEGER PRIMARY KEY, sid INTEGER NOT NULL, category TEXT NOT NULL, detail TEXT NOT NULL,
    sku TEXT, location TEXT NOT NULL, created INTEGER NOT NULL, sent INTEGER,
    status TEXT NOT NULL, receipt TEXT, updated INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS ticket_idx ON tickets(status);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Engine:
    def __init__(self, file=":memory:", bundle=None, *, single_turn=False, interpreter=None):
        self.interpreter = interpreter
        self.lock = threading.RLock()
        self.single_turn = single_turn
        if str(file) != ":memory:":
            Path(file).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(file), check_same_thread=False, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not any(r[1] == "attempt" for r in self.db.execute("PRAGMA table_info(tickets)")):
                self.db.execute("ALTER TABLE tickets ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1")
            row = self.db.execute("SELECT payload FROM machine").fetchone()
            if row is None:
                cfg = bundle if bundle is not None else load_demo()
                validate(cfg)
                self.db.execute("INSERT INTO versions VALUES(1,?,?)", (now(), dump(cfg)))
                self.db.execute(
                    "INSERT INTO machine VALUES(1,1,?)", (dump(initial(SimMap(cfg["layout"]))),)
                )
        if row and json.loads(row[0])["nav"]:
            self.dispatch({"cmd": "restart"})

    def close(self):
        with self.lock:
            self.db.close()

    def _load(self):
        row = self.db.execute("""SELECT revision, machine.payload, versions.payload
                              FROM machine JOIN versions ON revision=versions.id""").fetchone()
        return row[0], json.loads(row[1]), json.loads(row[2])

    def _publish(self, req, s, rev, old):
        require(req.get("base") == rev, "配置已变更，请刷新后重试")
        require(not s["nav"], "请先取消或完成导引，再变更配置")
        if req["cmd"] == "rollback":
            idx = req.get("version")
            require(type(idx) is int, "请选择版本号")
            row = self.db.execute("SELECT payload FROM versions WHERE id=?", (idx,)).fetchone()
            require(row, "版本不存在")
            cfg = json.loads(row[0])
        else:
            cfg = req.get("bundle")
        validate(cfg)
        if cfg["layout"] != old["layout"]:
            require(not s["pose"]["edge"] and not s["sid"], "结束当前会话并在已知点位更新路线")
            if cfg["layout"]["points"] != old["layout"]["points"]:
                require(s["pose"]["node"] == "S0", "修改点位前请重置模拟场景")
            s["pose"] = SimMap(cfg["layout"]).at(s["pose"]["node"])
        rev = self.db.execute(
            "INSERT INTO versions(at,payload) VALUES(?,?)", (now(), dump(cfg))
        ).lastrowid
        previous, slots = s["basket"], s["slots"]
        s.update(
            pending=None,
            selected=None,
            offers=[],
            basket=[],
            slots={},
            clarifying=False,
            choosing=None,
            supplement=None,
            unknown=False,
            last_unknown=None,
        )
        if s["sid"]:
            s["phase"] = "chat"
        result = {"kind": "updated", "text": f"样例资料已切换至 V{rev}，请重新选择商品和路线。"}
        # Re-evaluate an existing pair only on a data refresh. This is a
        # suggestion, never an accepted replacement or movement authorization.
        if (
            req["cmd"] == "publish"
            and len(previous) == 2
            and "budget" in slots
            and cfg["layout"] == old["layout"]
            and current(cfg["catalog"])
        ):
            shop = Shop(s, cfg, SimMap(cfg["layout"]))
            base, extra = previous
            old_extra = next(i for i in old["catalog"]["items"] if i["sku"] == extra)
            if (
                base in shop.index
                and current(shop.index[base])
                and shop.index[base]["stock"] != "sold_out"
            ):
                s.update(basket=[base], slots=slots)
                reason = (
                    "原搭配缺货。"
                    if shop.index.get(extra, {}).get("stock") == "sold_out"
                    else "商品资料有更新。"
                )
                offer = shop.bundle({"category": old_extra["category"]})
                result.update(
                    text=f"样例 V{rev}。" + reason + offer["text"] + "请重新确认。",
                    replacement=offer,
                )
            else:
                result["text"] += "原主商品暂不可用。"
        return rev, cfg, result

    def _duplicate(self, event_id, raw):
        old = self.db.execute(
            "SELECT request,result FROM events WHERE event_id=?", (event_id,)
        ).fetchone()
        if old:
            require(old[0] == raw, "已有同编号的不同请求")
            return {**json.loads(old[1]), "duplicate": True}

    def dispatch(self, req: dict, *, recorded=None) -> dict:
        require(isinstance(req, dict) and isinstance(req.get("cmd"), str), "缺少 cmd")
        req = req.copy()
        event_id = req.pop("event_id", uuid.uuid4().hex)
        require(isinstance(event_id, str) and 0 < len(event_id) <= 128, "事件编号无效")
        raw = dump(req)
        require(len(raw.encode()) <= 256000, "事件过大")
        interpretation = recorded
        previous = None
        # The call to Ollama deliberately holds neither a state lock nor a DB
        # transaction. An intervening command invalidates the pending utterance.
        if self.interpreter and req["cmd"] == "say" and req.get("language") != "rules":
            with self.lock:
                old = self._duplicate(event_id, raw)
                if old:
                    return old
                _, view, config = self._load()
                previous = view["serial"]
                if "session" in req:
                    require(req["session"] == view["sid"], "会话已切换")
            interpretation = self.interpreter.interpret(req, view, config)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self._duplicate(event_id, raw)
            if old:
                return old
            rev, s, cfg = self._load()
            require(
                previous is None or previous == s["serial"],
                "推理期间状态已变化，已放弃迟到结果，请重新输入",
            )
            before_sid = s["sid"]
            if "session" in req:
                require(req["session"] == before_sid, "会话已切换，丢弃迟到请求")
            cmd = req["cmd"]
            if cmd in ("publish", "rollback"):
                rev, cfg, reply = self._publish(req, s, rev, cfg)
            else:
                machine = Controller(self.db, s, cfg, SimMap(cfg["layout"]), self.single_turn)
                if interpretation and cmd == "say":
                    machine.meaning = resolve(interpretation, req, s)
                reply = machine.handle(req)
                if interpretation:
                    reply["llm"] = interpretation
            s["serial"] += 1
            result = {
                "event_id": event_id,
                "seq": s["serial"],
                "revision": rev,
                "sid": before_sid if reply["kind"] in ("end", "dequeued", "reset") else s["sid"],
                "sim_s": s["t"],
                "phase": s["phase"],
                "pose": s["pose"]["xy"],
                "task": s["nav"]["id"] if s["nav"] else None,
                "mode": "simulation",
                **reply,
            }
            self.db.execute("UPDATE machine SET revision=?,payload=? WHERE id=1", (rev, dump(s)))
            self.db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    s["serial"],
                    event_id,
                    now(),
                    s["t"],
                    result["sid"],
                    rev,
                    cmd,
                    result["kind"],
                    raw,
                    dump(result),
                ),
            )
            return result

    def _events(self, recent=False):
        query = "SELECT at,cmd,request,result FROM events"
        if recent:
            query += " WHERE kind NOT IN ('tick','ignored') ORDER BY seq DESC LIMIT 50"
        else:
            query += " ORDER BY seq"
        events = []
        for row in self.db.execute(query):
            req = json.loads(row[2])
            if recent:
                req = {
                    k: v
                    for k, v in req.items()
                    if k in ("text", "visitor", "name", "seconds", "id")
                }
            events.append({**json.loads(row[3]), "at": row[0], "cmd": row[1], "input": req})
        return events[::-1] if recent else events

    def history(self):
        with self.lock:
            return self._events()

    def summary(self):
        with self.lock:

            def by(sql):
                return dict(self.db.execute(sql).fetchall())

            return {
                "events": by("SELECT kind,count(*) FROM events GROUP BY kind"),
                "tickets": by("SELECT status,count(*) FROM tickets GROUP BY status"),
                "categories": by("SELECT category,count(*) FROM tickets GROUP BY category"),
                "topics": by(
                    "SELECT json_extract(result,'$.topic'),count(*) FROM events WHERE kind='faq' GROUP BY 1"
                ),
                "recommendations": by("""SELECT item.value,count(*) FROM events,
                       json_each(events.result,'$.skus') AS item WHERE kind IN ('offer','bundle') GROUP BY 1"""),
            }

    def snapshot(self):
        with self.lock:
            rev, s, cfg = self._load()
            return {
                "mode": "simulation",
                "revision": rev,
                "state": s,
                "config": cfg,
                "versions": [
                    dict(row)
                    for row in self.db.execute("SELECT id,at FROM versions ORDER BY id DESC")
                ],
                "events": self._events(True),
                "summary": self.summary(),
                "tickets": [
                    dict(row)
                    for row in self.db.execute(
                        "SELECT * FROM tickets ORDER BY status IN ('pending','queued') DESC,id DESC LIMIT 100"
                    )
                ],
            }

    def export(self):
        with self.lock:
            rev, state, _ = self._load()
            return {
                "mode": "simulation",
                "generated_at": now(),
                "events": self.history(),
                "summary": self.summary(),
                "revision": rev,
                "state": state,
                "tickets": [dict(r) for r in self.db.execute("SELECT * FROM tickets ORDER BY id")],
                "versions": [
                    {"revision": r[0], "at": r[1], "config": json.loads(r[2])}
                    for r in self.db.execute("SELECT id,at,payload FROM versions ORDER BY id")
                ],
            }
