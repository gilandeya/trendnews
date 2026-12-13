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


def spoken_names(text: str, nouns: list, memory: dict, cfg, *, provider: str | None = None) -> str:
    """سكّن نهاية العلم ولو غاب من تحليل هذه الجملة، مع إبقاء المدّ والوصل داخل الاسم."""
    cc = cfg.path("reel.tts.consistent_forms") or {}
    names = set(memory or {})
    if cc.get("enabled"):
        names.update(cc.get("fixed") or {})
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
