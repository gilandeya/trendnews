"""Visual inserts for analysis panels. No new media searches or model calls."""
from __future__ import annotations

import logging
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
                if reel_map.mentioned(name, part) and name not in [item[2] for item in found]:
                    found.append((k, kind, name))
                    break
    return found


def _footage(text, scene_broll, used):
    """Reuse an assigned event shot only on a specific matching phrase."""
    words = [_words(word) for word in text.split()]
    for entries in scene_broll.values():
        for item in entries:
            win = item.get("win") or {}
            vid = win.get("video_id")
            if not vid or vid in used or win.get("fallback") or not win.get("channel"):
                continue
            if (float(win.get("end") or 0) - float(win.get("start") or 0) < 3
                    or not item.get("clip") or not Path(item["clip"]).is_file()):
                continue
            desc = " " + " ".join(_words(win.get("desc", ""))) + " "
            for k in range(len(words) - 2):
                phrase = [x for word in words[k:k + 3] for x in word]
                if (len(phrase) == 3 and min(map(len, phrase)) >= 4
                        and " " + " ".join(phrase) + " " in desc):
                    yield k, item


def _plan(text, times, seconds, scene_broll, used, cfg):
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
            return span, "footage", item
    locations = _locations(text, cfg)
    choices = []
    for k, _, _ in locations:
        span = window(k, min(4., seconds * .33))
        if not span:
            continue
        selected = [(kind, name) for i, kind, name in locations if span[0] <= times[i] < span[1]]
        spec = {key: [n for kind, n in selected if kind == key] for key in ("countries", "places")}
        resolved, _ = reel_map.resolve(spec, text, cfg)
        if resolved and reel_map.summary(resolved, cfg) not in used:
            choices.append((len(selected), span, resolved))
    if choices:
        _, span, resolved = max(choices, key=lambda row: row[0])
        return span, "map", resolved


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
    """One optional insert per long interview, never on audio cards or context."""
    used = set()
    for i, clip in clips.items():
        clip.pop("cinematic_insert", None)
        if not cfg.path("reel.render.cinematic.enabled") or clip.get("audio_only"):
            continue
        try:
            scene = script["scenes"][i]
            text = clip.get("display_text") or scene.get("quote_arabic") or ""
            sec = float(clip["seconds"])
            if scene.get("kind") != "clip" or scene.get("role") == "context" or sec < 10 or not text.strip():
                continue
            times = quote_word_times(len(text.split()), sec, clip.get("segs") or [], clip.get("wstart", 0.), cfg)
            plan = _plan(text, times, sec, scene_broll, used, cfg)
            if not plan:
                continue
            info = _prepare(plan, text, frame, cfg, deps, tmp, i)
            used.add(info["source"])
            clip["cinematic_insert"] = info
            if meta is not None:
                meta.setdefault("cinematic_inserts", []).append(dict(scene=i, **{k: v for k, v in info.items() if k != "file"}))
            if notes is not None:
                what = "خريطة " + info["source"] if info["kind"] == "map" else "لقطة من " + plan[2]["win"]["channel"]
                notes.append(f"🎬 {what} أثناء حديث {scene.get('channel_display') or i} ({info['start']:.1f}–{info['end']:.1f} ث).")
        except Exception as exc:  # optional visual, keep the original interview
            log.warning("Skipping guest insert %s (%s)", i, type(exc).__name__)


def overlay(vg, add, cur, members, clips, starts, frame, cfg):
    """Dissolve over the guest only, before drawing the translation and ID."""
    x, y, w, h = frame
    for k, (i, _) in enumerate(members):
        info = clips[i].get("cinematic_insert")
        if not info:
            continue
        a = starts[k] + info["start"]
        b = starts[k] + info["end"]
        fi = add("-i", info["file"])
        vg.append(f"[{fi}:v]scale={w}:{h},format=rgba,fade=t=in:d=0.22:alpha=1,"
                  f"fade=t=out:st={b-a-.22:.3f}:d=0.22:alpha=1,setpts=PTS-STARTPTS+{a:.3f}/TB[insert{k}];"
                  f"[{cur}][insert{k}]overlay={x}:{y}:eof_action=pass:enable='between(t,{a:.3f},{b:.3f})'[guest{k}]")
        cur = f"guest{k}"
    return cur


def exclude_cutaway(lost, clip, cfg):
    """Subtract planned absence only. Keep sustained face loss on either side."""
    info = clip.get("cinematic_insert")
    if not info:
        return lost
    threshold = float(cfg.path("reel.render.crop.frame_check.lost_seconds", 1.))
    return [[a, b] for lo, hi in lost
            for a, b in ((lo, min(hi, info["start"])), (max(lo, info["end"]), hi))
            if b-a >= threshold]
