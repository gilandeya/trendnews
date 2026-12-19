"""جدولة المسودات المعتمدة ونشرها في أوقات الذروة.

    python -m src.publish --issue 12       # يجدول ما عُلّم عليه في الـ Issue
    python -m src.publish --issue 12 --now # ينشر فورًا بلا جدولة
    python -m src.publish --due            # ينشر ما حان وقته من الطابور
    python -m src.publish --ids a1b2,c3d4  # نشر فوري لمعرفات محددة
    python -m src.publish --verify         # فحص صلاحيات فيسبوك
    python -m src.publish --queue          # عرض الطابور
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

import requests

from . import cards, decisions, facebook, feedback, names_audit, review, stages, store
from .config import ROOT, env, load_config
from .reel import build_reel, has_ffmpeg
from .schedule import assign_slots, describe, is_due, spaced_slots

log = logging.getLogger("publish")


# ──────────────────────────── مساعدات ────────────────────────────


def fetch_issue(issue_number: int) -> dict:
    repo = env("GITHUB_REPOSITORY", required=True)
    token = env("GITHUB_TOKEN", required=True)
    resp = requests.get(
        f"https://api.github.com/repos/{repo}/issues/{issue_number}",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json"},
        timeout=45,
    )
    resp.raise_for_status()
    return resp.json()


def queued_drafts() -> list[tuple]:
    out = []
    for path in sorted(store.DRAFTS_DIR.glob("*/*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if data.get("status") != "queued":
            continue
        if store.origin_of(data) == "analysis" and not data.get("image"):
            # مسار التحليل صار يدخل هذا الطابور العام أيضًا منذ بوابة الفاصل
            # (Issue #1010): مسودة تحليل تؤجّلها البوابة داخل
            # youtube_publish.publish_ids مرّت أصلًا بـensure_title_card قبل
            # محاولة النشر، فحقل image موجود دومًا حين التأجيل طبيعي. غيابه
            # هنا عطب بنيوي بحت — تسرّب من فتح Issue مراجعة عام قبل الاعتماد
            # (نفس علّة الاستثناء القديم، Issue #707/#680) — فتُتخطى بسطر
            # سجل بدل أن تُعالَج هنا بلا بطاقة.
            log.warning("مسودة تحليل %s بلا صورة — تُتخطّى من الطابور العام",
                       data.get("id"))
            continue
        out.append((path, data))
    out.sort(key=lambda t: t[1].get("publish_at", ""))
    return out


def booked_times() -> list[datetime]:
    times = []
    for _, d in queued_drafts():
        try:
            times.append(datetime.fromisoformat(d["publish_at"]))
        except (KeyError, ValueError):
            pass
    return times


def first_comment_for(draft: dict, cfg) -> str | None:
    """نص التعليق الأول: رابط المصدر خارج متن المنشور."""
    if not cfg.path("facebook.link_in_first_comment", True):
        return None
    link = (draft.get("source") or {}).get("link")
    if not link:
        return None
    publishers = "، ".join((draft.get("source") or {}).get("publishers", [])[:3])
    prefix = cfg.path("facebook.comment_prefix", "المصدر")
    return f"{prefix}: {publishers}\n{link}" if publishers else f"{prefix}: {link}"


def ensure_reel(path, draft: dict, cfg) -> Path | None:
    """
    يبني الريل عند الحاجة فقط.

    كان يُبنى لكل مسودة أثناء الجمع، فتُهدر دقائق حوسبة على ريلز لا
    تُنشر أصلًا. الآن يُبنى لحظة النشر، وللمعتمَد فقط.
    """
    existing = draft.get("reel")
    if existing and (ROOT / existing).exists():
        return ROOT / existing

    spec = draft.get("reel_spec") or {}
    if not spec:
        log.warning("لا مواصفات ريل في المسودة — سيُنشر كصورة")
        return None
    if not has_ffmpeg():
        log.warning("⚠️ ffmpeg غير مثبّت — سيُنشر كصورة")
        return None

    relative = f"{Path(draft['image']).parent}/{draft['id']}.mp4"
    log.info("بناء الريل عند الطلب…")
    built = build_reel(
        spec.get("headline", draft["arabic"]["post_title"]),
        spec.get("category", ""),
        bool(spec.get("urgent")),
        spec.get("image_candidates") or [],
        cfg, ROOT / relative,
    )
    if not built:
        log.warning("تعذّر بناء الريل — سيُنشر كصورة")
        return None

    store.update_draft(path, reel=relative)
    return ROOT / relative


def _missing_draft_fields(draft: dict) -> list[str]:
    """الحقول التي يعتمد عليها ``publish_one`` بلا شرط. مسودة يوتيوب لم
    تُعتمَد بعد (أو أي مسودة معطوبة أخرى) قد تفتقد ``image`` تحديدًا —
    عمدًا، لا خطأً (Issue #680) — قبل أن تُبنى بطاقتها لحظة الاعتماد."""
    missing = []
    if not draft.get("image"):
        missing.append("image")
    if not draft.get("caption"):
        missing.append("caption")
    if not (draft.get("arabic") or {}).get("post_title"):
        missing.append("arabic.post_title")
    return missing


def _is_urgent(draft: dict) -> bool:
    return bool((draft.get("arabic") or {}).get("urgent"))


def _gap_defer_until(cfg) -> datetime | None:
    """موعد التأجيل إن مرّ على آخر منشور فعلي أقل من
    ``facebook.gap_min_minutes``، أو ``None`` إن لا داعي للتأجيل (Issue
    #1010). المصدر ``store.last_publish_at`` — لا «الآن» ولا مواعيد الطابور
    المحجوزة وحدها — فدفعة اعتُمدت للتو لا يمكنها تجاهل نشر خرج فعلًا قبل
    لحظات من دفعة أخرى مستقلة تمامًا (Issue، أو /صورة، أو --ids مباشرة)."""
    fcfg = cfg.get("facebook", {}) or {}
    gap_min = float(fcfg.get("gap_min_minutes", 30))
    gap_max = float(fcfg.get("gap_max_minutes", 60))
    last = store.last_publish_at()
    if last is None:
        return None
    now = datetime.now(timezone.utc)
    if now - last >= timedelta(minutes=gap_min):
        return None
    return last + timedelta(minutes=random.uniform(gap_min, gap_max))


def publish_one(path, draft: dict, cfg) -> tuple[bool, str]:
    """ينشر مسودة واحدة صورةً أو ريلًا. يعيد (نجح، سطر التقرير).

    مسودة ناقصة حقلًا أساسيًا (مثلًا مسودة يوتيوب تسرّبت إلى الطابور العام
    بلا حقل image — Issue #707) تُسجَّل failed وتُتخطى بدل أن تُسقط
    ``KeyError`` كامل الدفعة: مسودة واحدة معطوبة يجب ألا توقف بقية
    المنشورات السليمة في نفس التشغيلة.

    بوابة الفاصل (Issue #1010) هي القاعدة الوحيدة لإيقاع الصفحة عبر كل
    المسارات عدا العاجل، وتسبق أي عمل شبكي هنا: مسودة عاجلة (``arabic.urgent``
    — نفس فحص العجلة الذي يوجّه urgent/normal في ``cmd_burst``) تتجاوزها
    دومًا بلا أي تغيير. غير ذلك، إن مرّ على آخر منشور فعلي أقل من
    ``facebook.gap_min_minutes``، لا تُنشر: تصير ``queued`` بموعد جديد ضمن
    ``gap_min_minutes``-``gap_max_minutes`` بعد ذلك المنشور، والتأجيل ليس
    فشلًا — لا ``failed``، ولا ``failed_stage``، ولا ``error``، ولا قيد في
    ``decisions`` (نظير مبدأ ``queued`` الطبيعي في المسار العادي).
    """
    missing = _missing_draft_fields(draft)
    if missing:
        title = draft.get("id", "?")
        detail = f"حقول مفقودة: {', '.join(missing)}"
        log.warning("مسودة %s ناقصة الحقول (%s) — تُتخطى بلا نشر", title, detail)
        store.update_draft(path, status="failed", error=detail)
        return False, f"- ❌ `{title}` — {detail}"

    title = draft["arabic"]["post_title"][:60]

    if not _is_urgent(draft):
        when = _gap_defer_until(cfg)
        if when is not None:
            tzname = cfg.path("facebook.timezone", "UTC")
            store.update_draft(path, status="queued", publish_at=when.isoformat())
            return False, f"- ⏳ {title} — مؤجَّل إلى {describe(when, tzname)}"

    api_version = cfg.path("facebook.api_version", "v21.0")
    image_path = ROOT / draft["image"]
    comment = first_comment_for(draft, cfg)

    reel_path = ensure_reel(path, draft, cfg) if draft.get("publish_as_reel") else None

    if reel_path:
        try:
            res = facebook.publish_reel(reel_path, draft["caption"],
                                        api_version, first_comment=comment)
            now = datetime.now(timezone.utc)
            store.update_draft(
                path, status="published",
                published_at=now.isoformat(),
                facebook=res)
            decisions.record_published(draft)
            return True, f"- 🎬 [{title}]({res.get('url') or '#'})"
        except facebook.FacebookError as exc:
            log.warning("فشل نشر الريل — سيُنشر كصورة: %s", exc)

    if not image_path.exists():
        store.update_draft(path, status="failed", error="الصورة مفقودة")
        return False, f"- ❌ {title} — الصورة مفقودة"

    try:
        res = facebook.publish_photo(
            image_path, draft["caption"], api_version, first_comment=comment,
        )
    except facebook.FacebookError as exc:
        # failed_stage مقصور على هذا الموضع وحده (Issue #959): فشل هنا وحده
        # قابل للإحياء عبر Issue إحياء مستقل (open_review._revivable_drafts)
        # — «حقول مفقودة» (أعلاه) عطب بنيوي، و«الصورة مفقودة» (أسفله) لها
        # طريق /صورة القائم أصلًا، فكلاهما لا يحتاج مسارًا جديدًا.
        store.update_draft(
            path, status="failed", error=str(exc),
            failed_stage="facebook",
            failed_at=datetime.now(timezone.utc).isoformat(),
        )
        return False, f"- ❌ {title} — {exc}"

    now = datetime.now(timezone.utc)
    store.update_draft(
        path, status="published",
        published_at=now.isoformat(),
        facebook=res,
    )
    decisions.record_published(draft)
    note = " ⚠️ بلا تعليق" if res.get("comment_error") else ""
    return True, f"- ✅ [{title}]({res.get('url') or '#'}){note}"


def reel_data_root() -> Path:
    """جذر بيانات الريل (سحب trendnews-data) الذي يُنسب إليه reel_file. يُقرأ من البيئة وقت الاستدعاء لا وقت
    الاستيراد: publish.yml يضبط TRENDNEWS_YOUTUBE_POINTS_DIR على youtube-data/state/youtube_points ولا يضبط
    TRENDNEWS_REELS_DIR دائمًا، فالأب الثاني لنقاط اليوتيوب هو الجذر نفسه."""
    from . import config
    reels = os.environ.get("TRENDNEWS_REELS_DIR")
    if reels:
        return Path(reels).parent
    points = os.environ.get("TRENDNEWS_YOUTUBE_POINTS_DIR")
    return Path(points).parents[1] if points else config.YOUTUBE_POINTS_DIR.parents[1]


def reel_first_comment(draft: dict, cfg) -> str | None:
    """«المصادر:» ثم سطر «{القناة} — {الرابط}» لكل فيديو مصدر في مشاهد المقاطع، بلا تكرار لرابط. المفتاح نفسه الذي يطفئ
    تعليق الصور يطفئه (رفض فيسبوك صلاحية لا نوع منشور)."""
    if not cfg.path("facebook.link_in_first_comment", True):
        return None
    seen: dict[str, str] = {}
    for scene in (draft.get("script") or {}).get("scenes") or []:
        url = scene.get("video_url")
        if scene.get("kind") in ("clip", "cold_open_clip") and url and url not in seen:
            seen[url] = scene.get("channel_display") or ""
    if not seen:
        return None
    head = cfg.path("reel.review.sources_comment", "المصادر:")
    return "\n".join([head] + [f"{ch} — {url}" if ch else url for url, ch in seen.items()])


def publish_reel_draft(path, draft: dict, cfg) -> tuple[bool, str]:
    """ينشر ريلًا معتمدًا فورًا على فيسبوك ريلز (Issue #1472، R4b). يعيد (نجح، سبب أو رابط).
    لا بوابة تباعد ولا احتياط بنشر صورة؛ الفشل failed_stage="facebook_reel" ويُعاد بإعادة وسم approved."""
    from . import reel_review
    texts = cfg.path("reel.review", {}) or {}
    video = reel_data_root() / (draft.get("reel_file") or "")

    def fail(reason: str) -> tuple[bool, str]:
        store.update_draft(path, status="failed", error=reason, failed_stage="facebook_reel",
                           failed_at=datetime.now(timezone.utc).isoformat())
        return False, reason

    from . import reel_window
    if reason := reel_window.draft_error(draft):
        return fail(reason)
    if not draft.get("reel_file") or not video.is_file():
        return fail(texts.get("file_missing", "ملف الريل غير موجود: {path}").format(path=video))
    caption = reel_review.selected_headline(draft)
    # S12: سطر المصادر في النص فقط إن فُعّل post_sources؛ التعليق الأول يحملها بروابطها
    if draft.get("render_sources") and texts.get("post_sources", False):
        caption += "\n\n" + cfg.path("reel.render.texts.clips_from").format(channels=draft["render_sources"])
    try:
        res = facebook.publish_reel(video, caption, cfg.path("facebook.api_version", "v21.0"),
                                    first_comment=reel_first_comment(draft, cfg))
    except facebook.FacebookError as exc:
        return fail(str(exc))
    seconds = round(float(draft.get("duration_seconds") or 0))
    store.update_draft(path, remove=["error", "failed_stage", "failed_at"], status="published",
                       published_at=datetime.now(timezone.utc).isoformat(), facebook=res, reel_seconds=seconds)
    decisions.record_published(draft)
    return True, res.get("url") or ""


def reel_path_line(draft_id: str, cfg) -> str:
    """سطر مسار النشر الفعلي لتعليق النجاح (L1، Issue #1627): فيديو عادي بسبب رفض الريلز، أو ريل قبله فيسبوك رغم تجاوزه 90 ث.
    فارغ لريل عادي قصير. يقرأ ما حُفظ على المسودة فلا يعتمد على نسخة قديمة منها."""
    found = store.load_draft(draft_id)
    if not found:
        return ""
    d = found[1]
    texts = cfg.path("reel.review", {}) or {}
    fb, seconds = d.get("facebook") or {}, d.get("reel_seconds") or 0
    if fb.get("kind") == "video":
        return texts.get("published_as_video", "").format(seconds=seconds, reason=fb.get("reel_error") or "—")
    if fb.get("kind") == "reel" and seconds > int(texts.get("reel_api_max_seconds", 90)):
        return texts.get("published_long_reel", "").format(seconds=seconds)
    return ""


def report(lines: list[str], published: int, total: int,
           issue_number: int | None = None, close: bool = False) -> None:
    text = f"### 🚀 نُشر {published} من {total}\n" + "\n".join(lines)
    log.info("النتيجة: %d/%d", published, total)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    if issue_number:
        review.comment(issue_number, text)
        if close and published:
            review.close_issue(issue_number)


# ──────────────────────────── الأوامر ────────────────────────────


def collect_pending(ids: list[str], lines: list[str]) -> list[tuple]:
    """يجمع المسودات القابلة للنشر، مرتبة بالأعلى ترندًا أولًا."""
    pending: list[tuple] = []
    for draft_id in ids:
        found = store.load_draft(draft_id)
        if not found:
            lines.append(f"- ❌ `{draft_id}` — المسودة غير موجودة")
            continue
        path, draft = found
        status = draft.get("status")
        if status in ("published", "queued"):
            lines.append(f"- ↩️ {draft['arabic']['post_title'][:50]} — {status}")
            continue
        pending.append((path, draft))

    # الأعلى مؤشرًا أولًا — هو الذي يخرج فورًا في نمط الدفعة
    pending.sort(key=lambda t: -float(t[1].get("score", 0)))
    return pending


def cmd_burst(ids: list[str], cfg, issue_number: int | None,
              only_urgent: bool = False, skip_urgent: bool = False,
              inline_cap_minutes: float | None = None) -> int:
    """
    ينشر المعتمَد وفق أربع قواعد:

      1. منشور واحد فقط           → فورًا
      2. عاجل                     → فورًا مهما كان العدد
      3. أكثر من واحد وليس عاجلًا → الأعلى مؤشرًا فورًا
      4. البقية                   → فاصل عشوائي 30-60 دقيقة

    الفاصل عشوائي لا ثابت: النشر على إيقاع منتظم تمامًا نمط آلي واضح.

    ``inline_cap_minutes`` يتجاوز ``facebook.max_inline_minutes`` من
    الإعداد عند تمريره صراحة (Issue #315): استدعاء collect_finalize.finalize
    يمرّر 0 لأنه يعمل داخل مهمة urgent (سقفها 20 دقيقة في publish.yml)،
    وأصغر فاصل يحسبه spaced_slots هو 30 دقيقة — أي sleep واحد يتجاوز
    السقف حتمًا. بصفر، يُنشر المستحق الآن فقط (wait<=0) والبقية تُعلَّم
    queued بلا انتظار، ويلتقطها سيّر queue.yml كل 30 دقيقة.
    """
    fcfg = cfg.get("facebook", {}) or {}
    gap_min = float(fcfg.get("gap_min_minutes", 30))
    gap_max = float(fcfg.get("gap_max_minutes", 60))
    tzname = fcfg.get("timezone", "UTC")
    max_inline = (float(inline_cap_minutes) if inline_cap_minutes is not None
                 else float(fcfg.get("max_inline_minutes", 120)))

    lines: list[str] = []
    pending = collect_pending(ids, lines)      # مرتّبة تنازليًا بالمؤشر
    if not pending:
        text = "### ℹ️ لا جديد للنشر\n" + "\n".join(lines)
        if issue_number:
            review.comment(issue_number, text)
        return 0

    urgent = [t for t in pending if t[1]["arabic"].get("urgent")]
    normal = [t for t in pending if not t[1]["arabic"].get("urgent")]

    # مساران مستقلان: العاجل لا يقف خلف طابور العادي.
    # القاعدة كانت تعمل داخل التشغيل الواحد، لكن قفل التزامن كان يوقف
    # تشغيل العاجل خلف تشغيل عادي قد ينتظر ساعتين قبل منشوره التالي.
    if only_urgent:
        normal = []
        if not urgent:
            log.info("لا عاجل في هذه الدفعة — المسار السريع ينتهي")
            return 0
    elif skip_urgent:
        urgent = []
        if not normal:
            log.info("لا عادي في هذه الدفعة")
            return 0

    now = datetime.now(timezone.utc)
    plan: list[tuple] = [(item, now) for item in urgent]   # كل عاجل فورًا

    if normal:
        # نقطة الانطلاق تحترم آخر منشور فعلي وآخر موعد محجوز معًا (Issue
        # #1010)، لا «الآن» وحدها — بوابة publish_one ستؤجِّل على أي حال إن
        # فاتها هذا، لكن حسابها هنا مسبقًا يمنع دورة تأجيل/إعادة جدولة لا
        # داعي لها لكل مسودة في الدفعة.
        last_pub = store.last_publish_at()
        booked = booked_times()
        start = now
        if last_pub is not None:
            start = max(start, last_pub + timedelta(minutes=gap_min))
        if booked:
            start = max(start, max(booked) + timedelta(minutes=gap_min))

        # الأعلى مؤشرًا فوري إن لم يسبقه عاجل ولا فاصل مستحق بعد، وإلا فبعد فاصل
        first = start if not urgent else None
        slots = spaced_slots(len(normal), gap_min, gap_max,
                             now=first or start)
        if urgent:
            shift = slots[0] - start
            offset = timedelta(minutes=random.uniform(gap_min, gap_max))
            slots = [t - shift + offset for t in slots]
        plan += list(zip(normal, slots))

    for (path, _), when in plan:
        store.update_draft(path, status="queued", publish_at=when.isoformat())

    log.info("عاجل: %d (فوري) · عادي: %d (فاصل %g-%g دقيقة)",
             len(urgent), len(normal), gap_min, gap_max)

    published, deferred_count = 0, 0
    for (path, draft), when in plan:
        wait = (when - datetime.now(timezone.utc)).total_seconds()
        if wait > max_inline * 60:
            deferred_count += 1
            lines.append(f"🕐 {draft['arabic']['post_title'][:50]} → "
                         f"**{describe(when, tzname)}**")
            continue

        fresh = store.load_draft(draft["id"])
        if not fresh or fresh[1].get("status") == "published":
            continue

        # الفاصل بعد النشر الفعلي فقط (Issue #740): مسودة ستُتخطى حتمًا
        # (ناقصة حقلًا أساسيًا — مثلًا مسودة يوتيوب تسرّبت إلى هذا الطابور
        # قبل التوجيه بالأصل أعلاه، أو أي تعطّب بيانات آخر) لا تستحق انتظار
        # موعدها المجدول: عطل حقيقي وقع حين انتظر السير 30-60 دقيقة كاملة
        # قبل كل مسودة من أربع خرجت failed فورًا بلا نشر.
        if wait > 0 and not _missing_draft_fields(fresh[1]):
            log.info("انتظار %.0f دقيقة قبل المنشور التالي…", wait / 60)
            time.sleep(wait)

        ok, line = publish_one(fresh[0], fresh[1], cfg)
        published += ok
        mark = "🔴 عاجل " if draft["arabic"].get("urgent") else ""
        lines.append(mark + line.lstrip("- "))
        log.info("(%d/%d) %s", len(lines), len(plan), line[:70])

    header = (f"### {'🔴 عاجل' if only_urgent else '🚀'} نُشر {published} "
              f"من {len(plan)}\n"
              f"<sub>العاجل والأعلى مؤشرًا فورًا، والبقية بفاصل "
              f"{gap_min:g}-{gap_max:g} دقيقة"
              + (f" · {deferred_count} في الطابور" if deferred_count else "")
              + f" (بتوقيت {tzname}).</sub>\n")
    text = header + "\n".join(f"- {l}" for l in lines)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if issue_number:
        review.comment(issue_number, text)
        # المسار السريع لا يغلق الـ Issue: العادي ما زال ينتظر نشره
        if published and not only_urgent:
            review.close_issue(issue_number)
    return 0


def cmd_schedule(ids: list[str], cfg, issue_number: int | None) -> int:
    """يضع المسودات المعتمدة في الطابور بمواعيد ذروة."""
    fcfg = cfg.get("facebook", {}) or {}
    tzname = fcfg.get("timezone", "UTC")

    lines: list[str] = []
    pending = collect_pending(ids, lines)

    if not pending:
        text = "### ℹ️ لا جديد للجدولة\n" + "\n".join(lines)
        if issue_number:
            review.comment(issue_number, text)
        log.info("لا مسودات جديدة")
        return 0

    slots = assign_slots(
        len(pending),
        fcfg.get("peak_hours") or [18],
        tzname,
        int(fcfg.get("min_gap_minutes", 120)),
        taken=booked_times(),
    )

    for (path, draft), when in zip(pending, slots):
        store.update_draft(path, status="queued", publish_at=when.isoformat())
        lines.append(
            f"- 🕐 {draft['arabic']['post_title'][:55]} → **{describe(when, tzname)}**"
        )

    text = (f"### 🗓️ جُدول {len(pending)} منشور\n"
            + "\n".join(lines)
            + f"\n\n<sub>المواعيد بتوقيت {tzname}. ينشر البوت كلًا منها في وقته "
              "تلقائيًا. لإلغاء منشور، غيّر `status` في ملفه إلى `cancelled`.</sub>")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if issue_number:
        review.comment(issue_number, text)
        review.close_issue(issue_number)
    log.info("جُدول %d منشور", len(pending))
    return 0


def cmd_due(cfg) -> int:
    """ينشر أقدم مسودة مستحقة فقط — لا الدفعة كاملة دفعة واحدة.

    قوائم الانتظار تُبنى بفواصل عشوائية 30-60 دقيقة (spaced_slots) كي لا
    يبدو النشر آليًا. لو فاتت queue.yml تشغيلة أو أكثر (جدولة GitHub غير
    مضمونة — Issue #327)، يتراكم أكثر من منشور مستحق معًا؛ نشرها كلها في
    حلقة واحدة بلا فاصل ينتج بالضبط النمط الآلي الذي صُمم spaced_slots
    لتجنبه. لذا تشغيلة واحدة تنشر الأقدم فقط، وتترك الباقي فيلتقطه
    التشغيلات التالية — فالفاصل بين المنشورات المتراكمة يصبح فاصل
    التشغيلات نفسه بدل صفر.
    """
    rows = queued_drafts()
    due = [(p, d) for p, d in rows if is_due(d.get("publish_at", ""))]
    if not due:
        log.info("لا شيء مستحق الآن (%d في الطابور)", len(rows))
        if rows:
            tzname = cfg.path("facebook.timezone", "UTC")
            nxt = datetime.fromisoformat(rows[0][1]["publish_at"])
            log.info("التالي: %s", describe(nxt, tzname))
        return 0

    if len(due) > 1:
        log.info("%d منشورًا مستحقًا معًا — يُنشر الأقدم فقط، والبقية "
                 "تنتظر التشغيلة التالية", len(due))

    path, draft = due[0]
    ok, line = publish_one(path, draft, cfg)
    report([line], int(ok), 1)
    return 0


def cmd_now(ids: list[str], cfg, issue_number: int | None) -> int:
    """نشر فوري بلا جدولة."""
    lines, published, total = [], 0, 0
    for draft_id in ids:
        found = store.load_draft(draft_id)
        if not found:
            lines.append(f"- ❌ `{draft_id}` — غير موجودة")
            continue
        path, draft = found
        if draft.get("status") == "published":
            lines.append(f"- ↩️ `{draft_id}` — منشور مسبقًا")
            continue
        # Issue #765، بند 3: منشور تحقيق يجب أن يمرّ بمراجعة Issue دومًا —
        # issue_number is None يعني هذا الاستدعاء جاء من --ids المباشر (نشر
        # فوري بمعرّف بلا قراءة مربعات اعتماد أصلًا)، لا من ids المُستخرجة
        # فعليًا عبر review.parse_approved في المسار المعتاد (args.issue حقيقي
        # دومًا هناك). لا نشر تلقائي يلتقط مسودة تحقيق خارج تلك القراءة.
        if draft.get("is_investigation") and issue_number is None:
            lines.append(f"- 🚫 `{draft_id}` — مسودة تحقيق: تتطلب مراجعة Issue فعلية، "
                         "لا نشرًا مباشرًا بالمعرّف")
            continue
        total += 1
        ok, line = publish_one(path, draft, cfg)
        published += ok
        lines.append(line)

    report(lines, published, total, issue_number, close=True)
    return 0


def open_final_review(primary_issue: int, draft_ids: list[str], cfg) -> None:
    """يفتح Issue مراجعة نهائية واحدًا يعرض بطاقة كل منشور عُلِّم عليه 🎴 في
    هذه الدفعة (Issue #858، الجزء الثاني) -- البطاقة مبنيّة مسبقًا فعليًا
    (publish.main يبنيها لكل معتمَد، بصرف النظر عن 🎴، قبل هذا التفرّع، انظر
    توثيق CLAUDE.md) فلا بناء هنا، فقط عرض للمراجع قبل النشر الفعلي.

    عامة لا خاصة بمسار الأخبار (اسمها بلا شرطة سفلية منذ Issue #1000): مسار
    التحليل يستدعيها أيضًا (youtube_publish.publish_ids) لمن عُلِّم عليه 🎴
    هناك -- نفس بناء review.build_final_review_body، لا باني نصّ ثالث
    (نصّ طلب الإصدار: "لا باني نصّ ثالث"). البطاقة هناك أيضًا مبنيّة مسبقًا
    (ensure_title_card) قبل هذا النداء، بنفس المبدأ."""
    rows = []
    for draft_id in draft_ids:
        found = store.load_draft(draft_id)
        if found:
            rows.append(found)
    if not rows:
        return

    # تنازليًا بالدرجة للعرض فقط (Issue #874) — لا علاقة بترتيب القراءة
    # أعلاه، المبني على draft_ids كما وردت من مربعات الاعتماد.
    rows = review.sort_by_score(rows, key=lambda row: row[1])

    repo = env("GITHUB_REPOSITORY") or ""
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    review.ensure_labels()
    drafts = [d for _, d in rows]
    issue = review.create_issue(
        title=(f"🎴 مراجعة نهائية {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC "
               f"— {len(drafts)} منشور"),
        body=review.build_final_review_body(drafts, repo, branch, cfg),
        labels=["final-review"],
    )
    for path, _ in rows:
        store.update_draft(path, review_issue=issue["number"])

    review.comment(
        primary_issue,
        f"🎴 {len(drafts)} منشور بانتظار مراجعة نهائية للبطاقة قبل النشر — "
        f"Issue #{issue['number']}.",
    )


def report_conflicts(issue_number: int, conflicts: list[dict], stage: int, cfg) -> None:
    """تنبيه واحد على القضية بكل خبر عُلِّم فيه أكثر من خيار انتقال (Issue
    #1182). المنفَّذ ما أعاده stages.parse_actions (الأبكر يغلب)؛ التنبيه
    كي لا يمرّ التعارض بلا أثر مرئي."""
    if not conflicts:
        return
    lines = ["⚠️ عُلِّم أكثر من خيار انتقال على بعض الأخبار — نُفِّذ الأبكر ترتيبًا:"]
    for item in conflicts:
        found = store.load_draft(item["id"])
        # الريل بلا arabic (Issue #1538، W4): عنوانه title أو عنوان سيناريوه
        title = ((found[1].get("arabic") or {}).get("post_title") or found[1].get("title") or item["id"])[:50] \
            if found else item["id"]
        marked = " + ".join(stages.action_label(a, stage, cfg) for a in item["marked"])
        lines.append(f"- {title}: {marked} ← نُفِّذ: "
                     f"{stages.action_label(item['marked'][0], stage, cfg)}")
    review.comment(issue_number, "\n".join(lines))


def _return_analysis_to_selection(path: Path, draft: dict, title: str, stage: int) -> str:
    """فرع التحليل من go1 (Issue #1187). المسودة تُعلَّم returned بالطريقة نفسها
    (الحقول ذاتها، لا لمس للنص والعناوين والبطاقة)، وموضوعها في ملف تاريخه
    يصير returned (youtube_cluster.mark_topic_returned) فتنسخه
    youtube_cluster.open_selection إلى أول قضية اختيار تالية. مسودة بلا topic_id
    (كُتبت قبل هذا الإصدار) أو موضوعها غائب من ملفه لا تُرجَع: تبقى pending
    ويُبلَّغ بذلك — لا شيء تعود إليه فتضيع."""
    from . import youtube_cluster
    topic_id, topic_date = draft.get("topic_id"), draft.get("topic_date")
    if not (topic_id and topic_date):
        return (f"- ⚠️ {title} — مسودة قديمة بلا رابطة موضوع، لا ترشيح تعود إليه، "
                "بقيت في مكانها")
    now = datetime.now(timezone.utc).isoformat()
    # W2a (Issue #1534): قضية الترشيح التي جاء منها الموضوع تُعاد فتحها ليعيد المراجع الطلب منها (W3)
    # بدل نقل الموضوع إلى قضية جديدة. موضوع بلا selection_issue أو قضية لا تُفتح ← النقل القديم.
    live = youtube_cluster.find_live_topic(topic_date, topic_id)
    selection = (live or {}).get("selection_issue")
    if selection:
        cfg = load_config()
        try:
            review.reopen_issue(selection)
        except Exception as exc:  # noqa: BLE001 — عطل GitHub يعيدنا إلى النقل القديم لا إلى الضياع
            log.warning("تعذّرت إعادة فتح قضية الترشيح #%s فنُقل الموضوع إلى قضية جديدة: %s",
                        selection, exc)
        else:
            try:
                review.remove_label(selection, "approved")
                review.comment(selection, cfg.path("youtube.redo.texts.returned_comment").format(
                    title=(live.get("title") or title), stage2=draft.get("review_issue") or "?"))
            except Exception as exc:  # noqa: BLE001 — القضية فُتحت فعلًا؛ التعليق ثانوي
                log.warning("أُعيد فتح #%s لكن تعذّر وسمها/التعليق عليها: %s", selection, exc)
            store.update_draft(path, status="returned", returned_from_stage=stage,
                               returned_at=now)
            decisions.record_returned(draft, stage, selection)
            return (f"- ↩️ {title} — أُعيد فتح قضية الترشيح #{selection}؛ "
                    "علّم صيغته فيها من جديد وأضف approved")
    else:
        log.warning("موضوع %s بلا selection_issue معروف — نقله إلى قضية ترشيح جديدة", topic_id)
    topic = youtube_cluster.mark_topic_returned(
        topic_date, topic_id, draft["id"], stage, now)
    if topic is None:
        return (f"- ⚠️ {title} — موضوعها غير موجود في ملف {topic_date}، "
                "بقيت في مكانها")
    store.update_draft(path, status="returned", returned_from_stage=stage,
                       returned_at=now)
    decisions.record_returned(draft, stage, topic.get("selection_issue"))
    return _ANALYSIS_RETURNED_LINE.format(title=title)


# سطر نجاح go1 للتحليل قبل معرفة رقم القضية؛ return_to_selection تستبدله بالرقم بعد فتحها (Issue #1392)
_ANALYSIS_RETURNED_LINE = "- ↩️ {title} — أُعيد موضوعها إلى الترشيح"


def return_to_selection(draft_ids: list[str], stage: int) -> list[str]:
    """go1 — عودة خبر أخبار من المرحلة 2 أو 3 إلى ترشيح المواضيع (Issue #1184).
    تعيد سطور تقرير للقضية. لا نداء نموذج هنا ولا بعد: المسودة تُحفظ كما هي
    (status="returned" ليست pending فلا تدخل مراجعة ولا إحياء ولا نشرًا) ويُعاد
    استعمالها كما هي حين يتقدّم الخبر من الترشيح (collect_finalize).

    الحارس status == "pending" يجعل إعادة التشغيل (urgent ثم normal لحدث
    approved واحد) بلا أثر ثانٍ. مسودة بلا أي ملف مرشح (جُمعت بلا preselect)
    لا يُرجَع بها: لا عرض لها في الترشيح فتضيع — تبقى pending كما هي ويُبلَّغ
    بذلك بدل أن تموت بصمت."""
    lines: list[str] = []
    important_sources: set[int] = set()
    analysis_lines: list[int] = []
    for draft_id in draft_ids:
        found = store.load_draft(draft_id)
        if not found:
            continue
        path, draft = found
        if draft.get("status") != "pending":
            continue
        title = (draft.get("arabic") or {}).get("post_title", draft_id)[:50]
        if store.origin_of(draft) == "analysis":
            lines.append(_return_analysis_to_selection(path, draft, title, stage))
            if lines[-1] == _ANALYSIS_RETURNED_LINE.format(title=title):
                analysis_lines.append(len(lines) - 1)
            continue
        if store.origin_of(draft) == "important":
            lines.append(_return_important_to_selection(path, draft, title, stage,
                                                        important_sources))
            continue
        cand = store.latest_candidate(draft_id)
        if not cand:
            lines.append(f"- ⚠️ {title} — لا مرشح محفوظ لهذا الخبر (لم يمرّ بالترشيح)، "
                         "بقي في مكانه")
            continue
        cand_path, cand_data = cand
        now = datetime.now(timezone.utc).isoformat()
        store.update_draft(path, status="returned", returned_from_stage=stage,
                           returned_at=now)
        store.update_candidate(cand_path, status="pending", selection_issue=None,
                               returned=True, returned_from_stage=stage,
                               returned_at=now)
        decisions.record_returned(draft, stage, cand_data.get("selection_issue"))
        lines.append(f"- ↩️ {title} — أُعيد إلى مرحلة ترشيح المواضيع "
                     "(يظهر في أول قضية ترشيح تالية، ولا صياغة جديدة عند تقدّمه)")
    if analysis_lines:
        # التحليل (Issue #1392): تُفتح قضية الاختيار فورًا بالمُعاد وحده بدل انتظار العنقدة التالية،
        # مرة واحدة لكل الدفعة. المساران السريعان لا يصلان هنا (المستدعون يحمون المسار العادي وحده).
        # عطل فتحها يترك المواضيع returned فتلتقطها العنقدة التالية، والسطر يقول ذلك.
        from . import youtube_cluster
        try:
            opened = youtube_cluster.reopen_returned(load_config(), datetime.now(timezone.utc))
            number = (opened.get("issue") or {}).get("number")
        except Exception as exc:  # noqa: BLE001 — عطل GitHub لا يُسقط معالجة go1
            log.warning("تعذّر فتح قضية إعادة ترشيح التحليل: %s", exc)
            number = None
        for i in analysis_lines:
            if number:
                lines[i] += f": #{number}"
            else:
                lines[i] += (" (تعذّر فتح قضية الترشيح الآن — بقي موضوعها returned "
                             "ويظهر في أول قضية اختيار تالية)")
    if important_sources:
        # «هام» (Issue #1221): لا فاتح دوري لقضايا ترشيحه كما للأخبار، فتُفتح القضية الجديدة هنا
        # فورًا من الملف المحفوظ بلا حكم جديد
        from . import important_finalize
        cfg = load_config()
        for source in sorted(important_sources):
            number = important_finalize.reopen_selection(source, cfg)
            if number:
                lines.append(f"- 📌 فُتحت قضية ترشيح «هام» جديدة للنص #{source}: #{number}")
    return lines


def _return_important_to_selection(path, draft: dict, title: str, stage: int,
                                   sources: set[int]) -> str:
    """go1 لمسودة «هام» (Issue #1221): تصير returned بنصها وعناوينها وبطاقتها (لا كتابة لاحقة)،
    والنقطة في state/important تعود offered وreturned بلا قضية، فتجمعها reopen_selection."""
    from . import important
    source = draft.get("source_issue")
    result = important.load_saved(source) if source else None
    # منشور الخبر الرئيسي (#1293) معرّفه عنصر في article_items؛ المسودة القديمة نقطة في points
    point = next((p for p in ((result or {}).get("article_items") or []) + ((result or {}).get("points") or [])
                  if p.get("id") == draft.get("point_id")), None)
    if not point:
        return (f"- ⚠️ {title} — لا نقطة محفوظة لهذه المسودة في state/important، بقيت في مكانها")
    now = datetime.now(timezone.utc).isoformat()
    previous = point.get("selection_issue") or draft.get("selection_issue")
    store.update_draft(path, status="returned", returned_from_stage=stage, returned_at=now)
    point.update(status="offered", selection_issue=None, returned=True,
                 returned_from_stage=stage, returned_at=now, draft_id=draft["id"])
    important.save(result)
    decisions.record_returned(draft, stage, previous)
    sources.add(source)
    return (f"- ↩️ {title} — أُعيدت إلى مرحلة ترشيح «هام» "
            "(قضية ترشيح جديدة، ولا كتابة جديدة عند تقدّمها)")


def _reopen_stage2_or_none(stage2: int, draft: dict, comment_text: str) -> int | None:
    """يعيد فتح قضية المرحلة 2 (youtube_publish.reopen_stage2) ويعيد رقمها، أو None للاحتياط القديم
    (قضية مفتوحة، أو عطل API) مع تحذير في السجل (Issue #1536، W2b)."""
    from . import youtube_publish
    try:
        if youtube_publish.reopen_stage2(int(stage2), draft.get("topic_id"), comment_text, load_config()):
            return int(stage2)
        log.warning("قضية المرحلة 2 #%s لم تُعد فتحها (مفتوحة الآن أو بلا مسودات) — المسودة %s إلى قضية "
                    "مرحلة 2 جديدة", stage2, draft["id"])
    except Exception as exc:  # noqa: BLE001 — عطل GitHub يعيدنا إلى السلوك القديم لا إلى الضياع
        log.warning("تعذّرت إعادة فتح قضية المرحلة 2 #%s فتعود المسودة %s إلى قضية جديدة: %s",
                    stage2, draft["id"], exc)
    return None


def cmd_final_review(issue_number: int, body: str, cfg, urgent_only: bool = False) -> int:
    """اعتماد Issue المراجعة النهائية (Issue #858، الجزء الثاني): المعلَّم
    يُنشر مباشرة بلا إعادة بناء بطاقة ولا اختيار عنوان ولا تعديل نص --
    البطاقة مبنيّة مسبقًا والعنوان محسوم منذ المراجعة الأولية. ما لم يُعلَّم
    (ولم يُعلَّم بـ↩️) يصير rejected بنفس آلية الرفض التلقائي في المسار
    العادي (Issue #841). ↩️ يغلب ✔️ على نفس المنشور -- نفس مبدأ «الرفض يغلب
    الاعتماد» القائم قبل Issue #841. حارس النشر المزدوج (status ==
    "published") ضروري هنا تحديدًا لأن publish.yml يُشغّل مساري urgent
    وnormal لنفس حدث وسم approved معًا (Issue #745)، وكلاهما قد يصل هذا
    الفرع لنفس الـIssue النهائي.

    **مسودات التحليل تُفصَل عن الباقي وتُنشر عبر youtube_publish.publish_ids
    (Issue #1008):** نشر المعلَّم هنا كان يستدعي publish_one في حلقة بلا سقف
    ولا فاصل -- دفعة تحليل واصلة من Issue نهائي (Issue #1000) كانت تخرج دفعة
    واحدة، متجاوزة youtube.publish.max_per_run/spacing_minutes اللذين يطبّقهما
    publish_ids في كل مسار تحليل آخر (المسار العادي، وcmd_revival). ``body``/
    ``issue_number`` فارغان في هذا النداء عمدًا -- جسم Issue المراجعة النهائية
    لا يحمل مربعات 🎴 إطلاقًا (البطاقة والعنوان محسومان مسبقًا، نفس مبدأ
    #858)، فتمرير جسمه الفعلي قد يُقرأ خطأً كمربع 🎴 من نصّ آخر ويعيد فتح
    Issue نهائي ثانٍ. مسار الأخبار يبقى بلا سقف دفعة كما كان منذ #858 -- كل
    معتمَد يُمرَّر إلى publish_one في حلقة واحدة بلا تقطيع؛ الفاصل بين
    المنشورات غير العاجلة صار مضمونًا من داخل publish_one نفسها (بوابة
    الفاصل، Issue #1010) لا من هذه الحلقة.

    الباقي فوق السقف يُعالَج بنفس آلية cmd_revival حرفيًا (Issue #961): الـ
    Issue لا يُغلق، وسم approved يُزال عبر review.remove_label، وسطر ⏳ لكل
    مسودة باقية + سطر ختامي يطلب إعادة الوسم لمتابعتها."""
    all_ids = review.all_draft_ids(body)
    # المرحلة 3 (Issue #1182): publish = ما كان ✔️ بلا ↩️، go2 = ↩️ — القراءة
    # بعلامات go: أو بالترجمة القديمة لقضية مفتوحة قبل التحديث.
    actions, conflicts = stages.read_actions(body, 3)
    back_ids = [i for i in all_ids if actions.get(i) == "go2"]
    approved_ids = [i for i in all_ids if actions.get(i) == "publish"]
    go1_ids = [i for i in all_ids if actions.get(i) == "go1"]
    # urgent وnormal يصلان هذا الفرع لنفس الحدث (Issue #745): التنبيه من
    # المسار العادي وحده كي لا يتكرر.
    if not urgent_only:
        report_conflicts(issue_number, conflicts, 3, cfg)

    lines: list[str] = []

    # go1 من المرحلة 3 (Issue #1184): المسار العادي وحده يعالجه — نفس تحفّظ
    # فتح القضايا والتنبيه، والحارس داخل الدالة يمنع الأثر المزدوج أصلًا.
    returned_lines = [] if urgent_only else return_to_selection(go1_ids, 3)
    lines += returned_lines

    for draft_id in back_ids:
        found = store.load_draft(draft_id)
        if not found:
            continue
        path, draft = found
        if draft.get("status") != "pending":
            continue
        title = draft['arabic']['post_title'][:50]
        reopened_issue = None
        stage2 = draft.get("stage2_issue")
        if store.origin_of(draft) == "analysis" and stage2:
            # W2b (Issue #1536): مقال تحليل يعود إلى قضية المرحلة 2 نفسها لا إلى قضية جديدة
            store.update_draft(path, status="pending", remove=["image", "image_info"], review_issue=stage2)
            reopened_issue = _reopen_stage2_or_none(
                stage2, draft, cfg.path("youtube.redo.texts.back_from_final_comment", "").format(
                    title=title, final=issue_number))
            if reopened_issue is None:
                store.update_draft(path, remove=["review_issue"])
        else:
            if store.origin_of(draft) == "analysis":
                log.warning("مسودة تحليل %s بلا stage2_issue (قديمة) — تعود إلى المرحلة 2 في قضية جديدة", draft["id"])
            store.update_draft(path, status="pending",
                               remove=["image", "image_info", "review_issue"])
        if reopened_issue:
            lines.append(cfg.path("youtube.redo.texts.back_from_final_line", "").format(
                title=title, stage2=reopened_issue))
        else:
            lines.append(f"- ↩️ {title} — أُعيد للمراجعة الأولية")

    # عدم الاعتماد (ولا العودة) = رفض ضمني، بنفس مبدأ المسار العادي
    # (Issue #841) — مقيَّد بمعرّفات هذا الـIssue وحده.
    to_reject = [i for i in all_ids if i not in back_ids and i not in approved_ids
                 and i not in go1_ids]
    if to_reject:
        entries = feedback.load()
        rejected_now = 0
        for draft_id in to_reject:
            found = store.load_draft(draft_id)
            if not found or found[1].get("status") != "pending":
                continue
            store.update_draft(found[0], status="rejected")
            feedback.record(entries, found[1], tag="لم يُعتمد", note="")
            decisions.record_rejected_unchecked(found[1])
            rejected_now += 1
        if rejected_now:
            feedback.save(entries)
            log.info("الـIssue النهائي #%s: %d مسودة لم تُعتمد — سُجّلت مرفوضة",
                     issue_number, rejected_now)

    published = 0
    analysis_ids: list[str] = []
    news_pending: list[tuple] = []
    for draft_id in approved_ids:
        found = store.load_draft(draft_id)
        if not found:
            lines.append(f"- ❌ `{draft_id}` — المسودة غير موجودة")
            continue
        path, draft = found
        if draft.get("status") == "published":
            # حارس النشر المزدوج (Issue #858) -- نفس مبدأ فحص status في
            # youtube_publish.publish_ids.
            lines.append(f"- ↩️ {draft['arabic']['post_title'][:50]} — منشور مسبقًا")
            continue
        if store.origin_of(draft) == "analysis":
            analysis_ids.append(draft_id)
        else:
            news_pending.append((path, draft))

    # مسار الأخبار: بلا سقف دفعة -- بلا تغيير عن #858. الفاصل بين غير العاجل
    # تكفّلت به بوابة publish_one (Issue #1010): معتمَد قد يخرج queued بدل
    # published إن نُشر شيء آخر قبله بلحظات من دفعة مستقلة.
    for path, draft in news_pending:
        ok, line = publish_one(path, draft, cfg)
        published += ok
        lines.append(line)

    analysis_remaining: list[str] = []
    if analysis_ids:
        from . import youtube_publish
        yt_lines, yt_published, _, analysis_remaining = youtube_publish.publish_ids(
            analysis_ids, {}, cfg)
        lines += yt_lines
        published += yt_published
        if analysis_remaining:
            for rid in analysis_remaining:
                found = store.load_draft(rid)
                title = found[1]["arabic"]["post_title"][:50] if found else rid
                lines.append(f"- ⏳ {title} — ينتظر تشغيلة لاحقة")
            lines.append("أعد وضع وسم `approved` لمتابعة الباقي")

    report(lines, published, len(approved_ids), issue_number, close=not analysis_remaining)
    if returned_lines and not published and not analysis_remaining:
        # report يغلق عند النشر وحده؛ قضية كلها عودة/رفض لا نشر فيها تُغلق هنا
        review.close_issue(issue_number)
    if analysis_remaining:
        # باقٍ من دفعة التحليل لم يُحاوَل بعد (نفس مبدأ cmd_revival، Issue
        # #961): الـIssue يبقى مفتوحًا وينتظر وسمًا جديدًا يعالج الباقي وحده.
        review.remove_label(issue_number, "approved")
    return 0


def cmd_revival(issue_number: int, body: str, cfg) -> int:
    """يعالج اعتماد Issue إحياء الفشل (Issue #959، وسم ``failed-review``،
    نصّه من ``review.build_revival_body``). المسار المستدعي (``main``) يحرس
    هذا فيشغّله في مسار normal (``--skip-urgent``) وحده — دفعة إحياء قد
    تضم مسودات تحليل، ونشرها (``youtube_publish.publish_ids``) بتباعده
    الخاص لا يحتمل سقف urgent الزمني (٢٠ دقيقة)، بنفس منطق تأجيل التحليل
    في المسار المعتاد (Issue #745).

    الحارس ``status == "failed" and revival_issue == issue_number`` (بعد
    استبعاد ``revival_declined`` سابقًا — إعادة تشغيل لهذا الـIssue بعينه لا
    تُعيد معالجة مسودة قُرِّر مصيرها فعلًا) يقصر المعالجة على مسودات هذا
    الـIssue وحده فيمنع الأثر المزدوج لو تكرر حدث الوسم (نفس الحارس في
    ``cmd_final_review``). معرّف بلا مسودة (حذفتها ``retention.py``) أو
    بمسودة لا تطابق الحارس يُتخطّى بسطر في التعليق، لا انهيارًا.

    مسودات تحليل معلَّمة قد تتجاوز سقف تشغيلة واحدة
    (``youtube.publish.max_per_run``، Issue #961): ``youtube_publish.publish_ids``
    يقتصر داخليًا على أول ``max_per_run`` معرّفًا ويعيد الباقي في ``remaining``
    بلا لمسها. مسودة خارج تلك الدفعة يجب ألا يُمسّ منها ``error``/``failed_stage``/
    ``revival_issue`` — تبقى تمامًا كما كانت (قابلة للعرض في تشغيلة إحياء لاحقة
    لنفس الـIssue) بدل أن تموت بصمت بلا وسم يعيدها. طالما بقي شيء من دفعة
    التحليل، الـIssue لا يُغلق ويُزال وسمه ليعيد المراجع وسمه لاحقًا فيعالج
    الباقي وحده (الحارس أعلاه يقصر كل تشغيلة تالية على ما لم يُحاوَل بعد)."""
    all_ids = review.all_revival_ids(body)
    approved_ids = set(review.parse_revival_ids(body))

    lines: list[str] = []
    matched: list[tuple] = []
    for draft_id in all_ids:
        found = store.load_draft(draft_id)
        if not found:
            lines.append(f"- ⏭️ `{draft_id}` — المسودة محذوفة (انتهت نافذة الاحتفاظ)")
            continue
        path, draft = found
        if (draft.get("status") != "failed"
                or draft.get("revival_issue") != issue_number
                or draft.get("revival_declined")):
            lines.append(f"- ⏭️ `{draft_id}` — غير مطابق (رُوجعت بالفعل)")
            continue
        if draft_id in approved_ids:
            matched.append((path, draft))
        else:
            store.update_draft(path, revival_declined=True)
            lines.append(f"- 🚫 {draft['arabic']['post_title'][:50]} — لم يُعلَّم، مات نهائيًا")

    analysis_remaining: list[str] = []
    if matched:
        analysis_rows = [(p, d) for p, d in matched if store.origin_of(d) == "analysis"]
        news_rows = [(p, d) for p, d in matched if store.origin_of(d) != "analysis"]

        if news_rows:
            # نفس دالة الفواصل ومفاتيح الإعداد اللتين يستعملهما مسار الاعتماد
            # العادي (cmd_burst) — بلا نشر فوري هنا: تبدأ بعد آخر منشور فعلي
            # وآخر موعد محجوز معًا (Issue #1010) حتى لا تتزاحم مع الطابور
            # القائم ولا مع دفعة أخرى نُشرت للتو من مسار مستقل تمامًا.
            fcfg = cfg.get("facebook", {}) or {}
            gap_min = float(fcfg.get("gap_min_minutes", 30))
            gap_max = float(fcfg.get("gap_max_minutes", 60))
            tzname = fcfg.get("timezone", "UTC")
            now = datetime.now(timezone.utc)
            last_pub = store.last_publish_at()
            booked = booked_times()
            start = now
            if last_pub is not None:
                start = max(start, last_pub + timedelta(minutes=gap_min))
            if booked:
                start = max(start, max(booked) + timedelta(minutes=gap_min))
            slots = spaced_slots(len(news_rows), gap_min, gap_max, now=start)
            for (path, draft), when in zip(news_rows, slots):
                store.update_draft(
                    path, status="queued", publish_at=when.isoformat(),
                    remove=["error", "failed_stage", "revival_issue"],
                )
                lines.append(f"- 🕐 {draft['arabic']['post_title'][:50]} → "
                             f"**{describe(when, tzname)}**")

        if analysis_rows:
            # نفس توجيه المعتمَد العادي لمسار التحليل (publish.main أدناه) —
            # لا منطق نشر جديد هنا: youtube_publish.publish_ids تنشر فورًا
            # (بسقفها وتباعدها الخاصّين)، لا queued/publish_at. الحقول الثلاثة
            # تُمسح فقط لمعرّفات الدفعة الفعلية (نفس تقطيع max_per_run الذي
            # تطبّقه publish_ids داخليًا — Issue #961) — مسودة تتجاوز سقف هذه
            # التشغيلة لا يُمسّ منها شيء، فتبقى قابلة للعرض إحياءً لاحقًا.
            from . import youtube_publish
            analysis_ids = [d["id"] for _, d in analysis_rows]
            max_per_run = int(cfg.path("youtube.publish.max_per_run", 3))
            batch_ids = set(analysis_ids[:max_per_run])
            for path, draft in analysis_rows:
                if draft["id"] in batch_ids:
                    store.update_draft(path, remove=["error", "failed_stage", "revival_issue"])
            yt_lines, _, _, analysis_remaining = youtube_publish.publish_ids(
                analysis_ids, {}, cfg)
            lines += yt_lines
            if analysis_remaining:
                by_id = {d["id"]: d for _, d in analysis_rows}
                for rid in analysis_remaining:
                    title = by_id[rid]["arabic"]["post_title"][:50]
                    lines.append(f"- ⏳ {title} — ينتظر تشغيلة لاحقة")
                lines.append("أعد وضع وسم `approved` لمتابعة الباقي")

    text = "### ♻️ نتيجة إحياء المنشورات الفاشلة\n" + "\n".join(lines)
    review.comment(issue_number, text)
    if analysis_remaining:
        # باقٍ من دفعة التحليل لم يُحاوَل بعد (Issue #961): الـIssue يبقى
        # مفتوحًا وينتظر وسمًا جديدًا يعالج الباقي وحده — إغلاقه هنا كان
        # يفقد المراجع أي أثر لبقية الدفعة (لا وسم approved قائم يعيد
        # تشغيلها، ولا Issue مفتوح يذكّر بها).
        review.remove_label(issue_number, "approved")
    else:
        review.close_issue(issue_number)
    return 0


def _returned_analysis_draft(topic_id: str) -> tuple[Path, dict] | None:
    """مسودة تحليل status="returned" بهذا topic_id (Issue #1187) أو None. تمسح
    كل ملفات drafts/ لأن المعرّف مشتقّ من تاريخ الاختيار الأول لا من تاريخ
    الموضوع الحالي، فلا سبيل لحسابه من الموضوع."""
    for path in sorted(store.DRAFTS_DIR.glob("*/*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        # مسودة الريل المُعادة (Issue #1336) تُعاد استعمالها في فرعها هي، فلا تُعدّ مقالًا
        if (data.get("status") == "returned" and data.get("topic_id") == topic_id
                and store.origin_of(data) == "analysis" and data.get("format") != "reel"):
            return path, data
    return None


def _all_topic_drafts(topic_id: str, fmt: str | None = None) -> list[tuple[Path, dict]]:
    """كل مسودات التحليل لموضوع بأي حالة (Issue #1532، W3)، وبصيغة واحدة إن حُدِّدت. تمسح drafts/
    لأن المعرّف مشتقّ من تاريخ الاختيار الأول لا من تاريخ الموضوع الحالي."""
    out = []
    for path in sorted(store.DRAFTS_DIR.glob("*/*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if data.get("topic_id") == topic_id and store.origin_of(data) == "analysis" \
                and (fmt is None or (data.get("format") or "article") == fmt):
            out.append((path, data))
    return out


def _topic_drafts(topic_id: str) -> list[tuple[Path, dict]]:
    """مسودات التحليل الحيّة لموضوع (Issue #1336): مقال و/أو ريل. المرفوضة والمُستبدَلة
    (superseded، Issue #1532) خارجها: الأولى ماتت والثانية حلّت محلها مسودة أحدث."""
    return [(p, d) for p, d in _all_topic_drafts(topic_id)
            if d.get("status") not in ("rejected", "superseded")]


def _redo_n(topic_id: str, fmt: str) -> int:
    """رقم إعادة الطلب (Issue #1532، W3) لصيغة موضوع: 0 إن لم تُكتب هذه الصيغة من قبل (كتابة
    أولى بمعرّفها المعتاد)، وإلا أعلى redo_n سابق + 1 فيبدأ r1. تُحسب من المسودات على القرص
    بأي حالة، والمُستبدَلة باقية فيها فلا يتكرر رقم."""
    rows = _all_topic_drafts(topic_id, fmt)
    if not rows:
        return 0
    return max(int(d.get("redo_n") or 0) for _, d in rows) + 1


def _supersede_old(new: dict, selection_issue: int, cfg) -> None:
    """بعد كتابة مسودة أُعيد طلبها (Issue #1532، W3): كل مسودة قديمة للموضوع والصيغة نفسيهما
    تصير status="superseded" مع superseded_by وsuperseded_at ولا تُحذف، وقضية مرحلتها المفتوحة
    تُعلَّق بـ♻️ وتُغلق. المنشورة تبقى published، وتحمل الجديدة تحذير «نُشر من قبل» برابطها. المرفوضة
    تُترك. قضية تضم مسودة أخرى ما زالت معلَّقة (الشقيق في قضية الموضوع الواحدة) تُعلَّق ولا تُغلق كي
    لا يضيع شقيقها."""
    texts = cfg.path("youtube.redo.texts", {}) or {}
    published_url = None
    issues: list[int] = []
    for path, old in _all_topic_drafts(new["topic_id"], new.get("format") or "article"):
        if old["id"] == new["id"] or old.get("status") in ("rejected", "superseded"):
            continue
        if old.get("status") == "published":
            fb = old.get("facebook") or {}
            published_url = fb.get("url") or (f"https://www.facebook.com/{fb['post_id']}" if fb.get("post_id")
                                              else published_url) or "(الرابط غير محفوظ)"
            continue
        store.update_draft(path, status="superseded", superseded_by=new["id"],
                           superseded_at=datetime.now(timezone.utc).isoformat())
        for key in ("review_issue", "reel_review_issue"):
            if old.get(key) and old[key] not in issues:
                issues.append(old[key])
    for number in issues:
        try:
            review.comment(number, texts.get("superseded_comment", "").format(selection=selection_issue))
            alive = [d for _, d in _all_topic_drafts(new["topic_id"])
                     if d.get("status") == "pending" and number in (d.get("review_issue"), d.get("reel_review_issue"))
                     and d["id"] != new["id"]]
            if not alive:
                review.close_issue(number)
        except Exception as exc:  # noqa: BLE001 -- تعثّر إغلاق قضية قديمة لا يُفشل الكتابة الجديدة
            log.warning("تعذّر إغلاق القضية القديمة #%s: %s", number, exc)
    if published_url:
        _add_warning(new["id"], texts.get("published_before", "").format(url=published_url))


def _add_warning(draft_id: str, text: str) -> None:
    found = store.load_draft(draft_id)
    if found is not None and text not in (found[1].get("warnings") or []):
        store.update_draft(found[0], warnings=list(found[1].get("warnings") or []) + [text])


def _link_siblings(topic_id: str) -> None:
    """sibling_id متبادل بين مقال الموضوع وريله حين يوجدان معًا (Issue #1336)."""
    rows = _topic_drafts(topic_id)
    article = next((r for r in rows if r[1].get("format") != "reel"), None)
    reel = next((r for r in rows if r[1].get("format") == "reel"), None)
    if article and reel:
        if article[1].get("sibling_id") != reel[1]["id"]:
            store.update_draft(article[0], sibling_id=reel[1]["id"])
        if reel[1].get("sibling_id") != article[1]["id"]:
            store.update_draft(reel[0], sibling_id=article[1]["id"])


def _create_reel_draft(topic: dict, date_str: str, cfg, redo: bool = False) -> tuple[dict, bool]:
    """مسودة ريل للموضوع (Issue #1336، R1) -- (المسودة، أُنشئت الآن؟). موجودة من قبل ← لا
    تُنشأ ثانيةً (إعادة وسم approved)، إلا المُعادة returned فتعود pending بنفسها بلا شيء جديد."""
    from . import youtube_publish
    n = _redo_n(topic["id"], "reel") if redo else 0
    if n:
        # إعادة طلب (Issue #1532، W3): مسودة بمعرّف جديد دائمًا، لا تُتخطّى الموجودة
        draft = youtube_publish.build_reel_draft(topic, date_str, cfg, redo_n=n)
        store.save_draft(draft)
        return draft, True
    draft = youtube_publish.build_reel_draft(topic, date_str, cfg)
    found = store.load_draft(draft["id"])
    if found is not None:
        if found[1].get("script_status") == "failed" and found[1].get("status") in ("pending", "rejected"):
            # إعادة المحاولة بعد فشل السيناريو (Issue #1338، R2): تعود pending وتُكتب من جديد
            data = store.update_draft(found[0], status="pending", topic_date=date_str,
                                      remove=["script_error", "review_issue"])
            return data, True
        if found[1].get("status") == "returned":
            store.update_draft(found[0], status="pending", topic_date=date_str,
                               remove=["returned_from_stage", "returned_at", "review_issue"])
            return found[1], True
        return found[1], False
    store.save_draft(draft)
    return draft, True


def _report_reel_script(draft: dict, issue_number: int | None, cfg) -> None:
    """تعليق على القضية عند فشل سيناريو الريل بسببه (Issue #1338، R2)؛ الفشل قابل للإحياء بإعادة «➕ أضف ريلًا»."""
    if draft.get("script_status") != "failed" or not issue_number:
        return
    texts = cfg.path("reel.texts", {}) or {}
    review.comment(issue_number, "### 🎬 سيناريو الريل\n" + texts.get("script_failed_comment", "").format(
        title=draft.get("title", "")[:50], reason=draft.get("script_error", "")))


def _write_reel_script(draft: dict, topic_date: str, cfg, client=None, issue_number: int | None = None):
    """يكتب سيناريو مسودة ريل أُنشئت للتوّ في التشغيلة نفسها (Issue #1338، R2) ويحفظه. النقاط تُحمَّل كما عند كتابة
    المقال (prepare_window_points من تاريخ الموضوع). مفتاح الريل مطفأ أو سيناريو جاهز أصلًا (مسودة مُعادة) ← لا شيء.
    يعيد نتيجة reel_script.write_for_draft أو None."""
    if not cfg.path("reel.enabled", False):
        return None
    if draft.get("script_status") == "ready" and draft.get("script"):
        return None
    from . import reel_script, youtube_cluster
    tid = draft.get("topic_id", "")
    topic = next((t for t in youtube_cluster._load_topics_raw(topic_date).get("topics", [])
                  if t.get("id") == tid), None)
    member: list[dict] = []
    if topic is not None:
        points, _ = youtube_cluster.prepare_window_points(topic_date, cfg)
        member = [points[pid] for pid in topic.get("point_ids", []) if 0 <= pid < len(points)]
    topic = topic or {"id": tid, "title": draft.get("title", ""), "event": draft.get("event", "")}
    rows = [d for _, d in _topic_drafts(tid)]
    unresolved = [u for d in rows for u in (d.get("name_unresolved") or [])]
    article_text = next((d.get("caption", "") for d in rows if d.get("format") != "reel"), "")
    result = reel_script.write_for_draft(draft, topic, member, article_text, unresolved, cfg, client)
    found = store.load_draft(draft["id"])
    if found is not None:
        keys = reel_script.SCRIPT_KEYS
        store.update_draft(found[0], remove=[k for k in keys if k not in draft],
                           **{k: draft[k] for k in keys if k in draft})
    _report_reel_script(draft, issue_number, cfg)
    return result


def _implicitly_rejected_here(d: dict, issue_number: int) -> bool:
    """ريل مرفوض ضمنًا («لم يُعتمد») في هذه القضية نفسها. المسودات المرفوضة قبل قضية 1890 بلا implicit_reject_issue: تُقبل
    إن كانت قضيتها هذه."""
    if d.get("status") != "rejected" or d.get("format") != "reel":
        return False
    here = d.get("implicit_reject_issue")
    if here is not None:
        return int(here) == int(issue_number)
    return int(d.get("stage2_issue") or d.get("review_issue") or 0) == int(issue_number)


def approve_reel_scripts(issue_number: int, reel_ids: list[str], body: str, cfg, actions: dict | None = None) -> list[str]:
    """go3 للريل في قضية المرحلة 2 (Issue #1338، R2): يُطبَّق ما عدّله المراجع في كتلة النص على المشاهد بالرقم، ثم
    status="approved_script" وrender_status="queued" بلا نشر ولا بطاقة (التركيب في R3). سيناريو غير جاهز أو ملاحظة
    محرر high غير مطبَّقة ← لا يُنفَّذ ويبقى pending في المرحلة 2. يعيد معرّفات ما لم يُنفَّذ."""
    from datetime import datetime, timezone

    from . import editor as editor_mod
    from . import reel_script
    texts = cfg.path("reel.texts", {}) or {}
    blocks = reel_script.parse_edit_blocks(body)
    ok_ids = stages.parse_editor_ok(body)
    choice = review.parse_headline_choice(body)
    hook_picks = reel_script.parse_hook_picks(body)
    from . import reel_cartoon, reel_quote
    quote_ok = reel_quote.parse_ok(body)
    cartoon_ok = reel_cartoon.parse_ok(body)
    lines: list[str] = []
    blocked: list[str] = []
    for did in reel_ids:
        found = store.load_draft(did)
        # قضية 1890: ريل رُفض ضمنًا في هذه القضية نفسها (وُسمت approved قبل أن يُحفظ التعليم) ثم عُلِّم وأُعيد الوسم ← يعود معلَّقًا
        # ويُعتمد؛ كان يُتخطّى صامتًا وتُغلق القضية بلا تركيب. ريل رُفض في قضية أخرى أو بأمر /reject لا يعود
        if found and _implicitly_rejected_here(found[1], issue_number):
            found = (found[0], store.update_draft(found[0], status="pending", remove=["implicit_reject_issue"]))
        if not found or found[1].get("status") != "pending":
            continue           # إعادة تشغيل المسارين لحدث واحد بلا أثر ثانٍ
        path, d = found
        title = d.get("title", did)[:50]
        if d.get("script_status") != "ready" or not d.get("script"):
            lines.append(texts.get("script_blocked", "").format(
                title=title, reason=d.get("script_error") or "لا سيناريو جاهز"))
            blocked.append(did)
            continue
        from . import reel_window
        error = reel_window.draft_error(d)
        if error:
            lines.append("⚠️ " + error)
            blocked.append(did)
            continue
        # لا تنقل موافقة قديمة إلى نص جديد. يظل التركيب مشروطًا بمراجعة مستقلة.
        if (d.get("editorial_date") and d.get("meta_topic_id") and not d.get("decision_pass")
                and ((d.get("event_review") or {}).get("note")
                     or any("لم تتأكد مطابقة صوت" in w for w in d.get("warnings") or []))):
            from . import reel_recovery
            blocked.append(did)
            lines.append(reel_recovery.request(path, d, issue_number, cfg))
            continue
        # ملاحظة على عنوان بديل لم يُختر لا تمنع (Issue #1541)؛ غير المعلَّم = الأول
        script, warnings = d["script"], []
        if did in blocks:
            script, warnings = reel_script.apply_lines(d["script"], blocks[did], texts)
        checked = d
        if d.get("editorial_date"):
            from . import reel_council, reel_decision, reel_identity, reel_revision
            if d.get("review_issue") and d["review_issue"] != issue_number:
                blocked.append(did)
                lines.append("⚠️ لا تطابق القضية مراجعة هذه المسودة.")
                continue
            if d.get("repair_request") or reel_decision.needs_domain_review(d) or (d.get("meta_topic_id") and d.get("decision_pass")
                    and not d.get("revision_checked") and reel_revision.flags(d)):
                blocked.append(did)
                if reel_script.editable_lines(script) != reel_script.editable_lines(d["script"]):
                    lines.append("⚠️ بقي تعديلك في القضية. لن تستبدله إعادة التحرير الآلية أو يبدأ التركيب.")
                else:
                    from . import reel_recovery
                    lines.append(reel_recovery.request(path, d, issue_number, cfg))
                continue
            if (d.get("meta_topic_id") and d.get("decision_pass") and not d["script"].get("hook_quote")
                    and reel_council.story_repairs(d["script"])
                    and reel_council.story_repairs(script)):
                from . import reel_recovery
                blocked.append(did)
                lines.append(reel_recovery.request(path, d, issue_number, cfg))
                continue
            if issues := list(reel_identity.concerns(dict(d, script=script))):
                lines.append("⚠️ " + "، ".join(issues))
                blocked.append(did)
                continue
            # أعد فحص السطور المعدلة مع إبقاء كل اعتراضات المحرر المستقلة.
            report = d.get("editor_review") or {}
            notes = [n for n in report.get("notes") or [] if not n.get("story_check")]
            notes.extend(dict(severity="high", note=msg) for msg in reel_council.story_problems(script))
            checked = dict(d, script=script, editor_review=dict(report, notes=notes))
        reasons = editor_mod.blocking_reasons(checked, cfg, choice.get(did, 0))
        override = bool(reasons) and did in ok_ids      # Issue #1478 (R4c): القرار للمراجع مع go3 ومربع ✍️ معًا
        if reasons and not override:
            lines.append("- " + cfg.path("editor.texts.gate_comment").format(title=title, reason="؛ ".join(reasons))
                         + "\n  " + texts.get("editor_override_howto", ""))
            blocked.append(did)
            # قضية فُتحت قبل R4c لا تحوي المربع: يُدرج في جسمها كي يجد المراجع طريق التجاوز
            new_body = stages.ensure_editor_ok_box(body, did, texts.get("editor_ok", ""))
            if new_body != body:
                body = new_body
                try:
                    review.update_issue_body(issue_number, body)
                except Exception as exc:
                    log.warning("تعذّر إدراج مربع التجاوز في القضية #%s: %s", issue_number, exc)
            continue
        extra = {"editor_override": {"at": datetime.now(timezone.utc).isoformat(), "reasons": reasons}} if override else {}
        # اقتباس المفكر لا يدخل إلا بمربعه (قرار صاحب المشروع 23/11)؛ يُدرج بعد تطبيق السطور المعدَّلة لأن أرقامها [n] أرقام مشاهد قبله
        quote = d.get("reel_quote")
        if did in quote_ok and isinstance(quote, dict) and quote.get("status") == "ready":
            script, plan = reel_quote.approve(script, d.get("broll_plan"), quote, cfg)
            extra.update(reel_quote=dict(quote, approved=True))
            if plan is not None:
                extra["broll_plan"] = plan
            lines.append(cfg.path("reel.quote.texts.added", "").format(speaker=quote.get("speaker_ar", "")))
        # كاريكاتير الهوك (23/11) لا يدخل الريل إلا بمربعه، كالاقتباس؛ بلا تعليم تبقى الخلفية لقطة الحدث كما كانت
        if d.get("revision_checked"):
            from . import reel_decision
            if issues := reel_decision.problems(dict(checked, script=script), cfg, final=True):
                blocked.append(did)
                lines.append("⚠️ " + "، ".join(issues))
                continue
        cartoon = d.get("hook_cartoon")
        if (did in cartoon_ok and d.get("editorial_date") and isinstance(cartoon, dict)
                and cartoon.get("status") == "ready"
                and not reel_cartoon.source_matches(cartoon, script)):
            lines.append("⚠️ استُبعد الرسم لعدم التحقق من أدوار الأطراف مع الهوك الحالي. ستُستخدم لقطة الحدث.")
        elif did in cartoon_ok and isinstance(cartoon, dict) and cartoon.get("status") == "ready":
            extra["hook_cartoon"] = dict(cartoon, approved=True)
            lines.append(str((cfg.path("reel.cartoon.texts") or {}).get("added", "🎨 يُستعمل الكاريكاتير خلفيةً للهوك")))
        # لقطة هوك اختارها صاحب المشروع (قضية السيناريو لمواضيع العناوين): المرشّح المختار يتقدّم ويُعلَّم picked فيغلب في الهوك إن
        # صلح، والبقية تبقى بعده. ريل 1850: كان يبقى وحده، وكان نشرة أستوديو بلا ثانية ميدانية، فلا لقطة للهوك ولا شريط
        # خلفية ولا ختام والمرشّحون الثلاثة الآخرون لم يُفحصوا. بلا مربع معلَّم الاختيار للفحص البصري كما كان
        cands = d.get("hook_candidates") or []
        k = hook_picks.get(did)
        if d.get("hook_pick") and k is not None and 0 <= k < len(cands):
            rest = [{x: v for x, v in c.items() if x != "picked"} for i, c in enumerate(cands) if i != k]
            extra.update(hook_candidates=[{**cands[k], "picked": True}, *rest], hook_picked=k)
        # «انشر فورًا» (Issue #1538، W4): نفس البوابات، ثم يُركَّب ويُنشر بلا قضية مراجعة الفيديو؛ العنوان من مربع المرحلة 2
        if d.get("editorial_date"):
            extra["publish_on_render"] = False
        elif (actions or {}).get(did) == "publish":
            extra.update(publish_on_render=True)
        extra["headline_selected"] = choice.get(did, 0)
        if d.get("editorial_date") and script.get("title") and len(d.get("headlines") or []) <= 1:
            extra.update(headlines=[script["title"]], headline_selected=0)
        store.update_draft(path, status="approved_script", render_status="queued", script=script,
                           approved_script_at=datetime.now(timezone.utc).isoformat(), **extra)
        lines.append(texts.get("script_approved", "").format(title=title))
        if override:
            lines.append(texts.get("editor_override_line", "").format(title=title, reason="؛ ".join(reasons)))
        lines += [texts.get("script_edit_warn", "").format(title=title, detail=w) for w in warnings]
    if lines:
        review.comment(issue_number, "### 🎬 سيناريو الريل\n" + "\n".join(lines))
    return blocked


# اسم ثابت لا tunable (Issue #1635، W5): العقد بين publish.main وخطوة الـworkflow اللاحقة
RENDER_DISPATCH_ENV = "TRENDNEWS_RENDER_DISPATCH_FILE"


def _dispatch_render_and_comment(issue_number: int, started: list[str], now: list[str], cfg,
                                 skip: bool = False) -> bool:
    """الإطلاق والتعليق في موضع واحد يشترك فيه المسار القديم والأمر --dispatch-render (Issue #1635، W5) فلا يتكرر نص.
    skip يعلّق الفشل بلا إطلاق (الإيداع لم يصل إلى main فالتركيب سيسحب مسودات قديمة)."""
    texts = cfg.path("reel.texts", {}) or {}
    wf = cfg.path("reel.render.workflow_file", "reel-render.yml")
    ref = os.environ.get("GITHUB_REF_NAME", "main")
    try:
        if skip:
            raise RuntimeError("الإيداع لم يصل إلى main")
        review.dispatch_workflow(wf, ref)
    except Exception as exc:
        log.warning("تعذّر إطلاق %s تلقائيًا: %s", wf, exc)
        review.comment(issue_number, texts.get("render_start_failed", ""))
        return False
    lines = []
    if len(now) < len(started):
        lines.append(texts.get("render_started", ""))
    if now:
        lines.append(texts.get("render_started_now", ""))
    review.comment(issue_number, "\n".join(lines))
    return True


def dispatch_qa(issue_number: int, cfg, skip: bool = False) -> bool:
    """إطلاق تشغيلة التركيب لاستخراج أسئلة مواضيع العناوين (meta_qa)، وتعليق النتيجة على قضية الترشيح."""
    texts = cfg.path("youtube.meta_topics.qa.texts", {}) or {}
    wf = cfg.path("reel.render.workflow_file", "reel-render.yml")
    try:
        if skip:
            raise RuntimeError("الإيداع لم يصل إلى main")
        review.dispatch_workflow(wf, os.environ.get("GITHUB_REF_NAME", "main"))
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر إطلاق %s للأسئلة: %s", wf, exc)
        review.comment(issue_number, texts.get("start_failed", ""))
        from . import notify
        notify.say("qa_start_failed", cfg, issue_number)
        return False
    # لا تعليق «بدأ» (16/11): يرسل بريدًا لكل مشترك في قضية الترشيح ولا شيء يُفعل به؛ قضية «اختيار الأسئلة» تصل إشعارًا حين تجهز
    return True


def start_reel_render(issue_number: int, started: list[str], cfg) -> bool:
    """يطلق تركيب الريل تلقائيًا مرة واحدة بعد اعتماد ريل أو أكثر (Issue #1538، W4): --pending يركّب كل المنتظر فلا
    حاجة لنداء لكل ريل. العطل لا يوقف المعالجة: تحذير وسطر «شغّل يدويًا» والريل يبقى queued كما كان.
    W5 (Issue #1635): بوجود RENDER_DISPATCH_ENV لا إطلاق هنا — الإطلاق داخل العملية التي تكتب المسودات يسبق إيداعها
    فيسحب التركيب main بلا الريل المعتمَد (حادثة #1633)؛ يُكتب ملف يقرؤه `--dispatch-render` بعد الإيداع."""
    now = [i for i in started if (store.load_draft(i) or (None, {}))[1].get("publish_on_render")]
    path = os.environ.get(RENDER_DISPATCH_ENV)
    if not path:
        return _dispatch_render_and_comment(issue_number, started, now, cfg)
    data = _read_dispatch_file(path)
    # دمج لا استبدال: تشغيلتان في الخطوة نفسها تكتبان الملف نفسه، والتعليق للقضية الأخيرة
    merged = {"issue": issue_number,
              "started": list(dict.fromkeys([*data.get("started", []), *started])),
              "now": list(dict.fromkeys([*data.get("now", []), *now]))}
    Path(path).write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    return True


def resume_proxy_waits(issue_number: int, body: str, cfg) -> list[str]:
    """إعادة وسم approved على قضية ريل ينتظر رصيد البروكسي (render_status="waiting_proxy"، قرار صاحب المشروع 6/11) تعيده إلى
    طابور التركيب وتطلق التركيب مرة. لا إعادة تلقائية في أي موضع آخر: صاحب المشروع وحده يعرف متى تجدّد الرصيد. يعيد ما أُعيد."""
    resumed = []
    for did in review.all_draft_ids(body):
        found = store.load_draft(did)
        if not found:
            continue
        path, d = found
        if d.get("format") != "reel" or d.get("render_status") != "waiting_proxy":
            continue
        store.update_draft(path, remove=["render_error"], render_status="queued", render_attempts=0)
        resumed.append(did)
    if resumed:
        review.comment(issue_number, cfg.path("reel.render.texts.proxy_resumed", ""))
        start_reel_render(issue_number, resumed, cfg)
        try:
            review.remove_label(issue_number, "approved")
        except Exception as exc:  # noqa: BLE001 -- بقاء الوسم لا يضر: الريل صار queued فلا يُعاد ثانية
            log.warning("تعذّر إزالة approved عن #%s: %s", issue_number, str(exc)[:150])
    return resumed


def _read_dispatch_file(path: str) -> dict:
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cmd_dispatch_render(cfg, skip_not_pushed: bool = False) -> int:
    """`--dispatch-render` (Issue #1635، W5): يطلق التركيب بعد إيداع المسودات من الملف الذي كتبته start_reel_render.
    يتحقق من القرص الآن فيبقى من started ما هو queued وحده؛ يخرج 0 دائمًا كي لا يُفشل التشغيلة."""
    path = os.environ.get(RENDER_DISPATCH_ENV)
    data = _read_dispatch_file(path) if path else {}
    issue = data.get("issue")
    meta_issue = data.get("meta_issue")
    if meta_issue:
        # أسئلة مواضيع العناوين تُستخرج في تشغيلة التركيب نفسها، فإطلاق واحد يكفي الريلات والمواضيع معًا
        dispatch_qa(int(meta_issue), cfg, skip=skip_not_pushed)
        if issue and data.get("started"):
            review.comment(int(issue), (cfg.path("reel.texts", {}) or {}).get("render_started", ""))
        return 0
    if not issue or not data.get("started"):
        return 0
    queued = [i for i in data["started"]
              if (store.load_draft(i) or (None, {}))[1].get("render_status") == "queued"]
    if not queued:
        return 0
    now = [i for i in queued if i in set(data.get("now", []))
           or (store.load_draft(i) or (None, {}))[1].get("publish_on_render")]
    _dispatch_render_and_comment(int(issue), queued, now, cfg, skip=skip_not_pushed)
    return 0


def _write_topic_article(topic: dict, points: list[dict], date_str: str, cfg, client, redo_n: int = 0):
    """كتابة مقال موضوع بآلة الكتابة القائمة وحفظه مسودةً pending (Issue #1336: مسارا
    الاختيار و«أضف مقالًا» يشتركان فيها). يعيد (المسودة أو None، سطر التخطي)؛ والحفظ هنا
    بعد تدقيق الأسماء والمحرر الأخير كما كان في cmd_youtube_selection."""
    from . import youtube_article, youtube_cluster, youtube_editor, youtube_publish
    r = youtube_article._write_one_topic(topic, points, cfg, client)
    if r["seen_keys"]:
        youtube_cluster.mark_points_seen(
            r["seen_keys"], date_str, cfg.path("youtube.seen_retention_days", 14))
    if r["item"] is None:
        return None, f"- ⏭️ {topic['title'][:50]} — {r['skip_reason']}"
    draft = youtube_publish.build_draft_from_text(
        topic, r["item"]["text"], r["item"]["video_ids"], date_str, cfg, redo_n=redo_n)
    member = [points[pid] for pid in topic["point_ids"] if 0 <= pid < len(points)]
    # تدقيق أسماء الأشخاص بدليل بحث (Issue #1252): مصدره اقتباسات النقاط بلغتها الأصلية
    names_audit.run(draft, youtube_article.point_source_texts(member), cfg)
    # المحرر الأخير (Issue #1326): مراجعة المنشور كاملًا بنموذج قوي قبل الحفظ، لا يُفشل الكتابة
    youtube_editor.run(draft, member, cfg, client)
    store.save_draft(draft)
    return draft, None


def cmd_add_formats(issue_number: int, body: str, cfg, client=None) -> int:
    """«➕ أضف ريلًا/مقالًا» في قضية المرحلة 2 للتحليل (Issue #1336، R1). ريل ← مسودة ريل
    كما عند الاختيار بلا أي مساس بالمقال؛ مقال ← يُكتب بآلة الكتابة القائمة (تدقيق الأسماء
    والمحرر الأخير كما هما) من موضوعه المحفوظ في ملف تاريخه. كلاهما يدخل قضية المرحلة 2
    التالية. صيغة موجودة أصلًا لا تُضاف ثانيةً (إعادة وسم approved). يعيد عدد ما أُضيف."""
    from . import youtube_cluster, youtube_publish
    texts = cfg.path("reel.texts", {}) or {}
    lines: list[str] = []
    added = 0
    for kind, topic_id in stages.parse_add_formats(body):
        rows = _topic_drafts(topic_id)
        if not rows and kind == "reel":
            # ريل فشل سيناريوه ورُفض ضمنًا عند الاعتماد نفسه (لم يُعلَّم) -- «أضف ريلًا» هو طريق إحيائه
            from .important import point_id
            dead = store.load_draft(point_id(f"{topic_id}:reel"))
            rows = [dead] if dead and dead[1].get("script_status") == "failed" else []
        if not rows:
            lines.append(texts.get("add_missing_topic", "").format(id=topic_id))
            continue
        base = rows[0][1]
        title = base.get("title", topic_id)
        # ريل فشل سيناريوه يُعدّ غائبًا فيُعاد كتابته (Issue #1338، R2)
        if kind in {d.get("format") or "article" for _, d in rows
                    if not (d.get("format") == "reel" and d.get("script_status") == "failed")}:
            lines.append(texts.get("add_exists", "").format(title=title[:50]))
            continue
        topic_date = base.get("topic_date") or base.get("run_date")
        if kind == "reel":
            topic_like = {"id": topic_id, "title": title, "layer": base.get("tier", 1),
                          "blocs": base.get("blocs") or [], "channels": base.get("channels") or [],
                          "agreement": base.get("agreement", ""), "event": base.get("event", "")}
            reel_draft, made = _create_reel_draft(topic_like, topic_date, cfg)
            if made:
                _write_reel_script(reel_draft, topic_date, cfg, client, issue_number)
                added += 1
                lines.append(texts.get("reel_created", "").format(title=title[:50]))
        else:
            topic = next((t for t in youtube_cluster._load_topics_raw(topic_date).get("topics", [])
                          if t.get("id") == topic_id), None)
            if topic is None:
                lines.append(texts.get("add_missing_topic", "").format(id=topic_id))
                continue
            points, _ = youtube_cluster.prepare_window_points(topic_date, cfg)
            draft, skip_line = _write_topic_article(topic, points, topic_date, cfg, client)
            if draft is None:
                lines.append(skip_line)
                continue
            added += 1
            lines.append(texts.get("article_added", "").format(title=draft["arabic"]["post_title"][:50]))
        _link_siblings(topic_id)
    if added:
        for item in youtube_publish.open_review(cfg)["issues"]:
            lines.append(f"📰 {item['title'].removeprefix('📰 مراجعة: ')} ← #{item['issue']['number']}")
    if lines:
        review.comment(issue_number, "### ➕ إضافة صيغة\n" + "\n".join(lines))
    return added


def _empty_selection_body(issue_number: int, body: str) -> None:
    """يفرّغ مربعات قضية الترشيح بعد التنفيذ قبل الإغلاق (Issue #1532، W3): قضية أُعيد فتحها تبدأ
    نظيفة فلا يُنفَّذ تعليم قديم ثانيةً. عطل التحديث لا يُفشل ما نُفِّذ فعلًا."""
    from . import youtube_cluster
    try:
        review.update_issue_body(issue_number, youtube_cluster.empty_selection_marks(body))
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر تفريغ مربعات قضية الترشيح #%s: %s", issue_number, exc)


def cmd_youtube_selection(issue_number: int, body: str, cfg, client=None) -> int:
    """اعتماد Issue اختيار مواضيع التحليل قبل الكتابة (وسم youtube-selection،
    Issue #1104): يحسم المعلَّم/غير المعلَّم أولًا (youtube_cluster.
    finalize_selection -- يسجّل «لم يُختر» في decisions.json ويُعلَّم نقاط
    غير المختار مستهلكة كي لا يُقترَح ثانيةً، دفعة واحدة بصرف النظر عن سقف
    الكتابة)، ثم يكتب دفعة هذه التشغيلة فقط (سقف youtube.article.max_per_run
    إن وُجد) عبر youtube_article._write_one_topic لكل موضوع معلَّم.

    **بلا ملف .md وسيط في مستودع البيانات الخاص عمدًا** (خلافًا لمسار
    youtube-articles.yml الأصلي): publish.yml -- الذي يملك ANTHROPIC_API_KEY
    ومهلة كافية لينفّذ هذه الكتابة عند الاعتماد (نصّ الـIssue) -- لا يفتح
    تسجيل الدخول إلى gilandeya/trendnews-data إطلاقًا، فالمسودة تُبنى مباشرة
    من النصّ في الذاكرة (youtube_publish.build_draft_from_text) ثم تُحفظ عبر
    store.save_draft كأي مسودة تحليل أخرى، وتدخل Issue مراجعة عادي
    (youtube-review) عبر youtube_publish.open_review() -- لا مسار نشر جديد،
    فقط بوابة كتابة قبل بوابة المراجعة القائمة.

    الباقي فوق سقف youtube.article.max_per_run يُعالَج بنفس آلية
    cmd_revival/cmd_final_review حرفيًا (Issue #961/#1008): الـIssue لا
    يُغلق، وسم approved يُزال عبر review.remove_label، وسطر ⏳ لكل موضوع باقٍ
    + سطر ختامي يطلب إعادة الوسم لمتابعة الباقي."""
    from . import youtube_article, youtube_cluster, youtube_editor, youtube_publish

    result = youtube_cluster.finalize_selection(
        issue_number, body, cfg,
        is_reusable=lambda t: _returned_analysis_draft(t["id"]) is not None)
    date_str = result["date_str"]
    to_write = result["to_write"]
    still_waiting = result["still_waiting"]
    reel_topics = result.get("reel_topics") or []
    texts = cfg.path("reel.texts", {}) or {}

    lines: list[str] = []
    if result["unselected_now"]:
        lines.append(f"- 🚫 {result['unselected_now']} موضوعًا لم يُختر — سُجّل ولن يُقترح ثانيةً")

    if date_str is None:
        review.comment(issue_number,
                       "⚠️ تعذّر تحديد تاريخ هذا الاختيار (لا علامة `<!-- selection-date:"
                       "... -->` في الجسم) — لم يُكتب شيء. وسم `approved` تُرك كما هو.")
        return 1

    # خيار الانتقال المعلَّم لكل موضوع (Issue #1190): go2 = الكتابة ثم قضية
    # المرحلة 2 (سلوك اليوم)، go3 = الكتابة ثم بناء البطاقة وقضية المرحلة 3،
    # publish = الكتابة ثم النشر بسقف youtube.publish.max_per_run وتباعده.
    # الكتابة نفسها وكل حرّاسها (المحظورات، الحارس النصي، بوابة الصورة، سقف
    # youtube.article.max_per_run) واحدة في الثلاث؛ ما يفترق هو ما بعدها.
    actions = result.get("actions") or {}
    titles = {t["id"]: t["title"] for t in to_write + still_waiting + reel_topics}
    conflict_rows = [
        f"- {titles[c['id']][:50]}: "
        + " + ".join(stages.action_label(a, 1, cfg) for a in c["marked"])
        + f" ← نُفِّذ: {stages.action_label(c['marked'][0], 1, cfg)}"
        for c in result.get("conflicts") or [] if c["id"] in titles]
    # مقال غير معلَّم وعُلِّم له خيار انتقال (Issue #1336): لا يُكتب مقال، ويُذكر هنا
    article_rows = [texts.get("article_unchecked_conflict", "").format(title=c["title"][:50])
                    for c in result.get("article_conflicts") or []]
    if conflict_rows or article_rows:
        header = ("⚠️ عُلِّم أكثر من خيار انتقال على بعض المواضيع — نُفِّذ الأحوط "
                  "(الأبكر ترتيبًا):\n" if conflict_rows else "⚠️ تعارض في اختيارات بعض المواضيع:\n")
        review.comment(issue_number, header + "\n".join(conflict_rows + article_rows))

    if not to_write and not reel_topics:
        text = "### 🗳️ نتيجة اعتماد اختيار مواضيع التحليل\n" + "\n".join(
            lines or ["- لا موضوع معلَّم للكتابة بعد."])
        review.comment(issue_number, text)
        _empty_selection_body(issue_number, body)
        if still_waiting:
            review.remove_label(issue_number, "approved")
        else:
            review.close_issue(issue_number)
        return 0

    review_ids: list[str] = []      # go2: قضية المرحلة 2
    go3_ids: list[str] = []
    publish_ids: list[str] = []

    def _route(topic: dict, draft_id: str) -> None:
        action = actions.get(topic["id"], "go2")
        {"go3": go3_ids, "publish": publish_ids}.get(action, review_ids).append(draft_id)

    points, _ = youtube_cluster.prepare_window_points(date_str, cfg)
    written = 0
    for topic in to_write:
        # موضوع أُعيد من المرحلة 2 أو 3 (Issue #1187): مسودته نفسها تُعاد بلا أي
        # نداء نموذج (لا Opus ولا عناوين) وتُفتح لها قضية مرحلة 2 جديدة؛ ولا
        # تُحتسب ضمن youtube.article.max_per_run (استثناها finalize_selection).
        # إعادة طلب من قضية أُعيد فتحها (Issue #1532، W3) تكتب من جديد دائمًا: لا تُعاد المسودة المُعادة
        redo_n = _redo_n(topic["id"], "article") if "article" in (topic.get("redo_formats") or []) else 0
        returned = None if redo_n else _returned_analysis_draft(topic["id"])
        if returned is not None:
            r_path, r_draft = returned
            remove = ["returned_from_stage", "returned_at", "review_issue"]
            extra: dict = {}
            if topic.get("manual_image"):
                # صورة وضعها المراجع في الترشيح (Issue #1190) تغلب البطاقة
                # القديمة: تُحذف لتُبنى من جديد حول الرابط
                extra["manual_image"] = topic["manual_image"]
                remove.append("image")
            store.update_draft(r_path, status="pending", topic_date=date_str,
                               remove=remove, **extra)
            _route(topic, r_draft["id"])
            written += 1
            log.info("أُعيد استعمال مسودة التحليل %s بلا كتابة جديدة", r_draft["id"])
            lines.append(f"- ♻️ {r_draft['arabic']['post_title'][:50]} — أُعيدت المسودة "
                         "نفسها بلا كتابة جديدة، بانتظار المراجعة")
            continue
        draft, skip_line = _write_topic_article(topic, points, date_str, cfg, client, redo_n=redo_n)
        if draft is None:
            lines.append(skip_line)
            continue
        if redo_n:
            _supersede_old(draft, issue_number, cfg)
        action = actions.get(topic["id"], "go2")
        gated, why = youtube_editor.gate_action(action, draft, 1, cfg)
        if gated != action:
            actions[topic["id"]] = gated
            review.comment(issue_number, cfg.path("editor.texts.gate_comment").format(
                title=draft["arabic"]["post_title"][:60], reason=why))
        _route(topic, draft["id"])
        written += 1
        lines.append(f"- ✅ {draft['arabic']['post_title'][:50]} — كُتب، بانتظار المراجعة")

    # يحسم حالة كل موضوع حُوول كتابته فعليًا في هذه الدفعة (نجح أو تخطّته
    # بوابة الصورة/الحارس أو فشل النداء) إلى attempted -- بلا هذا، إعادة وسم
    # approved لمتابعة still_waiting (فوق السقف) كانت ستُعيد اعتبار هذه
    # المواضيع نفسها ضمن to_write من جديد وتكتبها مرّتين (انظر توثيق
    # youtube_cluster.mark_topics_attempted).
    # مسودة ريل لكل موضوع عُلِّم ريله (Issue #1336، R1): لا كتابة ولا سقف، وتذهب دائمًا إلى
    # المرحلة 2؛ ثم ربط الشقيقين بعد أن صارت المسودتان موجودتين
    for topic in reel_topics:
        reel_draft, made = _create_reel_draft(topic, date_str, cfg, redo="reel" in (topic.get("redo_formats") or []))
        if made:
            _write_reel_script(reel_draft, date_str, cfg, client, issue_number)    # Issue #1338، R2
            if reel_draft.get("redo_n"):
                _supersede_old(reel_draft, issue_number, cfg)        # بعد السيناريو: كتابته تعيد حقل warnings
            review_ids.append(reel_draft["id"])
            lines.append(texts.get("reel_created", "").format(title=topic["title"][:50]))
    for tid in {t["id"] for t in to_write} | {t["id"] for t in reel_topics}:
        _link_siblings(tid)
    youtube_cluster.mark_topics_attempted(
        date_str, {t["id"] for t in to_write} | {t["id"] for t in result.get("reel_only") or []})

    # go3/publish أولًا ثم قضية المرحلة 2: open_review يلتقط كل مسودة تحليل
    # معلَّقة بلا قضية، فلو سبقهما لابتلع مسودات go3/publish معها. ما فاته
    # سقف النشر يبقى معلَّقًا فيصل قضية المرحلة 2 بدل أن يضيع بلا مسار.
    direct_ids = go3_ids + publish_ids
    if direct_ids:
        yt_lines, yt_published, yt_attempted, yt_remaining = youtube_publish.publish_ids(
            direct_ids, {}, cfg, body="", issue_number=issue_number,
            go3_ids=set(go3_ids))
        lines.append(f"### 🚀 نُشر {yt_published} من {yt_attempted}")
        lines += yt_lines
        for draft_id in yt_remaining:
            lines.append(f"- ⏳ `{draft_id}` — تجاوز سقف النشر لهذه التشغيلة، "
                         "أُرسل إلى قضية المرحلة 2 لتعتمده لاحقًا")
        review_ids += yt_remaining

    if review_ids:
        # سطر لكل قضية مرحلة 2 مفتوحة (Issue #1481، W1) بدل سطر واحد لقضية مجمَّعة
        for item in youtube_publish.open_review(cfg)["issues"]:
            lines.append(f"📰 {item['title'].removeprefix('📰 مراجعة: ')} ← #{item['issue']['number']}")

    if still_waiting:
        for t in still_waiting:
            lines.append(f"- ⏳ {t['title'][:50]} — ينتظر تشغيلة لاحقة")
        lines.append("أعد وضع وسم `approved` لمتابعة الباقي")

    text = "### 🗳️ نتيجة اعتماد اختيار مواضيع التحليل\n" + "\n".join(lines)
    review.comment(issue_number, text)
    _empty_selection_body(issue_number, body)

    if still_waiting:
        review.remove_label(issue_number, "approved")
    else:
        review.close_issue(issue_number)
    return 0


def cmd_queue(cfg) -> int:
    tzname = cfg.path("facebook.timezone", "UTC")
    rows = queued_drafts()
    if not rows:
        print("الطابور فارغ.")
        return 0
    print(f"\n{len(rows)} منشور في الطابور (بتوقيت {tzname}):\n")
    for _, d in rows:
        when = datetime.fromisoformat(d["publish_at"])
        mark = "⏰ مستحق" if is_due(when) else "      "
        print(f"  {mark} {describe(when, tzname)}  {d['arabic']['post_title'][:55]}")
    return 0


def _back_from_reel_review(path, draft: dict, title: str, action: str, review_number: int, texts: dict) -> list[str]:
    """go2: الريل يعود pending بسيناريوه الجاهز بلا render_status (فلا يلتقطه التركيب ولا النشر) وتُعاد فتح قضية
    مرحلته 2 نفسها؛ تعذّر ذلك ← pending بلا review_issue فتلتقطه open_review في قضية جديدة. go1: مسار W2a
    (return_to_selection) بعد جعله pending لأن حارسه status == "pending" (Issue #1536، W2b)."""
    if action == "go1":
        store.update_draft(path, status="pending", remove=["render_status"])
        return return_to_selection([draft["id"]], 3)
    # ريل قديم بلا stage2_issue: review_issue هو رقم المرحلة 2 عنده (الريل لا يمرّ بقضية بطاقة)
    stage2 = draft.get("stage2_issue") or draft.get("review_issue")
    changes = {}
    if draft.get("editorial_date"):
        from . import reel_quote
        changes = reel_quote.reset_for_revision(draft)
        cartoon = draft.get("hook_cartoon")
        if isinstance(cartoon, dict) and cartoon.get("approved"):
            changes["hook_cartoon"] = dict(cartoon, approved=False)
    store.update_draft(path, status="pending", remove=["render_status"], **changes)
    opened = None
    if stage2:
        opened = _reopen_stage2_or_none(stage2, draft, texts.get("back_comment", "").format(
            title=title, review=review_number))
    if opened:
        store.update_draft(path, review_issue=opened, stage2_issue=opened)
        return [texts.get("back_line", "").format(title=title, stage2=opened)]
    store.update_draft(path, remove=["review_issue"])
    return [texts.get("back_fallback_line", "").format(title=title)]


def cmd_reel_review(issue_number: int, body: str, cfg) -> int:
    """قضية المراجعة النهائية للريل (Issue #1469، R4a، وسم reel-review): «انشر» معلَّم ← status="approved_reel" وheadline_selected
    من المربع المعلَّم ثم نشر فوري عبر publish_reel_draft (R4b)؛ غير المعلَّم ← رفض كبقية البنود. status == "approved_script"
    (أو failed بـfailed_stage="facebook_reel" لإعادة المحاولة) يمنع إعادة المعالجة لو تكرر الحدث."""
    actions, _ = stages.read_actions(body, 3)
    choice = review.parse_headline_choice(body)
    texts = cfg.path("reel.review", {}) or {}
    lines: list[str] = []
    for did in review.all_draft_ids(body):
        found = store.load_draft(did)
        # failed بـfacebook_reel يُعاد نشره بإعادة وسم approved (Issue #1472، R4b)
        retry = bool(found) and found[1].get("status") == "failed" and found[1].get("failed_stage") == "facebook_reel"
        if not found or (found[1].get("status") != "approved_script" and not retry):
            continue
        path, d = found
        title = (d.get("script") or {}).get("title") or d.get("title", did)
        if actions.get(did) in ("go1", "go2") and not retry:
            # التراجع (Issue #1536، W2b): لا رفض ضمني ولا نشر، وقضية المراجعة تُغلق كبقية الحالات
            lines += _back_from_reel_review(path, d, title, actions[did], issue_number, texts)
        elif actions.get(did) == "publish":
            d = store.update_draft(path, status="approved_reel", headline_selected=choice.get(did, 0))
            lines.append(texts.get("approved", "").format(title=title))
            ok, info = publish_reel_draft(path, d, cfg)
            lines.append(texts.get("published" if ok else "publish_failed", "").format(title=title, url=info, reason=info))
            if ok and (path_line := reel_path_line(did, cfg)):
                lines.append(path_line)
        elif retry:
            continue
        else:
            store.update_draft(path, status="rejected")
            entries = feedback.load()
            feedback.record(entries, d, tag="لم يُعتمد", note="")
            feedback.save(entries)
            decisions.record_rejected_unchecked(d)
    if lines:
        review.comment(issue_number, "### 🎬 مراجعة الريل\n" + "\n".join(lines))
    review.close_issue(issue_number)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="جدولة ونشر المسودات المعتمدة")
    parser.add_argument("--issue", type=int, help="رقم Issue المراجعة")
    parser.add_argument("--ids", help="معرفات مفصولة بفواصل (نشر فوري)")
    parser.add_argument("--due", action="store_true", help="نشر ما حان وقته")
    parser.add_argument("--now", action="store_true", help="نشر فوري بلا جدولة")
    parser.add_argument("--queue", action="store_true", help="عرض الطابور")
    parser.add_argument("--urgent-only", action="store_true",
                        help="نشر العاجل فقط — للمسار السريع")
    parser.add_argument("--skip-urgent", action="store_true",
                        help="تخطّي العاجل — للمسار العادي")
    parser.add_argument("--verify", action="store_true", help="فحص التوكن")
    parser.add_argument("--diagnose", action="store_true",
                        help="فحص شامل لأسباب ضعف الوصول")
    parser.add_argument("--dispatch-render", action="store_true",
                        help="إطلاق تركيب الريل بعد الإيداع من ملف TRENDNEWS_RENDER_DISPATCH_FILE")
    parser.add_argument("--skip-not-pushed", action="store_true",
                        help="مع --dispatch-render: علّق الفشل بلا إطلاق (الإيداع لم يصل)")
    parser.add_argument("--config", default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s │ %(levelname)-7s │ %(message)s",
                        datefmt="%H:%M:%S")
    cfg = load_config(args.config)

    if args.dispatch_render:
        return cmd_dispatch_render(cfg, args.skip_not_pushed)

    if args.verify:
        info = facebook.verify_token(cfg.path("facebook.api_version", "v21.0"))
        log.info("✅ التوكن صالح — الصفحة: %s (%s متابع)",
                 info.get("name"), info.get("fan_count", "?"))
        return 0

    if args.diagnose:
        for line in facebook.diagnose(cfg.path("facebook.api_version", "v21.0")):
            print(line)
        return 0

    if args.queue:
        return cmd_queue(cfg)
    if args.due:
        return cmd_due(cfg)
    if args.ids:
        return cmd_now([i.strip() for i in args.ids.split(",") if i.strip()], cfg, None)

    if not args.issue:
        parser.error("حدّد --issue أو --ids أو --due أو --queue")
        return 2

    issue = fetch_issue(args.issue)
    body = issue.get("body") or ""

    # Issue #280: وسم approved على Issue اختيار (pending-selection) يعني
    # "اصغ وانشر المختار فقط" لا "انشر مسودات جاهزة" — مسار مختلف تمامًا
    # يعيد استعمال نفس محفّز الوسم بلا سير عمل إضافي (لا يتضاعف عدد الـ
    # Issues). لا حاجة لتمييز شبيه في cmd_now/cmd_burst/cmd_schedule نفسها،
    # فهي تُستدعى من collect_finalize.finalize بعد الصياغة كمسودات عادية.
    labels = {l.get("name") for l in issue.get("labels", [])}

    # Issue #858، الجزء الثاني (+ Issue #1000 لمسار التحليل): Issue المراجعة
    # النهائية (وسم final-review) يُفتح إما من داخل هذه الدالة نفسها أدناه
    # (لمن عُلِّم عليه 🎴 في مسار الأخبار) أو من youtube_publish.publish_ids
    # (لمن عُلِّم عليه 🎴 في مسار التحليل -- عبر التوجيه بالأصل أدناه، أو عبر
    # publish_approved المستقلة عن main تمامًا). يميَّز بوسمه وحده -- لا
    # بمحتوى جسمه (يستعمل نفس صيغة <!-- draft:id --> المشتركة مع Issue
    # المراجعة الأولية لكلا المسارين). اعتماده لا يعيد بناء البطاقة ولا
    # يختار عنوانًا ولا يطبّق تعديل نص -- المسار العادي أدناه يفعل كل ذلك،
    # فيجب ألا يصله هذا النوع من الـIssues إطلاقًا؛ cmd_final_review نفسها
    # عامة بلا أي فحص origin، فتنشر مسودة تحليل عبر publish_one كأي مسودة
    # أخرى بلا استثناء.
    # Issue #1469 (R4a): قضية مراجعة الريل تُقرأ قبل بقية الوسوم، في المسار العادي وحده (العاجل لا ينشر ريلًا)
    # ريل ينتظر رصيد البروكسي: إعادة الوسم تعني «تجدّد الرصيد» لا اعتمادًا جديدًا، فلا يمرّ بأي مسار آخر (قد يرفض ضمنيًا أو ينشر
    # ملف ريل قديمًا)؛ المسار العادي وحده كبقية الريل
    if not args.urgent_only and resume_proxy_waits(args.issue, body, cfg):
        return 0
    if "reel-review" in labels:
        if args.urgent_only:
            log.info("Issue #%s: reel-review — يُؤجَّل للمسار العادي", args.issue)
            return 0
        return cmd_reel_review(args.issue, body, cfg)

    if "final-review" in labels:
        return cmd_final_review(args.issue, body, cfg, urgent_only=args.urgent_only)

    # Issue #959: Issue إحياء الفشل (وسم failed-review، يُفتح من
    # open_review._open_revival_issue) -- يعمل في المسار العادي وحده، بنفس
    # منطق تأجيل التحليل أدناه (Issue #745): دفعة إحياء قد تضم مسودات
    # تحليل، ونشرها بتباعده الخاص لا يحتمل سقف urgent الزمني.
    if "failed-review" in labels:
        if args.urgent_only:
            log.info("Issue #%s: failed-review — يُؤجَّل للمسار العادي "
                     "(المسار السريع لا يعالج الإحياء)", args.issue)
            return 0
        return cmd_revival(args.issue, body, cfg)

    # Issue #1104: بوابة اختيار مواضيع التحليل قبل الكتابة (وسم
    # youtube-selection، يُفتح من youtube_cluster.open_selection). يعمل في
    # المسار normal وحده (--skip-urgent) -- نفس تحفّظ failed-review أعلاه:
    # دفعة كتابة (حتى نداء Opus واحد لكل موضوع معلَّم) لا تحتمل سقف urgent
    # الزمني (٢٠ دقيقة)، ونصّ الـIssue صريح: "يعمل في مسار normal فقط".
    if "youtube-selection" in labels:
        if args.urgent_only:
            log.info("Issue #%s: youtube-selection — يُؤجَّل للمسار العادي "
                     "(المسار السريع لا يعالج اختيار مواضيع التحليل)", args.issue)
            return 0
        return cmd_youtube_selection(args.issue, body, cfg)

    # ترشيح مواضيع اليوم من العناوين (الخطوة 3ب): فتح قضية لكل موضوع معلَّم، في المسار العادي وحده كي لا تُفتح مرتين
    # (publish.yml يشغّل المسارين لحدث وسم واحد)
    if "meta-selection" in labels:
        if args.urgent_only:
            return 0
        from . import meta_topics
        return meta_topics.finalize(args.issue, body, cfg)

    # قضية الموضوع (الخطوة 5): اعتمادها يكتب السيناريو من المعلَّم ويفتح قضية السيناريو؛ المسار العادي وحده (نداء Opus، ومرة واحدة)
    if "meta-topic" in labels:
        if args.urgent_only:
            return 0
        from . import meta_script
        return meta_script.finalize(args.issue, body, cfg)

    # Issue #1221 (مسار «هام»، المهمة 3): قضية ترشيح النقاط (وسم important-selection) تُقرأ
    # اختياراتها بالقارئ الموحَّد وتُكتب النقاط بحسب حكمها ثم تسلك مسار الأخبار نفسه من
    # المرحلة 1. لا يجوز أن تصل المسار العادي أدناه (فتُرفض كل نقطة ضمنًا). تنفيذها من المسار
    # السريع وحده لأن publish.yml يشغّل المسارين لحدث وسم واحد (انظر pending-selection أدناه)
    # فلا تُكتب النقطة ولا تُنشر مرتين.
    if "important-selection" in labels:
        if args.skip_urgent:
            log.info("Issue #%s: important-selection — تخطّي المسار العادي "
                     "(المسار السريع ينفّذ finalize وحده)", args.issue)
            return 0
        from . import important_finalize
        return important_finalize.run(args.issue, body, cfg)

    # Issue #296: الاثنان معًا يعني Issue خُلط أصله (لا أحد في الكود ينشئ
    # Issue بالوسمين معًا عمدًا) — التفويض القديم كان يفوز لـ
    # pending-selection بلا شرط ويتجاهل الاحتمال الآخر بصمت، فيصطدم أحيانًا
    # بجسم Issue بصيغة "مراجعة مسودات" (draft:) لا "اختيار مرشحين" (cand:)
    # فلا يُنتج شيئًا ويُزيل approved بصمت. الآن نرفض الحسم التلقائي.
    if "pending-selection" in labels and "pending-review" in labels:
        log.error("Issue #%s يحمل pending-selection وpending-review معًا "
                  "— لا تفويض تلقائي آمن", args.issue)
        review.comment(
            args.issue,
            "⚠️ هذا الـ Issue يحمل الوسمين `pending-selection` و`pending-review` "
            "معًا — تعارض لا يمكن حسمه تلقائيًا (لا يتضح أهو Issue اختيار "
            "مرشحين أم مراجعة مسودات جاهزة). لم يُنفَّذ أي شيء. أزل أحد "
            "الوسمين يدويًا بحسب صيغة جسم الـ Issue الفعلية "
            "(مربعات `<!-- cand:... -->` = اختيار مرشحين، "
            "`<!-- draft:... -->` = مراجعة مسودات) ثم أعد وسم `approved`.",
        )
        return 1
    if "pending-selection" in labels:
        # Issue #308: publish.yml يُشغّل مساري urgent وnormal لنفس حدث وسم
        # approved معًا (needs: لا يمنع التشغيل، فقط يرتّب التتابع)، وكلاهما
        # يصل هذا الفرع. finalize لا يفرّق عاجلًا من عادي داخليًا — تفويضة
        # واحدة تكفي وتغطي الاثنين معًا (تُشغِّل cmd_burst بلا تقسيم). دون
        # هذا الشرط كانت التشغيلتان تصوغان الخبر وتنشرانه مرتين مستقلتين.
        # المسار السريع (بلا --skip-urgent) هو من ينفّذها؛ المسار العادي
        # (--skip-urgent) يتخطّاها بصمت.
        if args.skip_urgent:
            log.info("Issue #%s: pending-selection — تخطّي المسار العادي "
                     "(المسار السريع ينفّذ finalize وحده)", args.issue)
            return 0
        from . import collect_finalize
        return collect_finalize.finalize(args.issue, body, cfg)

    # المرحلة 2 (Issue #1182): publish = ما كان ✔️ وحده، go3 = ما كان ✔️ + 🎴،
    # بلا تعليم = مرفوض. قضية مراجعة التحليل (youtube-review) لم يُغيَّر بانيها
    # فتُقرأ بالترجمة القديمة نفسها داخل read_actions بالنتيجة ذاتها.
    actions, conflicts = stages.read_actions(body, 2)
    ids = [i for i in review.all_draft_ids(body)
           if actions.get(i) in ("publish", "go3")]
    go3_ids = {i for i in ids if actions[i] == "go3"}
    # الريل (Issue #1338، R2): go3 له اعتماد السيناريو لا بطاقة ولا نشر، فيُفصل عن مسار البطاقات والنشر كله
    reel_ids: list[str] = []
    if cfg.path("reel.enabled", False):
        reel_ids = [i for i in ids if (store.load_draft(i) or (None, {}))[1].get("format") == "reel"]
        ids = [i for i in ids if i not in reel_ids]
        go3_ids = {i for i in go3_ids if i not in reel_ids}
    # المحرر الأخير (Issue #1326، عُمِّم في #1334): publish من المرحلة 2 لمسودة تحمل editor_review وفيها ما يمنعه
    # (أيًّا كان أصلها) ← go3 (بطاقة ومراجعة أخيرة بعين بشرية). التعليق من المسار العادي وحده فالمسارين يقرآن
    # الحدث نفسه.
    from . import editor as editor_mod
    hl_choice = review.parse_headline_choice(body)
    for did in [i for i in ids if actions[i] == "publish"]:
        found = store.load_draft(did)
        if not found or not found[1].get("editor_review"):
            continue
        gated, why = editor_mod.gate_action("publish", found[1], 2, cfg, hl_choice.get(did, 0))
        if gated == "go3":
            go3_ids.add(did)
            actions[did] = "go3"
            if not args.urgent_only:
                review.comment(args.issue, cfg.path("editor.texts.gate_comment").format(
                    title=found[1]["arabic"]["post_title"][:60], reason=why))
    go1_ids = [i for i in review.all_draft_ids(body) if actions.get(i) == "go1"]
    if not args.urgent_only:          # المسار السريع يقرأ بالمثل ولا يكرّر التنبيه
        report_conflicts(args.issue, conflicts, 2, cfg)
        # go1 (Issue #1184): العودة إلى الترشيح من المسار العادي وحده.
        returned_lines = return_to_selection(go1_ids, 2)
        if returned_lines:
            review.comment(args.issue, "### ↩️ عودة إلى الترشيح\n" + "\n".join(returned_lines))

    # تطبيق تعديل النص اليدوي (Issue #752) — مباشرة بعد parse_approved وقبل
    # فصل analysis_ids/news_ids عمدًا: مسار التحليل يستبدل سطر العنوان في
    # caption عبر youtube_publish._apply_headline لاحقًا، فيجب أن يعمل على
    # النص المحرَّر لا الأصلي. المقارنة بعد توحيد نهايات الأسطر وقصّ الفراغ
    # الذيلي — لا فرق حقيقي في المحتوى لا يستحق تسجيل تعديل.
    captions = review.parse_captions(body)
    for draft_id in ids:
        edited = captions.get(draft_id)
        if edited is None:
            continue
        found = store.load_draft(draft_id)
        if not found:
            continue
        cap_path, cap_draft = found
        stored_norm = (cap_draft.get("caption") or "").replace("\r\n", "\n").rstrip()
        edited_norm = edited.replace("\r\n", "\n").rstrip()
        if edited_norm != stored_norm:
            store.update_draft(cap_path, caption=edited, caption_edited=True)
            log.info("نص المنشور %s عُدِّل يدويًا في الـ Issue", draft_id)
            # التعلّم من تصحيحك (Issue #1252): اسم استبدله المراجع يُحفظ بأولوية على البحث
            for learned in names_audit.learn_from_edit(cap_draft, edited, load_config()):
                log.info("اسم تعلّمه البوت من تحريرك: %s ← %s", learned["from"], learned["to"])

    # اختيار العنوان (Issue #756) -- بعد تطبيق تعديل النص اليدوي مباشرة
    # (ترتيب ملزم: لو حرّر المراجع النص وعلّم عنوانًا معًا، يُطبَّق التحرير
    # أولًا فيستبدل العنوان المختار سطره الأول من النص المحرَّر لا الأصلي)،
    # ولمسودات الأخبار وحدها -- مسار التحليل له تطبيقه الخاص عبر
    # youtube_publish.ensure_title_card/_apply_headline (يقرأ نفس
    # parse_headline_choice، لكن بعد التوجيه بالأصل أدناه لا هنا).
    headline_choices = review.parse_headline_choice(body)
    for draft_id, chosen_idx in headline_choices.items():
        if draft_id not in ids:
            continue
        found = store.load_draft(draft_id)
        if not found:
            continue
        hl_path, hl_draft = found
        if store.origin_of(hl_draft) == "analysis":
            continue
        headlines = hl_draft.get("headlines") or []
        if not (0 <= chosen_idx < len(headlines)):
            continue
        headline = headlines[chosen_idx]
        cap_lines = (hl_draft.get("caption") or "").splitlines()
        if not cap_lines:
            continue
        cap_lines[0] = headline
        new_caption = "\n".join(cap_lines)
        new_arabic = {**(hl_draft.get("arabic") or {}), "post_title": headline}
        hl_draft = store.update_draft(hl_path, caption=new_caption, arabic=new_arabic,
                                       headline_selected=chosen_idx)
        log.info("عنوان المنشور %s استُبدل بالعنوان المختار (%d)", draft_id, chosen_idx)

    # بناء البطاقة (Issue #852، الجزء الأول): البطاقة لم تُبنَ عند الجمع
    # بعد الآن لأيّ مسار أخبار — تُبنى هنا فقط، بعد اختيار العنوان مباشرة
    # (الترتيب ملزم: العنوان الذي اختير للتوّ أعلاه هو ما يصل البطاقة، وإلا
    # حملت عنوانًا قديمًا). مسار التحليل مستثنى (له بناؤه الخاص عبر
    # ensure_title_card بعد التوجيه بالأصل أدناه). فشل البناء لا يُسقط
    # المسودة صامتًا: تبقى pending بلا لمس (card_build_failed تستبعدها من
    # news_ids أدناه فلا يحاول publish_one نشرها أصلًا)، ويُكتب تعليق على
    # الـIssue باسمها وسببها — منشور معتمَد يختفي بلا أثر أسوأ من منشور
    # يتأخر.
    card_build_failed: set[str] = set()
    card_failure_lines: list[str] = []
    for draft_id in ids:
        found = store.load_draft(draft_id)
        if not found:
            continue
        card_path, card_draft = found
        if store.origin_of(card_draft) == "analysis":
            continue
        headlines = card_draft.get("headlines") or []
        chosen_idx = headline_choices.get(draft_id, 0)
        chosen_headline = (headlines[chosen_idx]
                           if 0 <= chosen_idx < len(headlines) else None)
        # search_term (Issue #941): مسار article.py يحمل image_query_en
        # (كلمات إنجليزية لبحث صورة تعبيرية) على حقل علوي في المسودة --
        # غيابه (مسارات أخرى، أو فشل النداء) يعيد cards.ensure لاعتماد
        # source.title/العنوان العربي كما كانت الحال قبل هذه المهمة.
        if cards.ensure(card_path, card_draft, cfg, headline=chosen_headline,
                        search_term=card_draft.get("image_query_en")) is not None:
            continue
        card_build_failed.add(draft_id)
        title = (card_draft.get("arabic") or {}).get("post_title", draft_id)
        card_failure_lines.append(f"- ⚠️ **{title}** — تعذّر بناء البطاقة، بقيت المسودة معلَّقة")
        log.warning("تعذّر بناء بطاقة %s عند الاعتماد — تُترك pending", draft_id)
    if card_failure_lines:
        review.comment(
            args.issue,
            "### 🖼️ فشل بناء بعض البطاقات\n" + "\n".join(card_failure_lines) +
            "\n\nراجع الروابط ثم أعد وسم `approved`، أو استعمل مربع الصورة "
            "اليدوية.",
        )

    # خيار «🎬 انشره كريل بدل الصورة» القديم أُزيل (Issue #1336): مربع reel: في قضية فُتحت
    # قبل ذلك يُتجاهل، والمنشور يُنشر صورةً عادية بخياره المعلَّم. review.parse_approved
    # ما زالت تتخطى سطره كي لا يُحسب اعتمادًا.
    add_requests = stages.parse_add_formats(body)

    # عدم الاعتماد = رفض ضمني (Issue #841، البند 2): لا خيارات سبب استبعاد
    # في الواجهة بعد اليوم، فكل معرّف ظهر في هذا الـIssue
    # (review.all_draft_ids) ولم يُعلَّم ✔️ يُعامَل كأنه رُفض صراحة — السبب
    # الحقيقي يُسأل عنه لاحقًا في التقرير الأسبوعي (البند 3، غير مبني بعد).
    # النطاق مقيَّد بمعرّفات هذا الـIssue وحده، فلا تُمسّ مسودة معلَّقة
    # خارجه؛ ومسار التحليل لا يُستثنى — عدم الاعتماد رفض في كل المسارات.
    # status == "pending" يمنع إعادة الرفض/التسجيل عند إعادة تشغيل هذا
    # المسار لنفس الـIssue (مثلًا مسار urgent ثم normal لنفس حدث approved).
    unapproved = [i for i in review.all_draft_ids(body)
                  if i not in ids and i not in go1_ids and i not in reel_ids]
    # قضية 1890: قضية وُسمت approved ولا شيء فيها معلَّم إطلاقًا ليست قرار رفض (التعليم لم يُحفظ بعد، أو وسمٌ بالخطأ)، ورسالتها
    # تطلب «علّم ثم أعد الوسم»؛ كان كل ما فيها يُرفض قبل تلك الرسالة فلا ينفع التعليم بعدها. الرفض الضمني لما تُرك
    # بجانب شيء معلَّم، وإغلاق القضية يبقى طريق تجاهل الكل
    nothing_marked = not (ids or go1_ids or reel_ids or add_requests)
    if unapproved and not nothing_marked:
        entries = feedback.load()
        rejected_now = 0
        for draft_id in unapproved:
            found = store.load_draft(draft_id)
            if not found or found[1].get("status") != "pending":
                continue
            store.update_draft(found[0], status="rejected", implicit_reject_issue=int(args.issue))
            feedback.record(entries, found[1], tag="لم يُعتمد", note="")
            decisions.record_rejected_unchecked(found[1])
            rejected_now += 1
        if rejected_now:
            feedback.save(entries)
            log.info("الـIssue #%s: %d مسودة لم تُعتمد — سُجّلت مرفوضة",
                     args.issue, rejected_now)

    log.info("الـ Issue #%s: %d معتمد من %d",
             args.issue, len(ids), len(review.all_draft_ids(body)))

    # «➕ أضف ريلًا/مقالًا» (Issue #1336): كتابة/إنشاء من المسار العادي وحده فالسريع لا يكتب
    if add_requests and not args.urgent_only:
        cmd_add_formats(args.issue, body, cfg)

    reel_blocked: list[str] = []
    if reel_ids and not args.urgent_only:
        # المرفوض ضمنًا في هذه القضية يعيده approve_reel_scripts إلى pending، فيُعدّ هنا كالمعلّق وإلا لم يُطلَق تركيبه (قضية 1890)
        pending_before = {i for i in reel_ids
                          if (d := (store.load_draft(i) or (None, {}))[1]).get("status") == "pending"
                          or _implicitly_rejected_here(d, args.issue)}
        reel_blocked = approve_reel_scripts(args.issue, reel_ids, body, cfg, actions=actions)
        started = [i for i in pending_before if i not in reel_blocked
                   and (store.load_draft(i) or (None, {}))[1].get("render_status") == "queued"]
        if started:
            start_reel_render(args.issue, started, cfg)

    if not ids and (go1_ids or add_requests or reel_ids):
        # كل ما عُلِّم عودة إلى الترشيح أو إضافة صيغة أو اعتماد سيناريو: لا نشر ولا «لم يُعلَّم» (Issue #1184)
        if not args.urgent_only:
            if reel_blocked:
                review.remove_label(args.issue, "approved")    # بند لم يُنفَّذ: تبقى القضية مفتوحة لإعادة الوسم
            else:
                review.close_issue(args.issue)
        return 0

    if not ids:
        log.warning("لم يُعلَّم على أي منشور")
        review.comment(args.issue,
                       "⚠️ لم يُعلَّم على أي منشور. علّم خيار انتقال تحت الخبر ثم أعد وسم `approved`.")
        review.remove_label(args.issue, "approved")
        return 0

    # التوجيه بالأصل لا بالوسم (Issue #740): وسم approved واحد كافٍ للمسارين
    # معًا الآن — القرار بالأصل الفعلي المخزَّن في كل مسودة معتمَدة، لا بعنوان
    # أو وسم الـIssue نفسه. عطل حقيقي وقع حين وُسم Issue مراجعة يوتيوب
    # (`youtube-review`، يستعمل نفس صيغة <!-- draft:id --> وreview.parse_approved
    # المشتركة) بـ`approved` سهوًا بدل `youtube-approved`: منطق الأخبار التقط
    # مسودات يوتيوب الناقصة حقل image بنيويًا (Issue #680) فسجّلها failed
    # وأهدر ساعات في فاصل النشر (Issue #707/#740). التمييز هنا برمجي لكل
    # معرّف على حدة، لا حسمًا واحدًا لكل الدفعة، فإن اجتمع الأصلان يومًا في
    # نفس الـIssue (لا يُصمَّم لذلك، لكن لا افتراض يمنعه) يُعالَج كل جزء
    # بمنطقه الصحيح.
    analysis_ids, news_ids = [], []
    for draft_id in ids:
        if draft_id in card_build_failed:
            # تُركت pending أعلاه (فشل بناء البطاقة، Issue #852) — لا تصل
            # publish_one أصلًا، وإلا سجّلها failed بحقل image مفقود، وهذا
            # بالضبط ما نتجنّبه: منشور معتمَد يختفي بلا أثر أسوأ من منشور
            # يتأخر.
            continue
        found = store.load_draft(draft_id)
        origin = store.origin_of(found[1]) if found else None
        (analysis_ids if origin == "analysis" else news_ids).append(draft_id)

    # Issue #745: publish.yml يُشغّل urgent (--urgent-only، مهلة ٢٠ دقيقة)
    # ثم normal (--skip-urgent، مهلة ١٥٠) على نفس حدث وسم approved، وكلاهما
    # يصل هذا الفرع — توجيه التحليل كان يقع قبل انقسام urgent/skip فيعمل في
    # الاثنتين. مقال التحليل ليس عاجلًا أبدًا (دفعة ٣ منشورات × ٤٠ دقيقة
    # تباعدًا لا تحتمل سقف ٢٠ دقيقة)، فيُحصر التوجيه بالمسار العادي وحده —
    # نفس نمط حراسة urgent/skip في pending-selection أعلاه (Issue #308)،
    # لكن بالاتجاه المعاكس: هناك السريع ينفّذ والعادي يتخطّى؛ هنا العكس.
    if analysis_ids and args.urgent_only:
        log.info("Issue #%s: %d مسودة تحليل — تُؤجَّل للمسار العادي "
                 "(المسار السريع لا يعالج توجيه التحليل)",
                 args.issue, len(analysis_ids))
    elif analysis_ids:
        # استيراد مؤجَّل — لا على مستوى الوحدة: youtube_publish.py يستورد
        # publish (لإعادة استعمال publish_one بلا تكرار منطقها)، فاستيراد
        # youtube_publish من publish على مستوى الوحدة يسبّب دورانًا
        # (كل وحدة تحاول تحميل الأخرى غير المكتملة بعد أثناء الإقلاع).
        # الاستيراد هنا يقع بعد اكتمال تحميل كلا الوحدتين فعليًا فلا دوران.
        from . import youtube_publish
        yt_lines, yt_published, yt_attempted, yt_remaining = youtube_publish.publish_ids(
            analysis_ids, youtube_publish.parse_headline_choice(body), cfg,
            body=body, issue_number=args.issue, go3_ids=go3_ids)
        youtube_publish.report_batch(
            args.issue, yt_lines, yt_published, yt_attempted, yt_remaining, cfg)

    if not news_ids:
        return 0

    # Issue #858، الجزء الثاني: معتمَد مع 🎴 لا يُنشر هنا -- بطاقته مبنيّة
    # فعلًا أعلاه (cards.ensure)، لكنه يُجمَّع بدل ذلك في Issue مراجعة نهائية
    # منفصل يعرضها للمراجع قبل النشر الفعلي (يبقى pending حتى ذلك الاعتماد).
    # نفس نمط حراسة urgent/skip الذي يؤجّل توجيه التحليل أعلاه (Issue #745):
    # المسار السريع لا يفتح Issues مراجعة جديدة، فيُترَك هذا التجميع للمسار
    # العادي فقط -- المسودة تبقى pending فيلتقطها ذلك التشغيل التالي.
    card_requests = go3_ids & set(news_ids)
    if card_requests:
        news_ids = [i for i in news_ids if i not in card_requests]
        if args.urgent_only:
            log.info("Issue #%s: %d منشور مع 🎴 — يُؤجَّل فتح المراجعة "
                     "النهائية للمسار العادي (المسار السريع لا يفتحها)",
                     args.issue, len(card_requests))
        else:
            open_final_review(args.issue, list(card_requests), cfg)

    if not news_ids:
        return 0

    if args.now or not cfg.path("facebook.schedule_enabled", True):
        return cmd_now(news_ids, cfg, args.issue)
    if cfg.path("facebook.schedule_mode", "burst") == "burst":
        return cmd_burst(news_ids, cfg, args.issue,
                         only_urgent=args.urgent_only,
                         skip_urgent=args.skip_urgent)
    return cmd_schedule(news_ids, cfg, args.issue)


if __name__ == "__main__":
    raise SystemExit(main())
