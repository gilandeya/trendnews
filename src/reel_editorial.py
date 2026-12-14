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
    marks, reason = reel_board.choose(topic, priv, cfg)
    if not marks:
        pause(topic, reason)
        return None
    notes = []
    questions, bites = meta_script.selected_material(marks, priv, cfg, notes)
    if len(bites) < max(2, int(cfg.path("reel.script.min_clips", 2))):
        pause(topic, "لم يتبقَّ ما يكفي من الإجابات بعد حذف التكرار.")
        return None
    draft, result = meta_script._compose(topic, data, priv, marks, questions, bites, notes, cfg, client)
    if result.get("status") != "ready":
        log.warning("السيناريو %s: %s", topic["id"], result.get("reason"))
        if draft.get("title_gap"):
            pause(topic, "لم تدعم الإجابات زاوية الهوك بعد فحص العناوين المتاحة. حُفظت الإجابات. عدّل توجيه الموضوع قبل إعادة المحاولة.")
        else:
            pause(topic, "لم يجتز السيناريو فحوص الكتابة. راجع زاوية الموضوع أو اختر مادة أخرى.")
        return None
    return draft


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
    title = draft["arabic"]["post_title"]
    if not number:
        body = youtube_publish.build_review_body([draft], os.getenv("GITHUB_REPOSITORY", ""),
                                                 os.getenv("GITHUB_REF_NAME", "main"), cfg)
        template = meta_script._texts(cfg).get("issue_title", "🎬 سيناريو: {title}")
        number = review.create_issue(template.format(title=title), body, labels=["youtube-review"])["number"]
        store.update_draft(path, review_issue=number, stage2_issue=number)
    topic.update(script_issue=number, script_draft=did)
    notify.say("script_ready", cfg, number, title=title)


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
