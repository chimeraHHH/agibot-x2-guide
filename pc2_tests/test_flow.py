"""服务编排与自主带路：正常、边界和故障场景。时间由虚拟时钟推进。"""

import json
import os
import random
import tempfile
import unittest
from pathlib import Path

from pc2.ops.world import DEMO, World
from pc2.robot.sim import Walker


class Flow(unittest.TestCase):
    def world(self, **kw):
        w = World(**kw)
        self.addCleanup(lambda: w.led.close())
        w.run(5)
        return w

    def visit(self, w, *lines):
        """一位顾客走近并说几句话。"""
        p = w.walk_in()
        w.run(8, until=lambda: w.sv.visit is not None)
        self.assertIsNotNone(w.sv.visit, "应当主动迎宾")
        for x in lines:
            w.tell(x)
        return p

    def lead(self, w, words="带我去鞋区"):
        p = self.visit(w, words, "好")
        p.mode = "follow"
        w.run(20, until=lambda: w.sv.mover.active)
        self.assertTrue(w.sv.mover.active, w.said[-3:])
        return p

    def ended(self, w, seconds=150):
        self.assertTrue(w.run(seconds, until=lambda: not w.sv.mover.active and not w.sv.gate), "带路没有结束")
        return w.last("nav_end")

    # ---- 迎宾 ----
    def test_greets_a_customer_who_walks_up(self):
        w = self.world()
        w.walk_in()
        w.run(8)
        self.assertEqual(len(w.events("greet")), 1)
        self.assertIn("wave", [g for _, g in w.robot.gestures])

    def test_does_not_bother_people_walking_past(self):
        w = self.world()
        x, y = w.front(1.8, -2.5)
        x2, y2 = w.front(1.8, 2.5)
        w.body.people.append(Walker(x, y, "leave", to=(x2, y2), speed=1.1))
        w.run(8)
        self.assertEqual(w.events("greet"), [])

    def test_does_not_greet_the_same_person_twice(self):
        w = self.world()
        w.walk_in()
        w.run(65)
        self.assertEqual(len(w.events("greet")), 1)

    def test_no_reply_ends_politely_and_next_customer_is_greeted(self):
        w = self.world()
        p = w.walk_in()
        w.run(12)
        w.leave(p)
        w.run(25)
        self.assertIsNone(w.sv.visit)
        w.body.people.append(Walker(*w.front(2.6, 1.6), "walk", to=w.front(1.4, 1.2)))
        w.run(12)
        self.assertEqual(len(w.events("greet")), 2)

    def test_next_customer_at_the_same_spot_is_greeted(self):
        """上一位走开几秒后，下一位正好站在同一个位置，也要主动问候。"""
        w = self.world()
        p = w.walk_in()
        w.run(8)
        w.tell("谢谢，再见")
        w.leave(p)
        w.run(8)
        w.body.people.clear()
        w.walk_in()
        w.run(14)
        self.assertEqual(len(w.events("greet")), 2)

    def test_a_flicker_in_the_people_topic_is_not_a_new_customer(self):
        w = self.world()
        p = w.walk_in()
        w.run(8)
        w.tell("谢谢，再见")
        w.run(18)
        w.body.people.remove(p)
        w.run(2)
        w.body.people.append(p)
        w.run(12)
        self.assertEqual(len(w.events("greet")), 1)

    def test_ignores_chatter_that_is_not_for_the_robot(self):
        w = self.world()
        w.sv.hear("我们等下去吃火锅吧", near=False)
        w.sv.hear("昨天那个电影蛮好看", near=True)
        w.run(2)
        self.assertIsNone(w.sv.visit)

    def test_no_arm_gesture_when_someone_is_too_close(self):
        w = self.world()
        self.visit(w, "你好")
        w.robot.gestures.clear()
        w.body.people[0].x, w.body.people[0].y = w.front(0.5)
        w.run(0.5)
        w.tell("握个手")
        self.assertEqual(w.robot.gestures, [])
        self.assertTrue(w.events("gesture_skipped"))

    # ---- 带路 ----
    def test_leads_to_the_shoe_zone_and_introduces_it(self):
        w = self.world()
        self.lead(w)
        end = self.ended(w)
        self.assertEqual(end["outcome"], "arrived")
        self.assertLess(end["error"], 0.6)
        w.run(1)
        self.assertIn("鞋区到了", "".join(w.said[-2:]))

    def test_starts_only_after_it_finished_asking_to_follow(self):
        w = self.world()
        self.visit(w, "带我去鞋区", "好")
        self.assertFalse(w.sv.mover.active)
        w.run(10, until=lambda: w.sv.mover.active)
        self.assertFalse(w.voice.speaking)

    def test_survives_lost_requests(self):
        w = self.world()
        w.body.faults.drop_request = 0.5
        self.lead(w)
        self.assertEqual(self.ended(w)["outcome"], "arrived")

    def test_survives_lost_feedback(self):
        w = self.world()
        w.body.faults.drop_response = 0.6
        self.lead(w)
        self.assertEqual(self.ended(w, 220)["outcome"], "arrived")

    def test_asks_people_to_make_way(self):
        w = self.world()
        self.lead(w)
        w.run(4)
        w.body.people.append(Walker(4.6, 2.2, "stand"))
        end = self.ended(w)
        self.assertEqual(end["outcome"], "arrived")
        self.assertTrue(any("借过" in t for t in w.said))
        self.assertGreaterEqual(end["blocks"], 1)

    def test_takes_another_route_when_the_aisle_is_blocked(self):
        w = self.world()
        self.lead(w)
        w.body.obstacles.append((6.4, 2.2, 0.35))
        end = self.ended(w, 240)
        self.assertEqual(end["outcome"], "arrived")
        self.assertGreater(end["attempts"], 1)

    def test_gives_directions_and_calls_staff_when_no_way_through(self):
        w = self.world()
        self.lead(w)
        x, y = w.sv.router._xy("shoes")
        w.body.obstacles += [(x - 1.6, y + d, 0.6) for d in (-3, -2, -1, 0, 1, 2, 3)]
        w.body.rng.random = lambda: 0.9
        w.body._detour = lambda thing: w.body._set(18)
        end = self.ended(w, 300)
        self.assertEqual(end["outcome"], "failed")
        w.run(1)
        self.assertIn("已经请店员过来带您", "".join(w.said[-2:]))
        self.assertIn("转人工", [t["kind"] for t in w.led.tickets()])

    def test_waits_for_a_customer_who_falls_behind(self):
        w = self.world()
        p = self.lead(w)
        w.run(3)
        p.mode, p.to = "stand", None
        self.assertTrue(w.run(25, until=lambda: "follow" in w.sv.mover.job.hold))
        stopped = (w.body.x, w.body.y)
        w.run(3)
        self.assertLess(abs(w.body.x - stopped[0]) + abs(w.body.y - stopped[1]), 0.05)
        p.mode = "follow"
        self.assertEqual(self.ended(w)["outcome"], "arrived")

    def test_goes_home_when_the_customer_left(self):
        w = self.world()
        p = self.lead(w)
        w.run(3)
        w.body.people.remove(p)
        self.assertEqual(self.ended(w)["outcome"], "lost")
        self.assertTrue(w.run(90, until=lambda: w.sv.mode == "idle"))
        self.assertEqual(w.sv._here(), "home")

    def test_stop_and_continue_by_voice(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.tell("停一下", cut=True)
        self.assertIn("customer", w.sv.mover.job.hold)
        w.run(1)
        self.assertEqual(w.body.speed, 0)
        w.tell("继续")
        self.assertEqual(self.ended(w)["outcome"], "arrived")

    def test_answers_questions_while_walking(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.tell("几点关门", cut=True)
        self.assertTrue(w.sv.mover.active)
        self.assertEqual(self.ended(w)["outcome"], "arrived")

    def test_changes_destination_on_the_way(self):
        w = self.world()
        self.lead(w)
        w.run(2)
        w.tell("还是先去试衣间吧", cut=True)
        w.tell("好")
        w.run(60, until=lambda: w.sv.dialog.here == "fitting")
        self.assertEqual(w.sv.dialog.here, "fitting")

    def test_pnc_reporting_finished_too_early_is_not_believed(self):
        w = self.world()
        w.body.faults.fake_finish = True
        self.lead(w)
        w.run(12)
        self.assertNotIn("鞋区到了", "".join(w.said))
        w.body.faults.fake_finish = False
        self.assertEqual(self.ended(w)["outcome"], "arrived")

    def test_dead_navigation_falls_back_to_staff(self):
        w = self.world()
        p = self.visit(w, "带我去鞋区")
        w.body.faults.nav_dead = True
        w.tell("好")
        p.mode = "follow"
        w.run(60, until=lambda: w.last("nav_end") is not None)
        self.assertEqual(w.last("nav_end")["outcome"], "failed")
        self.assertIn("转人工", [t["kind"] for t in w.led.tickets()])

    def test_robot_that_ignores_stop_is_reported_as_a_fault(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.stop_deaf = True
        w.sv.staff_stop("小王")
        w.run(8)
        self.assertEqual(w.sv.mode, "fault")
        self.assertTrue(any(t["urgent"] for t in w.led.tickets()))

    # ---- 人工接管与故障 ----
    def test_remote_control_takes_over_and_hands_back(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.remote = "rc"
        w.run(2)
        self.assertEqual(w.sv.mode, "manual")
        self.assertFalse(w.sv.mover.active)
        n = len(w.body.log)
        w.run(5)
        self.assertEqual(len(w.body.log), n, "接管期间不能再发导航请求")
        w.body.faults.remote = ""
        w.run(10)
        self.assertNotEqual(w.sv.mode, "manual")
        self.assertTrue(w.last("manual_off")["seconds"] > 0)

    def test_emergency_stop_then_automatic_recovery(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.estop = True
        w.run(2)
        self.assertEqual(w.sv.mode, "fault")
        self.assertEqual(w.led.tickets()[0]["kind"], "设备问题")
        w.body.faults.estop = False
        w.run(12)
        self.assertEqual(w.sv.mode, "talk")
        self.assertIn("恢复", w.last("fault_off")["how"])

    def test_fall_needs_a_person_to_confirm(self):
        w = self.world()
        w.body.faults.fallen = True
        w.run(3)
        w.body.faults.fallen = False
        w.run(30)
        self.assertEqual(w.sv.mode, "fault")
        self.assertTrue(w.sv.staff_resume("小王")["ok"])
        w.run(2)
        self.assertEqual(w.sv.mode, "idle")

    def test_relocalizes_by_itself_and_calls_staff_if_it_cannot(self):
        w = self.world()
        w.body.slam = 0
        w.run(3)
        self.assertTrue(w.events("relocalized"))
        w.body.faults.lost = True
        w.run(90)
        self.assertTrue(any("位置" in t["detail"] for t in w.led.tickets()))
        self.visit(w, "几点关门")
        self.assertIn("营业", "".join(w.said[-2:]))

    def test_position_lost_halfway_is_found_again_and_the_trip_goes_on(self):
        w = self.world()
        self.lead(w)
        w.run(6)
        w.body.faults.lost = True
        w.run(3)
        self.assertEqual(w.body.speed, 0)
        w.body.faults.lost = False
        w.body.strict = True  # 估计位置差两米以上就找不回来，所以要按刚才的位置找，不能按接待点
        end = self.ended(w)
        self.assertEqual((end["outcome"], end["attempts"]), ("arrived", 1))
        self.assertLess(w.events("relocalized")[-1]["off"], 0.3)
        self.assertIn("确认一下位置", "".join(w.said))

    def test_position_lost_halfway_and_never_found(self):
        w = self.world()
        self.lead(w)
        w.run(6)
        w.body.faults.lost = True
        end = self.ended(w)
        self.assertEqual((end["outcome"], end["why"]), ("failed", "定位丢失"))
        self.assertLess(end["seconds"], 45)
        w.hush()
        self.assertIn("店员", "".join(w.said[-3:]))

    def test_a_resume_request_lost_on_the_way_is_sent_again(self):
        w = self.world()
        self.lead(w)
        w.run(4)
        w.tell("停一下", cut=True)
        w.run(2)
        w.body.faults.drop_request = 1.0
        w.tell("继续走吧")
        w.run(1)
        w.body.faults.drop_request = 0.0
        self.assertEqual(self.ended(w, 60)["outcome"], "arrived")

    def test_a_box_in_the_way_is_given_up_sooner_than_a_person(self):
        waits = {}
        for what in ("box", "person"):
            w = self.world()
            w.body.faults.stubborn = True
            self.lead(w)
            w.run(3)
            x, y = w.front(0.9)
            if what == "box":
                w.body.obstacles.append((x, y, 0.3))
            else:
                w.body.people.append(Walker(x, y, "stand", yields=False))
            self.assertTrue(w.run(60, until=lambda: w.events("nav_trouble")), what)
            waits[what] = w.last("nav_trouble")["ts"] - w.last("nav_block")["ts"]
        self.assertLess(waits["box"], 12)
        self.assertGreater(waits["person"], 25)

    def test_the_plain_walk_used_for_comparison_can_still_be_stopped(self):
        w = self.world()
        w.sv.mover.go("shoes", plain=True)
        w.run(4)
        x, y = w.front(0.8)
        w.body.people.append(Walker(x, y, "stand", yields=False, until=w.clock() + 30))
        w.run(20)
        self.assertNotIn("借过", "".join(w.said))
        w.run(25, until=lambda: w.body.speed > 0.1)
        w.body.touched = True
        w.run(1)
        self.assertEqual(w.body.speed, 0)
        w.body.touched = True
        w.run(2)
        self.assertGreater(w.body.speed, 0)
        w.body.faults.estop = True
        w.run(1)
        self.assertFalse(w.sv.mover.active)

    def test_without_position_it_still_serves_and_does_not_walk(self):
        w = self.world()
        w.body.faults.lost = True
        w.run(3)
        self.visit(w, "带我去鞋区", "好")
        w.run(12)
        self.assertEqual(w.body.walked, 0)
        self.assertIn("店员", "".join(w.said[-2:]))

    def test_no_new_guiding_when_the_battery_must_be_swapped(self):
        w = self.world()
        w.body.battery = 17
        w.walk_in()
        w.run(4)
        self.assertEqual((w.sv.mode, w.events("greet")), ("rest", []))  # 等换电池时不主动招呼，问它照答
        said = w.tell("带我去鞋区")
        self.assertNotRegex(said, "我带您|要我带")
        self.assertIn("左", said)  # 照资料口头指路
        w.tell("好的，走吧")
        w.run(12)
        self.assertFalse(w.events("nav_start"))

    def test_low_battery_asks_for_a_swap_and_rests(self):
        w = self.world()
        w.body.battery = 24
        w.run(3)
        self.assertTrue(any("准备更换电池" in t["detail"] for t in w.led.tickets()))
        w.body.battery = 17
        w.run(60)
        self.assertEqual(w.sv.mode, "rest")
        w.body.battery = 98
        w.run(10)
        self.assertEqual(w.sv.mode, "idle")

    def test_power_cut_keeps_orders_and_closes_the_visit(self):
        with tempfile.TemporaryDirectory() as d:
            w = self.world(path=os.path.join(d, "shop.sqlite"))
            self.visit(w, "就要D101 M码", "没有了", "确认")
            order = w.led.orders()[0]
            w.power_cut(40)
            w.run(6)
            self.assertEqual(w.led.order(order["id"])["state"], "confirmed")
            back = w.last("power_back")
            self.assertEqual((back["sessions"], back["orders"]), (1, 1))
            self.assertTrue(w.led.verify()[0])
            self.assertTrue(w.sv.staff_order(order["id"], "paid", "小王")["ok"])
            w.led.close()

    def test_speech_failure_is_recorded_and_service_continues(self):
        w = self.world()
        w.body.faults.mute = True
        self.visit(w, "几点关门")
        w.run(3)
        self.assertTrue(w.events("speech_failed"))
        w.body.faults.mute = False
        w.tell("外套区在哪")
        w.run(1)
        self.assertIn("外套区", w.said[-1])

    # ---- 店员与并发 ----
    def test_sounds_like_stop_is_treated_as_stop_while_walking(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.sv.hear("听一下")
        w.run(2)
        self.assertIn("customer", w.sv.mover.job.hold)
        self.assertLess(w.body.speed, 0.05)

    def test_own_voice_heard_back_is_not_a_customer(self):
        w = self.world()
        self.visit(w)
        w.hush()
        w.sv.say("鞋区就在您的右手边，请慢慢看。")
        w.run(0.5)
        n = w.sv.visit.turns
        w.sv.handle({"type": "heard", "texts": ["斜区就在你的右手边"], "near": True, "play": True})
        self.assertEqual(w.sv.visit.turns, n)
        self.assertEqual(w.last("ignored")["why"], "自己的回声")

    def test_picks_the_recogniser_that_makes_sense(self):
        w = self.world()
        self.visit(w)
        w.sv.handle({"type": "heard", "texts": ["是么么先带我带我", "带我去看大衣"], "near": True})
        self.assertEqual(w.last("asr")["pick"], 1)
        self.assertEqual(w.last("heard")["text"], "带我去看大衣")

    def test_touching_the_head_stops_and_touching_again_continues(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.touched = True
        w.run(1.5)
        self.assertLess(w.body.speed, 0.05)
        w.body.touched = True
        w.run(3)
        self.assertGreater(w.body.speed, 0.1)

    def test_bumping_into_someone_ends_the_walk_and_calls_staff(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.sv.hear("你撞到我了")
        w.run(3)
        self.assertFalse(w.sv.mover.active)
        self.assertTrue(any(t["urgent"] for t in w.led.tickets()))

    def test_overheated_joints_rest_instead_of_walking(self):
        w = self.world()
        w.body.faults.hot = True
        w.run(1)
        self.visit(w, "带我去鞋区", "好")
        w.run(8)
        self.assertFalse(w.sv.mover.active)
        self.assertEqual(w.last("health")["level"], "hot")

    def test_offers_to_finish_the_walk_after_a_takeover(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.remote = "rc"
        w.run(5)
        self.assertEqual(w.sv.mode, "manual")
        w.body.faults.remote = ""
        w.run(12)
        self.assertIn("还没走完", w.said[-1])
        w.tell("好的")
        self.ended(w)
        self.assertEqual(w.last("nav_end")["outcome"], "arrived")
        self.assertEqual(w.last("nav_end")["goal"], "shoes")

    def test_introduces_directly_if_staff_already_brought_it_there(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.remote = "rc"
        w.run(2)
        p = w.site["points"]["shoes"]
        w.body.x, w.body.y, w.body.yaw = p["x"], p["y"], p["yaw"]
        w.run(2)
        w.body.faults.remote = ""
        w.run(9)
        self.assertEqual(w.last("take_up")["how"], "已经在目的地")
        self.assertIn("鞋区", " ".join(w.said[-2:]))

    def test_offers_to_finish_the_walk_after_an_emergency_stop(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.body.faults.estop = True
        w.run(6)
        w.body.faults.estop = False
        w.run(20)
        self.assertIn("还没走完", w.said[-1])

    def test_keep_going_in_many_words(self):
        for x in ("继续走吧", "好了，继续", "接着走吧", "可以了，往前走"):
            w = self.world()
            self.lead(w)
            w.run(3)
            w.tell("停一下", cut=True)
            w.run(3)
            self.assertLess(w.body.speed, 0.05)
            w.tell(x, cut=True)
            w.run(3)
            self.assertGreater(w.body.speed, 0.1, x)

    def test_wet_floor_stops_walking_until_staff_clears_it(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.tell("地上有水，好滑", cut=True)
        w.run(2)
        self.assertLess(w.body.speed, 0.05)
        t = w.led.tickets()[0]
        self.assertEqual((t["kind"], t["urgent"]), ("安全隐患", 1))
        w.tell("带我去看鞋子")
        w.tell("好的")
        w.run(6)
        self.assertFalse(w.sv.mover.active)
        for x in w.led.tickets():
            w.sv.staff_ticket(x["id"], "done", "小李", "拖干了")
        w.run(3)
        w.tell("带我去看鞋子")
        w.tell("好的")
        self.ended(w)
        self.assertEqual(w.last("nav_end")["outcome"], "arrived")

    def test_offers_to_go_on_once_the_floor_is_dry(self):
        w = self.world()
        self.lead(w)
        w.run(3)
        w.tell("那边地上有水", cut=True)
        w.run(8)
        w.sv.staff_ticket(w.led.tickets()[0]["id"], "done", "小李", "拖干了")
        w.run(8)
        self.assertIn("还没走完", " ".join(w.said[-2:]))

    def test_waits_in_place_then_returns_home_after_hazard(self):
        w = self.world()
        self.lead(w)
        self.ended(w)
        w.tell("这里地面湿滑")
        w.tell("谢谢，再见")
        w.run(30)
        self.assertEqual(w.sv.mode, "idle")
        self.assertNotEqual(w.sv._here(), w.sv.home)
        w.sv.staff_ticket(w.led.tickets()[0]["id"], "done", "小李", "")
        w.run(60)
        self.assertEqual(w.sv._here(), w.sv.home)

    def test_microphone_failure_is_reported(self):
        w = self.world()
        w.sv.handle({"type": "mic", "ok": False})
        self.assertTrue(any("麦克风" in t["detail"] for t in w.led.tickets()))

    def test_leftover_echo_while_speaking_is_not_a_customer(self):
        """自己正在播报，只有一个识别器听出一点没内容的字：不搭腔，更不能当成“好”就出发。"""
        w = self.world()
        self.visit(w, "带我去鞋区")
        n = len(w.events("answer"))
        for texts in (["哦的真的", ""], ["嗯", ""], ["", "好的"]):
            w.sv.handle({"type": "heard", "texts": texts, "play": True, "near": True})
        w.run(3)
        self.assertEqual(len(w.events("answer")), n)
        self.assertFalse(w.sv.mover.active or w.sv.gate)
        w.sv.handle({"type": "heard", "texts": ["好的", "好的"], "play": True, "near": True})
        self.assertTrue(w.run(20, until=lambda: w.sv.mover.active), "两个识别器都听到“好的”，就该出发")

    def test_device_ticket_closes_itself_once_fixed(self):
        """机器人自己好了，就不用再喊店员，也不算店员接单。"""
        w = self.world()
        w.sv.handle({"type": "mic", "ok": False})
        w.run(5)
        w.sv.handle({"type": "mic", "ok": True})
        w.run(2)
        t = w.led.tickets(("open", "taken", "done"))[0]
        self.assertEqual((t["state"], t["taken"]), ("done", None))
        self.assertIn("又收到声音", t["result"])
        w.run(60)
        self.assertFalse(w.events("ticket_call"))

    def test_fault_ticket_closes_after_recovery_and_reopens_next_time(self):
        w = self.world()
        for n in (1, 2):
            w.body.faults.estop = True
            w.run(3)
            self.assertEqual((w.sv.mode, len(w.led.tickets())), ("fault", 1))
            w.body.faults.estop = False
            w.run(15)
            self.assertEqual((w.sv.mode, w.led.tickets()), ("idle", []))
            self.assertEqual(len(w.led.tickets(("done",))), n)

    def test_open_device_tickets_survive_a_restart(self):
        """程序重启后，上次没办结的故障工单照样能自己办结。"""
        w = self.world()
        w.sv.handle({"type": "mic", "ok": False})
        self.assertEqual(w.led.get("troubles"), {"mic": 1})
        again = World(seed=3)
        again.led.put("troubles", w.led.get("troubles"))
        tid = again.led.open_ticket("设备问题", "收不到麦克风声音", "", True)
        sv = type(again.sv)(again.sv.site, again.kb, again.led, again.robot, again.voice, again.clock)
        self.assertEqual(sv.troubles, {"mic": tid})

    def test_urgent_ticket_is_called_again_until_taken(self):
        w = self.world()
        self.visit(w, "我要投诉", "店员态度很差")
        w.run(40)
        self.assertTrue(w.events("ticket_call"))
        t = next(t for t in w.led.tickets() if t["urgent"])
        w.sv.staff_ticket(t["id"], "taken", "小王")
        n = len(w.events("ticket_call"))
        w.run(120)
        self.assertEqual(len(w.events("ticket_call")), n)

    def test_last_piece_is_not_sold_twice(self):
        w = self.world()
        sku = next(i.sku for i in w.kb.on_sale() if i.group == "外套")
        w.led.set_stock(sku, "M", 1)
        self.visit(w, f"就要{sku} M码", "没有了")
        w.led.create_order(999, [{"sku": sku, "name": "x", "size": "M", "qty": 1, "price": 1}], 1)
        w.tell("确认")
        self.assertIn("没有记成功", "".join(w.said[-2:]) + w.voice.text)
        self.assertEqual(len(w.led.orders()), 1)

    def test_staff_can_update_the_catalogue_during_a_visit(self):
        import copy

        w = self.world()
        self.visit(w, "想买一件大衣")
        kb = copy.copy(w.kb)
        kb.version = "new"
        self.assertTrue(w.sv.staff_reload(kb, "小王")["ok"])
        self.assertIsNotNone(w.sv.visit)
        self.assertTrue(w.events("kb_update"))

    def test_quiet_mode_only_reacts_when_called(self):
        w = self.world()
        w.sv.staff_quiet(True, "小王")
        w.walk_in()
        w.run(10)
        self.assertIsNone(w.sv.visit)
        w.tell("机器人，几点关门")
        self.assertIsNotNone(w.sv.visit)

    def test_event_chain_stays_intact(self):
        w = self.world()
        self.lead(w)
        self.ended(w)
        self.assertTrue(w.led.verify()[0])


class BeforeMarking(unittest.TestCase):
    """现场还没标点，或者只标了一部分：顾客说什么都不能出程序异常，也不能答应带路到走不了的地方。"""

    def shop(self, marked=()):
        site = json.loads((DEMO / "site.json").read_text(encoding="utf8"))
        for k, p in site["points"].items():
            if k not in marked:
                p.pop("x", None), p.pop("y", None)
        site["paths"] = [p for p in site["paths"] if set(p[:2]) <= set(marked)]
        w = World(seed=3, site=site)
        w.run(3)
        return w

    def test_everything_people_say_is_survivable(self):
        root = Path(__file__).parent
        rows = lambda name: [x.split("\t") for x in (root / name).read_text(encoding="utf8").splitlines() if x and not x.startswith("#")]
        texts = [x for r in rows("corpus.tsv") for x in r[:2]]
        short = [x for r in rows("replies.tsv") for x in r[3].split()]
        for marked in ((), ("home", "door", "w1", "coat")):
            w, rng = self.shop(marked), random.Random(5)
            for n, t in enumerate(texts + short):
                with self.subTest(marked=marked, text=t):
                    w.sv.hear(t, near=True, call=True)
                    w.run(0.3)
                    if n % 4 == 0:
                        w.sv.hear(rng.choice(short), near=True)
                        w.run(0.3)
            self.assertFalse(w.events("crash"))

    def test_the_tour_only_promises_places_it_can_reach(self):
        w = self.shop()
        w.sv.hear("带我逛一圈", near=True, call=True)
        self.assertIn("慢慢逛", w.sv.dialog.last.text)
        self.assertIsNone(w.sv.dialog.expect)
        w = self.shop(("home", "door", "w1", "coat"))
        w.sv.hear("带我逛一圈", near=True, call=True)
        self.assertEqual(w.sv.dialog.expect["stops"], ["coat"])


if __name__ == "__main__":
    unittest.main()
