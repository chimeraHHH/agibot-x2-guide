"""对话语料评分：逐条开新对话，核对主题和回答内容。

python3 -m pc2_tests.score [语料文件] [--all]
"""

import json
import random
import re
import sys
from pathlib import Path

from pc2 import kb
from pc2.brain.dialog import Dialog

ROOT = Path(__file__).resolve().parents[1]


def rows(path):
    for n, line in enumerate(Path(path).read_text(encoding="utf8").splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            c = line.split("\t") + ["", "", ""]
            yield n, c[0], c[1], c[2].split("|"), c[3], c[4]


def check(k, text, topics, must, never):
    d = Dialog(k, rng=random.Random(3))
    r = d.hear(text)
    why = []
    if not any(r.topic == t or (t in ("社交", "帮助", "自我介绍", "天气", "互动", "感谢", "致谢") and r.kind == "social") for t in topics):
        why.append(f"主题={r.topic}")
    if must and not re.search(must, r.text):
        why.append(f"缺 {must}")
    if never and re.search(never, r.text):
        why.append(f"不该有 {never}")
    return r, why


def main(argv):
    path = next((a for a in argv if not a.startswith("-")), ROOT / "pc2_tests/corpus.tsv")
    site = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
    k = kb.load(ROOT / "pc2/demo/store", site)
    total, good, by = 0, 0, {}
    for n, group, text, topics, must, never in rows(path):
        r, why = check(k, text, topics, must, never)
        total += 1
        good += not why
        a = by.setdefault(group, [0, 0])
        a[0] += not why
        a[1] += 1
        if why or "--all" in argv:
            print(f"{'✗' if why else '✓'} {n:3} {group} {text}\n      {'；'.join(why)} → [{r.kind}/{r.topic}] {r.text[:110]}")
    print(" ".join(f"{g}{a}/{b}" for g, (a, b) in by.items()))
    print(f"合计 {good}/{total} = {good / total:.1%}")
    return good, total


if __name__ == "__main__":
    main(sys.argv[1:])
