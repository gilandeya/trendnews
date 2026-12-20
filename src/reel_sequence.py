"""Local cinematic decisions, projected onto the measured delivery clock."""
from __future__ import annotations

import logging
import math

from PIL import Image, ImageDraw

from . import imaging, reel_map


def atlas(title, cfg):
    """A quiet geographic texture for a missing background. Never infer a route."""
    rc = cfg.path("reel.render")
    w, h = int(rc["width"]), int(rc["height"])
    size = (2*w, h + h//6)
    navy = imaging.hex_rgb(cfg.path("brand.primary_color"))
    img = Image.new("RGB", size, navy)
    draw = ImageDraw.Draw(img)
    if cfg.path("reel.maps.enabled"):
        try:
            countries = reel_map.countries(cfg)
            # Only a country named explicitly in the approved title can anchor the camera.
            named = [c for c in countries.values() if c.get("ar") and reel_map.mentioned(c["ar"], title)]
            lon, lat = named[0]["label"] if len(named) == 1 else (15., 25.)
            scale = w / (60 if len(named) == 1 else 200)
            for country in countries.values():
                for ring in country["rings"]:
                    points = [(round(w + (x-lon)*scale), round(size[1]/2 + (lat-y)*scale)) for x, y in ring]
                    if len(points) >= 3:
                        draw.polygon(points, fill=(37, 62, 88), outline=(60, 84, 107))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logging.getLogger(__name__).warning("Atlas fallback: %s", type(exc).__name__)
    step = max(20, w//9)
    for x in range(0, size[0], step):
        draw.line((x, 0, x, size[1]), fill=(39, 57, 80))
    for y in range(0, size[1], step):
        draw.line((0, y, size[0], y), fill=(39, 57, 80))
    for r in range(step, w, 2*step):
        cy = size[1]//2
        draw.ellipse((w-r, cy-r, w+r, cy+r), outline=(68, 81, 94), width=2)
    return img


def pan(x, speed, room, start):
    """Match initial framing. Ease reversals on the global clock across all cuts."""
    if room <= .5:
        return "0"
    phase = math.acos(min(1., max(-1., 2*x/room-1)))
    return f"{room/2:.5f}*(1+cos({phase:.8f}+{2*speed/room:.9f}*(t+{start:.3f})))"


def assign(members, clips, slot):
    offset = 0.
    for index, _ in members:
        clip = clips[index]
        clip["delivery_slot"] = (slot, offset)
        offset += float(clip["seconds"])


def timeline(kinds, starts, speed, clips, script, metadata):
    """All times are relative to the delivered reel, even after a concat retry."""
    if len(starts) != len(kinds):
        return []
    rows = []
    labels = {"hook": "الافتتاحية", "clash": "الافتتاحية", "narration": "السرد",
              "closing": "سؤال الختام", "question": "السؤال", "outro": "الختام", "panel": "التحليل"}
    def mark(at, kind, label):
        rows.append({"at": round(at / speed, 2), "kind": kind, "label": label})
    panels = set()
    for i, clip in clips.items():
        if not clip.get("delivery_slot"):
            continue
        slot, offset = clip["delivery_slot"]
        if slot >= len(starts):
            continue
        scene = script["scenes"][i]
        at = starts[slot] + offset
        panels.add(slot)
        who = (scene.get("speaker_name") if scene.get("speaker_verified") else None)
        mark(at, "voice" if clip.get("audio_only") else "panel", who or scene.get("channel_display") or "التحليل")
        for cut in clip.get("cinematic_inserts", []):
            label = "خريطة " + cut["source"] if cut["kind"] == "map" else "لقطة من الحدث"
            mark(at + cut["start"], cut["kind"], label)
    for slot, kind in enumerate(kinds):
        if slot not in panels:
            mark(starts[slot], kind, labels.get(kind, "مقطع"))
    for item in metadata.get("visual_marks", []):
        if item["slot"] < len(starts):
            mark(starts[item["slot"]] + item["offset"], item["kind"], item["label"])
    return sorted(rows, key=lambda row: row["at"])


def review_lines(records):
    if not records:
        return []
    lines = ["<details><summary>🎬 توقيت المشاهد في الفيديو</summary>", ""]
    for item in records:
        minute, second = divmod(int(item["at"]), 60)
        label = " ".join(item["label"].split()).replace("<", "‹").replace(">", "›")
        lines.append(f"- `{minute:02d}:{second:02d}` {label}")
    return lines + ["", "</details>", ""]
