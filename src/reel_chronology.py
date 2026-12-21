"""Conservative checks on dated publisher descriptions. Never rewrite guest speech."""
import re

from .meta_original import _fold

_MEETING = re.compile(r"\b(?:[وفبل]?(?:ال)?(?:لقاء|لقائ|اجتماع|قمه|زياره|زيارت)\w*|meet(?:ing)?|summit|visit)\b")
_PLAN = re.compile(
    r"\b(?:ال)?(?:لقاء|اجتماع|قمه|زياره) (?:ال)?(?:مرتقب|مقرر|منتظر|مقبل|متوقع)\w*\b"
    r"|\b(?:عشيه|قبيل|قبل موعد|تمهيدا ل|يستعد|يتوجه|من المقرر|من المنتظر|من المتوقع) .{0,50}?(?:لقاء|لقائ|اجتماع|زياره|يلتقي)"
    r"|\b(?:سيلتقي|ستلتقي|سيجتمع|سيزور|ستزور)\b"
    r"|\b(?:(?:upcoming|scheduled|planned|forthcoming|expected) (?:meeting|visit|summit)"
    r"|(?:will|set to|scheduled to|plans to|expected to|going to) (?:meet|visit)|ahead of (?:the |a )?(?:meeting|summit|visit))\b")
_DONE = re.compile(r"\b(?:التقي|التقت|اجتمع|اجتمعت|انعقد الاجتماع|انعقدت القمه|عقدا اجتماعا|اختتم اللقاء|اختتمت القمه|التقيا|عقب اللقاء|بعد الاجتماع|met with|held talks|met yesterday|has met)\b")
_NEGATED = re.compile(r"\b(?:[وف]?لم يلتق[ي]?ا?|[وف]?لم يجتمع[ا]?|لم ينعقد|لم يعقد|لم يتم اللقاء|نفي انعقاد|لم يحدث اللقاء|did not meet|not (?:yet )?met|never met|cancelled|canceled|الغي اللقاء|اجل اللقاء)\b")
_SUCCESSION = re.compile(r"\b(?:يخلف|سيخلف|يحل محل|مرشح لرئاسه|تولي[ه]? رئاسه|تسلم[ه]? منصب|اصبح رئيس|تولي المنصب)\b")
_SPECIFIC = re.compile(r"\b(?:رئيس(?:ه)? (?:الوزراء|الحكومه)|prime minister)\b")
_PAST = re.compile(r"\b(?:اختصر|اختصرت|انهي|انهت|غادر|غادرت|عاد|عادت|اسفر|اثمر|حقق|حسم|نتج عن|اتفقا|زار|زارت)\b")
_FUTURE = re.compile(r"\b(?:مرتقب\w*|المرتقب\w*|المقرر\w*|المتوقع\w*|المقبل\w*|يعتزم|مخطط\w*|يخطط|سيلتقي|سيزور|يستعد|عشيه|قبيل|يرتقب|يتوقع|المزمع\w*)\b")

TIME = "اللقاء أو الزيارة مرتقبان بحسب الوصف. اذكر التوقيت صراحة في السياق ولا تفترض في السرد أو الأسئلة أن اللقاء عُقد أو أن الزيارة انتهت."
OFFICE = "في قصة اللقاء استخدم اسم الشخصية دون لقب رئيس الحكومة. احذف تخمين الخلافة وموعدها. لا تستنتج انتقال السلطة من العنوان أو توقع ضيف."


def text(value):
    return _fold(value or "").casefold()


def signals(description):
    """Keep negation and time qualifiers even if the writer quoted only the object."""
    found = set()
    for sentence in re.findall(r"[^.!?؟؛\n]+[?؟]?", description or ""):
        if sentence.endswith(("؟", "?")):
            continue
        s = text(sentence)
        if _NEGATED.search(s):
            found.add("negative")
        elif _PLAN.search(s):
            found.add("expected")
        elif _DONE.search(s) and not re.search(r"\b(?:اذا|لو|ان كان|هل|would|if|whether)\b", s):
            found.add("reported")
    return found


def brief(topic):
    subject = text(topic.get("title"))
    rows = topic.get("_event_rows") or []
    if not rows:
        return ""
    guide = []
    if _MEETING.search(subject) and any("expected" in signals(r.get("description")) for r in rows):
        guide.append("يوجد وصف استباقي. اختر expected واستشهد بعبارة التوقيت كاملة ما لم يثبت الانعقاد لاحقًا بمصدرين. " + TIME)
    if _SPECIFIC.search(subject) and _MEETING.search(subject):
        guide.append(OFFICE)
    return " ".join(guide)


def cited_signals(description, quote):
    """Include the whole sentence, even when a quote omits the tense or a negation."""
    pieces = re.split(r"(?<=[.!?؟؛])\s+|\n+", description)
    matches = [signals(s) for s in pieces if quote.rstrip(".!?؟؛") in s]
    if len(matches) == 1:
        return sorted(matches[0])
    if len(matches) > 1:
        return []
    # A multi-sentence quotation must not drop a qualifier at either end.
    start = description.find(quote)
    if start < 0 or description.count(quote) != 1:
        return []
    before = re.split(r"[.!?؟؛\n]", description[:start])[-1]
    after = re.split(r"[.!?؟؛\n]", description[start+len(quote):])[0]
    return sorted(signals(before + quote + after))


def constrain(record, subject, rows):
    """Attach only policy flags. Private descriptions stay out of the public draft."""
    if not record or not rows or record.get("note"):
        return
    subject = text(subject)
    if not _MEETING.search(subject):
        return
    record["meeting_checked"] = True
    if _SPECIFIC.search(subject):
        record["check_office"] = True
    states = [set(ref.get("timing", [])) for ref in record.get("sources", [])]
    if record.get("status") == "reported":
        if any("negative" in s for s in states):
            record["note"] = "ورد نفي أو إلغاء في الشاهد. راجع زمن اللقاء ولا تصفه كأمر واقع."
        elif any("expected" in s for s in states):
            record["note"] = "ورد في الشاهد توقيت مستقبلي. " + TIME
        elif sum(s == {"reported"} for s in states) < 2:
            record["note"] = "لم يثبت انعقاد اللقاء بفعل صريح في مصدرين. افصل الإعلان عن الانعقاد واستشهد بالعبارة كاملة."
    if record.get("status") == "expected" and any(s & {"reported", "negative"} for s in states):
        record["note"] = "تعارض زمني في الشواهد. راجع أحدث وصف للحدث نفسه وافصل بين اللقاءات المختلفة."
    elif record.get("status") == "expected" and not any("expected" in s for s in states):
        record["note"] = "اختر وصفًا يذكر توقيت اللقاء المرتقب صراحة."


def warning(draft):
    record = draft.get("event_review") or {}
    script = draft.get("script") or {}
    subject = text(draft.get("event") or draft.get("title"))
    if not record.get("check_office") and not record.get("meeting_checked") and not _MEETING.search(subject):
        return ""
    lines = [text(s.get("text")) for s in script.get("scenes", [])
             if s.get("kind") in ("title_card", "narration", "question")]
    spoken = " ".join(lines + [text(script.get("title")), text(script.get("question"))])
    if record.get("check_office") or (_SPECIFIC.search(subject) and _MEETING.search(subject)):
        # A title in the topic must not leak into narration as a credential.
        if _SUCCESSION.search(spoken) or _SPECIFIC.search(spoken):
            return OFFICE
    if record.get("status") == "expected" and (record.get("meeting_checked") or _MEETING.search(subject)):
        context = " ".join(text(s.get("text")) for s in script.get("scenes", [])
                           if s.get("kind") == "narration" and s.get("role") == "context")
        premature = any(_DONE.search(line) or _NEGATED.search(line)
                        or (_PAST.search(line) and re.search(r"لقا[ءئ]|اجتماع|زيار|قمه|اتفقا", line))
                        for line in lines + [text(script.get("title")), text(script.get("question"))])
        if (not _PLAN.search(context) and not _FUTURE.search(context)) or premature:
            return TIME
    return ""


def stale(draft):
    record = draft.get("event_review") or {}
    return bool(warning(draft) or (record.get("status") == "reported" and not record.get("meeting_checked")
                                  and _MEETING.search(text(draft.get("event")))))
