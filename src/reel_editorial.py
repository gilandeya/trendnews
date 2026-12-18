"""تسليم المادة الخاصة من الاستخراج إلى مراجعة واحدة، قبل اعتماد التركيب."""
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from . import meta_qa, meta_script, meta_topics, notify, reel_board, reel_window, review, store, youtube_publish

log = logging.getLogger(__name__)


def pause(topic, reason):
    """لا تكرر طلبًا مدفوعًا فشل حتى يعيد المحرر طلبه."""
    topic["editorial_error"] = reason
    if topic.get("selected_from"):
        try:
            review.comment(topic["selected_from"], f"⚠️ {topic['title']} — {reason}\n"
                           "لإعادة المحاولة افتح هذه القضية مجددًا، وعلّم الموضوع وأعد وضع approved.")
        except Exception:
            log.exception("تعذّر إبلاغ المحرر بتوقف الموضوع %s", topic["id"])


def _write(topic, data, cfg, client):
    priv = json.loads(meta_qa.private_path(topic["id"]).read_text(encoding="utf-8"))
    if (priv.get("topic_id"), priv.get("date")) != (topic["id"], data["date"]):
        raise ValueError("ملف المقاطع لا يطابق الموضوع والإصدار")
    eligible = {b["bite_id"] for b in priv["bites"] if reel_window.bite_eligible(b, data["date"])}
    for q in priv["questions"]:
        q["answers"] = [a for a in q["answers"] if a.get("bite_id") in eligible]
    from . import costs, reel_decision
    draft, result = _attempt(topic, data, priv, cfg, client)
    if result["status"] == "blocked":
        retry = dict(topic, _repair=draft["decision_problems"], _previous_cost=costs.merge(
            draft.get("cost_script_previous"), draft.get("cost_script")))
        draft, result = _attempt(retry, data, reel_decision.retry_material(priv, draft), cfg, client)
    if result["status"] != "ready":
        reason = result["reason"] if result["status"] == "blocked" or not draft else (
            "لم تدعم الإجابات الهوك البديل." if draft.get("title_gap") else "لم يجتز النص فحوص الكتابة.")
        pause(topic, "توقفت الكتابة قبل إنتاج الرسم والتركيب. " + reason[:450])
        return None
    return draft


def _attempt(topic, data, priv, cfg, client):
    marks, reason = reel_board.choose(topic, priv, cfg)
    if not marks:
        return {}, {"status": "failed", "reason": reason}
    notes = []
    questions, bites = meta_script.selected_material(marks, priv, cfg, notes)
    if len(bites) < max(2, int(cfg.path("reel.script.min_clips", 2))):
        return {}, {"status": "failed", "reason": "لم يتبقَّ ما يكفي من الإجابات بعد حذف التكرار."}
    return meta_script._compose(topic, data, priv, marks, questions, bites, notes, cfg, client)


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
        number = review.create_issue(template.format(title=title), body, labels=["youtube-review"])["number"]
        store.update_draft(path, review_issue=number, stage2_issue=number)
    topic.update(script_issue=number, script_draft=did)
    notify.say("script_ready", cfg, number, title=title)


def replace_pending(path, draft, issue_number, cfg):
    """مسودة قديمة موقوفة. أنشئ مراجعة جديدة بمعرّف مستقل دون اعتماد النسختين."""
    if draft.get("review_issue") != issue_number or draft.get("status") != "pending":
        return "تعذرت مطابقة القضية بالمسودة المعلقة."
    if draft.get("repair_stopped"):
        return draft["repair_stopped"]
    data = meta_topics._load_public(draft["editorial_date"])
    topic = next((t for t in (data or {}).get("topics", [])
                  if t.get("id") == draft.get("meta_topic_id")), None)
    if not topic or topic.get("script_draft") != draft["id"] or topic.get("script_issue") != issue_number:
        return "لا تطابق المسودة أحدث مراجعة للموضوع."
    from . import costs
    retry = dict(topic, script_redo=int(topic.get("script_redo") or 0) + 1,
                 _previous_cost=costs.merge(draft.get("cost_script_previous"), draft.get("cost_script")))
    for key in ("script_issue", "script_draft", "editorial_error", "selected_from"):
        retry.pop(key, None)
    try:
        prepare(retry, data, cfg)
    except Exception:
        log.exception("تعذر استئناف إصلاح المراجعة %s", issue_number)
        if not retry.get("script_issue"):
            return "تعذر الاتصال أثناء الإصلاح. بقيت المسودة دون تركيب. أعد الوسم للمحاولة مجددًا."
    if not retry.get("script_issue"):
        reason = retry.get("editorial_error") or "تعذر إنشاء مراجعة بديلة. بقيت النسخة محفوظة بلا تركيب."
        store.update_draft(path, repair_stopped=reason)
        return reason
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
            if topic.get("script_issue") or topic.get("editorial_error"):
                meta_topics._save_public(data)
