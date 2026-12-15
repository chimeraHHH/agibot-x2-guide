"""Tests use a private ROS graph in a throwaway ARM64 container, never a real robot."""

import os
import subprocess
import time


def main():
    assert os.environ["ROS_DOMAIN_ID"] == "178" and os.environ["ROS_LOCALHOST_ONLY"] == "1"
    assert os.path.isfile("/.dockerenv") and not os.path.exists("/home/agi/aimdk")
    import rclpy
    from aimdk_msgs import msg, srv
    from nav_msgs.msg import Odometry
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.qos import qos_profile_sensor_data

    from pc2 import ros
    from pc2_tests.test_runtime import fake_routes

    rclpy.init()
    app = rclpy.create_node("app")
    peer = rclpy.create_node("test_peer")
    executor = SingleThreadedExecutor()
    executor.add_node(app)
    executor.add_node(peer)
    clips = []
    commands = []

    def tts(req, ans):
        clips.append(req.tts_req)
        ans.tts_resp.trace_id = req.tts_req.trace_id
        ans.tts_resp.is_success = True
        return ans

    peer.create_service(srv.PlayTts, ros.TTS, tts)
    peer.create_subscription(
        msg.PncTaskRequest, ros.COMMAND, commands.append, qos_profile_sensor_data
    )

    def publisher(cls, t):
        return peer.create_publisher(cls, t, 10)

    mic = publisher(msg.ProcessedAudioOutput, ros.MIC)
    playback = publisher(msg.PlayStateChange, ros.PLAY)
    state = publisher(msg.TaskMasterState, ros.TASK)
    odom = publisher(Odometry, ros.ODOM)
    power = publisher(msg.PmuState, ros.POWER)
    alert = publisher(msg.AlertCodeArray, ros.ALERTS)
    diag = publisher(msg.DiagnosticInfoArray, ros.DIAGNOSTICS)
    feedback = publisher(msg.PncTaskResponse, ros.RESPONSE)
    bus = ros.Transport(app, mic=True, routes=fake_routes())
    events = []
    pos = 0.0

    def pump():
        state.publish(msg.TaskMasterState(slam_state=3, main_state=0, loc_map_id=4321))
        p = Odometry()
        p.header.stamp = peer.get_clock().now().to_msg()
        p.header.frame_id = "map"
        p.child_frame_id = "torso_link"
        p.pose.pose.orientation.w = 1.0
        p.pose.pose.position.x = pos
        odom.publish(p)
        power.publish(msg.PmuState(battery_remaining_capacity_percentage=85))
        alert.publish(msg.AlertCodeArray())
        diag.publish(msg.DiagnosticInfoArray())

    peer.create_timer(0.08, pump)

    def wait(fn, seconds=8):
        deadline = time.monotonic() + seconds
        while not fn():
            if time.monotonic() > deadline:
                raise AssertionError((bus.missing(), events, bus.guard.seen, bus.guard.job))
            executor.spin_once(timeout_sec=0.03)
            events.extend(bus.poll())

    wait(lambda: not bus.missing() and bus.guard.origin("S1") and mic.get_subscription_count() > 0)
    assert not commands
    for state_id in (1, 2, 3):
        m = msg.ProcessedAudioOutput(stream_id=1)
        m.audio_vad_state.value = state_id
        m.audio_data = [10, 0] * 1600
        mic.publish(m)
    wait(lambda: bool(bus.utterance))
    assert len(bus.utterance) == 9600
    bus.speak("测试")
    wait(lambda: ("tts", True) in events)
    assert clips[0].priority_level.value == 4 and not clips[0].is_interrupted
    playback.publish(msg.PlayStateChange())
    print("ROS service, VAD, telemetry OK", flush=True)
    bus.guard.start("S1")
    wait(lambda: bool(commands))
    req = commands[0]
    assert req.task_type == 2 and req.pnc_mode == 0 and req.target_pose.pose.position.x == 3.0

    def reply(code):
        feedback.publish(
            msg.PncTaskResponse(task_type=2, task_status=code, task_id=req.task_id, map_id=4321)
        )

    reply(1)
    wait(lambda: bus.guard.job.status == "running")
    pos = 3.0
    reply(4)
    wait(lambda: ("arrived", "S1") in events)
    assert len(commands) == 1
    print("ROS request/response and pose verification OK", flush=True)
    proc = subprocess.Popen(
        ["./x2", "doctor"], cwd=os.environ["X2_TEST_BUNDLE"], env=os.environ.copy()
    )
    wait(lambda: proc.poll() is not None, 12)
    assert proc.returncode == 0
    with subprocess.Popen(
        ["./x2", "start", "--rehearsal"],
        stdin=subprocess.PIPE,
        text=True,
        cwd=os.environ["X2_TEST_BUNDLE"],
        env=os.environ.copy(),
    ) as app_proc:
        app_proc.stdin.write("你好\n")
        app_proc.stdin.flush()
        wait(lambda: len(clips) == 2 or app_proc.poll() is not None, 15)
        assert len(clips) == 2 and clips[-1].text.startswith("演练。")
        app_proc.stdin.write("/quit\n")
        app_proc.stdin.flush()
        wait(lambda: app_proc.poll() is not None, 10)
        assert app_proc.returncode == 0
    assert len(commands) == 1
    print("CLI rehearsal to ROS TTS OK", flush=True)
    executor.shutdown()
    app.destroy_node()
    peer.destroy_node()
    rclpy.shutdown()
    print("PC2 entrypoint OK", flush=True)


if __name__ == "__main__":
    main()
