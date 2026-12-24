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

from . import base as B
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
        self.map_id = int(site.get("map", {}).get("id") or 7)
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
            "RequestAudioFocus": self.on_focus, "AbandonAudioFocus": lambda r, a: None,
        }.items():
            node.create_service(getattr(srv, name), "/aimdk_5Fmsgs/srv/" + name, self._wrap(name, fn), callback_group=many)
        node.create_timer(1 / self.HZ, self.step)
        self.t = time.monotonic()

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
            self.node.get_logger().error("导航请求字段不对，忽略")
            return
        line = [(p.x, p.y) for p in m.reference_line]
        self.last_source = "pnc"
        self.body.request(int(m.task_request), {"task": int(m.task_id), "x": m.target_pose.pose.position.x, "y": m.target_pose.pose.position.y, "yaw": yaw, "radius": m.target_pose_radius, "speed": m.max_forward_speed, "line": line}, lossy=True)

    def on_slam(self, m):
        if m.data == f"start_relocalization:{self.map_id}":
            self.locating = time.monotonic()
            self.body.slam = 1

    def on_pose(self, _):
        if self.body.slam == 1 and not self.body.faults.lost:
            self.body.slam = 3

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
        for f in ("reponse", "response"):
            if hasattr(a, f) and hasattr(getattr(a, f), "header"):
                getattr(a, f).header.code = 0
        if hasattr(a, "focus_response"):
            a.focus_response.focus_gain = True

    def on_audio(self, m):
        self.audio["bytes"] += len(m.data.data)
        self.audio["last"] = time.monotonic()

    def on_control(self, m):
        c = json.loads(m.data)
        b = self.body
        for k, v in c.get("faults", {}).items():
            setattr(b.faults, k, v)
        for k in ("battery", "charging", "mode", "slam"):
            if k in c:
                setattr(b, k, c[k])
        if "touch" in c:
            self.touch = time.monotonic() + 0.4
        if "drop_service" in c:
            self.drop_service, self.asked = c["drop_service"], {}
        self.late_service = c.get("late_service", self.late_service)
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
            s.main_state, s.slam_state, s.loc_map_id, s.loc_map_name = 5 if b.busy else 0, b.slam, self.map_id if b.slam == 3 else 0, "mock"
            self.p_task.publish(s)
            p = M.PmuState()
            p.battery_remaining_capacity_percentage, p.battery_current = int(b.battery), 2.0 if b.charging else -4.0
            self.p_pmu.publish(p)
            from std_msgs.msg import String

            self.p_state.publish(String(data=json.dumps({"x": round(b.x, 2), "y": round(b.y, 2), "status": b.status, "walked": round(b.walked, 2), "audio": self.audio["bytes"], "calls": self.calls[-12:], "log": b.log[-6:]}, ensure_ascii=False)))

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
