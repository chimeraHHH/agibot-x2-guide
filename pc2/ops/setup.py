"""现场调试：建图、标点、走线、试走、听力和动作测试。

都在手机网页上点，全部由决策线程执行。会改场地资料或让机器人走动的操作，要先结束营业。
场地文件每次改动都留旧版，可以一步步退回。
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
from collections import deque
from copy import deepcopy
from pathlib import Path

from ..brain.judge import check, rows
from ..brain.pick import choose
from ..flow.route import RouteError, Router, audit, thin
from . import stats

CASES = ("一切正常", "有人站在路上", "过道放了东西", "顾客半路停下", "目标位置有人")  # 对照测试时现场能安全布置的情况
EXAM = Path(__file__).with_name("exam.tsv")
KINDS = {"home": "接待点", "exit": "门口", "way": "途经点", "": "普通点位"}
WALK = "试走"


def save_site(path, site):
    """先写临时文件再替换，断电也不会留下半个文件；旧版留底 40 份。"""
    path = Path(path)
    old = path.parent / "site_history"
    old.mkdir(parents=True, exist_ok=True)
    if path.exists():
        n = max((int(p.stem) for p in old.glob("*.json") if p.stem.isdigit()), default=0) + 1
        shutil.copy2(path, old / f"{n:05d}.json")
        for p in sorted(old.glob("*.json"))[:-40]:
            p.unlink()
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(site, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _way(text) -> str:
    """位置说明会拼进“某某在……”，所以去掉开头的“在”和句末的句号。"""
    return re.sub(r"^(?:就)?(?:在|位于)", "", str(text).strip().strip("。"))[:40]


class Setup:
    def __init__(self, sv, home):
        self.sv, self.home = sv, Path(home)
        self.path = self.home / "site.json"
        self.now = sv.now
        self.poses: deque = deque(maxlen=30)
        self.trail = None  # 正在走线：{"from": 点位, "line": [(x, y)]}
        self.mapping = False
        self.saving = None  # 正在等地图：{"name", "since", "next", "new"}
        self.note = ""  # 最近一次操作的结果，页面顶部显示
        self.queue: list = []
        self.next_t = 0.0
        self.listen = False
        self.heard: deque = deque(maxlen=6)
        self.exam = None
        self.case, self.back = "", False
        self.acted = None
        self.probe = None  # 正在做定位自检
        self.view: dict = {}
        self.view_t = -1.0
        self.looked = -1e9  # 网页最近一次来取数据的时间；没人看就不算
        self.walks = [self._walk_row(e) for e in sv.led.events(("walk_test",), limit=400) if e.get("map") == self._map_id()]
        sv.setup = self

    # ================= 随主循环运行 =================
    def tick(self):
        now, s = self.now(), self.sv.robot.state
        if s.pose and (not self.poses or s.pose.t > self.poses[-1][0]):
            self.poses.append((s.pose.t, s.pose.x, s.pose.y, s.pose.yaw))
            if self.trail is not None and s.slam == 3:
                line = self.trail["line"]
                if not line or math.dist(line[-1], (s.pose.x, s.pose.y)) > 0.05:
                    line.append((s.pose.x, s.pose.y))
        w = self.saving
        if w and now >= w["next"]:
            if now - w["since"] > 150:
                self.saving, self.note = None, f"等了两分半还没有地图“{w['name']}”，请在机器人 App 里看看有没有保存成功"
            else:
                w["next"] = now + 5
                self.sv.robot.fetch_map(w["name"])
        if self.queue and not self.sv.mover.active and now >= self.next_t:
            if self.sv.shop_open or self.sv.mode != "closed":
                self.queue, self.note = [], "试走已中断"
            else:
                self._walk(*self.queue.pop(0))
        if self.probe:
            self._probing(now)
        if now - self.view_t > 0.25 and now - self.looked < 5:
            self.view_t, self.view = now, self._view()

    def on(self, ev) -> bool:
        """先过目机器人事件；返回 True 表示不用再按营业流程处理。"""
        kind = ev["type"]
        if kind == "map":
            self._got_map(ev)
            return True
        if kind == "log" and ev["kind"] in ("gesture", "stand"):
            self.acted = {**ev["data"], "what": ev["kind"]}
        if kind == "heard" and self.sv.mode == "closed" and (self.listen or self.exam):
            self._listen(ev)
            return True
        return False

    def look(self):
        """给网页线程用：要一份页面数据。"""
        self.looked = self.now()
        return self.view

    # ================= 操作入口 =================
    def do(self, op, who="", **a):
        fn = getattr(self, "op_" + str(op), None)
        if not fn:
            return {"ok": False, "why": "不支持的操作"}
        got = fn(who=who, **a)
        self.view_t, self.view = self.now(), self._view()
        return {"ok": True} if got is None else got if isinstance(got, dict) else {"ok": False, "why": got}

    def _busy(self):
        """改场地、让机器人走之前的条件。返回不满足的原因。"""
        sv = self.sv
        if sv.shop_open:
            return "请先点“结束营业”再调试"
        if sv.mover.active:
            return "机器人正在走，请先停下"
        return ""

    # ---- 地图 ----
    def op_map_start(self, who=""):
        why = self._busy()
        if why:
            return why
        self.sv.robot.mapping(True)
        self.mapping, self.saving = True, None
        self.note = "正在建图。用遥控器慢慢走，沿墙一圈、每条通道来回一趟，最后回到起点"
        self.sv.led.event("map_start", who=who)

    def op_map_save(self, name="", who=""):
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", name or ""):
            return "地图名用 2 到 32 位字母、数字或下划线"
        if not self.mapping:
            return "还没有开始建图"
        self.sv.robot.mapping(False, name)
        self.mapping, self.saving = False, {"name": name, "since": self.now(), "next": self.now() + 3}
        self.note = f"正在保存地图“{name}”，最长要两分钟，请不要断电"
        self.sv.led.event("map_save", who=who, name=name)

    def op_map_use(self, name="", who=""):
        """使用机器人里已有的地图，例如用官方 App 建好的。"""
        why = self._busy()
        name = name or self.sv.robot.state.map_name
        if why or not name:
            return why or "请填地图名，和机器人 App 里看到的一致"
        self.saving = {"name": name.strip()[:64], "since": self.now() - 130, "next": self.now()}
        self.note = f"正在读取地图“{name}”"

    def _got_map(self, ev):
        w = self.saving
        if not ev["ok"] or not w or w["name"] != ev["name"]:
            return
        self.saving = None
        site, m = deepcopy(self.sv.site), ev["map"]
        changed = str(site.get("map", {}).get("id", "")) != m["id"]
        if not changed and "yaw_sign" in site.get("map", {}):
            m["yaw_sign"] = site["map"]["yaw_sign"]
        site["map"] = m
        lost = [k for k, p in site["points"].items() if p.get("x") is not None]
        if changed and lost:
            for k in lost:
                for f in ("x", "y", "yaw"):
                    site["points"][k].pop(f, None)
            site["points"] = {k: p for k, p in site["points"].items() if p.get("kind") != "way"}
            site["paths"], self.walks = [], []
        if ev.get("png"):
            (self.home / "map.png").write_bytes(ev["png"])
        else:
            (self.home / "map.png").unlink(missing_ok=True)
        self._store(site, "地图", "")
        self.note = f"地图“{m['name']}”已启用（编号 {m['id']}）" + ("。换了地图，点位和路线要重新标" if changed and lost else "") + ("。没有权限读地图文件，像素原点是推算的，请核对定位" if m.get("from") == "guess" else "")
        self.sv.led.event("map_use", name=m["name"], map=m["id"], changed=changed)
        self.sv.last_pose = None
        self.sv.staff_locate()

    def op_locate(self, point="", who=""):
        return self.sv.staff_locate(who, point)

    def op_place_ok(self, who=""):
        self.sv.staff_place_ok(who)

    def op_probe(self, who=""):
        """定位自检：在一个朝向和建图起点明显不同的地方重新定位，看看朝向的正负怎么写才对。"""
        why = self._busy()
        at, bad = self._still()
        if why or bad:
            return why or bad
        if not 0.5 < abs(at[2]) < 2.7:
            return "请先把机器人转到和建图起点相差 30 到 150 度的方向，再做自检"
        self.probe = {"want": at, "left": [1, -1], "since": None, "who": who}
        self.note = "正在自检定位，大约半分钟，请不要碰机器人"

    def _probing(self, now):
        q, s = self.probe, self.sv.robot.state
        if q["since"] is not None:
            settled = s.slam == 3 and s.pose and s.pose.t > q["since"] + 3
            if now - q["since"] < 7 or (not settled and now - q["since"] < 25):
                return
            off = s.pose.to(*q["want"][:2]) if settled else 99
            turn = abs((s.pose.yaw - q["want"][2] + math.pi) % (2 * math.pi) - math.pi) if settled else 9
            sign = self.sv.site["map"].get("yaw_sign", 1)
            self.sv.led.event("locate_test", who=q["who"], sign=sign, ok=off < 0.4 and turn < 0.3, off=round(off, 2), turn=round(math.degrees(turn)))
            if off < 0.4 and turn < 0.3:
                self.probe, self.note = None, f"定位自检通过，偏差 {off:.2f} 米"
                save_site(self.path, self.sv.site)
                return
        if not q["left"]:
            self.probe, self.note = None, "定位自检没有通过。请推回建图起点重新定位；以后重启都从接待点开始"
            self.sv.site["map"].pop("yaw_sign", None)
            return
        self.sv.site["map"]["yaw_sign"] = q["left"].pop(0)
        q["since"] = now
        self.sv.guess = list(q["want"])
        self.sv.robot.relocalize(q["want"])

    # ---- 点位 ----
    def _still(self):
        """最近一秒的平均位置；还在动、没定位就不给标。"""
        s, now = self.sv.robot.state, self.now()
        if s.slam != 3 or not s.pose or now - s.pose.t > 2:
            return None, "机器人还不知道自己在哪，请先重新定位"
        near = [p for p in self.poses if now - p[0] <= 1.0]
        if len(near) < 5:
            return None, "位置数据太少，请稍等一秒再标"
        x, y = sum(p[1] for p in near) / len(near), sum(p[2] for p in near) / len(near)
        if max(math.dist((x, y), p[1:3]) for p in near) > 0.06:
            return None, "机器人还在动，停稳一秒再标"
        yaw = math.atan2(sum(math.sin(p[3]) for p in near), sum(math.cos(p[3]) for p in near))
        return (round(x, 3), round(y, 3), round(yaw, 4)), ""

    def op_mark(self, id="", name="", kind="", say="", who=""):
        """把机器人现在站的位置和朝向记成一个点位；正在走线时顺便把走过的路存成路线。"""
        why = self._busy()
        at, bad = self._still()
        if why or bad:
            return why or bad
        site = deepcopy(self.sv.site)
        pts = site["points"]
        if not id:
            name = re.sub(r"\s", "", str(name))[:12]
            if not name:
                name = f"途经点{sum(p.get('kind') == 'way' for p in pts.values()) + 1}"
                kind = "way"
            if any(p["name"] == name for p in pts.values()):
                return f"已经有叫“{name}”的点位，请直接选它"
            power = re.search("换电|充电", name) and "charge" not in pts  # 电量低时机器人自己去这里
            id = "charge" if power else next(f"p{n}" for n in range(1, 1000) if f"p{n}" not in pts)
            pts[id] = {"name": name, "aliases": [], "say": _way(say), "kind": kind if kind in KINDS else ""}
        elif id not in pts:
            return "没有这个点位"
        near = [p["name"] for k, p in pts.items() if k != id and p.get("x") is not None and math.dist((p["x"], p["y"]), at[:2]) < 0.35]
        if near:
            return f"离“{near[0]}”不到 35 厘米，两个点位会分不清"
        moved = pts[id].get("x") is not None and math.dist((pts[id]["x"], pts[id]["y"]), at[:2]) > 0.3
        pts[id].update(x=at[0], y=at[1], yaw=at[2])
        if moved:  # 点位挪了，接在它上面的旧路线端点不再可信
            site["paths"] = [p for p in site["paths"] if id not in p[:2]]
        joined = ""
        if self.trail is not None:
            a = self.trail["from"]
            if a and a != id and a in pts:
                line = thin([(pts[a]["x"], pts[a]["y"]), *self.trail["line"], at[:2]])
                via = [[round(x, 2), round(y, 2)] for x, y in line[1:-1]]
                site["paths"] = [p for p in site["paths"] if set(p[:2]) != {a, id}] + [[a, id, {"via": via}]]
                joined = f"，并记下从{pts[a]['name']}过来的路"
            self.trail = {"from": id, "line": [at[:2]]}
        bad = self._store(site, "标点", who)
        if bad:
            return bad
        self.note = f"已标好“{pts[id]['name']}”{joined}" + ("。点位挪动过，连着它的路线要重新走一遍" if moved else "")
        self.sv.led.event("mark", who=who, point=id, name=pts[id]["name"], x=at[0], y=at[1], yaw=at[2])

    def op_trail(self, on=True, who=""):
        """走线：推着或遥控机器人从一个点位走到另一个点位，走过的路就是安全路线。"""
        why = self._busy()
        if why:
            return why
        if not on:
            self.trail, self.note = None, "已停止记录路线"
            return
        p = self.sv.robot.state.pose
        if not p or self.sv.robot.state.slam != 3:
            return "机器人还不知道自己在哪，请先重新定位"
        a = self.sv.router.at(p.x, p.y, 0.5)
        self.trail = {"from": a, "line": [(p.x, p.y)]}
        self.note = f"开始记录，从{self.sv._name(a)}出发。走到下一个点位停稳后点“标在这里”" if a else "开始记录。先在起点停稳，点“标在这里”"

    def op_point(self, id="", who="", **f):
        """改名称、别名、位置说明等。"""
        site = deepcopy(self.sv.site)
        p = site["points"].get(id)
        if not p:
            return "没有这个点位"
        if "name" in f:
            f["name"] = re.sub(r"\s", "", str(f["name"]))[:12]
            if not f["name"] or any(q["name"] == f["name"] for k, q in site["points"].items() if k != id):
                return "名称不能空，也不能和别的点位重名"
            p["name"] = f["name"]
        if "say" in f:
            p["say"] = _way(f["say"])
        if "aliases" in f:
            p["aliases"] = [a for a in re.split(r"[\s,，、]+", str(f["aliases"])) if a][:12]
        if "private" in f:
            p["private"] = bool(f["private"])
        return self._store(site, "点位资料", who)

    def op_drop(self, id="", who=""):
        why = self._busy()
        site = deepcopy(self.sv.site)
        p = site["points"].get(id)
        if why or not p:
            return why or "没有这个点位"
        if id.startswith("p") and id[1:].isdigit():
            del site["points"][id]
        else:
            for f in ("x", "y", "yaw"):
                p.pop(f, None)  # 常用点位只清坐标，名称和说明留着
        site["paths"] = [r for r in site["paths"] if id not in r[:2]]
        return self._store(site, f"清除{p['name']}", who)

    def op_link(self, a="", b="", who=""):
        """两个点位之间直着能走，不用再走一遍。"""
        why = self._busy()
        site = deepcopy(self.sv.site)
        if why or a == b or any(site["points"].get(k, {}).get("x") is None for k in (a, b)):
            return why or "请选两个标好坐标的点位"
        site["paths"] = [r for r in site["paths"] if set(r[:2]) != {a, b}] + [[a, b]]
        return self._store(site, "连线", who)

    def op_unlink(self, a="", b="", who=""):
        why = self._busy()
        site = deepcopy(self.sv.site)
        site["paths"] = [r for r in site["paths"] if set(r[:2]) != {a, b}]
        return why or self._store(site, "删线", who)

    def op_undo(self, who=""):
        """退回上一次改动之前的场地文件。"""
        why = self._busy()
        old = sorted((self.path.parent / "site_history").glob("*.json"))
        if why or not old:
            return why or "没有可以退回的改动"
        site = json.loads(old[-1].read_text(encoding="utf8"))
        got = self.sv.staff_site(site, who)
        if got and not got.get("ok", True):
            return got["why"]
        os.replace(old[-1], self.path)
        self.trail, self.note = None, "已退回上一步"

    def _store(self, site, what, who):
        try:
            Router(site["points"], site["paths"])
        except RouteError as e:
            return str(e)
        got = self.sv.staff_site(site, who)
        if got and not got.get("ok", True):
            return got["why"]
        save_site(self.path, site)

    # ---- 试走 ----
    def op_walk(self, point="", who=""):
        why = self._busy()
        if why:
            return why
        self.queue = []
        return self._walk(point)

    def op_versus(self, point="", case="", rounds=1, who=""):
        """对照测试：基线和本程序从接待点出发，各走一趟同一个点位。每组换一次先后，免得总让一边占便宜。"""
        why = self._busy()
        if why:
            return why
        r, home, p = self.sv.router, self.sv.home, self.sv.robot.state.pose
        if case not in CASES:
            return "请先选现场布置"
        if point == home or home not in r.points:
            return "请选接待点以外的点位"
        legs = [] if p and p.to(*r._xy(home)) < 0.6 else [(home, False, "", True)]
        done = sum(1 for w in self.walks if w["case"] == case and w["plain"])
        for i in range(max(1, min(10, int(rounds)))):
            for plain in ((True, False) if (done + i) % 2 == 0 else (False, True)):
                legs += [(point, plain, case), (home, False, "", True)]
        self.queue = legs
        self.note = "对照测试开始，请先布置好现场"
        self.next_t = self.now() + 3
        self.sv.led.event("versus", who=who, goal=point, case=case, legs=len(legs))

    def op_round(self, rounds=1, who=""):
        """依次走遍所有点位，每次都回接待点，自动记录结果。"""
        why = self._busy()
        if why:
            return why
        r, home = self.sv.router, self.sv.home
        if home not in r.points or not r.edges:
            return "还没有标好接待点和路线"
        x, y = r._xy(home)
        goals = [k for k, p in r.points.items() if k != home and p.get("kind") != "way" and r.reach(x, y, k)]
        self.queue = [(g,) for _ in range(max(1, min(20, int(rounds)))) for k in goals for g in (k, home)]
        self.note = f"开始依次试走 {len(goals)} 个点位，共 {len(self.queue)} 段"
        self.sv.led.event("walk_round", who=who, legs=len(self.queue))

    def op_halt(self, who=""):
        self.queue = []
        self.sv.mover.cancel("试走停止", "cancelled")
        self.note = "已停止试走"

    def op_judge(self, ok=True, cm=None, note="", who=""):
        """人工验收最近一次到点：是否合格、实际偏差多少厘米。"""
        last = next((w for w in reversed(self.walks) if "judge" not in w), None)
        if not last:
            return "没有待验收的试走"
        cm = float(cm) if cm not in (None, "") else None
        last["judge"], last["cm"] = bool(ok), cm
        self.sv.led.event("walk_judge", who=who, walk=last["id"], goal=last["goal"], ok=bool(ok), cm=cm, note=str(note)[:80])

    def _walk(self, point, plain=False, case="", back=False):
        """case：对照测试的现场布置；plain：这一趟走基线；back：对照测试里走回起点，不计成绩。"""
        self.case, self.back = case, back
        job, why = self.sv.mover.go(point, purpose=WALK, plain=plain)
        if not job:
            self.queue = []
            self.note = f"没有出发：{why}"
            return why
        self.note = "正在走回起点，这一趟不计成绩" if back else f"正在走去{self.sv._name(point)}" + (f"，这一趟是{'基线' if plain else '本程序'}" if case else "")

    def walked(self, job):
        p = self.sv.robot.state.pose
        g = self.sv.router.points[job.goal]
        off = round(p.to(g["x"], g["y"]), 2) if p else None
        turn = round(abs(math.degrees((p.yaw - g["yaw"] + math.pi) % (2 * math.pi) - math.pi))) if p else None
        d = {"goal": job.goal, "ok": job.outcome in ("arrived", "near"), "outcome": job.outcome, "why": job.why, "seconds": round(job.ended - job.begun, 1), "meters": round(job.walked, 1),
             "error": off, "turn": turn, "attempts": job.tries + 1, "blocks": job.blocks, "map": self._map_id()}
        self.next_t = self.now() + 3
        if self.back:
            self.back = False
            if not d["ok"]:
                self.queue, self.note = [], f"没能走回接待点：{job.why}。对照测试已停止"
            return
        if self.case:
            d.update(case=self.case, plain=job.plain, ok=d["ok"] and off is not None and off <= self.sv.mover.cfg["near_tol"])  # 两边用同一把尺子
            self.case = ""
        self.walks.append(self._walk_row({**d, "id": self.sv.led.event("walk_test", **d), "ts": self.sv.wall()}))
        self.note = f"到了{self.sv._name(job.goal)}，用时 {d['seconds']} 秒，偏差 {off} 米" if d["ok"] else f"没走到{self.sv._name(job.goal)}：{job.why}"
        if not d["ok"] and self.queue:
            self.note += "，已跳过，继续下一个"

    @staticmethod
    def _walk_row(e):
        return {k: e.get(k) for k in ("id", "ts", "goal", "ok", "outcome", "why", "seconds", "meters", "error", "turn", "attempts", "blocks", "case", "plain")}

    def _map_id(self):
        return self.sv.site.get("map", {}).get("id")

    # ---- 听力 ----
    def op_listen(self, on=True, who=""):
        if on and self.sv.shop_open:
            return "请先点“结束营业”再测试"
        self.listen = bool(on)

    def op_near(self, snr=9.0, who=""):
        """收音门槛：比店里背景声高多少分贝才当作在对机器人说话。"""
        site = deepcopy(self.sv.site)
        site.setdefault("speech", {})["near_snr"] = max(3.0, min(25.0, float(snr)))
        bad = self._store(site, "收音门槛", who)
        if not bad and hasattr(self.sv.voice, "tune"):
            self.sv.voice.tune(near=site["speech"]["near_snr"])
        return bad

    def op_exam(self, action="start", speaker="", group="", keep=False, who=""):
        """逐句念测试题，机器人实听实判。首次和重说分开计分。"""
        if action == "start":
            if self.sv.shop_open:
                return "请先点“结束营业”再测试"
            items = [{"n": n, "group": g, "say": t, "topics": tp, "must": m, "never": nv} for n, g, t, tp, m, nv in rows(EXAM) if not group or g == group]
            self.exam = {"items": items, "i": 0, "tries": 0, "done": [], "speaker": str(speaker)[:12], "last": None}
            if hasattr(self.sv.voice, "tune"):
                self.sv.voice.tune(keep=str(self.home / "clips") if keep else "")
        elif not self.exam:
            return "测试还没有开始"
        elif action == "skip":
            self._mark_exam(False)
        elif action == "stop":
            if hasattr(self.sv.voice, "tune"):
                self.sv.voice.tune(keep="")
            self.note, self.exam = f"听力测试结束：{self._exam_text()}", None

    def _listen(self, ev):
        texts = ev.get("texts") or [ev["text"]]
        text, _, _ = choose(self.sv.kb.nlu, texts, expect=None)
        self.heard.append({"text": text, "snr": ev.get("snr"), "near": ev.get("near", True), "ms": ev.get("ms"), "t": self.sv.wall()})
        x = self.exam
        if not x or x["i"] >= len(x["items"]):
            return
        q = x["items"][x["i"]]
        r, why = check(self.sv.kb, text, q["topics"], q["must"], q["never"])
        x["tries"] += 1
        solo = not check(self.sv.kb, texts[0], q["topics"], q["must"], q["never"])[1]  # 只用主识别器会不会听懂，留作对照
        if x["tries"] == 1:
            x["solo"] = solo
        x["last"] = {"heard": text, "ok": not why, "topic": r.topic, "snr": ev.get("snr")}
        self.sv.led.event("exam", n=q["n"], group=q["group"], say=q["say"], heard=text, texts=texts, ok=not why, solo=solo, attempt=x["tries"], topic=r.topic, snr=ev.get("snr"), ms=ev.get("ms"), speaker=x["speaker"])
        if not why:
            self._mark_exam(True)

    def _mark_exam(self, ok):
        x = self.exam
        if x["i"] < len(x["items"]):
            q = x["items"][x["i"]]
            d = {"group": q["group"], "ok": ok, "first": ok and x["tries"] == 1}
            x["done"].append(d)
            self.sv.led.event("exam_done", n=q["n"], say=q["say"], tries=x["tries"], solo=x.pop("solo", False), speaker=x["speaker"], **d)  # 没听见的题也要有记录
            x["i"], x["tries"] = x["i"] + 1, 0

    def _exam_text(self):
        by: dict = {}
        for d in self.exam["done"]:
            a = by.setdefault(d["group"], [0, 0, 0])
            a[0] += d["first"]
            a[1] += d["ok"]
            a[2] += 1
        return "；".join(f"{g} 一次听懂 {a}/{n}，重说后 {b}/{n}" for g, (a, b, n) in by.items()) or "还没有结果"

    # ---- 动作与声音 ----
    def op_gesture(self, name="wave", who=""):
        why = self._busy()
        if why:
            return why
        if any(p.distance < 0.8 for p in self.sv._people()):
            return "有人离得太近，请退开一米再试"
        self.acted = None
        self.sv.robot.gesture(name)

    def op_drive(self, ahead=0.0, turn=0.0, who=""):
        """只有仿真机体才有：代替遥控器推着走，在电脑上练习标点。"""
        if not hasattr(self.sv.robot, "drive"):
            return "真机请用遥控器"
        self.sv.robot.drive(max(-0.5, min(0.5, float(ahead))), max(-1.0, min(1.0, float(turn))))

    def op_say(self, text="", who=""):
        if text:
            self.sv.say(str(text)[:100], kind="调试")

    # ================= 页面数据 =================
    def _view(self):
        sv, s = self.sv, self.sv.robot.state
        x = self.exam
        by: dict = {}
        for w in self.walks:
            if w["case"]:
                continue
            a = by.setdefault(w["goal"], {"n": 0, "ok": 0, "first": 0, "error": []})
            a["n"] += 1
            a["ok"] += bool(w["ok"])
            a["first"] += bool(w["ok"] and w["attempts"] == 1)
            if w["ok"] and w["error"] is not None:
                a["error"].append(w["error"])
        for a in by.values():
            a["error"] = round(max(a["error"]), 2) if a["error"] else None
        return {
            "note": self.note, "sim": hasattr(sv.robot, "drive"), "open": sv.shop_open, "mode": sv.mode, "mode_name": sv.snapshot.get("mode_name", ""), "doubt": sv.doubt,
            "map": {k: v for k, v in sv.site.get("map", {}).items() if k != "png"}, "mapping": self.mapping, "saving": self.saving["name"] if self.saving else "",
            "map_name": s.map_name, "probe": bool(self.probe), "undo": len(list((self.path.parent / "site_history").glob("*.json"))) if (self.path.parent / "site_history").exists() else 0,
            "slam": s.slam, "pose": [round(s.pose.x, 2), round(s.pose.y, 2), round(s.pose.yaw, 2)] if s.pose else None, "speed": round(s.speed, 2),
            "people": [[round(p.x, 1), round(p.y, 1)] for p in s.people[:12]], "home": sv.home, "at": sv.router.at(s.pose.x, s.pose.y, 0.5) if s.pose else None,
            "points": sv.site["points"], "paths": sv.site["paths"], "audit": audit(sv.site["points"], sv.site["paths"]),
            "trail": {"from": self.trail["from"], "line": [[round(a, 2), round(b, 2)] for a, b in thin(self.trail["line"], 0.05)]} if self.trail else None,
            "walking": sv.mover.job.goal if sv.mover.active else "", "queue": len(self.queue), "walks": self.walks[-12:], "sum": by,
            "cases": CASES, "versus": stats.versus(self.walks),
            "listen": self.listen, "heard": list(self.heard), "near_snr": sv.site.get("speech", {}).get("near_snr", 9.0), "acted": self.acted,
            "exam": {"i": x["i"], "n": len(x["items"]), "say": x["items"][x["i"]]["say"] if x["i"] < len(x["items"]) else "", "group": x["items"][x["i"]]["group"] if x["i"] < len(x["items"]) else "",
                     "tries": x["tries"], "last": x["last"], "text": self._exam_text()} if x else None,
            "blockers": sv.mover.blockers(),
        }
