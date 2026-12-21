"""قارن السرد مع تثبيت المقاطع والشواهد. تبقى البدائل خارج المسودة المنشورة."""
import re

from . import reel_council, reel_decision, reel_script, reel_spoken, reel_standards
from .meta_original import _fold


BRIEF = (
    "اكتب ثلاث قصص مختلفة بالترتيب نفسه للمقاطع. جرّب مفارقة، ثم آلية، ثم نتيجة مفتوحة. "
    "غيّر التمهيد والانتقال والختام لا كلمات العنوان وحدها. لا تغيّر الشاهد أو تنسب نية. "
    "ضع الأولى في الحقول المعتادة والثانية والثالثة في alternatives بترتيب openings وبالشاهد نفسه hook_quote. "
    "في البديلين ضع السياق كاملًا في عنصر واحد، أو عنصرًا لكل مشهد سياق بالترتيب عند تقسيمه. "
    "احتفظ بالأرقام والنفي والقيود وتعريف كل مقطع سياق. في alternatives فقط استخدم questions كوصلات لا كأسئلة. كرّر الهوك حرفيًا في أول عنصر "
    "ليُقرأ مرة واحدة. ما بعده جمل خبرية تنتهي بنقطة بلا أرقام، بطول لا يتجاوز حد كلمات سؤال التحليل. "
    "اربط كل وصلة بتفصيل مسموع في إحدى الشهادتين المتجاورتين. تجنّب العبارات العامة وأسماء الضيوف. لا تستبق الإجابة. اشرح الحدث بلغة منطوقة وانسب المعلومات غير المحسومة لمصادرها. "
    "انتقل من معلومة الضيف السابق إلى ما يشرحه التالي. اختم بمفارقة تربط الشهادات دون افتراض أثر لم تذكره. "
    "رتّب باختيار محرر الأدلة ثم مختص الموضوع ثم المخرج، حسب الدقة وقوة الجذب وتصاعد السرد والاقتصاد في زمن الراوي."
)


def schema():
    count = 2
    string = dict(type="string")
    fields = dict(hook=string, context=dict(type="array", items=string, description="نص واحد لكل مشهد سياق بالترتيب"),
                  questions=dict(type="array", items=string, description="عنصر لكل بطاقة بالترتيب، الهوك نفسه ثم وصلات سردية خبرية"),
                  closing=string)
    return dict(type="array", minItems=count, maxItems=count,
                items=dict(type="object", properties=fields, required=list(fields), additionalProperties=False))


def layout(script):
    rows = {}
    for i, scene in enumerate(script["scenes"], 1):
        kind = scene.get("kind")
        if kind not in reel_script.EDITABLE_KINDS:
            continue
        field = {"title_card": "hook", "question": "closing"}.get(kind)
        if not field:
            field = "questions" if scene.get("role") == "question" else "context"
        rows.setdefault(field, []).append(i)
    return rows


def edits(script, candidate, cfg):
    from . import meta_script, reel_revision
    rows = layout(script)
    if not isinstance(candidate, dict) or set(candidate) != set(rows):
        return []
    result = []
    for key, indices in rows.items():
        vals = candidate.get(key)
        if key in ("hook", "closing"):
            vals = [vals]
        if not isinstance(vals, list) or len(vals) != len(indices):
            return []
        for i, text in zip(indices, vals):
            if (not isinstance(text, str) or len(text) > 360 or not text.strip()
                    or re.search(r"[<>@\x60]|https?://|\[\d+\]", text)):
                return []
            text = " ".join(text.split())
            scene = script["scenes"][i - 1]
            if key == "context":
                old = scene["text"]
                if (reel_revision._lost_context_guard(old, text) or reel_revision._lost_limits(old, text)
                        or re.findall(r"\d+", old) != re.findall(r"\d+", text)):
                    return []
            elif key == "questions" and i != indices[0] and reel_council.bridge_ok(text):
                if len(text.split()) > reel_revision._limit(scene, cfg):
                    return []
            elif (not text.endswith("؟") or text.count("؟") != 1 or meta_script.compound_question(text)
                  or (len(text.split()) > reel_revision._limit(scene, cfg)
                      and not (key == "questions" and i == indices[0] and text == candidate.get("hook")))):
                return []
            result.append(dict(n=i, text=text))
    return result


def context_ok(script, cfg):
    """حافظ على فحص تعريف صاحب المقطع والتكرار بعد تغيير التمهيد."""
    from . import meta_script
    beats, names, quotes = [], [], []
    for scene in script["scenes"]:
        if scene.get("role") != "context":
            continue
        if scene["kind"] == "narration":
            beats.append(dict(text=scene["text"], clip=0))
        elif scene["kind"] == "clip":
            if not beats or beats[-1]["clip"]:
                return False
            names.append(scene.get("speaker_name") or "")
            quotes.append(scene.get("quote_arabic") or "")
            beats[-1]["clip"] = len(names)
    data = dict(beats=beats)
    if not cfg.path("youtube.meta_topics.script.check_clip_speakers", True):
        names = []
    return not quotes or not (meta_script.speaker_problems(data, names, cfg)
                              or meta_script.repeat_problems(data, quotes, cfg))


def score(script, cfg):
    """الارتباط اللفظي للترجيح فقط. يتحقق المحرر المستقل من المعنى."""
    from .reel_council import _terms
    answers = list(reel_council.answer_scenes(script))
    support = reel_council.hook_support(script)
    if (not answers or not support or support[0] != answers[0][0] or reel_council.story_problems(script)
            or reel_council.hook_review(script).startswith("⚠") or reel_standards.unsupported_purpose(script)):
        return None
    texts = [_terms(s.get("quote_arabic")) for _, s in answers]
    hook = _terms(script["title"])
    closing = _terms(script["question"])
    anchors = sum(bool(closing & terms) for terms in texts)
    bridges = 0
    for i, scene in enumerate(script["scenes"], 1):
        if scene.get("role") not in ("question", "bridge"):
            continue
        nxt = next((j for j, (n, _) in enumerate(answers) if n > i), None)
        if nxt is not None and nxt > 0:
            words = _terms(scene["text"])
            bridges += bool(words & texts[nxt]) + bool(words & texts[nxt - 1])
    questions = [_fold(s["text"]) for s in script["scenes"] if s.get("role") == "question"]
    if len(set(questions)) != len(questions) or _fold(script["title"]) in questions:
        return None
    _, first, duration = reel_decision.timings(script, cfg)
    pace = cfg.path("reel.script.pacing") or {}
    if first is None or (pace.get("enabled") and (duration > float(pace.get("max_total_seconds", 90))
                                                  or first > reel_decision.answer_limit(pace))):
        return None
    return (not questions, bool(hook & texts[0]), min(2, anchors), first <= float(pace.get("first_answer_seconds", 15)),
            -reel_spoken.friction(script), bridges, -reel_script.spoken_words_v2(script, cfg))


def select(script, options, cfg):
    """لا نغيّر فهارس المشاهد قبل تدقيق الأسماء. نحسب التوقيت بعد الدمج المتوقع."""
    from . import reel_revision
    if (not isinstance(options, list) or len(options) != 2 or not reel_script.is_v2(script)
            or not cfg.path("youtube.meta_topics.script.reword_questions", True)):
        return script
    scenes = script["scenes"]
    limit = reel_revision._context_limit(scenes, cfg)
    choices = []
    seen = set()
    for pos, option in enumerate([None, *options], 1):
        current = script
        if pos != 1:
            changes = edits(script, option, cfg)
            if not changes:
                continue
            body = "\n".join(f"[{e['n']}] {e['text']}" for e in changes)
            current, warnings = reel_script.apply_lines(script, body)
            if warnings or not context_ok(current, cfg):
                continue
            for scene in current["scenes"]:
                if scene.get("role") == "question" and reel_council.bridge_ok(scene["text"]):
                    scene["role"] = "bridge"
        context = " ".join(s["text"] for s in current["scenes"] if s.get("kind") == "narration"
                           and s.get("role") in ("context", "opening"))
        links = tuple(_fold(s["text"]) for s in current["scenes"] if s.get("role") == "bridge")
        key = (_fold(context), _fold(current.get("question", "")), links)
        if not context or len(context.split()) > limit or key in seen:
            continue
        trial = dict(script=current, editorial_date=True)
        reel_decision.repair_lead(trial, cfg)
        if pos != 1 and not any(s.get("role") == "question" for s in trial["script"]["scenes"]):
            current = dict(trial["script"], story_arc=True)
        elif links:
            continue
        rank = score(trial["script"], cfg)
        if rank is not None:
            seen.add(key)
            choices.append((rank, pos, current))
    if not choices:
        return script
    _, pos, chosen = max(choices, key=lambda c: c[0])
    return dict(chosen, story_selection=dict(eligible=len(choices), selected=pos))
