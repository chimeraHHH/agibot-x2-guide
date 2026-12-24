"""把识别错的专有词按读音还原，例如“楼色→绿色”“是衣间→试衣间”。

只在“读音相同但字不同”时替换，并用虚词保护避免误伤：
“试一件”和“试衣间”同音，但“一”是虚字且只对上一个字，不会被改。
"""

from __future__ import annotations

import re
from pathlib import Path

_TABLE = {}
for _line in (Path(__file__).with_name("pinyin.txt")).read_text(encoding="utf-8").splitlines():
    if _line and _line[0] != "#":
        _p, _chars = _line.split(" ", 1)
        for _c in _chars:
            _TABLE[_c] = _p

# 武汉话里与普通话声韵差别大的字：普通话识别器会按方音写成别的字
_LOCAL = {
    "鞋": "hai", "街": "gai", "绿": "lou", "六": "lou", "角": "go", "敲": "kao", "图": "tou",
    "书": "xu", "出": "qu", "吃": "qi", "黑": "he", "白": "be", "百": "be", "去": "ke", "解": "gai",
    "楼": "lou", "树": "xu", "住": "ju", "主": "ju", "雪": "xue", "脚": "jo", "药": "yo", "学": "xio",
}
_FUNCTION = set("的了要不我你他她它是有在就也都还很一这那吗呢吧啊个件双条去来给把被跟和没想看买能会到请让您们再又可以点些什么怎")


def fold(p: str) -> str:
    """合并武汉口音里不区分的声母韵母。"""
    if p[:2] in ("zh", "ch", "sh"):
        p = p[0] + p[2:]
    if p.startswith("n") and p not in ("n", "ng"):
        p = "l" + p[1:]
    if p.endswith("ing"):
        p = p[:-1]
    elif p.endswith("eng"):
        p = p[:-1]
    return p.replace("lv", "lu")


def syllables(text: str) -> list[str]:
    return [fold(_TABLE.get(c, c)) for c in text]


_file = Path(__file__).with_name("protect.txt")
_PROTECT = set(_file.read_text(encoding="utf-8").split("\n", 1)[1].split()) if _file.exists() else set()


class Corrector:
    def __init__(self, terms):
        self.terms = {t for t in terms if len(t) >= 2 and all(c in _TABLE for c in t)}
        self.index: dict[tuple, str] = {}
        self.longest = 2
        for t in sorted(self.terms, key=lambda t: (len(t), t)):
            self.longest = max(self.longest, len(t))
            base = syllables(t)
            self.index.setdefault(tuple(base), t)
            for i, c in enumerate(t):
                if c in _LOCAL:
                    self.index.setdefault((*base[:i], fold(_LOCAL[c]), *base[i + 1 :]), t)

    def fix(self, text: str) -> tuple[str, list[tuple[str, str]]]:
        sounds = syllables(text)
        out, changes, i, n = [], [], 0, len(text)
        while i < n:
            for size in range(min(self.longest, n - i), 1, -1):
                window = text[i : i + size]
                if window in self.terms:
                    out.append(window)
                    i += size
                    break
                term = self.index.get(tuple(sounds[i : i + size]))
                if term and self._safe(window, term, text, i):
                    out.append(term)
                    changes.append((window, term))
                    i += size
                    break
            else:
                out.append(text[i])
                i += 1
        return "".join(out), changes

    def _safe(self, window, term, text, i):
        same = sum(a == b for a, b in zip(window, term))
        left = text[i - 1 : i]
        if window[0] in "十百千万" and left and left in "一二两三四五六七八九十几百千0123456789":
            return False  # “三四百的裤子”说的是价钱，不是白的
        if left in _MEASURE and term[-1] in _MEASURE[left] and not any(w in text for w in _PHRASE if window in w):
            return same >= 1  # “一件大一”只能是大衣
        if window in _PROTECT:
            return False
        if len(term) >= 3:
            # 三个字读音全对，撞车概率很低；“试一件”这种数量词除外
            return same >= 1 and not _QUANTITY.search(window)
        weak = sum(1 for a, b in zip(window, term) if a != b and a in _FUNCTION)
        if len(term) == 2:
            # 两个字只对上读音太容易误伤：须对上一个字，且另一个不是虚字，也不能抢走左右固定搭配
            return same == 1 and not weak and not any(w in text for w in _PHRASE if window in w)
        return False


_QUANTITY = re.compile("[一两二三这那几][件双条个只套款]")
_MEASURE = {"件": "衣衫服袄", "条": "裙裤巾", "双": "鞋靴", "款": "衣衫服裙裤鞋靴包"}
_PHRASE = ("大一点", "大一号", "大一些", "包子铺", "面包店")
