"""انبثاق نافذة المتحدث وشريط تعريفه من نقطة ضوء (طلب صاحب المشروع 9/12).

الحركة: النقطة التي ينتهي عندها الكلام المكتوب قبل المتحدث (آخر كلمة في بطاقة السؤال، أو آخر سطر من ترجمة المتحدث السابق) تنقسم
نقطتين تطيران على قطعين مكافئين وهما تلمعان تدريجيًا كنجمة حتى تصيرا كضوء شمس صغير، وتصلان معًا: الأولى إلى مركز نافذة المتحدث فينبثق
منها شعاع أفقي بعرض النافذة ثم ينفتح رأسيًا فتظهر الشاشة من خلاله؛ والثانية إلى مركز الشريط الذهبي في شريط التعريف فينبثق منها عرض
الشريط الذهبي ثم ارتفاعه ثم يكمل إلى ارتفاع شريط التعريف كله ثم يخرج من داخله عرض الشريط كله — والانفتاحان في الوقت نفسه. الاختفاء بعد
انتهاء المتحدث بالطريقة نفسها معكوسة: تنطوي النافذة والشريط إلى نقطتين تطيران إلى آخر ما كُتب من ترجمته وتلتقيان وتنطفئان.

التزامن مع الصوت: يبدأ الشعاع مع أول صوت المتحدث (بداية بوابة المقطع) وتنطوي النافذة إلى نقطة مع آخر صوته (نهاية البوابة)؛ الطيران في
الثواني التي قبل الكلام وبعده (lead_seconds وclip_tail_seconds). الترجمة ونص الشريط لا يظهران إلا والنافذة مفتوحة كلها.

التنفيذ: الدوال الخالصة (spark_times وspark_rects وbezier) تحدد كل شيء بالأرقام؛ ثم تسلسلا PNG: قناع النافذة (يُدمج بـalphamerge مع
فيديو المتحدث) وطبقة الضوء بحجم الشاشة (النجمتان والشعاع وحافة ما انفتح وما انكشف من شريط التعريف نفسه). لا تعابير ffmpeg زمنية.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image

from . import imaging


def spark_cfg(cfg) -> dict:
    """إعداد الانبثاق، أو {} إن كانت الحركة الفاخرة أو الانبثاق مطفأين."""
    lc = cfg.path("reel.render.panel.lux") or {}
    sc = lc.get("spark") or {}
    return sc if lc.get("enabled") and sc.get("enabled") else {}


def _ease(u: float) -> float:
    u = min(max(u, 0.0), 1.0)
    return 1 - (1 - u) ** 3


def edge_times(seconds: float, fade: float, cfg, *, enter: bool, exit: bool) -> dict | None:
    """Keep the point and line outside the scene crossfade, within existing media time."""
    sc = spark_cfg(cfg)
    if not sc or not (enter or exit):
        return None
    duration = float(cfg.path("reel.render.panel.lux.blink_seconds") or 0)
    if duration <= 0 or seconds - (enter + exit) * (fade + duration) < float(sc.get("min_hold", 0.5)):
        return None
    start = fade if enter else 0.0
    end = seconds - fade if exit else seconds
    return {"fly0": start, "open0": start, "full": start + duration if enter else start,
            "close0": end - duration if exit else end, "closed": end, "gone": end, "edge": True}


def spark_times(seconds: float, gate: dict | None, cfg) -> dict | None:
    """(دالة خالصة) أزمنة الحركة بثواني المقطع: fly0 بدء الطيران، open0 بدء الشعاع (= أول الصوت)، full اكتمال الانفتاح، close0 بدء
    الانطواء، closed انطواؤه إلى نقطة (= آخر الصوت)، gone انطفاء النقطتين بعد عودتهما. بلا بوابة: الكلام بين lead_seconds وclip_tail_seconds.
    الطيران يُضغط إن لم يتسع ما قبل الصوت، ودون min_travel أو بلا وقت للانفتاح والانطواء معًا ← None (الحركة الفاخرة القديمة)."""
    sc = spark_cfg(cfg)
    if not sc:
        return None
    seconds = float(seconds)
    if gate and gate.get("end", 0) > gate.get("start", 0):
        v0, v1 = float(gate["start"]), float(gate["end"])
    else:
        v0 = float(cfg.path("reel.script.lead_seconds", 1.0) or 1.0)
        v1 = seconds - float(cfg.path("reel.script.clip_tail_seconds", 1.0) or 1.0)
    reveal = float(sc.get("beam", 0.12)) + float(sc.get("open", 0.2))
    travel, mn = float(sc.get("travel", 0.32)), float(sc.get("min_travel", 0.12))
    open0 = max(v0 + float(sc.get("open_at", 0.0)), mn)
    fly_in = min(travel, open0)
    closed = min(v1 + float(sc.get("close_at", 0.0)), seconds - mn)
    fly_out = min(travel, seconds - closed)
    full, close0 = open0 + reveal, closed - reveal
    if fly_in < mn or fly_out < mn or close0 - full < float(sc.get("min_hold", 0.5)):
        return None
    return {"fly0": round(open0 - fly_in, 4), "open0": round(open0, 4), "full": round(full, 4), "close0": round(close0, 4),
            "closed": round(closed, 4), "gone": round(closed + fly_out, 4), "reveal": reveal}


def bezier(p0: tuple, p1: tuple, u: float, arc: float) -> tuple[float, float]:
    """(دالة خالصة) نقطة على قطع مكافئ (منحنى بيزييه تربيعي) من p0 إلى p1 عند u، ونقطة التحكم فوق منتصف الطريق بـarc × طوله."""
    (x0, y0), (x1, y1) = p0, p1
    dist = math.hypot(x1 - x0, y1 - y0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2 - arc * dist
    u = min(max(u, 0.0), 1.0)
    return ((1 - u) ** 2 * x0 + 2 * (1 - u) * u * cx + u * u * x1, (1 - u) ** 2 * y0 + 2 * (1 - u) * u * cy + u * u * y1)


def band_boxes(cfg) -> tuple[tuple, tuple]:
    """(الشريط الذهبي، شريط التعريف كله) بإحداثيات الشاشة (x0، y0، x1، y1) كما يرسمهما frame_clip_layers."""
    from .reel_render import band_top
    b = cfg.path("reel.render.band")
    W = int(cfg.path("reel.render.width"))
    top, height, edge = band_top(cfg), int(b["height"]), int(b["edge"])
    if b.get("style") == "inline":
        like_left = int(b["like_button"]["x"]) - int(b["like_button"]["r"])
        pad = int(b.get("bar_pad", 26))
        bar = (like_left, top + pad, like_left + edge, top + height - pad)
    else:
        bar = (W - edge, top, W, top + height)
    return bar, (0, top, W, top + height)


def _lerp(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


def spark_rects(v: float, frame: tuple, bar: tuple, band: tuple, cfg) -> tuple[tuple, tuple]:
    """(دالة خالصة) ما انكشف عند تقدّم الانفتاح v ∈ [0، 1]: (مستطيل النافذة، مستطيل شريط التعريف) بإحداثيات الشاشة (x0، y0، x1، y1).
    النافذة: شعاع أفقي بسُمك beam_px يمتد من مركزها إلى عرضها خلال الجزء beam، ثم ينفتح رأسيًا إلى ارتفاعها. الشريط في الوقت نفسه
    بأربع خطوات (band_steps): عرض الشريط الذهبي ثم ارتفاعه ثم ارتفاع شريط التعريف ثم عرضه كله من موضع الشريط الذهبي."""
    sc = spark_cfg(cfg)
    fx, fy, fw, fh = frame
    cx, cy = fx + fw / 2, fy + fh / 2
    beam_px = float(sc.get("beam_px", 4))
    share = float(sc.get("beam", 0.12)) / max(float(sc.get("beam", 0.12)) + float(sc.get("open", 0.2)), 1e-6)
    if v <= share:
        u = _ease(v / share) if share else 1.0
        w, h = fw * u, beam_px
    else:
        u = _ease((v - share) / (1 - share))
        w, h = fw, _lerp(beam_px, fh, u)
    win = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    steps = [float(x) for x in (sc.get("band_steps") or [0.2, 0.25, 0.2, 0.35])]
    tot = sum(steps) or 1.0
    edges = np.cumsum([s / tot for s in steps])
    bx0, by0, bx1, by1 = bar
    bcx, bcy = (bx0 + bx1) / 2, (by0 + by1) / 2
    _, ty0, _, ty1 = band
    W0, W1 = band[0], band[2]

    def phase(k: int) -> float:
        lo = edges[k - 1] if k else 0.0
        return _ease((v - lo) / max(edges[k] - lo, 1e-6))
    if v <= edges[0]:
        u = phase(0)
        r = (bcx - (bx1 - bx0) / 2 * u, bcy - beam_px / 2, bcx + (bx1 - bx0) / 2 * u, bcy + beam_px / 2)
    elif v <= edges[1]:
        u = phase(1)
        hh = _lerp(beam_px, by1 - by0, u) / 2
        r = (bx0, bcy - hh, bx1, bcy + hh)
    elif v <= edges[2]:
        u = phase(2)
        r = (bx0, _lerp(by0, ty0, u), bx1, _lerp(by1, ty1, u))
    else:
        u = phase(3)
        r = (_lerp(bx0, W0, u), ty0, _lerp(bx1, W1, u), ty1)
    return win, r


def end_point(cfg, layout_end: tuple | None, default: tuple) -> tuple[float, float]:
    return (float(layout_end[0]), float(layout_end[1])) if layout_end else (float(default[0]), float(default[1]))


def quote_end(cfg, text: str) -> tuple[float, float] | None:
    """موضع آخر الكلام المكتوب في ترجمة المتحدث: الطرف الأيسر لآخر سطر (العربية تنتهي يسارًا) في وسط صندوقها، كما يرسمه frame_quote_state."""
    from .reel_render import band_top, quote_layout
    text = " ".join((text or "").split())
    if not text:
        return None
    layout = quote_layout(cfg, text)
    if not layout:
        return None
    W = int(cfg.path("reel.render.width"))
    lh = int(int(cfg.path("reel.render.sizes.quote")[0]) * float(cfg.path("reel.render.fonts.line_factor", 1.62)))
    by = band_top(cfg) - 24 - (lh + 36)
    return W / 2 - layout[-1]["width"] / 2, by + 18 + lh / 2


def text_end(cfg, text: str, top: int, size_key: str = "question") -> tuple[float, float] | None:
    """موضع آخر كلمة في نص ينزل كلمةً كلمة (بطاقة السؤال): يسار حبرها في منتصف ارتفاعه."""
    from .reel_render import word_layout
    text = " ".join((text or "").split())
    if not text:
        return None
    lay = word_layout(cfg, text, int(top), size_key)
    words = lay.get("words") or []
    if not words or not words[-1].get("box"):
        return None
    x0, y0, x1, y1 = words[-1]["box"]
    return float(x0), (y0 + y1) / 2


def star(radius: float, glow: float, color: tuple, rays: float) -> Image.Image:
    """نجمة ضوء: قلب أبيض وهالة غاوسية بلون الشمس وأربعة أشعة رفيعة؛ radius نصف قطر الهالة بالبكسل، glow شدتها 0..1."""
    r = max(int(math.ceil(radius * 1.6)), 3)
    ys, xs = np.mgrid[-r:r + 1, -r:r + 1].astype(float)
    d2 = xs ** 2 + ys ** 2
    s = max(radius, 1.0)
    halo = np.exp(-d2 / (2 * (s * 0.45) ** 2)) * glow
    core = np.exp(-d2 / (2 * max(s * 0.12, 0.8) ** 2))
    ray = (np.exp(-(ys ** 2) / 1.2) * np.exp(-np.abs(xs) / (s * 0.55)) + np.exp(-(xs ** 2) / 1.2) * np.exp(-np.abs(ys) / (s * 0.55)))
    ray *= rays * glow
    a = np.clip(halo + core + ray, 0, 1)
    whiteness = np.clip(core + ray * 0.6, 0, 1)[..., None]
    rgb = np.array(color, float) * (1 - whiteness) + 255 * whiteness
    out = np.zeros(a.shape + (4,), np.uint8)
    out[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    out[..., 3] = np.round(a * 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def _paste_star(img: Image.Image, xy: tuple, radius: float, glow: float, color: tuple, rays: float) -> None:
    st = star(radius, glow, color, rays)
    img.alpha_composite(st, (int(round(xy[0] - st.width / 2)), int(round(xy[1] - st.height / 2))))


def _glow_rect(img: Image.Image, rect: tuple, color: tuple, alpha: float, width: int) -> None:
    from PIL import ImageDraw
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    if x1 - x0 < 1 or y1 - y0 < 1:
        return
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rectangle((x0 - width, y0 - width, x1 + width, y1 + width), outline=color + (round(255 * alpha),),
                                    width=width)
    img.alpha_composite(layer)


def _mask(rect: tuple, frame: tuple, base) -> Image.Image:
    """قناع النافذة (رمادي بحجمها): ما انكشف من المستطيل × حواف النافذة المدوّرة."""
    fx, fy, fw, fh = frame
    x0, y0, x1, y1 = rect
    ys, xs = np.mgrid[0:fh, 0:fw].astype(float) + 0.5
    # تنعيم بكسل واحد على حواف المستطيل المنكشف فلا يرتجف الشعاع
    m = (np.clip(xs - (x0 - fx) + 0.5, 0, 1) * np.clip((x1 - fx) - xs + 0.5, 0, 1)
         * np.clip(ys - (y0 - fy) + 0.5, 0, 1) * np.clip((y1 - fy) - ys + 0.5, 0, 1))
    return Image.fromarray(np.round(m * base * 255).astype(np.uint8), "L")


def build(k: int, seconds: float, times: dict, frame: tuple, origin: tuple, target: tuple, band_png: Path | None, cfg,
          tmp: Path, fps: int) -> dict:
    """تسلسلا الحركة لمقطع واحد بثواني المقطع: mask (قوائم concat لقناع النافذة) وfx (طبقة الضوء بحجم الشاشة). يعيد {mask، fx}
    مسارَي ملفي concat يبدأ كلاهما عند ثانية المقطع 0 ويغطيان مدته كلها."""
    from .reel_render import frame_radius, rounded_alpha
    sc = spark_cfg(cfg)
    W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    fx, fy, fw, fh = frame
    bar, band = band_boxes(cfg)
    c1 = (fx + fw / 2, fy + fh / 2)
    c2 = ((bar[0] + bar[2]) / 2, (bar[1] + bar[3]) / 2)
    gold = imaging.hex_rgb(cfg.path("brand.accent_color"))
    sun = tuple(int(c) for c in (sc.get("sun_color") and imaging.hex_rgb(sc["sun_color"]) or (255, 214, 140)))
    arc = float(sc.get("arc", 0.28))
    st = sc.get("star") or {}
    r0, r1 = float(st.get("from", 6)), float(st.get("to", 26))
    rays = float(st.get("rays", 0.8))
    rad = frame_radius(cfg)
    base = rounded_alpha(fw, fh, rad) if rad else np.ones((fh, fw))
    band_img = Image.open(band_png).convert("RGBA") if band_png and Path(band_png).exists() else None
    blank = tmp / f"spark_blank_{W}x{H}.png"
    if not blank.exists():
        Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(blank, compress_level=1)
    black = tmp / f"spark_mask0_{fw}x{fh}.png"
    if not black.exists():
        Image.new("L", (fw, fh), 0).save(black, compress_level=1)
    white = tmp / f"spark_mask1_{fw}x{fh}_r{rad}.png"
    if not white.exists():
        Image.fromarray(np.round(base * 255).astype(np.uint8), "L").save(white, compress_level=1)
    dt = 1.0 / fps
    edge_w = int(sc.get("edge_px", 3))
    fx_items: list[tuple[Path, float]] = []
    mk_items: list[tuple[Path, float]] = []
    tag = f"spark{k}_{abs(hash((round(seconds, 3), tuple(frame), origin, target))) % 10 ** 8}"

    def fx_frame(t: float) -> tuple[Image.Image | None, Image.Image | None]:
        """(طبقة الضوء، قناع النافذة) عند ثانية المقطع t داخل مرحلتي الدخول والخروج."""
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        if times["fly0"] <= t < times["open0"]:
            u = (t - times["fly0"]) / max(times["open0"] - times["fly0"], 1e-6)
            e = _ease(u)
            for dst in (c1, c2):
                _paste_star(img, bezier(origin, dst, e, arc), _lerp(r0, r1, e), _lerp(0.35, 1.0, e), sun, rays)
            return img, None
        if times["closed"] <= t < times["gone"]:
            u = (t - times["closed"]) / max(times["gone"] - times["closed"], 1e-6)
            e = 1 - (1 - u) ** 2
            fade = 1 - u ** 2
            for src in (c1, c2):
                _paste_star(img, bezier(src, target, e, arc), _lerp(r1, r0, e), max(fade, 0.0), sun, rays)
            return img, None
        if times["open0"] <= t < times["full"]:
            v = (t - times["open0"]) / max(times["full"] - times["open0"], 1e-6)
        elif times["close0"] <= t < times["closed"]:
            v = 1 - (t - times["close0"]) / max(times["closed"] - times["close0"], 1e-6)
        else:
            return None, None
        if times.get("edge"):
            # Hold the dot for two frames at 30 fps. The same mask runs backwards on exit.
            v = max(0.0, (v - 0.15) / 0.85)
        win, br = spark_rects(v, frame, bar, band, cfg)
        if band_img is not None:
            x0, y0, x1, y1 = (int(round(q)) for q in br)
            if x1 > x0 and y1 > y0:
                img.alpha_composite(band_img.crop((x0, y0, x1, y1)), (x0, y0))
        # النجمتان تبقيان مشتعلتين في أول الانفتاح ثم تذوبان فيه خطيًا (التسارع التكعيبي أطفأهما في إطارين)
        glow = 1 - v
        _glow_rect(img, win, gold, 0.95, edge_w)
        _glow_rect(img, br, gold, 0.8 * glow + 0.2, max(edge_w - 1, 1))
        # النجمتان تذوبان في الشعاعين كلما انفتحا
        if times.get("edge"):
            from PIL import ImageDraw
            if win[3] - win[1] <= float(sc.get("beam_px", 4)):
                radius = max(2 * edge_w, int(sc.get("beam_px", 4)))
                x, y = c1
                ImageDraw.Draw(img).ellipse((x - radius, y - radius, x + radius, y + radius), fill=gold)
        elif glow > 0.02:
            _paste_star(img, c1, r1 * (0.6 + 0.4 * glow), glow, sun, rays)
            _paste_star(img, c2, r1 * (0.5 + 0.5 * glow), glow, sun, rays)
        return img, _mask(win, frame, base)

    t = 0.0
    j = 0
    marks = [times["fly0"], times["full"], times["close0"], times["gone"]]
    # قبل الدخول وبين الدخول والخروج وبعد الانطفاء طبقة فارغة وقناع ثابت؛ المرحلتان إطارًا إطارًا
    for lo, hi, still_mask in ((marks[0], marks[1], black), (marks[2], marks[3], white)):
        if lo > t:
            fx_items.append((blank, lo - t))
            mk_items.append((black if still_mask is black else white, lo - t))
            t = lo
        while t < hi - 1e-6:
            d = min(dt, hi - t)
            img, msk = fx_frame(t + d / 2)
            fp = tmp / f"{tag}_fx_{j:03d}.png"
            (img or Image.new("RGBA", (W, H), (0, 0, 0, 0))).save(fp, compress_level=1)
            fx_items.append((fp, d))
            if msk is None:
                mk_items.append((black if t < times["open0"] or t >= times["closed"] else white, d))
            else:
                mp = tmp / f"{tag}_mk_{j:03d}.png"
                msk.save(mp, compress_level=1)
                mk_items.append((mp, d))
            t += d
            j += 1
    if seconds > t:
        fx_items.append((blank, seconds - t + 1.0))
        mk_items.append((black, seconds - t + 1.0))
    out = {}
    for name, items in (("fx", fx_items), ("mask", mk_items)):
        lst = tmp / f"{tag}_{name}.txt"
        lst.write_text("".join(f"file '{f}'\nduration {d:.6f}\n" for f, d in items) + f"file '{items[-1][0]}'\n",
                       encoding="utf-8")
        out[name] = lst
    out["frames"] = j
    return out
