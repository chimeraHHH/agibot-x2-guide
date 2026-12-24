"""语音自检：不用麦克风和喇叭，自己合成几句再自己听，看模型好不好、在这台机器上有多快。

python3 -m pc2.speech.check [--home ~/x2shop] [--json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from ..brain.fuzzy import syllables
from ..brain.text import clean
from ..home import where
from .ears import Asr, Vad, loudness
from .synth import RATE, Synth

SAY = (
    "欢迎光临，想看衣服、问路，还是找店员？",
    "帮我找一件一千以内的大衣，要显瘦一点的。",
    "卫生间在哪里？",
    "驼色双面呢大衣还有中码吗？",
    "麻烦带我去鞋区看一下。",
    "这两款哪个更保暖？",
)
LIKE = 0.8  # 读音相似度低于这个值算没听对


def like(a, b) -> float:
    return SequenceMatcher(None, syllables(clean(a)), syllables(clean(b)), autojunk=False).ratio()


def run(home, threads=3) -> dict:
    models, t = Path(home) / "models", time.monotonic()
    asr = Asr(models, threads)
    vad = Vad(models / "vad" / "silero_vad.onnx")
    out = {"load_asr": round(time.monotonic() - t, 1), "engines": [n for n, _ in asr.engines], "rows": []}
    with tempfile.TemporaryDirectory() as tmp:  # 不读缓存，量的是真实合成速度
        t = time.monotonic()
        synth = Synth(models, tmp, threads=threads)
        synth.load()
        out["load_tts"] = round(time.monotonic() - t, 1)
        for text in SAY:
            t = time.monotonic()
            pcm = synth.get(text)
            made, x = time.monotonic() - t, loudness(pcm.astype(np.float32) / 32768)
            t = time.monotonic()
            heard = asr.texts(x, patience=5)
            took = time.monotonic() - t
            voiced = sum(vad(x[i : i + 512]) for i in range(0, len(x) - 512, 512)) * 512 / len(x)
            out["rows"].append({"text": text, "audio": round(len(pcm) / RATE, 2), "tts": round(made, 2), "asr": round(took, 2), "heard": heard, "like": round(max(like(text, h) for h in heard), 2), "voiced": round(voiced, 2)})
    rows = out["rows"]
    out["tts_rtf"] = round(sum(r["tts"] for r in rows) / sum(r["audio"] for r in rows), 3)
    out["asr_rtf"] = round(sum(r["asr"] for r in rows) / sum(r["audio"] for r in rows), 3)
    out["asr_median"] = round(statistics.median(r["asr"] for r in rows), 2)
    out["memory_mb"] = memory()
    out["ok"] = len(out["engines"]) == 2 and all(r["like"] >= LIKE and r["voiced"] > 0.3 for r in rows)
    return out


def memory():
    try:
        return round(int(Path("/proc/self/status").read_text().split("VmRSS:")[1].split()[0]) / 1024)
    except (OSError, IndexError):
        return None


def text(r) -> str:
    lines = [f"模型载入：识别 {r['load_asr']} 秒，合成 {r['load_tts']} 秒，共占内存 {r['memory_mb']} MB"]
    for x in r["rows"]:
        lines.append(f"  {'✓' if x['like'] >= LIKE else '✗'} {x['text']}　{x['audio']} 秒的话：合成 {x['tts']} 秒，识别 {x['asr']} 秒　听成：{' / '.join(x['heard'])}")
    lines.append(f"识别一句的中位时间 {r['asr_median']} 秒，合成速度是实时的 {1 / max(r['tts_rtf'], 1e-3):.0f} 倍")
    if r["asr_median"] > 0.8:
        lines.append("! 识别偏慢，顾客说完要等。看看机器人上有没有别的程序在占处理器")
    lines.append("语音模型正常。麦克风和喇叭要在店员台“现场调试 → 听力测试”里试" if r["ok"] else "✗ 有句子没听对或模型不全，重新运行 ./x2 install")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--home")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = run(where(a.home), a.threads)
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else text(r))
    raise SystemExit(0 if r["ok"] else 1)


if __name__ == "__main__":
    main()
