"""双识别器语义仲裁：不比谁的声学分高，比谁的话在“服装店里说得通”。

两套识别器训练数据不同，错法不同。对每个候选做一遍语义解析，按听出的有效信息、
能解释的字数、需要纠错的次数打分，取说得通的那个；两者一致时可信度最高。
"""

from __future__ import annotations

from .text import clean

# 本身不带信息、出现在正常问句里的字
_FILL = set("的了吗呢吧啊呀嘛么我你您他她它们这那有没一二两三个些是不要想买看试给在到去来和跟也都就还再先能可以会行好点下多少什怎样哪几里边面上儿被把让叫说问请帮件条双款码号元块钱")
_WORTH = {"emergency": 3.0, "stop": 3.0, "wait": 2.0, "guide": 1.5, "where": 1.4, "order": 1.4, "pay": 1.4, "staff": 1.4, "recommend": 1.2}


def similar(a: str, b: str) -> float:
    """两句话的相似度，0 到 1。"""
    a, b = clean(a), clean(b)
    if not a or not b:
        return 0.0
    p = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        q = [i]
        for j, y in enumerate(b, 1):
            q.append(min(p[j] + 1, q[-1] + 1, p[j - 1] + (x != y)))
        p = q
    return 1 - p[-1] / max(len(a), len(b))


def merit(nlu, m, expect=None) -> float:
    """一句话在店里说得通的程度。"""
    if not m.text:
        return -9.0
    v = 1.0 if m.skus else 0.0  # 编号类的命中按有无算，免得一个泛称命中很多款
    v += 1.4 * bool(m.places) + 0.8 * bool(m.topics) + sum(_WORTH.get(i, 1.0) for i in m.intents[:3])
    v += sum(0.9 for k in m.slots if not k.startswith(("no_", "said", "sizes")))
    v += 0.8 * bool(m.ordinal or m.ref or m.qty or m.dontcare)
    if m.yes or m.no:
        v += 2.0 if expect else 0.8
    elif m.soft and expect:
        v += 1.2
    known = nlu.explained(m.text)
    odd = sum(1 for i, c in enumerate(m.text) if i not in known and c not in _FILL)
    return v - 0.45 * odd - 0.3 * len(m.fixes)


def choose(nlu, texts, expect=None):
    """返回 (选中的原文, 可信度, 选中的序号)。"""
    texts = [t for t in texts if t and t.strip()]
    if not texts:
        return "", 0.0, -1
    scored = [(merit(nlu, nlu.parse(t), expect), -i) for i, t in enumerate(texts)]
    best = max(range(len(texts)), key=lambda i: scored[i])
    if len(texts) == 1:
        return texts[0], 0.7, 0
    agree = max(similar(texts[best], t) for i, t in enumerate(texts) if i != best)
    return texts[best], round(0.5 + 0.5 * agree, 2), best
