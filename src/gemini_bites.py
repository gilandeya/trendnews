"""مقاطع موضوع واحد من فيديو يوتيوب بنداء Gemini واحد على رابطه (موافقة صاحب المشروع 6/11 بعد قياس gemini_probe).

السبب: رصيد بروكسي Webshare نفد فتوقفت خطوة الأسئلة (meta_qa) لأنها تجلب نص الفيديو عبره، وGemini يجلب الفيديو بنفسه ويرى
الشريط والوجه ويسمع الصوت في نداء واحد، فميّز المتحدثين في القياس أفضل من سلسلتنا. الناتج بشكل مقاطع `youtube_bites.extract`
نفسه فلا يتغير ما بعده (الأسئلة والاختيار والقضية والسيناريو)؛ والتركيب يضبط المقطع بالكلمات (Q13) من `text_original`.

النموذج يقترح والكود يقرّر: الزمن يُقرأ بـ`gemini.parse_clock`، والمدة والنوع والترجمة على الشاشة والتداخل تُفحص هنا، والاسم الذي
لا يعرف النموذج مصدره (`name_source: unknown`) لا يُكتب.
"""

from __future__ import annotations

import logging

from . import gemini, llm

log = logging.getLogger(__name__)

# guest ضيف من خارج القناة · channel_analyst محلل القناة نفسها · presenter مقدّم/مذيع/محاور · correspondent مراسل القناة · narrator صوت تعليق
SPEAKER_KINDS = ("guest", "channel_analyst", "presenter", "correspondent", "narrator")

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "speakers": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "name_ar": {"type": "STRING"}, "name_original": {"type": "STRING"}, "role": {"type": "STRING"},
            "is_host": {"type": "BOOLEAN"},
            "name_source": {"type": "STRING", "enum": ["chyron", "introduced", "addressed", "unknown"]}},
            "required": ["name_ar", "is_host", "name_source"]}},
        "bites": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "start": {"type": "STRING"}, "end": {"type": "STRING"}, "speaker": {"type": "STRING"},
            "type": {"type": "STRING", "enum": ["opinion", "forecast", "fact", "report"]},
            "summary_ar": {"type": "STRING"}, "answers": {"type": "STRING"},
            "text_original": {"type": "STRING"}, "text_ar": {"type": "STRING"},
            "first_words": {"type": "STRING"}, "last_words": {"type": "STRING"},
            "voice": {"type": "STRING", "enum": ["actor", "analyst"]},
            # ريلا 13/11: الحقول الثلاثة الأولى في التعليمات منذ قضية 1856 ولم تكن في المخطط، والمخرج المقيَّد بمخطط لا يعيد غير
            # خصائصه، فكان كل مقطع «studio» بصوت أصلي: لم يُبحث عن أصل منقول قط، وتصريح رضائي الذي قرأه مقدّم BBC Persian بدا كلامه
            "audio": {"type": "STRING", "enum": ["original", "dubbed_ar", "dubbed_other"]},
            "setting": {"type": "STRING", "enum": ["studio", "external", "other_channel"]},
            "source_channel": {"type": "STRING"},
            # own = صاحب الكلام يُرى ويُسمع بصوته؛ read = يقرؤه غيره أو يرويه (مقدّم يقرأ تصريحًا، صوت راوٍ فوق صورته)
            "delivery": {"type": "STRING", "enum": ["own", "read"]},
            # قضية 1904: إجابات الأسئلة للضيوف والمحللين وحدهم. من يدير الحوار أو يقرأ الخبر أو ينقله موظفًا في القناة ليس محللًا،
            # والحكم لمن يرى الحلقة (النموذج) لا لكلمات الصفة: «مراسل صحيفة كذا» ضيفٌ في برنامج قناة أخرى
            "speaker_kind": {"type": "STRING", "enum": list(SPEAKER_KINDS)},
            # ريل 8f6a0649b60c: صوت شي جين بينغ والكاميرا على بوتين فقُصّ وجه بوتين تحت اسمه. هل يُرى صاحب الكلام وهو يتكلم؟
            # مطلوب (القضية 1991): اختياريًا أغفله Gemini فعُرض مقطع سوليفان والكاميرا على غيره، ثم حذفه التركيب بعد اختياره
            "speaker_on_screen": {"type": "STRING", "enum": ["most", "partly", "none"]}},
            "required": ["start", "end", "speaker", "type", "summary_ar", "text_original", "text_ar", "setting", "delivery",
                         "speaker_kind", "speaker_on_screen"]}},
    },
    "required": ["speakers", "bites"],
}


def _gcfg(cfg) -> dict:
    return cfg.path("youtube.meta_topics.qa.gemini") or {}


def build_request(video_id: str, topic: str, meta: dict, cfg, duration: float | None = None) -> dict:
    """بلا temperature عمدًا (قاعدة المشروع). العنوان والوصف في الرسالة لأنهما يعرّفان الضيوف غالبًا، والحدث المطلوب يحصر المقاطع."""
    g = _gcfg(cfg)
    lines = [f"الحدث المطلوب: {topic}"]
    if meta.get("title"):
        lines.append(f"عنوان الفيديو: {meta['title']}")
    if meta.get("description"):
        lines.append(f"وصف الفيديو: {str(meta['description'])[:1500]}")
    lines.append("استخرج المقاطع بحسب التعليمات.")
    return {
        "system_instruction": {"parts": [{"text": llm.with_notes(g.get("system", ""), cfg)}]},
        "contents": [{"role": "user", "parts": [gemini.video_part(video_id, g.get("max_minutes", 0), duration),
                                                {"text": "\n".join(lines)}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                             "mediaResolution": g.get("media_resolution", "MEDIA_RESOLUTION_LOW"),
                             "maxOutputTokens": int(g.get("max_output_tokens") or 65536)},
    }


def to_bites(data: dict, video_id: str, topic: str, cfg, duration: float | None = None) -> tuple[list[dict], list[dict]]:
    """(المقاطع المقبولة بشكل youtube_bites، المرفوضة بسببها). دالة خالصة."""
    from . import youtube_bites
    g = _gcfg(cfg)
    lo = float(g.get("min_seconds", 8))
    hi = float(cfg.path("youtube.bites.end_check.complete_max_seconds", 40))
    people = {}
    for s in data.get("speakers") or []:
        if isinstance(s, dict) and s.get("name_ar"):
            people[str(s["name_ar"]).strip()] = s
    raw = []
    for i, b in enumerate(data.get("bites") or []):
        if not isinstance(b, dict):
            continue
        t0, t1 = gemini.parse_clock(b.get("start"), duration), gemini.parse_clock(b.get("end"), duration)
        raw.append((t0 if t0 is not None else -1, i, b, t0, t1))
    ok, bad, last_end = [], [], -1.0
    for _k, i, b, t0, t1 in sorted(raw, key=lambda r: (r[0], r[1])):
        if t0 is None or t1 is None or t1 <= t0:
            bad.append({"index": i, "reason": "زمن غير صالح"})
            continue
        dur = t1 - t0
        if dur < lo or dur > hi:
            bad.append({"index": i, "reason": f"المدة {dur:.0f} ث خارج [{lo:g}، {hi:g}]"})
            continue
        if duration and t1 > float(duration) + 1:
            bad.append({"index": i, "reason": "بعد نهاية الفيديو"})
            continue
        kind = str(b.get("type") or "")
        if kind not in youtube_bites.VALID_TYPES:
            bad.append({"index": i, "reason": f"نوع غير معروف: {kind or '—'}"})
            continue
        text_ar = " ".join(str(b.get("text_ar") or "").split())
        original = " ".join(str(b.get("text_original") or "").split())
        if not original:
            bad.append({"index": i, "reason": "كلام بلا نص أصلي"})
            continue
        if not youtube_bites.screen_text_ok(text_ar, cfg):
            bad.append({"index": i, "reason": "الترجمة لا تصلح للشاشة"})
            continue
        if t0 < last_end:
            bad.append({"index": i, "reason": "يتداخل مع مقطع قبله"})
            continue
        # الحقل audio_track لا audio: audio سجل تفريغ الصوت (bite_audio) على المقطع نفسه
        # قضية 1856: صوت مدبلج بلغة غير العربية لا يُعرض (المشاهد يسمع المترجم لا المتحدث، والترجمة المكتوبة لا تطابق ما يُسمع)
        audio = str(b.get("audio") or "original")
        # ريل 68c94cc15e39: تصريح طرف في الحدث بدبلجة تركية (بوتين في هابر ترك) مادة سياق: يُبقى ليُبحث عن أصله بصوته
        # (meta_original)، وإن لم يوجد يُعرض المدبلج (قرار صاحب المشروع). إجابات المحللين المدبلجة تُرفض كما كانت
        keep_dub = audio == "dubbed_other" and g.get("keep_dubbed_actors", True) and str(b.get("voice") or "") == "actor"
        if audio in (g.get("reject_audio") or []) and not keep_dub:
            bad.append({"index": i, "reason": "ترجمة صوتية بلغة غير العربية فوق المتحدث"})
            continue
        # ريل 1890: مقطع مدبلج بالعربية كُتب كلامه بالإنجليزية (ما تحت الدبلجة) فلم يطابق المسموعَ شيء (0.0) وحُذف في التركيب وسقط
        # سؤاله. المدبلج بالعربية يُقبل فقط إن كان text_original عربيًا (ما يُسمع فعلًا)، وإلا فلا نص نطابق به الصوت ولا نعرض به الكلام
        if audio == "dubbed_ar" and g.get("dubbed_ar_needs_arabic", True) and not youtube_bites.is_arabic_text(original, cfg):
            bad.append({"index": i, "reason": "مدبلج بالعربية ونصه الأصلي ليس ما يُسمع"})
            continue
        setting = str(b.get("setting") or "")
        # «حصري للقناة» يُبنى على حكم النموذج وحده (13/11): مقطع بلا إطار معروف لا يُنسب إلى القناة في السياق
        setting_known = setting in ("studio", "external", "other_channel")
        if not setting_known:
            setting = "studio"
        name = " ".join(str(b.get("speaker") or "").split())
        rec = people.get(name, {})
        # اسم لا يعرف النموذج من أين جاء لا يُكتب تحت وجه: يُحسم بالشريط والخريطة في التركيب كأي متكلم مجهول
        known = rec.get("name_source") in ("chyron", "introduced", "addressed")
        speaker, speaker_orig = youtube_bites._arabic_speaker(
            {"speaker": name if known else "", "speaker_original": rec.get("name_original", "")}, cfg)
        # المقدّم مقدّمٌ في كل مقاطعه (حكم قائمة المتحدثين يغلب حكم المقطع)؛ قيمة خارج القائمة أو غائبة ← فارغ (لا حكم)
        who_kind = str(b.get("speaker_kind") or "")
        who_kind = "presenter" if rec.get("is_host") else (who_kind if who_kind in SPEAKER_KINDS else "")
        last_end = t1
        ok.append({"bite_id": f"{video_id}:g{int(t0)}", "start": round(t0, 1), "end": round(t1, 1),
                   "seconds": round(dur, 1), "first_words": str(b.get("first_words") or ""),
                   "last_words": str(b.get("last_words") or ""), "speaker": speaker, "speaker_original": speaker_orig,
                   "speaker_role": " ".join(str(rec.get("role") or "").split()), "is_host": bool(rec.get("is_host")),
                   "speaker_kind": who_kind,
                   "name_source": rec.get("name_source") or "unknown", "type": kind, "event_hint": topic,
                   "summary_ar": " ".join(str(b.get("summary_ar") or "").split()), "text_ar": text_ar,
                   "answers": " ".join(str(b.get("answers") or "").split()), "text_original": original,
                   "source": "gemini", "audio_track": audio, "setting": setting,
                   "setting_source": "model" if setting_known else "",
                   "source_channel": " ".join(str(b.get("source_channel") or "").split()),
                   # طرف في الحدث يتكلم عنه (مسؤول، نائب، متحدث رسمي) أم محلل يعلّق عليه: الأول مادة السياق لا إجابة سؤال (12/11)
                   "voice": "actor" if str(b.get("voice") or "") == "actor" else "analyst",
                   "delivery": "read" if str(b.get("delivery") or "") == "read" else "own",
                   # غائب أو قيمة خارج القائمة ← فارغ (لا حكم، فلا يُعامل كأنه لا يُرى)
                   "on_screen": str(b.get("speaker_on_screen") or "") if str(b.get("speaker_on_screen") or "")
                   in ("most", "partly", "none") else ""})
    return ok, bad


class _HttpError(Exception):
    """عطل HTTP من Gemini: نصه هو خطأ الفيديو كما كان قبل التقسيم."""


def _ask(body: dict, cfg, key: str, post, out: dict) -> tuple[dict | None, str, bool]:
    """نداء Gemini واحد يُضاف زمنه وكلفته إلى out. يعيد (الناتج أو None، سبب التوقف، محجوب؟). عطل HTTP يرفع _HttpError."""
    from . import costs
    g = _gcfg(cfg)
    code, resp, seconds = gemini.generate(body, g.get("model", "gemini-3.8-flash"), key, post=post)
    out["seconds"] = round(out["seconds"] + seconds, 1)
    if code != 200:
        raise _HttpError(f"Gemini HTTP {code}: {resp}"[:200])
    data, finish, usage = gemini.read_response(resp, "bites")
    cost = gemini.cost_usd(usage, g.get("price_per_mtok") or {})
    out.update(finish=finish, usage=usage, cost=round(out["cost"] + cost, 4))
    costs.add("gemini", cost)   # الرد المرفوض مدفوع أيضًا، فيُحسب قبل فحصه
    return data, finish, bool(gemini.blocked_reason(resp))


def split_windows(duration: float, minutes: float, cap_minutes: float = 0) -> list[tuple[int, int]]:
    """نوافذ متتالية بطول minutes تغطي الفيديو (حتى cap_minutes إن وُجد). دالة خالصة."""
    end = float(duration or 0)
    if cap_minutes:
        end = min(end, float(cap_minutes) * 60) if end else float(cap_minutes) * 60
    step = max(60, int(float(minutes or 0) * 60))
    out, t = [], 0
    while t < end:
        out.append((t, int(min(end, t + step))))
        t += step
    return out


def absolute_time(value, start: float, end: float, duration: float | None = None) -> float | None:
    """زمن مقطع من نافذة: داخل [start، end] بهامش ← كما هو (Gemini كتبه من أول الفيديو)، وإلا إن وقع بعد إزاحته بـstart
    داخلها ← نسبي إلى النافذة فيُزاح. النوافذ متساوية الطول تبدأ من الصفر، فلا التباس إلا في الأولى (والإزاحة فيها صفر)."""
    t = gemini.parse_clock(value, duration)
    if t is None:
        return None
    slack = 2.0
    if start - slack <= t <= end + slack:
        return t
    if start - slack <= t + start <= end + slack:
        return t + start
    return t


def _split_extract(video_id: str, topic: str, meta: dict, cfg, key: str, post, out: dict, duration) -> dict | None:
    """القضية 2121: حلقة CNN Türk حجبها Gemini (finishReason SAFETY بلا فئة) حتى بعتبات BLOCK_NONE والإعادة، فالحجب غير قابل للضبط
    ويقع على ما في الحلقة لا على صياغة الرد. ما يحجبه جزء من الحلقة لا يُسقط الحلقة كلها: تُرسل نوافذ متتالية (`gemini_safety.split`)
    ونافذة بقيت محجوبة تُقسم نصفين مرة، والمحجوب منها يُترك وحده. يعيد ناتجًا موحّدًا (أزمنته بثواني الفيديو) أو None."""
    sp = (cfg.path("gemini_safety.split") if hasattr(cfg, "path") else None) or {}
    if not sp.get("enabled") or not duration:
        return None
    g = _gcfg(cfg)
    queue = [(a, b, 0) for a, b in split_windows(duration, sp.get("minutes", 6), g.get("max_minutes", 0))]
    speakers, bites, log_rows = {}, [], []
    while queue:
        a, b, depth = queue.pop(0)
        body = build_request(video_id, topic, meta, cfg, duration)
        part = body["contents"][0]["parts"][0]
        part["video_metadata"] = {"start_offset": f"{a}s", "end_offset": f"{b}s"}
        body["contents"][0]["parts"][1]["text"] += "\n" + str(sp.get("note", "")).format(start=_clock(a), end=_clock(b))
        data, finish, blocked = _ask(body, cfg, key, post, out)
        if data is None and blocked and depth < int(sp.get("max_depth", 1)) and b - a >= 120:
            mid = (a + b) // 2
            queue[:0] = [(a, mid, depth + 1), (mid, b, depth + 1)]
            log_rows.append({"from": a, "to": b, "result": "split"})
            continue
        log_rows.append({"from": a, "to": b, "result": "ok" if data is not None else ("blocked" if blocked else finish)})
        if data is None:
            continue
        for s in data.get("speakers") or []:
            if isinstance(s, dict) and s.get("name_ar"):
                speakers.setdefault(str(s["name_ar"]).strip(), s)
        for bt in data.get("bites") or []:
            if isinstance(bt, dict):
                bites.append({**bt, "start": absolute_time(bt.get("start"), a, b, duration),
                              "end": absolute_time(bt.get("end"), a, b, duration)})
    out["split"] = log_rows
    if not any(r["result"] == "ok" for r in log_rows):
        return None
    return {"speakers": list(speakers.values()), "bites": bites}


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def extract(video_id: str, topic: str, meta: dict, cfg, key: str, post=None) -> dict:
    """{bites, rejected, error, finish, usage, cost, seconds}. لا يرفع: العطل في error ويمضي الموضوع بالفيديوهات الأخرى."""
    duration = meta.get("duration_seconds")
    out = {"bites": [], "rejected": [], "error": "", "finish": "", "usage": {}, "cost": 0.0, "seconds": 0.0}
    try:
        body = build_request(video_id, topic, meta, cfg, duration)
        # قضية 2121: حجب الأمان قد يقع على صياغة رد بعينها لا على الفيديو، فيُعاد الطلب نفسه حتى `gemini_safety.retries` مرة
        retries = int((cfg.path("gemini_safety.retries") if hasattr(cfg, "path") else 0) or 0)
        for attempt in range(retries + 1):
            data, finish, blocked = _ask(body, cfg, key, post, out)
            if data is not None or not blocked:
                break
        if attempt:
            out["blocked_retries"] = attempt
        if data is None and blocked:
            data = _split_extract(video_id, topic, meta, cfg, key, post, out, duration)
            if data is None:
                out["error"] = (f"Gemini: حجبه مرشّح الأمان ({finish})"
                                + (" حتى بعد تقسيمه" if out.get("split") else ""))
                return out
        elif data is None:
            out["error"] = f"Gemini: لا ناتج مقبول ({finish})"
            return out
        out["bites"], out["rejected"] = to_bites(data, video_id, topic, cfg, duration)
    except _HttpError as exc:
        out["error"] = str(exc)[:200]
    except Exception as exc:  # noqa: BLE001 — فيديو واحد لا يوقف الموضوع
        out["error"] = f"Gemini {type(exc).__name__}: {str(exc)[:150]}"
        log.warning("مقاطع Gemini %s: %s", video_id, out["error"])
    return out


def unseen(b: dict) -> bool:
    """صاحب الكلام لا يُرى وهو يقوله: يقرؤه غيره (delivery read)، أو صوته والكاميرا على غيره (on_screen none، ريل
    8f6a0649b60c). كلاهما يُبحث له عن ظهور صاحبه بصوته، وما لم يوجد له أصل يُترك (قصّ الوجه المتكلم يضع اسمه تحت وجه غيره)."""
    return b.get("delivery") == "read" or b.get("on_screen") == "none"
