"""بديل توضيحي محلي بعد تعذر الرسم، يخضع لموافقة المراجع نفسها."""
import logging
import re

from .meta_original import _fold


def _badge(country=None, dialogue=False, question=False, clock=False):
    from PIL import Image, ImageDraw
    gold, white, ink = "#f7c452", "#fffaf0", "#11213d"
    image = Image.new("RGBA", (640, 640))
    draw = ImageDraw.Draw(image)
    draw.ellipse((12, 12, 628, 628), fill=ink, outline=gold, width=12)
    draw.ellipse((34, 34, 606, 606), outline="#3f5570", width=3)
    if country:
        from .reel_map import merc
        rings = [[merc(x, y) for x, y in ring] for ring in country["rings"]]
        xs, ys = zip(*(p for ring in rings for p in ring))
        left, top = min(xs), min(ys)
        dx, dy = max(xs) - left, max(ys) - top
        scale = 450 / max(dx, dy)
        for ring in rings:
            draw.polygon([(320 + (x-left-dx/2)*scale, 320 - (y-top-dy/2)*scale) for x, y in ring], fill=gold)
    elif question:
        draw.arc((196, 134, 444, 356), 180, 445, fill=gold, width=50)
        draw.line((330, 331, 330, 398), fill=gold, width=50)
        draw.ellipse((300, 446, 360, 506), fill=white)
    elif clock:
        draw.ellipse((115, 115, 525, 525), outline=white, width=24)
        draw.line([(320, 175), (320, 320), (436, 382)], fill=gold, width=27)
        draw.ellipse((297, 297, 343, 343), fill=gold)
    elif dialogue:
        for x, y, color, side in [(133, 151, white, 0), (235, 281, gold, 1)]:
            draw.rounded_rectangle((x, y, x+270, y+165), 42, fill=color, outline=ink, width=9)
            at = x + (210 if side else 60)
            draw.polygon([(at-25, y+150), (at+25, y+150), (at, y+200)], fill=color)
            for j in (77, 135, 193):
                draw.ellipse((x+j-12, y+70, x+j+12, y+94), fill=ink)
    else:
        draw.rounded_rectangle((174, 128, 441, 488), 23, fill=white)
        for y in range(192, 362, 53):
            draw.rounded_rectangle((215, y, 396, y+15), 7, fill=ink)
        draw.line((411, 418, 497, 504), fill=gold, width=38)
        draw.ellipse((249, 247, 451, 449), fill=ink, outline=gold, width=25)
        draw.arc((293, 291, 407, 405), 190, 275, fill=white, width=12)
    return image


def fallback(draft, cfg, previous):
    from . import reel_cartoon, reel_checkpoint, reel_map, store
    script = draft.get("script") or {}
    if (not draft.get("editorial_date") or not draft.get("id") or not script.get("title")
            or not reel_cartoon.enabled(cfg) or previous.get("status") == "ready"
            or (draft.get("cartoon_brief") or previous.get("brief") or {}).get("source") == "comment"):
        return previous
    try:
        title = script["title"]
        context = " ".join(s.get("text") or "" for s in script.get("scenes", []) if s.get("role") == "context")
        country = None
        if cfg.path("reel.maps.enabled"):
            names = (reel_map.detect(title, cfg) or {}).get("countries") or []
            if len(names) == 1 and reel_map.mentioned(names[0], context):
                gaz = reel_map.gazetteer(cfg)
                candidate = gaz.countries.get(gaz.country(names[0]))
                if candidate and _fold(candidate["ar"]) == _fold(names[0]):
                    country = candidate
        from . import reel_council
        answers = " ".join(s.get("quote_arabic") or "" for _, s in reel_council.answer_scenes(script))
        narration = _fold(title + " " + context)
        talking = re.search(r"مفاوض|حوار|محادث|تفاوض|لقاء|لقائ|اجتماع", _fold(" ".join((title, context, answers))))
        icons = []
        if country:
            icons.append((country["ar"], _badge(country)))
        if talking:
            icons.append(("حوار", _badge(dialogue=True)))
        if len(icons) < 2 and re.search(r"(?:لقاء|لقائ|زيار[هة]|اجتماع)\w* (?:ال)?(?:خاطف|قصير|سريع)", narration):
            icons.append(("وقت الزيارة", _badge(clock=True)))
        if not icons:
            icons.append(("سؤال مفتوح", _badge(question=True)))
        if len(icons) == 1:
            icons.append(("تدقيق", _badge()))
        if len(icons) < int(reel_cartoon.ccfg(cfg).get("min_pieces", 2)):
            return previous
        folder = store.draft_dir()
        folder.mkdir(parents=True, exist_ok=True)
        pieces = []
        for i, (label, image) in enumerate(icons):
            path = folder / f"{draft['id']}-cartoon-{i}.png"
            image.save(path)
            pieces.append(dict(name_ar=label, cue_ar=label, x=.26+.48*i, y=.58, width=.43,
                               enter=("left", "right")[i], file=path, path=f"drafts/{folder.name}/{path.name}"))
        preview = folder / f"{draft['id']}-cartoon.png"
        reel_cartoon.preview(pieces, cfg, int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))).save(preview)
        for item in pieces:
            item.pop("file")
        rec = dict(status="ready", mode="graphic", model="local", pieces=pieces,
                   cost_usd=previous.get("cost_usd", 0), neutral_retry=previous.get("neutral_retry", False),
                   path=f"drafts/{folder.name}/{preview.name}", source_checked=True,
                   source_digest=reel_checkpoint.digest(reel_cartoon.material(script)),
                   idea_ar="رسم توضيحي محلي · " + " و".join(p["name_ar"] for p in pieces),
                   basis_ar="رموز من مادة الريل، دون تصوير نتيجة مفترضة.")
        draft["hook_cartoon"] = rec
        return rec
    except Exception:
        logging.getLogger(__name__).warning("تعذّر البديل التوضيحي المحلي", exc_info=True)
        return previous
