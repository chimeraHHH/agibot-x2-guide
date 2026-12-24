"""体检：开门前和出问题时，一眼看出哪里不对、该怎么办。

running() 看正在运行的机器人程序；before() 在程序启动之前检查环境、模型和资料。
每一项给出：级别（bad 必须处理 / warn 留意 / ok 正常 / info 说明）、名称、现状、处理办法。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

from ..flow.route import RouteError, audit, marked

# 状态名 → (中文名, 级别, 没有数据时怎么办)
TOPICS = {
    "mc": ("运控状态", "bad", "确认机器人已开机完成；程序要在容器里、用官方通信配置启动"),
    "pmu": ("电量", "bad", "所有话题都没有时检查通信配置；只缺这一项就重启机器人"),
    "task": ("任务引擎", "bad", "没有它就不能导航。确认没有进入“自主开发模式”，导航选装已开通"),
    "odom": ("定位结果", "bad", "要先建图并重新定位才会有数据"),
    "cloud": ("行人感知", "warn", "没有它就不会主动迎宾，也看不出面前有没有人。确认感知模块在运行"),
    "moving": ("移动障碍物", "warn", "只影响迎宾和让路时的判断，不影响机器人自带避障"),
    "touch": ("头部触摸", "warn", "摸头暂停会失效，用遥控器或手机停车"),
    "sys": ("系统模式", "warn", "无法确认自带语音助手有没有让出麦克风"),
}
FRESH = {"mc": 3, "pmu": 12, "task": 4, "odom": 3, "cloud": 5, "moving": 5, "touch": 30, "sys": 5}
MODELS = {
    "主识别（西南官话）": ("paraformer-chuan/model.int8.onnx", "paraformer-chuan/tokens.txt"),
    "副识别": ("sensevoice/model.int8.onnx", "sensevoice/tokens.txt"),
    "人声检测": ("vad/silero_vad.onnx",),
    "本地播报": ("matcha/model-steps-3.onnx", "matcha/vocos-16khz-univ.onnx", "matcha/lexicon.txt", "matcha/tokens.txt", "matcha/espeak-ng-data"),
}
SENSE = ("sense/model.onnx", "sense/vocab.txt")  # 语义匹配：缺了也能营业
WEAK_PIN = {"", "2468", "0000", "1234", "8888", "6666", "123456"}
# 用到的消息字段。固件和 SDK 版本不配套时，最先在这里露馅
FIELDS = {
    "msg": {
        "PncTaskRequest": ("task_type", "task_request", "pnc_mode", "task_id", "map_id", "target_pose", "reference_line", "target_pose_radius", "max_forward_speed"),
        "PncTaskResponse": ("task_id", "task_status"), "TaskMasterState": ("main_state", "slam_state", "loc_map_id", "loc_map_name"),
        "McCommonState": ("action_info", "body_status", "input_source"), "PmuState": ("battery_remaining_capacity_percentage", "battery_current"),
        "AudioPlayback": (), "AudioCapture": ("mic_channels", "ref_channels", "data"), "PostProcSigArray": ("post_proc_sig",),
    },
    "srv": {n: () for n in ("SetMcInputSource", "SetMcPresetMotion", "SetMcAction", "PlayEmoji", "SetPmuLed", "PlayTts", "SetVolume", "GetStoredMapByName", "MigrateSystemState", "RequestAudioFocus")},
}


class Rows(list):
    def add(self, part, level, name, text, fix=""):
        self.append({"part": part, "level": level, "name": name, "text": text, "fix": fix})


def running(sv, home) -> list[dict]:
    out = Rows()
    _body(out, sv)
    _place(out, sv.site, sv.robot.state, sv.doubt)
    _store(out, sv.kb, sv.site)
    _talk(out, sv.voice, sv.site)
    _sense(out, sv.kb.sense)
    _host(out, home, sv.site, getattr(sv, "web_port", 0))
    return out


def _body(out, sv):
    s, r, now = sv.robot.state, sv.robot, sv.now()
    if hasattr(r, "drive"):
        out.add("机器人", "warn", "机体", "现在连的是仿真机体，不是真机")
    else:
        for k, (name, level, fix) in TOPICS.items():
            t = s.seen.get(k)
            if t is None:
                out.add("机器人", level, name, "一直没有数据", fix)
            elif now - t > FRESH[k]:
                out.add("机器人", level, name, f"{round(now - t)} 秒没有新数据", fix)
            else:
                out.add("机器人", "ok", name, "正常")
        if s.system in ("Develop_Nav", "Develop_MC"):
            out.add("机器人", "bad", "系统模式", f"处在 {s.system}，定位导航或运控被停用了", "在手机 App 或用 ./x2 ready 切回 Ready，或者重启机器人")
        elif s.system == "Develop_Audio_ROS":
            out.add("机器人", "ok", "自带语音助手", "已让出麦克风")
        elif s.system:
            out.add("机器人", "warn", "自带语音助手", f"还在运行（系统模式 {s.system}），可能抢话", "等一分钟再看；一直不行就在手机 App 里关闭唤醒")
        slow = [f"{n} {ok}/{all_}" for n, (ok, all_, _) in getattr(getattr(r, "calls", None), "stats", {}).items() if all_ >= 3 and ok < 0.8 * all_]
        if slow:
            out.add("机器人", "warn", "服务调用", f"经常没有应答：{'、'.join(slow)}", "固件和 SDK 版本不一致时会这样，核对三块板的版本")
    if s.health.level != "ok":
        out.add("机器人", "bad" if s.health.level in ("stop", "nowalk") else "warn", "机器人告警", s.health.text, "按机器人 App 的提示处理")
    if s.mode and s.mode not in ("STAND_DEFAULT", "LOCOMOTION_DEFAULT"):
        out.add("机器人", "bad", "站立", f"运控模式是 {s.mode}", "扶稳后用遥控器或“站好”按钮进入稳定站立")
    b = s.battery
    if b is not None:
        out.add("机器人", "ok" if b > 40 else "warn" if b > 18 else "bad", "电量", f"{b}%" + ("，正在充电（充电时不行走）" if s.charging else ""), "" if b > 40 else "准备更换电池")
    acted = sv.setup.acted if sv.setup else None
    if acted:
        out.add("机器人", "ok" if acted.get("ok") else "bad", "动作测试", "机器人执行了动作" if acted.get("ok") else f"动作没有执行（返回 {acted.get('code')}）", "" if acted.get("ok") else "让机器人稳定站立再试；仍不行说明固件和 SDK 消息版本不一致，要装配套的 SDK")


def _place(out, site, s=None, doubt=""):
    m = site.get("map", {})
    if not m.get("id"):
        out.add("地图和路线", "bad", "地图", "还没有选定地图", "现场调试 → 地图：现场建图，或用机器人里已有的地图")
    else:
        out.add("地图和路线", "ok", "地图", f"{m.get('name', '')}（编号 {m['id']}）")
        if m.get("from") == "guess":
            out.add("地图和路线", "warn", "地图原点", "没读到地图文件，原点是推算的", "核对重新定位后的位置；或检查 /agibot/data/var/MapManagerModule 的读取权限")
        if m.get("walls") == 0:
            out.add("地图和路线", "warn", "虚拟墙", "地图里没有虚拟墙", "在机器人 App 的地图编辑里，给玻璃橱窗、镜面柱、展柜和试衣间门口画虚拟墙，再点一次“用这张地图”")
    if s is not None and m.get("id"):
        word = {3: "已定位", 2: "正在建图", 1: "正在定位", 0: "没有定位", -1: "定位用的不是本店地图"}.get(s.slam, str(s.slam))
        out.add("地图和路线", "ok" if s.slam == 3 and not doubt else "bad", "定位", doubt or word, "" if s.slam == 3 and not doubt else "现场调试 → 地图：选它现在站的点位，重新定位")
    try:
        rows = audit(site["points"], site["paths"])
    except RouteError as e:
        rows = [("bad", str(e))]
    for level, text in rows:
        out.add("地图和路线", level, "点位和路线", text, "现场调试 → 点位" if level == "bad" else "")
    if not rows:
        out.add("地图和路线", "ok", "点位和路线", f"{sum(map(marked, site['points'].values()))} 个点位都能从接待点走到")
    blank = [p["name"] for p in site["points"].values() if not p.get("say") and p.get("kind") != "way"]
    if blank:
        out.add("地图和路线", "warn", "位置说明", f"没写怎么走：{'、'.join(blank)}", "机器人走不了时要靠这句话口头指路，例如“进门左手边，鞋台旁”")


def _store(out, kb, site):
    if kb.demo:
        out.add("商品和资料", "bad", "资料", "正在用虚构的示例资料，不能接待真实顾客", "店员台 → 更多：上传店方资料")
    out.add("商品和资料", "ok" if kb.on_sale() else "bad", "商品", kb.summary(), "" if kb.on_sale() else "店员台 → 更多：上传店方资料")
    if kb.issues:
        out.add("商品和资料", "warn", "要核对的地方", f"{len(kb.issues)} 处：" + "；".join(kb.issues[:5]) + ("……" if len(kb.issues) > 5 else ""), "改好表格重新上传")
    if str(site.get("staff", {}).get("pin", "")) in WEAK_PIN:
        out.add("商品和资料", "bad", "店员口令", "口令太简单或没有设置", "在机器人上运行 ./x2 pin 换一个")


def _talk(out, voice, site):
    if not hasattr(voice, "info"):
        out.add("听和说", "warn", "语音", "现在用的是仿真语音")
        return
    for name, child, what in (("听", voice.ears, "识别"), ("说", voice.voice, "播报")):
        if child is None:
            out.add("听和说", "warn", what, "没有启用")
        elif not child.ready:
            out.add("听和说", "bad", what, "还没有启动好" if child.starts < 2 else f"启动了 {child.starts} 次都没成功", f"看日志 logs/{'ears' if name == '听' else 'voice'}.log；用 ./x2 doctor 检查模型文件")
    e = voice.info.get("ears")
    if e:
        out.add("听和说", "ok" if e["ok"] else "bad", "麦克风", f"背景声 {e['floor']} 分贝，回声消除 {e['erle']} 分贝" if e["ok"] else "收不到声音", "" if e["ok"] else "确认系统模式是 Develop_Audio_ROS；重启机器人程序")
        if e.get("lag", 0) > 60:
            out.add("听和说", "warn", "识别速度", "处理不过来，会漏听", "关掉机器人上其他占处理器的程序")
    if voice.broken >= 3:
        out.add("听和说", "warn", "播报", "本地播报没有声音，已改用机器人自带的声音", "查看 logs/voice.log")


def _sense(out, on, why=""):
    out.add("听和说", "ok" if on else "warn", "语义匹配", "已启用" if on else f"没有启用{why}", "" if on else "不影响营业，只是没见过的说法更容易听不懂。运行 ./x2 install 补齐模型和运行库")


def _host(out, home, site, port=0):
    free = shutil.disk_usage(home).free / 1e9
    out.add("系统", "ok" if free > 3 else "warn" if free > 1 else "bad", "剩余空间", f"{free:.1f} GB", "" if free > 3 else "删掉 logs 里的旧日志和录音")
    now = datetime.now()
    out.add("系统", "ok" if now.year >= 2026 else "bad", "时间", now.strftime("%Y-%m-%d %H:%M"), "" if now.year >= 2026 else "机器人时间不对，联网对时后再营业，否则统计和活动日期都会错")
    port, ips = port or site.get("web", {}).get("port", 8080), addresses()
    if ips:
        out.add("系统", "info", "手机打开", "、".join(f"http://{ip}:{port}" for ip in ips), "手机要和机器人连同一个网络")
    else:
        out.add("系统", "info", "手机打开", f"http://10.0.1.41:{port}", "这是机器人内部网的地址。手机要连接在机器人背部网口上的小路由器，见《现场运行手册》“手机怎么连”")


def addresses() -> list[str]:
    """本机的网络地址，不需要外网。10.0.1.x 是机器人内部网，手机不能直接访问。"""
    found = set()
    try:
        import fcntl
        import struct

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _, name in socket.if_nameindex():
                try:
                    found.add(socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))[20:24]))
                except OSError:
                    continue
    except (ImportError, OSError):
        pass
    return sorted(ip for ip in found if not ip.startswith(("127.", "10.0.1.", "172.17.")))


def before(home) -> list[dict]:
    """程序启动前的检查。在容器里运行。"""
    home, out = Path(home), Rows()
    out.add("系统", "ok" if sys.version_info >= (3, 10) else "bad", "Python", sys.version.split()[0], "" if sys.version_info >= (3, 10) else "需要 3.10 以上")
    try:
        import rclpy  # noqa: F401
        from aimdk_msgs import msg, srv

        lack = []
        for box, names in ((msg, FIELDS["msg"]), (srv, FIELDS["srv"])):
            for n, fields in names.items():
                kind = getattr(box, n, None)
                has = kind.get_fields_and_field_types() if kind and box is msg else {}
                lack += [n] if not kind else [f"{n}.{f}" for f in fields if f not in has]
        out.add("系统", "bad" if lack else "ok", "SDK 消息", f"缺少 {'、'.join(lack)}" if lack else "齐全", "SDK 和机器人固件要用同一版本，换好后重新运行 ./x2 install" if lack else "")
    except ImportError as e:
        out.add("系统", "bad", "ROS 和 SDK", f"载入不了：{e}", "把配套 SDK 解压到 ~/aimdk，重新运行 ./x2 install")
    dds = os.environ.get("FASTRTPS_DEFAULT_PROFILES_FILE", "")
    out.add("系统", "ok" if dds and Path(dds).exists() else "bad", "通信配置", dds or "没有设置", "" if dds and Path(dds).exists() else "要用 ./x2 start 启动，它会带上官方通信配置")
    maps = Path(os.environ.get("X2_MAPS", "/agibot/data/var/MapManagerModule"))
    ok = maps.is_dir() and os.access(maps, os.R_OK | os.X_OK)
    out.add("系统", "ok" if ok else "warn", "地图目录", str(maps) if ok else "读不到", "" if ok else "重新定位的初始位置会用推算值。检查容器有没有挂载这个目录、用户组有没有带进来")
    for name in ("numpy", "sherpa_onnx"):
        try:
            out.add("听和说", "ok", name, getattr(__import__(name), "__version__", "已安装"))
        except ImportError as e:
            out.add("听和说", "bad", name, f"载入不了：{e}", "运行 ./x2 install 安装离线包")
    for name, files in MODELS.items():
        lack = [f for f in files if not (home / "models" / f).exists()]
        out.add("听和说", "bad" if lack else "ok", name, f"缺少 {'、'.join(lack)}" if lack else "模型齐全", f"把模型放进 {home / 'models'}" if lack else "")
    from ..brain import sense

    lack = [f for f in SENSE if not (home / "models" / f).exists()]
    why = f"，缺少 {'、'.join(lack)}" if lack else (w := sense.open(home / "models/sense")) and f"：{w}"
    _sense(out, not why, why)
    try:
        site = json.loads((home / "site.json").read_text(encoding="utf8"))
        _place(out, site)
        from .. import kb as kbmod

        _store(out, kbmod.load(home / "store", site), site)
    except FileNotFoundError as e:
        out.add("商品和资料", "bad", "资料", f"没有 {e.filename}", "运行 ./x2 install 生成")
    except (OSError, ValueError, KeyError) as e:
        out.add("商品和资料", "bad", "场地文件", f"site.json 读不了：{e}", "从 site_history 里退回上一版")
        site = {}
    _host(out, home, site if "site" in locals() else {})
    return out


def warming(rows, home, settle=25.0) -> bool:
    """程序刚启动，有的数据还没到。"""
    try:
        age = time.time() - (Path(home) / "logs/pid").stat().st_mtime
    except OSError:
        return False
    return 0 <= age < settle and any(k in r["text"] for r in rows for k in ("没有数据", "还没有启动好", "没有定位", "正在定位", "收不到声音"))


def worst(rows) -> str:
    levels = {r["level"] for r in rows}
    return "bad" if "bad" in levels else "warn" if "warn" in levels else "ok"


def text(rows) -> str:
    mark = {"bad": "✗ 必须处理", "warn": "! 留意", "ok": "✓", "info": "·"}
    lines, part = [], None
    for r in sorted(rows, key=lambda r: [x["part"] for x in rows].index(r["part"])):
        if r["part"] != part:
            part = r["part"]
            lines.append(f"\n{part}")
        lines.append(f"  {mark[r['level']]} {r['name']}：{r['text']}" + (f"\n      → {r['fix']}" if r["fix"] and r["level"] != "ok" else ""))
    n = sum(r["level"] == "bad" for r in rows)
    lines.append(f"\n{time.strftime('%Y-%m-%d %H:%M')}  " + (f"有 {n} 项必须先处理" if n else "可以开始营业"))
    return "\n".join(lines)
