"""Local staff inbox and simulated network outbox. All times use the simulation clock."""

from .data import require

TIMEOUT = 45


class Inbox:
    def __init__(self, db, state):
        self.db = db
        self.s = state

    def create(self, category, text):
        s = self.s
        online = "offline" not in s["locks"]
        location = "到".join(s["pose"]["edge"]) + "途中" if s["pose"]["edge"] else s["pose"]["node"]
        same = self.db.execute(
            """SELECT id FROM tickets WHERE sid=? AND category=? AND detail=?
                                AND sku IS ? AND status IN ('pending','queued')""",
            (s["sid"], category, text, s["selected"]),
        ).fetchone()
        if same:
            return {
                "kind": "ticket_exists",
                "text": f"已有工单 #{same[0]}，请等候店员确认。",
                "ticket": same[0],
            }
        status = "pending" if online else "queued"
        n = self.db.execute(
            """INSERT INTO tickets(sid,category,detail,sku,location,created,sent,status,updated)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                s["sid"],
                category,
                text,
                s["selected"],
                location,
                s["t"],
                s["t"] if online else None,
                status,
                s["t"],
            ),
        ).lastrowid
        note = "已送达模拟店员端，等待接单。" if online else "已在本地排队，联网后再送达。"
        return {
            "kind": "ticket",
            "ticket": n,
            "attempt": 1,
            "status": status,
            "text": f"{category}工单 #{n} " + note,
        }

    def reconnect(self):
        t = self.s["t"]
        ids = [r[0] for r in self.db.execute("SELECT id FROM tickets WHERE status='queued'")]
        self.db.execute(
            "UPDATE tickets SET status='pending', sent=?,updated=? WHERE status='queued'", (t, t)
        )
        return ids

    def expire(self):
        t = self.s["t"]
        rows = self.db.execute(
            "SELECT id,sid FROM tickets WHERE status='pending' AND sent<=?", (t - TIMEOUT,)
        ).fetchall()
        ids = [r[0] for r in rows]
        self.db.execute(
            """UPDATE tickets SET status='timeout',updated=?
                         WHERE status='pending' AND sent<=?""",
            (t, t - TIMEOUT),
        )
        return ids, any(r[1] == self.s["sid"] for r in rows)

    def receipt(self, req):
        require("offline" not in self.s["locks"], "模拟断网中，无法确认店员回执")
        idx, status = req.get("id"), req.get("status")
        require(
            type(idx) is int and status in ("accepted", "declined", "retry"), "工单号或回执状态无效"
        )
        row = self.db.execute(
            "SELECT status,sid,attempt FROM tickets WHERE id=?", (idx,)
        ).fetchone()
        require(row, "找不到工单")
        attempt = req.get("attempt", 1)
        require(type(attempt) is int and row[2] == attempt, "旧轮次回执无效，请核对当前工单")
        when = self.s["t"]
        who = req.get("staff", "模拟店员")
        require(isinstance(who, str) and 0 < len(who.strip()) <= 30, "店员代号无效")
        if status == "retry":
            require(row[0] in ("timeout", "declined"), "只有超时或拒绝的工单可以重发")
            attempt += 1
            self.db.execute(
                """UPDATE tickets SET status='pending',receipt=NULL,attempt=attempt+1,sent=?,updated=?
                             WHERE id=?""",
                (when, when, idx),
            )
            msg = "已按原号重发，等待店员确认。"
        else:
            require(row[0] == "pending", "工单已处理或未送达")
            self.db.execute(
                "UPDATE tickets SET status=?,receipt=?,updated=? WHERE id=?",
                (status, who, when, idx),
            )
            msg = "店员已接单。" if status == "accepted" else "店员暂时无法接单，请转其他店员。"
        return {
            "kind": "receipt",
            "ticket": idx,
            "status": status,
            "text": f"工单 #{idx} " + msg,
            "sid": row[1],
            "staff": who,
            "attempt": attempt,
        }
