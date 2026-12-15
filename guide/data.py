"""Configuration can only describe a fictional environment, never a hardware endpoint."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .facts import check_goods, require, strings, text_fields
from .navigation import crosses_box, inflate

ROOT = Path(__file__).resolve().parents[1]
PARTS = ("layout", "catalog", "faq")


def load_demo(folder=ROOT / "config"):
    bundle = {
        name: json.loads((Path(folder) / f"{name}.json").read_text(encoding="utf8"))
        for name in PARTS
    }
    validate(bundle)
    return bundle


def validate(bundle):
    try:
        _check(bundle)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError(f"配置字段缺失或类型无效 {exc}") from exc


def _check(bundle):
    require(set(bundle) == set(PARTS), "须同时提供地图、商品和问答")
    for key in PARTS:
        part = bundle[key]
        require(part["simulation"] is True, "只接受模拟数据")
        text_fields(part, "source reviewer valid_until")
        date.fromisoformat(part["valid_until"])
    m, cat, faq = [bundle[k] for k in PARTS]
    text_fields(m, "map_id")
    require(m["map_id"].startswith("demo-"), "只接受 demo- 地图")
    require(type(m["speed"]) is int and 1 <= m["speed"] <= 100, "模拟速度无效")
    require((m["width"], m["height"]) == (680, 458), "画布尺寸不匹配")
    pts = m["points"]
    require(set(pts) == {"S0", "S1", "S2"}, "当前演示需要 S0 / S1 / S2")
    require(m["forbidden"] and isinstance(m["forbidden"], list), "缺少禁入区")
    for block in m["forbidden"]:
        text_fields(block, "label")
        x, y, w, h = block["rect"]
        require(
            all(type(v) is int for v in block["rect"])
            and min(w, h) > 0
            and min(x, y) >= 0
            and x + w <= m["width"]
            and y + h <= m["height"],
            "禁区范围无效",
        )
    clearance = m.get("clearance", 0)
    require(type(clearance) is int and 0 <= clearance <= 60, "模拟净空无效")
    if "bounds" in m:
        require(
            m["bounds"] == [20, 20, 640, 418] and m["entrance"] == [95, 271],
            "当前模型外墙或入口不匹配",
        )
        require(clearance >= 17, "模拟净空不足")
    for p in pts.values():
        text_fields(p, "name hint")
        x, y = p["xy"]
        require(
            type(x) is int and type(y) is int and 0 < x < m["width"] and 0 < y < m["height"],
            "点位超界",
        )
        if "bounds" in m:
            require(
                20 + clearance < x < 660 - clearance and 20 + clearance < y < 438 - clearance,
                "点位与外墙冲突",
            )
        require(
            not any(
                crosses_box(p["xy"], p["xy"], inflate(z["rect"], clearance)) for z in m["forbidden"]
            ),
            "点位在禁区内",
        )
    require(len({tuple(p["xy"]) for p in pts.values()}) == len(pts), "点位重叠")
    edges = set()
    require(isinstance(m["edges"], list), "路线必须为数组")
    if "nearby" in m:
        require(isinstance(m["nearby"], list), "沿线提示必须为数组")
    for tip in m.get("nearby", []):
        text_fields(tip, "description via")
        require(tip["via"] in pts and strings(tip["categories"]), "沿线提示无效")
    for edge in m["edges"]:
        a, b = edge["a"], edge["b"]
        key = frozenset((a, b))
        require(
            a != b and a in pts and b in pts and key not in edges and type(edge["enabled"]) is bool,
            "重复或无效的路径",
        )
        edges.add(key)
        require(
            not any(
                crosses_box(pts[a]["xy"], pts[b]["xy"], inflate(z["rect"], clearance))
                for z in m["forbidden"]
            ),
            "路径穿过禁区",
        )
    check_goods(cat, faq, pts, stock_flag="sample")
