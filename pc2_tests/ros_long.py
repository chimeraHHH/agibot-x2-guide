"""真实时长连续运行：看护 + 主程序 + 两个语音进程 + 网页对接模拟机器人，顾客一位接一位真的出声说话。

python3 -m pc2_tests.ros_long 数据目录 --minutes 120 --work 工作目录 [--noise 店内噪声.wav]

数据目录里要有 models（只读）。每分钟记一次各进程内存；每隔几分钟按顺序制造一种故障，
看多久能恢复到又接待好一位顾客。结果写到 工作目录/result.json。
"""

import argparse
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from pc2.__main__ import Remote
from pc2.home import init
from pc2.ledger import Ledger

ROOT = Path(__file__).resolve().parents[1]
# 顾客说的话 → 可接受的主题；None 表示只看有没有听见（答案取决于前面聊到哪）
LINES = {
    "带我去看鞋子": {"带路", "位置导引"}, "好的，走吧": None, "请问洗手间在哪里": {"设施位置"}, "有没有适合上班穿的大衣": {"商品推荐"},
    "这件大衣多少钱": {"价格", "商品介绍", "商品咨询"}, "有没有M码": None, "停车场怎么走": {"设施位置"}, "你们晚上几点关门": {"营业信息", "营业时间"},
    "买了不合适可以退吗": {"退换货"}, "今天有什么优惠活动": {"活动优惠"}, "试衣间在哪里": {"位置导引", "带路"}, "帮我推荐一条裙子": {"商品推荐"},
    "羊毛大衣怎么洗": {"洗护"}, "谢谢你，再见": None,
}
TALKS = [
    ["带我去看鞋子", "好的，走吧", "谢谢你，再见"], ["请问洗手间在哪里", "谢谢你，再见"], ["有没有适合上班穿的大衣", "有没有M码", "谢谢你，再见"],
    ["今天有什么优惠活动", "买了不合适可以退吗", "谢谢你，再见"], ["停车场怎么走", "你们晚上几点关门", "谢谢你，再见"], ["试衣间在哪里", "好的，走吧", "谢谢你，再见"],
    ["帮我推荐一条裙子", "有没有M码", "谢谢你，再见"], ["羊毛大衣怎么洗", "这件大衣多少钱", "谢谢你，再见"],
]
FAULTS = ["播报进程被杀", "听声进程被杀", "主程序被杀", "主程序卡死", "运控重启", "通信丢包", "定位丢失", "系统告警打断"]


def voices(home, folder):
    """顾客的声音：本地合成放慢再变调，三种音色。真实顾客的声音要在现场测。"""
    import numpy as np

    from pc2.speech.synth import Synth, write_wav

    folder.mkdir(parents=True, exist_ok=True)
    s = None
    for k, text in enumerate(LINES):
        for v, step in enumerate((1.10, 1.16, 0.92)):
            f = folder / f"{k}_{v}.wav"
            if not f.exists():
                if not s:
                    s = Synth(home / "models", folder / "tmp", speed=0.94, threads=2)
                    s.load()
                x = np.concatenate([s.get(p) for p in s.parts(text)]).astype(np.float32)
                write_wav(f, np.interp(np.arange(0, len(x), step), np.arange(len(x)), x))
    return {text: [folder / f"{k}_{v}.wav" for v in range(3)] for k, text in enumerate(LINES)}


def tree(root):
    """{名字: 进程号}：看护进程下面的主程序和两个语音进程。"""
    kids, cmds = {}, {}
    for p in Path("/proc").glob("[0-9]*"):
        try:
            kids.setdefault(int((p / "stat").read_text().rsplit(")", 1)[1].split()[1]), []).append(int(p.name))
            cmds[int(p.name)] = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore")
        except (OSError, ValueError, IndexError):
            continue
    out = {"看护": root}
    for pid in kids.get(root, []):
        if "pc2 run" in cmds.get(pid, ""):
            out["主程序"] = pid
            for c in kids.get(pid, []):
                out["播报" if "voice" in cmds.get(c, "") else "听声" if "ears" in cmds.get(c, "") else f"子进程{c}"] = c
    return out


def rss(pid):
    try:
        return next(int(x.split()[1]) / 1024 for x in Path(f"/proc/{pid}/status").read_text().splitlines() if x.startswith("VmRSS"))
    except (OSError, StopIteration):
        return 0.0


def main(argv=None):
    import rclpy
    from std_msgs.msg import String

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("home", type=Path)
    ap.add_argument("--minutes", type=float, default=120)
    ap.add_argument("--every", type=float, default=6, help="几分钟制造一次故障，0 不制造")
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--noise")
    a = ap.parse_args(argv)
    home, work, rng = a.home.resolve(), a.work.resolve(), random.Random(4)
    work.mkdir(parents=True, exist_ok=True)
    clips = voices(home, work / "clips")
    if not (work / "models").exists():
        (work / "models").symlink_to(home / "models")  # 要在 init 之前，它会建一个空目录
    init(work)
    site = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
    site.setdefault("map", {})["id"] = 7
    site["nav"] = {**site.get("nav", {}), "speed": 0.6, "speed_max": 0.6}
    site["service"] = {"greet_gap": 3}
    site["speech"] = {**site.get("speech", {}), "threads": 2}
    site["staff"], site["web"] = {"pin": "7351"}, {"port": 18090}
    (work / "site.json").write_text(json.dumps(site, ensure_ascii=False), encoding="utf8")
    mock = subprocess.Popen([sys.executable, "-m", "pc2.robot.mock", str(work / "site.json")], cwd=ROOT)
    rclpy.init()
    node, seen = rclpy.create_node("x2long_test"), {}
    ctl = node.create_publisher(String, "/x2mock/control", 10)
    node.create_subscription(String, "/x2mock/state", lambda m: seen.update(json.loads(m.data)), 10)
    threading.Thread(target=lambda: rclpy.spin(node), daemon=True).start()
    send = lambda **kw: ctl.publish(String(data=json.dumps(kw)))
    time.sleep(2)
    log = open(work / "run.log", "a", encoding="utf8")
    watch = subprocess.Popen([sys.executable, "-m", "pc2.watch", "--"], cwd=ROOT, env={**os.environ, "X2_HOME": str(work)}, stdout=log, stderr=subprocess.STDOUT)
    r, t0 = Remote(work), time.monotonic()
    out = {"开始": time.strftime("%F %T"), "计划分钟": a.minutes, "顾客": 0, "接待完成": 0, "说话": 0, "听见": 0, "答对": 0, "该答对的": 0, "带路": 0, "带路到达": 0, "故障": [], "内存": [], "没听见": {}, "答偏": {}}
    led = None

    def ask(path, data=None):
        try:
            return r.ask(path, data)
        except (OSError, KeyError, ValueError):
            return {}

    def wait(sec, fn, gap=0.1):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            got = fn()
            if got:
                return got
            time.sleep(gap)
        return None

    def ready():
        r.cookie = ""
        try:
            r.login()
        except (OSError, KeyError, ValueError):
            return None
        s = ask("/api/state")
        return s if s.get("located") and s.get("mode") not in (None, "boot") else None

    def top():
        got = led.db.execute("select max(id) from event").fetchone()[0]
        return got or 0

    def fresh(mark, *kinds):
        return led.events(kinds, after=mark)

    def quiet(sec=25):
        """机器人说完：喇叭数据 1.2 秒没有再增加。"""
        box = [seen.get("audio"), time.monotonic()]

        def still():
            if seen.get("audio") != box[0]:
                box[:] = [seen.get("audio"), time.monotonic()]
            return time.monotonic() - box[1] > 1.2

        wait(sec, still)

    def visit():
        """一位顾客：走近、说几句、可能跟着走一趟、离开。返回这一单是否顺利。"""
        out["顾客"] += 1
        send(people="none")
        mark, fine = top(), True
        time.sleep(0.5)
        send(walk_in=True)
        greeted = wait(12, lambda: fresh(mark, "greet"))
        quiet(12)
        for text in rng.choice(TALKS):
            mark = top()
            out["说话"] += 1
            send(say_wav=str(rng.choice(clips[text])), db=rng.choice((-24, -26, -28)))
            heard = wait(9, lambda: fresh(mark, "heard"))
            if not heard:
                out["没听见"][text] = out["没听见"].get(text, 0) + 1
                fine = fine and LINES[text] is None
                continue
            out["听见"] += 1
            answer = wait(4, lambda: fresh(mark, "answer"))
            if LINES[text]:
                out["该答对的"] += 1
                if answer and answer[0]["topic"] in LINES[text]:
                    out["答对"] += 1
                else:
                    fine = False
                    key = f"{text} → {heard[0]['plain']} → {answer[0]['topic'] if answer else '没有回答'}"
                    out["答偏"][key] = out["答偏"].get(key, 0) + 1
            if text == "好的，走吧":
                send(people="follow")
                if wait(6, lambda: fresh(mark, "nav_start")):
                    out["带路"] += 1
                    end = wait(70, lambda: fresh(mark, "nav_end"))
                    ok = bool(end) and end[0]["outcome"] == "arrived"
                    out["带路到达"] += ok
                    fine = fine and ok
            quiet()
        send(people="leave")
        time.sleep(1.5)
        send(people="none")
        time.sleep(5.5)  # 位置空了几秒，机器人才当作来了下一位
        out["接待完成"] += bool(greeted and fine)
        return bool(greeted and fine)

    def hurt(kind):
        """制造一种故障，返回撤销它的动作。"""
        pid = tree(watch.pid)
        if kind in ("播报进程被杀", "听声进程被杀", "主程序被杀"):
            os.kill(pid[{"播": "播报", "听": "听声", "主": "主程序"}[kind[0]]], signal.SIGKILL)
        elif kind == "主程序卡死":
            os.kill(pid["主程序"], signal.SIGSTOP)
        elif kind == "运控重启":
            send(forget_source=True)
        elif kind == "通信丢包":
            send(drop_service=0.4)
            return lambda: send(drop_service=0)
        elif kind == "定位丢失":
            send(faults={"lost": True})
            return lambda: send(faults={"lost": False})
        else:
            send(alarm=3.0)
        return lambda: None

    def sample():
        now = {k: round(rss(p)) for k, p in tree(watch.pid).items()}
        out["内存"].append({"分钟": round((time.monotonic() - t0) / 60, 1), **now})
        (work / "result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf8")
        return now

    try:
        if not wait(90, ready, 0.5):
            raise SystemExit("程序没有起来，看 run.log")
        led = Ledger(work / "shop.sqlite").reader()
        wait(90, lambda: {"播报", "听声"} <= set(tree(watch.pid)), 1)
        time.sleep(12)
        send(room={"noise": a.noise, "noise_db": -46, "echo_db": -14})
        time.sleep(4)
        end, minute, broken = t0 + a.minutes * 60, t0, t0 + a.every * 60 if a.every else 1e18
        n = 0
        while time.monotonic() < end:
            if time.monotonic() > broken and end - time.monotonic() > 200:
                kind, broken, began = FAULTS[n % len(FAULTS)], time.monotonic() + a.every * 60, time.monotonic()
                n += 1
                undo = hurt(kind)
                time.sleep(8 if undo else 1)
                undo()
                tries = 0
                back = False
                while not back and tries < 4:
                    wait(60, ready, 0.5)
                    tries += 1
                    back = visit()
                out["故障"].append({"分钟": round((began - t0) / 60, 1), "种类": kind, "恢复": back, "到再接待好一位用了": round(time.monotonic() - began), "第几位顾客成功": tries})
                print(time.strftime("%T"), out["故障"][-1], flush=True)
            else:
                visit()
            if time.monotonic() - minute >= 60:
                minute = time.monotonic()
                print(time.strftime("%T"), f"{(minute - t0) / 60:.0f} 分 顾客{out['顾客']} 完成{out['接待完成']} 听见{out['听见']}/{out['说话']} 答对{out['答对']}/{out['该答对的']} 带路{out['带路到达']}/{out['带路']}", sample(), flush=True)
        ms = sorted(e["ms"] for e in led.events(("asr",)) if e.get("ms"))
        first = [e["s"] for e in led.events(("latency",))]
        half = len(first) // 2
        mid = lambda x: round(sorted(x)[len(x) // 2], 2) if x else None
        out |= {"结束": time.strftime("%F %T"), "实际分钟": round((time.monotonic() - t0) / 60, 1), "识别中位毫秒": mid(ms), "说完到开口中位秒": {"前半程": mid(first[:half]), "后半程": mid(first[half:])},
                "程序异常": [e["why"] for e in led.events(("crash",))], "主程序启动次数": len(led.events(("boot",))), "账本": led.verify()[:2]}
        sample()
        print(json.dumps({k: v for k, v in out.items() if k != "内存"}, ensure_ascii=False, indent=1), flush=True)
    finally:
        watch.terminate()
        try:
            watch.wait(15)
        except subprocess.TimeoutExpired:
            for p in tree(watch.pid).values():
                os.kill(p, signal.SIGKILL)
        mock.terminate()
        log.close()
    os._exit(0)


if __name__ == "__main__":
    main()
