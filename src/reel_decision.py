"""قرارات المراجعة الموحّدة قبل توليد الرسم والصوت. لا قصّ للإجابات."""
import re

from . import editor, reel_council, reel_event, reel_identity, reel_script, reel_window


def timings(script, cfg):
    """توقيت العرض التقديري. تسبق مقدمة اللوحة، إن وُجدت، كلام أول ضيف."""
    source = answer = None
    elapsed = 0.0
    for scene, duration in zip(script["scenes"], reel_script.scene_durations(script, cfg)):
        if scene.get("kind") == "clip":
            start = round(elapsed + duration - reel_script.scene_duration(scene, cfg, 2), 6)
            if source is None:
                source = start
            if scene.get("role") != "context":
                answer = start
                break
        elapsed += duration
    return source, answer, round(reel_script.estimate_seconds(script, cfg), 6)


def answer_limit(pace):
    return float(pace.get("latest_answer_seconds", 20)) + max(0.0, float(pace.get("answer_grace_seconds", 5)))


def repair_lead(draft, cfg):
    """بعد المراجعة وقبل تخطيط المشاهد، احتفظ بالسؤال المنطوق مرة واحدة."""
    from . import meta_script
    script = draft["script"]
    if not reel_script.is_v2(script) or not cfg.path("reel.script.pacing.enabled"):
        return
    scenes = script["scenes"]
    if not scenes or scenes[0].get("kind") != "title_card":
        return
    shorter = meta_script.shorten_lead(script, cfg)
    if shorter is not script:
        draft.setdefault("warnings", []).append("اختُصرت عبارات تمهيدية زائدة قبل التحليل.")
        draft["script"] = script = shorter
        scenes = script["scenes"]
    first = next((i for i, s in enumerate(scenes) if s.get("role") == "question"), None)
    if first is None or first + 1 >= len(scenes) or any(s.get("role") not in ("context", "opening")
                                                        for s in scenes[1:first]):
        return
    card, clip = scenes[first:first + 2]
    hook = " ".join((scenes[0].get("text") or "").split())
    if (not hook or hook != " ".join((card.get("text") or "").split())
            or card.get("kind") != "narration" or card.get("q") is None
            or clip.get("kind") != "clip" or clip.get("role") == "context" or clip.get("q") != card["q"]):
        return
    # لا نضع q على العنوان كي لا يُحسب عضوًا في لوحة المقاطع.
    title = dict(scenes[0], hook_q=card["q"])
    draft["script"] = dict(script, scenes=[title, *scenes[1:first], *scenes[first + 1:]])
    draft.setdefault("warnings", []).append("أُزيل تكرار سؤال الهوك قبل الإجابة الأولى. بقيت الإجابات كاملة.")


def findings(draft, cfg):
    """رموز مستقرة للقرار. الإيقاع التقريبي لا يخفف أي اعتراض على الدليل."""
    script = draft["script"]
    report = draft.get("editor_review") or {}
    result = []

    def add(code, message, severity="block", **details):
        if message:
            result.append(dict(code=code, severity=severity, message=message, **details))

    for issue in editor.blocking_reasons(dict(draft, editor_review=dict(report, speaker_unresolved=[])), cfg, 0):
        add("editor", issue)
    for issue in editor.blocking_reasons(dict(draft, editor_review=dict(report, notes=[])), cfg, 0):
        add("identity", issue)
    for issue in reel_identity.concerns(draft):
        add("identity", issue)
    for issue in reel_council.story_problems(script):
        add("story", issue)
    if script.get("hook_quote") and not reel_council.hook_support(script):
        add("hook", "تغيّر نص الشاهد أو سقط مقطعه. اربط الهوك بإجابة باقية.")
    hook = reel_council.hook_review(script)
    if hook.startswith("⚠"):
        add("hook", hook)
    add("window", reel_window.draft_error(draft))
    add("evidence", reel_event.context_warning(draft) if draft.get("event_review") else "غاب فحص أدلة الحدث.")
    if not report or report.get("error"):
        add("editor_unavailable", "تعذّرت مراجعة المحرر.")

    result.extend(timing_findings(script, cfg))
    return result


def timing_findings(script, cfg):
    result = []

    def add(code, message, severity, **details):
        result.append(dict(code=code, message=message, severity=severity, **details))

    pace = cfg.path("reel.script.pacing") or {}
    if pace.get("enabled"):
        source, answer, total = timings(script, cfg)
        early = float(pace.get("first_source_seconds", 8))
        target = float(pace.get("first_answer_seconds", 15))
        latest = float(pace.get("latest_answer_seconds", 20))
        limit = answer_limit(pace)
        maximum = float(pace.get("max_total_seconds", 90))
        goal = float(pace.get("target_seconds", 85))
        if source is not None and source > early:
            add("first_source", f"أول مصدر عند {source:.1f} ث.", "warning", seconds=source, target=early)
        if answer is not None and answer > min(target, limit):
            late = answer > limit
            msg = (f"تأخرت أول إجابة إلى {answer:.1f} ث، الحد مع الهامش {limit:g} ث."
                   if late else f"أول إجابة عند {answer:.1f} ث. راجع إيقاع السياق قبل الاعتماد."
                   if answer > latest else f"أول إجابة عند {answer:.1f} ث ضمن الوقت المقبول.")
            add("first_answer", msg, "block" if late else "warning", seconds=answer, target=target,
                limit=limit)
        if total > min(goal, maximum):
            late = total > maximum
            msg = (f"اختصر السرد، المدة {total:.1f} ث، الحد {maximum:g} ث."
                   if late else f"المدة التقديرية {total:.1f} ث ضمن الحد المقبول.")
            add("duration", msg, "block" if late else "warning", seconds=total, target=goal, limit=maximum)
    return result


# قد تكون التنبيهات النصية أقدم من آخر decision_findings عند استئناف التحرير.
_TIMING_NOTE = re.compile(
    r"أول مصدر عند [\d.]+ ث\.|أول إجابة عند [\d.]+ ث(?: ضمن الوقت المقبول\.|\. راجع إيقاع السياق قبل الاعتماد\.)"
    r"|المدة التقديرية [\d.]+ ث ضمن الحد المقبول\."
)


def refresh_timing(draft, cfg):
    if not draft.get("decision_pass") or not draft.get("editorial_date"):
        return
    rows = timing_findings(draft["script"], cfg)
    draft["decision_findings"] = [r for r in draft.get("decision_findings", [])
                                  if r["code"] not in ("first_source", "first_answer", "duration")] + rows
    kept = [w for w in draft.get("warnings") or [] if not _TIMING_NOTE.fullmatch(str(w))]
    draft["warnings"] = kept + [r["message"] for r in rows if r["severity"] == "warning"]


def problems(draft, cfg, *, final=False):
    """تُحفظ نتائج آخر تقييم فقط. لا إعادة كتابة مدفوعة لمجرد تجاوز هدف مرن."""
    rows = findings(draft, cfg)
    draft["decision_findings"] = rows
    return list(dict.fromkeys(row["message"] for row in rows if row["severity"] == "block"))


def retry_material(priv, draft):
    """تعارض الهوية يستدعي بديلًا. اختلاف التهجئة مع أصل موثّق يبقي المقطع."""
    unresolved = set((draft.get("editor_review") or {}).get("speaker_unresolved") or [])
    unresolved.update(n["arabic"] for n in draft.get("name_unresolved") or [] if isinstance(n, dict) and n.get("arabic"))
    identities = list((draft.get("speaker_identities") or {}).values())
    unresolved.difference_update(r["arabic"] for r in identities if r.get("decision") == "original"
                                 and r.get("original") and r.get("arabic"))
    unresolved.update(r["arabic"] for r in identities if r.get("decision") == "conflict" and r.get("arabic"))
    material = dict(priv, bites=[b for b in priv["bites"] if b.get("speaker") not in unresolved])
    blockers = {row["code"] for row in draft.get("decision_findings") or [] if row["severity"] == "block"}
    if blockers & {"first_answer", "duration"}:
        material["context"] = []  # استبعاد مقتطفات التمهيد الاختيارية، مع بقاء شرح الراوي.
    if "duration" in blockers:
        material["_trim_for_timing"] = True  # لا تُنقص عدد المحللين بسبب تأخر البداية وحده.
    return material
