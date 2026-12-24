"""判断一句话听懂没有：开一段新对话，核对主题和回答内容。语料评分和现场方言测试共用。"""

from __future__ import annotations

import random
import re
from pathlib import Path

from .dialog import Dialog

SOCIAL = ("社交", "帮助", "自我介绍", "天气", "互动", "感谢", "致谢")


def rows(path):
    """制表符分隔：分组、说法、可接受的主题（| 分隔）、回答必须含、回答不能含。"""
    for n, line in enumerate(Path(path).read_text(encoding="utf8").splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            c = [x.strip() for x in line.split("\t")] + ["", "", ""]
            yield n, c[0], c[1], c[2].split("|"), c[3], c[4]


def check(kb, text, topics, must="", never=""):
    """返回（回答，不对的地方）。没有不对的地方就算听懂了。"""
    r = Dialog(kb, rng=random.Random(3)).hear(text)
    why = []
    got = {r.topic, "未识别"} if r.topic == "超出范围" else {r.topic}  # “帮不上忙”是没听懂的一种更好的答法
    if not got & set(topics) and not (r.kind == "social" and set(topics) & set(SOCIAL)):
        why.append(f"主题={r.topic}")
    if must and not re.search(must, r.text):
        why.append(f"缺 {must}")
    if never and re.search(never, r.text):
        why.append(f"不该有 {never}")
    return r, why
