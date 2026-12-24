"""店内账本：事件、订单、库存、工单、券。SQLite 单文件，断电后不丢已确认的数据。

- 事件表逐条带哈希链，统计数字可以回到原始记录核验，改动任何一条都会被发现。
- 库存 = 店方资料里的件数 − 未完成订单占用 − 已交付；同一件货不会卖给两个人。
- 收款和交付只由店员确认，重复点击不会重复生效。
"""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

CN = timezone(timedelta(hours=8))
OPEN = ("confirmed", "paid")
ROBOT = "机器人"  # 工单由它自己办结时的经手人
STATE_NAME = {"confirmed": "待付款", "paid": "待交付", "delivered": "已交付", "cancelled": "已取消", "expired": "超时释放"}
_SCHEMA = """
create table if not exists meta(key text primary key, value text);
create table if not exists event(id integer primary key, ts real, kind text, session integer, data text, prev text, hash text);
create index if not exists event_kind on event(kind, ts);
create index if not exists event_ts on event(ts);
create table if not exists stock(sku text, size text, qty integer, primary key(sku, size));
create table if not exists orders(id integer primary key, code text, session integer, state text, lines text, total integer,
  discount integer, due integer, promo text, created real, updated real, paid real, delivered real, note text default '');
create table if not exists ticket(id integer primary key, kind text, detail text, place text, urgent integer, state text,
  session integer, created real, taken real, closed real, result text default '');
create table if not exists coupon(code text primary key, promo text, session integer, state text, created real, used real, order_id integer);
create table if not exists session(id integer primary key, started real, ended real, source text, turns integer default 0, outcome text default '');
"""


def day_start(ts: float) -> float:
    d = datetime.fromtimestamp(ts, CN).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


class Ledger:
    def __init__(self, path, wall=time.time, rng=None):
        self.path, self.wall = str(path), wall
        self.tap = None  # 每记一条事件就通知一次，运行日志用
        self.rng = rng or random.SystemRandom()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.db.execute("pragma journal_mode=wal")
            self.db.execute("pragma synchronous=full")
        self.db.executescript(_SCHEMA)
        row = self.db.execute("select hash from event order by id desc limit 1").fetchone()
        self._tail = row["hash"] if row else "0" * 64

    # ---- 元数据 ----
    def get(self, key, default=None):
        r = self.db.execute("select value from meta where key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def put(self, key, value):
        self.db.execute("insert into meta values(?,?) on conflict(key) do update set value=excluded.value", (key, json.dumps(value, ensure_ascii=False)))

    # ---- 事件 ----
    @staticmethod
    def _digest(prev, ts, kind, session, data):
        return hashlib.sha256(f"{prev}|{ts:.3f}|{kind}|{session or ''}|{data}".encode()).hexdigest()

    def event(self, kind: str, session: int | None = None, **data) -> int:
        ts = round(self.wall(), 3)
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        h = self._digest(self._tail, ts, kind, session, text)
        cur = self.db.execute("insert into event(ts,kind,session,data,prev,hash) values(?,?,?,?,?,?)", (ts, kind, session, text, self._tail, h))
        self._tail = h
        if self.tap:
            self.tap(kind, data)
        return cur.lastrowid

    def events(self, kinds=None, since=0.0, until=1e18, limit=None, after=0):
        q, args = "select * from event where id>? and ts>=? and ts<?", [after, since, until]
        if kinds:
            q += f" and kind in ({','.join('?' * len(kinds))})"
            args += list(kinds)
        q += " order by id" + (f" desc limit {int(limit)}" if limit else "")
        rows = [{**json.loads(r["data"]), "id": r["id"], "ts": r["ts"], "kind": r["kind"], "session": r["session"]} for r in self.db.execute(q, args)]
        return rows[::-1] if limit else rows

    def verify(self) -> tuple[bool, int, str]:
        """重算整条哈希链。返回 (是否完整, 条数, 说明)。"""
        prev, n = "0" * 64, 0
        for r in self.db.execute("select * from event order by id"):
            n += 1
            if r["prev"] != prev or r["hash"] != self._digest(prev, r["ts"], r["kind"], r["session"], r["data"]):
                return False, n, f"第 {r['id']} 条记录对不上"
            prev = r["hash"]
        return True, n, prev[:12]

    # ---- 会话 ----
    def open_session(self, source) -> int:
        cur = self.db.execute("insert into session(started,source) values(?,?)", (self.wall(), source))
        self.event("session_open", cur.lastrowid, source=source)
        return cur.lastrowid

    def close_session(self, sid, turns, outcome):
        self.db.execute("update session set ended=?,turns=?,outcome=? where id=?", (self.wall(), turns, json.dumps(outcome, ensure_ascii=False), sid))
        self.event("session_close", sid, turns=turns, **outcome)

    # ---- 库存 ----
    def sync_stock(self, kb, force=False) -> bool:
        """资料更新后以新表为准；没更新则保留营业中的变化。"""
        version = hashlib.sha256(repr(sorted((i.sku, sorted(i.sizes.items(), key=str)) for i in kb.items.values())).encode()).hexdigest()[:12]
        if self.get("stock_version") == version and not force:
            return False
        self.db.execute("begin immediate")
        self.db.execute("delete from stock")
        for i in kb.items.values():
            for size, qty in i.sizes.items():
                self.db.execute("insert into stock values(?,?,?)", (i.sku, size, qty))
        self.db.execute("commit")
        self.put("stock_version", version)
        self.event("stock_sync", version=version, items=len(kb.items))
        return True

    def _held(self) -> dict:
        out: dict = {}
        for r in self.db.execute("select lines from orders where state in ('confirmed','paid')"):
            for x in json.loads(r["lines"]):
                out[(x["sku"], x["size"])] = out.get((x["sku"], x["size"]), 0) + x["qty"]
        return out

    def stock(self, sku: str, size: str | None = None) -> int | None:
        rows = {r["size"]: r["qty"] for r in self.db.execute("select size,qty from stock where sku=?", (sku,))}
        if not rows:
            return None
        held = self._held()
        if size:
            if size not in rows:
                return 0
            return None if rows[size] is None else max(0, rows[size] - held.get((sku, size), 0))
        known = [max(0, q - held.get((sku, s), 0)) for s, q in rows.items() if q is not None]
        return sum(known) if known else None

    def set_stock(self, sku, size, qty, who=""):
        if qty is not None and not 0 <= int(qty) <= 9999:
            raise ValueError("件数不合理")
        n = self.db.execute("update stock set qty=? where sku=? and size=?", (qty, sku, size)).rowcount
        if not n:
            self.db.execute("insert into stock values(?,?,?)", (sku, size, qty))
        self.event("stock_set", sku=sku, size=size, qty=qty, who=who)

    # ---- 订单 ----
    def _code(self) -> str:
        used = {r["code"] for r in self.db.execute("select code from orders where state in ('confirmed','paid') or created>?", (day_start(self.wall()),))}
        for _ in range(3000):
            code = f"{self.rng.randrange(100, 1000)}"
            if code not in used and len(set(code)) > 1:
                return code
        raise RuntimeError("当天取货码用完了")

    def create_order(self, session, lines, total, discount=0, promo="") -> tuple[dict | None, str]:
        """建单即占库存。重复提交同一份清单只会得到同一张单。"""
        now = self.wall()
        text = json.dumps(lines, ensure_ascii=False, sort_keys=True)
        r = self.db.execute("select * from orders where session=? and lines=? and state='confirmed' and created>?", (session, text, now - 120)).fetchone()
        if r:
            return dict(r), "重复"
        self.db.execute("begin immediate")
        try:
            for x in lines:
                left = self.stock(x["sku"], x["size"])
                if left is not None and left < x["qty"]:
                    self.db.execute("rollback")
                    self.event("order_refused", session, sku=x["sku"], size=x["size"], left=left)
                    return None, f"{x['name']}刚刚被订走了，只剩{left}件" if left else f"{x['name']}刚刚被订走了"
            due = total - discount
            cur = self.db.execute("insert into orders(code,session,state,lines,total,discount,due,promo,created,updated) values(?,?,?,?,?,?,?,?,?,?)",
                                  (self._code(), session, "confirmed", text, total, discount, due, promo, now, now))
            self.db.execute("commit")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("rollback")
            raise
        order = self.order(cur.lastrowid)
        self.event("order_new", session, order=order["id"], code=order["code"], due=due, discount=discount, promo=promo, pieces=sum(x["qty"] for x in lines), skus=[x["sku"] for x in lines])
        return order, ""

    def order(self, oid) -> dict | None:
        r = self.db.execute("select * from orders where id=?", (oid,)).fetchone()
        return {**dict(r), "lines": json.loads(r["lines"])} if r else None

    def order_by_code(self, code) -> dict | None:
        r = self.db.execute("select id from orders where code=? order by id desc limit 1", (code,)).fetchone()
        return self.order(r["id"]) if r else None

    def orders(self, states=None, since=0.0):
        rows = self.db.execute("select id from orders where created>=? order by id", (since,)).fetchall()
        out = [self.order(r["id"]) for r in rows]
        return [o for o in out if not states or o["state"] in states]

    _NEXT = {"paid": ("confirmed",), "delivered": ("paid",), "cancelled": ("confirmed", "paid"), "expired": ("confirmed",)}

    def move_order(self, oid, state, who="", note="") -> tuple[bool, str]:
        """状态只能往前走；店员手抖点两次，第二次不会生效。"""
        now = self.wall()
        o = self.order(oid)
        if not o:
            return False, "没有这张单"
        if o["state"] == state:
            return False, f"已经是{STATE_NAME[state]}"
        if o["state"] not in self._NEXT[state]:
            return False, f"{STATE_NAME[o['state']]}的单不能改成{STATE_NAME[state]}"
        self.db.execute("begin immediate")
        col = {"paid": ",paid=?", "delivered": ",delivered=?"}.get(state, "")
        args = [state, now, *([now] if col else []), note or o["note"], oid, o["state"]]
        n = self.db.execute(f"update orders set state=?,updated=?{col},note=? where id=? and state=?", args).rowcount
        if n and state == "delivered":
            for x in o["lines"]:
                self.db.execute("update stock set qty=max(0,qty-?) where sku=? and size=? and qty is not null", (x["qty"], x["sku"], x["size"]))
        if n and state == "paid" and o["promo"]:
            self.db.execute("update coupon set state='used',used=?,order_id=? where promo=? and session=? and state='issued'", (now, oid, o["promo"], o["session"]))
        self.db.execute("commit")
        if n:
            self.event("order_" + state, o["session"], order=oid, code=o["code"], due=o["due"], promo=o["promo"], who=who, note=note)
        return bool(n), "" if n else "状态刚被别人改过"

    def expire_orders(self, minutes=40) -> list[dict]:
        out = []
        for o in self.orders(("confirmed",)):
            if self.wall() - o["created"] > minutes * 60 and self.move_order(o["id"], "expired", "系统")[0]:
                out.append(o)
        return out

    # ---- 工单 ----
    def open_ticket(self, kind, detail, place="", urgent=False, session=None) -> int:
        """同一位顾客短时间内重复提同一件事，只留一张单。"""
        now = self.wall()
        r = self.db.execute("select id from ticket where kind=? and detail=? and state!='done' and created>?", (kind, detail, now - 180)).fetchone()
        if r:
            return r["id"]
        cur = self.db.execute("insert into ticket(kind,detail,place,urgent,state,session,created) values(?,?,?,?,'open',?,?)", (kind, detail, place, int(urgent), session, now))
        self.event("ticket_open", session, ticket=cur.lastrowid, category=kind, detail=detail, place=place, urgent=bool(urgent))
        return cur.lastrowid

    def move_ticket(self, tid, state, who="", result="") -> bool:
        r = self.db.execute("select * from ticket where id=?", (tid,)).fetchone()
        if not r or r["state"] == state or r["state"] == "done":
            return False
        now = self.wall()
        if state == "taken":
            self.db.execute("update ticket set state='taken',taken=? where id=?", (now, tid))
        else:
            took = r["taken"] or (None if who == ROBOT else now)  # 自己恢复的不算店员接单
            self.db.execute("update ticket set state='done',closed=?,taken=?,result=? where id=?", (now, took, result, tid))
        self.event("ticket_" + state, r["session"], ticket=tid, category=r["kind"], who=who, result=result, waited=round(now - r["created"], 1))
        return True

    def tickets(self, states=("open", "taken"), since=0.0):
        return [dict(r) for r in self.db.execute(f"select * from ticket where state in ({','.join('?' * len(states))}) and created>=? order by urgent desc, id", (*states, since))]

    # ---- 券 ----
    def issue_coupon(self, promo: str, session, quota=0) -> str | None:
        now = self.wall()
        r = self.db.execute("select code from coupon where promo=? and session=? and state='issued'", (promo, session)).fetchone()
        if r:
            return r["code"]
        if quota and self.db.execute("select count(*) c from coupon where promo=? and created>=?", (promo, day_start(now))).fetchone()["c"] >= quota:
            return None
        used = {x["code"] for x in self.db.execute("select code from coupon where state='issued'")}
        code = next(c for c in (f"{self.rng.randrange(1000, 10000)}" for _ in range(9999)) if c not in used)
        self.db.execute("insert or replace into coupon values(?,?,?,?,?,?,?)", (code, promo, session, "issued", now, None, None))
        self.event("coupon_new", session, promo=promo, code=code)
        return code

    def use_coupon(self, code, who="") -> tuple[bool, str]:
        r = self.db.execute("select * from coupon where code=?", (code,)).fetchone()
        if not r:
            return False, "没有这张券"
        if r["state"] != "issued":
            return False, "这张券已经用过"
        self.db.execute("update coupon set state='used',used=? where code=?", (self.wall(), code))
        self.event("coupon_used", r["session"], promo=r["promo"], code=code, who=who)
        return True, r["promo"]

    def reader(self):
        """给网页线程用的只读连接，不和决策线程抢事务。内存库没法另开连接，直接共用。"""
        if self.path == ":memory:":
            return self
        r = object.__new__(Ledger)
        r.path, r.wall, r.rng, r._tail, r.tap = self.path, self.wall, self.rng, "", None
        r.db = sqlite3.connect(f"file:{quote(self.path)}?mode=ro", uri=True, check_same_thread=False, timeout=3)
        r.db.row_factory = sqlite3.Row
        return r

    def backup(self, target):
        dst = sqlite3.connect(str(target))
        with dst:
            self.db.backup(dst)
        dst.close()

    def close(self):
        self.db.close()
