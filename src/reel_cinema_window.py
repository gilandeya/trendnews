"""Cinematic interview composition, local to reel assembly."""
from .config import Config


def profile(cfg):
    """Keep the original layout available to older templates and preview tools."""
    if not cfg.path("reel.render.cinematic.enabled"):
        return cfg
    rc = cfg.path("reel.render")
    panel = rc["panel"]
    width, height = int(rc["width"]), int(rc["height"])
    safe = rc.get("safe") or {}
    top = 2 * round(max(height * .135, safe.get("top", 0)) / 2)
    # Controls begin above the post caption. Only the inset ID may enter
    # that strip, never the interview subtitles.
    bottom = min(height - safe.get("bottom", 0),
                 safe.get("caption_top", height) - rc["band"]["height"] - 16)
    size = min(width, 2 * round(height * .542 / 2), 2 * ((bottom - top) // 2))
    if size <= 0:
        return cfg
    frame = dict(panel["frame"], width=width, height=size, top=top, radius=0)
    panel = dict(panel, frame=frame, border=dict(panel["border"], enabled=False))
    band = dict(rc["band"], attach_to_frame=True, edge=7)
    if band.get("like_button"):
        button = band["like_button"]
        band["like_button"] = dict(button, x=min(button["x"], width - safe.get("right_col_width", 0)
                                               + button["r"] - band["edge"] - 8))
    render = dict(rc, panel=panel, band=band)
    return Config({**cfg, "reel": dict(cfg["reel"], render=render)})


def reveal(seconds, cfg):
    duration = min(float(cfg.path("reel.render.cinematic.reveal_seconds", .5)), seconds / 4)
    return max(1 / float(cfg.path("reel.render.fps")), duration)


def band_position(start, seconds, duration):
    phase = f"clip(min(t-{start:.4f},{start+seconds:.4f}-t)/{duration:.4f},0,1)"
    return f"x=0:y='18*pow(1-{phase},2)'"


def window(vg, cur, k, fi, filters, start, seconds, frame, cfg):
    """Open a horizontal aperture without resizing the face during the reveal."""
    x, y, w, h = frame
    fps = cfg.path("reel.render.fps")
    duration = reveal(seconds, cfg)
    # A narrow luminance strip is enough: all columns have the same opacity.
    phase = f"clip(min(T,{seconds:.4f}-T)/{duration:.4f},0,1)"
    mask = f"st(0,{phase});255*lte(abs(2*(Y+.5)/H-1),ld(0)*ld(0)*(3-2*ld(0)))"
    vg.append(
        f"[{fi}:v]{filters},scale={w}:{h},setsar=1,fps={fps},setpts=PTS-STARTPTS,"
        f"drawbox=y=ih-4:w=iw:h=4:c={cfg.path('brand.accent_color')}:t=fill[image{k}];"
        f"nullsrc=s=4x{h}:r={fps}:d={seconds:.4f},format=gray,geq=lum='{mask}',scale={w}:{h}[mask{k}];"
        f"[image{k}][mask{k}]alphamerge=shortest=1,setpts=PTS-STARTPTS+{start:.4f}/TB[open{k}];"
        f"[{cur}][open{k}]overlay={x}:{y}:eof_action=pass[cinema{k}]")
    return f"cinema{k}", duration


def band_filter(seconds, duration):
    fade = duration * .6
    return (f"fade=t=in:st={duration*.4:.4f}:d={fade:.4f}:alpha=1,"
            f"fade=t=out:st={max(0, seconds-duration):.4f}:d={fade:.4f}:alpha=1,")
