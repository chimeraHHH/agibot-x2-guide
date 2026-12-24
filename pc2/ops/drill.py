"""异常演练：在正在运行的程序上制造一种软件异常，量出多久恢复，并写进当天报告。./x2 drill 主程序

断网、断电、急停要人动手，做法见《真机验证清单》第 5 组。
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

KINDS = {
    "主程序": "主程序突然退出。正在走的话会先停下",
    "卡死": "主程序没有退出，但不再响应",
    "听声": "听声进程突然退出，几秒内听不见",
    "播报": "播报进程突然退出，先改用机器人自带的声音",
}


def tree(root) -> dict:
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
                out["播报" if "speech.voice" in cmds.get(c, "") else "听声" if "speech.ears" in cmds.get(c, "") else f"子进程{c}"] = c
    return out


def drill(home, remote, kind, most=90.0, say=print) -> float | None:
    """返回恢复用了多少秒；没恢复返回 None。remote 是连到正在运行的程序的接口。"""
    boss = int((Path(home) / "logs/pid").read_text(encoding="utf8"))
    before = tree(boss)
    who = "主程序" if kind == "卡死" else kind
    if who not in before:
        raise RuntimeError(f"没有找到{who}进程。程序要用 ./x2 start 启动")
    was = remote.login().ask("/api/state")
    say(f"{KINDS[kind]}。现在{was.get('mode_name', '')}，在{was.get('at', '')}")
    t0 = time.monotonic()
    os.kill(before[who], signal.SIGSTOP if kind == "卡死" else signal.SIGKILL)

    def back():
        now = tree(boss)
        if now.get(who, before[who]) == before[who]:
            return False
        try:
            s = remote.login().ask("/api/state")
        except (OSError, KeyError, ValueError):
            return False
        return s.get("mode") not in (None, "boot") and (who == "主程序" or s.get("speech", {}).get(who, False))

    while time.monotonic() - t0 < most:
        if back():
            took = round(time.monotonic() - t0, 1)
            remote.ask("/api/do", {"name": "note", "args": {"text": f"异常演练：{KINDS[kind].split('。')[0]}，{took} 秒后恢复"}})
            return took
        time.sleep(0.2)
    return None
