"""Reviewed shop facts and local rehearsal data. No floor-plan coordinates here."""

from __future__ import annotations

import json
from pathlib import Path

from guide.facts import check_goods, current, require, text_fields

ROOT = Path(__file__).resolve().parents[1]
LABELS = ("S0", "S1", "S2")


def read(path):
    value = json.loads(Path(path).read_text(encoding="utf8"))
    require(isinstance(value, dict), "请提供 JSON 对象")
    return value


def site_data(path=None, *, rehearsal=False):
    require(not (rehearsal and path), "演练与正式资料不能混用")
    if rehearsal:
        # Deliberately omit the virtual map, speed, route graph and coordinates.
        data = {k: read(ROOT / "config" / (k + ".json")) for k in ("catalog", "faq")}
        names = ("门内迎宾点", "服饰区", "鞋包区")
        data["layout"] = {
            "valid_until": "2099-12-31",
            "points": {
                k: {"name": n, "hint": "请向现场工作人员确认位置"} for k, n in zip(LABELS, names)
            },
        }
        data["rehearsal"] = True
        data["title"] = "导购演练"
        return data
    if not path:
        # Immediately usable on an unprovisioned device without fictitious answers.
        horizon = {"valid_until": "2099-12-31"}
        points = {
            k: {"name": n, "hint": "具体位置请询问店员"}
            for k, n in zip(LABELS, ("接待点", "服饰区", "鞋包区"))
        }
        return {
            "title": "门店",
            "basic": True,
            "catalog": {**horizon, "items": []},
            "faq": {**horizon, "items": []},
            "layout": {**horizon, "points": points},
        }
    data = read(path)
    try:
        require(
            set(data) == {"title", "reviewer", "approved", "catalog", "faq", "layout"}
            and data["approved"] is True,
            "需要独立审核的现场资料，禁止使用模拟配置",
        )
        text_fields(data, "title reviewer")
        for k in ("catalog", "faq", "layout"):
            part = data[k]
            require("simulation" not in part and current(part), "资料过期或含模拟字段")
        layout = data["layout"]
        require(
            set(layout) == {"valid_until", "points"} and set(layout["points"]) == set(LABELS),
            "口述方位仅支持 S0/S1/S2",
        )
        for p in layout["points"].values():
            require(set(p) == {"hint", "name"}, "方位配置不能携带坐标")
            text_fields(p, "name hint")
        check_goods(data["catalog"], data["faq"], layout["points"], stock_flag="listed")
        require(
            not any(
                w in json.dumps(data, ensure_ascii=False)
                for w in ("待填写", "模拟台", "样例", "示例商场")
            ),
            "请替换所有占位内容",
        )
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("现场资料格式不完整") from exc
    return data
