"""مؤثرات الريل المصمَّمة بالكود (طلب صاحب المشروع 9/12: «أصوات الانتقالات لم تعجبني، أريد أصواتًا أكثر احترافًا»).

لماذا تصميم لا توليد: ما يعيده نموذج الأصوات من وصف نصي يختلف في كل طلب ويحمل ذيولًا وضجيجًا وطابعًا «سينمائيًا» لا يناسب نشرة؛ أصوات
الحركة في القنوات الإخبارية (whoosh ونقرة ولمعة وصاعد) أصوات بسيطة مصمَّمة بدقة: نطاق ترددي ضيق يتحرك، وغلاف حجم محسوب، وبداية نظيفة، ولا
ذيل ولا موسيقى. هنا تُبنى بالأرقام من الإعداد (`reel.sfx.designed`) فتُضبط بالحرف ويُعاد بناؤها مطابقةً في كل تشغيلة، ولا ملف صوتي في
المستودع ولا حروف اشتراك. كل صوت ستيريو بضجيج غير مترابط بين القناتين (اتساع بلا صدى)، وبمستوى موحَّد (RMS للجزء المسموع) كي يكون
volume_db في المزج هو مستواه الفعلي تحت الكلام.

الملفات wav في مجلد مؤقت (`ensure_file`) لا تُودَع؛ `render_all` يكتبها كلها لمن يريد سماعها (`python -m src.reel_sfx_synth --out DIR`).
numpy وحدها (لا scipy في المتطلبات).
"""
from __future__ import annotations

import argparse
import logging
import math
import tempfile
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

EFFECTS = ("enter", "exit", "tick", "shine", "riser")


def dcfg(cfg) -> dict:
    return cfg.path("reel.sfx.designed") or {}


def _variant(cfg, k: int) -> dict:
    vs = dcfg(cfg).get("variants") or [{}]
    return vs[(max(int(k), 1) - 1) % len(vs)] or {}


def _rng(seed: int, k: int, effect: str) -> np.random.Generator:
    # بذرة ثابتة لكل (مؤثر، صيغة): الصوت نفسه في كل تشغيلة، فما سمعه صاحب المشروع هو ما يدخل الريل
    return np.random.default_rng(seed * 1000 + k * 37 + EFFECTS.index(effect) if effect in EFFECTS else seed)


def _pink(n: int, rng: np.random.Generator) -> np.ndarray:
    """ضجيج وردي (1/f) بتشكيل الطيف: أنعم على الأذن من الأبيض الحاد، وهو مادة الـwhoosh المعتادة."""
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    f = np.arange(spec.size, dtype=float)
    f[0] = 1.0
    spec = spec / np.sqrt(f)
    out = np.fft.irfft(spec, n)
    return out / (np.max(np.abs(out)) or 1.0)


def svf_bandpass(x: np.ndarray, freqs: np.ndarray, q: float, rate: int) -> np.ndarray:
    """مرشح نطاق متغيّر التردد عينةً عينة (SVF بصيغة TPT المستقرة مع التغيّر): مركز النطاق يتحرك فتُسمع حركة الهواء لا ضجيجًا ثابتًا."""
    out = np.empty_like(x)
    ic1 = ic2 = 0.0
    k = 1.0 / max(q, 0.1)
    nyq = rate * 0.49
    g_all = np.tan(np.pi * np.clip(freqs, 20.0, nyq) / rate)
    for i in range(x.size):
        g = g_all[i]
        a1 = 1.0 / (1.0 + g * (g + k))
        v3 = x[i] - ic2
        v1 = a1 * ic1 + g * a1 * v3
        v2 = ic2 + g * v1
        ic1 = 2.0 * v1 - ic1
        ic2 = 2.0 * v2 - ic2
        out[i] = v1 * k
    return out


def _onepole_hp(x: np.ndarray, cutoff: float, rate: int) -> np.ndarray:
    a = math.exp(-2.0 * math.pi * cutoff / rate)
    out = np.empty_like(x)
    prev_x = prev_y = 0.0
    for i in range(x.size):
        y = a * (prev_y + x[i] - prev_x)
        out[i] = y
        prev_x, prev_y = x[i], y
    return out


def _fade(sig: np.ndarray, rate: int, fin: float, fout: float) -> np.ndarray:
    """تلاشٍ قصير عند الطرفين (جيبي): بداية بلا طقطقة ونهاية بلا قطع حاد."""
    n = sig.shape[-1]
    a, b = int(fin * rate), int(fout * rate)
    env = np.ones(n)
    if a > 0:
        env[:a] = np.sin(np.linspace(0, np.pi / 2, a)) ** 2
    if b > 0:
        env[n - b:] = np.cos(np.linspace(0, np.pi / 2, b)) ** 2
    return sig * env


def _sweep(n: int, f0: float, f1: float, curve: float = 1.0) -> np.ndarray:
    """تردد ينتقل من f0 إلى f1 على مقياس لوغاريتمي (الأذن تسمع النسب لا الفروق)، وcurve يبطئ أوله أو آخره."""
    t = np.linspace(0.0, 1.0, n) ** curve
    return f0 * (f1 / f0) ** t


def _whoosh(p: dict, v: dict, rate: int, rng, direction: str) -> np.ndarray:
    dur = float(p.get("seconds", 0.55))
    n = int(dur * rate)
    tone = float(v.get("tone", 1.0))
    f0, f1 = float(p.get("from_hz", 350)) * tone, float(p.get("to_hz", 2600)) * tone
    peak = float(p.get("peak", 0.8))            # موضع القمة من المدة: الدخول يكبر ثم يحطّ، والخروج ينطلق ثم يتلاشى
    t = np.linspace(0.0, 1.0, n)
    if direction == "in":
        env = np.where(t < peak, (t / peak) ** 2.2, np.cos((t - peak) / (1 - peak) * np.pi / 2) ** 2)
    else:
        env = np.where(t < peak, np.sin(t / peak * np.pi / 2), (1 - (t - peak) / (1 - peak)) ** 2.4)
    chans = []
    for c in range(2):
        noise = _pink(n, rng)
        freqs = _sweep(n, f0, f1, float(p.get("curve", 1.0)))
        # القناتان بانحراف ترددي صغير متعاكس: حركة عرضية في المجال الستيريو بلا صدى
        drift = 1.0 + (0.06 if c == 0 else -0.06) * (t - 0.5)
        bp = svf_bandpass(noise, freqs * drift, float(p.get("q", 1.4)), rate)
        chans.append(bp * env)
    sig = np.vstack(chans)
    body = float(p.get("body", 0.0))
    if body > 0:
        # جسم منخفض خفيف (sub) عند القمة يعطي الحركة وزنًا كما في انتقالات النشرات، لا دويًّا
        bt = np.arange(n) / rate
        bf = float(p.get("body_hz", 70)) * tone
        benv = np.exp(-((t - peak) ** 2) / (2 * 0.12 ** 2))
        sig = sig + body * np.sin(2 * np.pi * bf * bt) * benv
    return sig


def _tick(p: dict, v: dict, rate: int, rng) -> np.ndarray:
    """نقرة زجاجية: نغمتان قصيرتان بتضاؤل أسي سريع ورأس ضجيج بملي ثانيتين مرشَّح عاليًا (الطرقة). لا رنين بعدها."""
    dur = float(p.get("seconds", 0.14))
    n = int(dur * rate)
    t = np.arange(n) / rate
    pitch = float(v.get("pitch", 1.0))
    f = float(p.get("hz", 2350)) * pitch
    decay = float(p.get("decay", 0.022))
    tone = (np.sin(2 * np.pi * f * t) + 0.45 * np.sin(2 * np.pi * f * 1.5 * t + 0.7)
            + 0.18 * np.sin(2 * np.pi * f * 2.76 * t)) * np.exp(-t / decay)
    click_n = int(0.002 * rate)
    click = np.zeros(n)
    click[:click_n] = _onepole_hp(rng.standard_normal(click_n), 3000, rate) * np.hanning(click_n * 2)[click_n:]
    mono = tone + float(p.get("click", 0.6)) * click
    return np.vstack([mono, mono * 0.96])


def _shine(p: dict, v: dict, rate: int, rng) -> np.ndarray:
    """لمعة معدنية رقيقة: نغمات عالية من تآلف كبير تدخل متتابعة بأجزاء من الثانية (بريق يمر على الإطار) وتتلاشى، وفوقها رذاذ ضجيج عالٍ
    قصير. القناتان تأخذان النغمات بالتناوب فيعبر البريق المجال من جانب إلى جانب."""
    dur = float(p.get("seconds", 0.9))
    n = int(dur * rate)
    t = np.arange(n) / rate
    pitch = float(v.get("pitch", 1.0))
    base = float(p.get("hz", 1760)) * pitch
    ratios = p.get("ratios") or [1.0, 1.26, 1.5, 2.0, 2.52]
    stagger = float(p.get("stagger", 0.045))
    decay = float(p.get("decay", 0.28))
    out = np.zeros((2, n))
    for i, r in enumerate(ratios):
        start = i * stagger
        tt = np.clip(t - start, 0, None)
        on = (t >= start).astype(float)
        vib = 1.0 + 0.002 * np.sin(2 * np.pi * 5.5 * tt)
        partial = np.sin(2 * np.pi * base * r * tt * vib) * np.exp(-tt / decay) * on
        # هجوم 3 ملي ثانية لكل نغمة: لا طقطقة عند دخولها
        partial *= np.clip(tt / 0.003, 0, 1)
        gain = 1.0 / (1 + 0.35 * i)
        pan = i / max(len(ratios) - 1, 1)
        out[0] += partial * gain * (1 - 0.6 * pan)
        out[1] += partial * gain * (0.4 + 0.6 * pan)
    air = _onepole_hp(rng.standard_normal(n), 6500, rate) * np.exp(-t / (decay * 0.5)) * float(p.get("air", 0.25))
    return out + np.vstack([air, np.roll(air, 37)])


def _riser(p: dict, v: dict, rate: int, rng) -> np.ndarray:
    """صاعد قصير يسبق بطاقة السؤال: نطاق ضجيج يصعد ومعه نغمة تنزلق صعودًا بفاصل خامسة، يكبر حتى آخره ويقف نظيفًا (تبدأ كلمات السؤال)."""
    dur = float(p.get("seconds", 1.0))
    n = int(dur * rate)
    t = np.linspace(0.0, 1.0, n)
    tone = float(v.get("tone", 1.0))
    freqs = _sweep(n, float(p.get("from_hz", 280)) * tone, float(p.get("to_hz", 5200)) * tone, 1.4)
    env = t ** float(p.get("swell", 2.6))
    chans = [svf_bandpass(_pink(n, rng), freqs * (1 + (0.04 if c else -0.04)), float(p.get("q", 2.2)), rate) * env
             for c in range(2)]
    sig = np.vstack(chans)
    glide = float(p.get("glide", 0.25))
    if glide > 0:
        f = _sweep(n, float(p.get("glide_from_hz", 330)) * tone, float(p.get("glide_from_hz", 330)) * tone * 1.5, 1.0)
        phase = 2 * np.pi * np.cumsum(f) / rate
        g = glide * np.sin(phase) * env
        sig = sig + np.vstack([g, g])
    return sig


def _normalize(sig: np.ndarray, rms_db: float, peak_db: float) -> np.ndarray:
    """RMS الجزء المسموع (ما فوق −40 dB من القمة) إلى rms_db، ثم سقف القمة peak_db: مستوى واحد لكل الأصوات فيضبطها المزج بالأرقام."""
    mono = np.abs(sig).max(axis=0)
    top = mono.max() or 1.0
    active = sig[:, mono > top * 0.01]
    rms = float(np.sqrt(np.mean(active ** 2))) if active.size else 0.0
    if rms <= 0:
        return sig
    sig = sig * (10 ** (rms_db / 20) / rms)
    cap = 10 ** (peak_db / 20)
    m = float(np.abs(sig).max())
    return sig * (cap / m) if m > cap else sig


def synth(effect: str, k: int, cfg) -> tuple[np.ndarray, int]:
    """(ستيريو 2×n عائم، معدّل العينات) للمؤثر بصيغته k."""
    d = dcfg(cfg)
    rate = int(d.get("rate", 48000))
    p = (d.get("effects") or {}).get(effect) or {}
    v = _variant(cfg, k)
    rng = _rng(int(d.get("seed", 9)), k, effect)
    if effect == "enter":
        sig = _whoosh(p, v, rate, rng, "in")
    elif effect == "exit":
        sig = _whoosh(p, v, rate, rng, "out")
    elif effect == "tick":
        sig = _tick(p, v, rate, rng)
    elif effect == "shine":
        sig = _shine(p, v, rate, rng)
    elif effect == "riser":
        sig = _riser(p, v, rate, rng)
    else:
        raise ValueError(f"مؤثر غير معروف: {effect}")
    sig = np.vstack([_onepole_hp(ch, float(d.get("highpass_hz", 60)), rate) for ch in sig])
    sig = _fade(sig, rate, float(p.get("fade_in", d.get("fade_in", 0.004))), float(p.get("fade_out", d.get("fade_out", 0.03))))
    return _normalize(sig, float(d.get("rms_db", -20)), float(d.get("peak_db", -1))), rate


def write_wav(path: Path, sig: np.ndarray, rate: int) -> None:
    pcm = (np.clip(sig, -1, 1) * 32767).astype("<i2").T.copy()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def file_name(effect: str, k: int) -> str:
    return f"{effect}_d{int(k)}.wav"


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "trendnews_sfx_designed"


def ensure_file(effect: str, k: int, cfg) -> Path | None:
    """ملف الصيغة في المجلد المؤقت (يُبنى مرة في العملية). عطل البناء ← None فلا يُمزج هذا المؤثر ولا يفشل التركيب."""
    folder = cache_dir()
    f = folder / file_name(effect, k)
    if f.exists() and f.stat().st_size:
        return f
    try:
        folder.mkdir(parents=True, exist_ok=True)
        sig, rate = synth(effect, k, cfg)
        write_wav(f, sig, rate)
        return f
    except Exception as exc:  # noqa: BLE001 — مؤثر بلا ملف يُترك ولا يُسقط الريل
        log.warning("تعذّر بناء المؤثر %s %s: %s", effect, k, exc)
        return None


def render_all(out: Path, cfg) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    n = len(dcfg(cfg).get("variants") or [{}])
    files = []
    for e in EFFECTS:
        if e not in (dcfg(cfg).get("effects") or {}):
            continue
        for k in range(1, n + 1):
            sig, rate = synth(e, k, cfg)
            f = out / file_name(e, k)
            write_wav(f, sig, rate)
            files.append(f)
    return files


def main() -> None:
    ap = argparse.ArgumentParser(description="يبني مؤثرات الريل المصمَّمة في مجلد للسماع")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    from .config import load_config
    for f in render_all(Path(args.out), load_config()):
        print(f)


if __name__ == "__main__":
    main()
