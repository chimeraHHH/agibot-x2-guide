"""逐个技能的自测：正常、边界、异常三类情况，每条都写明预期。./x2 skill check

全部在仿真机体上跑，对话、账本、行走控制和核验用的都是正式代码。
"""

from __future__ import annotations

import json
import re

from ..robot.sim import Walker
from ..skills import REG, Skills
from .world import World


def _lost(w, forever=False):
    w.body.slam, w.body.faults.lost = 0, forever
    w.run(1)


def _crowd(w):
    """一个人站在去鞋区的必经通道上，一直不走。"""
    w.body.people.append(Walker(4.6, 2.2, "stand"))


def _close(w):
    w.body.people.append(Walker(*w.front(0.5), "stand"))
    w.run(1)


def _taken(w):
    """8 秒后店员在手机上接单。"""
    w.later = (w.clock() + 8, lambda: [w.sv.staff_ticket(t["id"], "taken", "小王") for t in w.led.tickets(("open",))])


def _sold_out(w):
    for z in w.kb.items["D101"].sizes:
        w.sv.staff_stock("D101", z, 0, "小王")


def _all_given(w):
    p = next(p for p in w.kb.promos.values() if p.quota)
    for n in range(p.quota):
        w.led.issue_coupon(p.code, 10_000 + n, p.quota)


def _tampered(w):
    w.led.db.execute("update event set data=replace(data,'demo','oemd') where kind='boot'")


# (技能, 类型, 情况, 参数, 预先布置, 预期状态, 结果里必须有)
CASES = [
    ("guide", "正常", "去鞋区", {"to": "鞋区"}, None, "ok", "arrived"),
    ("guide", "正常", "用别名找点位", {"to": "沙发"}, None, "ok", "休息区"),
    ("guide", "边界", "本来就在目的地", {"to": "接待点"}, None, "ok", "here"),
    ("guide", "异常", "点位不存在", {"to": "火星"}, None, "refused", "没有“火星”这个点位"),
    ("guide", "异常", "定位丢失时拒绝行走", {"to": "鞋区"}, lambda w: _lost(w, True), "refused", "定位"),
    ("guide", "异常", "通道一直有人挡着", {"to": "鞋区"}, _crowd, "ok", "blocks: [1-9]"),
    ("locate", "正常", "断电后在接待点找回位置", {"at": "接待点"}, _lost, "ok", "位置吻合"),
    ("locate", "异常", "一直找不回", {}, lambda w: _lost(w, True), "failed", "30 秒没有找回"),
    ("ask", "正常", "营业时间", {"text": "你们几点关门"}, None, "ok", "晚上十点|22"),
    ("ask", "正常", "武汉话问卫生间", {"text": "茅厕在哪哈"}, None, "ok", "卫生间"),
    ("ask", "正常", "价格", {"text": "驼色双面呢大衣几多钱"}, None, "ok", "1599元"),
    ("ask", "边界", "资料里没有的不编", {"text": "哪里可以寄存行李"}, None, "ok", "没有确认过的资料"),
    ("ask", "异常", "没有内容", {"text": " "}, None, "refused", "没有给问题"),
    ("advise", "正常", "场合加预算", {"text": "面试穿的大衣；一千六以内"}, None, "ok", "不超预算"),
    ("advise", "正常", "中途改主意", {"text": "想要大衣；还是看裙子吧；八百以内；M码"}, None, "ok", "尺码有货"),
    ("advise", "边界", "预算低到没有货", {"text": "一百块以内的大衣"}, None, "ok", "说明了没满足哪一条"),
    ("advise", "异常", "指定款卖完后换推荐", {"text": "驼色大衣有吗"}, _sold_out, "ok", "在售"),
    ("order", "正常", "多件一起买", {"text": "驼色双面呢大衣M码一件；再要一个黑色链条包"}, None, "ok", "驼色双面呢大衣.*黑色链条斜挎包.*应付2138元"),
    ("order", "边界", "数量超过库存", {"text": "驼色双面呢大衣M码九件"}, None, "refused", "只剩"),
    ("order", "异常", "刚刚卖完", {"text": "驼色双面呢大衣M码一件"}, _sold_out, "refused", "没有了|卖完|没货|缺货"),
    ("handoff", "正常", "投诉加急", {"text": "你们店员态度太差了我要投诉"}, None, "ok", "urgent: True"),
    ("handoff", "正常", "商品质量，8 秒后店员接单", {"text": "这件衣服破了个洞", "wait": 30}, _taken, "ok", "秒后接单"),
    ("handoff", "边界", "说得太笼统先反问", {"text": "有问题"}, None, "refused", "哪件商品"),
    ("handoff", "异常", "没有人接单", {"text": "这件衣服掉色了", "wait": 5}, None, "failed", "没人接单"),
    ("coupon", "正常", "发券、核销、重复核销", {"promo": "见面礼"}, None, "ok", "第二次核销被拒绝"),
    ("coupon", "边界", "今天的名额发完", {"promo": "见面礼"}, _all_given, "refused", "已经发完"),
    ("coupon", "异常", "活动不存在", {"promo": "买一送十"}, None, "refused", "没有“买一送十”"),
    ("style", "正常", "三个答案", {"answers": "1 2 1"}, None, "ok", "风！"),
    ("style", "异常", "答案不够", {"answers": "1 2"}, None, "refused", "三个答案"),
    ("explain", "正常", "讲解一款大衣", {"item": "D101"}, None, "ok", "价格属实"),
    ("explain", "边界", "顾客离得太近，只说不动", {"item": "D101"}, _close, "ok", "gesture: None"),
    ("explain", "异常", "款号不存在", {"item": "Z99"}, None, "refused", "没有“Z99”"),
    ("stats", "正常", "当天统计", {}, None, "ok", "首尾相连"),
    ("stats", "边界", "没有数据的日子", {"day": "2020-01-01"}, None, "ok", "接待人次"),
    ("stats", "异常", "记录被人改过", {}, _tampered, "failed", "记录没有被改过"),
]


def call(w, name, args, most=460):
    """在仿真世界里执行一次技能，返回结果。"""
    got = w.sv.staff_skill(name, args, "自测")
    if not got["ok"]:
        return {"skill": name, "args": args, "state": "refused", "why": got["why"], "result": {}, "checks": [], "seconds": 0.0}
    end = w.clock() + most
    while w.sv.skills.runs[got["run"]]["state"] == "running" and w.clock() < end:
        w.run(0.1)
        later = getattr(w, "later", None)
        if later and w.clock() >= later[0]:
            w.later = None
            later[1]()
    return w.sv.skills.runs[got["run"]]


def run(cases=CASES, seed=1) -> list[dict]:
    from ..skills import text

    out = []
    for n, (name, kind, about, args, prepare, want, must) in enumerate(cases):
        w = World(seed=seed + n)
        Skills(w.sv)
        w.run(3)
        if prepare:
            prepare(w)
        got = call(w, name, args)
        shown = text(got)
        ok = got["state"] == want and bool(re.search(must, shown))
        out.append({"skill": name, "title": REG[name].title, "kind": kind, "about": about, "args": args, "want": want, "must": must, "ok": ok, "got": got["state"], "seconds": got["seconds"], "shown": shown})
        w.led.close()
    return out


def report(rows) -> str:
    word = {"ok": "完成并核验通过", "failed": "如实报告失败", "refused": "说明原因并拒绝执行"}
    lines = [f"{'✓' if r['ok'] else '✗'} {r['title']}　{r['kind']}　{r['about']}　预期：{word[r['want']]}" + ("" if r["ok"] else f"\n    实际：{r['shown']}") for r in rows]
    return "\n".join([*lines, f"\n{len({r['skill'] for r in rows})} 个技能，{len(rows)} 条用例，通过 {sum(r['ok'] for r in rows)} 条（仿真机体）"])


def main(path=""):
    rows = run()
    print(report(rows))
    if path:
        with open(path, "w", encoding="utf8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
    return all(r["ok"] for r in rows)
