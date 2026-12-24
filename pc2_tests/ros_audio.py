"""全链路联测：顾客的声音从麦克风进，机器人的声音和动作出。

需要 ROS 2 Humble、aimdk_msgs、sherpa_onnx 和语音模型：
python3 -m pc2_tests.ros_audio 数据目录 [--noise 店内噪声.wav] [--clips 顾客录音目录]
模拟机器人带喇叭回声和混响。顾客录音目录里要有 shoes/yes/coat/loo.wav；
不给时用本地合成再变调，与机器人音色区分。
"""

import json
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINES = {"shoes": "带我去看鞋子", "yes": "好的，走吧", "coat": "等一下，我想看大衣", "loo": "请问洗手间在哪里"}


def customers(home, folder):
    """用较慢语速合成再整体变调，得到另一个人的声音。"""
    import numpy as np

    from pc2.speech.synth import Synth, write_wav

    folder.mkdir(parents=True, exist_ok=True)
    if all((folder / f"{k}.wav").exists() for k in LINES):
        return
    s = Synth(home / "models", folder / "tmp", speed=0.92, threads=2)
    s.load()
    for k, text in LINES.items():
        x = np.concatenate([s.get(p) for p in s.parts(text)]).astype(np.float32)
        t = np.arange(0, len(x), 1.13)
        write_wav(folder / f"{k}.wav", np.interp(t, np.arange(len(x)), x))


def main(argv):
    import rclpy
    from std_msgs.msg import String

    from pc2 import kb as kbmod
    from pc2.flow.service import Service
    from pc2.ledger import Ledger
    from pc2.robot.ros import RosRobot
    from pc2.speech.client import Speech

    home = Path(argv[0]).resolve()
    noise = argv[argv.index("--noise") + 1] if "--noise" in argv else None
    clips = Path(argv[argv.index("--clips") + 1]) if "--clips" in argv else home / "test_clips"
    customers(home, clips)
    site = json.loads((ROOT / "pc2/demo/site.json").read_text(encoding="utf8"))
    site.setdefault("map", {})["id"] = 7
    site["nav"] = {**site.get("nav", {}), "speed": 0.6, "speed_max": 0.6}
    site["service"] = {"greet_gap": 2}
    site["speech"] = {"threads": 2, **site.get("speech", {})}
    path = Path("/tmp/x2_audio_site.json")
    path.write_text(json.dumps(site, ensure_ascii=False), encoding="utf8")
    mock = subprocess.Popen([sys.executable, "-m", "pc2.robot.mock", str(path)], cwd=ROOT)
    results, t0 = [], time.monotonic()
    speech = None
    try:
        rclpy.init()
        robot = RosRobot(site)
        ctl = robot.node.create_publisher(String, "/x2mock/control", 10)
        send = lambda **kw: ctl.publish(String(data=json.dumps(kw)))
        seen = {}
        robot.node.create_subscription(String, "/x2mock/state", lambda m: seen.update(json.loads(m.data)), 10)
        speech, led = Speech(home, site, robot), Ledger(":memory:")
        if "--trace" in argv:
            poll, old = speech.poll, [None]

            def traced():
                out, beat = poll(), speech.info.get("ears")
                for e in out + ([{"type": "beat", **beat}] if beat and beat != old[0] else []):
                    print(f"      {time.monotonic() - t0:6.2f} {'说' if speech.speaking else ' '} {json.dumps(e, ensure_ascii=False)[:230]}", flush=True)
                old[0] = beat and dict(beat)
                return out

            speech.poll = traced
        sv = Service(site, kbmod.load(ROOT / "pc2/demo/store", site), led, robot, speech, time.monotonic, rng=random.Random(1), wall=time.time)

        def run(sec, until=None):
            end = time.monotonic() + sec
            while time.monotonic() < end:
                sv.step()
                if until and until():
                    return True
                time.sleep(0.03)
            return bool(until and until())

        def check(name, ok, note="", must=False):
            results.append((name, bool(ok)))
            print(f"{'通过' if ok else '失败'} {time.monotonic() - t0:5.1f}s  {name}  {note}", flush=True)
            if must and not ok:
                raise SystemExit("前置条件不满足，后面不用测了")

        ev = lambda *k: led.events(k)
        last = lambda k: (ev(k) or [{}])[-1]

        def say(name, db=-26):
            """播放一句顾客录音，等到听出结果。"""
            n = len(ev("heard")) + len(ev("ignored"))
            t = time.monotonic()
            send(say_wav=str(clips / f"{name}.wav"), db=db)
            run(9, lambda: len(ev("heard")) + len(ev("ignored")) > n)
            return round(time.monotonic() - t, 1)

        quiet = lambda s=25: run(s, lambda: not speech.speaking)
        ready = run(30, lambda: (speech.voice.ready and speech.ears.ready and robot.state.pose) or speech.voice.starts > 1 or speech.ears.starts > 1)
        check("语音进程就绪", ready and speech.voice.ready and speech.ears.ready, f"日志在 {home}/logs", must=True)
        send(room={"noise": noise, "noise_db": -46, "echo_db": -14})
        run(1.5)
        check("麦克风数据正常", run(6, lambda: speech.mic_ok), must=True)
        speech.say("设备自检完成，现在开始营业。欢迎光临，今天也请多多关照。", "t")  # 开机第一句，同时让回声消除学会自己的声音
        quiet()
        check("本地合成能推流出声", seen.get("audio", 0) > 50000, seen.get("audio"), must=True)
        send(walk_in=True)
        check("主动迎宾", run(10, lambda: ev("greet")))
        quiet()
        run(0.6)
        say("shoes")
        check("听懂“带我去看鞋子”", "鞋" in last("heard").get("plain", ""), last("asr"), must=True)
        quiet()
        run(0.4)
        say("yes")
        check("听懂“好的走吧”并开始带路", run(12, lambda: sv.mover.active), last("asr").get("texts"), must=True)
        send(people="follow")
        check("走到鞋区", run(40, lambda: ev("nav_end")) and last("nav_end")["outcome"] == "arrived", last("nav_end").get("seconds"))
        run(6, lambda: speech.speaking and "到了" not in speech.text)
        run(1.0)
        n = len(ev("heard"))
        busy = speech.speaking
        say("coat", -22)
        run(4, lambda: len(ev("heard")) > n)
        check("播报时插话能听到", len(ev("heard")) > n, (busy, last("asr").get("texts"), last("asr").get("play")))
        quiet()
        run(0.4)
        send(alarm=2.5)
        speech.say("这是一句会被系统告警打断的话，告警结束后要重新说完。", "a")
        ok = []
        run(16, lambda: any(ok) or ok.append(not speech.pending) or ok[-1])
        check("系统告警优先，之后补说", ok and ok[-1], [e["text"] for e in ev("voice_preempted")])
        speech.ears.proc.kill()
        speech.voice.proc.kill()
        run(2)
        speech.say("语音进程断了也要能说话。", "b")
        check("语音进程崩溃时改用机器人自带播报", run(6, lambda: any(c.startswith("tts:") for c in seen.get("calls", []))), len(ev("child_down")))
        check("两个语音进程自动恢复", run(40, lambda: speech.voice.ready and speech.ears.ready))
        run(3)
        quiet()
        n = len(ev("asr"))
        wait = say("loo")
        check("恢复后继续服务", len(ev("asr")) > n and "洗手间" in "".join(last("asr")["texts"]), last("asr").get("texts"))
        lat, first = sorted(e["ms"] for e in ev("asr") if e.get("ms")), sorted(e["s"] for e in ev("latency"))
        print(f"说完到出识别结果 {lat[len(lat) // 2] if lat else None} 毫秒（中位，{len(lat)} 句）；说完到机器人开口 {first} 秒")
    finally:
        if speech:
            speech.close()
            robot.close()
        mock.terminate()
        mock.wait(5)
        if rclpy.ok():
            rclpy.shutdown()
    bad = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过，用时 {time.monotonic() - t0:.0f} 秒")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
