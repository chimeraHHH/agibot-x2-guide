"""Use './sim help' for commands."""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

from .api import serve
from .data import ROOT, load_demo
from .replay import run_scenarios, verify_export

LOCAL = ROOT / ".local"


def health(port):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1) as res:
            info = json.load(res)
            if info.get("name") == "anna-x2-sim":
                return info["pid"]
    except (OSError, ValueError, AttributeError, KeyError):
        return None


def service(cmd, port):
    LOCAL.mkdir(exist_ok=True)
    pidfile = LOCAL / f"{port}.pid"
    pid = health(port)
    mine = int(pidfile.read_text()) if pidfile.exists() else None
    url = f"http://127.0.0.1:{port}/"
    if cmd == "stop":
        if not pid or pid != mine:
            raise SystemExit("没有找到由该目录启动的后台模拟台")
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not health(port):
                pidfile.unlink(missing_ok=True)
                print("已停止本地模拟台")
                return
            time.sleep(0.1)
        raise SystemExit("停止超时")
    if pid:
        if pid != mine:
            raise SystemExit("此端口有其他模拟实例，请选择 --port")
        print(f"运行中  {url}  PID {pid}")
        return
    if cmd == "status":
        raise SystemExit("模拟台未运行")
    with (LOCAL / f"{port}.log").open("ab") as out:
        child = subprocess.Popen(
            [sys.executable, "-m", "guide", "serve", "--port", str(port)],
            start_new_session=True,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
        )
    for _ in range(270):
        if child.poll() is not None:
            break
        if health(port) == child.pid:
            pidfile.write_text(str(child.pid))
            print(f"本地模拟台  {url}  PID {child.pid}")
            return
        time.sleep(0.1)
    if child.poll() is None:
        child.terminate()
    raise SystemExit(f"未能启动，请查看 .local/{port}.log")


def main():
    parser = argparse.ArgumentParser(description="X2 门店模拟台，仅限离线测试")
    parser.add_argument(
        "command",
        choices=[
            "start",
            "stop",
            "status",
            "serve",
            "validate",
            "replay",
            "bench",
            "pack",
            "model-setup",
            "model-status",
            "model-stop",
            "llm-bench",
            "verify",
            "help",
        ],
        nargs="?",
        default="serve",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--out", default=str(ROOT / "artifacts"))
    parser.add_argument("--file", help="供 verify 复跑的导出 JSON 文件")
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("端口范围无效")
    if args.command.startswith("model-"):
        from .runtime import manage

        manage(args.command)
    elif args.command == "llm-bench":
        from .llm_bench import run
        from .runtime import interpreter

        run(args.out, interpreter())
    elif args.command == "serve":
        from .runtime import interpreter

        serve(args.port, LOCAL / f"shop-{args.port}.sqlite", interpreter())
    elif args.command in ("start", "stop", "status"):
        service(args.command, args.port)
    elif args.command == "replay":
        run_scenarios(args.out)
    elif args.command == "bench":
        from .bench import benchmark

        benchmark(args.out)
    elif args.command == "pack":
        from .pack import package

        package(args.out)
    elif args.command == "verify":
        if not args.file:
            parser.error("verify 需指定 --file 导出的JSON文件")
        try:
            with open(args.file, encoding="utf8") as file:
                count = verify_export(json.load(file))
            print(f"复跑一致，已核对 {count} 个事件、工单、版本和最终状态")
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            raise SystemExit(f"复跑失败，{exc}") from exc
    elif args.command == "validate":
        config = load_demo()
        print(
            "样例检查通过",
            config["layout"]["map_id"],
            len(config["catalog"]["items"]),
            "条商品资料",
        )
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
