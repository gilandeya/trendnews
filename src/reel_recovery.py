"""طلب إعادة التحرير لا يجيز تركيب الفيديو أو نشره."""
import logging
import os

from . import meta_topics, review, store

log = logging.getLogger(__name__)


def request(path, draft, issue, cfg):
    from . import publish, reel_editorial
    if draft.get("status") != "pending" or issue != draft.get("review_issue"):
        return "تعذرت مطابقة القضية بالمسودة المعلقة."
    # في Actions يكتب عامل الريل وحده إلى مستودع البيانات الخاص.
    if not os.getenv(publish.RENDER_DISPATCH_ENV):
        return reel_editorial.replace_pending(path, draft, issue, cfg)
    store.update_draft(path, repair_request=issue)
    meta_topics.request_qa_run(issue, cfg)
    return "طُلبت إعادة المراجعة من المقاطع المحفوظة. لن يُركّب الفيديو بهذا الطلب."


def process(cfg):
    from . import reel_editorial
    for path, draft in store.pending_drafts():
        issue = draft.get("repair_request")
        if not issue or not draft.get("editorial_date") or issue != draft.get("review_issue"):
            continue
        try:
            if review.issue_state(issue) == "closed":
                store.update_draft(path, remove=["repair_request"])
                continue
            message = reel_editorial.replace_pending(path, draft, issue, cfg)
            if message is None:
                review.comment(issue, "تعذّر فحص الفيديو. بقي طلب المراجعة محفوظًا لمحاولة متابعة واحدة قبل الكتابة.")
                continue
            store.update_draft(path, remove=["repair_request"])
            review.comment(issue, "### 🎬 نتيجة إعادة التحرير\n" + message)
        except Exception:
            log.exception("تعذرت متابعة إصلاح السيناريو #%s", issue)
