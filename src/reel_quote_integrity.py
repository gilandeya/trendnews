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
    if match["verb"] in ("want", "wish", "wanna"):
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


def _spoken(text):
    text = text.lower().replace("’", "'")
    text = re.sub(r"\bwanna\b", "want to", text)
    text = re.sub(r"\bdoesn't\b", "does not", text)
    return " ".join(re.findall(r"[a-z]+", text))


def timed_candidate(clip, point, cfg):
    """Only propose a literal repair when timed speech corroborates the entire predicate."""
    from .youtube_bites import screen_text_ok
    if (point.get("audio_status") != "ok" or not point.get("audio_words")
            or clip.get("language") != "en" or not risk(clip)
            or point.get("quote_original") != clip.get("quote_original")
            or not point.get("video_url") or point["video_url"] != clip.get("video_url")):
        return None
    source = clip["quote_original"]
    if len(_DOUBLE.findall(source.casefold().replace("’", "'"))) != 1:
        return None
    # Keep the subject, location and the rest of the utterance unchanged.
    clauses = re.split(r"(?<=[.!?])\s+", source.strip())
    caption = clip.get("quote_arabic") or ""
    ar_clauses = re.split(r"(?<=[.!؟])\s+", caption.strip())
    if len(clauses) != len(ar_clauses):
        return None
    try:
        lo = max(float(point["start"]), float(clip["start"]))
        hi = min(float(point["end"]), float(clip["end"]))
        words = []
        for a, b, token in point["audio_words"]:
            if lo <= float(a) < float(b) <= hi:
                words.append((float(a), float(b), str(token)))
    except (TypeError, KeyError, ValueError):
        return None
    if not words or any(y[0] < x[0] or y[1] < x[1] for x, y in zip(words, words[1:])):
        return None
    heard = " " + _spoken(" ".join(t for _, _, t in words)) + " "
    for i, clause in enumerate(clauses):
        phrase = _spoken(clause)
        match = re.fullmatch(r"(he|she) does not not want to be (here|there)(?: (?:on|in|at) .+)?", phrase)
        if not match or heard.count(" " + phrase + " ") != 1:
            continue
        if re.search(r"\b(?:not|never|unless|but|if|or|without)\b", phrase.split("want to be ")[1]):
            continue
        verb, aux = ("يريد", "يكون") if match[1] == "he" else ("تريد", "تكون")
        location = "هنا" if match[2] == "here" else "هناك"
        before = f"لا {verb} أن {aux} {location}"
        if (not re.match(re.escape(before) + r"(?:[.،!؟]|$| في | يوم | عند )", ar_clauses[i])
                or caption.count(before) != 1):
            continue
        fixed = caption.replace(before, f"لا {verb} ألّا {aux} {location}", 1)
        if screen_text_ok(fixed, cfg) and not risk(dict(clip, quote_arabic=fixed)):
            return dict(clip, quote_arabic=fixed, timed_negation=True)
    return None
