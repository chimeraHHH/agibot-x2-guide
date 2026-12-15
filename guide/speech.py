"""Optional macOS speech regression. File synthesis only. No microphone or speaker use."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from .asr import DOMAIN_HINT, load_model
from .asr import transcript as transcribe
from .data import ROOT
from .engine import Engine, now
from .llm_bench import condition
from .replay import verify_export
from .runtime import interpreter

# Cases use spoken Mandarin and test the action, not an exact ASR transcript.
TRIALS = [
    ("请问附近哪里可以吃饭？", {"topic": "food"}),
    ("请问你们晚上几点关门？", {"topic": "hours"}),
    ("请问洗手间怎么走？", {"topic": "wc"}),
    (
        "我想找件面试穿的深色外套，一千元以内。",
        {"kind": "clarify", "slots": {"budget": 1000, "category": "外套", "color": "深色"}},
    ),
    ("我平常穿中码。", {"skus": ["C01", "C02"]}),
    ("请问这两件衣服差多少钱？", {"kind": "compare", "difference": 60}),
    ("我要便宜的那件。", {"skus": ["C01"]}),
    ("请帮我找店员。", {"kind": "ticket", "status": "pending"}),
]


def speak(text, file):
    subprocess.run(
        ["/usr/bin/say", "-v", "Tingting", "-r", "168", "-o", str(file), text],
        check=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    if not file.exists() or file.stat().st_size < 500:
        raise RuntimeError("合成音频为空")


def main():
    parser = argparse.ArgumentParser(
        description="中文合成语音文件 → Whisper → 导购会话 → 中文合成音频"
    )
    parser.add_argument("--out", default=str(ROOT / "artifacts/speech"))
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(exist_ok=True, parents=True)
    nlu = interpreter()
    if not nlu or not nlu.health()["ready"]:
        raise SystemExit("本机大模型未启动")
    if sys.platform != "darwin":
        raise SystemExit("该项需 macOS say 与本机中文音色")
    model = load_model()
    rows = []
    with closing(Engine(interpreter=nlu)) as e:
        for i, (script, expected) in enumerate(TRIALS, 1):
            audio = out / f"{i:02d}-input.aiff"
            reply = out / f"{i:02d}-answer.aiff"
            speak(script, audio)
            start = time.perf_counter()
            transcript = transcribe(model, audio.read_bytes())
            asr = time.perf_counter()
            result = e.dispatch({"cmd": "say", "text": transcript})
            parsed = time.perf_counter()
            speak(result["text"], reply)
            complete = time.perf_counter()
            ok = (
                condition(expected, result, e.snapshot()["state"])
                and result.get("llm", {}).get("status") != "fallback"
            )
            row = {
                "index": i,
                "input": script,
                "transcript": transcript,
                "expected": expected,
                "asr_ms": round(1000 * (asr - start), 1),
                "dialogue_ms": round(1000 * (parsed - asr), 1),
                "tts_file_ms": round(1000 * (complete - parsed), 1),
                "passed": ok,
                "result": result,
                "input_file": audio.name,
                "output_file": reply.name,
            }
            rows.append(row)
            print(i, transcript, result["kind"], "OK" if ok else "MISS", flush=True)
        record = e.export()
        verify_export(record)
        (out / "events.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8"
        )
    (out / "results.json").write_text(
        json.dumps(
            {
                "at": now(),
                "mode": "synthetic-speech",
                "voice": "Tingting",
                "asr": "faster-whisper base",
                "asr_hint": DOMAIN_HINT,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf8",
    )
    report = [
        "# 中文合成语音联测",
        "",
        "macOS Tingting 合成顾客音频，用本机 faster-whisper base 转写，将识别结果交给导购系统，再合成回复文件。未采集真人音频或测试扬声器。这里只判断业务结果，允许转写用词和标点不同。",
        "",
        "| 合成输入 | 识别结果 | 业务响应 | 检查 |",
        "|---|---|---|---|",
    ]
    for row in rows:
        report.append(
            f"| [{row['input']}]({row['input_file']}) | {row['transcript']} | [{row['result']['kind']}]({row['output_file']}) | {'通过' if row['passed'] else '未通过'} |"
        )
    report += [
        "",
        f"满足预设业务断言 {sum(int(r['passed']) for r in rows)}/{len(rows)} 项。计时详见 [结果](results.json)，语音文件生成时间不能作为首音延迟。",
    ]
    (out / "report.md").write_text("\n".join(report) + "\n", encoding="utf8")
    if not all(r["passed"] for r in rows):
        raise SystemExit("有语音用例未通过，详见 report.md")


if __name__ == "__main__":
    main()
