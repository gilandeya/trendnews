"""Quote safeguards independent of a previous speaker or translation audit."""
from __future__ import annotations

import re
import unicodedata


def _words(text):
    # Ignore typography only. Keep digits, names and every qualifier in order.
    text = "".join(c for c in unicodedata.normalize("NFC", text)
                   if c != "ـ" and unicodedata.category(c) != "Mn")
    return re.findall(r"\w+", text)


def _arabic_original(clip):
    original = " ".join((clip.get("quote_original") or "").split())
    if (clip.get("language") or "").split("-")[0].lower() == "ar" and re.search("[ء-ي]", original):
        return original
    return ""


def restore_arabic(clip, cfg):
    """Keep the transcript for Arabic speakers without changing the archived point."""
    from .youtube_bites import screen_text_ok
    original = _arabic_original(clip)
    if original and screen_text_ok(original, cfg) and _words(original) != _words(clip.get("quote_arabic") or ""):
        return dict(clip, quote_arabic=original)
    return clip


# Only adjacent negatives. 'not ... not', 'not only', or two unrelated
# statements are not evidence that polarity was reversed.
_DOUBLE = re.compile(r"\b(?:[a-z]+n't|not)\s+not\s+(?P<verb>[a-z]+)\b")
_NEG = r"[وف]?(?:لا|لم|لن|ما|ليس[توا]?|غير|عدم)"
_PAIR = re.compile(rf"\b{_NEG}\b(?:\s+\w+){{0,4}}\s+(?:ان\s+)?(?:{_NEG}|الا)\b")
_WANT = r"[وف]?(?:[ياتن]ريد|[ياتن]رغب)"
_DESIRE = re.compile(rf"\b{_WANT}\b")
_NEG_WANT = re.compile(rf"\b{_NEG}\s+{_WANT}\s+(?:الا|ان\s+لا|في\s+(?:عدم|الا))\b")


def risk(clip):
    """Return an unresolved, actionable discrepancy, never silently invert an ASR guess."""
    original = _arabic_original(clip)
    translation = clip.get("quote_arabic") or clip.get("text_ar") or ""
    if original and _words(original) != _words(translation):
        return "استخدم كلام المتحدث العربي نفسه مع إبقاء النفي والاحتمال والأسماء كما نطقها."
    source = (clip.get("quote_original") or clip.get("text_original") or "").casefold().replace("’", "'")
    match = _DOUBLE.search(source)
    if not match:
        return ""
    # Limit the comparison to the relevant predicate where possible. A later
    # 'not staying, not meeting' cannot rescue 'لا يريد' earlier in the clip.
    sentences = [s for part in re.split(r"[.،,؛;!?؟\n]+", translation)
                 if (s := " ".join(_words(part)).replace("أ", "ا").replace("إ", "ا"))]
    if match["verb"] in ("want", "wish"):
        relevant = [s for s in sentences if _DESIRE.search(s)]
        if relevant and all(_NEG_WANT.search(s) or not re.search(rf"\b(?:{_NEG}|الا)\b", s) for s in relevant):
            return ""
    elif len(sentences) == 1 and _PAIR.search(sentences[0]):
        return ""
    return ("في التفريغ الإنجليزي نفي مزدوج متتابع. تحقّق من الصوت والسياق ولا تختزله إلى نفي واحد. "
            "صحّح الترجمة إن اتضح المعنى وإلا استبعد المقطع.")


def findings(script):
    return [dict(code="quote_integrity", severity="block", point_id=scene.get("point_id"),
                 message=f"المقطع [{i}] {reason}")
            for i, scene in enumerate(script.get("scenes") or [], 1)
            if scene.get("kind") == "clip" and (reason := risk(scene))]
