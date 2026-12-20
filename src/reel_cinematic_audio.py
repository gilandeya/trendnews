"""Local dialogue-first mix. Timings are pre-retime seconds of the actual join."""
from __future__ import annotations

import json
import logging
import tempfile
import zlib
from pathlib import Path

from .config import Config

log = logging.getLogger(__name__)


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


def story_cues(events, kinds, logo_at, cfg):
    """Bookend a story once, with no stacked cues or accents on individual words."""
    mix = cfg.path("reel.sfx.mix") or {}
    if not mix.get("enabled"):
        return []
    picks = mix.get("pick") or {}
    cues = [(t, e) for t, e in movement_cues(events) if picks.get(e)]
    if mix.get("source") != "designed":
        return cues
    if kinds and kinds[0] in {"hook", "clash"} and picks.get("opening", picks.get("riser")):
        cues = [(0., "opening")] + [(t, e) for t, e in cues if t >= .8]
    if logo_at is not None and logo_at >= .8 and picks.get("logo", picks.get("shine")):
        cues = [(t, e) for t, e in cues if t <= logo_at - .8] + [(logo_at, "logo")]
    return cues


def _score(effect, cfg):
    """Soft felt attacks with a common mono core and a low, diffuse stereo edge."""
    import numpy as np
    from . import reel_sfx_synth as synth

    settings = cfg.path("reel.sfx.designed") or {}
    picks = cfg.path("reel.sfx.mix.pick") or {}
    variant = int(picks.get(effect) or 1)
    rate = int(settings.get("rate", 48000))
    reveal = min(.6, max(.12, float(cfg.path("reel.render.cinematic.reveal_seconds", .5))))
    duration = {"opening": .38, "enter": reveal * .86, "exit": reveal * .72, "logo": .62}[effect]
    rng = np.random.default_rng(int(settings.get("seed", 9)) + 37 * variant + ord(effect[-1]))
    n = round(duration * rate)
    t = np.arange(n) / rate
    u = t / duration
    # Band-limit the air at synthesis time. Keep consonant frequencies clear.
    f = np.fft.rfftfreq(n, 1 / rate)
    def air(center):
        shape = np.exp(-.5 * ((f - center) / (.55 * center)) ** 2) * np.minimum(f / 150, 1)
        x = np.fft.irfft(np.fft.rfft(rng.normal(size=n)) * shape, n)
        return x / max(float(x.std()), .0001)

    def felt(start, hz, life):
        x = np.maximum(t - start, 0)
        env = (1 - np.exp(-x / .012)) ** 2 * np.exp(-x / life)
        phase = 2 * np.pi * hz * (x + .004 * (1 - np.exp(-x / .03)))
        return env * (np.sin(phase) + .26 * np.sin(2 * phase))

    if effect in {"enter", "exit"}:
        sweep = u if effect == "enter" else 1 - u
        body = ((1 - sweep) * air(180) + sweep * air(460)) * np.sin(np.pi * u) ** 2
    else:
        body = felt(0, 134, .066) + .10 * air(310) * np.exp(-t / .065)
        if effect == "logo":
            body += .72 * felt(.16, 201, .082)
    stereo = np.vstack([body + .07 * air(390) * np.sin(np.pi * u) ** 2 for _ in range(2)])
    highpass = float(settings.get("highpass_hz", 60))
    stereo = np.vstack([synth._onepole_hp(channel, highpass, rate) for channel in stereo])
    stereo = synth._fade(stereo, rate, .009, .035)
    return synth._normalize(stereo, min(-20, float(settings.get("rms_db", -20))),
                            min(-6, float(settings.get("peak_db", -1)))), rate


def cue_file(effect, cfg):
    """Local cache shared across re-renders. Publish only complete stereo files."""
    from . import reel_sfx_synth as synth

    mix = cfg.path("reel.sfx.mix") or {}
    picks = mix.get("pick") or {}
    key = {"opening": "riser", "logo": "shine"}.get(effect, effect)
    if (not mix.get("enabled") or effect not in {"opening", "logo", "enter", "exit"}
            or not picks.get(effect, picks.get(key))):
        return None
    try:
        folder = synth.cache_dir()
        spec = json.dumps([cfg.path("reel.sfx.designed"), picks, cfg.path("reel.render.cinematic.reveal_seconds")],
                          sort_keys=True).encode()
        dest = folder / f"cinema_v1_{effect}_{zlib.crc32(spec):08x}.wav"
        if dest.is_file() and dest.stat().st_size > 44:
            return dest
        samples, rate = _score(effect, cfg)
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix="cinema_", suffix=".wav", delete=False) as tmp:
            path = Path(tmp.name)
        try:
            synth.write_wav(path, samples, rate)
            path.replace(dest)
            return dest
        except Exception:
            path.unlink(missing_ok=True)
            raise
    except Exception as exc:
        log.warning("Skipping cinematic cue %s (%s)", effect, type(exc).__name__)
        return None


def speech_edges(seconds: float, cfg) -> str:
    """Remove discontinuities at hard source cuts without shifting or overlapping words."""
    if not cfg.path("reel.render.cinematic.enabled") or seconds < .04:
        return ""
    return f"afade=t=in:d=0.008,afade=t=out:st={seconds - .008:.3f}:d=0.008,"


def music_envelope(kinds: list[str], starts: list[float], *, logo_at=None) -> str:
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
    # Let the closing music breathe once speech ends. The configured fade
    # still determines the final tail, and the bed never exceeds its ceiling.
    if logo_at is not None and logo_at >= starts[-1] + .65 and kinds[-1] in {"closing", "outro"}:
        expr += f"+0.36*clip((t-{logo_at:.3f})/0.70,0,1)"
    return f",volume='{expr}':eval=frame"
