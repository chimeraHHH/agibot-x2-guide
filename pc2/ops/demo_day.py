"""用仿真的半天营业给网页看效果：python3 -m pc2.ops.demo_day [端口] [--hours 5.9]

先用虚拟时钟跑出当天的营业记录，再按真实时间接着运行，网页上的按钮都能用。
全部是仿真数据，看板和报告会自动标明。
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
import time
from pathlib import Path

from ..robot.sim import SimClock
from ..web.server import Web
from .setup import Setup, save_site
from .soak import Shop


def build(home, hours=5.9, seed=5, now=None):
    """返回跑完一段营业时间、停在“现在”的仿真世界。"""
    home = Path(home)
    clock = SimClock(wall=(now or time.time()) - hours * 3600 - 600)
    shop = Shop(seed, db=str(home / "shop.sqlite"), clock=clock)
    shop.day(hours, close=False)
    clock.advance(max(0.0, (now or time.time()) - clock.wall()))
    shutil.copytree(shop.w.kb.source, home / "store", dirs_exist_ok=True)
    save_site(home / "site.json", shop.w.site)
    Setup(shop.w.sv, home)
    return shop.w


def main(argv=None):
    ap = argparse.ArgumentParser(description="仿真营业半天，再打开店员台和看板")
    ap.add_argument("port", nargs="?", type=int, default=8080)
    ap.add_argument("--hours", type=float, default=5.9)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="x2demo_") as tmp:
        w = build(tmp, a.hours)
        web = Web(w.sv, tmp, a.port, a.host).start()
        print(f"店员台 http://127.0.0.1:{web.port}/ 口令 {w.site['staff']['pin']}；看板 http://127.0.0.1:{web.port}/board", flush=True)
        try:
            while True:
                t = time.monotonic()
                w.run(0.1)
                time.sleep(max(0.0, 0.1 - (time.monotonic() - t)))
        except KeyboardInterrupt:
            web.close()


if __name__ == "__main__":
    main()
