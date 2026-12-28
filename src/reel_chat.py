"""Private editorial handoff. Chat supplies data, never commands or approval.

Under youtube_bites/reel_chat/YYYY-MM-DD the collector exports sources.json.
Chat supplies topics.json {date, events: [{title, videos: [video_id, ...]}]}.
After selection the worker exports <topic_id>/sources.json with cleaned segments.
Chat returns <topic_id>/story-<revision>.json using read_story/build fields.
Fully vocalize hook, context, each clip question and closing in Arabic, including
sukun on each spoken name component. Supply narration_people (names mentioned
in narration, including non-guests), mark title endings at breath boundaries. Leave verbatim evidence unchanged.
Clip lines are zero-based, end exclusive. PNG filenames are local to this folder.
Run reel-render after each handoff. Never put these files in public state.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone

from . import meta_qa, meta_topics, reel_checkpoint, reel_discovery, reel_window, youtube_transcripts


def root():
    return youtube_transcripts.bites_dir() / "reel_chat"


def write(path, obj):
    from .config import STATE_DIR
    if path.resolve().is_relative_to(STATE_DIR.resolve()):
        raise ValueError("حدّد مجلد البيانات الخاص خارج الحالة العامة")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def key(topic):
    tid = topic["id"]
    if not isinstance(tid, str) or not re.fullmatch(r"[a-f0-9]{12}", tid):
        raise ValueError("معرّف الموضوع غير صالح")
    return tid


def collect_day(cfg, now=None):
    now = now or datetime.now(timezone.utc)
    day = reel_window.edition_date(now)
    videos = meta_topics.eligible_videos(reel_discovery._library(day), cfg, now)
    if videos:
        write(root() / day / "sources.json", dict(date=day, videos=[
            {k: v.get(k) for k in ("video_id", "channel", "bloc", "orientation", "published", "title",
                                   "duration_seconds", "desc_clean", "chapter_lines")} for v in videos]))


def selection(day, cfg):
    folder = root() / day
    plan = json.loads((folder / "topics.json").read_text())
    if plan["date"] != day:
        raise ValueError("تاريخ الاختيار لا يطابق الإصدار")
    _, end = reel_window.bounds(day)
    videos = {v["video_id"]: v for v in meta_topics.eligible_videos(reel_discovery._library(day), cfg, end)}
    events = plan["events"]
    freq = Counter(vid for event in events for vid in set(event["videos"]))
    items, groups = [], []
    for event in events:
        members = []
        for vid in dict.fromkeys(event["videos"]):
            v = videos[vid]
            members.append(len(items))
            items.append(dict(v, minutes=v["duration_seconds"] / 60 / freq[vid]))
        groups.append(dict(title=line(event["title"]), members=members))
    if len({g["title"] for g in groups}) != len(groups):
        raise ValueError("عنوان مكرر")
    return dict(generated_at=datetime.now(timezone.utc).isoformat(), ranked=meta_topics.score_events(groups, items, cfg))


def line(value):
    if not isinstance(value, str) or not value.strip() or re.search(r"[\r\n<>\x00]", value):
        raise ValueError("نص غير صالح في ملف الدردشة")
    return value.strip()


def folder(topic, day):
    reel_window.bounds(day)
    return root() / day / key(topic)


def script_file(topic, day):
    return folder(topic, day) / f"story-{int(topic.get('script_redo') or 0)}.json"


def has_revision(topic, day, revision):
    try:
        return script_file(dict(topic, script_redo=revision), day).is_file()
    except ValueError:
        return False  # Legacy identifiers have no private chat directory.


def prepare_sources(topic, data, cfg, fetch, now):
    day = data["date"]
    from . import youtube_bites
    path = folder(topic, day) / "sources.json"
    if not path.exists() or (topic.get("qa") or {}).get("status") == "failed":
        library = reel_discovery._library(day)
        pool = dict(topic, videos=reel_discovery.expand(topic, data, cfg))
        rows = []
        for video in meta_qa.topic_videos(pool, cfg, cap=15):
            vid = video["video_id"]
            meta = library.get(vid, {})
            if meta.get("live") or not reel_window.in_window(reel_window.publication(meta), day):
                continue
            try:
                fetch = fetch or meta_qa._real_fetch(cfg)
                segments, language, _ = meta_qa.get_segments(video, meta, cfg, fetch, now)
                segments = youtube_bites.clean_segments(segments or [])
            except Exception:
                segments, language = [], ""
            rows.append(dict(video_id=vid, channel=meta["channel"], title=meta.get("title"),
                             published=reel_window.publication(meta), segments=segments, language=language if segments else ""))
        write(path, dict(date=day, topic_id=key(topic), title=topic["title"], videos=rows,
                         narration="fully_vocalized_ar",
                         narration_people_hint="أدرج أسماء الأشخاص المذكورين في السرد ضمن narration_people وسكّن آخر اللقب عند الوقف. صِل بعد وقبل بما يليهما.",
                         angle=topic.get("editorial_note", ""),
                         evidence=reel_event_rows(topic, day, rows, cfg)))
    qa = dict(topic.get("qa") or {}, source="chat", at=now.isoformat())
    rows = json.loads(path.read_text())["videos"]
    if not any(row["segments"] for row in rows):
        qa["attempts"] = int(qa.get("attempts") or 0) + 1
        qa.update(status="failed", error="لم تتوفر نصوص كافية. أرسل رقم القضية إلى ChatGPT لمراجعة المصادر.")
        topic["qa"] = qa
        if qa["attempts"] == 1 and topic.get("selected_from"):
            from . import review
            try:
                review.comment(topic["selected_from"], qa["error"])
            except Exception:
                pass  # Preserve the bounded retry counter even if GitHub is unavailable.
        return "failed"
    qa.pop("error", None)
    topic["qa"] = dict(qa, status="ready")
    return "ready"


def reel_event_rows(topic, day, bites, cfg):
    from . import reel_event
    return reel_event.collect(topic, day, bites, cfg)


def read_story(topic, day):
    path = script_file(topic, day)
    if not path.is_file():
        return None
    story = json.loads(path.read_text())
    if (story["date"], story["topic_id"], story["title"], story["revision"]) != (
            day, topic["id"], topic["title"], int(topic.get("script_redo") or 0)):
        raise ValueError("ملف الدردشة لا يطابق الموضوع والإصدار والمراجعة")
    return story


def clips_for(topic, day, story, cfg):
    from . import meta_verify, reel_council, reel_standards, youtube_bites
    library = reel_discovery._library(day)
    sources = folder(topic, day) / "sources.json"
    allowed = {v["video_id"] for v in reel_discovery.expand(topic, dict(date=day), cfg)}
    if sources.exists():
        allowed &= {v["video_id"] for v in json.loads(sources.read_text())["videos"]}
    blocked = {v.get("bite_id") for v in (topic.get("qa") or {}).get("excluded", [])}
    old = meta_qa.private_path(key(topic))
    saved = json.loads(old.read_text()) if old.exists() else {}
    previous = {b["bite_id"]: b for b in saved.get("bites", []) if saved.get("date") == day
                and saved.get("topic_id") == key(topic)}
    lower = cfg.path("youtube.meta_topics.qa.gemini.min_seconds", 8)
    upper = cfg.path("youtube.bites.end_check.complete_max_seconds", 40)
    bites = []
    for row in story["clips"]:
        vid = row["video_id"]
        meta = library.get(vid, {})
        if (vid not in allowed or meta.get("live") or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid)
                or not reel_window.in_window(reel_window.publication(meta), day)):
            raise ValueError("المصدر خارج نافذة التحليل أو الموضوع")
        if row.get("bite_id"):
            b = dict(previous[row["bite_id"]])
            if b["video_id"] != vid or not reel_window.bite_eligible(b, day, meta):
                raise ValueError("المقطع المحفوظ لا يطابق المصدر")
        else:
            saved_text = youtube_transcripts.load(vid)
            segments = youtube_bites.clean_segments(saved_text["segments"]) if saved_text else []
            start, stop = row["lines"]
            if not 0 <= start < stop <= len(segments):
                raise ValueError("حدود التفريغ غير صالحة")
            original = " ".join(s["text"] for s in segments[start:stop])
            if original != row["original"]:
                raise ValueError("تغيّر النص الأصلي")
            a, z = segments[start]["start"], segments[stop-1]
            speaker = line(row["speaker"])
            proof = line(row["introduction"])
            if (proof not in " ".join(s["text"] for s in segments[:start])
                    or line(row["speaker_original"]).casefold() not in proof.casefold()):
                raise ValueError("تعريف المتحدث لا يطابق التفريغ")
            b = dict(video_id=vid, bite_id=f"{vid}:chat{start}-{stop}", text_original=original,
                     start=a, end=z["start"] + z["dur"], speaker=speaker, speaker_original=row["speaker_original"],
                     speaker_role=line(row["role"]), speaker_kind="guest", name_source="introduced",
                     language=line(row["language"]), summary_ar=line(row["summary"]), type="opinion",
                     on_screen=row["on_screen"])
        b.update(channel=meta["channel"], video_published=reel_window.publication(meta))
        b["text_ar"] = b["text_original"] if b["language"] == "ar" else line(row["translation"])
        if (b["bite_id"] in blocked or meta_qa.not_analyst(b, cfg) or not meta_qa.speaker_proof(b, cfg)
                or meta_qa.visual_status(b) not in ("visible", "partial") or b.get("incomplete")
                or not youtube_bites.screen_text_ok(b["text_ar"], cfg) or reel_standards.translation_risk(b)
                or not lower <= b["end"] - b["start"] <= upper):
            raise ValueError("راجع هوية الضيف أو الترجمة أو المدة")
        b["speaker_proof"] = meta_qa.speaker_proof(b, cfg)
        bites.append(b)
    if (not max(2, cfg.path("reel.script.min_clips", 2)) <= len(bites) <= cfg.path("youtube.meta_topics.qa.max_videos", 7)
            or len(reel_council.speakers(bites)) != len(bites)):
        raise ValueError("عدد الضيوف أو تنوعهم غير كاف")
    pending = [b for b in bites if not b.get("heard") or (b.get("audio") or {}).get("status") != "ok"]
    if pending:
        # Reuse only local ASR tied to the exact same transcript and time range.
        cache = folder(topic, day) / "audio.json"
        verified = json.loads(cache.read_text()) if cache.is_file() else {}
        keys = {b["bite_id"]: reel_checkpoint.digest([b["video_id"], b["video_published"], b["language"],
                                                      b["start"], b["end"], b["text_original"]]) for b in pending}
        missing = []
        for b in pending:
            rec = verified.get(keys[b["bite_id"]])
            if rec:
                meta_verify.apply(b, rec, cfg)
            else:
                missing.append(b)
        if missing:
            meta_verify.verify(missing, cfg, independent=True)
            for b in missing:
                rec = b.get("audio") or {}
                if rec.get("status") == "ok" and rec.get("words"):
                    verified[keys[b["bite_id"]]] = rec
            if verified:
                write(cache, verified)
    if any(not b.get("heard") or (b.get("audio") or {}).get("status") != "ok"
           or not b["audio"].get("words") for b in bites):
        raise ValueError("لم يثبت الصوت لكل المقاطع المختارة")
    lengths = [b["end"] - b["start"] for b in bites]
    if not all(lower <= length <= upper for length in lengths) or sum(lengths) > cfg.path("youtube.meta_topics.qa.max_seconds", 120):
        raise ValueError("مدة المقاطع المسموعة خارج الحدود")
    return bites


def check_narration(hook, context, questions, closing):
    """كشف الكلمات التي سقط تشكيلها، دون تخمين الإعراب أو تغيير الشواهد."""
    from . import tts
    marked = re.compile("[ً-ِْٰ]").search
    for index, text in enumerate([hook, context, *questions, closing], 1):
        for word in tts._WORD_RE.findall(text):
            groups = tts._GROUP_RE.findall(word)
            # المد وألف الوصل ولام التعريف قد تُكتب بلا حركة.
            required = [g for i, g in enumerate(groups) if g[0] not in "اوىي"
                        and not (g[0] == "ل" and i and groups[i-1][0] == "ا")]
            if not marked(word) or sum(not marked(g) for g in required) > 1:
                raise ValueError(f"أكمل تشكيل السرد في السطر {index}: {word}")


def build(topic, data, cfg, story):
    from . import (meta_script, reel_chronology, reel_council, reel_decision, reel_event,
                   reel_media, reel_revision, reel_script, reel_standards)
    day = data["date"]
    hook, context, closing = (line(story[k]) for k in ("hook", "context", "closing"))
    questions = [line(row["question"]) for row in story["clips"]]
    source = folder(topic, day) / "sources.json"
    if source.exists() and json.loads(source.read_text()).get("narration") == "fully_vocalized_ar":
        check_narration(hook, context, questions, closing)
    for question in [hook, closing, *questions]:
        if not question.endswith("؟") or question.count("؟") != 1:
            raise ValueError("صيغة السؤال")
    if (len(hook.split()) > cfg.path("reel.script.v2.main_question_max_words", 12)
            or any(len(q.split()) > cfg.path("reel.script.v2.question_max_words", 10) for q in questions)):
        raise ValueError("طول السؤال")
    review = story["review"]
    review = {name: review.get(name) is True for name in ("identity", "translation", "facts", "story")}
    if not all(review.values()):
        raise ValueError("المراجعة غير مكتملة")
    bites = clips_for(topic, day, story, cfg)
    rows = reel_event_rows(topic, day, bites, cfg)
    record = reel_event.assess({k: story.get(k) for k in ("event_status", "event_evidence")}, rows)
    reel_chronology.constrain(record, topic["title"], rows)
    if not rows or record.get("note"):
        raise ValueError("دليل الحدث غير كاف")
    points = meta_script.bites_points(bites, day)
    valid = reel_script.valid_clips(points, [], cfg)
    if len(valid) != len(bites):
        raise ValueError("مقطع غير صالح أو مكرر")
    groups = []
    for clip, q in zip(valid, questions):
        reel_script._accept_source_name(clip, cfg)
        if not clip["speaker_verified"]:
            raise ValueError("هوية غير موثقة")
        clip["speaker_verified_from"] = clip["name_source"]
        groups.append(dict(text=q, answers=[dict(point_id=clip["point_id"])]))
    frame = dict(main_question=hook, hook_question=hook, context=context, closing_question=closing)
    if meta_script.frame_problems(dict(frame, questions=questions), cfg,
                                  speakers=[c["speaker_name"] for c in valid],
                                  clip_texts=[c["quote_arabic"] for c in valid]):
        raise ValueError("راجع أسئلة السيناريو وسياقه")
    pair = reel_script.next_narrator_pair(cfg)
    script = reel_script._build_v2(dict(frame, questions=groups), valid,
                                   pair[0]["gender"] if pair else reel_script.next_narrator(cfg), topic, cfg)
    if pair:
        script["narrator_voices"] = pair
    script["hook_quote"] = line(story["hook_quote"])
    if (reel_council.hook_support(script) or (None,))[0] != next(reel_council.answer_scenes(script))[0]:
        raise ValueError("شاهد الافتتاحية لا يطابق المقطع الأول")
    draft = meta_script.build_draft(topic, data, hook)
    people = story.get("narration_people", [])
    if not isinstance(people, list):
        raise ValueError("أسماء السرد تحتاج قائمة")
    draft["narration_people"] = [line(person) for person in people]
    draft.update(chat_edition=True, editorial_date=day, script=script, headlines=[hook], headline_selected=0,
                 event_review=record, decision_pass=1, editor_review=dict(source="chat", checks=review,
                 notes=[], speaker_unresolved=[], error=""), script_status="ready")
    reel_decision.repair_lead(draft, cfg)
    script = draft["script"]
    issues = (reel_decision.problems(draft, cfg, final=True) or reel_revision.flags(draft)
              or reel_council.story_problems(script) or reel_council.story_repairs(script))
    if issues:
        raise ValueError(str(issues)[:200])
    if reel_decision.needs_domain_review(draft):
        raise ValueError("راجع صفة المتحدث أو الترجمة أو توقيت الحدث")
    reel_decision.refresh_timing(draft, cfg)
    draft["warnings"].append("تحرير ومراجعة عبر الدردشة. راجع الشواهد والتوقيت قبل الموافقة.")
    if story.get("quote"):
        from . import reel_quote
        pick = story["quote"]
        page, url = reel_quote.fetch_page(line(pick["page"]), "en", cfg) or ("", "")
        quote, _ = reel_quote.verify(pick, page, "en", cfg)
        if (not quote or not reel_quote.suitable(quote, script)
                or not reel_quote.attributed(line(pick["speaker_en"]), quote["quote"], page, pick["page"], cfg)):
            raise ValueError("تعذّر توثيق المقولة")
        draft["reel_quote"] = dict(quote, status="ready", approved=False, url=url,
                                  speaker_ar=line(pick["speaker_ar"]), speaker_en=pick["speaker_en"])
    # Use the normal video+audio preflight, never a free-form path from the input.
    missing, reason = reel_media.preflight(bites, day, render_config(cfg))
    if reason or missing:
        raise ValueError("لم يكتمل فحص الفيديو")
    if story.get("art"):
        artwork(draft, folder(topic, day), story["art"], cfg)
    if story.get("background"):
        draft["chat_background"] = image_asset(folder(topic, day), story["background"], draft, "background")
    saved = dict(bites=bites, date=day, topic_id=topic["id"])
    draft["chat_digest"] = reel_checkpoint.digest(saved)
    write(folder(topic, day) / (draft["id"] + ".verified.json"), saved)
    return draft


def image_asset(base, filename, draft, label, transparent=False):
    from PIL import Image
    from . import store
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.png", filename):
        raise ValueError("اسم الصورة غير صالح")
    path = base / filename
    if path.is_symlink() or path.resolve().parent != base.resolve() or path.stat().st_size > 12_000_000:
        raise ValueError("ملف صورة غير صالح")
    target = store.draft_dir() / f"{draft['id']}-{label}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(path, formats=["PNG"]) as im:
        if im.width * im.height > 12_000_000:
            raise ValueError("أبعاد الصورة")
        im = im.convert("RGBA" if transparent else "RGB")
        if transparent and im.getchannel("A").getextrema() != (0, 255):
            raise ValueError("قطعة الرسم تحتاج خلفية شفافة")
        im.save(target)
    return f"drafts/{target.parent.name}/{target.name}"


def artwork(draft, base, art, cfg):
    from . import reel_cartoon, reel_standards, store
    pieces = []
    if not reel_cartoon.ccfg(cfg).get("min_pieces", 2) <= len(art["pieces"]) <= 4:
        raise ValueError("عدد قطع الرسم غير صالح")
    for i, item in enumerate(art["pieces"]):
        path = image_asset(base, item["png"], draft, f"cartoon-{i}", True)
        pieces.append(dict(name_ar=line(item["name"]), cue_ar=line(item["cue"]), path=path,
                           file=reel_cartoon.local_path(path), x=(i+.5)/len(art["pieces"]), y=.58,
                           width=.86/len(art["pieces"]), enter="left" if not i else "right"))
    preview = store.draft_dir() / f"{draft['id']}-cartoon.png"
    reel_cartoon.preview(pieces, cfg, cfg.path("reel.render.width"), cfg.path("reel.render.height")).save(preview)
    for p in pieces:
        del p["file"]
    rec = dict(status="ready", approved=False, pieces=pieces, model="chat", idea_ar=line(art["idea"]),
               basis_ar=line(art["basis"]), path=f"drafts/{preview.parent.name}/{preview.name}",
               source_checked=True, source_digest=reel_checkpoint.digest(reel_cartoon.material(draft["script"])))
    if reel_standards.authority_symbol(rec):
        raise ValueError("رمز بصري غير مدعوم")
    draft["hook_cartoon"] = rec


def render_config(cfg):
    from copy import deepcopy
    c = deepcopy(cfg)
    for path in ("tts.diacritize", "broll", "figures", "hook_search", "render.span", "render.chyron",
                 "render.speaker.vision", "render.lower_graphics", "render.gemini_speaker",
                 "render.context_rebuild", "render.chyron.same_person"):
        target = c["reel"]
        for part in path.split("."):
            target = target.setdefault(part, {})
        target["enabled"] = False
    return c


def render_deps(deps, cfg):
    from dataclasses import replace
    from . import tts

    def unavailable(*args, **kwargs):
        raise RuntimeError("تعذر صوت ElevenLabs. البديل المدفوع معطل في إصدار الدردشة.")

    voice = tts.VoiceSession(cfg, google=unavailable)
    resolved = replace(deps, voice_session=voice).resolved(cfg)
    return replace(resolved, diacritize=lambda text: (text, "", []), read_chyron=None,
                   read_lower_graphics=None, pick_span=None, speaker_shown=None, pick_speaker=None,
                   judge_titles=None, scan_download=None, classify_sheet=None, read_roster=None,
                   attribute_clips=None, match_faces=None, build_speaker_map=None, assign_speaker=None,
                   gemini_speakers=None, assign_broll=None, figure_urls=None, figure_judge=None, make_queries=None)


def points(draft):
    from . import meta_script
    day = draft["editorial_date"]
    topic = {"id": draft["meta_topic_id"]}
    path = folder(topic, day) / (key(draft) + ".verified.json")
    saved = json.loads(path.read_text())
    if reel_checkpoint.digest(saved) != draft["chat_digest"]:
        raise ValueError("تغيرت شواهد المراجعة")
    if saved["date"] != day or saved["topic_id"] != topic["id"]:
        raise ValueError("تغيرت هوية الموضوع")
    return meta_script.bites_points(saved["bites"], day)


def prepare(topic, data, cfg):
    from . import review
    try:
        story = read_story(topic, data["date"])
        if story is None:
            return None
        draft = build(topic, data, cfg, story)
    except Exception as exc:
        # Never echo text from a private file or a provider into the public issue.
        message = "لم تجتز نسخة الدردشة الفحص. أرسل رقم القضية إلى ChatGPT لمراجعة التقرير الخاص."
        write(folder(topic, data["date"]) / "problem.json",
              dict(error=type(exc).__name__, detail=str(exc)[:200] if isinstance(exc, ValueError) else ""))
        if topic.get("selected_from") and not topic.get("chat_problem"):
            try:
                review.comment(topic["selected_from"], message)
            except Exception:
                return None  # Keep the handoff eligible for another notification.
        topic["chat_problem"] = message
        return None
    (folder(topic, data["date"]) / "problem.json").unlink(missing_ok=True)
    topic.pop("chat_problem", None)
    return draft
