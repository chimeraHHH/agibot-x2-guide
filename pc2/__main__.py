"""X2 PC2 entrypoint. Native communication is isolated from the simulation server."""

from __future__ import annotations

import argparse
import contextlib
import os
import platform
import queue
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from guide import dialogue as d
from guide.facts import current, require
from guide.language import LocalInterpreter

from . import VERSION, audio
from .conversation import Desk
from .guard import load_routes
from .ros import Transport
from .site import ROOT, site_data

HELP = "输入顾客文字。操作员命令 /welcome 迎宾  /next 换客  /list 待接单  /accept 编号  /quit 退出"
NAV_HELP = "监督导引命令 /go S1 现场放行  /pause 暂停  /resume 恢复  /stop 请求停止。请保留独立应急接管手段。"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def inputs(lines):
    # A private handle keeps a blocking console read off the interpreter's stdin lock.
    try:
        with os.fdopen(
            os.dup(sys.stdin.fileno()), "r", encoding="utf-8", errors="replace"
        ) as source:
            for text in source:
                lines.put(text.strip())
    finally:
        lines.put("/quit")


def say_result(bus, cfg, text):
    if cfg.get("rehearsal"):
        text = "演练。" + text
    print("导购", text, flush=True)
    bus.speak(text)


def operate(line, desk, bus):
    command, _, arg = line.partition(" ")
    g = bus.guard
    if command == "/quit":
        return False
    if command == "/stop":
        check(g and g.job, "当前无导引任务")
        g.stop()
    elif command == "/pause":
        check(g and g.job, "当前无导引任务")
        g.pause()
    elif command == "/resume":
        check(g and g.job, "当前无导引任务")
        g.resume()
    elif command == "/go":
        check(
            g
            and not g.job
            and not bus.pending
            and not bus.playing
            and time.monotonic() >= bus.mute_until,
            "请先检查导引状态与播报",
        )
        check(desk.target == arg and desk.approved_until > desk.clock(), "缺少有效顾客确认")
        desk.target = None
        desk.approved_until = 0
        g.start(arg)
    elif command == "/list":
        print("本机待接单", desk.orders(), flush=True)
    elif g and g.job:
        raise ValueError("导引任务未结束，请先核实停止")
    elif command == "/next":
        desk.reset()
    elif command == "/welcome":
        desk.reset()
        say_result(bus, desk.cfg, desk.ask("您好")["text"])
    elif command == "/accept":
        if desk.accept(int(arg)):
            say_result(bus, desk.cfg, "已收到店员接单确认。")
        print("已登记店员回执", arg, flush=True)
    else:
        raise ValueError("无效操作员命令")
    return True


def run_loop(node, rclpy, bus, desk):
    lines = queue.SimpleQueue()
    threading.Thread(target=inputs, args=(lines,), daemon=True).start()
    print(HELP, flush=True)
    if bus.guard:
        print(NAV_HELP, flush=True)
    future = None
    listening_epoch = 0
    asr_epoch = -1
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.025)
            g = bus.guard
            if g and desk.target and not g.ok():
                desk.target = None
                desk.approved_until = 0
            for kind, value in bus.poll():
                if kind == "tts":
                    print("播报服务已受理" if value else "播报未确认，检查设备", flush=True)
                elif kind == "arrived":
                    point = desk.cfg["layout"]["points"][value]["name"]
                    product = desk.shop.index.get(desk.state["selected"])
                    msg = "已到达" + point + "。"
                    if (
                        product
                        and product["point"] == value
                        and all(
                            current(v) for v in (product, desk.cfg["layout"], desk.cfg["catalog"])
                        )
                    ):
                        msg += d.brief(product) + "。尺码与余量请向店员核实。"
                    say_result(bus, desk.cfg, msg)
                else:
                    print("导引状态", kind, value, flush=True)
            try:
                line = lines.get_nowait() if not lines.empty() else None
                if line is not None:
                    listening_epoch += 1
                    bus.utterance = None
                    bus.audio.reset()
                if line and line.startswith("/"):
                    if line.startswith("/go") and future:
                        raise ValueError("请等上一段语音转写结束，再重新确认带路")
                    if not operate(line, desk, bus):
                        return
                    continue
                if future and future.done():
                    done, future = future, None
                    bus.drop_voice = False
                    if line is None and asr_epoch == listening_epoch:
                        line = done.result()
                if bus.utterance and not future and line is None:
                    asr_epoch = listening_epoch
                    bus.drop_voice = True
                    future = pool.submit(audio.recognize, bus.utterance)
                    bus.utterance = None
                if not line:
                    continue
                # Recognized speech cannot execute console operations or start a PNC task.
                if g and g.job:
                    clean = d.clean(line)
                    if clean in d.END or d.has(clean, d.STOP + ("人工接管",)):
                        g.stop()
                    elif clean == "停" or d.has(clean, d.WAIT):
                        if g.job.status == "running":
                            g.pause()
                        elif g.job.status != "paused":
                            g.stop()
                    continue
                require(not bus.pending, "上一条播报请求还未完成")
                response = desk.ask(line, g.origin if g else None)
                print("处理路径", response.get("processing", "rules"), flush=True)
                say_result(bus, desk.cfg, response["text"])
                if response["kind"] == "ticket":
                    print("本机工单", desk.orders(), flush=True)
                if response["kind"] == "handoff":
                    print(
                        "顾客已确认，现场核实后可于 15 秒内输入 /go", response["target"], flush=True
                    )
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                print("未执行", str(exc), file=sys.stderr, flush=True)

    finally:
        # A pending ASR worker must not postpone the shutdown stop request.
        pool.shutdown(wait=False, cancel_futures=True)


def entry(args):
    print(
        "X2 PC2", VERSION, platform.system(), platform.machine(), sys.version.split()[0], flush=True
    )
    cfg = site_data(args.site, rehearsal=args.rehearsal)
    routes = load_routes(args.routes, cfg) if args.routes else None
    model = LocalInterpreter(port=args.port, timeout=6)
    available = model.health()["ready"]
    print(
        "资料",
        cfg["title"],
        "Qwen3",
        available,
        "离线识别环境",
        audio.PYTHON.is_file(),
        "导航适配",
        bool(routes),
        flush=True,
    )
    if args.command == "check":
        if not available and args.require_model:
            raise ValueError("模型未就绪")
        return
    if args.require_model:
        check(available, "要求使用的 Qwen3 模型未就绪")
    if args.mic:
        check(audio.PYTHON.is_file(), "请先执行 ./x2 setup-asr")
        if args.command in {"doctor", "run"}:
            # Exercise model loading without consuming a microphone frame.
            check(audio.ready(), "本地语音依赖或权重不可用，请执行 ./x2 setup-asr")
    import rclpy
    from rclpy.signals import SignalHandlerOptions

    rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)
    node = rclpy.create_node("x2_store_guide", enable_rosout=False, start_parameter_services=False)
    bus = None
    try:
        bus = Transport(node, mic=args.mic, routes=routes)
        limit = time.monotonic() + 5.5
        while time.monotonic() < limit and (bus.missing() or (bus.guard and not bus.guard.ok())):
            rclpy.spin_once(node, timeout_sec=0.05)
        missing = bus.missing()
        check(not missing, "未发现设备端点 " + ", ".join(missing))
        if bus.guard:
            check(bus.guard.ok(), "地图、电量、诊断或位置尚未通过检查")
        print("ROS 接口检查通过，尚未发送设备指令", flush=True)
        if args.command == "doctor":
            return
        if args.command == "speak":
            bus.speak("您好，语音导购接口测试。")
            while bus.pending:
                rclpy.spin_once(node, timeout_sec=0.04)
                for kind, ok in bus.poll():
                    if kind == "tts":
                        check(ok, "播报服务未确认")
            print("播报接口返回成功，请现场核对实际声音")
            return
        db = "practice.sqlite" if args.rehearsal else "staff.sqlite"
        with contextlib.closing(
            Desk(cfg, model if available else None, ROOT / ".local" / db)
        ) as desk:
            run_loop(node, rclpy, bus, desk)
    finally:
        if bus and bus.guard and bus.guard.job:
            print("退出前请求停止，必须现场核对", file=sys.stderr, flush=True)
            bus.guard.stop("程序退出")
            until = time.monotonic() + 3
            while time.monotonic() < until and bus.guard.job:
                rclpy.spin_once(node, timeout_sec=0.03)
                bus.poll()
            if bus.guard.job:
                print("停稳未确认，请立即现场接管", file=sys.stderr, flush=True)
        node.destroy_node()
        rclpy.shutdown()


def main():
    parser = argparse.ArgumentParser(description="X2 PC2 门店导购")
    parser.add_argument("command", choices=["check", "doctor", "speak", "run"])
    parser.add_argument("--mic", action="store_true", help="启用本地麦克风语音处理")
    parser.add_argument("--rehearsal", action="store_true", help="带演练提示，禁止 PNC")
    parser.add_argument("--site", type=Path, help="店方核准的 JSON 资料")
    parser.add_argument("--routes", type=Path, help="经核准的米制路线文件，默认不加载")
    parser.add_argument("--port", type=int, metavar="PORT", default=11439)
    parser.add_argument("--require-model", action="store_true")
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("端口无效")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    try:
        entry(args)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ValueError, ImportError, OSError, RuntimeError, sqlite3.Error, AttributeError) as exc:
        raise SystemExit("X2 未就绪，" + str(exc)) from exc


if __name__ == "__main__":
    main()
