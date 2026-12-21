"""Editorial checks for automatic reels. Do not rewrite quoted speech by substitution."""
import re

from .meta_original import _fold


def sources(cfg):
    index = {}
    for row in cfg.path("channels", []) or []:
        for alias in [row.get(k) for k in ("name", "name_ar", "name_latin", "handle", "channel_id")] + list(row.get("mention_forms") or []):
            if alias:
                index[alias.strip().casefold()] = row
    return index


def profile(bite, index):
    channel = str(bite.get("source_channel") or bite.get("relay_source") or bite.get("channel") or
                  bite.get("channel_original") or bite.get("channel_display") or "")
    row = index.get(channel.strip().casefold(), {})
    return tuple(row.get(k) or bite.get(k) or "" for k in ("country", "orientation"))


def scope(clips, cfg):
    index = sources(cfg)
    profiles = [profile(c, index) for c in clips]
    if len(profiles) < 2 or not all(country for country, _ in profiles):
        return ""
    if len({country for country, _ in profiles}) == 1:
        return "المصادر التحليلية من بلد واحد بحسب بيانات القنوات. اختلاف القنوات لا يثبت اختلاف الرأي."
    return ""


def translation_risk(clip):
    from . import reel_quote_integrity
    if reason := reel_quote_integrity.risk(clip):
        return reason
    original = (clip.get("quote_original") or clip.get("text_original") or "").casefold()
    text = _fold(clip.get("quote_arabic") or clip.get("text_ar") or "")
    if not original or not text:
        return ""
    if ("تحريض" in text or "يحرض" in text) and (
            re.search(r"\bhedef\s+göster", original) and not re.search(r"kışkırt|tahrik|teşvik", original)
            or re.search(r"\b(?:target(?:s|ed|ing)?|single[sd]? out)\b", original) and not re.search(r"incit|instigat", original)):
        return "راجع دلالة الاستهداف قبل وصفه بالتحريض. احفظ الفاعل والرأي ودرجة الاحتمال."
    if (re.search(r"\b(?:probably|possibly|perhaps|might|muhtemelen|belki)\b", original)
            and not re.search(r"\b(?:[وف]?قد|ربما|لعل|الارجح|الاغلب|المحتمل|يحتمل|يمكن|غالبا|يرجح|المرجح)\b", text)):
        return "احفظ احتمال المتحدث ولا تحوّله إلى تأكيد."
    return ""


def violent_analogy(title):
    return bool(re.search(r"\b(?:يتكرر|يكرر|يعيد|نعيد|تتكرر|تكرر)\b.{0,45}\b(?:اغتيال|مجزره|مجزرة|مذبحه|مذبحة)\b", _fold(title or "")))


def unsupported_purpose(script):
    title = _fold(script.get("title") or "")
    if violent_analogy(title):
        return True
    purpose = r"\b(?:لتفادي|لتجنب|ليهرب|للهروب|للافلات|ليفلت|كي يهرب|كي يتجنب|كي يفلت)\b"
    parts = re.split(purpose, title, maxsplit=1)
    if len(parts) != 2:
        return False
    from .reel_council import answer_scenes, _terms
    action, outcome = map(_terms, parts)
    for _, scene in answer_scenes(script):
        quote = _fold(scene.get("quote_arabic") or "")
        if (re.search(purpose + r"|\b(?:لان|لانه|تفاديا|لتفادي|يسعي|يريد|يهدف)\b", quote)
                and action & _terms(quote) and outcome & _terms(quote)):
            return False
    return True


PURPOSE_NOTE = "لا تنسب دافعًا لا يربطه شاهد واحد بالفعل. لا تحوّل تشبيهًا تاريخيًا إلى توقع تكرار العنف. اسأل عن الخطوة أو الأثر الذي يشرحه المقطع الأول."


def authority_symbol(concept):
    fields = [concept.get(k) for k in ("idea_ar", "prompt_en", "reading", "reading_ar")]
    for piece in concept.get("pieces") or []:
        if isinstance(piece, dict):
            fields.extend(piece.get(k) for k in ("name_ar", "element_en"))
    text = " ".join(str(v) for v in fields if v)
    return bool(re.search(r"\bgavels?\b|judge.s hammer|مطرق[ةه]\s+(?:ال)?(?:قضا|قاض|محكم)|رداء\s+(?:ال)?قاض", text, re.I))


def biased_quote(text):
    # An optional maxim must not discredit demonstrators by association.
    body = _fold(text or "")
    return bool(re.search(r"\b(?:الجماهير|الحشود|الشعوب|الجمهور|الجموع)\b", body)
                and re.search(r"اوهام|تخدع|خداع|غبيه|جاهله|قطيع|لا تفكر|لا تعقل", body))


def normalize_spelling(draft):
    """Only propagate unambiguous, sourced orthographic variants in editable Arabic."""
    variants = {}
    for item in draft.get("name_corrections") or []:
        old, new = item.get("from", "").split(), item.get("to", "").split()
        if not item.get("sources") or len(old) != len(new):
            continue
        for a, b in zip(old, new):
            if len(a) >= 5 and _fold(a) == _fold(b) and re.fullmatch("[ء-ي]+", a) and re.fullmatch("[ء-ي]+", b):
                variants.setdefault(a, set()).add(b)
    script = draft["script"]

    def fix(text):
        for old, choices in variants.items():
            if len(choices) == 1:
                text = re.sub(r"(?<!\w)([وفبل]?)" + old + r"(?!\w)", lambda m: m[1] + next(iter(choices)), text)
        return text

    for key in ("title", "question"):
        if script.get(key):
            script[key] = fix(script[key])
    for scene in script.get("scenes", []):
        if scene.get("kind") in ("title_card", "narration", "question") and scene.get("text"):
            scene["text"] = fix(scene["text"])
