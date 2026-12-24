"""真机适配层：把 AimDK X2 的话题和服务变成编排层认识的状态与动作。

- 只在 PC2 运行；不碰系统预置输入源，不发底层关节或速度指令，行走一律走 PNC（避障始终开启）。
- 服务调用在后台线程排队，超时短、多次重试；高频话题只留最新一帧，按需解码。
- 需要的话题没有数据时如实反映到状态里，编排层据此降级，不会猜。
"""

from __future__ import annotations

import math
import os
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path

from . import base as B
from . import people as P

SOURCE = "x2shop"
# 有人直接操控机器人时的输入源（官方预置）。停手后 MC 仍保留最后一个名字，所以还要看是否真的在动。
REMOTE = ("rc", "vr", "app", "link", "joy", "tele", "web")
SRV = "/aimdk_5Fmsgs/srv/"
# robot_sig → (级别, 说明)。级别：stop 停机 / nowalk 不能走 / hot 过温先歇 / warn 只提醒
SIG = {
    17: ("stop", "急停已按下"), 19: ("stop", "急停已按下"), 18: ("stop", "急停正在恢复"), 26: ("stop", "急停正在恢复"),
    42: ("stop", "运控进入阻尼保护，需要重启机器人"), 52: ("stop", "摔倒保护"),
    90: ("nowalk", "手臂已断电保护，需要重启机器人"), 154: ("nowalk", "系统故障，导航已停用"),
    131: ("hot", "腿部关节过热"), 132: ("hot", "腰部关节过热"), 136: ("hot", "电池过热"),
    161: ("warn", "电量显示异常，请检查电池连接线"), 193: ("warn", "动作文件异常"), 209: ("warn", "摄像头被遮挡"), 210: ("warn", "内置麦克风故障"),
}
RANK = {"ok": 0, "warn": 1, "hot": 2, "nowalk": 3, "stop": 4}
GESTURE = {
    # 名称: (动作, 区域)。取自官方预设动作表
    "wave": (1002, 2), "shake": (1003, 2), "raise": (1001, 2), "clap": (3017, 11), "salute": (1013, 2), "heart": (1007, 3),
    "cheer": (3011, 11), "bye": (3031, 11), "show": (1010, 2), "point_right": (1010, 2), "point_left": (1010, 1), "bow": (3001, 11),
}
FACE = {"blink": (1, 2), "smile": (30, 2), "happy": (90, 2), "sorry": (120, 1), "serious": (160, 1), "error": (70, 2), "sleep": (80, 2), "think": (170, 1)}
LIGHT = {
    # 名称: (模式, 红, 绿, 蓝)
    "breathe": (1, 255, 170, 90), "listen": (0, 80, 200, 255), "move": (3, 60, 220, 120), "manual": (0, 255, 255, 255),
    "alarm": (2, 255, 30, 30), "low": (1, 255, 90, 0), "off": (0, 10, 10, 10),
}


def _yaw(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


def read_grid(map_id, base=None):
    """读 grid_map_info.txt：每米像素数、建图原点像素、图像长宽。读不到返回 None。"""
    base = Path(base or os.environ.get("X2_MAPS", "/agibot/data/var/MapManagerModule"))
    try:
        rows = [[float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", line)] for line in (base / str(map_id) / "grid_map_info.txt").read_text().splitlines() if line.strip()]
        return {"res": rows[0][-1], "u0": rows[1][-2], "v0": rows[1][-1], "from": "file"}
    except (OSError, IndexError, ValueError):
        return None


def guess_grid(info):
    """没有权限读地图文件时，用服务返回的栅格原点推算，现场要核对。"""
    res = round(1 / info.resolution, 3) if 0 < info.resolution < 1 else float(info.resolution or 20)
    ox, oy = info.origin.position.x, info.origin.position.y
    return {"res": res, "u0": -ox * res, "v0": oy * res if oy > 0 else info.height + oy * res, "from": "guess"}


def read_png(res):
    """地图图片。读不到图片文件时，用服务返回的栅格现画一张（栅格第一行在图的最下面）。"""
    try:
        got = Path(res.map_path).read_bytes()
        if got[:8] == b"\x89PNG\r\n\x1a\n":
            return got
    except OSError:
        pass
    w, h = int(res.map_info.width), int(res.map_info.height)
    if len(res.data) != w * h or not w:
        return b""
    shade = bytes(0 if v >= 50 else 254 if v == 0 else 205 for v in range(-128, 128))
    cells = bytes(shade[int(v) + 128] for v in res.data)
    return gray_png(w, h, [cells[y * w : (y + 1) * w] for y in range(h - 1, -1, -1)])


def gray_png(w, h, rows):
    import struct
    import zlib

    def part(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + part(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows), 6)) + part(b"IEND", b"")


def fill_nav(m, stamp, seq, action, task, map_id):
    """填一条 PNC 请求。避障永远开启（pnc_mode=0）。"""
    m.header.stamp = m.header.meas_stamp = m.target_pose.header.stamp = stamp
    m.header.frame_id = m.target_pose.header.frame_id = "map"
    m.header.sequence = seq
    m.task_type, m.task_request, m.pnc_mode = 2, int(action), 0
    m.task_id, m.map_id = int(task["task"]), int(map_id or 0)
    m.target_pose.pose.position.x, m.target_pose.pose.position.y = float(task["x"]), float(task["y"])
    m.target_pose.pose.orientation.z, m.target_pose.pose.orientation.w = math.sin(task["yaw"] / 2), math.cos(task["yaw"] / 2)
    m.target_pose_radius = max(0.25, float(task["radius"]))
    m.max_forward_speed = float(min(task["speed"], 0.6))
    line = task.get("line") if action == B.START else None
    if line:
        from geometry_msgs.msg import Pose2D

        for i, (x, y) in enumerate(line):
            a, b = (line[i], line[i + 1]) if i + 1 < len(line) else (line[i - 1], line[i])
            m.reference_line.append(Pose2D(x=float(x), y=float(y), theta=math.atan2(b[1] - a[1], b[0] - a[0])))
    return m


class Caller:
    """后台服务调用。跨板服务偶尔丢应答，所以短超时、多次重试。"""

    def __init__(self, node, log):
        self.node, self.log = node, log
        self.clients: dict = {}
        self.jobs: queue.Queue = queue.Queue()
        self.latest: dict = {}
        self.stats: dict = {}
        self.alive = True
        for n in range(2):
            threading.Thread(target=self._work, name=f"srv{n}", daemon=True).start()

    def client(self, kind, name):
        if name not in self.clients:
            self.clients[name] = self.node.create_client(kind, name)
        return self.clients[name]

    def submit(self, key, kind, name, build, done=None, timeout=0.6, tries=6):
        """同一个 key 只保留最后一次请求，例如表情连换三次只执行最新的。"""
        token = object()
        self.latest[key] = token
        self.jobs.put((key, token, kind, name, build, done, timeout, tries))

    def _work(self):
        while self.alive:
            try:
                key, token, *job = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            if self.latest.get(key) is not token:
                continue
            try:
                self.call(*job)
            except Exception as e:  # 单个服务异常不能拖垮适配层
                self.log("service_error", name=job[1], why=str(e)[:200])

    def call(self, kind, name, build, done=None, timeout=0.6, tries=6):
        """同步调用，返回应答或 None。只能在后台线程用。"""
        c = self.client(kind, name)
        short, began, res = name.rsplit("/", 1)[-1], time.monotonic(), None
        if c.wait_for_service(timeout_sec=2.0):
            ready, sent = threading.Event(), []
            for _ in range(tries):  # 迟到的应答也算数，所以前几次的请求一直等着
                f = c.call_async(build(kind.Request()))
                f.add_done_callback(lambda _: ready.set())
                sent.append(f)
                if ready.wait(timeout):
                    break
            for f in sent:
                if f.done() and f.exception() is None and res is None:
                    res = f.result()
                elif not f.done():
                    c.remove_pending_request(f)
        ok = self.stats.setdefault(short, [0, 0, 0.0])
        ok[0] += res is not None
        ok[1] += 1
        ok[2] = max(ok[2], time.monotonic() - began)
        if res is None:
            self.log("service_timeout", name=short, seconds=round(time.monotonic() - began, 1))
        if done:
            done(res)
        return res


class RosRobot(B.Robot):
    def __init__(self, site, clock=time.monotonic, node=None):
        super().__init__(site)
        import rclpy
        from aimdk_msgs import msg, srv
        from geometry_msgs.msg import Pose
        from nav_msgs.msg import Odometry
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
        from std_msgs.msg import String

        self.rclpy, self.msg, self.srv, self.Pose, self.String = rclpy, msg, srv, Pose, String
        self.clock = clock
        self.cfg = site.get("robot", {})
        self.lock = threading.Lock()
        self.events: deque = deque(maxlen=500)
        self.raw: dict = {}  # 名称 → (类型, 原始字节, 时间)
        self.used: dict = {}
        self.node = node or rclpy.create_node("x2shop_core")
        be, rel, tl, vol = ReliabilityPolicy.BEST_EFFORT, ReliabilityPolicy.RELIABLE, DurabilityPolicy.TRANSIENT_LOCAL, DurabilityPolicy.VOLATILE

        def qos(r, d, depth=5):
            return QoSProfile(reliability=r, durability=d, depth=depth)

        # 每条导航反馈都不能漏，单独排队；其余高频话题只留最新一帧原始数据
        # 订阅端用 BEST_EFFORT+VOLATILE 可兼容两种发布端；一次性状态需要 TRANSIENT_LOCAL 才拿得到历史值
        self.node.create_subscription(msg.PncTaskResponse, "/aima/pnc/pnc_task_response", self._on_nav, qos(be, vol, 20))
        self._keep("task", msg.TaskMasterState, "/task_master/state", qos(be, tl, 1))
        self._keep("odom", Odometry, "/slam/lidar_odom", qos(be, vol, 1))
        self._keep("pmu", msg.PmuState, "/aima/hal/pmu/state", qos(be, tl, 1))
        self._keep("mc", msg.McCommonState, "/aima/mc/common/state", qos(be, vol, 1))
        self.node.create_subscription(msg.PostProcSigArray, "/aima/hds/post_proc/signal", self._on_sig, qos(be, vol, 10))
        self._keep("touch", msg.TouchState, "/aima/hal/sensor/touch_head", qos(be, vol, 1))
        self._keep("sys", msg.SmSystemState, "/aima/sm/system_state", qos(be, tl, 1))
        try:
            from visualization_msgs.msg import MarkerArray

            self._keep("moving", MarkerArray, "/perception/debug/obstacle_polygon", qos(be, vol, 1))
        except ImportError:
            pass
        try:
            from sensor_msgs.msg import PointCloud2

            self._keep("cloud", PointCloud2, "/perception/debug/obstacle_semantic", qos(be, vol, 1))
        except ImportError:
            pass
        self.nav_pub = self.node.create_publisher(msg.PncTaskRequest, "/aima/te/pnc_task_request", qos(be, vol, 10))
        # 深度只留 1：定位模块重启时会重放历史指令，不能让它收到旧的“开始建图”
        self.slam_pub = self.node.create_publisher(String, "/integrated_command", qos(rel, tl, 1))
        self.pose_pub = self.node.create_publisher(Pose, "/relocalization_pose", qos(be, vol, 10))
        self.calls = Caller(self.node, self._log)
        self.tracker = P.Tracker()
        self.sigs: dict = {}  # robot_sig → 最近一次收到的时间
        self.track_xy: deque = deque(maxlen=40)
        self.source_name, self.source_t = "", -1e9
        self.touch_t = 0.0
        self.touching = False
        self.registered, self.reg_t = False, -1e9
        self.seq = 0
        self.vol = None
        self.face_now = self.light_now = None
        self.light_t = -1e9
        self.locating = 0.0
        self.asked_t, self.asked_n = -1e9, 0
        from rclpy.executors import SingleThreadedExecutor

        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        self.running = True
        threading.Thread(target=self._spin, name="ros", daemon=True).start()

    # ---------------- 收 ----------------
    def _spin(self):
        while self.running and self.rclpy.ok():
            try:
                self.executor.spin_once(timeout_sec=0.1)
            except Exception as e:
                self._log("ros_error", why=str(e)[:200])
                time.sleep(0.05)

    def _keep(self, name, kind, topic, qos):
        def on(raw):
            self.raw[name] = (kind, raw, self.clock())

        self.node.create_subscription(kind, topic, on, qos, raw=True)

    def _fresh(self, name, every=0.0):
        """取没处理过的最新一帧；every 限制解码频率。"""
        got = self.raw.get(name)
        if not got or self.used.get(name, -1e9) >= got[2] or self.clock() - self.used.get(name, -1e9) < every:
            return None, None
        self.used[name] = got[2]
        from rclpy.serialization import deserialize_message

        return deserialize_message(got[1], got[0]), got[2]

    def _log(self, kind, **data):
        self.events.append({"type": "log", "kind": kind, "data": data})

    def _on_nav(self, m):
        self.state.seen["nav"] = self.clock()
        self.events.append({"type": "nav", "task": int(m.task_id), "status": int(m.task_status)})

    def _on_sig(self, m):
        now = self.clock()
        self.state.seen["sig"] = now
        for s in m.post_proc_sig:
            v = int(s.sig_set.robot_sig)
            if v == 255:
                self.sigs.clear()
            elif v in SIG:
                self.sigs[v] = now
            elif v:
                self.sigs[v] = now

    def poll(self):
        s, now = self.state, self.clock()
        self._read_task(s)
        self._read_pose(s, now)
        self._read_mc(s, now)
        self._keep_source(s, now)
        self._read_power(s)
        self._read_health(s, now)
        self._read_people(s, now)
        self._read_touch(now)
        self._read_system(s, now)
        self._keep_light(now)
        out = []
        while self.events:
            out.append(self.events.popleft())
        return out

    def _read_task(self, s):
        m, t = self._fresh("task")
        if not m:
            return
        s.seen["task"] = t
        s.task_state = int(m.main_state)
        s.map_id, s.map_name = str(m.loc_map_id or ""), m.loc_map_name  # 没定位时编号是 0，当作没有，停车请求才会带上本店地图编号
        want = str(self.site.get("map", {}).get("id", "") or "")
        right = not want or s.map_id == want
        if int(m.slam_state) == 3 and not right and self.state.slam != -1:
            self._log("wrong_map", now=s.map_id, want=want)
        s.slam = 3 if int(m.slam_state) == 3 and right else -1 if int(m.slam_state) == 3 else int(m.slam_state)

    def _read_pose(self, s, now):
        m, t = self._fresh("odom")
        if m:
            p = m.pose.pose
            s.pose = B.Pose(p.position.x, p.position.y, _yaw(p.orientation), t)
            s.seen["odom"] = t
            self.track_xy.append((t, p.position.x, p.position.y))
        # 用一段时间的位移算速度：站立时身体微晃不算走
        old = next((q for q in self.track_xy if now - q[0] <= 1.0), None)
        if s.pose and old and self.track_xy[-1][0] - old[0] > 0.3:
            _, x, y = self.track_xy[-1]
            d = math.hypot(x - old[1], y - old[2])
            s.speed = 0.0 if d < 0.05 else d / (self.track_xy[-1][0] - old[0])
        elif not s.pose or now - s.pose.t > 2:
            s.speed = 0.0

    def _read_mc(self, s, now):
        m, t = self._fresh("mc", 0.08)
        if m:
            s.seen["mc"] = t
            s.mode, s.body = m.action_info.action_desc, int(m.body_status.value)
            name = m.input_source.name or ""
            if name != self.source_name:
                self.source_name, self.source_t = name, now
        elif now - s.seen.get("mc", now) > 3:
            s.mode, s.body = "", 0
        remote = self.source_name.startswith(REMOTE)
        busy = s.mode not in ("STAND_DEFAULT", "") or s.speed > 0.08 or now - self.source_t < 3
        s.source = self.source_name if remote and busy else ("pnc" if self.source_name == "pnc" else "")

    def _read_power(self, s):
        m, t = self._fresh("pmu")
        if m:
            s.seen["pmu"] = t
            s.battery = int(m.battery_remaining_capacity_percentage)
            s.charging = m.battery_current > 0.3

    def _read_health(self, s, now):
        for v in [v for v, t in self.sigs.items() if now - t > 3]:
            del self.sigs[v]  # 告警存活时约 20Hz 持续下发，3 秒没有就是已解除
        live = [(SIG.get(v, ("warn", f"未知信号 {v}")), v) for v in self.sigs]
        if live:
            (level, text), _ = max(live, key=lambda x: RANK[x[0][0]])
            s.health = B.Health(level, text, tuple(sorted(str(v) for _, v in live)))
        elif "mc" in s.seen and now - s.seen["mc"] > 3:
            s.health = B.Health("stop", "收不到运控状态", ("mc",))
        else:
            s.health = B.Health()

    def _read_people(self, s, now):
        if not s.pose:
            pose = B.Pose(0.0, 0.0, 0.0, now)  # 没定位时用机器人自身坐标，仍可原地迎宾
        else:
            pose = s.pose
        marks, t1 = self._fresh("moving", 0.15)
        if marks:
            self.moving = P.moving_obstacles(marks) if s.pose else []
            s.seen["moving"] = t1
        cloud, t2 = self._fresh("cloud", 0.2)
        if cloud:
            s.seen["cloud"] = t2
            humans = P.to_map(P.clusters(P.pedestrian_points(cloud)), pose)
            self.tracker.update(P.fuse(humans, getattr(self, "moving", [])), now)
            s.people_t = now
        elif marks and now - s.seen.get("cloud", -1e9) > 2:
            self.tracker.update(self.moving, now)  # 没有语义点云时退回动态障碍物
            s.people_t = now
        if now - s.people_t < 0.5:
            s.people = self.tracker.people(pose, now)

    def _read_touch(self, now):
        m, _ = self._fresh("touch", 0.1)
        if not m:
            return
        on = int(m.event_type) >= 2
        if on and not self.touching and now - self.touch_t > 1.5:
            self.touch_t = now
            self.events.append({"type": "touch"})
        self.touching = on

    def _read_system(self, s, now):
        """自带语音助手会和我们抢话。官方做法是切到“交互开发模式（ROS）”，只停它一个；重启机器人后要再切一次。"""
        m, t = self._fresh("sys", 0.5)
        if not m:
            return
        s.seen["sys"] = t
        if m.cur_state != s.system:
            self._log("system_mode", was=s.system, now=m.cur_state)
            s.system = m.cur_state
        idle = m.cur_state in ("Ready", "Business") and int(m.cur_status.value) == 1
        if idle and self.cfg.get("take_voice", True) and self.asked_n < 6 and now - self.asked_t > 25:
            self.asked_t, self.asked_n = now, self.asked_n + 1
            self.system("Develop_Audio_ROS")
        elif m.cur_state == "Develop_Audio_ROS":
            self.asked_n = 0

    def system(self, state):
        """切换系统模式。只用官方文档写明的两个：Develop_Audio_ROS（停自带语音助手）和 Ready（恢复原样）。"""
        def build(r):
            r.header.header.stamp = self._stamp()
            r.state = state
            return r

        def done(res):
            self._log("system_ask", state=state, ok=res is not None and res.header.status.value == 1, text="" if res is None else res.header.message)

        self.calls.submit("system", self.srv.MigrateSystemState, SRV + "MigrateSystemState", build, done, timeout=5.0, tries=2)

    # ---------------- 发 ----------------
    def _stamp(self):
        return self.node.get_clock().now().to_msg()

    def nav(self, action, task):
        self.seq += 1
        map_id = self.state.map_id or self.site.get("map", {}).get("id")
        self.nav_pub.publish(fill_nav(self.msg.PncTaskRequest(), self._stamp(), self.seq, action, task, map_id))

    def _keep_source(self, s, now):
        """开机时运控可能还没起来，运控重启后注册也会失效：没注册上就每隔几秒补一次。"""
        if now - s.seen.get("mc", -1e9) > 3:
            self.registered = False
        elif not self.registered and now - self.reg_t > 6:
            self._register()

    def _register(self):
        """注册自己的输入源，只用于播放预设手臂动作。优先级低于遥控器和 App。"""
        self.reg_t = self.clock()
        kind = self.srv.SetMcInputSource

        def build(action):
            def make(r):
                r.request.header.stamp = self._stamp()
                r.action.value = action
                r.input_source.name, r.input_source.priority, r.input_source.timeout = SOURCE, 40, 1000
                return r

            return make

        def added(res):
            if res is not None and res.response.header.code == 0:
                self.registered = True
            elif res is not None:  # 已注册过会返回非 0，改为启用
                self.calls.submit("source", kind, SRV + "SetMcInputSource", build(2001), lambda r: setattr(self, "registered", r is not None and r.response.header.code == 0))

        self.calls.submit("source", kind, SRV + "SetMcInputSource", build(1001), added)

    def gesture(self, name):
        got = {**GESTURE, **{k: tuple(v) for k, v in self.cfg.get("gestures", {}).items()}}.get(name)
        if not got or self.state.health.level != "ok" or self.state.mode != "STAND_DEFAULT":
            return
        motion, area = got

        def build(r):
            r.header.stamp = self._stamp()
            if hasattr(r, "input_source"):  # 新版 SDK 才有这个字段
                r.input_source.name, r.input_source.priority, r.input_source.timeout = SOURCE, 40, 1000
            r.motion.value, r.area.value, r.interrupt = motion, area, False
            return r

        def done(res):
            ok = res is not None and (res.response.header.code == 0 or res.response.state.value == 400)
            self._log("gesture", name=name, ok=ok, code=None if res is None else int(res.response.header.code))
            if res is not None and not ok:
                self.registered = False  # 多半是运控重启过，不认识我们了

        self.calls.submit("gesture", self.srv.SetMcPresetMotion, SRV + "SetMcPresetMotion", build, done, timeout=0.5, tries=3)

    def face(self, name):
        got = FACE.get(name)
        if not got:
            return

        def build(r):
            r.header.header.stamp = self._stamp()
            r.emotion_id, r.mode, r.priority = got[0], got[1], int(self.cfg.get("face_priority", 8))
            return r

        self.calls.submit("face", self.srv.PlayEmoji, SRV + "PlayEmoji", build)

    def light(self, name):
        self.light_now, self.light_t = name, self.clock()
        mode, r_, g, b = LIGHT.get(name, LIGHT["breathe"])

        def build(r):
            r.request.header.stamp = self._stamp()
            r.trace_id, r.led_strip_mode, r.r, r.g, r.b = SOURCE, mode, r_, g, b
            r.priority, r.reset_priority = int(self.cfg.get("light_priority", 100)), False
            return r

        self.calls.submit("light", self.srv.SetPmuLed, SRV + "SetPmuLed", build, timeout=6.0, tries=2)

    def _keep_light(self, now):
        """系统可能改过灯带，每分钟补发一次当前状态。"""
        if self.light_now and now - self.light_t > 60:
            self.light(self.light_now)

    def tts(self, text):
        """机器人自带合成，本地语音不可用时的兜底。优先级 6，不压过系统安全告警。"""
        def build(r):
            r.header.header.stamp = self._stamp()
            r.tts_req.text, r.tts_req.domain, r.tts_req.trace_id = text, SOURCE, str(int(time.time() * 1000))
            r.tts_req.is_interrupted, r.tts_req.priority_weight, r.tts_req.priority_level.value = True, 0, 6
            return r

        self.calls.submit("tts", self.srv.PlayTts, SRV + "PlayTts", build, lambda r: None if r is not None and r.tts_resp.is_success else self._log("tts_failed", text=text[:40]), timeout=0.5, tries=4)

    def volume(self, value):
        def build(r):
            r.request.header.stamp = self._stamp()
            r.audio_volume = int(value)
            return r

        self.calls.submit("volume", self.srv.SetVolume, SRV + "SetVolume", build)

    def stand(self):
        """让机器人进入稳定站立。只由店员在现场确认安全后触发。"""
        def build(r):
            r.header.stamp = self._stamp()
            r.source, r.command.action_desc = SOURCE, "STAND_DEFAULT"
            return r

        self.calls.submit("stand", self.srv.SetMcAction, SRV + "SetMcAction", build, lambda r: self._log("stand", ok=r is not None and r.response.status.value == 1, text="" if r is None else r.response.message))

    def relocalize(self, pose=None):
        """发重定位指令，约 1 秒后给初始位姿。初始位姿要用像素坐标（官方约定），这里由米换算。"""
        g = self.site.get("map", {})
        if not g.get("id") or self.clock() - self.locating < 5:
            return
        self.locating = self.clock()
        x, y, yaw = pose or (0.0, 0.0, 0.0)
        u, v = g.get("u0", 0) + x * g.get("res", 20), g.get("v0", 0) - y * g.get("res", 20)
        yaw *= g.get("yaw_sign", 1)
        self.slam_pub.publish(self.String(data=f"start_relocalization:{g['id']}"))
        self._log("relocalize_sent", map=g["id"], u=round(u, 1), v=round(v, 1), yaw=round(yaw, 3))

        def later():
            time.sleep(1.0)
            p = self.Pose()
            p.position.x, p.position.y = float(u), float(v)
            p.orientation.z, p.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
            for _ in range(3):  # BEST_EFFORT，多发两次
                self.pose_pub.publish(p)
                time.sleep(0.15)

        threading.Thread(target=later, daemon=True).start()

    def mapping(self, on, name=""):
        self.slam_pub.publish(self.String(data="start_mapping" if on else f"stop_mapping:{name}"))

    def fetch_map(self, name):
        """取地图编号，并从机器人本地文件读像素原点（换算初始位姿要用）。"""
        def build(r):
            r.header.stamp = self._stamp()
            r.map_name = name
            return r

        def done(res):
            ev = {"type": "map", "name": name, "ok": False, "map": None}
            if res is not None and res.code == 0 and res.map_id:
                info = res.map_info
                grid = read_grid(res.map_id) or guess_grid(info)
                walls = sum(int(r.type) == 2 for r in res.regions)
                ev.update(ok=True, png=read_png(res), map={"id": str(res.map_id), "name": name, "w": int(info.width), "h": int(info.height), "walls": walls, **grid})
            self.events.append(ev)

        self.calls.submit("map", self.srv.GetStoredMapByName, SRV + "GetStoredMapByName", build, done, timeout=8.0, tries=2)

    def close(self):
        self.running = self.calls.alive = False
        time.sleep(0.2)
        try:
            self.executor.shutdown(timeout_sec=1)
            self.node.destroy_node()
        except Exception:
            pass
