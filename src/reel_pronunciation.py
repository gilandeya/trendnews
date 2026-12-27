"""قواعد نطق الأعلام في الريل، على نسخة الصوت وحدها."""
from . import tts


def _name_end(word: str, provider: str | None) -> str:
    """في #2201 سُمعت حركة رغم إرسال «تَعِزّْ». نجرّب السكون وحده على الحرف الأخير
    للصوتين في ElevenLabs، دون تغيير شدة داخلية أو قلب نهاية مثل «عَلِيّ» إلى مدّ.
    ننظّف العلامات المزدوجة قبل الوقف لأن _waqf_word يُبقي الكلمة إن وجد سكونًا.
    """
    word = tts._waqf_word(tts._bare_end(word))
    if provider == "elevenlabs" and word.endswith("ّْ") and word[-3] not in "وي":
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
    ends, internal = set(), set()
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
                    ends.update(range(i, j))
                else:
                    internal.update(range(i, j))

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


def connected_speech(text: str) -> str:
    """وصل تراكيب مأمونة في مدخل ElevenLabs دون عبور علامات الوقف أو تغيير النص المرئي."""
    words = list(tts._WORD_RE.finditer(text))
    out, pos = [], 0
    for i, (left, right) in enumerate(zip(words, words[1:])):
        gap = text[left.end():right.start()]
        if left.start() < pos or not gap or gap.strip(" \t"):
            continue
        first, second = (tts.strip_tashkeel(m.group()) for m in (left, right))
        if first in ("لماذا", "ولماذا", "فلماذا", "كيف", "وكيف", "فكيف") and second in _WASL_VERBS:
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


def pause_filter(pauses, duration, silence):
    """Remove only the middle of excessive silences. Keep both phoneme boundaries."""
    filters = []
    tail = 0.0
    keep = max(.30, silence)
    for start, end in pauses:
        if not (0 <= start < end <= duration + .03):
            continue
        if start >= .08 and abs(duration - end) <= .03:
            tail = duration - start
        elif end - start > 2 * keep and end < duration - .05:
            # Audio frames, not samples: leave a generous margin on both sides.
            filters.append(f"between(t,{start+keep/2:.5f},{end-keep/2:.5f})")
    chain = []
    if tail > silence + .01:
        chain.append(f"atrim=end={duration-tail+silence:.5f}")
    if filters:
        chain += ["aselect='not(" + "+".join(filters) + ")'", "asetpts=N/SR/TB"]
    if tail <= silence + .01:
        chain.append(f"apad=pad_dur={max(0, silence-tail):.5f}")
    return ",".join(chain)
