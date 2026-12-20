"""Visual inserts for analysis panels. No new media searches or model calls."""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path

from . import reel_map
from .config import Config

log = logging.getLogger("trendnews")


def _words(text):
    return re.findall(r"\w+", reel_map.norm(text))


def _locations(text, cfg):
    if not cfg.path("reel.maps.enabled") or not cfg.path("reel.maps.auto_detect.enabled"):
        return []
    # Avoid the paid place classifier here. Keep only exact country names and
    # long curated landmarks. Never infer routes or ambiguous city names.
    spec = reel_map.detect(text, cfg) or {}
    curated = {reel_map.norm(p["ar"]) for p in cfg.path("reel.maps.extra_places", [])
               if len(reel_map.compact(p["ar"])) >= 7}
    found = []
    words = text.split()
    for kind in ("countries", "places"):
        for name in spec.get(kind, []):
            if kind == "places" and reel_map.norm(name) not in curated:
                continue
            for k in range(len(words)):
                part = " ".join(words[k:k + len(name.split())])
                if reel_map.mentioned(name, part):
                    # Ambiguous country names may be ordinary verbs or nouns.
                    if reel_map.norm(name) == "عمان" and (k == 0 or reel_map.norm(words[k - 1]) != "سلطنه"):
                        continue  # Amman and Oman are written alike without diacritics.
                    if reel_map.norm(name) in {"قطر", "مالي", "مصر"}:
                        if k == 0 or reel_map.norm(words[k - 1]) not in {
                            "في", "الي", "من", "حدود", "دوله", "سلطنه", "جمهوريه", "داخل"
                        }:
                            continue
                    if (k, kind, name) not in found:
                        found.append((k, kind, name))
    return found


def _uncertain(text):
    """Do not illustrate denials, hypotheticals or archival references as live events."""
    if any(mark in text for mark in ("؟", "?")):
        return True
    return any(re.fullmatch(
        r"[وف]?(?:لا|لم|لن|ليس[توا]*|دون|غير|نفي|ينفي|نفت|تكذيب|نسب|اشاعه|مزعومه?|"
        r"لو|اذا|قد|ربما|احتمال|محتمل[ه]?|يتوقع|متوقعه?|هل|افتراضيه?|محاكاه|ارشيف|ارشيفيه?|قديمه?)",
        word) for word in _words(text))


def _footage(text, scene_broll, used):
    """Reuse an assigned event shot only on a specific matching phrase."""
    tokens = text.split()
    words = [_words(word) for word in tokens]
    for entries in scene_broll.values():
        for item in entries:
            win = item.get("win") or {}
            vid = win.get("video_id")
            if not vid or vid in used or win.get("fallback") or not win.get("channel"):
                continue
            if (not item.get("clip") or not Path(item["clip"]).is_file()
                    or win.get("archive") or _uncertain(win.get("desc") or "")):
                continue
            try:
                start, end = float(win["start"]), float(win["end"])
                offset = start - float(item.get("wstart", 0))
            except (KeyError, TypeError, ValueError):
                continue
            if not (math.isfinite(end) and math.isfinite(offset) and offset >= 0 and end - start >= 3):
                continue
            desc = " " + " ".join(_words(win.get("desc", ""))) + " "
            for k in range(len(words) - 2):
                phrase = [x for word in words[k:k + 3] for x in word]
                if (len(phrase) == 3 and min(map(len, phrase)) >= 4
                        and " " + " ".join(phrase) + " " in desc
                        and not _uncertain(" ".join(tokens[max(0, k-7):k+8]))):
                    yield k, item


def _choices(text, times, seconds, scene_broll, used, cfg):
    """Prefer grounded event shots, then maps showing nearby mentions together."""
    # Leave both the introduction and a return to the speaker on screen.
    def window(k, length):
        t = times[k]
        start = max(3., min(t - .8, seconds - 1.4 - length))
        if start + .1 <= t <= start + length - .25:
            return round(start, 3), round(start + length, 3)
        return None

    for k, item in _footage(text, scene_broll, used):
        span = window(k, 3.)
        if span:
            yield span, "footage", item
    locations = _locations(text, cfg)
    choices = []
    for k, _, _ in locations:
        span = window(k, min(4., seconds * .33))
        if not span:
            continue
        selected = {(kind, name) for i, kind, name in locations if span[0] <= times[i] < span[1] - .2}
        spec = {key: sorted(n for kind, n in selected if kind == key) for key in ("countries", "places")}
        resolved, _ = reel_map.resolve(spec, text, cfg)
        if resolved and reel_map.summary(resolved, cfg) not in used:
            choices.append((len(selected), span, resolved))
    for _, span, resolved in sorted(choices, key=lambda row: (-row[0], row[1])):
        yield span, "map", resolved


def _plans(text, times, seconds, scene_broll, used, cfg):
    """Separate cuts with an uninterrupted view of the guest. Keep most of the interview visible."""
    if (seconds < 10 or not math.isfinite(seconds) or len(times) != len(text.split())
            or any(not 0 <= t < seconds for t in times) or list(times) != sorted(times)):
        return []
    limit = min(int(cfg.path("reel.render.cinematic.max_inserts", 3)), int(seconds // 9))
    gap = max(2., float(cfg.path("reel.render.cinematic.minimum_guest_gap", 3.)))
    chosen = []
    seen = set(used)
    for span, kind, data in _choices(text, times, seconds, scene_broll, used, cfg):
        if len(chosen) >= limit:
            break
        if any(span[0] < b + gap and span[1] > a - gap for (a, b), _, _ in chosen):
            continue
        source = data["win"]["video_id"] if kind == "footage" else reel_map.summary(data, cfg)
        if source in seen:
            continue
        seen.add(source)
        chosen.append((span, kind, data))
    return sorted(chosen, key=lambda row: row[0])


def _plan(text, times, seconds, scene_broll, used, cfg):
    return next(iter(_plans(text, times, seconds, scene_broll, used, cfg)), None)


def _prepare(plan, text, frame, cfg, deps, tmp, idx):
    (a, b), kind, data = plan
    _, _, w, h = frame
    rc = cfg.path("reel.render")
    dest = tmp / f"guest_insert_{idx}.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if kind == "map":
        # Compose for the actual speaker panel so labels stay above the subtitles.
        mc = dict(cfg.path("reel.maps"), focus=dict(x0=int(.14*w), x1=int(.86*w), y0=int(.17*h), y1=int(.62*h)),
                  text_shade=dict(cfg.path("reel.maps.text_shade"), from_y=int(.67*h), to_y=int(.82*h)))
        local = Config(cfg, reel=dict(cfg.path("reel"), maps=mc, render=dict(rc, width=w, height=h)))
        frames = reel_map.render(data, b-a, local, tmp, f"guest_{idx}", sentence=text)
        listing = tmp / f"guest_insert_{idx}.txt"
        listing.write_text("".join(f"file '{p.name}'\nduration {d:.6f}\n" for p, d in frames)
                           + f"file '{frames[-1][0].name}'\n", encoding="utf-8")
        cmd += ["-f", "concat", "-i", str(listing)]
        vf = "null"
        source = reel_map.summary(data, cfg)
    else:
        win = data["win"]
        source = win["video_id"]
        cmd += ["-ss", str(float(win["start"]) - data["wstart"]), "-i", str(data["clip"])]
        vf = f"{data['cexpr']},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    deps.run(cmd + ["-vf", f"{vf},fps={rc['fps']},setsar=1,format=yuv420p", "-t", f"{b-a:.3f}", "-an",
                    "-c:v", "libx264", "-preset", str(rc.get("preset", "veryfast")), "-crf", str(rc.get("crf", 22)),
                    str(dest)])
    if not dest.is_file() or dest.stat().st_size < 1024:
        raise ValueError("empty insert")
    probe = getattr(deps, "probe", None)
    if probe and (probe(dest) or 0) < b - a - .15:
        raise ValueError("truncated insert")
    return {"kind": kind, "source": source, "start": a, "end": b, "file": str(dest)}


def direct(script, clips, scene_broll, cfg, deps, tmp, notes, meta, quote_word_times, frame):
    """Prepare optional visuals without changing the guest audio or the approved words."""
    used = set()
    for i, clip in clips.items():
        clip.pop("cinematic_insert", None)
        clip.pop("cinematic_inserts", None)
        if not cfg.path("reel.render.cinematic.enabled") or clip.get("audio_only"):
            continue
        try:
            scene = script["scenes"][i]
            text = clip.get("display_text") or scene.get("quote_arabic") or ""
            sec = float(clip["seconds"])
            if scene.get("kind") != "clip" or scene.get("role") == "context" or sec < 10 or not text.strip():
                continue
            times = quote_word_times(len(text.split()), sec, clip.get("segs") or [], clip.get("wstart", 0.), cfg)
            plans = _plans(text, times, sec, scene_broll, used, cfg)
        except Exception as exc:
            log.warning("Skipping guest visuals %s (%s)", i, type(exc).__name__)
            continue
        for number, plan in enumerate(plans):
            # Map tours use the text inside this interval, not the whole answer.
            a, b = plan[0]
            excerpt = " ".join(word for word, t in zip(text.split(), times) if a <= t < b)
            try:
                info = _prepare(plan, excerpt, frame, cfg, deps, tmp, f"{i}_{number}")
            except Exception as exc:  # a corrupt optional cut never discards another one
                log.warning("Skipping guest insert %s/%s (%s)", i, number, type(exc).__name__)
                continue
            used.add(info["source"])
            clip.setdefault("cinematic_insert", info)
            clip.setdefault("cinematic_inserts", []).append(info)
            if meta is not None:
                record = dict(scene=i, **{k: v for k, v in info.items() if k != "file"})
                if info["kind"] == "footage":
                    win = plan[2]["win"]
                    record.update(channel=win["channel"], source_start=win["start"])
                meta.setdefault("cinematic_inserts", []).append(record)
            if notes is not None:
                what = "خريطة " + info["source"] if info["kind"] == "map" else "لقطة من " + plan[2]["win"]["channel"]
                notes.append(f"🎬 {what} أثناء حديث {scene.get('channel_display') or i} ({a:.1f}–{b:.1f} ث من بداية المداخلة).")


def _inserts(clip):
    first = clip.get("cinematic_insert")
    return clip.get("cinematic_inserts") or ([first] if first else [])


def overlay(vg, add, cur, members, clips, starts, frame, cfg):
    """Dissolve over the guest only, before drawing the translation and ID."""
    x, y, w, h = frame
    for k, (i, _) in enumerate(members):
        for j, info in enumerate(_inserts(clips[i])):
            tag = f"{k}_{j}"
            a = starts[k] + info["start"]
            b = starts[k] + info["end"]
            fi = add("-i", info["file"])
            vg.append(f"[{fi}:v]scale={w}:{h},format=rgba,fade=t=in:d=0.22:alpha=1,"
                      f"fade=t=out:st={b-a-.22:.3f}:d=0.22:alpha=1,setpts=PTS-STARTPTS+{a:.3f}/TB[insert{tag}];"
                      f"[{cur}][insert{tag}]overlay={x}:{y}:eof_action=pass:enable='between(t,{a:.3f},{b:.3f})'[guest{tag}]")
            cur = f"guest{tag}"
    return cur


def exclude_cutaway(lost, clip, cfg):
    """Subtract planned absence only. Keep sustained face loss on either side."""
    threshold = float(cfg.path("reel.render.crop.frame_check.lost_seconds", 1.))
    for info in _inserts(clip):
        lost = [[a, b] for lo, hi in lost
                for a, b in ((lo, min(hi, info["start"])), (max(lo, info["end"]), hi))
                if b > a and b - a >= threshold]
    return lost
