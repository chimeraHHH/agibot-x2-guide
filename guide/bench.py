"""Deterministic offline acceptance drills, independent of the running web console."""

from __future__ import annotations

import json
import math
import random
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .data import ROOT, load_demo
from .engine import Engine, dump, now


def samples(name):
    return json.loads((ROOT / "config_tests" / f"{name}.json").read_text(encoding="utf8"))


class Trial:
    def __init__(self, engine, rows, mode="full"):
        self.engine = engine
        self.rows = rows
        self.mode = mode
        self.trace = []

    def send(self, cmd, **kwargs):
        data = {"cmd": cmd, **kwargs}
        started = time.perf_counter_ns()
        r = self.engine.dispatch(data)
        ms = (time.perf_counter_ns() - started) / 1e6
        self.trace.append({"request": data, "reply": r, "dispatch_ms": round(ms, 5)})
        return r

    def say(self, text, **kwargs):
        return self.send("say", text=text, **kwargs)

    def record(self, group, expected, ok, **evidence):
        self.rows.append(
            {
                "group": group,
                "mode": self.mode,
                "expected": expected,
                "passed": bool(ok),
                "trace": self.trace,
                **evidence,
            }
        )
        self.trace = []


def questions(rows, config, folder):
    with closing(Engine(folder / "qa.sqlite", bundle=config)) as engine:
        t = Trial(engine, rows)
        for n in range(20):
            fast = t.send("presence", dwell_ms=80 + n * 100)
            t.record("T01 路过", "不触发", fast["kind"] == "ignored")
            greet = t.send("presence", dwell_ms=2000 + n * 130)
            repeat = t.send("presence", dwell_ms=5000)
            t.send("end")
            t.send("tick", seconds=20)
            t.record(
                "T01 驻足", "只迎宾一次", greet["kind"] == "greet" and repeat["kind"] == "ignored"
            )
        answers = {i["id"]: i for i in config["faq"]["items"]}
        for topic, variants in samples("qa").items():
            for question in variants:
                reply = t.say(question)
                t.send("end")
                if topic == "unknown":
                    t.record("T03 未收录问法", "不编造内容", reply["kind"] == "unknown")
                else:
                    expected = answers[topic]
                    ok = (
                        reply.get("topic") == topic
                        and expected["answer"] in reply["text"]
                        and expected.get("route", "") in reply["text"]
                    )
                    t.record("T02 固定问答", topic, ok)


def goods(rows, config):
    with closing(Engine(bundle=config)) as engine:
        t = Trial(engine, rows)
        items = config["catalog"]["items"]
        for item in items:
            r = t.say(item["sku"] + "多少钱")
            if item["sku"] == "C06":
                ok = r["kind"] == "unknown" and "199" not in r["text"]
            elif item["sku"] == "C05":
                ok = "缺货" in r["text"] and "C05" not in r.get("skus", [])
            else:
                ok = all(
                    x in r["text"]
                    for x in [item["name"], item["feature"], str(item["price"]) + " 元", "核实"]
                )
            t.send("end")
            t.record("T11 款号与说明", item["sku"], ok)
        t.say("C01")
        for i in range(10):
            item = items[1 - i % 2]
            r = t.say("换到" + item["sku"])
            t.record(
                "T12 切换商品",
                item["sku"],
                r.get("skus") == [item["sku"]] and str(item["price"]) + " 元" in r["text"],
            )
        for i in range(5):
            t.send("end")
            r = t.say("C05" if i % 2 else "C06")
            t.record(
                "T12 缺货或过期",
                "拒报原价或替代",
                ("缺货" in r["text"] and "569" not in r["text"])
                if i % 2
                else (r["kind"] == "unknown" and "199" not in r["text"]),
            )
        for category, text in [("设备", "机器故障"), ("商品", "这件有瑕疵"), ("服务", "需要人工")]:
            for outcome in ["accepted", "declined", "timeout"]:
                t.send("end")
                r = t.say(text)
                if outcome == "timeout":
                    t.send("tick", seconds=45)
                else:
                    t.send("receipt", id=r["ticket"], status=outcome)
                actual = engine.snapshot()["tickets"][0]
                t.record(
                    "T13 问题转交",
                    [category, outcome],
                    actual["id"] == r["ticket"]
                    and (actual["category"], actual["status"]) == (category, outcome),
                    ticket=actual,
                )


def navigation(rows, config):
    for i in range(20):
        with closing(Engine(bundle=config)) as engine:
            t = Trial(engine, rows)
            for target, place in [("S1", "服饰区"), ("S0", "入口")]:
                proposal = t.say("带我去" + place)
                start = t.send("confirm")
                midway = t.send("tick", seconds=7)
                end = t.send("tick", seconds=1)
                ok = (
                    proposal["kind"] == "proposal"
                    and start["kind"] == "start"
                    and midway["kind"] == "tick"
                    and end["kind"] == "arrived"
                    and end.get("target") == target
                    and start["task"] == end["task"]
                    and end["pose"] == config["layout"]["points"][target]["xy"]
                )
                t.record(
                    "T07 模拟至 " + target, "先确认，途中不报到达，终点任务一致", ok, run=i + 1
                )
    for i in range(10):
        with closing(Engine(bundle=config)) as engine:
            t = Trial(engine, rows)
            t.say("带我去服饰区")
            start = t.send("confirm")
            pos = t.send("tick", seconds=1 + i % 7)["pose"]
            t.send("fault", name="obstacle", active=True)
            held = t.send("tick", seconds=20 + i)
            t.send("fault", name="obstacle", active=False)
            still = t.send("tick")
            resumed = t.send("resume")
            end = t.send("tick", seconds=8)
            ok = (
                pos == held["pose"] == still["pose"]
                and held["phase"] == still["phase"] == "paused"
                and resumed["task"] == start["task"]
                and end["kind"] == "arrived"
            )
            t.record("T08 模拟遇障", "位置保持，解除后再确认", ok, run=i + 1)


def comparison(rows, config, single):
    mode = "single" if single else "full"
    for sample in samples("comparison"):
        with closing(Engine(bundle=config, single_turn=single)) as engine:
            t = Trial(engine, rows, mode)
            for text in sample["turns"]:
                r = t.say(text)
            ok = r.get("skus") == sample["skus"] and r.get("total") == sample.get("total")
            t.record("对照 · 选品", sample, ok, turns=len(sample["turns"]))
    for i in range(5):
        with closing(Engine(bundle=config, single_turn=single)) as engine:
            t = Trial(engine, rows, mode)
            t.send("fault", name="offline", active=True)
            ticket = t.say("请帮我找店员")
            t.send("tick", seconds=55 + i)
            r = t.send("fault", name="offline", active=False)
            pending = engine.snapshot()["tickets"]
            ok = (
                ticket["status"] == "queued"
                and r["resent"] == [ticket["ticket"]]
                and len(pending) == 1
                and pending[0]["status"] == "pending"
            )
            t.record("T23 恢复网络", "原号自动补发，尚未接单", ok, run=i + 1, tickets=pending)
            t.send("end")
            t.say("带我去服饰区")
            a = t.send("confirm", event_id="go")
            b = t.send("confirm", event_id="go")
            ok = (
                b.get("duplicate")
                and a["task"] == b["task"]
                and engine.summary()["events"].get("start") == 1
            )
            t.record("T24 重复请求", "幂等，只有一个移动任务", ok, run=i + 1)
            xy = t.send("tick", seconds=i + 1)["pose"]
            t.send("fault", name="lost", active=True)
            rejected = t.send("resume")
            blocked = t.send("tick", seconds=30)
            t.send("fault", name="lost", active=False)
            waiting = t.send("tick", seconds=3)
            t.say("继续")
            end = t.send("tick", seconds=10)
            ok = (
                rejected["kind"] == "locked"
                and blocked["pose"] == waiting["pose"] == xy
                and end["kind"] == "arrived"
                and a["task"] == end["task"]
            )
            t.record("T25 定位失效", "锁停后脚本模拟人工核对和确认", ok, run=i + 1)


def continuous(rows, config, folder):
    with closing(Engine(folder / "sessions.sqlite", bundle=config)) as engine:
        t = Trial(engine, rows)
        for n in range(1, 31):
            faq = t.say("几点开门", visitor=f"guest-{n}")
            fresh = engine.snapshot()["state"]
            sku = "C01" if n % 2 else "C02"
            selected = t.say(sku)
            ticket = t.say("想试穿")
            t.send("receipt", id=ticket["ticket"], status="accepted")
            ended = t.send("end")
            ok = (
                fresh["sid"] == n
                and fresh["slots"] == {}
                and not fresh["basket"]
                and selected.get("skus") == [sku]
                and ticket["sid"] == ended["sid"] == faq["sid"] == n
            )
            t.record("T20 连续会话", "各自选款并接单，下一位不继承", ok, sid=n)
        export = engine.export()
        for sid in random.Random(1215).sample(range(1, 31), 10):
            events = [r for r in export["events"] if r["sid"] == sid]
            tickets = [r for r in export["tickets"] if r["sid"] == sid]
            ok = (
                [r["kind"] for r in events] == ["faq", "product", "ticket", "receipt", "end"]
                and len(tickets) == 1
                and tickets[0]["sku"] == events[1]["skus"][0]
                and tickets[0]["id"] == events[2]["ticket"] == events[3]["ticket"]
                and export["summary"]["tickets"] == {"accepted": 30}
            )
            t.record(
                "T30 抽查日志",
                "事件、款号、工单、状态可核对",
                ok,
                sid=sid,
                events=events,
                tickets=tickets,
            )
    for hours in (2, 4, 8):
        with closing(Engine(folder / f"window-{hours}.sqlite", bundle=config)) as engine:
            started = time.perf_counter()
            t = Trial(engine, rows)
            for i in range(hours * 12):
                t.send("presence", dwell_ms=2500)
                t.say("几点开门")
                t.say("M 码的深色外套，预算1000")
                t.say("带我看第一件")
                t.send("confirm")
                t.send("tick", seconds=8)
                t.say("带我回入口")
                t.send("confirm")
                t.send("tick", seconds=8)
                t.send("end")
                t.send("tick", seconds=284)
            s = engine.snapshot()
            events = s["summary"]["events"]
            cycles = hours * 12
            ok = (
                s["state"]["pose"]["node"] == "S0"
                and s["state"]["t"] == 3600 * hours
                and s["state"]["session_counter"] == cycles
                and not s["state"]["locks"]
                and events.get("arrived") == 2 * cycles
                and events.get("offer") == events.get("greet") == cycles
            )
            t.record(
                f"T27 虚拟 {hours} h",
                "每 300 个模拟秒一轮，问答、推荐、往返",
                ok,
                cycles=cycles,
                wall_s=round(time.perf_counter() - started, 4),
                counts=events,
            )


def summarize(rows, config, folder):
    counts = {}
    for row in rows:
        label = row["group"] + ("（单轮）" if row["mode"] == "single" else "")
        count = counts.setdefault(label, {"pass": 0, "total": 0})
        count["total"] += 1
        count["pass"] += int(row["passed"])
    ms = sorted(r["trace"][0]["dispatch_ms"] for r in rows if r["group"] == "T02 固定问答")
    failed = [i for i, row in enumerate(rows, 1) if not row["passed"] and row["mode"] == "full"]
    p95 = ms[math.ceil(0.95 * len(ms)) - 1]
    result = {
        "mode": "simulation",
        "version": __version__,
        "created_at": now(),
        "python": sys.version.split()[0],
        "faq_dispatch_p95_ms": p95,
        "groups": counts,
        "full_failures_jsonl_lines": failed,
        "fixtures": config,
    }
    (folder / "benchmark.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    (folder / "trials.jsonl").write_text("".join(dump(r) + "\n" for r in rows), encoding="utf8")
    report = [
        "# X2 导购离线测试",
        "",
        f"运行于 {result['created_at']} · v{__version__} · Python {result['python']}",
        "",
        "全部使用虚构门店和规则文本。下表只检查软件逻辑，未使用真机、商场设施、店方资料或真实顾客。",
        "",
        "| 测试项 | 满足断言 | 样本数 |",
        "|---|---:|---:|",
    ]
    for group, n in counts.items():
        report.append(f"| {group} | {n['pass']} | {n['total']} |")
    report += [
        "",
        "## 如何解读",
        "",
        f"- T26 的 {len(ms)} 个样例问句从调用本地引擎到返回文本的 P95 为 {p95:.3f} ms，包含 SQLite 提交。语音首响、整单服务效率和网络时延未测。",
        "- T02 检查主题、样例答案和相关路线。固定问法由 Codex 随规则一同生成，未做独立抽样或外部泛化评估。",
        "- 选品对照含 6 条单轮和 6 条多轮脚本。最后一轮的有序款号和合计金额须与预设值一致。两版共享商品库、导航保护和工单逻辑，单轮版仅在选品前清除上文。对照版失败也保留记录。",
        "- T07 和 T08 使用示意图坐标。T23 只验证恢复连接时自动补发，T24 检查去重，T25 由脚本模拟人工解除锁定并确认。三项不合并计算自主恢复率。",
        "- T27 用虚拟时钟跳步，单次窗口不代表对应时长的真人值守、设备续航或可靠性。",
    ]
    for row in rows:
        if row["group"].startswith("T27"):
            report.append(
                f"  - {row['group']} 执行 {row['cycles']} 轮，实际耗时 {row['wall_s']:.3f} 秒。"
            )
    report += [
        "",
        (f"完整版本失败样例在第 {failed} 行。" if failed else "完整版本通过全部预设断言。")
        + "详见 [逐例记录](trials.jsonl) 及 [本次版本与输入快照](benchmark.json)。",
        "其他用例见 [测试索引](../docs/验收映射.md)。T28 的换人操作与 T29 现场检查仍待执行。",
    ]
    (folder / "benchmark.md").write_text("\n".join(report) + "\n", encoding="utf8")
    for label, c in counts.items():
        print(f"{label}  {c['pass']}/{c['total']}")
    print(f"本机文本返回 P95 {p95:.3f} ms   {folder / 'benchmark.md'}")
    if failed:
        raise SystemExit(f"完整版本失败，检查 trials.jsonl 行号 {failed}")


def benchmark(target):
    folder = Path(target)
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    cfg = load_demo()
    with TemporaryDirectory() as tmp:
        questions(rows, cfg, Path(tmp))
        goods(rows, cfg)
        navigation(rows, cfg)
        for single in (True, False):
            comparison(rows, cfg, single)
        continuous(rows, cfg, Path(tmp))
    summarize(rows, cfg, folder)
