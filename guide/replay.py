"""Offline scenario runner. Always opens an isolated engine."""

from __future__ import annotations

import json
from pathlib import Path

from .data import ROOT
from .engine import Engine


def replay(path: Path, interpreter=None):
    spec = json.loads(path.read_text(encoding="utf8"))
    engine = Engine(interpreter=interpreter)
    rows = []
    try:
        for n, step in enumerate(spec["steps"], 1):
            response = engine.dispatch({"event_id": f"{path.stem}-{n}", **step["event"]})
            rows.append(
                {
                    "step": n,
                    "expected": step["expect"],
                    "actual": response["kind"],
                    "passed": response["kind"] == step["expect"]
                    and all(
                        k in response and response[k] == v for k, v in step.get("check", {}).items()
                    ),
                    **({"fields": step["check"]} if "check" in step else {}),
                }
            )
        return {"title": spec["title"], "checks": rows, **engine.export()}
    finally:
        engine.close()


def run_scenarios(target):
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    failures = []
    for path in sorted((ROOT / "scenarios").glob("*.json")):
        result = replay(path)
        (target / (path.stem + ".json")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        good = sum(check["passed"] for check in result["checks"])
        print(f"{result['title']}  {good}/{len(result['checks'])}")
        failures.extend((path.name, step) for step in result["checks"] if not step["passed"])
    if failures:
        raise SystemExit(str(failures))


def verify_export(record):
    """Replay a simulator export from an empty database, ignoring wall time only."""
    if record.get("mode") != "simulation":
        raise ValueError("只支持模拟运行记录")
    versions = record["versions"]
    engine = Engine(bundle=versions[0]["config"])
    try:
        for i, old in enumerate(record["events"], 1):
            req = {**old["input"], "event_id": old["event_id"]}
            actual = engine.dispatch(req, recorded=old.get("llm"))
            expected = {k: v for k, v in old.items() if k not in ("at", "cmd", "input")}
            if req["cmd"] != old["cmd"] or expected != actual:
                differences = sorted(
                    k for k in set(actual) | set(expected) if actual.get(k) != expected.get(k)
                )
                raise ValueError(f"第 {i} 条事件不一致，检查字段 {differences or ['cmd']}")
        new = engine.export()
        for key in ("revision", "state", "tickets", "summary"):
            if new[key] != record[key]:
                raise ValueError(f"重放后 {key} 不一致")
        for data in [new["versions"], versions]:
            for item in data:
                if not {"revision", "config"} <= item.keys():
                    raise ValueError("缺少配置或版本编号")

        def configs(history):
            return [(v["revision"], v["config"]) for v in history]

        if configs(versions) != configs(new["versions"]):
            raise ValueError("版本历史不一致")
        return len(record["events"])
    finally:
        engine.close()
