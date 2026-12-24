"""对话语料评分：逐条开新对话，核对主题和回答内容。

python3 -m pc2_tests.score [语料文件] [--all] [--model 语义模型目录]
"""

import json
import sys
from pathlib import Path

from pc2 import kb
from pc2.brain import sense
from pc2.brain.judge import check, rows

ROOT = Path(__file__).resolve().parents[1]


def main(argv):
    if "--model" in argv:
        n = argv.index("--model")
        print("语义模型：" + (sense.open(argv[n + 1]) or "已载入"))
        argv = argv[:n] + argv[n + 2 :]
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
