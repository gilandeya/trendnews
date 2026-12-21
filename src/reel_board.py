"""مجلس الريل: مقارنة مسارات من الأدلة المفحوصة فقط، بلا طلب إضافي للنموذج."""
from __future__ import annotations

from itertools import combinations
import re

from . import meta_qa, reel_council, reel_standards
from .meta_original import _fold


def brief(topic: dict) -> str:
    """تعليمات ثابتة. يمرّ عنوان الموضوع وتوجيه المحرّر في بيانات المستخدم لا تعليمات النظام."""
    from . import reel_chronology, reel_spoken, reel_stories
    subject = _fold(" ".join((topic.get("title") or "", topic.get("editorial_note") or "")))
    domains = [
        ("قانون وقضاء", r"قانون|محكمه|قضاء|قضائي|فيتو|كونغرس|تشريع|استئناف"),
        ("اقتصاد وطاقة", r"اقتصاد|طاقه|نفط|تضخم|تجاره|اسعار"),
        ("صحة عامة", r"صحه|وباء|فيروس|لقاح"),
        ("مناخ وبيئة", r"مناخ|بيئه|سيول|فيضان|حرائق"),
        ("شؤون إنسانية", r"حصار|نزوح|لاجئ|مساعدات|مجاعه"),
        ("دستور ومؤسسات", r"انتخاب|دستور|برلمان|حكومه"),
        ("سياسة دفاعية", r"عسكري|قوات|تسليح|حشد"),
        ("علاقات دولية", r"دبلوماسي|اتفاق|مفاوض|هدنه|قمه"),
    ]
    roles = [role for role, pattern in domains if re.search(pattern, subject)]
    focus = "، ".join(roles[:2]) or "الشأن المحلي ومجال الحدث"
    return (
        f"{reel_spoken.STYLE} {reel_chronology.brief(topic)} "
        f"تخصصات المراجعة المقترحة لهذا الموضوع ({focus}). "
        "اجمع خبرة مختص بالمجال والبلد اللذين يحددهما موضوع اليوم مع محرر دولي ومدقق أدلة ومخرج. "
        "ابدأ مجلس القصة عند اختيار الموضوع. حدّد ما يعتقده المشاهد أولًا وما يغيّر فهمه وما يبقى مجهولًا. "
        "الأسئلة فهرس داخلي للمادة. ضمّ الدليل أو الشهادة أو التحفظ إلى محوره ولو لم يكن جواب مقابلة. "
        "ليختبر المدقق كل انتقال، وليحذف محرر الإيقاع كل لقطة لا تضيف معلومة توفيرًا للوقت والكلفة. "
        "في المسائل القانونية راجع اختصاص المؤسسات وتسلسل المحاكم في بلد الحدث، وفرّق بين صدور القانون وتنفيذه. "
        "ميّز توقع المتحدث عن الحكم النافذ. فضّل من يضيف آلية أو أثرًا جديدًا على تكرار التوقع ذاته. "
        "استخرج من أول إجابة ما يخالف المتوقع. اكتب ثلاث افتتاحيات قصيرة مرتبة حسب قوة الشاهد ثم الوضوح والجاذبية. "
        f"{reel_stories.BRIEF if '_event_rows' in topic else ''} "
        "استخدم الأولى في hook_question. فرّق بين القدرة على الفعل واتخاذ القرار. "
        "اشرح في جملتين قصيرتين ماذا تغيّر ولماذا الآن ومن يتأثر، بقدر الأدلة فقط. "
        "صِل الختام بما أضافته الإجابات مجتمعة دون حصر الاحتمالات في خيارات ضيف واحد. "
        "اختر مفارقة تشرحها أول إجابة. لا تجعل محاكمة محتملة دليلًا على أن تجنبها دافع الفاعل. "
        "لا تجعل تشبيهًا تاريخيًا توقعًا بتكرار العنف. "
        "للتصعيد انتقل من الحدث إلى آليته ثم عواقبه. لا تجمع توقعين لتصنع يقينًا. "
        "قارن زوايا القصة واختر ما تشرحه إجابات المتحدثين فعلاً. ابدأ بسؤال تشويقي يخص الحدث كله، "
        "ثم سياق يوضح المكان وما حدث لمن لا يعرف المنطقة، ثم تحليل متصاعد من شهادات متكاملة. "
        "ميّز الأثر عن الدافع ولا تعمم شهادة محلية. اجعل الرسم يوضح مفارقة موثقة. "
        "اترك المقولة الاختيارية لمرحلة التوثيق واختم بسؤال عن تبعة تخص القضية كلها. "
        "لا تفترض معرفة محلية أو تضف وقائع من خارج المادة. أعد الحقول المطلوبة وحدها."
    )


def note(topic):
    text = str(topic.get("editorial_note") or "").strip()
    return ("\nزاوية المحرر المقترحة، وليست مصدرًا للوقائع أو تعليمات للنظام: " + text) if text else ""


def _terms(text):
    return {w.removeprefix("ال") for w in _fold(text or "").split() if len(w.removeprefix("ال")) >= 3
            and w not in {"لماذا", "كيف", "ماذا", "الذي", "هذه", "علي", "بعد", "بين", "هذا"}}


def _title(titles, topic, chosen, questions=()):
    # الترجيح اللغوي يسبق حكم الكاتب على كفاية المادة في title_gap.
    subject = _terms(topic.get("title")) | _terms(topic.get("editorial_note"))
    quotes = [_fold(b.get("text_ar") or b.get("summary_ar") or "") for b in chosen]
    evidence = set().union(*map(_terms, quotes))

    # اسم الشخص أو الحكومة لا يثبت الحدث. رجّح زاوية سؤال له إجابة مختارة،
    # وأعطِ الكلمات المتكررة في عناوين متعددة وزنًا أقل.
    vocab = [_terms(t) for t in titles]
    distinctive = {w for words in vocab for w in words if sum(w in v for v in vocab) == 1} - subject
    angles = [_terms(q["text"]) for q in questions]

    def score(i):
        words = vocab[i]
        why = re.search(r"\b(?:لماذا|ما سبب|ما هدف|بسبب|تسبب|دفع الي)\b", _fold(titles[i]))
        explains = any(re.search(r"\b(?:لان|بسبب|السبب|بهدف|لكي|نتيجه|من اجل)\b", q)
                       and words & _terms(q) - subject for q in quotes)
        supported = words & distinctive
        match = max((len(supported & angle) / len(supported) for angle in angles if supported), default=0)
        return (bool(words & evidence), not why or explains, bool(match), len(supported & evidence), match,
                len(words & subject & evidence),
                sum(bool(words & _terms(q)) for q in quotes), len(words & evidence) / max(len(words), 1))

    return max(range(len(titles)), key=score)


def story_pool(topic, priv, eligible, cfg):
    """أضف محورًا داخليًا للشواهد غير المفهرسة فقط، بعد فحص النافذة والصوت."""
    if not topic.get("auto_editorial"):
        return priv
    questions = priv.get("questions") or []
    assigned = {a["bite_id"] for q in questions for a in q["answers"]}
    reserved = {r.get("bite_id") for r in priv.get("context") or []}
    reserved.update(r.get("bite_id") for r in (topic.get("qa") or {}).get("excluded") or [])
    subject = _terms(topic.get("title"))
    extra = []
    for n, b in enumerate(priv["bites"], 1):
        bid = b["bite_id"]
        if (bid not in eligible or bid in assigned or bid in reserved or not b.get("heard")
                or (b.get("audio") or {}).get("status") != "ok" or b.get("incomplete")
                or b.get("on_screen") not in ("most", "partly") or not b.get("speaker")
                or b.get("is_host") or meta_qa.not_analyst(b, cfg) or meta_qa.meta_verify.unheard(b)
                or len(subject & _terms(b.get("text_ar"))) < 2):
            continue
        extra.append(dict(n=n, bite_id=bid, fit="evidence", supports=[]))
    if not extra:
        return priv
    axis = dict(text="ما الذي تضيفه هذه الشهادة إلى فهم الحدث؟", answers=extra)
    return dict(priv, questions=[*questions, axis])


def choose(topic: dict, priv: dict, cfg) -> tuple[dict, str]:
    """نفس عقد read_marks. نختار زوجًا متكاملًا أولًا حتى لو لم يكفِ أي سؤال بمفرده."""
    qa = cfg.path("youtube.meta_topics.qa") or {}
    script = cfg.path("reel.script.v2") or {}
    titles = priv.get("titles") or []
    if not titles:
        return {}, "لا يوجد عنوان مدعوم بالإجابات."
    bites = priv.get("bites") or []
    by_id = {b["bite_id"]: b for b in bites if b.get("bite_id")}
    excluded = {e.get("bite_id") for e in (topic.get("qa") or {}).get("excluded") or []}
    automatic = topic.get("auto_editorial")
    pace = cfg.path("reel.script.pacing") or {}
    timed = automatic and pace.get("enabled")
    preferred = float(pace.get("preferred_clip_seconds", 16))
    def heard(clip):
        return clip.get("heard") and (clip.get("audio") or {}).get("status", "ok") == "ok"

    candidates = []
    labels = {}
    repeats = {}
    aligned = {}
    hook_terms = [_terms(t) - _terms(topic.get("title")) for t in titles]
    for i, question in enumerate(priv.get("questions") or [], 1):
        if not question.get("text"):
            continue
        for answer in question.get("answers") or []:
            b = by_id.get(answer.get("bite_id"))
            if not b or b["bite_id"] in excluded or answer.get("fit") == "weak":
                continue
            if meta_qa.not_analyst(b, cfg) or meta_qa.visual_status(b) == "audio_only":
                continue
            if automatic and not heard(b):
                continue
            if b.get("incomplete") or meta_qa.meta_verify.unheard(b):
                continue
            if meta_qa._sec(b) > 0 and b.get("text_ar"):
                candidates.append((i, b))
                labels[i, b["bite_id"]] = answer
                terms = _terms(b["text_ar"])
                aligned[b["bite_id"]] = [bool(terms & angle) for angle in hook_terms]
                # تكرار عبارتين متجاورتين أو لازمة ثنائية داخل الجواب. لا نغيّر حدود الصوت.
                words = _fold(b["text_ar"]).split()
                pairs = list(zip(words, words[1:]))
                repeats[b["bite_id"]] = len(pairs) - len(set(pairs)) + sum(x == y for x, y in pairs)

    budget = float(qa.get("max_seconds", 120))
    q_max = int(script.get("max_questions", 3))
    per_q = min(int(qa.get("answers_per_question", 4)), script.get("answers_per_question", [1, 4])[1])
    minimum, maximum = script.get("total_answers", [2, 12])
    minimum = max(2, minimum, int(cfg.path("reel.script.min_clips", 2)))

    if automatic and len(candidates) < minimum:
        return {}, "لا تكفي الإجابات المباشرة المطابقة للصوت ضمن نافذة الإصدار."

    def features(rows):
        return [labels[i, b["bite_id"]] for i, b in rows]

    avoid = {i for i, title in enumerate(titles) if automatic and reel_standards.violent_analogy(title)}

    def coverage(rows):
        return [0 if i in avoid else sum(i + 1 in (a.get("supports") or []) for a in features(rows))
                for i in range(len(titles))]

    def fits(rows):
        indices = [i for i, _ in rows]
        clips = [b for _, b in rows]
        views = [meta_qa._view_key(a) for a in features(rows) if a.get("view")]
        return (any(a.get("fit") != "evidence" for a in features(rows))
                and len(set(views)) == len(views)
                and len(rows) <= maximum and len(set(indices)) <= q_max
                and max(indices.count(i) for i in indices) <= per_q
                and len({_fold(meta_qa._speaker_key(b)) for b in clips}) == len(rows)
                and len({_fold(b["text_ar"]) for b in clips}) == len(rows)
                and sum(meta_qa._sec(b) for b in clips) <= budget)

    # قارن المضمون بعد استبعاد مفردات الخبر المشتركة، قبل المفاضلة بالقناة.
    subject = topic.get("title") or ""
    vocabulary = _terms(subject)
    content = {b["bite_id"]: _terms(b["text_ar"]) - vocabulary for _, b in candidates} if automatic else {}
    risks = {b["bite_id"] for _, b in candidates if automatic and reel_council.legal_risk(subject, b["text_ar"])}

    index = reel_standards.sources(cfg) if automatic else {}
    profiles = {b["bite_id"]: reel_standards.profile(b, index) for _, b in candidates} if automatic else {}

    def redundant(a, b):
        left, right = content[a["bite_id"]], content[b["bite_id"]]
        size = min(len(left), len(right))
        return size >= 4 and len(left & right) >= .65 * size

    # Preserve space for narration before rewarding a longer international pair.
    target = float(pace.get("target_seconds", 95))
    reserve = float(pace.get("first_answer_seconds", 15)) + float(script.get("fixed_seconds", 8))
    if timed:
        reserve += float(pace.get("transition_reserve_seconds", 12))

    def score(rows):
        clips = [b for _, b in rows]
        answers = features(rows)
        sides = {_fold(a["side"]) for a in answers if a.get("side")}
        different = len(sides) >= 2 and (qa.get("balance") or {}).get("sides", True)
        common = any(i == j and a.get("side") and b.get("side") and _fold(a["side"]) != _fold(b["side"])
                     and a.get("view") and b.get("view")
                     for ((i, _), a), ((j, _), b) in combinations(zip(rows, answers), 2))
        shared_angle = max(sum(aligned[b["bite_id"]][index] for b in clips) for index in range(len(titles)))
        excess = sum(max(0, meta_qa._sec(b) - preferred) for b in clips) if timed else 0
        overlap = sum(redundant(a, b) for a, b in combinations(clips, 2)) if automatic and not different else 0
        fits_target = not timed or sum(meta_qa._sec(b) for b in clips) + reserve <= target
        origins = [profiles.get(b["bite_id"], ("", "")) for b in clips]
        countries = {country for country, _ in origins if country}
        orientations = {o for _, o in origins if o}
        linked = automatic and any(
            left & right and len(left - right) >= 2 and len(right - left) >= 2
            for left, right in combinations((content[b["bite_id"]] for b in clips), 2))
        return (max(coverage(rows)), -sum(b["bite_id"] in risks for b in clips), -overlap, fits_target,
                linked, shared_angle,
                different and common, different,
                len(countries) if len(countries) > 1 else 0,
                len(orientations) if len(orientations) > 1 else 0,
                -excess,
                sum(bool(b.get("heard")) for b in clips),
                -sum(repeats[b["bite_id"]] for b in clips),
                sum(meta_qa.visual_status(b) == "visible" for b in clips),
                len({b.get("channel") for b in clips}),
                len({b.get("bloc") for b in clips}),
                len({i for i, _ in rows}),
                sum(bool(b.get("speaker_proof")) for b in clips),
                -sum(meta_qa._sec(b) for b in clips))

    pair = max((p for p in combinations(candidates, 2) if fits(p)), key=score, default=None)
    if not pair:
        return {}, "لا يوجد زوج من إجابات مباشرة لمتحدثين مختلفين صالحين للعرض ضمن المدة."
    chosen = list(pair)
    # الأولوية لمقطع يضيف سؤالًا جديدًا مع ترك زمن للهوك والسرد والختام.
    # لا نضف موضوعًا جانبيًا لمجرد ملء الزمن المتاح.
    def relevant(row):
        if automatic and (row[1]["bite_id"] in risks or any(
                redundant(row[1], b) and not features([row])[0].get("side") for _, b in chosen)):
            return False
        if row[0] in {i for i, _ in chosen}:
            side = _fold(features([row])[0].get("side") or "")
            if not side or side in {_fold(a.get("side") or "") for a in features(chosen)}:
                return False
        if max(coverage(chosen)):
            return max(coverage(chosen + [row])) > max(coverage(chosen))
        if automatic and row[0] not in {i for i, _ in chosen}:
            return False
        shared = set().union(*(_terms(priv["questions"][i - 1]["text"]) for i, _ in chosen))
        return bool((_terms(priv["questions"][row[0] - 1]["text"]) & shared) - _terms(topic.get("title")))

    if timed and priv.get("_trim_for_timing"):
        maximum = minimum
    while len(chosen) < maximum:
        options = [row for row in candidates if fits(chosen + [row]) and
                   (len(chosen) < minimum or (relevant(row)
                    and sum(meta_qa._sec(b) for _, b in chosen + [row]) + reserve <= target))]
        if not options:
            break
        chosen.append(max(options, key=lambda row: score(chosen + [row])))
    if len(chosen) < minimum:
        return {}, "لم يبلغ عدد المقاطع المختارة الحد الأدنى للتركيب."
    answers = {}
    for i, b in chosen:
        answers.setdefault(i, []).append(b["bite_id"])
    clips = [b for _, b in chosen]
    hits = coverage(chosen)
    best = [i for i, n in enumerate(hits) if n == max(hits)]
    best = [i for i in best if i not in avoid] or best
    title = best[_title([titles[i] for i in best], topic, clips, [priv["questions"][i - 1] for i in answers])]
    cartoon = cartoon_for(topic, titles, title)
    # سؤال له إجابتان مباشرتان أقوى من عنوان لم تسنده أي إجابة.
    fallback = {}
    if not automatic and not max(hits) and len(answers) == 1:
        question = priv["questions"][next(iter(answers)) - 1]["text"].strip()
        if question.endswith(("؟", "?")) and question not in titles:
            fallback["question_hook"] = question
            cartoon = None
    remaining = target - reserve - sum(meta_qa._sec(b) for b in clips)
    if timed:
        remaining = min(remaining, float(pace.get("latest_answer_seconds", 20))
                        - float(pace.get("first_source_seconds", 8)) - 3)
    context = []
    anchors = set().union(*(_terms(b["text_ar"]) for b in clips)) - _terms(topic.get("title"))
    def context_score(row):
        b = by_id.get(row.get("bite_id")) or {}
        return len(anchors & _terms(b.get("text_ar")))

    for row in sorted(priv.get("context") or [], key=context_score, reverse=True):
        clip = by_id.get(row.get("bite_id"))
        if (clip and row.get("selected") and clip["bite_id"] not in excluded
                and (not automatic or (heard(clip) and not clip.get("incomplete")))
                and clip not in clips and 0 < meta_qa._sec(clip) <= remaining
                and meta_qa.visual_status(clip) != "audio_only"):
            context.append(clip["bite_id"])
            break
    order = sorted(answers)
    if automatic:
        # أول سؤال يخدم الهوك، لا أول سؤال في قائمة الاستخراج.
        def direct(i):
            return any(title + 1 in (labels[i, bid].get("supports") or []) for bid in answers[i])
        order.sort(key=lambda i: (not direct(i), labels[i, answers[i][0]].get("fit") == "evidence"))
        for i in order:
            answers[i].sort(key=lambda bid: title + 1 not in (labels[i, bid].get("supports") or []))
        if not max(hits):
            # المكتبات السابقة لا تحفظ دائمًا صلة الإجابة بالعناوين.
            first = max((i for i in order if labels[i, answers[i][0]].get("fit") != "evidence"),
                        key=lambda i: len(answers[i]))
            order.remove(first)
            order.insert(0, first)
            question = priv["questions"][first - 1]["text"].strip()
            if question.endswith(("؟", "?")):
                fallback["question_hook"] = question
                cartoon = None
    return {**fallback, "title": title, "cartoon": cartoon, "questions": order, "answers": answers,
            "context": context, "allow_audio_only_analysis": False}, ""


def cartoon_for(topic, titles, title):
    opts = (topic.get("qa") or {}).get("cartoon_options") or []
    return next((k for k, opt in enumerate(opts) if opt.get("title_n") == title + 1
                    and opt.get("title", titles[title]) == titles[title] and opt.get("idea_ar")), None)
