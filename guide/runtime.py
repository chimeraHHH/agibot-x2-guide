"""Own a loopback Ollama process, isolated from the system Ollama profile."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import subprocess
import time

from .data import ROOT
from .language import MODEL, PORT, LocalInterpreter, request

LOCAL = ROOT / ".local"
HOME = LOCAL / "runtime"
PID = LOCAL / "ollama.pid"
ENABLED = LOCAL / "use-ollama"


def online():
    try:
        return bool(request("/api/version", timeout=0.5).get("version"))
    except (OSError, ValueError, http.client.HTTPException):
        return False


def managed():
    if not PID.exists():
        return False
    try:
        pid = int(PID.read_text())
        command = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "command="], text=True
        ).strip()
        return pid > 1 and command.endswith("ollama serve")
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def boot():
    if online():
        if not managed():
            raise RuntimeError(f"本机 {PORT} 不是本项目启动的模型服务")
        return
    exe = shutil.which("ollama") or shutil.which(
        "ollama",
        path="/opt/homebrew/bin:/usr/local/bin:/Applications/Ollama.app/Contents/Resources",
    )
    if not exe:
        raise RuntimeError("请先安装 Ollama")
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not managed():
        env = {
            **os.environ,
            "HOME": str(HOME),
            "OLLAMA_HOST": f"127.0.0.1:{PORT}",
            "OLLAMA_MODELS": str(HOME / "models"),
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_CONTEXT_LENGTH": "4096",
            "OLLAMA_KEEP_ALIVE": "5m",
        }
        with (LOCAL / "ollama.log").open("ab") as log:
            child = subprocess.Popen(
                [exe, "serve"],
                env=env,
                cwd=ROOT,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        PID.write_text(str(child.pid))
    for _ in range(90):
        if online():
            return
        time.sleep(0.2)
    raise RuntimeError("模型启动失败，请查看 .local/ollama.log")


def interpreter():
    if not ENABLED.exists():
        return None
    try:
        boot()
    except (OSError, RuntimeError) as exc:
        print("模型服务未启动，已保留规则模式。", exc, flush=True)
        return None
    return LocalInterpreter()


def manage(cmd):
    if cmd == "model-stop":
        if managed():
            os.kill(int(PID.read_text()), signal.SIGTERM)
            for _ in range(60):
                if not managed():
                    break
                time.sleep(0.1)
            else:
                raise SystemExit("模型服务停止超时")
            PID.unlink(missing_ok=True)
        print("本项目的模型服务已停止")
        return
    if cmd == "model-status":
        print("本项目已启用" if ENABLED.exists() else "尚未启用", LocalInterpreter().health())
        return
    try:
        boot()
        if not LocalInterpreter().health()["ready"]:
            print("下载本地模型", MODEL, flush=True)
            conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=200)
            try:
                conn.request(
                    "POST",
                    "/api/pull",
                    json.dumps({"model": MODEL}),
                    {"Content-Type": "application/json"},
                )
                response = conn.getresponse()
                step = -1
                for line in response:
                    row = json.loads(line)
                    if row.get("error"):
                        raise RuntimeError(row["error"])
                    if row.get("total", 0) > 100000000:
                        done = 100 * row.get("completed", 0) // row["total"]
                        if done // 5 > step:
                            print(f"下载进度 {done}%", flush=True)
                            step = done // 5
            finally:
                conn.close()
        if not LocalInterpreter().health()["ready"]:
            raise RuntimeError("未找到本地模型")
        ENABLED.write_text(MODEL)
        print("本机模型已就绪", MODEL, "。已运行的网页服务请重启。")
    except (OSError, ValueError, http.client.HTTPException, RuntimeError) as exc:
        raise SystemExit(f"本机模型初始化失败，{exc}") from exc
