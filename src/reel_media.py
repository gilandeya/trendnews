"""فحص مقاطع المراجعة الموحدة في عامل التركيب، قبل دفع تكلفة كتابة النص."""
import json
import logging
import os
import tempfile
import time
from pathlib import Path

from . import costs, meta_qa, meta_script, meta_topics, reel_board, reel_clips, reel_script, store

log = logging.getLogger(__name__)


class MediaUnavailable(Exception):
    """مادة متعذرة قبل الكتابة، لا تُحسب رفضًا تحريريًا."""


def preflight(bites, day, cfg):
    """نفس نافذة التنزيل ومخبأ التركيب، بلا تفريغ أو اختيار لقطات أو نداء للكاتب."""
    from . import reel_render as render
    points = meta_script.bites_points(bites, day)
    scenes = [dict(s, kind="clip") for s in reel_script.valid_clips(points, [], cfg)]
    ids = {reel_script.point_key_id(p): b["bite_id"] for p, b in zip(points, bites)}
    if len(ids) != len(bites) or len(scenes) != len(bites):
        return set(), "تعذرت مطابقة المقاطع بنقاط الفيديو."
    end = render.job_deadline(cfg)
    if end is not None:
        end -= 60 * float(cfg.path("reel.render.deadline.assembly_minutes", 10))
        if end <= time.time():
            return set(), "لم يبق وقت لفحص المقاطع."
    deps = render.Deps(load_points=lambda _: points).resolved(cfg)
    previous = reel_clips.DEADLINE["at"]
    reel_clips.set_deadline(end)
    disarm = render._arm_watchdog(end)
    try:
        render._cache_open(cfg, Path(os.environ["TRENDNEWS_REELS_DIR"]))
        with tempfile.TemporaryDirectory() as tmp:
            clips, dropped, _ = render._fetch_clips(dict(scenes=scenes), dict(topic_date=day),
                                                     cfg, deps, Path(tmp), preflight=True)
            if len(clips) + len(dropped) != len(scenes):
                return set(), "لم يكتمل فحص المقاطع."
            return {ids[d["point_id"]] for d in dropped}, ""
    except render.ClipDownloadFailed as exc:
        if exc.proxy:
            return set(), "تعذر فحص المقاطع بسبب رصيد البروكسي."
        if not exc.missing:
            return set(), "تعذّر تحديد مقطع التنزيل المتعثر."
        category = "طلب يوتيوب تسجيل الدخول" if exc.confirmation else "تعذّر تنزيل الفيديو مع الصوت"
        return {ids[p] for p in exc.missing}, category
    except render.RenderTerminated:
        raise
    except render.RenderTimeout:
        return set(), "انتهى وقت فحص المقاطع."
    finally:
        disarm()
        reel_clips.set_deadline(previous)


def choose(topic, day, priv, cfg):
    """Replan around failed bites. Every selected clip must have passed video preflight."""
    qa = topic.get("qa") or {}
    excluded = list(qa.get("excluded") or [])
    enabled = os.getenv("TRENDNEWS_REELS_DIR") and cfg.path("reel.render.clip_cache.enabled")
    verified, failed = set(), set()
    details = []
    # Limit additional video downloads, not the number of possible speaker pairs.
    reserve = 3
    while True:
        marks, reason = reel_board.choose(dict(topic, qa=dict(qa, excluded=excluded)), priv, cfg)
        if not marks:
            if failed:
                break
            return {}, reason
        if not enabled:
            return marks, ""
        _, answers = meta_script.selected_material(marks, priv, cfg)
        selected = answers + meta_script.selected_context(marks, priv, answers)
        pending = [b for b in selected if b["bite_id"] not in verified]
        if not pending:
            if selected:
                return marks, ""
            raise MediaUnavailable("لا توجد مقاطع لفحص الفيديو.")
        requested = {b["bite_id"] for b in pending}
        if requested & failed or (failed and len(pending) > reserve):
            break
        if failed:
            reserve -= len(pending)
        missing, reason = preflight(pending, day, cfg)
        if not missing:
            if reason:
                raise MediaUnavailable(reason)
            return marks, ""
        if not missing <= requested:
            raise MediaUnavailable("تعذرت مطابقة معرّفات المقاطع المتعثرة.")
        verified.update(requested - missing)
        failed.update(missing)
        channels = sorted({b.get("channel") or "مصدر" for b in pending if b["bite_id"] in missing})
        details.append(f"{'، '.join(channels)} ({reason or 'لم يجتز فحص الفيديو'})")
        excluded.extend(dict(bite_id=bid) for bid in sorted(missing))
    raise MediaUnavailable("لم تكتمل مجموعة الفيديو قبل الكتابة. تعثّر " + "، ".join(details)[:340]
                           + f". اجتاز الفحص {len(verified)}. بقيت المادة محفوظة.")


def reselect(path, draft, missing, cfg):
    """بعد استنفاد الإعادات فقط. لا تنتقل موافقات المسودة السابقة إلى الأدلة الجديدة."""
    if draft.get("chat_edition"):
        return "تعذر تنزيل مقطع. أرسل رقم القضية إلى ChatGPT لمراجعة البدائل."
    from . import reel_editorial, reel_render
    fallback = "بقي السيناريو محفوظًا. لم تُعتمد مادة بديلة."
    if (not missing or not draft.get("meta_topic_id") or draft.get("status") != "approved_script"
            or not draft.get("review_issue") or draft.get("reel_review_issue")):
        return fallback
    try:
        end = reel_render.job_deadline(cfg)
        if end and end - time.time() < 60 * float(cfg.path("reel.render.deadline.min_start_minutes", 0)):
            return fallback + " الوقت المتبقي لا يكفي لمراجعة جديدة."
        day = draft["editorial_date"]
        data = meta_topics._load_public(day)
        topic = next((t for t in (data or {}).get("topics", []) if t.get("id") == draft["meta_topic_id"]), None)
        if (not topic or not topic.get("auto_editorial") or topic.get("script_draft") != draft["id"]
                or str(topic.get("script_issue")) != str(draft.get("review_issue"))):
            return fallback
        priv = json.loads(meta_qa.private_path(topic["id"]).read_text(encoding="utf-8"))
        if (priv.get("date"), priv.get("topic_id")) != (day, topic["id"]):
            return fallback
        bites = priv["bites"]
        failed = {reel_script.point_key_id(p): b["bite_id"]
                  for p, b in zip(meta_script.bites_points(bites, day), bites)
                  if reel_script.point_key_id(p) in missing}
        if set(failed) != set(missing):
            return fallback
        excluded = list(topic["qa"].get("excluded") or [])
        excluded.extend(dict(bite_id=bid, draft=draft["id"], reason="تعذر التنزيل") for bid in failed.values())
        retry = dict(topic, qa=dict(topic["qa"], excluded=excluded),
                     script_redo=int(topic.get("script_redo") or 0) + 1,
                     _previous_cost=costs.merge(draft.get("cost_script_previous"), draft.get("cost_script"),
                                                *draft.get("cost_renders", [])))
        for field in ("script_draft", "script_issue", "selected_from", "editorial_error"):
            retry.pop(field, None)
        reel_editorial.prepare(retry, data, cfg)
        if not retry.get("script_issue"):
            return retry.get("editorial_error") or fallback
        topic.update({k: retry[k] for k in ("script_issue", "script_draft", "script_redo", "qa")})
        meta_topics._save_public(data)
        store.update_draft(path, status="superseded", replaced_by=retry["script_draft"])
        return f"تغيّرت المقاطع. راجع السيناريو البديل في #{retry['script_issue']} قبل التركيب."
    except Exception:
        log.exception("تعذرت مراجعة بدائل المقاطع")
        return fallback


def recover_audio(topic, day, priv, cfg):
    """One bounded independent verification batch on a working copy after quote rejection."""
    from copy import deepcopy
    from . import meta_verify, reel_council, reel_quote_integrity, reel_window

    if not topic.get("auto_editorial") or not meta_verify.enabled(cfg):
        return priv, "فحص البدائل الصوتية غير مفعّل."
    excluded = {r.get("bite_id") for r in (topic.get("qa") or {}).get("excluded") or []}
    direct = {a.get("bite_id") for q in priv["questions"] for a in q["answers"] if a.get("fit") == "direct"}
    direct.difference_update(excluded)
    candidates = [b for b in priv["bites"] if b["bite_id"] in direct
                  and reel_window.bite_eligible(b, day) and not b.get("incomplete")
                  and not meta_qa.not_analyst(b, cfg) and meta_qa.visual_status(b) != "audio_only"
                  and b.get("text_ar") and not reel_quote_integrity.risk(b)]
    known = reel_council.speakers([b for b in candidates if b.get("heard")
                                   and (b.get("audio") or {}).get("status") == "ok"])
    targets = {}
    limit = min(3, int(cfg.path("youtube.meta_topics.qa.verify.max_bites", 30)))
    for b in candidates:
        audio = b.get("audio") or {}
        who = reel_council.speakers([b])
        if (not who or who & known or len(targets) >= limit or b.get("heard")
                or audio.get("status") != "failed" or audio.get("stage") not in ("download", "timeout")):
            continue
        known.update(who)
        targets[b["bite_id"]] = deepcopy(b)
    if not targets:
        return priv, "لا توجد إجابة مباشرة لمتحدث إضافي تعثّر تنزيلها ويمكن إعادة فحصها."
    meta_verify.verify(list(targets.values()), cfg, independent=True)
    passed = {bid: b for bid, b in targets.items()
              if b.get("heard") and (b.get("audio") or {}).get("status") == "ok"}
    report = f"بدائل التنزيل المختارة للفحص {len(targets)}، المطابقة للصوت {len(passed)}."
    if not passed:
        return priv, report
    return dict(priv, bites=[passed.get(b["bite_id"], b) for b in priv["bites"]]), report
