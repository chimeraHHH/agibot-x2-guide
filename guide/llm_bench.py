"""Run real local inference in isolated simulations, with paired rule-only controls."""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

from .bench import samples
from .data import ROOT, load_demo
from .engine import Engine, dump, now
from .language import MODEL
from .replay import replay, verify_export


def condition(test, r, s):
    for tag, value in test.items():
        if tag == "contains":
            if value not in r["text"]:
                return False
        elif tag == "slots":
            if not all(s["slots"].get(k) == v for k, v in value.items()):
                return False
        elif tag == "pending":
            if s["pending"] != value:
                return False
        elif r.get(tag) != value:
            return False
    return True


def collect(test, interpreter):
    with closing(Engine(interpreter=interpreter)) as engine:
        for phrase in test["turns"]:
            result = engine.dispatch({"cmd": "say", "text": phrase})
        exported = engine.export()
        passed = condition(test["expected"], result, exported["state"])
        return {
            "passed": passed,
            "trace": exported["events"],
            "slots": exported["state"]["slots"],
            "verified": verify_export(exported),
        }


def run(out, interpreter):
    if not interpreter or not interpreter.health()["ready"]:
        raise SystemExit("未发现本地模型。请先执行 ./sim model-setup")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    started = now()
    cases = [("口语与边界", s) for s in samples("language")]
    cases.extend(("预算、改口与未核实请求", s) for s in samples("limits"))
    config = load_demo()
    answers = {r["id"]: r["answer"] for r in config["faq"]["items"]}
    for topic, questions in samples("qa").items():
        for text in questions:
            target = (
                {"kind": "unknown"}
                if topic == "unknown"
                else {"topic": topic, "contains": answers[topic]}
            )
            cases.append(
                (
                    "未知问法" if topic == "unknown" else "固定问答",
                    {"turns": [text], "expected": target},
                )
            )
    groups = {}
    rows = []
    outputs = []
    failed = []
    with (out / "language-trials.jsonl").open("w", encoding="utf8") as log:
        for i, (group, test) in enumerate(cases, 1):
            control = collect(test, None)
            full = collect(test, interpreter)
            row = {"index": i, "group": group, "test": test, "rules": control, "local": full}
            print(dump(row), file=log, flush=True)
            rows.append(row)
            scores = groups.setdefault(group, [0, 0, 0])
            scores[0] += int(control["passed"])
            scores[1] += int(full["passed"])
            scores[2] += 1
            if not full["passed"]:
                failed.append(i)
            outputs.extend(full["trace"])
            if i <= 42 or i % 10 == 0:
                r = full["trace"][-1]
                print(
                    i,
                    test["turns"][-1],
                    "OK" if full["passed"] else "MISS",
                    r["kind"],
                    r.get("topic", ""),
                    flush=True,
                )
    steps = 0
    script_failures = []
    for path in [
        *sorted((ROOT / "scenarios").glob("*.json")),
        ROOT / "config_tests" / "stylist.json",
    ]:
        record = replay(path, interpreter)
        verify_export(record)
        (out / ("live-" + path.name)).write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        outputs.extend(record["events"])
        steps += len(record["checks"])
        script_failures.extend(
            [path.stem + ":" + str(c["step"]) for c in record["checks"] if not c["passed"]]
        )
    meta = [r["llm"] for r in outputs if "llm" in r]
    counts = Counter(row["status"] for row in meta)
    durations = sorted(row["elapsed_ms"] for row in meta if row["status"] == "ok")

    def percentile(f):
        return durations[math.ceil(len(durations) * f) - 1] if durations else None

    res = {
        "model": MODEL,
        "python": sys.version.split()[0],
        "started_utc": started,
        "finished_utc": now(),
        "table_rules_local_total": groups,
        "failed_cases": failed,
        "script_steps": steps,
        "script_misses": script_failures,
        "calls": dict(counts),
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95),
        "first_ms": next((i["elapsed_ms"] for i in meta if i["status"] == "ok"), None),
        "bypass_reasons": dict(Counter(r["reason"] for r in meta if r["status"] == "bypass")),
        "semantic_events": sum("semantic" in r for r in outputs),
        "fixtures": config,
    }
    (out / "language-summary.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    report = [
        "# 本机大模型与门店仿真联测",
        "",
        f"模型 {MODEL} · 开始于 {started} · 本地 Ollama",
        "",
        "| 预设用例 | 纯规则通过 | 接入模型后通过 | 用例数 |",
        "|---|---:|---:|---:|",
    ]
    for g, (a, b, n) in groups.items():
        report.append(f"| {g} | {a} | {b} | {n} |")
    report.extend(
        [
            "",
            f"五组仿真脚本通过 {steps - len(script_failures)}/{steps} 步。每条对话在独立的 SQLite 内存库运行。基线和接入版使用同一套资料、预算计算和状态机。每个结果都从保存的语义字段另行重放核对。",
            "",
            f"- 上述用例与脚本合计实际解析成功 {counts['ok']} 次，异常回退 {counts['fallback']} 次，确定性分支直接处理 {counts['bypass']} 次。模型服务故障时，业务即使回答正确也会把该次联测判作异常。",
            f"- 成功调用的本机往返延迟中位数 {res['p50_ms']} ms，P95 为 {res['p95_ms']} ms。含模型运行和本机通信，未接入拾音、合成或真机。",
            "- 接入版分数是整条混合流程的结果。身份切换、导航控制、已知款号与故障锁等情况可跳过模型。逐轮的 llm.status 字段区分 ok、bypass 与 fallback。",
            "- 输入和预期由 Codex 编写，供开发调试。报告未衡量真人噪声、任意说法的泛化能力或现场得分。",
            "",
            "## 未通过的接入版样本",
            "",
        ]
    )
    for n in failed:
        item = rows[n - 1]
        report.append(
            f"- 第 {n} 行 · {' → '.join(item['test']['turns'])}。实际回复为 {item['local']['trace'][-1]['text']}"
        )
    if not failed:
        report.append("本轮全部预设用例通过。")
    if script_failures:
        report.append("脚本异常 " + str(script_failures))
    report += [
        "",
        "[逐项输入与响应](language-trials.jsonl) · [配置、调用数和统计](language-summary.json)",
    ]
    (out / "language-report.md").write_text("\n".join(report) + "\n", encoding="utf8")
    print(groups, counts, "P95", res["p95_ms"], "misses", failed, script_failures, flush=True)
    if failed or script_failures or counts["fallback"] or not durations:
        raise SystemExit("有未通过样例或模型异常，详见 language-report.md")
