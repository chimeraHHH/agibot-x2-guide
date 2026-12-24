"""长稳压测：虚拟时钟下模拟整天营业，随机来客、随机故障，边跑边查不变量。

python3 -m pc2.ops.soak --hours 8 --seed 1 [--calm] [--db 账本.sqlite] [--rate 每小时来客]

跑的是真实的编排、对话和账本；机体、行人和说话时长是仿真的，所以它验证的是逻辑稳定性，
不能替代真机的电池、步态、收音和网络测试。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
import time
import traceback
from pathlib import Path

from ..robot.sim import Walker
from . import stats
from .world import World

# 顾客的目的和开场白；后面的话按机器人的追问临场回答
GOALS = [
    ("问路", 3, ["洗手间在哪里", "请问停车场怎么走", "这附近有没有吃饭的地方", "电梯在哪边", "试衣间在哪"]),
    ("问信息", 3, ["你们几点关门", "今天有什么活动", "可以退换货吗", "能用支付宝吗", "介绍一下你们店", "会员怎么办"]),
    ("找区域", 4, ["带我去看鞋子", "大衣在哪边", "带我克试衣间", "我想看看包包", "裙子在哪里", "带我去收银台"]),
    ("买一件", 5, ["想买件上班穿的大衣", "想给妈妈挑件毛衣，五百以内", "有没有显瘦的裤子", "想买双走路舒服的鞋", "一千五以下的羽绒服", "蛮想买条裙子过年穿", "有没得便宜点的外套"]),
    ("买几件", 2, ["预算两千，搭一身上班穿的", "想买一件大衣和一双鞋，三千以内", "给我配一套约会穿的，不要黑色"]),
    ("风格测试", 1, ["帮我测一下适合什么风格"]),
    ("报问题", 1, ["这件衣服上有个洞", "地上有水，好滑", "你刚才撞到我了", "我要投诉"]),
    ("找人", 1, ["帮我叫一下店员", "有没有真人"]),
    ("闲聊", 1, ["你叫什么名字", "你会跳舞吗", "今天天气怎么样", "你好可爱啊"]),
    ("说不清", 1, ["那个那个就是那个", "啊", "我家的猫昨天跑了", "帮我订张机票"]),
]
ASIDE = ["你看那边那个包", "妈妈我饿了", "走吧走吧，去喝奶茶", "这个颜色好看吗", "喂，我在万象城"]
SIZES = {"cloth": ["S码", "M码", "L码", "我一米六，一百一十斤"], "shoe": ["37码", "38", "三十九码"]}


class Customer:
    def __init__(self, w, rng):
        self.w, self.rng = w, rng
        self.goal, _, lines = rng.choices(GOALS, [g[1] for g in GOALS])[0]
        self.open = rng.choice(lines)
        self.patience = rng.randint(3, 9)
        self.body = None

    def reply(self):
        """按机器人正在等的回答来说话。"""
        d, rng = self.w.sv.dialog, self.rng
        kind = (d.expect or {}).get("kind")
        if kind == "guide":
            return rng.choice(["好的", "好", "行，走吧", "要得", "带我去吧", "不用了，我自己看看"])
        if kind == "size":
            sku = d.expect.get("sku")
            i = self.w.kb.items.get(sku)
            have = [s for s in (i.sizes if i else {}) if s]
            return rng.choice(have + ["不知道穿多大", "一米六五，一百一十斤"]) + (rng.choice(["", "码"]) if have else "")
        if kind == "confirm":
            return rng.choices(["确认", "好的，下单吧", "对，没错", "算了不买了", "第一件不要了"], [5, 4, 3, 1, 1])[0]
        if kind == "more_or_order":
            return rng.choice(["就这些，下单吧", "再看看别的", "好，就买这些"])
        if kind == "style":
            return rng.choice(["第一个", "第二个", "第三个", "A", "简单一点的"])
        if kind in ("staff", "transfer"):
            return rng.choice(["好", "不用了", "叫吧"])
        if kind == "tour":
            return rng.choice(["好啊", "不用了"])
        if kind == "issue":
            return rng.choice(["就是那件羽绒服，拉链坏了", "地上有水", "算了"])
        if self.goal in ("买一件", "买几件"):
            return rng.choice(["第一件多少钱", "就要第一件", "有没有便宜点的", "带我去看看", "第二件是什么料子", "有M码吗", "都要了", "这两件哪个好", "换个颜色", "带我去试一下"])
        if self.goal == "找区域":
            return rng.choice(["这双多少钱", "有什么推荐", "第一个有货吗", "谢谢，我自己看看"])
        return rng.choice(["谢谢", "还有别的吗", "好的知道了", "再见"])


class Shop:
    """一天的营业：来客、店员、故障。"""

    def __init__(self, seed, calm=False, rate=14.0, db=":memory:", show=None, clock=None):
        self.w = World(seed=seed, path=db, show=show, clock=clock)
        self.rng = random.Random(seed * 7919)
        self.calm, self.rate = calm, rate
        self.problems: list = []
        self.injected: list = []
        self.recover: list = []
        self.faulting = False
        self.initial = {(i.sku, s): q for i in self.w.kb.items.values() for s, q in i.sizes.items()}
        self.staff_plan: list = []
        self.guard_t = 0.0
        self.swaps = self.updates = 0

    # ---- 不变量 ----
    def check(self):
        w, sv, b = self.w, self.w.sv, self.w.body
        now = w.clock()
        moving = b.speed > 0.05
        if moving and not (sv.mover.active and sv.mode in ("lead", "back")):
            self.unsafe = getattr(self, "unsafe", 0) + 1
            if self.unsafe > 15:
                self.fault("机器人在没有任务时移动", mode=sv.mode)
        else:
            self.unsafe = 0
        if now - self.guard_t < 5:
            return
        self.guard_t = now
        held: dict = {}
        codes = []
        for o in w.led.orders(("confirmed", "paid")):
            codes.append(o["code"])
            for x in o["lines"]:
                held[(x["sku"], x["size"])] = held.get((x["sku"], x["size"]), 0) + x["qty"]
        if len(codes) != len(set(codes)):
            self.fault("取货码重复", codes=codes)
        for (sku, size), n in held.items():
            r = w.led.db.execute("select qty from stock where sku=? and size=?", (sku, size)).fetchone()
            if r and r["qty"] is not None and n > r["qty"]:
                self.fault("超卖", sku=sku, size=size, held=n, qty=r["qty"])
        if sv.visit and now - sv.visit.active > 420:
            self.fault("接待卡住", mode=sv.mode, idle=round(now - sv.visit.active))
        if sv.mode in ("lead", "back") and now - sv.mode_t > 600:
            self.fault("行走卡住", mode=sv.mode)

    def fault(self, what, **kw):
        if not any(p["what"] == what for p in self.problems):
            self.problems.append({"what": what, "t": round(self.w.clock()), **kw})

    def run(self, seconds, until=None):
        end = self.w.clock() + seconds
        while self.w.clock() < end:
            self.w.run(0.5)
            self.staff()
            self.check()
            if until and until():
                return True
        return bool(until and until())

    # ---- 店员 ----
    def staff(self):
        w, rng, now = self.w, self.rng, self.w.clock()
        seen = {p[1] for p in self.staff_plan}
        for t in w.led.tickets(("open",)):
            if ("take", t["id"]) not in seen:
                d = rng.expovariate(1 / 25)
                self.staff_plan += [(now + d, ("take", t["id"])), (now + d + rng.expovariate(1 / 70) + 5, ("done", t["id"]))]
        for o in w.led.orders(("confirmed",)):
            if ("paid", o["id"]) not in seen:
                pays = rng.random() < 0.85
                d = rng.uniform(25, 160)
                self.staff_plan.append((now + d if pays else 1e18, ("paid", o["id"])))
                if pays:
                    self.staff_plan.append((now + d + rng.uniform(20, 150), ("delivered", o["id"])))
        for at, (what, n) in [p for p in self.staff_plan if p[0] <= now]:
            self.staff_plan.remove((at, (what, n)))
            if what in ("take", "done"):
                w.sv.staff_ticket(n, "taken" if what == "take" else "done", "小李", "已处理" if what == "done" else "")
            else:
                w.sv.staff_order(n, what, "小李")
        if w.sv.mode == "fault" and w.sv.need_ok and not (w.body.faults.fallen or w.body.faults.estop):
            w.sv.staff_resume("小李")
        if w.sv.mode == "rest" and not w.body.charging:
            self.swap()

    def swap(self):
        """换电池：机身断电，程序重启。"""
        self.swaps += 1
        self.w.run(self.rng.uniform(20, 60))
        self.w.power_cut(self.rng.uniform(150, 300))
        self.w.body.battery = 97.0
        self.w.body.slam = 3
        self.w.run(15)

    # ---- 顾客 ----
    def visit(self):
        w, rng = self.w, self.rng
        c = Customer(w, rng)
        p = c.body = w.walk_in(start=rng.uniform(2.4, 3.2), stop=rng.uniform(0.9, 1.4))
        self.run(9, lambda: w.sv.visit is not None)
        if rng.random() < 0.12:  # 不理机器人，看一眼就走
            w.leave(p)
            self.run(25, lambda: w.sv.visit is None)
            return
        text = c.open
        for turn in range(c.patience):
            if w.sv.mode not in ("idle", "talk", "lead", "back") or w.body.faults.lost:
                break
            if rng.random() < 0.08:
                w.sv.hear(rng.choice(ASIDE), near=rng.random() < 0.5)
            w.tell(text)
            if w.sv.gate or w.sv.mover.active:
                self.follow(p)
            if w.sv.visit is None:
                break
            self.run(rng.uniform(0.5, 4))
            text = c.reply()
        if w.sv.visit and rng.random() < 0.7:
            w.tell("谢谢，再见")
        if p in w.body.people:
            w.leave(p)
        self.run(70, lambda: w.sv.visit is None)
        w.body.people[:] = [q for q in w.body.people if q is not p]

    def follow(self, p):
        w, rng = self.w, self.rng
        if p in w.body.people:
            p.mode = "follow"
        self.run(12, lambda: w.sv.mover.active)
        if not self.calm and w.sv.mover.active and rng.random() < 0.2:  # 正在带顾客走的时候出事
            self.run(rng.uniform(1, 5))
            self.upset(walking=True)
            w = self.w
        r = rng.random()
        if r < 0.10:
            self.run(rng.uniform(2, 6))
            w.tell(rng.choice(["停一下", "等一下"]), cut=True)
            self.run(rng.uniform(3, 10))
            w.tell("继续走吧")
        elif r < 0.18:
            self.run(rng.uniform(2, 6))
            w.tell(rng.choice(["算了，先去试衣间", "还是先去看包包吧", "不去了"]), cut=True)
        elif r < 0.24 and p in w.body.people:  # 走着走着人没了
            self.run(rng.uniform(2, 5))
            w.leave(p)
        elif r < 0.32:
            self.run(rng.uniform(1, 4))
            w.tell(rng.choice(["还有多远", "几点关门"]), cut=True)
        self.run(240, lambda: not w.sv.mover.active and not w.sv.gate)
        if p in w.body.people and p.mode == "follow":
            p.mode = "stand"
        w.hush()

    # ---- 故障 ----
    def upset(self, walking=False):
        """随机注入一种故障，解除后要在限定时间内自己恢复服务。"""
        w, rng, f = self.w, self.rng, self.w.body.faults
        x, y = w.front(rng.uniform(1.0, 2.0) if not walking else 1.1)
        kinds = {
            "遥控接管": (lambda: setattr(f, "remote", "rc"), lambda: setattr(f, "remote", ""), 30),
            "急停": (lambda: setattr(f, "estop", True), lambda: setattr(f, "estop", False), 25),
            "定位丢失": (lambda: setattr(f, "lost", True), lambda: (setattr(f, "lost", False), setattr(w.body, "slam", 3)), 12),
            "请求与反馈丢包": (lambda: (setattr(f, "drop_request", 0.4), setattr(f, "drop_response", 0.4)), lambda: (setattr(f, "drop_request", 0.0), setattr(f, "drop_response", 0.0)), 200),
            "导航无响应": (lambda: setattr(f, "nav_dead", True), lambda: setattr(f, "nav_dead", False), 60),
            "关节过温": (lambda: setattr(f, "hot", True), lambda: setattr(f, "hot", False), 80),
            "播报失败": (lambda: setattr(f, "mute", True), lambda: setattr(f, "mute", False), 25),
            "通道被挡": (lambda: w.body.obstacles.append((x, y, 0.3) if walking else (4.6, 2.0, 0.35)), w.body.obstacles.clear, 150),
            "有人站着不让": (lambda: w.body.people.append(Walker(x, y, "stand", yields=False, until=w.clock() + 60)), lambda: None, 60),
            "摔倒": (lambda: setattr(f, "fallen", True), lambda: setattr(f, "fallen", False), 40),
            "谎报到达": (lambda: setattr(f, "fake_finish", True), lambda: setattr(f, "fake_finish", False), 60),
            "断电重启": (None, None, 0),
        }
        name = rng.choices(list(kinds), [4, 3, 3, 3, 2, 2, 2, 3, 3, 1, 1, 2])[0]
        on, off, length = kinds[name]
        name_full = ("带路中" if walking else "空闲时") + name
        self.injected.append(name_full)
        w.led.event("injected", name=name_full)
        if on is None:
            if w.path == ":memory:":
                return
            self.w.power_cut(rng.uniform(20, 60))
            self.w.run(10)
            t = w.clock()
        else:
            on()
            self.faulting = True
            self.run(rng.uniform(0.6, 1.4) * length)
            off()
            self.faulting = False
            t = w.clock()
        ok = self.run(120, lambda: self.w.sv.mode in ("idle", "talk", "lead", "back"))
        self.recover.append((name_full, round(self.w.clock() - t, 1), ok))
        if not ok:
            self.fault("故障解除后没有恢复服务", kind=name_full, mode=self.w.sv.mode)

    def day(self, hours, close=True):
        w, rng = self.w, self.rng
        w.run(5)
        end = w.clock() + hours * 3600
        next_fault = w.clock() + rng.expovariate(1 / 1500)
        next_kb = w.clock() + rng.uniform(1800, 5400)
        while w.clock() < end:
            self.run(rng.expovariate(self.rate / 3600))
            if self.w.clock() >= next_kb:  # 营业中更新资料
                next_kb = self.w.clock() + rng.uniform(5400, 9000)
                self.updates += 1
                self.w.sv.staff_reload(self.w.kb, "店长")
                self.w.sv.staff_stock(rng.choice(list(self.w.kb.items)), rng.choice(["M", "L", "38"]), rng.randint(0, 6), "店长")
            if not self.calm and self.w.clock() >= next_fault:
                next_fault = self.w.clock() + rng.expovariate(1 / 1500)
                if rng.random() < 0.5 and self.w.sv.mode == "idle":
                    self.w.sv.staff_go(rng.choice([p for p, v in self.w.site["points"].items() if v.get("kind") not in ("way", "home")]), "小李")
                    self.w.run(4)
                self.upset()
                continue
            self.visit()
        self.w.body.people.clear()
        self.run(150, lambda: self.w.sv.mode == "idle")
        if close:
            self.w.sv.close()


def run(seed, hours, calm=False, rate=14.0, db=None):
    t0 = time.perf_counter()
    tmp = None
    if not db:
        tmp = tempfile.TemporaryDirectory()
        db = str(Path(tmp.name) / "shop.sqlite")
    s = Shop(seed, calm, rate, db)
    crash = ""
    try:
        s.day(hours)
    except Exception:
        crash = traceback.format_exc()
        s.fault("程序异常", trace=crash[-900:])
    led = s.w.led
    for e in led.events(("dialog_error",)):
        s.fault("对话出错", text=e["text"], why=e["why"], where=e["where"][-300:])
    ok, n, why = led.verify()
    if not ok:
        s.fault("账本哈希链断裂", why=why)
    if led.db.execute("pragma integrity_check").fetchone()[0] != "ok":
        s.fault("数据库损坏")
    sold: dict = {}
    for o in led.orders(("delivered",)):
        for x in o["lines"]:
            sold[(x["sku"], x["size"])] = sold.get((x["sku"], x["size"]), 0) + x["qty"]
    k = stats.kpi(led, 0, 1e18)
    k.pop("trips")
    rec: dict = {}
    for name, sec, good in s.recover:
        rec.setdefault(name, []).append((sec, good))
    out = {"seed": seed, "hours": hours, "calm": calm, "problems": s.problems, "events": n, "swaps": s.swaps, "updates": s.updates,
           "injected": len(s.injected), "recovered": sum(r[2] for r in s.recover), "recovery": {a: {"次数": len(b), "恢复": sum(g for _, g in b), "最长秒": max(t for t, _ in b)} for a, b in rec.items()},
           "kpi": k, "wall_s": round(time.perf_counter() - t0, 1)}
    led.db.close()
    if tmp:
        tmp.cleanup()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="虚拟时钟长稳压测")
    ap.add_argument("--hours", type=float, default=8)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--rate", type=float, default=14, help="每小时来客批次")
    ap.add_argument("--calm", action="store_true", help="不注入故障")
    ap.add_argument("--db")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = run(a.seed, a.hours, a.calm, a.rate, a.db)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        k = r["kpi"]
        print(f"种子 {r['seed']}：{r['hours']} 小时，事件 {r['events']} 条，用时 {r['wall_s']} 秒")
        print(f"接待 {k['engaged']} 批，对话 {k['turns']} 轮，带路 {k['guide_ok']}/{k['guides']}，订单 {k['orders']}，已交付 {k['order_states'].get('已交付', 0)}，工单 {k['ticket_done']}/{k['tickets']}")
        print(f"注入故障 {r['injected']} 次，恢复 {r['recovered']} 次；换电 {r['swaps']} 次；技术可用率 {k['availability']}；最长连续 {k['steady_h']} 小时")
        print("发现的问题：", json.dumps(r["problems"], ensure_ascii=False) if r["problems"] else "无")
    return 1 if r["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
