"""فحص الملف النهائي قبل حفظه واعتماد نتيجة التركيب."""
from __future__ import annotations

import json
import math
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
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ReelQualityError("تعذّر قراءة بيانات فحص MP4") from exc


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
