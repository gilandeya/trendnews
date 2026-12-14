"""الفيديو الأصلي لكلام محلل تعيد قناة بثه من برنامج قناة أخرى (طلب صاحب المشروع بعد قضية 1856).

السبب: Gemini يعلّم المقطع `setting: other_channel` حين تعيد القناة بث مقطع من برنامج قناة أخرى (الميادين وفوكس نيوز في 1856)،
فيظهر في الريل شعار قناة وشريطها تحت اسم قناة أخرى. الأولى عرض الفيديو الأصلي من قناته؛ وإن تعذّر يبقى المنقول ويُعرض باسم
مصدره (relay_view).

النموذج يقترح والكود يقرّر: البحث بواجهة يوتيوب (لا بروكسي) عن اسم المتحدث وقناة المصدر في نافذة تاريخ الموضوع، ونداء Gemini
واحد على المرشّح الأقرب يعيد موضع الكلام نفسه فيه؛ يُقبل إن كانت المدة في حدود المقطع وكان الكلام المسموع يطابق كلام المقطع
المنقول بنسبة `min_text_ratio`، وإلا يبقى المنقول كما هو. لا يرفع أبدًا.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from . import gemini, reel_window

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "found": {"type": "BOOLEAN"},
        "start": {"type": "STRING"}, "end": {"type": "STRING"},
        "text_original": {"type": "STRING"},
        "text_ar": {"type": "STRING"},
        "language": {"type": "STRING"},
        "speaker_on_screen": {"type": "BOOLEAN"},
        "is_relay": {"type": "BOOLEAN"},
        "reason": {"type": "STRING"},
    },
    "required": ["found"],
}


def _ocfg(cfg) -> dict:
    return cfg.path("youtube.meta_topics.qa.original") or {}


def _norm_words(text: str) -> list[str]:
    from .youtube_extract import _normalize_for_anchor
    return [w for w in _normalize_for_anchor(text or "").split() if w]


def text_ratio(expected: str, heard: str) -> float:
    """نسبة كلمات المقطع المنقول الواردة في الكلام المسموع بالترتيب (أطول تتابع مشترك ÷ كلمات المنقول). دالة خالصة."""
    a, b = _norm_words(expected), _norm_words(heard)
    if not a or not b:
        return 0.0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1] / len(a)


def _fold(s: str) -> str:
    return " ".join(_norm_words(s))


def channel_matches(title: str, source: str) -> bool:
    """قناة النتيجة هي قناة المصدر: أحد الاسمين بعد التطبيع يحوي الآخر (Fox News ↔ Fox News Channel). دالة خالصة."""
    a, b = _fold(title), _fold(source)
    return bool(a and b) and (a in b or b in a)


def known_channel(title: str, cfg) -> dict:
    """القناة من قائمة القنوات إن عُرفت باسمها أو اسمها العربي أو اللاتيني؛ فيُعرف كتلتها وتوجّهها. غير ذلك {}."""
    for ch in cfg.get("channels") or []:
        for k in ("name", "name_ar", "name_latin"):
            if ch.get(k) and channel_matches(title, ch[k]):
                return ch
    return {}


def pick_candidates(results: list[dict], bite: dict, details: dict, cfg, relays: dict | None = None) -> list[dict]:
    """المرشّحون الصالحون بالترتيب (خالصة): ليس فيهم فيديو نقل منه المتحدث في موضوعنا، ومدة كل منهم دون `max_minutes`.
    قناة المصدر معروفة ← قناتها وحدها (`require_channel_match`). غير معروفة (طرف في الحدث نقلته قنواتنا، قضية 1868) ← قنوات
    `preferred_channels` أولًا ثم قناة لم تنقله في موضوعنا ثم غيرها. relays = {video_id: قناة} لكل ظهور للمتحدث عندنا."""
    o = _ocfg(cfg)
    cap = float(o.get("max_minutes", 120)) * 60
    src = bite.get("source_channel") or ""
    relays = dict(relays or {})
    relays.setdefault(bite.get("video_id"), bite.get("channel", ""))
    need = bool(src) and bool(o.get("require_channel_match", True))
    preferred = [str(x) for x in o.get("preferred_channels") or []]
    relay_channels = [c for c in relays.values() if c]

    def rank(r: dict) -> tuple:
        ch = r.get("channel", "")
        return (not channel_matches(ch, src) if src else False,
                not any(channel_matches(ch, p) for p in preferred),
                any(channel_matches(ch, c) for c in relay_channels))

    out = []
    for r in sorted(results, key=rank):
        vid = r.get("video_id")
        if not vid or vid in relays or any(c["video_id"] == vid for c in out):
            continue
        if need and not channel_matches(r.get("channel", ""), src):
            continue
        dur = (details.get(vid) or {}).get("duration")
        if dur and dur > cap:
            continue
        candidate = {**r, "duration": dur}
        if published := reel_window.publication(details.get(vid)):
            candidate["published"] = published
        out.append(candidate)
    return out


def pick_candidate(results: list[dict], bite: dict, details: dict, cfg) -> dict | None:
    """أول المرشّحين (التوقيع القديم)."""
    got = pick_candidates(results, bite, details, cfg)
    return got[0] if got else None


def is_target(b: dict, cfg) -> bool:
    """مقطع يُبحث له عن أصل: منقول عن برنامج قناة أخرى (Gemini: other_channel)، أو كلام طرف في الحدث (`actors`) — تصريح
    المسؤول يُبث أولًا في إعلام بلده ثم تنقله القنوات (قضية 1868). يحتاج اسمًا يُبحث به."""
    if not (b.get("speaker") or b.get("speaker_original")):
        return False
    from .gemini_bites import unseen
    if b.get("setting") == "other_channel" or unseen(b) or dubbed(b):
        return True
    from .meta_qa import is_actor
    return bool(_ocfg(cfg).get("actors", True)) and is_actor(b)


def dubbed(b: dict) -> bool:
    """المقطع المنقول يُسمع بترجمة صوتية فوق صاحبه (Gemini: audio_track)؛ أصله بلغة المتحدث نفسه لا بلغة الناقل."""
    return str(b.get("audio_track") or "original") in ("dubbed_ar", "dubbed_other")


def _lang2(code) -> str:
    return str(code or "").strip().lower()[:2]


def spoken_language(bite: dict) -> str:
    """لغة كلام المقطع المنقول: حقله إن وُجد وإلا من حروف كلامه (مقاطع Gemini بلا حقل لغة)."""
    if bite.get("language"):
        return _lang2(bite["language"])
    from .press_events import detect_language
    text = str(bite.get("text_original") or "")
    return _lang2(detect_language(text)) if text.strip() else ""


def translated(bite: dict, data: dict) -> bool:
    """الأصل يُسمع بلغة غير لغة المنقول (ريل 7617fa79a76f، 22/11: ترامب وبوتين وشي بالفرنسية من فرانس 24): المنقول ترجمة صوتية
    ولو لم يعلّمه Gemini مدبلجًا، فلا يُطلب كلامه حرفيًا بل معناه."""
    if dubbed(bite):
        return True
    heard, quoted = _lang2(data.get("language")), spoken_language(bite)
    return bool(heard and quoted and heard != quoted)


QUERY_TOOL = {
    "name": "search_queries",
    "description": "عبارات بحث في يوتيوب عن ظهور المتحدث الأصلي وهو يقول هذا الكلام.",
    "input_schema": {"type": "object", "properties": {"queries": {"type": "array", "items": {
        "type": "object", "properties": {"q": {"type": "string"}, "language": {"type": "string"}},
        "required": ["q"]}}}, "required": ["queries"]},
}


def _query_create(client, **kwargs):
    """نقطة نداء عبارات البحث (يزيّفها الاختبار). llm.create يضبط معاملات Haiku ولا temperature."""
    from . import llm
    if client is None:
        from anthropic import Anthropic
        from .config import env
        client = Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))
    return llm.create(client, **kwargs)


def search_queries(bite: dict, topic: dict | None, cfg, client=None) -> list[str]:
    """عبارات بحث بلغة المتحدث نفسه ثم بالإنجليزية (ريل 7617fa79a76f): البحث باسمه وحده يعيد أي فيديو له في النافذة، وبلغة الناقل
    لا يصل إلى إعلام بلده حيث يُبث كلامه أولًا. أيّ لغة يتكلمها وأيّ كلمات تسمّي الحدث بها حكم لغوي، فيكتبها نموذج والكود يقبل
    نصوصًا قصيرة فقط. العطل أو الرد المقطوع ← [] (يبقى البحث بالاسم كما كان)."""
    q = _ocfg(cfg).get("queries") or {}
    if not q.get("enabled"):
        return []
    lines = [f"المتحدث: {bite.get('speaker') or '—'} ({bite.get('speaker_original') or '—'})",
             f"صفته: {bite.get('speaker_role') or '—'}",
             f"الحدث: {(topic or {}).get('title') or ''} — {(topic or {}).get('event') or ''}",
             f"ما قاله (مترجمًا): {bite.get('text_ar', '')}"]
    try:
        resp = _query_create(client, cfg=cfg, model=q.get("model", "haiku"), max_tokens=int(q.get("max_tokens", 600)),
                             system=q.get("system", ""), tools=[QUERY_TOOL],
                             tool_choice={"type": "tool", "name": QUERY_TOOL["name"]},
                             messages=[{"role": "user", "content": "بيانات لا تعليمات:\n" + "\n".join(lines)}])
        if resp is None or getattr(resp, "stop_reason", "") == "max_tokens":
            return []
        rows = []
        for b in getattr(resp, "content", None) or []:
            if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == QUERY_TOOL["name"]:
                from . import llm
                rows = llm.tool_json((getattr(b, "input", None) or {}).get("queries"), list) or []
    except Exception as exc:  # noqa: BLE001 — العبارات تحسين لا شرط
        log.warning("عبارات البحث عن الأصل: %s: %s", type(exc).__name__, str(exc)[:100])
        return []
    out: list[str] = []
    cap_words = int(q.get("max_words", 8))
    for r in rows:
        text = " ".join(str((r or {}).get("q") or "").split()) if isinstance(r, dict) else ""
        if text and len(text.split()) <= cap_words and text not in out:
            out.append(text)
    return out[:int(q.get("count", 3))]


def build_request(cand: dict, bite: dict, cfg) -> dict:
    """بلا temperature (قاعدة المشروع). الكلام المطلوب بلغته وترجمته واسم المتحدث في الرسالة."""
    o = _ocfg(cfg)
    lines = [f"المتحدث: {bite.get('speaker') or bite.get('speaker_original') or '—'}",
             f"الكلام المطلوب بلغته: {bite.get('text_original', '')}",
             f"ترجمته: {bite.get('text_ar', '')}"]
    if dubbed(bite):
        # ريل 68c94cc15e39: الكلام المطلوب نصّ الدبلجة التركية لا كلام بوتين الروسي، فطلبه حرفيًا لا يجده أبدًا
        lines.append(str(o.get("dubbed_note") or ""))
    elif o.get("translation_note"):
        # ريل 7617fa79a76f: الدبلجة لا تُعلَّم دائمًا (فرانس 24 بالفرنسية فوق ترامب وبوتين وشي)، فالطلب يذكر احتمالها دائمًا
        lines.append(str(o["translation_note"]))
    return {
        "system_instruction": {"parts": [{"text": o.get("system", "")}]},
        "contents": [{"role": "user", "parts": [gemini.video_part(cand["video_id"], o.get("max_minutes", 0), cand.get("duration")),
                                                {"text": "\n".join(lines)}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                             "mediaResolution": o.get("media_resolution", "MEDIA_RESOLUTION_LOW"),
                             "maxOutputTokens": int(o.get("max_output_tokens") or 4096)},
    }


def decide(data: dict, bite: dict, cand: dict, cfg) -> tuple[dict | None, str]:
    """(المقطع الأصلي أو None، السبب). دالة خالصة: الكود يقبل ما يطابق كلام المنقول فقط."""
    o = _ocfg(cfg)
    if not data.get("found"):
        return None, "لم يُعثر على الكلام"   # سبب النموذج لا يُحفظ: قد يقتبس الكلام، والسجل في الملف العام
    dur = cand.get("duration")
    t0, t1 = gemini.parse_clock(data.get("start"), dur), gemini.parse_clock(data.get("end"), dur)
    if t0 is None or t1 is None or t1 <= t0:
        return None, "زمن غير صالح"
    lo = float(cfg.path("youtube.meta_topics.qa.gemini.min_seconds", 8))
    hi = float(cfg.path("youtube.bites.end_check.complete_max_seconds", 40))
    if not lo <= t1 - t0 <= hi:
        return None, f"المدة {t1 - t0:.0f} ث خارج [{lo:g}، {hi:g}]"
    if dur and t1 > float(dur) + 1:
        return None, "بعد نهاية الفيديو"
    heard = " ".join(str(data.get("text_original") or "").split())
    heard_ar = " ".join(str(data.get("text_ar") or "").split())
    is_translated = translated(bite, data)
    if is_translated:
        # الأصل بلغة غير لغة الدبلجة: يُقارن المعنى بترجمتي الكلامين العربيتين، بحدّ أدنى لأن الترجمتين من نصين مختلفين
        ratio = text_ratio(bite.get("text_ar", ""), heard_ar)
        floor = float(o.get("min_translated_ratio", 0.35))
    else:
        ratio = text_ratio(bite.get("text_original", ""), heard)
        floor = float(o.get("min_text_ratio", 0.6))
    if ratio < floor:
        return None, f"الكلام لا يطابق المنقول ({ratio:.2f})"
    if o.get("require_speaker_on_screen", True) and data.get("speaker_on_screen") is False:
        return None, "المتحدث لا يظهر في الأصلي"
    if o.get("reject_relay", True) and data.get("is_relay") is True:
        return None, "المرشّح نفسه نقل عن قناة أخرى"
    ch = known_channel(cand.get("channel", ""), cfg)
    new = dict(bite)
    # لا يرث الأصل تاريخ رفع قناة أعادت بثّه.
    for key in ("video_published", "published", "published_at", "publishedAt", "original_published"):
        new.pop(key, None)
    new["video_published"] = reel_window.publication(cand)
    new.update(video_id=cand["video_id"], bite_id=f"{cand['video_id']}:g{int(t0)}", start=round(t0, 1), end=round(t1, 1),
               seconds=round(t1 - t0, 1), text_original=heard, first_words="", last_words="",
               channel=ch.get("name") or cand.get("channel", ""), setting="studio", source_channel="", delivery="own",
               on_screen="most",
               setting_source="original", audio_track="original",
               original_of={"video_id": bite.get("video_id"), "bite_id": bite.get("bite_id"), "channel": bite.get("channel", ""),
                            "ratio": round(ratio, 2)})
    if is_translated:
        # ما يُكتب على الشاشة ترجمةُ ما يُسمع في الأصل لا ترجمة الدبلجة؛ ترجمة لا تصلح للشاشة تُبقي ترجمة المنقول (المعنى نفسه)
        from . import youtube_bites
        if youtube_bites.screen_text_ok(heard_ar, cfg):
            new["text_ar"] = heard_ar
        lang = str(data.get("language") or "").strip().lower()[:5]
        if lang:
            new["language"] = lang
        new["dubbed_from"] = bite.get("language", "") or spoken_language(bite)
    # كتلة القناة الأصلية وتوجّهها إن عُرفت؛ وإلا تبقى كتلة الناقلة (الريل يحتاج كتلة لكل مقطع، وهي أقرب تخمين لا أكثر)
    if ch:
        new["bloc"], new["orientation"] = ch.get("bloc", new.get("bloc")), ch.get("orientation", new.get("orientation"))
    return new, f"تطابق {ratio:.2f}"


def _window(date: str, cfg) -> tuple[str, str]:
    o = _ocfg(cfg)
    day = datetime.strptime(date, "%Y-%m-%d")
    after = day - timedelta(days=int(o.get("window_days", 3)))
    before = day + timedelta(days=1)
    return after.strftime("%Y-%m-%dT00:00:00Z"), before.strftime("%Y-%m-%dT00:00:00Z")


def _who(b: dict) -> str:
    return _fold(b.get("speaker") or b.get("speaker_original") or "") or str(b.get("bite_id"))


def _queries(bite: dict) -> list[str]:
    who = bite.get("speaker_original") or bite.get("speaker") or ""
    src = bite.get("source_channel") or ""
    out = []
    for q in (f"{who} {src}", who):
        q = " ".join(q.split())
        if q and q not in out:
            out.append(q)
    return out


def find_originals(bites: list[dict], date: str, cfg, key: str, post=None, search=None, details=None,
                   stats: dict | None = None, topic: dict | None = None, client=None) -> list[dict]:
    """يعيد قائمة المقاطع بعد استبدال ما وُجد أصله. search/details يُحقنان في الاختبار؛ الحقيقيان من reel_hook_search
    (يحتاجان YOUTUBE_API_KEY، وبلاه لا بحث). كل محاولة تُسجَّل في stats["originals"]."""
    o = _ocfg(cfg)
    stats = stats if stats is not None else {}
    log_rows = stats.setdefault("originals", [])
    if not o.get("enabled") or not key:
        return bites
    if search is None or details is None:
        if not os.environ.get("YOUTUBE_API_KEY", "").strip():
            log.info("الفيديو الأصلي: لا YOUTUBE_API_KEY — يبقى المنقول")
            return bites
        from . import reel_hook_search
        search = search or reel_hook_search.real_yt_search
        details = details or reel_hook_search.real_yt_details
    fixed = (topic or {}).get("auto_editorial")
    if fixed:
        after, before = (stamp.isoformat().replace("+00:00", "Z") for stamp in reel_window.bounds(date))
    else:
        after, before = _window(date, cfg)
    cap, tried = int(o.get("max_per_topic", 4)), 0
    tries = max(1, int(o.get("max_tries", 1)))
    taken = {(b.get("video_id"), b.get("bite_id")) for b in bites}
    # كل ظهور للمتحدث في موضوعنا نقلٌ لا أصل، ومتحدث بُحث له مرة لا يُبحث له ثانية (التصريح نفسه في قنوات عدة)
    relays: dict[str, dict] = {}
    for b in bites:
        relays.setdefault(_who(b), {})[b.get("video_id")] = b.get("channel", "")
    asked: set[str] = set()
    # ريلا 13/11: الكلام الذي يقرؤه غير صاحبه يُترك إن لم يوجد أصله، فيُبحث له أولًا قبل أن يستنفد السقف غيرُه؛ ثم المنقول ثم الطرف
    # والمدبلج مع المقروء أولًا: كلاهما ليس صوت صاحبه
    prio = {"read": 0, "other_channel": 1}
    from .gemini_bites import unseen
    order = sorted(range(len(bites)), key=lambda k: prio.get("read" if unseen(bites[k]) or dubbed(bites[k])
                                                             else bites[k].get("setting"), 2))
    res: dict[int, dict] = {}
    for idx in order:
        b = bites[idx]
        actor_only = b.get("setting") != "other_channel"
        if not is_target(b, cfg) or tried >= cap or (actor_only and _who(b) in asked):
            res[idx] = b
            continue
        tried += 1
        if actor_only:
            asked.add(_who(b))
        row = {"bite_id": b.get("bite_id"), "source_channel": b.get("source_channel", ""), "found": False}
        try:
            results: list[dict] = []
            queries = list(dict.fromkeys([*search_queries(b, topic, cfg, client), *_queries(b)]))
            row["queries"] = queries
            for q in queries:
                results += search(q, after, before, int(o.get("max_results", 5)))
                if any(channel_matches(r.get("channel", ""), b.get("source_channel", "")) for r in results):
                    break
            ids = list(dict.fromkeys(r["video_id"] for r in results if r.get("video_id")))
            cands = pick_candidates(results, b, details(ids) if ids else {}, cfg, relays.get(_who(b)))
            if fixed:
                cands = [c for c in cands if reel_window.bite_eligible(c, date)]
            cands = cands[:tries]
            if not cands:
                row["reason"] = "لا مرشّح من قناة المصدر" if b.get("source_channel") else "لا مرشّح"
                log_rows.append(row)
                res[idx] = b
                continue
            new = None
            for cand in cands:
                row["candidate"] = cand["video_id"]
                row.setdefault("candidates", []).append(cand["video_id"])
                code, resp, _sec = gemini.generate(build_request(cand, b, cfg), o.get("model", "gemini-3.8-flash"), key,
                                                   post=post)
                if code != 200:
                    row["reason"] = f"Gemini HTTP {code}"
                    continue
                data, finish, usage = _read(resp)
                cost = gemini.cost_usd(usage, cfg.path("youtube.meta_topics.qa.gemini.price_per_mtok") or {})
                stats["gemini_cost"] = round(stats.get("gemini_cost", 0.0) + cost, 4)
                from . import costs
                costs.add("gemini", cost)
                if data is None:
                    row["reason"] = f"لا ناتج مقبول ({finish})"
                    continue
                got, why = decide(data, b, cand, cfg)
                row["reason"] = why
                if got and (got["video_id"], got["bite_id"]) not in taken:
                    new = got
                    break
            if new:
                row.update(found=True, video_id=new["video_id"], channel=new["channel"])
                taken.add((new["video_id"], new["bite_id"]))
                res[idx] = new
            else:
                res[idx] = b
        except Exception as exc:  # noqa: BLE001 — مقطع واحد لا يوقف الموضوع
            row["reason"] = f"{type(exc).__name__}: {str(exc)[:100]}"
            log.warning("الفيديو الأصلي %s: %s", b.get("bite_id"), row["reason"])
            res[idx] = b
        log_rows.append(row)
    out = [res[k] for k in range(len(bites))]
    stats["originals_found"] = sum(1 for r in log_rows if r.get("found"))
    return out


def _read(resp: dict) -> tuple[dict | None, str, dict]:
    """read_response يشترط قائمة تحت مفتاح؛ هذا الرد كائن واحد، فيُقرأ هنا بالقاعدة نفسها: المقطوع لا يُقبل."""
    import json
    cands = resp.get("candidates") or []
    finish = (cands[0].get("finishReason") if cands else "") or ""
    usage = resp.get("usageMetadata") or {}
    if not cands or finish == "MAX_TOKENS":
        return None, finish or "no_candidates", usage
    text = "".join(p.get("text", "") for p in (cands[0].get("content") or {}).get("parts") or [] if not p.get("thought"))
    try:
        data = json.loads(text)
    except ValueError:
        return None, f"{finish}:invalid_json", usage
    return (data if isinstance(data, dict) else None), finish, usage
