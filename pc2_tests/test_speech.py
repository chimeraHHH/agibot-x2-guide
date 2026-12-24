"""语音链路里不依赖模型和机器人的部分：读法、切句、仲裁、回声消除、断句、子进程看护。"""

import sys
import time
import unittest
from pathlib import Path

from pc2.speech.read import reading, sentences

try:
    import numpy as np
except ImportError:  # 核心服务本身不依赖 numpy，没装时只跳过声学部分
    np = None


class Reading(unittest.TestCase):
    CASES = {
        "原价2399元，现在1999元": "原价两千三百九十九元，现在一千九百九十九元",
        "M码还有2件": "中码还有两件",
        "S、M和L码都有，XXL没有": "小码、中码和大码都有，加加大码没有",
        "37码到39码": "三十七码到三十九码",
        "取货码是4826，请付款": "取货码是，四，八，二，六，请付款",
        "营业时间10:00-22:00": "营业时间十点到二十二点",
        "9:05开门": "九点零五分开门",
        "2楼第2排，2米": "二楼第二排，两米",
        "70%羊毛": "百分之七十羊毛",
        "89折和8折": "八九折和八折",
        "身高1.65米": "身高一点六五米",
        "满300减50": "满三百减五十",
        "D112这款": "弟幺幺二，这款",
        "一共1005元": "一共一千零五元",
        "10050元": "一万零五十元",
        "12月24日": "十二月二十四日",
    }

    def test_numbers_sizes_and_codes_are_read_the_way_people_say_them(self):
        for text, want in self.CASES.items():
            with self.subTest(text):
                self.assertEqual(reading(text), want)

    def test_no_digit_or_letter_code_is_left_for_the_voice_to_skip(self):
        for text in self.CASES:
            self.assertNotRegex(reading(text), r"[0-9%]")

    def test_brand_names_follow_the_store(self):
        self.assertEqual(reading("欢迎来到ANNA ABIGAL", {"ANNA ABIGAL": "安娜艾比盖尔"}), "欢迎来到安娜艾比盖尔")

    def test_sentences_keep_every_character_and_stay_short(self):
        t = "到了，鞋区就在您右手边。这双是乐福鞋，牛皮的，449元，37码到39码都有货，鞋底软，走一天也不累，搭裤子和半身裙都行。要试吗？"
        out = sentences(t)
        self.assertEqual("".join(out), t)
        self.assertLessEqual(max(map(len, out)), 50)


@unittest.skipUnless(np, "没有 numpy")
class Sound(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(1)

    def speech(self, seconds):
        """幅度随时间起伏的宽带噪声，统计特性接近人声。"""
        n = int(seconds * 16000)
        env = np.repeat(self.rng.uniform(0, 1, n // 1600 + 1) ** 2, 1600)[:n]
        x = self.rng.standard_normal(n) * env
        return (np.convolve(x, np.hanning(9) / 4, "same") * 0.2).astype(np.float32)

    def test_echo_drops_and_a_person_talking_over_it_survives(self):
        from pc2.speech.front import BLOCK, Canceller

        far, near = self.speech(8), self.speech(8)
        near[: 6 * 16000] = 0
        h = np.zeros(1600)
        h[30] = 2.0
        h[30:] += self.rng.standard_normal(1570) * np.exp(-np.arange(1570) / 300) * 0.3
        echo = np.convolve(far, h)[: len(far)]
        mic = np.stack([echo + near * 0.5, np.roll(echo, 3) + near * 0.5]).astype(np.float32)
        a, out = Canceller(2), []
        for i in range(len(far) // BLOCK):
            s = slice(i * BLOCK, (i + 1) * BLOCK)
            out.append(a(mic[:, s], far[s])[0])
        y = np.concatenate(out, 1)
        w = slice(4 * 16000, 6 * 16000)
        self.assertGreater(10 * np.log10(mic[0, w].var() / y[0, w].var()), 15)
        w = slice(int(6.2 * 16000), len(y[0]))
        d = BLOCK  # 后置滤波带来一帧延迟
        ref = near[w.start - d : w.stop - d] * 0.5
        self.assertGreater(np.corrcoef(y[0, w], ref)[0, 1], 0.6)

    def test_silence_passes_through_untouched(self):
        from pc2.speech.front import BLOCK, Canceller

        a, x = Canceller(1), self.speech(0.3)[None, :BLOCK]
        for _ in range(12):
            y, playing = a(x, np.zeros(BLOCK, np.float32))
        self.assertFalse(playing)
        np.testing.assert_allclose(y, x, atol=1e-6)

    def test_microphones_are_lined_up_and_a_dead_one_is_ignored(self):
        from pc2.speech.front import align

        s = self.speech(1.5)
        n = [self.rng.standard_normal(len(s)) * 0.01 for _ in range(3)]
        seg = np.stack([s + n[0], np.roll(s, 5) + n[1], np.roll(s, -4) + n[2], np.zeros(len(s))]).astype(np.float32)
        out, lags = align(seg)
        self.assertAlmostEqual(lags[1] - lags[0], 5, delta=0.6)
        self.assertAlmostEqual(lags[2] - lags[0], -4, delta=0.6)
        lead = int(np.argmin(np.abs(lags[:3])))
        ref = [s, np.roll(s, 5), np.roll(s, -4)][lead]
        self.assertGreater(np.corrcoef(out, ref)[0, 1], np.corrcoef(seg[lead], ref)[0, 1])

    def test_a_sentence_is_cut_out_and_sent_once(self):
        from pc2.speech.front import BLOCK
        from pc2.speech.ears import Ears

        class Voiced:
            def __call__(self, x):
                return float(np.abs(x).max()) > 0.02

        class Asr:
            def texts(self, x, patience=0):
                return ["带我去鞋区", "带我去斜区"]

        t, got = [0.0], []
        ears = Ears(Asr(), Voiced(), lambda k, **d: got.append((k, d)), clock=lambda: t[0], sync=True)
        quiet = self.rng.standard_normal((4, 16000 * 2)).astype(np.float32) * 0.001
        talk = np.tile(np.sin(np.arange(16000 * 1.5) * 0.2), (4, 1)).astype(np.float32) * 0.1
        x = np.concatenate([quiet, talk, quiet], 1)
        for i in range(x.shape[1] // BLOCK):
            t[0] += 0.03
            ears.feed(x[:, i * BLOCK : (i + 1) * BLOCK], np.zeros(BLOCK, np.float32))
        heard = [d for k, d in got if k == "heard"]
        self.assertEqual(len(heard), 1)
        self.assertEqual(heard[0]["texts"][0], "带我去鞋区")
        self.assertTrue(heard[0]["near"])
        self.assertAlmostEqual(heard[0]["dur"], 1.5 + 0.36 + 0.6, delta=0.3)

    def test_its_own_voice_is_not_a_customer_even_when_the_volume_jumps(self):
        """店员把音量调大，回声一下子消不干净：不能当成有人插话；真有人大声插话要听得出。"""
        from pc2.speech.ears import Ears
        from pc2.speech.front import BLOCK

        class Voiced:
            def __call__(self, x):
                return float(np.sqrt(np.mean(x * x))) > 0.004

        def begins(person):
            rng = np.random.default_rng(3)
            say = np.concatenate([np.concatenate([self.speech(5.0) * 0.5, np.zeros(16000, np.float32)]) for _ in range(6)])
            say = say[: len(say) // BLOCK * BLOCK]
            loud = np.tanh(say * 2) / 2 * np.where(np.arange(len(say)) > 20 * 16000, 2.0, 1.0)
            tail = rng.standard_normal(1600) * np.exp(-np.arange(1600) / 400) * 0.05
            tail[20] = 0.4
            mic = np.stack([np.convolve(loud, np.roll(tail, 3 * c))[: len(say)] for c in range(4)]) + rng.standard_normal((4, len(say))) * 0.002
            at = 31 * 16000
            if person:
                mic[:, at : at + 24000] += self.speech(1.5) * 1.2
            got = []
            ears = Ears(type("NoAsr", (), {"texts": lambda *_: ["停一下"]})(), Voiced(), lambda k, **d: got.append((k, d, i / 16000)), sync=True)
            for i in range(0, len(say), BLOCK):
                ears.feed(mic[:, i : i + BLOCK].astype(np.float32), (say[i : i + BLOCK] * 0.6).astype(np.float32))
            return [t for k, d, t in got if k == "vad" and d.get("on") and d.get("play")]

        self.assertEqual(begins(False), [])
        heard = begins(True)
        self.assertTrue(any(31 <= t <= 32.7 for t in heard), heard)

    def test_pack_recordings_and_synthesis_share_one_loudness(self):
        from pc2.speech.synth import level

        a = level(np.sin(np.arange(8000) * 0.1) * 0.9)
        b = level(np.sin(np.arange(8000) * 0.1) * 0.01)
        self.assertAlmostEqual(float(np.std(a)) / float(np.std(b)), 1.0, delta=0.05)


class Watch(unittest.TestCase):
    """用小脚本冒充子进程，检查看护逻辑。"""

    def child(self, code, **kw):
        from pc2.speech.pipe import Child

        logs = []
        c = Child("t", [sys.executable, "-c", code], log=lambda k, **d: logs.append((k, d)), env={"PYTHONPATH": str(Path(__file__).resolve().parents[1])}, **kw)
        self.addCleanup(lambda: c.stop(0.2))
        return c, logs

    def until(self, c, test, seconds=6):
        end, got = time.monotonic() + seconds, []
        while time.monotonic() < end:
            got += c.poll()
            if test(got):
                return got
            time.sleep(0.02)
        self.fail(f"等不到：{got}")

    ECHO = "from pc2.speech.pipe import Port\np = Port(); print('杂音'); p.send('ready')\nwhile True:\n    m = p.inbox.get()\n    if m['op'] == 'quit': break\n    if m['op'] == 'die': raise SystemExit(3)\n    p.send('echo', x=m['x'])"

    def test_messages_go_both_ways_and_stray_prints_do_not_break_it(self):
        c, _ = self.child(self.ECHO)
        self.until(c, lambda g: c.ready)
        c.send(op="x", x="中文")
        got = self.until(c, lambda g: any(e["type"] == "echo" for e in g))
        self.assertEqual(got[-1]["x"], "中文")

    def test_a_crashed_child_is_reported_and_restarted(self):
        c, logs = self.child(self.ECHO)
        self.until(c, lambda g: c.ready)
        c.send(op="die")
        self.until(c, lambda g: any(e["type"] == "down" for e in g))
        self.until(c, lambda g: c.ready and c.starts == 2, 10)
        self.assertEqual([k for k, _ in logs], ["child_ready", "child_down", "child_ready"])


class Fallback(unittest.TestCase):
    def test_uses_the_robots_own_voice_when_local_speech_is_down(self):
        import tempfile

        from pc2.speech.client import Speech

        class Robot:
            said = []

            def tts(self, text):
                self.said.append(text)

        t = [0.0]
        with tempfile.TemporaryDirectory() as d:
            v = Speech(d, {}, Robot(), clock=lambda: t[0], ears=False, voice=False)
            v.say("您好", 1)
            v.say("请跟我来", 2)
            got = []
            for _ in range(80):
                t[0] += 0.1
                got += [e for e in v.poll() if e["type"] == "spoken"]
            self.assertEqual(Robot.said, ["您好", "请跟我来"])
            self.assertEqual([(e["token"], e["ok"]) for e in got], [(1, True), (2, True)])


if __name__ == "__main__":
    unittest.main()
