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
             "-show_entries", "format=format_name,duration:stream=codec_type,start_time,duration,nb_read_frames:"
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
            # Detect black on the full frame. Monitor motion away from the
            # moving captions, background, logo and lower third.
            "-vf", "fps=5,scale=160:-2,blackdetect=d=1.2:pic_th=0.99:pix_th=0.035,"
                   "crop=iw*.52:ih*.28:iw*.24:ih*.20,freezedetect=n=-50dB:d=3",
            "-af", "silencedetect=noise=-55dB:d=2,ebur128=peak=true:framelog=verbose",
            "-f", "null", "-",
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
    signals = {"silences": pauses, "freezes": []}
    start = None
    for event, value in re.findall(r"lavfi\.freezedetect\.freeze_(start|end):\s*([\d.]+)", result.stderr):
        if event == "start":
            start = float(value)
        elif start is not None:
            signals["freezes"].append((start, float(value)))
            start = None
    if start is not None:
        signals["freezes"].append((start, None))  # unresolved interval ends at EOF
    for key, pattern in (("lufs", r"I:\s*(-?[\d.]+) LUFS"), ("true_peak", r"Peak:\s*(-?[\d.]+) dBFS")):
        if match := re.search(pattern, result.stderr):
            signals[key] = float(match[1])
    return signals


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


def _moving_windows(kinds, starts, speed, clips):
    """Project spoken footage to output time, excluding planned holds and cutaways."""
    for clip in clips.values():
        if clip.get("audio_only") or clip.get("contained_portrait") or not clip.get("delivery_slot"):
            continue
        index, offset = clip["delivery_slot"]
        if not 0 <= index < min(len(kinds), len(starts)) or kinds[index] != "panel":
            continue
        origin = starts[index] + offset
        freeze = clip.get("freeze") or {}
        cursor = float(freeze.get("pre", 0))
        stop = float(clip["seconds"]) - float(freeze.get("post", 0))
        inserts = clip.get("cinematic_inserts") or ([clip["cinematic_insert"]] if clip.get("cinematic_insert") else [])
        for shot in sorted(inserts, key=lambda cut: cut["start"]):
            if cursor < min(stop, shot["start"]):
                yield (origin + cursor) / speed, (origin + min(stop, shot["start"])) / speed
            cursor = max(cursor, shot["end"])
        if cursor < stop:
            yield (origin + cursor) / speed, (origin + stop) / speed


def delivery_checks(info, cfg, kinds, starts, speed, clips) -> list[str]:
    """Reject broken track clocks. Report ambiguous stillness and mix levels for review."""
    rc = cfg.path("reel.render")
    signals = info.get("signals", {})
    notes = []
    tracks = {}
    for stream in info.get("streams", []):
        if stream.get("disposition", {}).get("attached_pic") or not _positive(stream.get("nb_read_frames")):
            continue
        try:
            start = float(stream["start_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(start) and (length := _positive(stream.get("duration"))):
            tracks.setdefault(stream["codec_type"], (start, start + length))
    if "video" in tracks and "audio" in tracks:
        for idx, side in enumerate(("بداية", "نهاية")):
            video, audio = tracks["video"][idx], tracks["audio"][idx]
            diff = abs(video - audio)
            msg = f"فرق توقيت {side} المسارين، الصورة {video:.2f} ث والصوت {audio:.2f} ث."
            if diff > float(rc.get("duration_tolerance", 1.5)):
                raise ReelQualityError(msg)
            if diff > max(.12, 3 / float(rc["fps"])):
                notes.append(f"⏱️ {msg}")
    target = rc.get("loudness") or {}
    level = signals.get("lufs")
    if level is not None and "target_lufs" in target and abs(level - float(target["target_lufs"])) > 3:
        notes.append(f"🔈 جهارة المزيج {level:g} LUFS، الهدف {target['target_lufs']} LUFS.")
    peak = signals.get("true_peak")
    if peak is not None and peak >= 0:
        notes.append(f"🔊 الذروة {peak:g} dBTP. راجع احتمال تشوّه الصوت بعد الترميز.")
    for lo, hi in _moving_windows(kinds, starts, speed, clips):
        for start, end in signals.get("freezes", []):
            a, b = max(start, lo), min(end if end is not None else hi, hi)
            if b - a >= 3:
                notes.append(f"🎥 راجع ثبات صورة المتحدث من {a:.1f} إلى {b:.1f} ث في الملف النهائي.")
    return notes
