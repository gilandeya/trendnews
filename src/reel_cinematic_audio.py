"""Local dialogue-first mix. Timings are pre-retime seconds of the actual join."""
from __future__ import annotations

from .config import Config


def quiet_closing(cfg):
    """Keep the entire spoken question. Shorten only the unscored end card."""
    rc = cfg.path("reel.render")
    cl = rc["closing"]
    caps = {"question_tail": .2, "info_in": .2, "info_hold": 1., "info_out": .4}
    closing = {**cl, **{k: min(float(cl[k]), cap) for k, cap in caps.items()}}
    return Config({**cfg, "reel": dict(cfg["reel"], render=dict(rc, closing=closing))})


def movement_cues(events: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """One soft movement per handoff. Prefer the opening over a nearby exit."""
    chosen = []
    for t, effect in sorted(events):
        if effect not in {"enter", "exit"}:
            continue
        if chosen and t - chosen[-1][0] < .8:
            if chosen[-1][1] == "exit" and effect == "enter":
                chosen[-1] = (t, effect)
            continue
        chosen.append((t, effect))
    return chosen


def speech_edges(seconds: float, cfg) -> str:
    """Remove discontinuities at hard source cuts without shifting or overlapping words."""
    if not cfg.path("reel.render.cinematic.enabled") or seconds < .04:
        return ""
    return f"afade=t=in:d=0.008,afade=t=out:st={seconds - .008:.3f}:d=0.008,"


def music_envelope(kinds: list[str], starts: list[float]) -> str:
    """Smooth gain ramps under dialogue, layered with the existing sidechain and fades.

    The configured bed is the ceiling, including during gaps in speech. Gains are
    linear. Keep the strongest attenuation for the final question.
    """
    levels = {"hook": .90, "clash": .90, "narration": .68, "panel": .50,
              "clip": .50, "cold_open_clip": .50, "closing": .36, "question": .36, "outro": .36}
    if not kinds or len(kinds) != len(starts):
        return ""
    previous = levels.get(kinds[0], .68)
    expr = f"{previous:.2f}"
    for i in range(1, len(kinds)):
        level = levels.get(kinds[i], .68)
        if level == previous:
            continue
        # Finish before the next cue, even for short clips.
        span = min(.65, starts[i + 1] - starts[i]) if i + 1 < len(starts) else .65
        if span <= 0:
            continue
        expr += f"{level - previous:+.2f}*clip((t-{starts[i]:.3f})/{max(span, .001):.3f},0,1)"
        previous = level
    return f",volume='{expr}':eval=frame"
