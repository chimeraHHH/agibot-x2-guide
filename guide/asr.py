"""Optional offline Chinese transcription. The HTTP process never loads ML dependencies."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading

from .data import ROOT, require

PYTHON = ROOT / ".local/speech/bin/python"
LIMIT = 4 * 1024 * 1024
DOMAIN_HINT = "以下为简体中文女装门店对话。附近、营业、面试、试穿、尺码、颜色、品牌、店员、收银台。"
_GATE = threading.Lock()


def container(data):
    require(44 <= len(data) <= LIMIT, "音频文件无效或超过 4 MiB")
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"FORM" and data[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    raise ValueError("请使用 WAV 或 AIFF 音频")


def recognize(data):
    """Pass only audio bytes to a single short-lived worker. Never submit an event."""
    container(data)
    require(PYTHON.is_file(), "请先配置本地语音环境")
    if not _GATE.acquire(blocking=False):
        raise ValueError("请等待当前语音识别完成")
    try:
        result = subprocess.run(
            [str(PYTHON), "-m", "guide.asr"],
            cwd=ROOT,
            env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONIOENCODING": "utf-8"},
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=40,
            check=False,
        )
        text = result.stdout.decode().strip()
        require(
            result.returncode == 0 and 0 < len(text) <= 320,
            "无法识别。请检查本机模型，选用 30 秒内的清晰 PCM 语音",
        )
        return text
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("本机语音识别未能完成") from exc
    finally:
        _GATE.release()


def load_model():
    from faster_whisper import WhisperModel

    return WhisperModel(
        "base", device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
    )


def transcript(model, data):
    import av
    from faster_whisper.audio import decode_audio

    f = io.BytesIO(data)
    with av.open(f, mode="r", format=container(data)) as file:
        stream = file.streams.audio[0]
        require(
            stream.codec_context.name
            in ("pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_f32le")
            and 1 <= stream.codec_context.channels <= 2
            and 8000 <= stream.rate <= 96000,
            "不支持的音频编码",
        )
        require(
            stream.duration is not None and 0 < stream.duration * stream.time_base <= 30,
            "音频时长不符",
        )
    samples = decode_audio(io.BytesIO(data), sampling_rate=16000)
    require(1600 <= len(samples) <= 480000 and abs(samples).max() > 0.001, "音频过短、过长或无声")
    segments, _ = model.transcribe(samples, language="zh", initial_prompt=DOMAIN_HINT, beam_size=3)
    text = "".join(s.text for s in segments).strip()
    require(0 < len(text) <= 320, "未识别到有效语句")
    return text


if __name__ == "__main__":
    print(transcript(load_model(), sys.stdin.buffer.read(LIMIT + 1)))
