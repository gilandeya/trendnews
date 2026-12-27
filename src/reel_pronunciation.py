"""قواعد نطق الأعلام في الريل، على نسخة الصوت وحدها."""
import re
from copy import deepcopy

from . import tts


def _name_end(word: str, provider: str | None) -> str:
    """لا نجمع الشدة والسكون في آخر الكلمة لدى ElevenLabs. الشدة الداخلية تبقى."""
    word = tts._waqf_word(tts._bare_end(word))
    if provider == "elevenlabs" and word.endswith("ّْ"):
        return word[:-2] + "ْ"
    return word


def narration_forms(text: str) -> str:
    """اضبط المفرد قبل الوقف الذي يحوّل التاء المربوطة إلى هاء في الصوت."""
    def replace(match):
        word = match.group()
        return tts.force_form(word, "الدَّوْلَة") or word

    return tts._WORD_RE.sub(replace, text)


def spoken_names(text: str, nouns: list, memory: dict, cfg, *, provider: str | None = None) -> str:
    """سكّن كل جزء من اسم الشخص، واكتفِ بنهاية الأعلام الأخرى مع إبقاء المدّ."""
    cc = cfg.path("reel.tts.consistent_forms") or {}
    names = set(memory or {})
    if cc.get("enabled"):
        names.update(cc.get("fixed") or {})
    people = {n["text"] for n in nouns or [] if n.get("text") and n.get("kind") == "person"}
    names.update(n["text"] for n in nouns or [] if n.get("text") and n.get("kind") != "number")
    words = list(tts._WORD_RE.finditer(text))
    bare = [tts.strip_tashkeel(m.group()) for m in words]
    ends, internal, people_starts = set(), set(), set()
    for name in names:
        tokens = tts.strip_tashkeel(name).split()
        if not tokens:
            continue
        for i in range(len(words) - len(tokens) + 1):
            j = i + len(tokens) - 1
            if bare[i + 1:j + 1] != tokens[1:]:
                continue
            first = bare[i]
            if (tts.force_form(first, tokens[0]) is not None or
                    first in ("ل" + tokens[0], "ول" + tokens[0], "فل" + tokens[0])):
                ends.add(j)
                if name in people:
                    people_starts.add(i)
                    ends.update(range(i, j))
                else:
                    internal.update(range(i, j))

    if provider == "elevenlabs":
        for i, m in enumerate(words):
            # Explicit waqf survives even if the person is only mentioned in narration.
            if m.group().endswith(("ّْ", "ّْ")):
                ends.add(i)
            if i + 1 == len(words) or text[m.end():words[i + 1].start()].strip():
                continue
            # A definite nisba after an office, immediately before a name.
            # Do not silence the same adjective in ordinary connected speech.
            if not (bare[i].startswith("ال") and bare[i].endswith("ي") and "ّ" in tts._GROUP_RE.findall(m.group())[-1]):
                continue
            if not i or bare[i - 1] not in {"الوزراء", "الرئيس", "الوزير", "المتحدث", "السفير", "النائب", "المحلل", "الكاتب", "الخبير"}:
                continue
            if i + 1 in people_starts or (i + 2 < len(words) and words[i + 1].group().endswith(("ْ", "ّْ"))
                                         and words[i + 2].group().endswith(("ْ", "ّْ"))):
                ends.add(i)

    out, pos = [], 0
    for i, m in enumerate(words):
        word = m.group()
        # طه اسم قائم بذاته، لا مقطع من كلمة مثل «وسطه» أو «طهارة».
        if bare[i] in ("طه", "وطه", "فطه", "لطه", "بطه", "ولطه", "فبطه", "وبطه", "فلطه"):
            word = "".join(tts._GROUP_RE.findall(word)[:-2]) + "طَاهَا"
        elif i in ends:
            word = _name_end(word, provider)
        elif i in internal:
            word = tts._bare_end(word)
        else:
            continue
        out.extend((text[pos:m.start()], word))
        pos = m.end()
    return "".join(out) + text[pos:]


# تهجئة صوتية فقط. لا نحذف ألفًا اعتمادًا على الرسم وحده (مثل أسماء الأعلام).
_WASL_VERBS = {
    "اجتمع": "جْتَمَع", "اتفق": "تَّفَق", "اختلف": "خْتَلَف",
    "انتقل": "نْتَقَل", "اختار": "خْتَار", "انسحب": "نْسَحَب",
    "انتهى": "نْتَهَى", "انتشر": "نْتَشَر", "استمر": "سْتَمَرّ", "اجتاز": "جْتَاز",
    "انقسم": "نْقَسَم", "ارتفع": "رْتَفَع", "انخفض": "نْخَفَض",
}


def _bound_time(word):
    return tts.strip_tashkeel(word) in {"بعد", "وبعد", "فبعد", "قبل", "وقبل", "فقبل"}


def connected_speech(text: str) -> str:
    """وصل تراكيب مأمونة في مدخل ElevenLabs دون عبور علامات الوقف أو تغيير النص المرئي."""
    words = list(tts._WORD_RE.finditer(text))
    out, pos = [], 0
    for i, (left, right) in enumerate(zip(words, words[1:])):
        gap = text[left.end():right.start()]
        if left.start() < pos or not gap or gap.strip(" \t"):
            continue
        first, second = (tts.strip_tashkeel(m.group()) for m in (left, right))
        # Fully marked hamzat al-wasl (اِعْتِقَال / اعْتِقَال) after a vowel.
        # A bare alif alone is insufficient evidence. Never join across punctuation.
        if (_bound_time(left.group()) and left.group().endswith(("َ", "ِ", "ُ"))
                and re.match(r"^اِ?[ء-ي]ْ", right.group()) and not second.startswith("ال")):
            joined = left.group() + re.sub("^اِ?", "", right.group())
        elif first in ("لماذا", "ولماذا", "فلماذا", "كيف", "وكيف", "فكيف") and second in _WASL_VERBS:
            prefix = {"و": "وَ", "ف": "فَ"}.get(first[0], "")
            question = "كَيْفَ" if first.endswith("كيف") else "لِمَاذَ"
            groups = tts._GROUP_RE.findall(right.group())
            if "ُ" in groups[0]:
                continue
            stem = "".join(groups[1:]) if any(len(g) > 1 for g in groups[1:-1]) else _WASL_VERBS[second] + groups[-1][1:]
            joined = prefix + question + stem
        elif first == "كل" and second.startswith("ال") and len(second) > 3 and second[2] in "أإآبجحخعغفقكمهويتثدذرزسشصضطظلن":
            # نحفظ الإعراب المشكول. لا نخمن إعراب «كل» إلا بعد فعل اتصل به ضمير المفعول.
            marks = tts._GROUP_RE.findall(left.group())[-1][1:]
            vowel = next((v for v in "َُِ" if v in marks), None)
            if not vowel:
                if not i or marks.strip("ّ") or text[words[i-1].end():left.start()].strip(" \t"):
                    continue
                if tts.strip_tashkeel(words[i-1].group()) not in ("خالفه", "وخالفه", "أيده", "وأيده"):
                    continue
                vowel = "ُ"
            root = "".join(tts._GROUP_RE.findall(right.group())[2:])
            if second[2] in "تثدذرزسشصضطظلن":
                # Only assimilate an explicitly geminated sun letter.
                if "ّ" not in tts._GROUP_RE.findall(root)[0]:
                    continue
                joined = "كُلّ" + vowel + root
            else:
                joined = "كُلّ" + vowel + "لْ" + root
        else:
            continue
        out.extend((text[pos:left.start()], joined))
        pos = right.end()
    return "".join(out) + text[pos:]


def sentence_end(text):
    """Recheck waqf after name and number expansion, preserving visible punctuation."""
    match = re.search(r'([ء-ي][ء-يً-ْٰ]*)([.؟?!…»”"\]\s)]*)$', text)
    if not match:
        return text
    word, suffix = match.groups()
    # An explicit sukun plus a trailing case mark can survive apply_waqf.
    clean = re.sub(r"ْ[ً-ِ]+$", "ْ", word)
    final = tts._waqf_word(clean)
    return text[:match.start()] + final + suffix


def is_question(text):
    return bool(re.search(r'[؟?][؟?!»”"\]\s)]*$', text))


def synthesize_line(synthesize, session, spoken, voice):
    """Use a sentence-local settings copy so the next narration and cache stay independent."""
    if not (is_question(spoken) and getattr(session, "provider", None) == "elevenlabs"
            and isinstance(session, tts.VoiceSession) and getattr(synthesize, "__self__", None) is session
            and session.cfg.path("reel.tts.elevenlabs.model") == "eleven_multilingual_v2"):
        return synthesize(spoken, voice)
    original = session.cfg
    local = deepcopy(original)
    el = local.path("reel.tts.elevenlabs")
    el["voice_settings"] = {"stability": .36, "style": .27, "similarity_boost": .75,
                            **(el.get("voice_settings") or {})}
    try:
        session.cfg = local
        return synthesize(spoken, voice)
    finally:
        session.cfg = original


def _clause_stops(sentence):
    """Approximate punctuation on the voiced timeline, excluding sentence edges."""
    bare = tts.strip_tashkeel(sentence)
    words = list(re.finditer(r"\w+", bare))
    total = sum(len(w.group()) for w in words)
    count, stops = 0, []
    for left, right in zip(words, words[1:]):
        count += len(left.group())
        gap = bare[left.end():right.start()]
        if gap.strip():
            stops.append(count / total)
    return stops, len(words)


def pause_filter(pauses, duration, silence, *, sentence=""):
    """Remove only the middle of excessive silences. Keep both phoneme boundaries."""
    filters = []
    tail = 0.0
    stops, words = _clause_stops(sentence)
    valid = [(a, min(b, duration)) for a, b in pauses if 0 <= a < b <= duration + .03 and a < duration]
    voiced = duration - sum(b - a for a, b in valid)
    elapsed = 0.0
    for start, end in valid:
        keep = max(.30, silence)
        # Remove all measured gaps from the time estimate, including trailing
        # silence. Preserve breathing room around possible punctuation.
        position = start - elapsed
        elapsed += end - start
        inside = start >= .08 and end < duration - .08
        if words >= 2 and inside and voiced > 0:
            if all(abs(position - voiced * p) > min(.55, voiced * .26) for p in stops):
                keep = .040
        if start >= .08 and abs(duration - end) <= .03:
            tail = duration - start
        elif end - start >= max(.115, 2 * keep) and inside:
            # Cut only the centre of detected silence, in small frames (5 ms at 48 kHz).
            filters.append(f"between(t,{start+keep/2:.5f},{end-keep/2:.5f})")
    chain = []
    if tail > silence + .01:
        chain.append(f"atrim=end={duration-tail+silence:.5f}")
    if filters:
        chain += ["asetnsamples=n=240:p=0", "aselect='not(" + "+".join(filters) + ")'", "asetpts=N/SR/TB"]
    if tail <= silence + .01:
        chain.append(f"apad=pad_dur={max(0, silence-tail):.5f}")
    return ",".join(chain)
