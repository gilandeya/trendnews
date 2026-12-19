"""فحص الملف النهائي قبل حفظه واعتماد نتيجة التركيب."""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path


class ReelQualityError(RuntimeError):
    """الملف النهائي غير صالح للاعتماد."""


def inspect_mp4(path: Path, timeout: int) -> dict:
    """يفكّ ffprobe الإطارات عند عدّها، ويبلغ عن أخطاء القراءة حتى لو عاد برمز نجاح."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-err_detect", "explode", "-count_frames",
             "-show_entries", "format=format_name,duration:stream=codec_type,duration,nb_read_frames:"
             "stream_disposition=attached_pic", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReelQualityError(f"تعذّر فحص MP4: {exc}") from exc
    if proc.returncode or proc.stderr.strip():
        detail = " ".join(proc.stderr.split())[-180:]
        raise ReelQualityError(f"تعذّرت قراءة MP4: {detail or proc.returncode}")
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ReelQualityError("تعذّر قراءة بيانات فحص MP4") from exc

    if {"audio", "video"} <= {s.get("codec_type") for s in info.get("streams", [])}:
        info["signals"] = signal_check(path, timeout)
    return info


def _positive(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def validate_mp4(info: dict, *, expect_audio: bool, expected: float | None, tolerance: float,
                 error_short: str) -> float:
    """يعيد مدة الحاوية بعد التحقق من المسارات ومددها قياسًا بمدة الضمّ."""
    container = info.get("format", {})
    if "mp4" not in container.get("format_name", "").split(","):
        raise ReelQualityError("حاوية الريل ليست MP4")
    duration = _positive(container.get("duration"))
    if not duration:
        raise ReelQualityError("مدة MP4 مفقودة أو غير صالحة")

    if expect_audio:
        for end, length in info.get("signals", {}).get("silences", []):
            if length >= min(4.0, duration * 0.95):
                raise ReelQualityError(f"صمت في الصوت النهائي من {max(0, end-length):.2f} إلى {end:.2f} ث")
    measured = duration
    for kind, label in (("video", "صورة"), ("audio", "صوت")):
        if kind == "audio" and not expect_audio:
            continue
        stream_duration = max((
            _positive(s.get("duration")) for s in info.get("streams", [])
            if s.get("codec_type") == kind and _positive(s.get("nb_read_frames"))
            and not s.get("disposition", {}).get("attached_pic")
        ), default=0.0)
        if not stream_duration:
            raise ReelQualityError(f"لا مسار {label} صالح في MP4")
        measured = min(measured, stream_duration)

    if expected and expected - measured > tolerance:
        raise ReelQualityError(error_short.format(actual=round(measured, 1), expected=round(expected, 1)))
    return duration


def delivery_speed(seconds: float, limit: float, fps: float) -> float:
    """Reserve encoder rounding space. Never cut quotes or speed up by more than 5%."""
    if limit <= 0 or seconds <= limit:
        return 1.0
    target = limit - 3 / max(1, fps)
    if target <= 0 or seconds > target * 1.05:
        raise ReelQualityError(f"مدة التركيب {seconds:.2f} ث تتجاوز حد {limit:g} ث حتى مع تسريع 5٪. يلزم اختصار السرد.")
    return seconds / target


def signal_check(path: Path, timeout: int) -> dict:
    """Scan a small image and the mixed soundtrack, without sending media off the runner."""
    try:
        result = subprocess.run([
            "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", "-xerror", "-i", str(path),
            "-map", "0:v:0", "-map", "0:a:0",
            "-vf", "fps=5,scale=160:-2,blackdetect=d=1.2:pic_th=0.99:pix_th=0.035",
            "-af", "silencedetect=noise=-55dB:d=2", "-f", "null", "-",
        ], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReelQualityError("تعذر فحص الصورة والصوت في الملف النهائي") from exc
    if result.returncode:
        raise ReelQualityError("تعذر فك الصورة والصوت في الملف النهائي")
    black = re.search(r"black_start:([\d.]+) black_end:([\d.]+)", result.stderr)
    if black:
        raise ReelQualityError(f"شاشة سوداء من {black[1]} إلى {black[2]} ث")
    pauses = [(float(a), float(b)) for a, b in re.findall(
        r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", result.stderr)]
    return {"silences": pauses}


def speech_level(path: Path, timeout: int) -> float | None:
    """Measure the joined dialogue before music or effects can conceal silence."""
    try:
        proc = subprocess.run([
            "ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-vn",
            "-af", "ebur128=framelog=verbose", "-f", "null", "-",
        ], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"I:\s*(-?\d+(?:\.\d+)?) LUFS", proc.stderr)
    return float(match[1]) if match and not proc.returncode else None
