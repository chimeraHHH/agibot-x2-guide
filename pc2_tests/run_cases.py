"""按 cases.tsv 把全部自动化测试跑一遍，给每条用例一个结果。

python3 -m pc2_tests.run_cases [--json 文件]
八个测试模块各开一个进程同时跑，约半分钟。任何一条不通过，退出码为 1。
"""

import importlib
import json
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("brain", "flow", "setup", "web", "speech", "run", "skills", "compare")
NAMES = ("ask", "kind", "do", "want", "proof", "real")


def cases():
    """[{no, ask 赛题要求, kind 类型, do 操作, want 预期, proof [测试名], real 真机清单编号}]"""
    out, letters = [], {}
    for line in (ROOT / "pc2_tests/cases.tsv").read_text(encoding="utf8").splitlines():
        if not line or line.startswith("#"):
            continue
        r = dict(zip(NAMES, line.split("\t"), strict=True))
        r["proof"] = re.split(r" (?=skill:|[a-z]+\.[A-Z])", r["proof"])
        a = letters.setdefault(r["ask"], [chr(65 + len(letters)), 0])
        a[1] += 1
        out.append({"no": f"{a[0]}{a[1]:02}", **r})
    return out


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows, self.bad = {}, {}

    def startTest(self, test):
        super().startTest(test)
        self.t0 = time.perf_counter()

    def stopTest(self, test):
        super().stopTest(test)
        m, c, f = test.id().split(".")[-3:]
        why = next((w for t, w in [*self.errors, *self.failures] if t.id().split(" ")[0] == test.id()), "") or self.bad.get(test.id(), "")
        skipped = next((w for t, w in self.skipped if t is test), "")
        self.rows[f"{m[5:]}.{c}.{f[5:]}"] = {"ok": None if skipped else not why, "why": skipped or why[-400:], "seconds": round(time.perf_counter() - self.t0, 2)}

    def addSubTest(self, test, sub, err):
        super().addSubTest(test, sub, err)
        if err:
            self.bad[test.id()] = f"{sub}：{err[1]}"


def one(module):
    """在子进程里跑一个模块，结果写到标准输出最后一行。"""
    r = Result()
    unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(f"pc2_tests.test_{module}")).run(r)
    rows = r.rows
    if module == "skills":
        from pc2.ops import skill_check

        for c in skill_check.run():
            rows[f"skill:{c['skill']}/{c['about']}"] = {"ok": c["ok"], "why": "" if c["ok"] else str(c["shown"])[:400], "seconds": 0}
    print("\n" + json.dumps(rows, ensure_ascii=False))


def run():
    kids = {m: subprocess.Popen([sys.executable, "-W", "ignore", "-m", "pc2_tests.run_cases", "--one", m], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) for m in MODULES}
    rows = {}
    for m, p in kids.items():
        text = p.communicate(timeout=300)[0].strip().splitlines()
        if p.returncode or not text:
            raise SystemExit(f"测试模块 {m} 没有跑完，单独运行看原因：python3 -m unittest pc2_tests.test_{m}")
        rows.update(json.loads(text[-1]))
    out = []
    for c in cases():
        got = [rows[x] for x in c["proof"]]
        ok = None if any(g["ok"] is None for g in got) else all(g["ok"] for g in got)
        out.append({**c, "ok": ok, "seconds": round(sum(g["seconds"] for g in got), 2), "why": "；".join(g["why"] for g in got if g["why"])})
    return out, rows


def main(argv):
    if argv[:1] == ["--one"]:
        return one(argv[1])
    out, rows = run()
    for c in out:
        if not c["ok"]:
            print(f"{'跳过' if c['ok'] is None else '✗'} {c['no']} {c['do']}：{c['why'][:300]}")
    good = sum(c["ok"] is True for c in out)
    print(f"用例 {good}/{len(out)} 通过，自动化测试 {sum(r['ok'] is True for r in rows.values())}/{len(rows)} 通过")
    if "--json" in argv:
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf8")
    raise SystemExit(0 if all(c["ok"] is not False for c in out) else 1)


if __name__ == "__main__":
    main(sys.argv[1:])
