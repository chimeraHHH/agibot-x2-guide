"""预演：把常见问题先在脑子里过一遍，得到机器人大概率会说的话，趁没人时合成好存盘。

真顾客来问时直接播缓存，第一声更快；资料更新后会重新预演。
"""

from __future__ import annotations

import random
from datetime import datetime

from ..brain.dialog import Dialog
from ..brain.text import spoken
from ..flow.mover import POLITE
from ..ledger import CN

ASK_ITEM = ("{}多少钱", "{}什么料子", "{}有M码吗", "{}在哪里")
ASK = (
    "你好", "你会什么", "卫生间在哪", "几点关门", "停车怎么收费", "附近有什么吃的", "试衣间在哪", "收银台在哪", "有什么活动", "领张券", "有没有大衣", "想买条裙子", "有什么新款",
    "随便看看", "预算一千以内", "帮我搭配一套", "这件有点贵", "店员在哪", "我要投诉", "我东西丢了", "能退换吗", "怎么付款", "谢谢", "再见", "测一下我适合什么风格", "带我逛一圈", "说慢点", "讲个笑话",
)
FIXED = (
    *POLITE, "谢谢您！", "请稍等，我确认一下位置。", "您还在吗？我在这里等您，跟上来就继续走。", "好的，咱们继续走。", "我停下了。再摸一下头就继续走。", "好的，继续走。",
    "好的，我停下了。要接着走就说继续。", "好的，咱们继续。", "我需要检查一下，请稍等，店员马上过来。", "请大家先不要靠近我，店员马上来处理。", "我恢复好了，继续为您服务。", "店员已经接到，马上过来。",
    "请附近的店员过来一下，这里需要帮忙。", "还有什么想看的吗？", "我先去忙啦，需要帮忙随时叫我。", "想看衣服、问路，还是找店员？直接跟我说就行。", "好的，我在这里。您需要什么？", "我在呢，想看衣服还是找地方？",
    "商品已经交给您啦，谢谢光临，欢迎下次再来！", "这张订单已经取消。",
)


def lines(sv, seeds=(1, 2)) -> list[str]:
    led = sv.led.reader()
    out: dict = dict.fromkeys(FIXED)
    try:
        for seed in seeds:
            d = Dialog(sv.kb, led.stock, coupon=lambda *_: None, today=lambda: datetime.now(CN).date(), rng=random.Random(seed), robot=sv.dialog.robot, store=sv.dialog.store, reach=lambda p: True)
            for q in ASK:
                d.reset()
                out[d.hear(q).text] = None
            for p, v in sv.site["points"].items():
                if v.get("kind") != "way":
                    d.reset()
                    out[d.hear(f"带我去{v['name']}").text] = None
                    out[d.arrived(p).text] = None
            for i in sv.kb.on_sale():
                d.reset()
                for q in ASK_ITEM:
                    out[d.hear(q.format(i.name)).text] = None
    finally:
        if led is not sv.led:
            led.db.close()
    return [spoken(t) for t in out if t]
