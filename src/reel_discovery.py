"""استرجاع مرشحين من مكتبة يوم الإصدار بعد اختيار الموضوع، بلا تغيير ترتيب الرصد."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta

from . import meta_topics, reel_window, youtube_meta_probe
from .meta_original import _fold


def _library(day: str) -> dict:
    # الأحدث يسبق الأقدم عند تعارض لقطة اليوم ولقطة الأمس، مثل meta_qa.video_meta.
    videos = {}
    for offset in (1, 0):
        key = date.fromisoformat(day) - timedelta(days=offset)
        try:
            payload = json.loads((youtube_meta_probe.probe_dir() / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        videos.update(payload.get("videos") or {})
    return videos


def _terms(text: str) -> set[str]:
    # لا نشتق جذورًا أو نطابق أجزاء كلمات؛ «وتعز» تقابل «تعز»، أما «تعزيز» فلا.
    words = _fold(re.sub(r"[^\w\s]", " ", text or "")).split()
    return {w for w in words if len(w) >= 3 and not w.isdigit()} - {
        "اليوم", "الذي", "التي", "ماذا", "كيف", "لماذا", "بعد", "قبل", "مدينه", "علي", "بين", "حول",
        "جديد", "شاهد", "عاجل", "عهد", "اخبار", "هجوم", "واسع", "the", "and", "with", "from", "for", "this"}


def expand(topic: dict, data: dict, cfg) -> list[dict]:
    """يبقى التحقق من الكلام نفسه لمرحلة الاستخراج. لا تُنقل أوصاف المكتبة إلى ملف الترشيح."""
    day = data["date"]
    videos = _library(day)
    result, seen = [], set()
    for v in topic.get("videos") or []:
        vid = v.get("video_id")
        published = reel_window.publication(videos.get(vid)) or reel_window.publication(v)
        if vid and vid not in seen and reel_window.in_window(published, day):
            result.append(dict(v, published=published))
            seen.add(vid)

    limit = int(cfg.path("youtube.meta_topics.qa.max_extra_videos", 0))
    terms = _terms(topic.get("title", ""))
    if not terms or limit <= 0:
        return result

    def match(text):
        words = _terms(text)
        return terms & (words | {w[1:] for w in words if w.startswith(("و", "ف", "ب"))})

    # الكلمات المشتركة بين قضايا اليوم لا تكفي للتمييز، مثل اسم سياسي في عدة ملفات.
    shared = set()
    for other in data.get("topics") or []:
        if other.get("title") != topic.get("title"):
            words = _terms(other.get("title"))
            shared.update(match(other.get("title")))
            shared.update(w for w in terms if "ال" + w + "يه" in words)
    specific = terms - shared
    # لا تكفي كلمة منفردة إلا لمكان مسمّى صراحةً، نادر في المكتبة وأكدته قناتان.
    places = set(re.findall(r"\b(?:مدينه|محافظه|ولايه|اقليم|جزيره) (\w+)", _fold(topic.get("title") or "")))
    channels = defaultdict(set)
    for v in result:
        for term in match(videos.get(v["video_id"], {}).get("title", "")):
            channels[term].add(v.get("channel"))
    pool = meta_topics.eligible_videos(videos, cfg, reel_window.bounds(day)[1])
    counts = Counter(w for v in pool for w in match(v["title"]))
    anchors = {w for w in specific & places if len(channels[w]) >= 2 and counts[w] <= max(4, len(pool) * .05)}
    covered = {v.get("channel") for v in result}
    candidates = []
    for v in pool:
        if v["video_id"] in seen:
            continue
        fields = [v["title"], *[c.get("title", "") for c in v.get("chapters") or []]]
        # الشرطان في العنوان نفسه أو الفصل نفسه، لا نجمع كلمتين من ملفين في نشرة واحدة.
        score = max((len(hits) for hits in map(match, fields)
                     if (len(hits) >= 2 and hits & specific) or hits & anchors), default=0)
        if score:
            candidates.append((-score, v["channel"] in covered, v["video_id"], v))
    for _, _, vid, v in sorted(candidates)[:limit]:
        result.append({"video_id": vid, "channel": v["channel"], "bloc": v.get("bloc"),
                       "orientation": v.get("orientation"), "published": reel_window.publication(v),
                       "minutes": v["duration_seconds"] / 60, "library_candidate": True})
    return result
