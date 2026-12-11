"""Render the point-to-line transition between two answers in one reel panel."""
from __future__ import annotations

from PIL import Image, ImageDraw


def geometry(phase: float, width: int, height: int, line: int) -> tuple[int, int, float]:
    """Window width, height and visible fraction of the identification band."""
    distance = abs(2 * phase - 1)
    # Briefly hold the point, then expand horizontally before opening vertically.
    horizontal = min(1.0, max(0.0, (distance - 0.09) / 0.36))
    vertical = min(1.0, max(0.0, (distance - 0.45) / 0.55))
    h_ease = horizontal * horizontal * (3 - 2 * horizontal)
    v_ease = vertical * vertical * (3 - 2 * vertical)
    return round(line + (width - line) * h_ease), round(line + (height - line) * v_ease), 0.32 * h_ease + 0.68 * v_ease


def frame(phase: float, background: Image.Image, outgoing: Image.Image, incoming: Image.Image,
          window: tuple[int, int, int, int], band: tuple[int, int, int, int],
          line: int, color: str) -> Image.Image:
    source = outgoing if phase < 0.5 else incoming
    x0, y0, x1, y1 = window
    width, height, band_fraction = geometry(phase, x1 - x0, y1 - y0, line)
    x = (x0 + x1 - width) // 2
    y = (y0 + y1 - height) // 2
    result = background.copy()
    if height <= line:
        ImageDraw.Draw(result).rounded_rectangle(
            (x, y, x + width - 1, y + height - 1), radius=line // 2, fill=color)
    else:
        picture = source.crop(window).resize((width, height), Image.Resampling.LANCZOS)
        result.paste(picture, (x, y))

    bx0, by0, bx1, by1 = band
    if reveal := round((bx1 - bx0) * band_fraction):
        strip = source.crop((bx1 - reveal, by0, bx1, by1))
        shift = round((by1 - by0) * 0.16 * (1 - band_fraction))
        result.paste(strip, (bx1 - reveal, by0 + shift))
    return result
