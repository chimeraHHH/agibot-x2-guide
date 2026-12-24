"""运营统计。所有数字都从账本里的原始事件算出，报告里带事件编号，可以逐条核对。

口径（与赛规五个评分维度对应）：
- 有效工时：能接待顾客的时间（待机迎宾、接待、带路、返回），不含人工接管、故障、换电、停业。
- 技术可用率 = 有效工时 ÷（有效工时 + 故障 + 启动 + 意外离线）。换电和人工接管单列，不混进来也不隐藏。
- 整体可服务率 = 有效工时 ÷ 营业时间，换电、接管都算进分母，是更严的一个数。
- 首次合格：一次走到、途中没有人工介入。重试后走到的记为返工。
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime

from ..ledger import CN, STATE_NAME, day_start

SERVE = ("idle", "talk", "lead", "back")
DOWN = ("fault", "boot", "offline")
MODES = {"idle": "待机迎宾", "talk": "接待", "lead": "带路", "back": "返回", "manual": "人工接管", "fault": "故障", "boot": "启动", "offline": "意外离线", "rest": "换电", "closed": "停业", "off": "正常关机"}
RECOMMEND = ("商品推荐", "组合购买", "搭配", "商品比较", "风格测试")
_HANDS = ("manual_on", "staff_pause", "staff_stop", "staff_go", "staff_stand", "relocalize", "staff_note", "staff_ask", "staff_say")
HAND_NAME = {"manual_on": "遥控接管", "staff_pause": "店员暂停", "staff_stop": "店员停止", "staff_go": "店员调度", "staff_stand": "店员让机器人站立", "relocalize": "重新定位", "staff_note": "现场备注", "staff_ask": "店员代问", "staff_say": "店员喊话"}
OUT_NAME = {"arrived": "到达", "near": "停在目标旁", "failed": "没走到", "cancelled": "顾客取消或改道", "lost": "顾客没跟上", "interrupted": "被接管或故障打断", "runaway": "停车失灵"}


def clock(ts, day=False):
    return datetime.fromtimestamp(ts, CN).strftime("%m-%d %H:%M:%S" if day else "%H:%M:%S")


def quantile(xs, q):
    """样本分位数（取最近的实测值，不插值）。"""
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))] if xs else None


def segments(led, since, until):
    """营业时间线：[(开始, 结束, 状态)]。进程没有正常退出就断掉的那段记为意外离线。"""
    evs = led.events(("boot", "mode", "beat", "shutdown"), since - 86400, until)
    out, mode, t0, last = [], None, None, None

    def put(a, b, m):
        a, b = max(a, since), min(b, until)
        if m and b > a:
            out.append((a, b, m))

    for e in evs:
        if e["kind"] == "boot":
            if mode == "off":
                put(t0, e["ts"], "off")
            elif mode:
                put(t0, last, mode)
                put(last, e["ts"], "rest" if mode == "rest" else "offline")  # 低电歇着的时候断电，是在换电池
            mode, t0 = "boot", e["ts"]
        elif e["kind"] == "mode":
            put(t0 if t0 is not None else e["ts"], e["ts"], mode or e["was"])
            mode, t0 = e["now"], e["ts"]
        elif e["kind"] == "shutdown":
            if mode:
                put(t0, e["ts"], mode)
            mode, t0 = "off" if e.get("clean", True) else "offline", e["ts"]
        elif mode is None:  # 时间窗前没有记录，只能从心跳得知状态
            mode, t0 = e["mode"], e["ts"]
        last = e["ts"]
    if mode and mode != "off":
        put(t0, last if mode != "offline" else until, mode)
    return out


def _steady(segs):
    """最长一段没有故障、没有离线的连续运行时间，换电和停业不打断但不计入。"""
    best = run = 0.0
    for a, b, m in segs:
        if m in DOWN:
            best, run = max(best, run), 0.0
        elif m in SERVE:
            run += b - a
    return max(best, run)


def kpi(led, since, until, cost=None) -> dict:
    segs = segments(led, since, until)
    spent = Counter()
    for a, b, m in segs:
        spent[m] += b - a
    serve = sum(spent[m] for m in SERVE)
    down = sum(spent[m] for m in DOWN)
    opened = sum(v for m, v in spent.items() if m not in ("closed", "off"))

    ev = led.events(None, since, until)
    by = {}
    for e in ev:
        by.setdefault(e["kind"], []).append(e)
    g = lambda k: by.get(k, [])

    # ---- 带路 ----
    hands = [e for k in ("manual_on", "staff_pause", "fault_on") for e in g(k)]
    trips = []
    for e in g("nav_end"):
        if e.get("purpose") != "带路":  # 返回、调度、试走和单独调用技能都不算顾客带路
            continue
        a, b = e["ts"] - e["seconds"], e["ts"]
        touched = [h["id"] for h in hands if a <= h["ts"] <= b + 1]
        ok = e["outcome"] in ("arrived", "near")
        trips.append({"id": e["id"], "ts": a, "session": e["session"], "goal": e["goal"], "outcome": e["outcome"], "name": OUT_NAME.get(e["outcome"], e["outcome"]), "why": e["why"], "seconds": e["seconds"],
                      "meters": e["meters"], "attempts": e["attempts"], "blocks": e["blocks"], "error": e["error"], "ok": ok, "first": ok and e["attempts"] == 1 and not touched, "touched": touched})
    asked = [t for t in trips if t["outcome"] not in ("cancelled", "lost")]  # 顾客自己不去了，不算机器人失败
    # ---- 答疑 ----
    answers = [e for e in g("answer") if e["reply"] not in ("arrived",)]
    unknown = [e for e in answers if e["reply"] == "unknown"]
    # ---- 接待 ----
    demo = {r["id"] for r in led.db.execute("select id from session where source='skill' and started>=? and started<?", (since, until))}  # 技能单独调用产生的记录
    opened_s, closed_s = g("session_open"), g("session_close")
    opened_s = [e for e in opened_s if e["session"] not in demo]
    engaged = [e for e in closed_s if e["turns"] > 0]
    greets = g("greet")
    talked = {e["session"] for e in g("heard")}
    # ---- 订单、券、工单 ----
    orders = [o for o in led.orders(since=since) if o["created"] < until and o["session"] not in demo]
    states = Counter(o["state"] for o in orders)
    paid = [o for o in orders if o["paid"]]
    tickets = [dict(r) for r in led.db.execute("select * from ticket where created>=? and created<? order by id", (since, until)) if r["session"] not in demo]
    served = [t for t in tickets if t["kind"] != "备货"]
    waits = [t["taken"] - t["created"] for t in served if t["taken"]]
    coupons = [dict(r) for r in led.db.execute("select * from coupon where created>=? and created<?", (since, until)) if r["session"] not in demo]
    rec = Counter(s for e in answers if e["topic"] in RECOMMEND for s in e["skus"])
    sold = Counter()
    for o in paid:
        for x in o["lines"]:
            sold[x["sku"]] += x["qty"]
    rec_s = {e["session"] for e in answers if e["skus"] and e["topic"] in RECOMMEND}
    buy_s = {o["session"] for o in paid}
    lat = [e["s"] for e in g("latency")]
    hours = Counter(datetime.fromtimestamp(e["ts"], CN).hour for e in opened_s)
    good = sum(t["ok"] for t in trips) + len(answers) - len(unknown) + states["delivered"] + sum(t["state"] == "done" for t in served) + sum(c["state"] == "used" for c in coupons)
    ends = Counter(json.loads(r["outcome"] or "{}").get("result", "") for r in led.db.execute("select outcome from session where started>=? and started<? and ended is not null", (since, until)))
    out = {
        "since": since, "until": until, "events": len(ev), "first_event": ev[0]["id"] if ev else None, "last_event": ev[-1]["id"] if ev else None,
        "time": {m: round(spent[m], 1) for m in MODES if spent[m]}, "serve_h": round(serve / 3600, 3), "open_h": round(opened / 3600, 3),
        "availability": round(serve / (serve + down), 4) if serve + down else None, "service_rate": round(serve / opened, 4) if opened else None,
        "steady_h": round(_steady(segs) / 3600, 3), "restarts": sum(1 for s in segs if s[2] == "offline"), "faults": len(g("fault_on")),
        "greets": len(greets), "greet_engaged": sum(e["session"] in talked for e in greets), "sessions": len(opened_s), "engaged": len(engaged),
        "turns": sum(e["turns"] for e in engaged), "session_s": quantile([e["seconds"] for e in engaged], 0.5), "ends": dict(ends),
        "answers": len(answers), "unknown": len(unknown), "answer_rate": round(1 - len(unknown) / len(answers), 4) if answers else None,
        "latency_p50": quantile(lat, 0.5), "latency_p95": quantile(lat, 0.95), "latency_n": len(lat),
        "guides": len(asked), "guide_ok": sum(t["ok"] for t in asked), "guide_first": sum(t["first"] for t in asked), "guide_dropped": len(trips) - len(asked),
        "guide_rate": round(sum(t["ok"] for t in asked) / len(asked), 4) if asked else None, "guide_s": quantile([t["seconds"] for t in asked if t["ok"]], 0.5),
        "guide_m": round(sum(t["meters"] for t in trips), 1), "arrive_error": quantile([t["error"] for t in asked if t["ok"] and t["error"] is not None], 0.5),
        "orders": len(orders), "order_states": {STATE_NAME[k]: v for k, v in states.items()}, "paid": len(paid), "revenue": sum(o["due"] for o in paid), "discount": sum(o["discount"] for o in paid), "pieces": sum(sold.values()),
        "tickets": len(served), "ticket_done": sum(t["state"] == "done" for t in served), "ticket_wait": quantile(waits, 0.5), "ticket_kinds": dict(Counter(t["kind"] for t in served).most_common()),
        "coupons": len(coupons), "coupon_used": sum(c["state"] == "used" for c in coupons), "coupon_orders": sum(bool(o["promo"]) for o in paid),
        "funnel": [["接待", len(engaged)], ["推荐过商品", len(rec_s)], ["下单", len({o["session"] for o in orders})], ["付款", len(buy_s)], ["交付", len({o["session"] for o in orders if o["state"] == "delivered"})]],
        "topics": dict(Counter(e["topic"] for e in answers).most_common()), "recommended": rec.most_common(10), "sold": sold.most_common(10),
        "dialect": sum(bool(e.get("dialect")) for e in g("heard")), "heard": len(g("heard")), "hours": {h: hours[h] for h in sorted(hours)},
        "hands": sum(len(g(k)) for k in _HANDS), "manual_s": round(spent["manual"], 1), "good": good,
        "good_per_h": round(good / (serve / 3600), 1) if serve > 300 else None, "kb_updates": len(g("kb_update")), "power_back": len(g("power_back")),
    }
    if cost and serve > 300:  # 单价由现场填写，没填就不算，不编数字
        fee = sum(cost.get(k, 0) for k in ("robot_hour", "staff_hour", "power_hour")) * opened / 3600
        out["unit_cost"] = round(fee / good, 2) if good and fee else None
    out["trips"] = trips
    last = led.events(("boot",), 0, until, limit=1)
    out["sim"] = bool(last and last[0].get("version") == "sim")  # 仿真跑出来的账本要标明
    return out


def versus(walks):
    """对照测试：同一种现场布置下，基线和本程序各走到几趟。人工判不合格的不算走到。"""
    box: dict = {}
    for w in walks:
        if w.get("case"):
            a = box.setdefault(w["case"], {"plain": [0, []], "ours": [0, []]})["plain" if w.get("plain") else "ours"]
            a[0] += 1
            if w["ok"] and w.get("judge") is not False:
                a[1].append(w["seconds"])
    return {case: {who: {"n": n, "ok": len(sec), "s": quantile(sec, 0.5)} for who, (n, sec) in v.items()} for case, v in box.items()}


def field(led, since, until):
    """现场测试：试走、对照、听力。都是队员在手机“现场调试”里做的，不算营业数据。"""
    judged = {e["walk"]: e for e in led.events(("walk_judge",), since, until + 3600)}
    walks = [{**e, "judge": judged.get(e["id"], {}).get("ok"), "cm": judged.get(e["id"], {}).get("cm")} for e in led.events(("walk_test",), since, until)]
    points: dict = {}
    for w in walks:
        if not w.get("case"):
            a = points.setdefault(w["goal"], {"n": 0, "ok": 0, "first": 0, "error": [], "judged": 0, "good": 0, "cm": []})
            a["n"] += 1
            a["ok"] += bool(w["ok"])
            a["first"] += bool(w["ok"] and w["attempts"] == 1)
            a["judged"] += w["judge"] is not None
            a["good"] += bool(w["judge"])
            a["error"] += [w["error"]] if w["ok"] and w["error"] is not None else []
            a["cm"] += [w["cm"]] if w["cm"] is not None else []
    heard: dict = {}
    for e in led.events(("exam_done",), since, until):
        a = heard.setdefault(e["group"], {"n": 0, "first": 0, "ok": 0, "solo": 0, "speakers": set()})
        a["n"] += 1
        a["first"] += bool(e["first"])
        a["ok"] += bool(e["ok"])
        a["solo"] += bool(e["solo"])
        a["speakers"].add(e["speaker"] or "未记名")
    return {"points": points, "versus": versus(walks), "heard": heard}


REMOTE_NAME = {"rc": "遥控器", "vr": "VR 遥控", "app": "手机 App", "linkswarm": "群控"}


def exceptions(led, since, until, points=None):
    """未完成、失败、返工和人工介入明细。赛规要求完整记录，不挑着报。points：点位编号 → 名称。"""
    rows = []
    place = lambda p: (points or {}).get(p, p)
    names = {"fault_on": "故障", "speech_failed": "播报失败", "voice_silent": "喇叭没有声音", "power_back": "断电或崩溃后恢复", "guide_refused": "无法起步", "back_failed": "没能返回接待点",
             "order_refused": "库存不足未下单", "nav_trouble": "带路重试", "nav_stop_failed": "停车失灵", "child_down": "语音进程中断", "staff_error": "操作失败", "dialog_error": "对话出错", "voice_preempted": "系统告警打断播报", **HAND_NAME}
    for e in led.events(tuple(names), since, until):
        note = e.get("text") or e.get("why") or e.get("detail") or e.get("source") or ""
        if e["kind"] == "manual_on":
            note = REMOTE_NAME.get(e.get("source"), e.get("source", ""))
        if e["kind"] == "staff_go":
            note = f"去{place(e['goal'])}{'，没有出发：' + e['why'] if e.get('why') else ''}"
        if e["kind"] == "power_back":
            note = f"中断 {e['gap']} 秒，未完成接待 {e['sessions']} 次，保留订单 {e['orders']} 张"
        who = e.get("who", "")
        rows.append({"id": e["id"], "ts": e["ts"], "what": names[e["kind"]], "note": f"{note}{'（' + who + '）' if who else ''}", "session": e["session"]})
    for t in kpi(led, since, until)["trips"]:
        if not t["first"] and t["outcome"] not in ("cancelled", "lost"):
            rows.append({"id": t["id"], "ts": t["ts"], "what": "带路返工" if t["ok"] else "带路失败", "note": f"去{place(t['goal'])}：{t['name']}，共 {t['attempts']} 次{'，' + t['why'] if t['why'] else ''}", "session": t["session"]})
    return sorted(rows, key=lambda r: r["ts"])


def days(led):
    """有记录的日期，最近的在前。"""
    a = led.db.execute("select min(ts) a, max(ts) b from event").fetchone()
    if not a["a"]:
        return []
    out, t = [], day_start(a["b"])
    while t >= day_start(a["a"]):
        if led.db.execute("select 1 from event where ts>=? and ts<? limit 1", (t, t + 86400)).fetchone():
            out.append(datetime.fromtimestamp(t, CN).strftime("%Y-%m-%d"))
        t -= 86400
    return out


def day_range(day: str):
    t = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=CN).timestamp()
    return t, t + 86400
