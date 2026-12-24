"""营业日报与明细表。网页导出、命令行和提交材料共用，数字全部来自 stats。"""

from __future__ import annotations

import html as H
import json

from ..ledger import CN, STATE_NAME
from . import stats
from .stats import clock

TABLES = ("events", "orders", "tickets", "trips", "exceptions", "coupons")


def points(site):
    return {k: v["name"] for k, v in (site or {}).get("points", {}).items()}


def table(led, what, a, b, site=None):
    """第一行是表头。"""
    name = points(site)
    if what == "events":
        rows = [["编号", "时间", "类型", "接待号", "内容", "本条校验值"]]
        for r in led.db.execute("select * from event where ts>=? and ts<? order by id", (a, b)):
            rows.append([r["id"], clock(r["ts"], True), r["kind"], r["session"] or "", r["data"], r["hash"][:16]])
    elif what == "orders":
        rows = [["单号", "取货码", "状态", "商品", "原价合计", "优惠", "应付", "活动", "下单", "付款", "交付", "备注"]]
        for o in led.orders(since=a):
            if o["created"] < b:
                goods = "；".join(f"{x['sku']} {x['name']} {x['size']}×{x['qty']}" for x in o["lines"])
                rows.append([o["id"], o["code"], STATE_NAME[o["state"]], goods, o["total"], o["discount"], o["due"], o["promo"], *(clock(o[k], True) if o[k] else "" for k in ("created", "paid", "delivered")), o["note"]])
    elif what == "tickets":
        rows = [["工单号", "类型", "内容", "位置", "紧急", "状态", "提出", "接单用时(秒)", "处理用时(秒)", "结果"]]
        for t in led.db.execute("select * from ticket where created>=? and created<? order by id", (a, b)):
            rows.append([t["id"], t["kind"], t["detail"], t["place"], "是" if t["urgent"] else "", {"open": "待接", "taken": "处理中", "done": "已完成"}[t["state"]], clock(t["created"], True),
                         round(t["taken"] - t["created"]) if t["taken"] else "", round(t["closed"] - t["created"]) if t["closed"] else "", t["result"]])
    elif what == "trips":
        rows = [["事件编号", "出发", "接待号", "目的地", "结果", "原因", "用时(秒)", "路程(米)", "下发次数", "遇挡次数", "到点误差(米)", "一次合格"]]
        for t in stats.kpi(led, a, b)["trips"]:
            rows.append([t["id"], clock(t["ts"], True), t["session"] or "", name.get(t["goal"], t["goal"]), t["name"], t["why"], t["seconds"], t["meters"], t["attempts"], t["blocks"], "" if t["error"] is None else t["error"], "是" if t["first"] else "否"])
    elif what == "exceptions":
        rows = [["事件编号", "时间", "类别", "说明", "接待号"]]
        rows += [[e["id"], clock(e["ts"], True), e["what"], e["note"], e["session"] or ""] for e in stats.exceptions(led, a, b, name)]
    elif what == "coupons":
        rows = [["券码", "活动", "状态", "领取", "使用", "对应单号"]]
        for c in led.db.execute("select * from coupon where created>=? and created<? order by created", (a, b)):
            rows.append([c["code"], c["promo"], "已使用" if c["state"] == "used" else "未使用", clock(c["created"], True), clock(c["used"], True) if c["used"] else "", c["order_id"] or ""])
    else:
        raise KeyError(what)
    return rows


def percent(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def hours(sec):
    return f"{int(sec // 3600)}小时{int(sec % 3600 // 60):02d}分"


def rows(k):
    """给人看的指标表：[(分组, 指标, 数值, 口径)]。"""
    n = lambda v, u="": "—" if v is None else f"{v}{u}"
    out = [
        ("任务完成", "带路完成", f"{k['guide_ok']}/{k['guides']}（{percent(k['guide_rate'])}）", "走到目标点或停在目标旁；顾客自己取消的不计入"),
        ("任务完成", "带路首次合格", f"{k['guide_first']}/{k['guides']}", "一次走到、途中没有人工介入"),
        ("任务完成", "问答有效回答", f"{k['answers'] - k['unknown']}/{k['answers']}（{percent(k['answer_rate'])}）", "机器人明确说“没听明白/答不准”的算无效"),
        ("任务完成", "问题受理办结", f"{k['ticket_done']}/{k['tickets']}", "不含备货单"),
        ("任务完成", "订单交付", f"{k['order_states'].get('已交付', 0)}/{k['orders']}", "付款与交付由店员在手机台确认"),
        ("运行可靠性", "有效工时", hours(k["serve_h"] * 3600), "能接待顾客的时间，不含接管、故障、换电、停业"),
        ("运行可靠性", "技术可用率", percent(k["availability"]), "有效工时 ÷（有效工时＋故障＋启动＋意外离线）"),
        ("运行可靠性", "整体可服务率", percent(k["service_rate"]), "有效工时 ÷ 营业时间，换电与人工接管都算进分母"),
        ("运行可靠性", "最长连续稳定运行", hours(k["steady_h"] * 3600), "期间没有故障和意外离线"),
        ("运行可靠性", "故障 / 意外离线", f"{k['faults']} / {k['restarts']} 次", "逐条见异常明细"),
        ("作业效率", "回答时延 中位 / 95分位", f"{n(k['latency_p50'], '秒')} / {n(k['latency_p95'], '秒')}", "顾客说完到机器人开口"),
        ("作业效率", "带路用时 中位", n(k["guide_s"], "秒"), f"累计带路 {k['guide_m']} 米"),
        ("作业效率", "每小时合格任务", n(k["good_per_h"], "件"), "带路、有效回答、交付、办结、核销之和 ÷ 有效工时"),
        ("经营效果", "接待批次 / 对话轮次", f"{k['engaged']} / {k['turns']}", "顾客至少说了一句话才算"),
        ("经营效果", "成交", f"{k['paid']} 单，{k['revenue']} 元", f"优惠 {k['discount']} 元"),
        ("经营效果", "领券 / 用券", f"{k['coupons']} / {k['coupon_used']}", "用券以店员收款或核销为准"),
        ("经营效果", "方言识别触发", f"{k['dialect']}/{k['heard']} 句", "含武汉话词汇或读音"),
    ]
    if k.get("unit_cost") is not None:
        out.append(("作业效率", "单位合格任务成本", f"{k['unit_cost']} 元", "按现场填写的每小时成本计算"))
    return out


_CSS = """body{font:15px/1.6 system-ui,"PingFang SC","Microsoft YaHei",sans-serif;color:#191919;background:#fff;max-width:960px;margin:32px auto;padding:0 20px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:32px 0 8px}p.sub{color:#666;margin:4px 0 0}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid #e6e6e6;vertical-align:top}th{color:#666;font-weight:500}td.v{font-weight:600;white-space:nowrap}td.n{color:#666}
.note{border:1px solid #e6e6e6;border-radius:8px;padding:10px 14px;margin-top:16px}@media print{body{margin:0}h2{break-after:avoid}tr{break-inside:avoid}}"""


def html(led, a, b, site, kb, title):
    k = stats.kpi(led, a, b, site.get("cost"))
    ok, n, tail = led.verify()
    e = lambda x: H.escape(str(x))
    names = {i.sku: i.name for i in kb.items.values()}
    out = [f"<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width'><title>运营日报 {e(title)}</title><style>{_CSS}</style>",
           f"<h1>{e(site.get('store', {}).get('name', ''))} 机器人运营日报</h1><p class=sub>{e(title)}，由账本原始记录自动生成</p>"]
    if kb.demo or k["sim"]:
        out.append("<p class=note>本次使用的是示例商品资料，或来自仿真运行，数字不代表真实经营。</p>")
    group = None
    for g, name, v, note in rows(k):
        if g != group:
            out.append(f"{'</table>' if group else ''}<h2>{g}</h2><table>")
            group = g
        out.append(f"<tr><td style='width:220px'>{e(name)}<td class=v>{e(v)}<td class=n>{e(note)}")
    out.append("</table>")

    def block(title, head, body):
        out.append(f"<h2>{title}</h2>" + ("<table><tr>" + "".join(f"<th>{e(h)}" for h in head) + "".join("<tr>" + "".join(f"<td>{e(c)}" for c in r) for r in body) + "</table>" if body else "<p class=sub>没有记录</p>"))

    block("时间都花在哪", ["状态", "时长"], [[stats.MODES[m], hours(s)] for m, s in sorted(k["time"].items(), key=lambda x: -x[1])])
    block("咨询主题", ["主题", "次数"], list(k["topics"].items())[:15])
    block("推荐与成交", ["款号", "名称", "推荐次数", "成交件数"], [[s, names.get(s, ""), c, dict(k["sold"]).get(s, 0)] for s, c in k["recommended"]])
    block("问题受理", ["类型", "数量"], list(k["ticket_kinds"].items()))
    block("未完成、返工与人工介入", ["事件编号", "时间", "类别", "说明"], [[x["id"], clock(x["ts"], b - a > 90000), x["what"], x["note"]] for x in stats.exceptions(led, a, b, points(site))])
    f, place = stats.field(led, a, b), points(site)
    of = lambda x, n: f"{x}/{n}，{100 * x / n:.0f}%" if n else "没有做"
    sec = lambda x: "" if x is None else f"{x:.0f} 秒"
    if f["points"]:
        block("现场试走", ["点位", "次数", "走到", "一次走到", "定位显示最大偏差", "人工验收合格", "实量最大偏差"], [[place.get(p, p), x["n"], of(x["ok"], x["n"]), of(x["first"], x["n"]), f"{max(x['error']):.2f} 米" if x["error"] else "", of(x["good"], x["judged"]), f"{max(x['cm']):.0f} 厘米" if x["cm"] else ""] for p, x in f["points"].items()])
    if f["versus"]:
        block("现场对照测试", ["现场布置", "基线走到", "本程序走到", "基线用时中位", "本程序用时中位"], [[c, of(x["plain"]["ok"], x["plain"]["n"]), of(x["ours"]["ok"], x["ours"]["n"]), sec(x["plain"]["s"]), sec(x["ours"]["s"])] for c, x in f["versus"].items()])
        out.append("<p class=note>基线是照智元官方示例直接用导航接口：请求发一次，只看反馈，不请人让路、不重试、不核对位置。</p>")
    if f["heard"]:
        block("现场听力测试", ["说法", "几个人念", "题数", "一次听懂", "重说后听懂", "只用主识别器时一次听懂"], [[g, len(x["speakers"]), x["n"], of(x["first"], x["n"]), of(x["ok"], x["n"]), of(x["solo"], x["n"])] for g, x in f["heard"].items()])
    out.append(f"<p class=note>账本核验：{'完整' if ok else '不完整，' + e(tail)}，共 {n} 条，末条校验值 {e(tail) if ok else ''}。本报告取自事件 {k['first_event']}–{k['last_event']}。</p></html>")
    return "".join(out)


def text(led, a, b, site, title=""):
    k = stats.kpi(led, a, b, site.get("cost"))
    lines, group = [f"运营日报 {title}"], None
    for g, name, v, _ in rows(k):
        if g != group:
            lines.append(f"\n[{g}]")
            group = g
        lines.append(f"  {name}：{v}")
    return "\n".join(lines)


def dump(led, a, b):
    k = stats.kpi(led, a, b)
    k.pop("trips")
    return json.dumps(k, ensure_ascii=False, indent=1, default=str)


__all__ = ["TABLES", "table", "rows", "html", "text", "dump", "CN"]
