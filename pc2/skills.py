"""技能包：可以单独调用、单独核验的原子技能。

每个技能有自己的输入、输出、前置条件和失败处理，不经过对话流程也能用：
  命令行  ./x2 skill guide to=鞋区
  网页接口  POST /api/do {"name": "skill", "args": {"skill": "guide", "args": {"to": "鞋区"}}}，再查 GET /api/skill?run=编号

技能自己说“成功”不算数。每次执行后由 check 另外核对：回到定位数据、店方表格和账本里重新算一遍。
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field

from .brain.dialog import Dialog
from .brain.shop import size_fits

LIMIT = 420.0  # 单个技能最长执行时间，超过就停下


class Refuse(Exception):
    """前置条件不满足，什么都没有做。"""


@dataclass
class Skill:
    name: str
    title: str
    use: str
    takes: dict
    gives: str
    before: str
    fails: str
    proof: str
    run: object
    check: object
    moves: bool = False
    alone: bool = True  # 要占用机器人，接待顾客时不能用


REG: dict[str, Skill] = {}


def skill(name, title, *, check, **kw):
    def wrap(fn):
        REG[name] = Skill(name, title, run=fn, check=check, **kw)
        return fn

    return wrap


# ================= 公用 =================
def tag(sv) -> int:
    """技能产生的订单、工单和券都挂在一个“skill”会话下，运营统计不会把它们算成顾客的。"""
    sid = sv.led.open_session("skill")
    sv.led.close_session(sid, 0, {"result": "skill"})
    return sid


def talk(sv) -> Dialog:
    """一段独立的对话，不影响正在接待的顾客。"""
    d = sv.dialog
    return Dialog(sv.kb, sv.led.stock, coupon=lambda promo: give(sv, sv.kb.promos[promo]), today=d.today, rng=sv.rng, robot=d.robot, store=d.store, reach=d.reach)


def give(sv, promo):
    return sv.led.issue_coupon(promo.code, tag(sv), promo.quota)


def point_of(sv, word) -> str:
    pts = sv.site["points"]
    word = str(word).strip()
    hit = next((k for k, p in pts.items() if word in (k, p["name"], *sv.kb.called.get(k, ()))), None)
    if hit:
        return hit
    raise Refuse(f"没有“{word}”这个点位。可选：{'、'.join(p['name'] for p in pts.values() if p.get('kind') != 'way')}")


def item_of(sv, word):
    word = str(word).strip()
    got = sv.kb.items.get(word.upper()) or next((i for i in sv.kb.on_sale() if word and (word == i.name or word in i.alias)), None)
    if not got:
        raise Refuse(f"没有“{word}”这款商品")
    return got


def need_text(text, what="要说的话"):
    text = str(text or "").strip()[:200]
    if not text:
        raise Refuse(f"没有给{what}")
    return text


def pick_row(sv, sku) -> dict:
    i = sv.kb.items[sku]
    return {"sku": sku, "name": i.name, "category": i.category, "price": i.now, "sizes": [s for s in i.sizes if sv.led.stock(sku, s) != 0]}


def money(sv, skus=()) -> set[int]:
    """资料里出现过的所有金额，以及涉及商品之间的合计、差价、优惠后的价格。"""
    kb = sv.kb
    base = [x for i in kb.items.values() for x in (i.price, i.now)]
    text = " ".join([*(f.text for f in kb.faqs.values()), *(p.name + p.text for p in kb.promos.values()), *(f.text for g in (kb.facilities, kb.merchants) for f in g.values()), *(i.pitch for i in kb.items.values())])
    out = {*base, *(int(x) for x in re.findall(r"\d+", text)), *(p.off for p in kb.promos.values()), *(p.minimum for p in kb.promos.values())}
    sums = {0}
    for s in dict.fromkeys(skus):
        i = kb.items.get(s)
        sums |= {a + n * i.now for a in sums for n in (1, 2, 3)} if i and len(sums) < 5000 else set()
    out |= sums | {abs(a - b) for a in (kb.items[s].now for s in skus if s in kb.items) for b in (kb.items[s].now for s in skus if s in kb.items)}
    out |= {i.price - i.now for i in kb.items.values()} | {a - p.off for a in sums for p in kb.promos.values()} | {round(a * p.rate) for a in sums for p in kb.promos.values()}
    return out


def grounded(sv, text, skus=(), said="") -> tuple:
    """回答里的每个金额都要能在店方资料里找到出处；顾客自己说的预算不算。"""
    got = {int(x) for x in re.findall(r"(\d+)元", text)}
    lost = got - money(sv, skus) - {int(x) for x in re.findall(r"\d+", said)}
    return ("金额都能在店方资料里找到", not lost, f"{sorted(got) or '没有提到金额'}" if not lost else f"找不到出处：{sorted(lost)}")


# ================= 位置与行走 =================
def _check_guide(sv, a, got, run):
    g, p = sv.router.points[got["point"]], sv.robot.state.pose
    off = math.hypot(p.x - g["x"], p.y - g["y"]) if p else 9.9
    most = sv.mover.cfg["near_tol" if got["outcome"] == "near" else "goal_tol"]
    rows = [("停靠位置", off <= most, f"定位显示离点位 {off:.2f} 米，要求 {most} 米以内")]
    if got["outcome"] != "here":
        end = next((e for e in reversed(sv.led.events(("nav_end",), after=run["mark"])) if e["goal"] == got["point"]), None)
        rows.append(("账本记录", bool(end) and end["outcome"] == got["outcome"], f"到达记录 {end and end['id']}：{end and end['outcome']}"))
    return rows


@skill("guide", "自主带路", check=_check_guide, moves=True,
       use="沿确认过的安全路线，自己走到指定点位", takes={"to": "点位名，例如 鞋区"}, gives="是否到达、用时、路程、停靠偏差、途中让路和重试次数",
       before="已定位、站稳、电量够、没有急停或接管，路线能走通", fails="挡路时先等、再请人让、再换路线；都不行就停在原地说明原因，不会硬走",
       proof="用定位数据重算停靠偏差，并核对账本里的到达记录")
def guide(sv, to):
    point = point_of(sv, to)
    if sv._here() == point:
        return {"point": point, "name": sv._name(point), "outcome": "here", "why": "本来就在这里", "seconds": 0.0, "meters": 0.0, "attempts": 0, "blocks": 0}
    job, why = sv.mover.go(point, purpose="技能")
    if not job:
        raise Refuse(why)
    if sv.shop_open:
        sv._set("lead", "单独调用带路")
    while not job.outcome:
        yield
    got = {"point": point, "name": sv._name(point), "outcome": job.outcome, "why": job.why, "seconds": round(job.ended - job.begun, 1), "meters": round(job.walked, 1), "attempts": job.tries + 1, "blocks": job.blocks}
    return got if job.outcome in ("arrived", "near") else {**got, "failed": job.why or "没有走到"}


def _check_locate(sv, a, got, run):
    g, s = sv.router.points[got["point"]], sv.robot.state
    off = math.hypot(s.pose.x - g["x"], s.pose.y - g["y"]) if s.pose else 9.9
    return [("定位状态", s.slam == 3, f"定位状态 {s.slam}（3 为已定位）"), ("位置吻合", off <= 1.0, f"和所站点位相差 {off:.2f} 米")]


@skill("locate", "定位恢复", check=_check_locate,
       use="断电重启、被搬动或定位丢失后，重新找回自己在店里的位置", takes={"at": "现在实际站在哪个点位，朝向和标点时一致；不填按接待点算"}, gives="是否找回、用时、和所站点位的偏差",
       before="机器人已放到某个点位上、没有在走", fails="30 秒内找不回就说明原因，请人把机器人推到接待点重试", proof="读定位状态和坐标，和所站点位比对")
def locate(sv, at=""):
    point = point_of(sv, at) if at else sv.home
    got = sv.staff_locate("技能", point)
    if got and not got["ok"]:
        raise Refuse(got["why"])
    t = sv.now()
    while sv.now() - t < 2 or sv.robot.state.slam != 3:  # 先等旧状态过去
        if sv.now() - t > 30:
            return {"point": point, "failed": "30 秒没有找回位置", "seconds": 30.0}
        yield
    return {"point": point, "name": sv._name(point), "seconds": round(sv.now() - t, 1)}


# ================= 问答、导购与交易 =================
def _check_ask(sv, a, got, run):
    rows = [grounded(sv, got["answer"], got["skus"], a.get("text", ""))]
    if got["kind"] == "unknown" or not got["answer"]:
        rows.append(("给出了回答", False, "没有听懂"))
    return rows


@skill("ask", "店铺与商场问答", check=_check_ask, alone=False,
       use="回答营业时间、设施位置、停车、退换、材质洗护、价格库存等问题", takes={"text": "顾客的原话，可以是武汉话"}, gives="回答、主题、涉及的商品",
       before="店方资料已载入", fails="资料里没有就明说不清楚，并提出请店员来，不编", proof="回答里的金额逐个到店方资料里找出处")
def ask(sv, text):
    r = talk(sv).hear(need_text(text, "问题"))
    return {"answer": r.text, "topic": r.topic, "kind": r.kind, "skus": r.skus}
    yield


def _check_advise(sv, a, got, run):
    rows, need = [], got["need"]
    items = [sv.kb.items[p["sku"]] for p in got["picks"]]
    rows.append(("在售", all(i.on for i in items), "、".join(i.name for i in items) or "没有推荐商品"))
    top = need.get("budget", {}).get("max")
    if top and not got["relaxed"]:
        rows.append(("不超预算", all(i.now <= top for i in items), f"预算 {top} 元，推荐 {'、'.join(f'{i.now} 元' for i in items)}"))
    size = need.get("size")
    if size and not got["relaxed"]:
        rows.append(("尺码有货", all(not size_fits(i, size) or sv.led.stock(i.sku, size) != 0 for i in items), f"{size} 码库存 {[sv.led.stock(i.sku, size) for i in items]}"))
    if got["relaxed"]:
        rows.append(("说明了没满足哪一条", bool(re.search(r"没有|不够|超|贵|缺|卖完|暂时|只剩", got["answer"])), got["answer"][:40]))
    return [*rows, grounded(sv, got["answer"], [i.sku for i in items], f"{a.get('text', '')} {top or ''}")]


@skill("advise", "个性化导购推荐", check=_check_advise, alone=False,
       use="把模糊的需求变成具体款式：场合、预算、颜色、身材、材质，可以多句一起给", takes={"text": "需求，多句用分号隔开，例如 面试穿的大衣；一千五以内；M码"}, gives="推荐的款式、价格、有货的尺码、推荐理由",
       before="有上架商品", fails="没有完全符合的，就说清楚差在哪里，再给最接近的；信息太少会反问一句", proof="把推荐的每一款和预算、尺码、实时库存重新比对")
def advise(sv, text):
    d, r = talk(sv), None
    for s in re.split(r"[；;。\n]", need_text(text, "需求")):
        if s.strip():
            r = d.hear(s)
    want = {k: v for k, v in d.want.items() if v}
    skus = [s for s in (d.offers or r.skus) if s in sv.kb.items]
    return {"answer": r.text, "kind": r.kind, "need": want, "relaxed": r.topic == "缺货替代" or bool(re.search(r"没有(?:完全)?|暂时", r.text[:12])), "picks": [pick_row(sv, s) for s in skus]}
    yield


def _check_order(sv, a, got, run):
    o = sv.led.order(got["order"])
    due = sum(sv.kb.items[x["sku"]].now * x["qty"] for x in o["lines"]) - o["discount"]
    held = all(b is None or sv.led.stock(s, z) == b - q for s, z, b, q in got["before"])
    return [("金额", o["due"] == due and str(due) in got["readback"], f"按店方表格重算 {due} 元，订单 {o['due']} 元，下单前念给顾客的也是这个数"),
            ("占住库存", held or o["state"] != "confirmed", "下单后可售件数相应减少"),
            ("可以取货", bool(re.fullmatch(r"\d{3}", o["code"])), f"取货码 {o['code']}，状态 {o['state']}")]


@skill("order", "口述下单", check=_check_order,
       use="顾客用说的点多件商品，核对清单和金额后建单，店员台同时收到备货单", takes={"text": "要买什么，多句用分号隔开，例如 驼色大衣M码一件；再要一个黑色手袋"}, gives="核对话术、取货码、应付金额、清单",
       before="有上架商品，没有正在进行的接待", fails="缺货、缺尺码或听不清时不建单，说明原因", proof="按店方表格重算金额，检查库存占用和取货码")
def order(sv, text):
    d, r = talk(sv), None
    for s in re.split(r"[；;。\n]", need_text(text, "要买什么")):
        if s.strip():
            r = d.hear(s)
    if r.kind == "cart":
        r = d.hear("就这些")
    if r.kind != "confirm":
        raise Refuse(f"还不能下单：{r.text}")
    before = [(c.sku, c.size, sv.led.stock(c.sku, c.size), c.qty) for c in d.cart]
    readback = r.text
    act = next(x for x in d.hear("确认").do if x["act"] == "order")
    sid = tag(sv)
    o, why = sv.led.create_order(sid, act["lines"], act["total"], act["discount"], act["promo"])
    if not o:
        raise Refuse(why)
    sv._ticket("备货", f"取货码 {o['code']}：" + "、".join(f"{x['name']}{x['size']}×{x['qty']}" for x in o["lines"]) + f"，应付{o['due']}元", "cashier" if "cashier" in sv.site["points"] else "", session=sid)
    return {"order": o["id"], "code": o["code"], "due": o["due"], "discount": o["discount"], "lines": o["lines"], "readback": readback, "before": before}
    yield


def _check_handoff(sv, a, got, run):
    t = sv.led.db.execute("select * from ticket where id=?", (got["ticket"],)).fetchone()
    rows = [("工单入账", bool(t) and t["kind"] == got["category"], f"工单 {got['ticket']}：{t and t['kind']}，{t and t['detail']}")]
    if got.get("waited") is not None:
        rows.append(("店员接单", t["state"] in ("taken", "done"), f"{got['waited']} 秒后接单，处理结果：{t['result'] or '处理中'}"))
    return rows


@skill("handoff", "问题受理与转人工", check=_check_handoff, alone=False,
       use="把投诉、商品问题、设备问题和安全情况分类登记，转给对应的店员，并跟到接单", takes={"text": "顾客说的问题", "wait": "等店员接单的秒数，默认不等"}, gives="分类、是否加急、工单号、店员多久接单",
       before="无", fails="没人接就按时间再次提醒并加急；说得太笼统会先反问", proof="从账本里读回工单，核对分类、状态和处理结果")
def handoff(sv, text, wait=0):
    d = talk(sv)
    r = d.hear(need_text(text, "问题"))
    act = next((x for x in r.do if x["act"] == "ticket"), None)
    if not act:
        raise Refuse(f"还没到登记这一步：{r.text}")
    tid = sv._ticket(act["kind"], act["detail"], act.get("place") or sv._here() or "", act.get("urgent", False), session=tag(sv))
    got = {"ticket": tid, "category": act["kind"], "urgent": bool(act.get("urgent")), "answer": r.text}
    t, wait = sv.now(), min(float(wait or 0), LIMIT - 20)
    while wait and sv.now() - t < wait:
        if sv.led.db.execute("select state from ticket where id=?", (tid,)).fetchone()["state"] != "open":
            return {**got, "waited": round(sv.now() - t, 1)}
        yield
    return {**got, "failed": f"等了 {wait:g} 秒还没人接单"} if wait else got


def _check_coupon(sv, a, got, run):
    n = sv.led.db.execute("select count(*) c from coupon where code=? and state='used'", (got["code"],)).fetchone()["c"]
    return [("只能用一次", got["again"] is False, "第二次核销被拒绝"), ("账本记录", n == 1, f"券码 {got['code']} 已核销 {n} 次")]


@skill("coupon", "领券与核销", check=_check_coupon, alone=False,
       use="按活动规则发券，店员核销，限量、限一次", takes={"promo": "活动编号或名称"}, gives="券码、核销结果、重复核销是否被拒",
       before="活动在有效期内、还有余量", fails="不在有效期或发完了就说明，不发券", proof="同一张券核销两次，第二次必须被拒，并核对账本")
def coupon(sv, promo):
    word = str(promo).strip()
    p = next((x for x in sv.kb.promos.values() if word and (word == x.code or word in x.name)), None)
    if not p:
        raise Refuse(f"没有“{word}”这个活动。可选：{'、'.join(x.name for x in sv.kb.promos.values()) or '暂无活动'}")
    if not p.active(sv.dialog.today()):
        raise Refuse(f"{p.name}不在有效期内")
    code = give(sv, p)
    if not code:
        raise Refuse(f"{p.name}今天的名额已经发完")
    ok, _ = sv.led.use_coupon(code, "技能核验")
    again, _ = sv.led.use_coupon(code, "技能核验")
    return {"promo": p.name, "code": code, "used": ok, "again": again}
    yield


def _check_style(sv, a, got, run):
    items = [sv.kb.items[p["sku"]] for p in got["look"]]
    return [("整套有货", all(any(sv.led.stock(i.sku, z) != 0 for z in i.sizes) or not i.sizes for i in items), "、".join(i.name for i in items)),
            ("一人一套", len({i.group for i in items}) == len(items) >= 2, "、".join(i.group for i in items)), grounded(sv, got["answer"], [i.sku for i in items])]


@skill("style", "三十秒风格测试", check=_check_style, alone=False,
       use="三个选择题测出穿搭风格，配出一整套有货的搭配，用来引流", takes={"answers": "三个答案，例如 1 2 1"}, gives="风格、整套搭配、合计",
       before="有上架商品", fails="答案听不懂会再问一次，仍不懂就按第一项算", proof="检查整套都有货、品类不重复，合计有出处")
def style(sv, answers="1 1 1"):
    picks = re.findall(r"[123一二三]", str(answers))
    if len(picks) != 3:
        raise Refuse("要三个答案，每个是 1、2 或 3")
    d = talk(sv)
    r = d.hear("测一下我适合什么风格")
    for p in picks:
        r = d.hear("第" + {"1": "一", "2": "二", "3": "三"}.get(p, p) + "个")
    if r.kind != "style_done":
        raise Refuse(r.text)
    return {"answer": r.text, "style": (re.search(r"您是(.+?)！", r.text) or ["", ""])[1], "look": [pick_row(sv, s) for s in r.skus]}
    yield


# ================= 表达与运营 =================
def _check_explain(sv, a, got, run):
    i = sv.kb.items[got["sku"]]
    rows = [("价格属实", f"{i.now}元" in got["said"], f"店方表格 {i.now} 元"), grounded(sv, got["said"], [i.sku])]
    rows.append(("说完了", got["spoken"] is True, f"播报 {got['seconds']} 秒"))
    g = got.get("gesture")
    if g is not None:
        rows.append(("动作执行", g, "运控应答成功" if g else "运控没有执行动作"))
    return rows


@skill("explain", "商品讲解", check=_check_explain,
       use="对着一款商品，语音、手势和表情一起讲清价格、面料、版型和库存", takes={"item": "款号或款名"}, gives="讲解词、播报用时、动作有没有执行",
       before="没有正在进行的接待，机器人站稳时才做动作", fails="动作做不了只说不动；本地播报坏了改用机器人自带的声音", proof="讲解词里的价格和店方表格比对，并核对播报和动作的回执")
def explain(sv, item):
    i, d = item_of(sv, item), talk(sv)
    d.focus, d.offers = i.sku, [i.sku]
    r = d.hear("介绍一下这款")
    t, mark = sv.now(), sv.led.event("skill_say", sku=i.sku)
    token = sv.say(r.text, cut=True, kind="商品介绍")
    sv._gesture("show")
    spoken = None
    while spoken is None and sv.now() - t < 60:
        yield
        if not sv.voice.speaking:
            spoken = not any(e["token"] == token for e in sv.led.events(("speech_failed",), after=mark))
    moved = [e for e in sv.led.events(("gesture",), after=mark)]
    return {"sku": i.sku, "name": i.name, "said": r.text, "spoken": bool(spoken), "seconds": round(sv.now() - t, 1), "gesture": bool(moved[-1].get("ok")) if moved else None}


def _check_stats(sv, a, got, run):
    one = lambda q: sv.led.db.execute(q, (got["since"], got["until"])).fetchone()["n"] or 0
    skip = "and session not in (select id from session where source='skill')"
    n = one("select count(*) n from session where started>=? and started<? and source!='skill'")
    due = one(f"select sum(due) n from orders where created>=? and created<? and paid is not null {skip}")
    ok, count, _ = sv.led.verify()
    return [("接待人次", n == got["sessions"], f"直接数会话表 {n} 次，统计 {got['sessions']} 次"), ("成交金额", due == got["revenue"], f"直接加订单表 {due} 元，统计 {got['revenue']} 元"),
            ("记录没有被改过", ok, f"{count} 条记录首尾相连")]


@skill("stats", "运营统计", check=_check_stats, alone=False,
       use="把接待、咨询主题、推荐、带路、订单、工单和可靠性汇总成可核对的数字", takes={"day": "日期，例如 2027-01-11；不填为今天"}, gives="接待、问答、带路、下单、转人工、技术可用率等指标",
       before="无", fails="没有数据就给零，不补数", proof="绕开统计程序，用另一种算法直接数原始表，并校验记录有没有被改过")
def stats(sv, day=""):
    from .ops import stats as st

    day = str(day or time.strftime("%Y-%m-%d", time.gmtime(sv.wall() + 8 * 3600)))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise Refuse("日期写成 2027-01-11 这样")
    since, until = st.day_range(day)
    k = st.kpi(sv.led, since, until)
    return {"day": day, **{x: k[x] for x in ("since", "until", "sessions", "engaged", "answers", "answer_rate", "guides", "guide_ok", "guide_first", "orders", "paid", "revenue", "tickets", "ticket_done", "coupons", "availability")}, "topics": k["topics"]}
    yield


# ================= 调度 =================
@dataclass
class Run:
    id: int
    skill: str
    args: dict
    state: str = "running"  # running / ok / failed / refused
    why: str = ""
    result: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    seconds: float = 0.0


class Skills:
    """在决策线程里逐拍推进，一次只执行一个。"""

    def __init__(self, sv):
        self.sv, self.runs, self.cur = sv, {}, None
        self.n = 0
        sv.skills = self

    def start(self, name, args=None, who=""):
        s, args, sv = REG.get(str(name)), dict(args or {}), self.sv
        if not s:
            return {"ok": False, "why": f"没有“{name}”这个技能。可选：{'、'.join(REG)}"}
        extra = set(args) - set(s.takes)
        if extra:
            return {"ok": False, "why": f"{s.title}不认识参数 {'、'.join(sorted(extra))}。可用：{'、'.join(s.takes) or '无'}"}
        if self.cur:
            return {"ok": False, "why": f"“{REG[self.cur[0].skill].title}”还没执行完"}
        if s.alone and sv.visit:
            return {"ok": False, "why": "正在接待顾客，等接待结束再用"}
        self.n += 1
        r = Run(self.n, s.name, args)
        mark = sv.led.event("skill_start", skill=s.name, args=args, who=who, run=r.id)
        self.runs[r.id] = {**vars(r)}
        for old in [k for k in self.runs if k <= r.id - 50]:
            del self.runs[old]
        self.cur = (r, None, sv.now(), mark)
        try:
            got = s.run(sv, **args)
        except TypeError as e:
            self._done("refused", why=f"参数不对：{e}")
        except Refuse as e:
            self._done("refused", why=str(e))
        else:
            self.cur = (r, got, *self.cur[2:])
            self.tick()
        return {"ok": True, "run": r.id}

    def tick(self):
        if not self.cur or self.cur[1] is None:
            return
        r, gen, t, _ = self.cur
        try:
            next(gen)
        except StopIteration as e:
            got = e.value or {}
            self._done("failed" if got.get("failed") else "ok", got, got.get("failed", ""))
        except Refuse as e:
            self._done("refused", why=str(e))
        except Exception as e:
            self._done("failed", why=f"{type(e).__name__}: {e}")
        else:
            if self.sv.now() - t > LIMIT:
                gen.close()
                if REG[r.skill].moves:
                    self.sv.mover.cancel("技能超时")
                self._done("failed", why=f"超过 {LIMIT:g} 秒没有完成")

    def _done(self, state, result=None, why=""):
        r, _, t, mark = self.cur
        self.cur = None
        r.state, r.result, r.why, r.seconds = state, result or {}, why, round(self.sv.now() - t, 1)
        if state == "ok":
            try:
                r.checks = [list(c) for c in REG[r.skill].check(self.sv, r.args, r.result, {"mark": mark})]
            except Exception as e:
                r.checks = [["核验程序", False, f"{type(e).__name__}: {e}"]]
            if not all(c[1] for c in r.checks):
                r.state, r.why = "failed", "核验没有通过：" + "、".join(c[0] for c in r.checks if not c[1])
        self.runs[r.id] = {**vars(r)}
        self.sv.led.event("skill_end", skill=r.skill, run=r.id, state=r.state, why=r.why, seconds=r.seconds, checks=r.checks)


def table() -> list[dict]:
    return [{k: getattr(s, k) for k in ("name", "title", "use", "takes", "gives", "before", "fails", "proof", "moves")} for s in REG.values()]


def text(run: dict) -> str:
    s = REG[run["skill"]]
    word = {"ok": "✓ 完成，核验通过", "failed": "✗ 没有完成", "refused": "- 没有执行", "running": "… 执行中"}[run["state"]]
    lines = [f"{s.title}  {word}{'：' + run['why'] if run['why'] else ''}  {run['seconds']} 秒"]
    for k, v in run["result"].items():
        if k not in ("before", "since", "until"):
            lines.append(f"  {k}: {v}")
    lines += [f"  {'✓' if ok else '✗'} {name}：{note}" for name, ok, note in run["checks"]]
    return "\n".join(lines)
