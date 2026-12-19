"""Local shot decisions. A missing coordinate must never select another guest."""
from __future__ import annotations

from statistics import median


def split_focus(group, follow):
    """Require a stable vertical pane and an identified face in repeated observations."""
    if len(group) < max(2, int(follow.get("confirm_samples", 2))):
        return None
    if group[-1][0] - group[0][0] < float(follow.get("confirm_seconds", .6)):
        return None
    bounds, centers = [], []
    for _, row in group:
        if row["speaker_visible"] != "split":
            return None
        left, x, right = (row.get(k) for k in ("pane_left", "center_x", "pane_right"))
        if not all(type(v) in (float, int) and 0 <= v <= 1 for v in (left, x, right)):
            return None
        if not (0.2 <= right - left <= 0.66 and left + .07 < x < right - .07):
            return None
        bounds.append((left, right))
        centers.append(x)
    left, right = max(v[0] for v in bounds), min(v[1] for v in bounds)
    if any(l < left - .04 or r > right + .04 for l, r in bounds):
        return None
    if max(centers) - min(centers) > float(follow.get("deadzone", .15)):
        return None
    if left + .07 >= min(centers) or max(centers) >= right - .07:
        return None
    return round(median(centers), 4), round(left, 4), round(right, 4)


def split_filter(src, dest, shot, full):
    """Crop the verified pane, then fit it without losing its top or bottom."""
    _, _, _, left, right = shot
    return (f"[{src}]crop=w='trunc(iw*{right-left:.5f}/2)*2':h=ih:"
            f"x='ceil(iw*{left}/2)*2':y=0,{full}[{dest}]")


def recover_shots(clip, start, times, boxes, frame, cfg, lost_spans):
    """A prolonged face loss only invalidates that shot, never the whole interview."""
    failed = []
    for shot in clip.get("speaker_shots") or []:
        lo, hi = shot[:2]
        ids = [k for k, t in enumerate(times) if lo <= t - start < hi]
        if lost_spans([times[k] - start for k in ids], [boxes[k] for k in ids], *frame[2:], cfg):
            failed.append(shot)
    return failed


def portrait_filter(width, height, fps, seconds, card):
    """Move the contained image on its own canvas. Never magnify the speaker past the edges."""
    # The card has generous padding. Use an inward zoom for the portrait to preserve the photo.
    if card:
        zoom = "1.025-0.025*cos(on*2*PI/" + str(fps) + ")"
        return (f"zoompan=z='{zoom}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:"
                f"s={width}x{height}:fps={fps},setsar=1,format=yuv420p")
    return (f"scale=w='trunc(iw*(0.96+0.04*min(t/{max(seconds, .1):.4f},1))/2)*2':"
            f"h=-2:eval=frame,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:eval=frame,"
            f"setsar=1,fps={fps},format=yuv420p")
