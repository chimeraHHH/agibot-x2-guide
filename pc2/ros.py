"""Native ROS 2 Humble client. Import the firmware-specific messages on PC2 only."""

from __future__ import annotations

import math
import time
import uuid

from guide.facts import require

from .audio import Segments
from .guard import Guard

TTS = "/aimdk_5Fmsgs/srv/PlayTts"
MIC = "/agent/process_audio_output"
PLAY = "/aima/hal/audio/play_state"
TASK = "/task_master/state"
ODOM = "/slam/lidar_odom"
POWER = "/aima/hal/pmu/state"
ALERTS = "/aima/hds/alert_code_list"
DIAGNOSTICS = "/aima/hds/diag_code_list"
COMMAND = "/aima/te/pnc_task_request"
RESPONSE = "/aima/pnc/pnc_task_response"


def tts_request(cls, text):
    r = cls.Request()
    t = r.tts_req
    t.text = text
    t.domain = "x2_shop_guide"
    t.trace_id = uuid.uuid4().hex
    t.priority_level.value = 4
    t.priority_weight = 0
    t.is_interrupted = False
    return r


def pnc_request(cls, stamp, routes, action, job):
    require(action in (1, 2, 3, 4), "无效导航请求")
    r = cls()
    r.header.stamp = stamp
    r.header.meas_stamp = stamp
    r.header.frame_id = "map"
    r.task_type = 2
    r.task_request = action
    r.task_id = job.uid
    r.map_id = routes["map_id"]
    r.pnc_mode = 0
    if action == 1:
        point = routes["poses"][job.goal]
        target = r.target_pose
        target.header.frame_id = "map"
        target.header.stamp = stamp
        target.pose.position.x = float(point["x_m"])
        target.pose.position.y = float(point["y_m"])
        target.pose.orientation.z = math.sin(point["yaw_rad"] / 2)
        target.pose.orientation.w = math.cos(point["yaw_rad"] / 2)
        r.max_forward_speed = 0.25
        r.target_pose_radius = 0.3
    return r


class Transport:
    def __init__(self, node, *, mic=False, routes=None):
        from aimdk_msgs import msg, srv
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy

        self.node = node
        self.msg = msg
        self.tts_type = srv.PlayTts
        self.client = node.create_client(srv.PlayTts, TTS)
        self.pending = None
        self.mute_until = 0.0
        self.audio = Segments()
        self.utterance = None
        self.playing = False
        self.drop_voice = False
        self.guard = None
        self.routes = routes
        self.required = []
        self.report = []

        def subscribe(cls, topic, callback, depth=10):
            # VOLATILE requests only fresh samples, never a cached previous conversation.
            qos = QoSProfile(
                depth=depth,
                reliability=ReliabilityPolicy.BEST_EFFORT,
                durability=DurabilityPolicy.VOLATILE,
            )
            self.required.append(topic)
            return node.create_subscription(cls, topic, callback, qos)

        if mic:
            subscribe(msg.ProcessedAudioOutput, MIC, self.capture, 256)
            subscribe(msg.PlayStateChange, PLAY, self.play)
        if routes:
            from nav_msgs.msg import Odometry

            # This is the only creator of a PNC command publisher.
            qos = QoSProfile(
                depth=5,
                reliability=ReliabilityPolicy.BEST_EFFORT,
                durability=DurabilityPolicy.VOLATILE,
            )
            self.publisher = node.create_publisher(msg.PncTaskRequest, COMMAND, qos)
            self.guard = Guard(
                routes,
                self.transmit,
                lambda: (
                    self.publisher.get_subscription_count() > 0
                    and self.node.count_publishers(RESPONSE) > 0
                ),
            )
            g = self.guard
            subscribe(msg.TaskMasterState, TASK, self.master)
            subscribe(Odometry, ODOM, self.odom)
            subscribe(msg.PncTaskResponse, RESPONSE, self.feedback)
            subscribe(
                msg.PmuState,
                POWER,
                lambda v: g.monitor("power", 20 <= v.battery_remaining_capacity_percentage <= 100),
            )
            subscribe(msg.AlertCodeArray, ALERTS, lambda v: g.monitor("alerts", not v.list))
            subscribe(
                msg.DiagnosticInfoArray,
                DIAGNOSTICS,
                lambda v: g.monitor("diagnostics", not v.diagnostics),
            )

    def missing(self):
        labels = [t for t in self.required if self.node.count_publishers(t) < 1]
        if not self.client.service_is_ready():
            labels.append(TTS)
        if self.guard and self.publisher.get_subscription_count() == 0:
            labels.append(COMMAND)
        return labels

    def capture(self, m):
        if self.drop_voice or self.playing or self.pending or time.monotonic() < self.mute_until:
            self.audio.reset()
            return
        data = self.audio.feed(m.stream_id, m.audio_vad_state.value, bytes(m.audio_data))
        if data and not self.utterance:
            self.utterance = data

    def play(self, m):
        self.playing = m.state.value == 1
        self.audio.reset()
        self.mute_until = time.monotonic() + 0.55

    def speak(self, text):
        require(self.client.service_is_ready(), "播报服务离线")
        require(self.pending is None, "上一条播报请求尚未处理")
        req = tts_request(self.tts_type, text)
        self.audio.reset()
        self.utterance = None
        start = time.monotonic()
        self.mute_until = start + max(1.5, len(text) / 3 + 0.75)
        self.pending = (self.client.call_async(req), req.tts_req.trace_id, start)

    def poll(self):
        if self.pending:
            future, token, start = self.pending
            if future.done():
                self.pending = None
                try:
                    t = future.result().tts_resp
                    ok = (
                        t.is_success
                        and t.trace_id in ("", token)
                        and getattr(t, "error_code", 0) == 0
                    )
                except (RuntimeError, ValueError, TypeError, AttributeError):
                    ok = False
                self.report.append(("tts", ok))
            elif time.monotonic() - start > 8:
                self.pending = None
                future.cancel()
                self.report.append(("tts", False))
        if self.guard:
            event = self.guard.tick()
            if event:
                self.report.append(event)
        events, self.report = self.report, []
        return events

    def master(self, v):
        g = self.guard
        g.master = v.main_state
        g.monitor(
            "map",
            v.slam_state == 3 and v.loc_map_id == self.routes["map_id"] and v.main_state in (0, 5),
        )

    def odom(self, v):
        stamp = v.header.stamp
        age = (self.node.get_clock().now().nanoseconds - (stamp.sec * 10**9 + stamp.nanosec)) / 1e9
        p = v.pose.pose
        q = p.orientation
        good = (
            v.header.frame_id == "map"
            and v.child_frame_id == "torso_link"
            and -0.1 <= age <= 0.45
            and abs(sum(a * a for a in (q.x, q.y, q.z, q.w)) - 1) < 0.03
        )
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        self.guard.position(p.position.x, p.position.y, yaw, good)

    def feedback(self, v):
        if v.task_type == 2:
            self.guard.feedback(v.task_id, v.map_id, v.task_status)

    def transmit(self, action, job):
        packet = pnc_request(
            self.msg.PncTaskRequest, self.node.get_clock().now().to_msg(), self.routes, action, job
        )
        self.publisher.publish(packet)
        print("PNC 已发出请求，等待核验", action, job.uid, job.goal, flush=True)
