"""ثبّت أهلية التحليل بتاريخ إصدار القضية، مهما تأخرت المراجعة أو إعادة التركيب."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo("Europe/Istanbul")
CUTOFF = time(5)


def edition_date(now: datetime) -> str:
    """تاريخ آخر خامسة صباحًا مرّت في إسطنبول."""
    if now.utcoffset() is None:
        raise ValueError("وقت الإصدار يحتاج منطقة زمنية")
    local = now.astimezone(ISTANBUL)
    day = local.date()
    if local.time() < CUTOFF:
        day -= timedelta(days=1)
    return day.isoformat()


def bounds(date_str: str) -> tuple[datetime, datetime]:
    end = datetime.combine(date.fromisoformat(date_str), CUTOFF, ISTANBUL).astimezone(timezone.utc)
    return end - timedelta(hours=24), end


def in_window(published: str, date_str: str) -> bool:
    """النشر عند الخامسة يتبع الإصدار التالي. لا نعتمد توقيتًا مجهول المنطقة."""
    try:
        when = datetime.fromisoformat(str(published).strip().replace("Z", "+00:00"))
        start, end = bounds(date_str)
        return when.utcoffset() is not None and start <= when < end
    except (TypeError, ValueError, OverflowError):
        return False


def publication(record: dict | None) -> str:
    """نقرأ تاريخ الفيديو فقط، ولا نستخدم تاريخ جمعه أو تاريخ اعتماد المقطع."""
    record = record or {}
    return next((str(record[k]).strip() for k in ("video_published", "published", "published_at", "publishedAt")
                 if record.get(k) and str(record[k]).strip()), "")


def bite_eligible(bite: dict, date_str: str, meta: dict | None = None) -> bool:
    # original_of هو الناقل السابق. الفيديو الحالي هو ما سيظهر فعليًا.
    if not in_window(publication(meta) or publication(bite), date_str):
        return False
    original = bite.get("original_published")
    return not original or in_window(original, date_str)


def draft_error(draft: dict) -> str:
    if "editorial_date" not in draft:
        return ""
    scenes = (draft.get("script") or {}).get("scenes") or []
    analysis = [(i, s) for i, s in enumerate(scenes, 1)
                if s.get("kind") == "clip" and s.get("role") != "context"]
    if not analysis:
        return "لا يوجد مقطع تحليل في هذه النسخة."
    for i, scene in analysis:
        if not bite_eligible(scene, draft["editorial_date"]):
            return (f"مقطع التحليل [{i}] بلا تاريخ نشر موثوق داخل نافذة الإصدار "
                    f"{draft['editorial_date']} المنتهية عند الخامسة صباحًا بتوقيت إسطنبول. اختر بديلًا.")
    return ""
