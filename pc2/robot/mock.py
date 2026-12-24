"""模拟机器人节点：用真实 aimdk_msgs 暴露与 X2 同名的话题和服务。

供没有真机时做接口联测：真机适配层连上它，就像连上机器人。机体行为来自 sim.Body。
运行：python3 -m pc2.robot.mock [site.json]；向 /x2mock/control 发 JSON 可注入故障或移动顾客。
绝不能在真机上运行，启动时发现真机话题会直接退出。
"""

from __future__ import annotations

import json
import math
import random
import struct
import sys
import time
from pathlib import Path

from .sim import Body, Walker


class Wall:
    def __call__(self):
        return time.monotonic()

    def wall(self):
        return time.time()


class Mock:
    HZ = 20

    def __init__(self, site, node, seed=1):
        import rclpy
        from aimdk_msgs import msg, srv
        from geometry_msgs.msg import Pose
        from nav_msgs.msg import Odometry
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
        from sensor_msgs.msg import PointCloud2, PointField
        from std_msgs.msg import String
        from visualization_msgs.msg import Marker, MarkerArray

        self.M, self.S, self.node, self.rclpy = msg, srv, node, rclpy
        self.Marker, self.MarkerArray, self.PointCloud2, self.PointField, self.Odometry = Marker, MarkerArray, PointCloud2, PointField, Odometry
        home = next(p for p in site["points"].values() if p.get("kind") == "home")
        self.grid = {"res": 20.0, "u0": 60.0, "v0": 120.0, "w": 320, "h": 240, **{k: v for k, v in site.get("map", {}).items() if k in ("res", "u0", "v0", "w", "h")}}
        self.map_id = int(site.get("map", {}).get("id") or 7)
        self.maps, self.mapping, self.slam_log, self.last_guess = {site.get("map", {}).get("name", "demo_store"): (self.map_id, 0.0)}, False, [], None
        self.body = Body(Wall(), home["x"], home["y"], home["yaw"], rng=random.Random(seed))
        self.sources = {"rc", "vr", "app", "interaction", "pnc"}
        self.last_source, self.touch = "", False
        self.calls: list = []
        self.asked: dict = {}
        self.audio = {"bytes": 0, "last": 0.0}
        self.drop_service = 0  # 每应答 1 次之前先丢几次（模拟跨板丢应答）
        self.late_service = 0.0  # 应答迟到的秒数
        self.n = 0
        be, rel, tl, vol = ReliabilityPolicy.BEST_EFFORT, ReliabilityPolicy.RELIABLE, DurabilityPolicy.TRANSIENT_LOCAL, DurabilityPolicy.VOLATILE
        q = lambda r, d, n=5: QoSProfile(reliability=r, durability=d, depth=n)
        pub = node.create_publisher
        self.p_nav = pub(msg.PncTaskResponse, "/aima/pnc/pnc_task_response", q(be, tl, 10))
        self.p_task = pub(msg.TaskMasterState, "/task_master/state", q(be, tl, 1))
        self.p_odom = pub(Odometry, "/slam/lidar_odom", q(rel, tl, 5))
        self.p_pmu = pub(msg.PmuState, "/aima/hal/pmu/state", q(be, tl, 1))
        self.p_mc = pub(msg.McCommonState, "/aima/mc/common/state", q(be, tl, 1))
        self.p_sig = pub(msg.PostProcSigArray, "/aima/hds/post_proc/signal", q(be, tl, 1))
        self.p_touch = pub(msg.TouchState, "/aima/hal/sensor/touch_head", q(rel, tl, 1))
        self.p_sys = pub(msg.SmSystemState, "/aima/sm/system_state", q(be, tl, 1))
        self.system, self.system_to = "Business", None  # 当前系统模式；(目标模式, 完成时间)
        self.p_mark = pub(MarkerArray, "/perception/debug/obstacle_polygon", q(rel, vol, 10))
        self.p_cloud = pub(PointCloud2, "/perception/debug/obstacle_semantic", q(rel, vol, 10))
        self.p_state = pub(String, "/x2mock/state", 10)
        sub = node.create_subscription
        sub(msg.PncTaskRequest, "/aima/te/pnc_task_request", self.on_nav, q(be, vol, 20))
        sub(String, "/integrated_command", self.on_slam, q(rel, tl, 10))
        sub(Pose, "/relocalization_pose", self.on_pose, q(be, vol, 10))
        sub(String, "/x2mock/control", self.on_control, 10)
        sub(msg.AudioPlayback, "/aima/hal/audio/playback", self.on_audio, q(rel, vol, 50))
        from rclpy.callback_groups import ReentrantCallbackGroup

        many = ReentrantCallbackGroup()  # 一个应答慢不能挡住别的服务
        for name, fn in {
            "PlayEmoji": lambda r, a: setattr(a, "success", True), "SetPmuLed": lambda r, a: setattr(a, "status_code", 0), "SetVolume": lambda r, a: setattr(a, "audio_volume", r.audio_volume),
            "SetMcInputSource": self.on_source, "SetMcPresetMotion": self.on_motion, "SetMcAction": self.on_action, "PlayTts": self.on_tts,
            "GetStoredMapByName": self.on_map, "MigrateSystemState": self.on_system, "RequestAudioFocus": self.on_focus, "AbandonAudioFocus": lambda r, a: None,
        }.items():
            node.create_service(getattr(srv, name), "/aimdk_5Fmsgs/srv/" + name, self._wrap(name, fn), callback_group=many)
        node.create_timer(1 / self.HZ, self.step)
        self.t = time.monotonic()
        self.room = None
        self.p_focus = pub(msg.FocusResponse, "/aima/hal/audio/focus_response", q(rel, tl, 5))
        self.p_play = pub(msg.PlayStateChange, "/aima/hal/audio/play_state", q(be, tl, 5))
        self.p_mic = pub(msg.AudioCapture, "/aima/hal/audio/capture", q(rel, vol, 20))
        self.holder, self.alarm_until, self.bad = "", 0.0, 0

    def _wrap(self, name, fn):
        def serve(req, res):
            self.calls.append(name)
            self.asked[name] = self.asked.get(name, 0) + 1
            if self.asked[name] % (self.drop_service + 1):
                time.sleep(4.0)  # 晚到这么久，对请求方就等于丢了
            time.sleep(self.late_service)
            fn(req, res)
            return res

        return serve

    # ---- 请求 ----
    def on_nav(self, m):
        yaw = 2 * math.atan2(m.target_pose.pose.orientation.z, m.target_pose.pose.orientation.w)
        if m.pnc_mode != 0 or m.task_type != 2 or int(m.map_id) != self.map_id or m.target_pose.header.frame_id != "map":
            self.bad += 1
            self.node.get_logger().error("导航请求字段不对，忽略")
            return
        line = [(p.x, p.y) for p in m.reference_line]
        self.last_source = "pnc"
        self.body.request(int(m.task_request), {"task": int(m.task_id), "x": m.target_pose.pose.position.x, "y": m.target_pose.pose.position.y, "yaw": yaw, "radius": m.target_pose_radius, "speed": m.max_forward_speed, "line": line}, lossy=True)

    def on_slam(self, m):
        self.slam_log.append(m.data)
        if m.data == f"start_relocalization:{self.map_id}":
            self.locating = time.monotonic()
            self.body.slam = 1
        elif m.data == "start_mapping":
            self.mapping, self.body.slam = True, 2
        elif m.data.startswith("stop_mapping:") and self.mapping:
            self.mapping, self.body.slam = False, 0
            self.map_id += 1
            self.maps[m.data.split(":", 1)[1]] = (self.map_id, time.monotonic() + 1.5)  # 保存要一点时间

    def on_pose(self, m):
        """像素坐标要换算得对，离真实位置 2 米以内才能定位上。"""
        g, b = self.grid, self.body
        off = math.hypot((m.position.x - g["u0"]) / g["res"] - b.x, -(m.position.y - g["v0"]) / g["res"] - b.y)
        self.last_guess = round(off, 2)
        if b.slam == 1 and not b.faults.lost and off < 2.0:
            b.slam = 3

    def on_map(self, r, a):
        mid, ready = self.maps.get(r.map_name, (0, 0))
        a.code = 0 if mid and time.monotonic() > ready else 1
        if a.code == 0:
            g = self.grid
            a.map_id, a.map_path = mid, ""
            a.map_info.resolution, a.map_info.width, a.map_info.height = 1 / g["res"], int(g["w"]), int(g["h"])
            a.map_info.origin.position.x, a.map_info.origin.position.y = -g["u0"] / g["res"], -(g["h"] - g["v0"]) / g["res"]
            w, h = int(g["w"]), int(g["h"])
            a.data = [100 if x in (0, w - 1) or y in (0, h - 1) else 0 for y in range(h) for x in range(w)]

    def on_system(self, r, a):
        """异步切换：先答应，过一会儿才完成。"""
        a.header.status.value = 1
        self.system_to = (r.state, time.monotonic() + 1.5)

    def on_source(self, r, a):
        name, act = r.input_source.name, r.action.value
        ok = (act == 1001 and name not in self.sources) or (act == 2001 and name in self.sources)
        self.sources.add(name)
        a.response.header.code = 0 if ok else 1

    def on_motion(self, r, a):
        ok = r.input_source.name in self.sources if hasattr(r, "input_source") else True
        a.response.header.code = 0 if ok and self.body.mode == "STAND_DEFAULT" else 1
        self.calls.append(f"motion:{r.motion.value}:{r.area.value}")

    def on_action(self, r, a):
        self.body.mode = r.command.action_desc
        a.response.status.value = 1

    def on_tts(self, r, a):
        a.tts_resp.is_success = True
        self.calls.append("tts:" + r.tts_req.text)

    def on_focus(self, r, a):
        a.reponse.status.value = 1
        a.focus_response.pkg_name = r.focus_requester.pkg_name
        a.focus_response.focus_gain = time.monotonic() > self.alarm_until
        if a.focus_response.focus_gain:
            self.holder = r.focus_requester.pkg_name

    def on_audio(self, m):
        self.audio["bytes"] += len(m.data.data)
        self.audio["last"] = time.monotonic()
        if self.room and time.monotonic() > self.alarm_until:
            self.room.speaker(m)

    def on_control(self, m):
        c = json.loads(m.data)
        b = self.body
        for k, v in c.get("faults", {}).items():
            setattr(b.faults, k, v)
        for k in ("battery", "charging", "mode", "slam"):
            if k in c:
                setattr(b, k, c[k])
        if "pose" in c:
            b.x, b.y, b.yaw = c["pose"]
        if "touch" in c:
            self.touch = time.monotonic() + 0.4
        if c.get("forget_source"):
            self.sources.clear()  # 运控重启过，之前的注册都没了
        if "drop_service" in c:
            self.drop_service, self.asked = c["drop_service"], {}
        self.late_service = c.get("late_service", self.late_service)
        if "room" in c:
            self.room = Room(self, **c["room"])
        if "say_wav" in c:
            self.room.person(c["say_wav"], c.get("db", -26))
        if "alarm" in c:  # 系统播安全告警，抢走音频焦点
            self.alarm_until = time.monotonic() + c["alarm"]
            f = self.M.FocusResponse()
            f.pkg_name, f.focus_gain = self.holder, False
            self.p_focus.publish(f)
            if self.room:
                self.room.flush()
        if c.get("walk_in"):
            f = lambda d: (b.x + d * math.cos(b.yaw), b.y + d * math.sin(b.yaw))
            b.people.append(Walker(*f(3.0), "walk", to=f(1.2)))
        if "people" in c:  # follow / leave / none
            if c["people"] == "none":
                b.people.clear()
            for p in b.people:
                p.mode = c["people"]
        if "person" in c:
            b.people.append(Walker(*c["person"], "stand"))

    # ---- 发布 ----
    def step(self):
        b, M, now = self.body, self.M, time.monotonic()
        dt, self.t, self.n = min(0.2, now - self.t), now, self.n + 1
        b.step(dt)
        stamp = self.node.get_clock().now().to_msg()
        for task, status in b.outbox:
            m = M.PncTaskResponse()
            m.header.stamp, m.task_type, m.task_id, m.map_id, m.task_status = stamp, 2, task, self.map_id, status
            self.p_nav.publish(m)
        b.outbox.clear()
        m = M.McCommonState()
        m.header.stamp = stamp
        m.action_info.action_desc = "DAMPING_DEFAULT" if b.faults.estop or b.faults.fallen else "LOCOMOTION_DEFAULT" if b.speed > 0 or b.faults.remote else b.mode
        m.action_info.status.value = 100
        self.last_source = b.faults.remote or self.last_source  # 与真机一致：停手后名字不清空
        m.input_source.name = self.last_source
        m.body_status.value = 6 if b.faults.fallen else 1
        self.p_mc.publish(m)
        sig = 52 if b.faults.fallen else 17 if b.faults.estop else 131 if b.faults.hot else 0
        if sig or getattr(self, "_sig", 0):
            a = M.PostProcSigArray()
            x = M.PostProcSig()
            x.sig_set.robot_sig = sig or 255
            a.post_proc_sig.append(x)
            self.p_sig.publish(a)
        self._sig = sig
        t = M.TouchState()
        t.event_type = 2 if self.touch and now < self.touch else 1
        self.p_touch.publish(t)
        if self.n % 2 == 0:
            if b.slam == 3:
                o = self.Odometry()
                o.header.stamp, o.header.frame_id, o.child_frame_id = stamp, "map", "torso_link"
                j = lambda: random.gauss(0, 0.004)
                o.pose.pose.position.x, o.pose.pose.position.y = b.x + j(), b.y + j()
                o.pose.pose.orientation.z, o.pose.pose.orientation.w = math.sin(b.yaw / 2), math.cos(b.yaw / 2)
                self.p_odom.publish(o)
            self._perceive(stamp)
        if self.n % self.HZ == 0:
            s = M.TaskMasterState()
            s.main_state, s.slam_state, s.loc_map_id, s.loc_map_name = 5 if b.busy else 0, b.slam, self.map_id if b.slam == 3 else 0, next((n for n, v in self.maps.items() if v[0] == self.map_id), "") if b.slam == 3 else ""
            self.p_task.publish(s)
            p = M.PmuState()
            p.battery_remaining_capacity_percentage, p.battery_current = int(b.battery), 2.0 if b.charging else -4.0
            self.p_pmu.publish(p)
            if self.system_to and now > self.system_to[1]:
                self.system, self.system_to = self.system_to[0].replace("Ready", "Business"), None
            y = M.SmSystemState()
            y.cur_state, y.cur_status.value = self.system, 2 if self.system_to else 1
            self.p_sys.publish(y)
            from std_msgs.msg import String

            self.p_state.publish(String(data=json.dumps({"x": round(b.x, 2), "y": round(b.y, 2), "status": b.status, "walked": round(b.walked, 2), "audio": self.audio["bytes"], "calls": self.calls[-12:], "log": b.log[-6:], "bad": self.bad}, ensure_ascii=False)))

    def _perceive(self, stamp):
        b = self.body
        arr = self.MarkerArray()
        for ns in ("cylinder", "arrow", "text", "polygon"):
            d = self.Marker()
            d.header.frame_id, d.ns, d.action = "map", ns, 3
            arr.markers.append(d)
        pts = bytearray()
        c, s = math.cos(b.yaw), math.sin(b.yaw)
        for i, p in enumerate(b.people):
            dx, dy = p.x - b.x, p.y - b.y
            fx, fy = dx * c + dy * s, -dx * s + dy * c
            if fx <= 0.2 or math.hypot(fx, fy) > 5:
                continue
            m = self.Marker()
            m.header.frame_id, m.ns, m.id, m.type, m.action = "map", "cylinder", i, 3, 0
            m.pose.position.x, m.pose.position.y = p.x, p.y
            a = self.Marker()
            a.header.frame_id, a.ns, a.id, a.type, a.action = "map", "arrow", i, 0, 0
            yaw = math.atan2(p.vy, p.vx)
            a.pose.orientation.z, a.pose.orientation.w, a.scale.x = math.sin(yaw / 2), math.cos(yaw / 2), math.hypot(p.vx, p.vy)
            arr.markers += [m, a]
            for _ in range(40):
                pts += struct.pack("<fffI", fx + random.gauss(0, 0.08), fy + random.gauss(0, 0.08), random.uniform(0, 1.7), 0x30AC77)
        for _ in range(60):  # 地面点
            pts += struct.pack("<fffI", random.uniform(0.5, 4), random.uniform(-2, 2), 0.0, 0x20B1ED)
        self.p_mark.publish(arr)
        cloud = self.PointCloud2()
        cloud.header.stamp, cloud.header.frame_id = stamp, "gravity_aligned_base_link"
        cloud.fields = [self.PointField(name=n, offset=o, datatype=7, count=1) for n, o in (("x", 0), ("y", 4), ("z", 8), ("rgb", 12))]
        cloud.point_step, cloud.height, cloud.width = 16, 1, len(pts) // 16
        cloud.row_step, cloud.data, cloud.is_dense = len(pts), bytes(pts), True
        self.p_cloud.publish(cloud)


class Room:
    """喇叭、麦克风和房间：播放的声音带混响回到 4 路麦，加上顾客说话和店内噪声。"""

    def __init__(self, mock, noise=None, noise_db=-46, echo_db=-14, seed=2):
        import threading

        import numpy as np

        self.np, self.mock, self.rng = np, mock, np.random.default_rng(seed)
        self.N, self.taps = 480, 2400
        self.out = np.zeros(0, np.float32)
        self.wait = 0
        self.playing = False
        self.voices: list = []
        self.lock = threading.Lock()
        self.echo = np.stack([self._rir(18 + 3 * c, 0.5) for c in range(4)]) * 10 ** ((echo_db + 20) / 20)
        self.tail = np.zeros((4, self.taps + self.N))
        self.noise = self._load(noise) if noise else self.rng.standard_normal(16000 * 5).astype(np.float32)
        self.noise *= 10 ** (noise_db / 20) / (self.noise.std() + 1e-9)
        self.k = 0
        threading.Thread(target=self._run, daemon=True).start()

    def _load(self, path):
        from ..speech.synth import read_wav

        return read_wav(path).astype(self.np.float32) / 32768

    def _rir(self, delay, rev):
        np = self.np
        h, t = np.zeros(self.taps), np.arange(self.taps - delay) / 16000
        h[delay] = 1
        h[delay:] += rev * self.rng.standard_normal(self.taps - delay) * np.exp(-6.9 * t / 0.35) * 0.12
        return h

    def speaker(self, m):
        x = self.np.frombuffer(bytes(m.data.data), "<i2").astype(self.np.float32) / 32768
        with self.lock:
            if not len(self.out):
                self.wait = 4  # 缓冲 120 毫秒才出声
            self.out = self.np.concatenate([self.out, x])

    def flush(self):
        with self.lock:
            self.out = self.out[:0]

    def person(self, path, db):
        np, x = self.np, self._load(path)
        x *= 10 ** (db / 20) / (np.sqrt(np.mean(x[np.abs(x) > 0.05 * np.abs(x).max()] ** 2)) + 1e-9)
        d = self.rng.integers(0, 9, 4)
        sound = np.stack([np.convolve(x, self._rir(60 + int(k), 0.3)) for k in d])  # 先算完再入列，混响要算几十毫秒
        with self.lock:
            self.voices.append([0, sound])

    def _run(self):
        np, N, M = self.np, self.N, self.mock.M
        due = time.monotonic()
        while self.mock.rclpy.ok():
            due += N / 16000
            time.sleep(max(0.0, due - time.monotonic()))
            spk = np.zeros(N, np.float32)
            with self.lock:
                if self.wait:
                    self.wait -= 1
                elif len(self.out):
                    x, self.out = self.out[:N], self.out[N:]
                    spk[: len(x)] = x
            loud = bool(np.abs(spk).max() > 0) or bool(len(self.out))
            if loud != self.playing:
                self.playing = loud
                s = M.PlayStateChange()
                s.pkg_name, s.state.value = self.mock.holder, 1 if loud else 2
                self.mock.p_play.publish(s)
            y = np.tanh(spk * 2) / 2
            for c in range(4):
                e = np.convolve(y, self.echo[c])
                self.tail[c, : len(e)] += e
            mic = self.tail[:, :N].copy()
            self.tail = np.roll(self.tail, -N, 1)
            self.tail[:, -N:] = 0
            with self.lock:
                for v in self.voices:
                    x = v[1][:, v[0] : v[0] + N]
                    mic[:, : x.shape[1]] += x
                    v[0] += N
                self.voices = [v for v in self.voices if v[0] < v[1].shape[1]]
            self.k += 1
            for c in range(4):
                j = (self.k * N + 1777 * c) % (len(self.noise) - N)
                mic[c] += self.noise[j : j + N]
            frame = np.concatenate([mic, spk[None] * 0.6, spk[None] * 0.6])
            m = M.AudioCapture()
            m.stamps = self.mock.node.get_clock().now().to_msg()
            m.mic_channels, m.ref_channels = 4, 2
            m.info.channels, m.info.sample_rate = 6, 16000
            m.data.data = (np.clip(frame, -1, 1) * 32767).astype("<i2").T.tobytes()
            self.mock.p_mic.publish(m)


def main(argv=None):
    import rclpy
    import rclpy.executors

    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else Path(__file__).resolve().parents[1] / "demo/site.json"
    rclpy.init()
    node = rclpy.create_node("x2mock")
    time.sleep(1.0)
    if node.count_publishers("/slam/lidar_odom") or node.count_publishers("/aima/hal/pmu/state"):
        raise SystemExit("网络里已有真机话题，模拟节点不能启动")
    Mock(json.loads(path.read_text(encoding="utf8")), node)
    pool = rclpy.executors.MultiThreadedExecutor(num_threads=10)
    pool.add_node(node)
    try:
        pool.spin()
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass


if __name__ == "__main__":
    main()
