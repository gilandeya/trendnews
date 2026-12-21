"""تسليم المادة الخاصة من الاستخراج إلى مراجعة واحدة، قبل اعتماد التركيب."""
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from . import (costs, meta_qa, meta_script, meta_topics, notify, reel_checkpoint, reel_media, reel_window,
               review, store, youtube_publish)

log = logging.getLogger(__name__)


def pause(topic, reason, *, retryable=True):
    """لا تكرر طلبًا مدفوعًا فشل حتى يعيد المحرر طلبه."""
    topic["editorial_error"] = reason
    if topic.get("selected_from"):
        try:
            hint = "\nلإعادة المحاولة افتح هذه القضية مجددًا، وعلّم الموضوع وأعد وضع approved." if retryable else ""
            review.comment(topic["selected_from"], f"⚠️ {topic['title']} — {reason}{hint}")
        except Exception:
            log.exception("تعذّر إبلاغ المحرر بتوقف الموضوع %s", topic["id"])


def _fit_runtime(topic, journal, cfg, client):
    """استئناف من الشواهد المحفوظة قبل دفع ثمن سيناريو آخر أو إنتاج الملحقات."""
    from copy import deepcopy
    from . import reel_decision, reel_event, reel_revision, reel_script
    draft = deepcopy(journal.data.get("draft") or {})
    if (journal.data.get("material") != journal.material or draft.get("script_status") != "blocked"
            or draft.get("meta_topic_id") != topic.get("id") or draft.get("revision_checked")
            or not reel_revision.runtime_budget(draft, cfg)):
        return False, None
    reel_decision.repair_lead(draft, cfg)
    reel_decision.problems(draft, cfg, final=True)
    runtime = reel_revision.runtime_budget(draft, cfg)
    if not runtime:
        return False, None
    sources = (draft.get("event_review") or {}).get("sources") or []
    rows = reel_event.collect(topic, draft["editorial_date"], sources, cfg)
    if not sources or not {s["video_id"] for s in sources} <= {r["video_id"] for r in rows}:
        return False, None
    usage = {}
    draft["cost_script_previous"] = costs.merge(draft.get("cost_script_previous"), draft.pop("cost_script", None))
    try:
        with costs.stage(usage, "cost_script"):
            fixed = reel_revision.correct(draft, cfg, client, rows, runtime=runtime)
            if not fixed.get("revision_checked") or reel_decision.problems(fixed, cfg, final=True):
                raise reel_revision.RevisionStop("لم يجتز الاختصار فحوص المدة والمحتوى.")
            fixed.update(decision_pass=2, runtime_budget=runtime)
            result = reel_script.finish_review(fixed, cfg, client)
    except reel_revision.RevisionStop as exc:
        message = "توقف اختصار السرد قبل التركيب. " + str(exc)
        journal.record(draft, dict(status="failed", reason=message, revision_stop=True), usage.get("cost_script", {}))
        journal.data["stopped"] = message
        journal.save()
        pause(topic, message, retryable=False)
        return True, None
    fixed.update(usage)
    journal.record(fixed, result, usage.get("cost_script", {}))
    return True, fixed


def _write(topic, data, cfg, client):
    source = meta_qa.private_path(topic["id"])
    priv = json.loads(source.read_text(encoding="utf-8"))
    if (priv.get("topic_id"), priv.get("date")) != (topic["id"], data["date"]):
        raise ValueError("ملف المقاطع لا يطابق الموضوع والإصدار")
    material = reel_checkpoint.material_key(topic, data["date"], priv)
    eligible = {b["bite_id"] for b in priv["bites"] if reel_window.bite_eligible(b, data["date"])}
    for q in priv["questions"]:
        q["answers"] = [a for a in q["answers"] if a.get("bite_id") in eligible]
    from . import reel_board, reel_decision
    priv = reel_board.story_pool(topic, priv, eligible, cfg)
    did = meta_script.build_draft(topic, data, topic["title"])["id"]
    key = reel_checkpoint.fingerprint(material, cfg)
    journal = reel_checkpoint.Journal(reel_checkpoint.private_file(source, did), material, key)
    # The office wording policy changed, not audio eligibility. Carry over only
    # the exact previous fingerprint, including exclusions and transcript inputs.
    cache = journal.data.get("audio_recovery") or {}
    if (reel_checkpoint.POLICY == 12 and cache and journal.data.get("material") == material and cache.get("key") == journal.data.get("key")
            and cache.get("key") == reel_checkpoint.fingerprint(material, cfg, policy=11)):
        cache["key"] = key

    def count(*, media):
        return sum(a["key"] == key and (a["status"] == "media_unavailable") == media
                   for a in journal.data.get("attempts", []))

    attempts = count(media=False)
    if max(attempts, count(media=True)) >= 2 and journal.data.get("key") != key:
        pause(topic, "استُنفدت محاولات هذه المادة. نحتاج مصدرًا جديدًا أو تغييرًا في القواعد.", retryable=False)
        return None
    # A failed fallback has no draft. Retain the preceding rejection on a policy upgrade
    # only for identical private material, never for new or corrected transcripts.
    work_topic = topic
    history = journal.data.get("attempts", [])
    if (journal.data.get("material") == material and len(history) >= 2
            and history[-1]["status"] == "failed" and history[-2]["status"] == "blocked"
            and history[-1]["key"] == history[-2]["key"] and journal.data.get("stopped")):
        findings = history[-2].get("findings") or []
        if {f["code"] for f in findings if f["severity"] == "block"} == {"quote_integrity"}:
            filtered = reel_decision.retry_material(priv, dict(decision_findings=findings))
            if filtered != priv:
                priv = filtered
                work_topic = dict(topic, _quote_retry=True)
    if journal.data.get("key") == key:
        if journal.data.get("stopped"):
            pause(topic, journal.data["stopped"], retryable=False)
            return None
        draft, result = journal.data["draft"], journal.data["result"]
        if result["status"] in ("interrupted", "media_unavailable") and max(attempts, count(media=True)) < 2:
            draft, result = _run_attempt(work_topic, data, priv, cfg, client, journal)
    else:
        if resumed := journal.resume_timing(cfg, client):
            return resumed
        handled, resumed = _fit_runtime(topic, journal, cfg, client)
        if handled:
            return resumed
        draft, result = _run_attempt(work_topic, data, priv, cfg, client, journal)
    for attempt in range(2):
        if result["status"] != "blocked":
            break
        handled, resumed = _fit_runtime(topic, journal, cfg, client)
        if handled:
            return resumed
        if attempt or count(media=False) >= 2:
            break
        retry = dict(work_topic, _repair=draft["decision_problems"])
        material_retry = reel_decision.retry_material(priv, draft)
        if any(f.get("code") == "quote_integrity" for f in draft.get("decision_findings") or []):
            if material_retry == priv:
                break
            retry["_quote_retry"] = True
        if material_retry == priv and draft.get("script"):
            from . import reel_script
            retry["_prior_lines"] = reel_script.editable_lines(draft["script"])
        draft, result = _run_attempt(retry, data, material_retry, cfg, client, journal)
    if result["status"] == "media_unavailable":
        if (journal.path and os.getenv("GITHUB_ENV") and (topic.get("selected_from") or topic.get("_repair_worker"))
                and count(media=True) < 2 and count(media=False) < 2
                and cfg.path("reel.render.deadline.auto_continue", False)):
            with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as env:
                env.write("TRENDNEWS_MORE_EDITORIAL=1\n")
            if topic.get("_repair_worker"):
                topic["_deferred_media"] = result["reason"]
            return None
        pause(topic, result["reason"], retryable=False)
        return None
    if result["status"] != "ready":
        reason = result["reason"] if result["status"] == "blocked" or not draft or result.get("revision_stop") else (
            "لم تدعم الإجابات الهوك البديل." if draft.get("title_gap") else "لم يجتز النص فحوص الكتابة.")
        journal.data["stopped"] = ("توقفت الكتابة قبل إنتاج الرسم والتركيب. " + reason[:450] +
                                   " لن تتكرر الكتابة بالمادة والقواعد نفسيهما.")
        journal.save()
        pause(topic, journal.data["stopped"], retryable=False)
        return None
    return draft


def _run_attempt(topic, data, priv, cfg, client, journal):
    previous = journal.total(topic.get("_previous_cost"))
    usage = {}
    try:
        with costs.stage(usage, "cost"):
            work = dict(topic, _previous_cost=previous)
            cache = journal.data.get("audio_recovery") or {}
            if cache.get("key") == journal.key:
                priv = dict(priv, bites=[cache["passed"].get(b["bite_id"], b) for b in priv["bites"]
                                         if b["bite_id"] in cache["allowed"]])
                work.update(_quote_retry=True, _audio_report=cache["report"])
            elif topic.get("_quote_retry"):
                from . import reel_board
                if not reel_board.choose(topic, priv, cfg)[0]:
                    with costs.stage(usage, "audio"):
                        recovered, report = reel_media.recover_audio(topic, data["date"], priv, cfg)
                    passed = {b["bite_id"]: b for old, b in zip(priv["bites"], recovered["bites"]) if old is not b}
                    journal.data["audio_recovery"] = dict(
                        key=journal.key, passed=passed, report=report,
                        allowed=[b["bite_id"] for b in priv["bites"]])
                    journal.save()
                    priv = recovered
                    work["_audio_report"] = report
            draft, result = _attempt(work, data, priv, cfg, client)
            if usage.get("audio"):
                draft["cost_script"] = costs.merge(usage["audio"], draft.get("cost_script"))
    except Exception:
        journal.record({}, dict(status="interrupted", reason="توقفت محاولة الكتابة إثر عطل تقني."), usage.get("cost", {}))
        raise
    journal.record(draft, result, draft.get("cost_script") or usage.get("cost", {}))
    return draft, result


def _attempt(topic, data, priv, cfg, client):
    preflight = {}
    try:
        with costs.stage(preflight, "usage"):
            marks, reason = reel_media.choose(topic, data["date"], priv, cfg)
    except reel_media.MediaUnavailable as exc:
        return {}, dict(status="media_unavailable", reason=str(exc))
    if not marks:
        if topic.get("_quote_retry"):
            report = topic.get("_audio_report", "")
            return dict(cost_script=preflight.get("usage", {})), dict(
                status="failed", revision_stop=True,
                reason=f"استُبعد اقتباس ملتبس. {report} {reason} حُفظت المصادر دون تركيب.")
        return {}, {"status": "failed", "reason": reason}
    notes = []
    questions, bites = meta_script.selected_material(marks, priv, cfg, notes)
    if len(bites) < max(2, int(cfg.path("reel.script.min_clips", 2))):
        return {}, {"status": "failed", "reason": "لم يتبقَّ ما يكفي من الإجابات بعد حذف التكرار."}
    draft, result = meta_script._compose(topic, data, priv, marks, questions, bites, notes, cfg, client)
    if preflight.get("usage"):
        draft["cost_script"] = costs.merge(preflight["usage"], draft.get("cost_script"))
    return draft, result


def prepare(topic, data, cfg, client=None):
    if (not topic.get("auto_editorial") or topic.get("script_issue") or topic.get("editorial_error")
            or (topic.get("qa") or {}).get("status") != "ready"):
        return
    did = meta_script.build_draft(topic, data, topic["title"])["id"]
    existing = store.load_draft(did)
    if existing:
        path, draft = existing
        if (draft.get("editorial_date") != data["date"] or draft.get("meta_topic_id") != topic["id"]
                or draft.get("script_status") != "ready" or draft.get("status") != "pending"):
            raise ValueError("مسودة سابقة غير قابلة للاستئناف")
    else:
        if topic.get("chat_edition"):
            from . import reel_chat
            draft = reel_chat.prepare(topic, data, cfg)
        elif parent := topic.get("_local_parent"):
            from . import reel_revision
            try:
                draft = reel_revision.pending(parent, did, cfg, topic, data)
            except reel_revision.RevisionStop as exc:
                pause(topic, f"توقف التصحيح قبل التركيب. {exc} بقيت المقاطع محفوظة.", retryable=False)
                return
            except ValueError:
                log.exception("لم يجتز التصحيح الموضعي الفحص")
                pause(topic, "توقف التصحيح الموضعي قبل التركيب لعدم ثبوت سلامة النسخة.", retryable=False)
                return
        else:
            draft = _write(topic, data, cfg, client)
        if not draft:
            return
    error = reel_window.draft_error(draft)
    if error:
        pause(topic, error)
        return
    if not existing:
        path = store.save_draft(draft)
    number = draft.get("review_issue")
    title = draft["script"].get("title") or draft["arabic"]["post_title"]
    if not number:
        body = youtube_publish.build_review_body([draft], os.getenv("GITHUB_REPOSITORY", ""),
                                                 os.getenv("GITHUB_REF_NAME", "main"), cfg)
        template = meta_script._texts(cfg).get("issue_title", "🎬 سيناريو: {title}")
        # قد يكون GitHub قبل الطلب السابق قبل انقطاع الاتصال وحفظ رقمه.
        marker = f"<!-- draft:{did} -->"
        if os.getenv("GITHUB_TOKEN"):
            matches = [i["number"] for i in review.list_open_issues("youtube-review", limit=100)
                       if marker in (i.get("body") or "") and i.get("user", {}).get("login") == "github-actions[bot]"]
            if len(matches) > 1:
                raise ValueError("قضايا مراجعة مكررة للمسودة")
            number = next(iter(matches), None)
        if not number:
            number = review.create_issue(template.format(title=title), body, labels=["youtube-review"])["number"]
        store.update_draft(path, review_issue=number, stage2_issue=number)
    topic.update(script_issue=number, script_draft=did)
    notify.say("script_ready", cfg, number, title=title)


def replace_pending(path, draft, issue_number, cfg):
    """مسودة قديمة موقوفة. أنشئ مراجعة جديدة بمعرّف مستقل دون اعتماد النسختين."""
    if draft.get("review_issue") != issue_number or draft.get("status") != "pending":
        return "تعذرت مطابقة القضية بالمسودة المعلقة."
    data = meta_topics._load_public(draft["editorial_date"])
    topic = next((t for t in (data or {}).get("topics", [])
                  if t.get("id") == draft.get("meta_topic_id")), None)
    if not topic or topic.get("script_draft") != draft["id"] or topic.get("script_issue") != issue_number:
        return "لا تطابق المسودة أحدث مراجعة للموضوع."
    source = meta_qa.private_path(topic["id"])
    material = None
    if source.is_file():
        material = reel_checkpoint.material_key(topic, data["date"], json.loads(source.read_text(encoding="utf-8")))
    from . import reel_council, reel_decision, reel_revision, reel_script, reel_standards
    review = reel_decision.needs_domain_review(draft)
    local = not review and not draft.get("revision_checked") and reel_revision.flags(draft)
    key = reel_checkpoint.fingerprint(material, cfg)
    if local:
        key = reel_checkpoint.digest([key, "revision-context-budget-v9"])
    from . import reel_chat
    revision = int(topic.get("script_redo") or 0) + 1
    chat = draft.get("chat_edition") or topic.get("chat_edition")
    if reel_chat.has_revision(topic, data["date"], revision):
        chat = True
    elif chat:
        return f"أرسل رقم القضية إلى ChatGPT لإعداد المراجعة {revision} ثم أعد طلب التحرير."
    if not chat and draft.get("repair_stopped") and draft.get("repair_key") == key:
        # Older workers locked a transient download failure as an editorial rejection.
        # Resume only an unfinished private media attempt, never a stopped script.
        did = meta_script.build_draft(dict(topic, script_redo=int(topic.get("script_redo") or 0) + 1),
                                      data, topic["title"])["id"]
        saved = reel_checkpoint.Journal(reel_checkpoint.private_file(source, did), material, key).data
        if (saved.get("key") != key or saved.get("stopped")
                or (saved.get("result") or {}).get("status") != "media_unavailable"
                or sum(a["key"] == key and a["status"] == "media_unavailable" for a in saved.get("attempts", [])) != 1):
            return draft["repair_stopped"]
    retry = dict(topic, _repair_worker=draft.get("repair_request") == issue_number,
                 script_redo=int(topic.get("script_redo") or 0) + 1,
                 _previous_cost=costs.merge(draft.get("cost_script_previous"), draft.get("cost_script")))
    if chat:
        retry["chat_edition"] = True
    elif review:
        retry["_prior_lines"] = reel_script.editable_lines(draft["script"])
        from . import reel_chronology, reel_quote_integrity
        feedback = [r["message"] for r in reel_quote_integrity.findings(draft["script"])]
        if reel_chronology.stale(draft):
            feedback.append("تحقق من توقيت الاجتماع في الأوصاف قبل صياغة أي سؤال ولا تنقل لقب الموضوع إلى السرد.")
        retry["_story_feedback"] = [
            *feedback, reel_standards.PURPOSE_NOTE,
            "افحص الترجمة والاختصاص ولا تكرر الهوك. قدّم الجواب الأول بعد سياق موجز وحافظ على القيود.",
            "اربط الخاتمة بأثر مشترك للشهادات. لا تقدّم المنصب أو النتيجة المحتملة كأمر محسوم."]
    elif local:
        retry["_local_parent"] = draft
    elif issues := reel_council.story_repairs(draft.get("script") or {}):
        retry["_prior_lines"] = reel_script.editable_lines(draft["script"])
        retry["_story_feedback"] = issues
    for field in ("script_issue", "script_draft", "editorial_error", "selected_from"):
        retry.pop(field, None)
    try:
        prepare(retry, data, cfg)
    except Exception:
        log.exception("تعذر استئناف إصلاح المراجعة %s", issue_number)
        if not retry.get("script_issue"):
            return "تعذر الاتصال أثناء الإصلاح. بقيت المسودة دون تركيب. أعد الوسم للمحاولة مجددًا."
    if retry.get("_deferred_media"):
        return None  # Keep repair_request for the next worker, without locking this revision.
    if not retry.get("script_issue"):
        if chat:
            return retry.get("chat_problem") or "راجع ملف الدردشة الخاص."
        reason = retry.get("editorial_error") or "تعذر إنشاء مراجعة بديلة. بقيت النسخة محفوظة بلا تركيب."
        store.update_draft(path, repair_stopped=reason, repair_key=key)
        return reason
    if chat:
        topic["chat_edition"] = True
    topic.update(script_issue=retry["script_issue"], script_draft=retry["script_draft"],
                 script_redo=retry["script_redo"])
    meta_topics._save_public(data)
    store.update_draft(path, status="superseded", replaced_by=retry["script_draft"])
    return f"أُعيد تحرير المادة في #{retry['script_issue']} للمراجعة. لم يبدأ التركيب."


def process_pending(cfg, now=None, client=None):
    now = now or datetime.now(timezone.utc)
    for offset in range(int(cfg.path("youtube.meta_topics.qa.days", 3))):
        data = meta_topics._load_public((now - timedelta(days=offset)).date().isoformat())
        for topic in (data or {}).get("topics") or []:
            if not topic.get("auto_editorial") or topic.get("script_issue") or topic.get("editorial_error"):
                continue
            try:
                prepare(topic, data, cfg, client)
            except Exception:
                log.exception("تعذرت مراجعة الموضوع %s", topic["id"])
                if not topic.get("script_issue"):
                    pause(topic, "تعذّر تجهيز المراجعة الموحّدة. احتفظنا بالمادة المتاحة.")
            if topic.get("script_issue") or topic.get("editorial_error") or topic.get("chat_problem"):
                meta_topics._save_public(data)
