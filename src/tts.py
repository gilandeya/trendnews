"""صوت Google Cloud TTS لعينات الريل (Issue #1347، R3a). قياس فقط حتى الآن.

المفتاح من GOOGLE_TTS_API_KEY في الترويسة X-Goog-Api-Key لا في الرابط، ولا يُطبع ولا يُسجَّل:
الرابط يظهر في سجلات الأخطاء والاستثناءات، والترويسة لا تظهر فيها.
"""
from __future__ import annotations

import base64
import logging
import os
import re

import requests

from . import reel_audio_cache

log = logging.getLogger("trendnews.tts")

URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
KEY_VAR = "GOOGLE_TTS_API_KEY"
TIMEOUT = 60


def _post(url: str, headers: dict, body: dict, timeout: int) -> dict:
    resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def synthesize(text: str, voice: str, cfg) -> dict:
    """{ok, audio, chars} عند النجاح، {ok: False, skipped: "no_key"} بلا مفتاح (بلا طلب ولا خطأ)،
    {ok: False, error} عند فشل الطلب."""
    key = os.environ.get(KEY_VAR)
    if not key:
        return {"ok": False, "skipped": "no_key"}
    body = {"input": {"text": text},
            "voice": {"languageCode": "ar-XA", "name": voice},
            "audioConfig": {"audioEncoding": "MP3"}}
    try:
        data = _post(URL, {"X-Goog-Api-Key": key, "Content-Type": "application/json"}, body, TIMEOUT)
        audio = base64.b64decode(data.get("audioContent") or "")
    except Exception as exc:  # noqa: BLE001 -- فشل صوت لا يوقف بقية العينات
        return {"ok": False, "error": str(exc).replace(key, "***")[:200]}
    if not audio:
        return {"ok": False, "error": "استجابة بلا صوت"}
    from . import costs
    costs.add("tts", estimate_cost(len(text), voice, cfg))   # كلفة الريل (costs): Google تسعّر بالحروف
    return {"ok": True, "audio": audio, "chars": len(text)}


# ───────────── ElevenLabs أولًا ما دام فيه رصيد، ثم Google (طلب صاحب المشروع 12/11) ─────────────

EL_API = "https://api.elevenlabs.io/v1"
EL_KEY_VAR = "ELEVENLABS_API_KEY"


def _el_cfg(cfg) -> dict:
    return cfg.path("reel.tts.elevenlabs") or {}


def _el_get(url: str, headers: dict, timeout: int) -> dict:
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _el_post(url: str, headers: dict, body: dict, timeout: int) -> bytes:
    resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}: {(resp.text or '')[:150]}")
    return resp.content


EL_BALANCE_ERROR: dict = {}   # سبب تعذّر قراءة الرصيد في هذه العملية (القضية 2116: سطر التركيب قال «نحو ? حرف» بلا سبب)


def el_remaining(cfg, key: str, get=None) -> int | None:
    """الحروف الباقية في الاشتراك (character_limit − character_count)؛ None إن تعذّر السؤال (مفتاح بلا صلاحية قراءة المستخدم
    مثلًا)، فيُجرَّب الصوت ويُرجَع إلى Google عند رفضه. السبب يُحفظ في EL_BALANCE_ERROR["why"] (401/403 ← no_permission)."""
    get = get or _el_get
    EL_BALANCE_ERROR.clear()
    try:
        data = get(f"{EL_API}/user/subscription", {"xi-api-key": key}, TIMEOUT)
        return int(data.get("character_limit") or 0) - int(data.get("character_count") or 0)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).replace(key, "***")
        EL_BALANCE_ERROR["why"] = "no_permission" if re.search(r"\b(401|403)\b|permission", msg, re.I) else "error"
        log.info("رصيد ElevenLabs غير معروف: %s", msg[:120])
        return None


def el_synthesize(text: str, voice_id: str, cfg, key: str, post=None, extra: dict | None = None) -> dict:
    """{ok, audio, chars} أو {ok: False, error}. mp3 كصوت Google فلا يتغير ما بعده في التركيب.
    extra يُدمج في جسم الطلب (model_id، previous_text/next_text، voice_settings تُدمج فوق إعدادات الإعداد): أداة قياس الصوت
    (tools/voice_probe.py) تجرّب به صيغًا قبل أن يُعتمد شيء في الإنتاج."""
    e = _el_cfg(cfg)
    post = post or _el_post
    body = {"text": text, "model_id": e.get("model", "eleven_multilingual_v2")}
    if e.get("voice_settings"):
        body["voice_settings"] = dict(e["voice_settings"])
    for k, v in (extra or {}).items():
        if k == "voice_settings" and isinstance(v, dict):
            body["voice_settings"] = {**body.get("voice_settings", {}), **v}
        elif v not in (None, ""):
            body[k] = v
    url = f"{EL_API}/text-to-speech/{voice_id}?output_format={e.get('output_format', 'mp3_44100_128')}"
    try:
        audio = post(url, {"xi-api-key": key, "Content-Type": "application/json"}, body, TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc).replace(key, "***")[:200]}
    if not audio:
        return {"ok": False, "error": "استجابة بلا صوت"}
    from . import costs
    costs.add("tts", len(text) * float(e.get("usd_per_1000_chars", 0)) / 1000)
    return {"ok": True, "audio": audio, "chars": len(text)}


class VoiceSession:
    """مزوّد الصوت لتركيب ريل واحد. يُحسم المزوّد عند أول جملة للريل كله: ElevenLabs إن كان مفعّلًا ومفتاحه موجودًا وباقي رصيده
    ≥ min_credits (كي لا ينفد وسط الريل فيتكلم الراوي بصوتين)، وإلا Google. رفضُ ElevenLabs لاحقًا (نفد الرصيد رغم التقدير، أو عطل)
    ينقل ما بقي من الريل إلى Google، ويُذكر ذلك في تعليق التركيب لأن الصوتين مختلفان. get/post يُحقنان في الاختبار."""

    def __init__(self, cfg, get=None, post=None, google=None):
        self.cfg, self._get, self._post = cfg, get, post
        self._google = google or (lambda text, voice: synthesize(text, voice, cfg))
        self.provider: str | None = None
        self.reason = ""
        self.remaining: int | None = None
        self.el_chars = 0
        self.el_spent = 0
        self.mixed = False
        # صوت ElevenLabs المختار لراوي هذا الريل (script.narrator_voice، تناوب الأصوات 21/11)؛ فارغ ← صوت الجنس كما كان
        self.voice_id = ""
        # صوت كل مشهد في ريل بصوتين متناوبين (reel_script.scene_voices، 21/11): {رقم المشهد: معرّف الصوت}
        self.scene_voice: dict[int, str] = {}
        self._default_voice = ""
        # (الجملة السابقة، التالية) في المشهد نفسه: تُرسل إلى ElevenLabs previous_text/next_text فتتصل نبرة الجمل (21/11)
        self.context: tuple[str, str] = ("", "")

    def _decide(self) -> None:
        e = _el_cfg(self.cfg)
        key = os.environ.get(EL_KEY_VAR, "").strip()
        self.provider = "google"
        if not e.get("enabled"):
            return
        if not key:
            self.reason = "no_key"
            return
        self.remaining = el_remaining(self.cfg, key, self._get)
        if self.remaining is not None and self.remaining < int(e.get("min_credits", 3000)):
            self.reason = "credits"
            return
        self.provider = "elevenlabs"

    def _el_voice(self, voice: str) -> str:
        """صوت راوي الريل المحفوظ في السيناريو، وإلا: صوت Google للراوي ← جنسه في narrator_voices ← صوت ElevenLabs لذلك الجنس."""
        if self.voice_id:
            return self.voice_id
        narr = self.cfg.path("reel.tts.narrator_voices") or {}
        gender = next((g for g, v in narr.items() if v == voice), "female")
        return str((_el_cfg(self.cfg).get("voices") or {}).get(gender) or "")

    def use_scene(self, tag: str) -> None:
        """يختار صوت المشهد من وسمه («s03» أو «s03l» لـ«برأيك..» في الختام، فتبقى معه بصوت سؤالها). مشهد خارج الجدول ←
        الصوت الافتراضي للريل."""
        if not self.scene_voice:
            return
        if not self._default_voice:
            self._default_voice = self.voice_id
        m = re.match(r"s(\d+)", tag or "")
        self.voice_id = self.scene_voice.get(int(m.group(1)), self._default_voice) if m else self._default_voice

    def multilingual(self) -> bool:
        """هل يقرأ مزوّد هذا الريل الحروف اللاتينية بنطقها؟ (ريل 1913) يُحسم المزوّد هنا إن لم يُحسم بعد، كما يُحسم عند أول
        جملة. أصوات Google العربية تتعثر في النص اللاتيني فتبقى الأسماء عندها بالعربية."""
        if self.provider is None:
            self._decide()
        return self.provider in (self.cfg.path("reel.tts.latin_names.providers") or [])

    def synthesize(self, text: str, voice: str) -> dict:
        if self.provider is None:
            self._decide()
        if self.provider == "elevenlabs":
            vid = self._el_voice(voice)
            extra = None
            if _el_cfg(self.cfg).get("sentence_context") and any(self.context):
                extra = {"previous_text": self.context[0], "next_text": self.context[1]}
            if vid:
                settings = _el_cfg(self.cfg)
                request = {"text": text, "voice": vid, "context": extra, "model": settings.get("model"),
                           "format": settings.get("output_format"), "settings": settings.get("voice_settings")}
                res = reel_audio_cache.synthesize(
                    "elevenlabs", request,
                    lambda: el_synthesize(text, vid, self.cfg, os.environ.get(EL_KEY_VAR, "").strip(), self._post, extra))
            else:
                res = {"ok": False, "error": "لا صوت ElevenLabs لهذا الجنس في الإعداد"}
            if res.get("ok"):
                self.el_chars += len(text)
                if not res.get("cached"):
                    self.el_spent += len(text)
                return res
            log.warning("ElevenLabs رفض الجملة، يُكمل الريل بصوت Google: %s", res.get("error"))
            self.mixed = self.el_chars > 0
            self.provider, self.reason = "google", "error:" + str(res.get("error") or "")[:100]
        return reel_audio_cache.synthesize("google", {"text": text, "voice": voice},
                                           lambda: self._google(text, voice))

    def note(self) -> str:
        """سطر تعليق التركيب: المزوّد الذي نطق الريل ولماذا. فارغ إن لم يُنطق شيء أو كان ElevenLabs مطفأً."""
        t = _el_cfg(self.cfg).get("texts") or {}
        if self.provider is None or not _el_cfg(self.cfg).get("enabled"):
            return ""
        if self.mixed:
            return t.get("mixed", "⚠️ الصوت: بدأ بـElevenLabs ثم أكمل بـGoogle ({reason}) — صوتان مختلفان").format(reason=self.reason)
        if self.provider == "elevenlabs":
            if self.remaining is None:
                # القضية 2116: «نحو ? حرف» لا يقول شيئًا؛ السبب الأشيع مفتاح بلا صلاحية قراءة الاشتراك (user_read)
                why = (t.get("balance_reasons") or {}).get(EL_BALANCE_ERROR.get("why", "error"), "")
                return t.get("used_unknown", "🎙️ الصوت: ElevenLabs (الرصيد غير معروف: {why})").format(why=why, chars=self.el_chars)
            return t.get("used", "🎙️ الصوت: ElevenLabs (باقي الرصيد نحو {left} حرف)").format(
                left=str(self.remaining - self.el_spent))
        why = (t.get("reasons") or {}).get(self.reason.split(":")[0], self.reason)
        return t.get("fallback", "🎙️ الصوت: Google ({reason})").format(reason=why)


def estimate_cost(chars: int, voice: str, cfg) -> float:
    prices = cfg.path("reel.tts.price_per_million") or {}
    family = "chirp3_hd" if "Chirp3-HD" in voice else "wavenet"
    return chars * float(prices.get(family, 0)) / 1_000_000


def all_voices(cfg) -> list[tuple[str, str]]:
    """(الجنس، الصوت) لكل أصوات الإعداد."""
    voices = cfg.path("reel.tts.voices") or {}
    return [(gender, v) for gender in ("female", "male") for v in voices.get(gender, [])]


# ───────────────────────────── التشكيل (Issue #1375، R3a-3) ─────────────────────────────

_TASHKEEL_RE = re.compile("[ً-ْٰـ]")
DIACRITIZE_WARNING = "تعذّر التشكيل: غيّر النموذج النص"
DIACRITIZE_PARTIAL = "تشكيل جزئي: غيّر النموذج بعض الكلمات فبقيت بلا تشكيل"
DIACRITIZE_TOOL = {
    "name": "report_diacritized",
    "description": "النص العربي نفسه مشكولًا",
    "input_schema": {"type": "object", "properties": {
        "text": {"type": "string"},
        "proper_nouns": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "foreign": {"type": "boolean"}, "latin": {"type": "string"},
            "kind": {"type": "string", "enum": ["person", "place", "organization", "channel", "other"]}},
            "required": ["text", "foreign", "kind"]}},
        "numbers": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "spoken": {"type": "string"}}, "required": ["text", "spoken"]}}},
        "required": ["text"]},
}

_LATIN_RE = re.compile("[A-Za-z]")
_ARABIC_RE = re.compile("[ء-ي]")


def strip_tashkeel(text: str) -> str:
    """بلا حركات ولا تطويل وبمسافات موحَّدة: أساس الحارس الحرفي لما يعيده النموذج."""
    return " ".join(_TASHKEEL_RE.sub("", text or "").split())


def _client():
    from anthropic import Anthropic
    from .config import env
    return Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))


def _diacritize_once(text: str, dcfg: dict, client, reason: str | None) -> tuple[str, list]:
    from .writer import record_usage
    prompt = text if not reason else f"{text}\n\nرُفضت المحاولة السابقة لهذا السبب: {reason} — صحّحه."
    model = dcfg.get("model", "claude-sonnet-5")
    from .llm import send
    resp = send(
        client, model=model, max_tokens=int(dcfg.get("max_tokens", 4000)), system=dcfg.get("system", ""),
        tools=[DIACRITIZE_TOOL], tool_choice={"type": "tool", "name": "report_diacritized"},
        messages=[{"role": "user", "content": prompt}])
    record_usage(resp, model)
    data = next((b.input for b in resp.content if getattr(b, "type", "") == "tool_use"), None) or {}
    nouns = [n for n in (data.get("proper_nouns") or []) if isinstance(n, dict) and isinstance(n.get("text"), str)]
    # الأرقام تُحمل مع الأعلام (kind: number) كي لا يتغير شكل ما يعيده diacritize_full لكل مستدعيه
    nouns += [{"text": str(n["text"]).strip(), "spoken": str(n["spoken"]).strip(), "kind": "number"}
              for n in (data.get("numbers") or []) if isinstance(n, dict) and n.get("text") and n.get("spoken")]
    return str(data.get("text") or ""), nouns


def diacritize_full(text: str, cfg, client=None) -> tuple[str, str | None, list]:
    """(النص المشكول، تنبيه أو None، الأعلام [{text, foreign}]). الحارس في الكود لا في النموذج: ما عدا الحركات يجب أن
    يطابق الأصل حرفيًا، وإلا إعادة واحدة بذكر السبب ثم الأصل بلا تشكيل مع تنبيه. فشل التشكيل يُبقي الأعلام فارغة.
    لا يرفع أبدًا."""
    dcfg = cfg.path("reel.tts.diacritize") or {}
    if not dcfg.get("enabled") or not text:
        return text, None, []
    want = strip_tashkeel(text)
    reason = None
    out, nouns = "", []
    try:
        client = client or _client()
        for _ in range(2):
            out, nouns = _diacritize_once(text, dcfg, client, reason)
            if strip_tashkeel(out) == want:
                fixed = fix_tashkeel(text, out, dcfg)
                return review_tashkeel(fixed, dcfg, client), None, nouns
            reason = "الناتج بعد حذف الحركات لا يطابق الأصل حرفيًا (حرف مغيَّر أو كلمة مضافة/محذوفة)"
        # ريل a69df7faf228 (9/12): مشهدان من ستة قُرئا بلا تشكيل لأن النموذج غيّر حرفًا أو كلمة في المحاولتين فرُمي التشكيل كله.
        # الكلمات التي بقيت حروفها كما هي تأخذ تشكيلها، والمغيَّرة وحدها تبقى كما كتبها الكاتب (salvage_tashkeel)
        salvaged, share = salvage_tashkeel(text, out)
        if salvaged and share >= float(dcfg.get("salvage_min_share", 1.1)):
            fixed = fix_tashkeel(text, salvaged, dcfg)
            return review_tashkeel(fixed, dcfg, client), f"{DIACRITIZE_PARTIAL} ({round(share * 100)}%)", nouns
    except Exception as exc:  # noqa: BLE001 -- عطل التشكيل لا يوقف القياس
        log.warning("تشكيل: %s", str(exc)[:200])
    return text, DIACRITIZE_WARNING, []


def salvage_tashkeel(src: str, out: str) -> tuple[str, float]:
    """(دالة خالصة) تشكيل جزئي لنص غيّر النموذج بعض كلماته: كلمات الأصل بترتيبها، وكل كلمة بقيت حروفها في الناتج بلا تغيير (بمحاذاة
    SequenceMatcher على الكلمات بلا حركات) تأخذ تشكيل الناتج، والباقي كما كتبه الكاتب. يعيد (النص، نسبة الكلمات المشكولة)؛ بلا ناتج ←
    ("", 0). حروف النص المعاد هي حروف الأصل دائمًا، فلا يغيّر مولّد الصوت كلمة واحدة."""
    import difflib
    sw, ow = (src or "").split(), (out or "").split()
    if not sw or not ow:
        return "", 0.0
    a, b = [strip_tashkeel(w) for w in sw], [strip_tashkeel(w) for w in ow]
    res, matched = list(sw), 0
    for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                res[i1 + k] = ow[j1 + k]
                matched += 1
    return " ".join(res), matched / len(sw)


# ─────────── المصحح: مراجعة ثانية لقراءة كل كلمة بمعناها (ريل برج الفيصلية، 8/12) ───────────
#
# الحادثة: «والبرج افتتح عام 2000 ومعلم بارز» قُرئت «افْتَتَحَ» (المبني للمعلوم، والبرج لا يفتتح شيئًا) و«مُعَلِّمٌ» (المدرّس) بدل
# «افْتُتِحَ» و«مَعْلَمٌ». نداء التشكيل يشكّل النص كله دفعة واحدة ويخطئ في الكلمة التي لها رسمان بمعنيين؛ الحارس الحرفي لا يرى ذلك
# لأن الحروف لم تتغير. المصحح نداء ثانٍ بنموذج أقوى يقرأ النص المشكول ويسأل لكل كلمة سؤالًا واحدًا: هل هذه القراءة هي المعنى في
# هذا الموضع؟ يعيد التصحيحات وحدها بأرقام الكلمات، والكود لا يقبل تصحيحًا يغيّر حرفًا من الكلمة (الحروف نفسها بحركات أخرى).
REVIEW_TOOL = {
    "name": "report_tashkeel_fixes",
    "description": "الكلمات التي شُكّلت بقراءة لا يحتملها معنى الجملة، وتشكيلها الصحيح",
    "input_schema": {"type": "object", "properties": {
        "fixes": {"type": "array", "items": {"type": "object", "properties": {
            "n": {"type": "integer"}, "word": {"type": "string"}, "fixed": {"type": "string"}, "why": {"type": "string"}},
            "required": ["n", "fixed"]}}},
        "required": ["fixes"]},
}


def numbered_words(text: str) -> str:
    """(دالة خالصة) الكلمات مرقّمة «[n] كلمة» بترتيبها في النص المفصول بالمسافات؛ أساس ما يعيده المصحح."""
    return " ".join(f"[{k}] {w}" for k, w in enumerate((text or "").split(" "), 1))


def apply_tashkeel_fixes(text: str, fixes, dcfg: dict | None = None) -> tuple[str, list]:
    """(دالة خالصة) يطبّق تصحيحات المصحح على النص المشكول: التصحيح يُقبل إن كان رقمه في النص وحروفه بلا حركات هي حروف الكلمة
    نفسها (لا حرف مغيَّر ولا مضاف، فالمعروض والمنطوق كلمة واحدة)؛ غير ذلك يُترك. يعيد (النص، [ما طُبّق {n، من، إلى، why}])."""
    words = (text or "").split(" ")
    applied = []
    for f in fixes or []:
        if not isinstance(f, dict):
            continue
        try:
            n = int(f.get("n"))
        except (TypeError, ValueError):
            continue
        new = str(f.get("fixed") or "").strip()
        if not (1 <= n <= len(words)) or not new or " " in new:
            continue
        old = words[n - 1]
        if strip_tashkeel(new) != strip_tashkeel(old) or new == old:
            continue
        words[n - 1] = new
        applied.append({"n": n, "from": old, "to": new, "why": str(f.get("why") or "")[:120]})
    return " ".join(words), applied


# آخر ما صحّحه المصحح في هذه العملية (للتعليق والاختبار)؛ حالة عامة لأن diacritize_full تعيد شكلًا ثابتًا لكل مستدعيها
REVIEW_LOG: list = []


def review_tashkeel(text: str, dcfg: dict, client) -> str:
    """المصحح (review): نداء ثانٍ على النص المشكول. معطّل أو بلا نص أو عطل أو رد مقطوع ← النص كما هو. لا يرفع أبدًا."""
    rcfg = dcfg.get("review") or {}
    if not rcfg.get("enabled") or not text or client is None:
        return text
    try:
        from .writer import record_usage
        model = rcfg.get("model", "claude-opus-5-5")
        from .llm import send
        resp = send(
            client, model=model, max_tokens=int(rcfg.get("max_tokens", 3000)), system=rcfg.get("system", ""),
            tools=[REVIEW_TOOL], tool_choice={"type": "tool", "name": REVIEW_TOOL["name"]},
            messages=[{"role": "user", "content": numbered_words(text)}])
        record_usage(resp, model)
        if getattr(resp, "stop_reason", "") == "max_tokens":
            log.warning("المصحح: رد مقطوع فالتشكيل كما هو")
            return text
        data = next((b.input for b in resp.content if getattr(b, "type", "") == "tool_use"
                     and getattr(b, "name", REVIEW_TOOL["name"]) == REVIEW_TOOL["name"]), None) or {}
        fixes = data.get("fixes")
        if isinstance(fixes, str):
            from .llm import tool_json
            fixes = tool_json(fixes, list) or []
        out, applied = apply_tashkeel_fixes(text, fixes, dcfg)
        for a in applied:
            log.info("المصحح: %s ← %s (%s)", a["from"], a["to"], a["why"])
        REVIEW_LOG.extend(applied)
        return out
    except Exception as exc:  # noqa: BLE001 -- المصحح تحسين: العطل ← التشكيل الأول
        log.warning("المصحح: %s", str(exc)[:200])
        return text


_TANWEEN = "ًٌٍ"
_MARK_RE = re.compile("[ً-ْٰ]")
_DEF_PREFIX = re.compile("^[وف]?[بكل]?(?:ال|لل)")


def _letters(word: str) -> list[list[str]]:
    """الكلمة حروفًا، وكل حرف بعلاماته: [[حرف، علامة، …]]."""
    out: list[list[str]] = []
    for ch in word:
        if _MARK_RE.match(ch) and out:
            out[-1].append(ch)
        elif not _MARK_RE.match(ch):
            out.append([ch])
    return out


def fix_tashkeel(src: str, out: str, dcfg: dict) -> str:
    """حارسان في الكود على ما يعيده نموذج التشكيل (دالة خالصة، قضية 2031):
    (1) keep_source_marks: علامة كتبها الكاتب نفسه (شدّة «تصدّر») تحسم قراءة الكلمة؛ تشكيل أسقطها قرأ «تَصْدُر النفطُ» بدل
        «تُصَدِّر النفطَ». كلمة فقدت علامة من علامات الأصل تعود كما كتبها الكاتب (ترقيع حرف واحد يترك بقية الكلمة على القراءة
        الخاطئة)، فيقرؤها مولّد الصوت من شكلها.
    (2) definite_tanween: لا تنوين على معرَّف بـ«ال» أبدًا («السعوديةً»)؛ يُحذف التنوين فيُقرأ الحرف بلا حركة إعراب خاطئة.
    عدد الكلمات المختلف (لا ينبغي بعد الحارس الحرفي) ← الناتج كما هو."""
    sw, ow = (src or "").split(" "), (out or "").split(" ")
    if len(sw) != len(ow):
        return out
    res = []
    for a, b in zip(sw, ow):
        la, lb = _letters(a), _letters(b)
        if dcfg.get("keep_source_marks", True) and len(la) == len(lb) and any(
                len(x) > 1 and not set(x[1:]) <= set(y[1:]) for x, y in zip(la, lb)):
            lb = [list(x) for x in la]
        if dcfg.get("definite_tanween", True) and lb and _DEF_PREFIX.match("".join(c[0] for c in lb)):
            k = max((i for i, c in enumerate(lb) if _ARABIC_RE.match(c[0])), default=None)
            if k is not None:
                lb[k] = [c for c in lb[k] if c not in _TANWEEN]
        res.append("".join("".join(c) for c in lb))
    return " ".join(res)


def diacritize(text: str, cfg, client=None) -> tuple[str, str | None]:
    """(النص المشكول، تنبيه أو None) للمستدعين الذين لا يحتاجون الأعلام؛ التوقيع القديم نفسه."""
    out, warn, _ = diacritize_full(text, cfg, client)
    return out, warn


# ───────────────────────────── الوقف والجمل (Issue #1381، R3b-1) ─────────────────────────────

_WORD_RE = re.compile("[ء-ي][ء-يً-ْٰ]*")
# كلمة يليها وقف: علامة ترقيم نهائية أو نهاية النص، بعد أي قوس/تنصيص إغلاق
_PAUSE_AFTER = re.compile(r"""(?:[»"”)\]]*\s*(?:[.؟!:?،؛,]|$))""")
_HARAKA = "ً-ِ"
_SUKUN, _SHADDA, _FATHA, _FATHATAN = "ْ", "ّ", "َ", "ً"
_SENTENCE_END = re.compile(r"(?<=[.؟!?])[»\"”)\]]*\s+")


def _waqf_word(word: str, taa: bool = True) -> str:
    """وقف كلمة واحدة: الحركة أو التنوين الأخير ← سكون، والشدة تبقى، وما ينتهي بألف أو ألف مقصورة أو سكون يبقى.
    الحرف الأخير بلا حركة يأخذ سكونًا أيضًا وإلا خمّن صوت جوجل حركة الإعراب (Issue #1423). التاء المربوطة تصير «هْ»
    (taa=True: نص الصوت وحده، فالمعروض لا يتغير؛ أعلام الأسماء تُسكَّن تاؤها فقط).
    تنوين الفتح قبل ألف أخيرة (كِتَابًا) يصير فتحة على الحرف قبلها (كِتَابَا) لأن الألف لا تُسكَّن."""
    m = re.match(f"^(.*?)([ء-ي])([{_HARAKA}ّْٰ]*)$", word, re.S)
    if not m:
        return word
    head, letter, tail = m.groups()
    if letter == "ة" and taa:
        return head + "ه" + _SUKUN
    if _SUKUN in tail or letter == "ى":
        return word
    if letter == "ا":
        prev = re.match(f"^(.*[ء-ي])([{_HARAKA}ّْٰ]*)$", head, re.S)
        if prev is None:
            return word
        body, marks = prev.groups()
        if _FATHATAN in tail and not re.search(f"[{_HARAKA}]", marks):
            return body + marks + _FATHA + letter     # تنوين على الألف نفسها
        if _FATHATAN in marks:
            return body + marks.replace(_FATHATAN, _FATHA) + letter
        return word
    return head + letter + (_SHADDA if _SHADDA in tail else "") + _SUKUN


def apply_waqf(sentence: str) -> str:
    """يسكّن آخر كلمة قبل كل وقف (. ؟ ! : ، ؛ , أو نهاية الجملة) لأن TTS يقرأ إعراب الحرف الأخير فيبدو الوقف مصطنعًا.
    كلمات وسط الجملة لا تُمسّ."""
    out, pos = [], 0
    for m in _WORD_RE.finditer(sentence):
        if _PAUSE_AFTER.match(sentence, m.end()):
            out.append(sentence[pos:m.start()])
            out.append(_waqf_word(m.group()))
            pos = m.end()
    out.append(sentence[pos:])
    return "".join(out)


def foreign_every_word(cfg, provider) -> bool:
    """هل يُسكَّن آخر كل كلمة من العَلَم الأجنبي أم آخر كلمة منه وحدها؟ (ريل 5d767581bd5e، 25/11) السكون على كل كلمة وُضع
    لأصوات Google التي تخمّن إعراب الحرف الأخير (Issue #1423)، لكن ElevenLabs يقرأ السكون وقفًا فيقطع الاسم: «محمدْ باقرْ
    قاليبافْ» سُمعت بوقفة بين «باقر» و«قاليباف». مزوّد في every_word_providers ← كل كلمة كما كان، وغيره ← آخر كلمة وحدها
    كالعلم العربي. مزوّد لم يُحسم (None) ← كما كان."""
    if provider is None:
        return True
    return provider in (cfg.path("reel.tts.foreign_waqf.every_word_providers") or ["google"])


def apply_proper_nouns(text: str, nouns: list, every_word: bool = True, person_bare: bool = False) -> str:
    """وقف على أعلام النص (Issue #1423): الأجنبي المنقول على آخر حرف من كل كلماته (سيْ إنْ إنْ تركْ) والعربي على كلمته
    الأخيرة وحدها (مطارِ الملكِ خالدْ). every_word=False ← الأجنبي يُسكَّن آخر كلمة منه وحدها، وكلماته
    الأخرى تُحذف حركة حرفها الأخير بلا سكون (محمد باقر قاليبافْ): لا إعراب على اسم أجنبي ولا وقفة داخله (foreign_every_word). العَلَم يُطابَق بـstrip_tashkeel كلمةً كلمة؛ غير الموجود يُتجاهل بسطر log.
    الحركات وحدها تتغير فما عداها حرفيًا كما هو، وتاء مربوطة في علم تبقى (التحويل إلى «هْ» في apply_waqf وحده)."""
    words = [(m.start(), m.end(), strip_tashkeel(m.group())) for m in _WORD_RE.finditer(text or "")]
    wanted: dict[int, bool] = {}
    bare: set[int] = set()   # كلمات داخل اسم أجنبي: بلا حركة إعراب ولا سكون (every_word=False)
    for n in nouns or []:
        if (n or {}).get("kind") == "number":
            continue
        toks = strip_tashkeel(str((n or {}).get("text") or "")).split()
        # قضية 2020: «حسينُ سلامي» — اسم الشخص العربي كان يأخذ إعرابه في كلماته الأولى. مع person_bare يُعامل اسم الشخص
        # (kind: person) كالأجنبي في كلماته كلها: لا حركة إعراب على أواخر الأعلام في نطق الراوي
        is_foreign = bool((n or {}).get("foreign")) or (person_bare and (n or {}).get("kind") == "person")
        foreign = is_foreign and every_word
        hit = False
        for i in range(len(words) - len(toks) + 1):
            if toks and [w[2] for w in words[i:i + len(toks)]] == toks:
                hit = True
                for k in (range(i, i + len(toks)) if foreign else [i + len(toks) - 1]):
                    wanted[k] = True
                if is_foreign and not every_word:
                    bare.update(range(i, i + len(toks) - 1))
        if not hit:
            log.info("علم غير موجود في النص المشكول فتُجوهل: %r", str((n or {}).get("text"))[:40])
    out, pos = [], 0
    for i, (st, en, _) in enumerate(words):
        if i in wanted and _taa_mid(text, st, en):
            continue   # تاء مربوطة لا يليها وقف: تُنطق تاءً بحركتها (السُّعُودِيَّةِ)؛ سكونها يجعلها «تْ» (ملاحظة صاحب المشروع 27/11)
        if i in wanted:
            out.append(text[pos:st])
            out.append(_waqf_word(text[st:en], taa=False))
            pos = en
        elif i in bare:
            out.append(text[pos:st])
            out.append(_bare_end(text[st:en]))
            pos = en
    out.append(text[pos:])
    return "".join(out)


def _taa_mid(text: str, st: int, en: int) -> bool:
    """كلمة text[st:en] آخرها تاء مربوطة ولا يليها وقف (دالة خالصة). تُستثنى من السكون: التاء المربوطة الساكنة تُنطق «تْ» وهو
    خطأ — عند الوقف تُنطق هاءً (apply_waqf) وفي الوصل تاءً بحركتها."""
    return strip_tashkeel(text[st:en]).endswith("ة") and not _PAUSE_AFTER.match(text, en)


_TAA_SUKUN = re.compile(f"ة({_SHADDA}?){_SUKUN}(?![ء-ي])")


def taa_sukun_to_ha(text: str) -> str:
    """كل تاء مربوطة ساكنة في نص النطق تصير «هْ» (دالة خالصة؛ ملاحظة صاحب المشروع 27/11: «الإيرانيةْ» و«السعوديةْ» نُطقتا
    «إيرانيّات» و«سعوديّات»). التاء المربوطة الساكنة وقفٌ، والوقف عليها هاء؛ أما في الوصل فلا تُسكَّن أصلًا (_taa_mid والتشكيل)."""
    return _TAA_SUKUN.sub("ه" + _SUKUN, text or "")


def _bare_end(word: str) -> str:
    """الحرف الأخير بلا حركة ولا تنوين ولا سكون (الشدة تبقى): «مُحَمَّدُ» ← «مُحَمَّد». الإعراب على اسم أجنبي غريب في السمع،
    والسكون يقرؤه ElevenLabs وقفة؛ الحرف العاري يصله بما بعده (ريل 5d767581bd5e)."""
    m = re.match(f"^(.*[ء-ي])([{_HARAKA}ّْٰ]*)$", word, re.S)
    if not m:
        return word
    head, tail = m.groups()
    if head.endswith("ة"):
        return word   # التاء المربوطة بلا حركة تُقرأ «تْ»؛ في الوصل تبقى بحركتها (ملاحظة صاحب المشروع 27/11)
    return head + (_SHADDA if _SHADDA in tail else "")


_GROUP_RE = re.compile("[ء-ي][ً-ْٰ]*")
_SHADDA_MARK = "ّ"
# سوابق تلتصق بالعَلَم («والحديدة»، «بالحديدة»)، و«ل» مع «ال» تصير «لل» («للحديدة»)
_NOUN_PREFIXES = ("", "و", "ف", "ب", "ك", "وب", "فب", "وك", "فك")
_LAM_PREFIXES = ("ل", "ول", "فل")


def force_form(occ: str, canon: str) -> str | None:
    """رسم الكلمة occ (مشكولة كما أعادها التشكيل) بحركات canon داخلها، أو None إن لم تكن الكلمة نفسها (مع سابقة ملتصقة).
    الحرف الأخير يبقى بحركته في occ لأنها حركة الإعراب في موضعها (الحُدَيْدَةِ بعد «ميناء»)، وشدّته من canon؛ وحرف لا حركة
    له في canon يبقى بحركته في occ (فيُكتب الإعداد «الحُدَيْدَة» بلا حركة على ال ولا على آخره). السابقة تبقى كما هي."""
    og, cg = _GROUP_RE.findall(occ or ""), _GROUP_RE.findall(canon or "")
    if not og or not cg or "".join(og) != occ:
        return None
    ob, cb = [g[0] for g in og], [g[0] for g in cg]
    k = len(ob) - len(cb)
    if k >= 0 and ob[k:] == cb and "".join(ob[:k]) in _NOUN_PREFIXES:
        body = cg
    elif cb[:2] == ["ا", "ل"] and len(ob) >= len(cb) - 1 and ob[len(ob) - len(cb) + 1:] == cb[1:] \
            and "".join(ob[:len(ob) - len(cb) + 1]) in _LAM_PREFIXES:
        k, body = len(ob) - len(cb) + 1, cg[1:]
    else:
        return None
    out = og[:k]
    for o, c in zip(og[k:-1], body[:-1]):
        out.append(c if len(c) > 1 else o)
    last_marks = og[-1][1:].replace(_SHADDA_MARK, "")
    out.append(og[-1][0] + (_SHADDA_MARK if _SHADDA_MARK in body[-1] else "") + last_marks)
    return "".join(out)


_DIPTOTE_PREFIX = ("و", "ف", "ب", "ك", "ل")
_DIPTOTE_CASE = {"ِ": "َ", "ٍ": "َ", "ٌ": "ُ", "ً": "َ"}


def diptote_names(cfg) -> set[str]:
    """أسماء البلاد الممنوعة من الصرف (القضية 2116: «في إسرائيلِ»): كل دولة في معجم الخرائط اسمها العربي كلمة واحدة بلا «ال»
    (علم أعجمي أو مؤنث: إسرائيل، إيران، لبنان، مصر، قطر)، ومعها reel.tts.diptotes.extra. بلا تشكيل."""
    dc = cfg.path("reel.tts.diptotes") or {}
    if not dc.get("enabled"):
        return set()
    out = {strip_tashkeel(str(w)).strip() for w in dc.get("extra") or [] if str(w).strip()}
    try:
        from . import reel_map
        for c in reel_map.countries(cfg).values():
            ar = strip_tashkeel(str(c.get("ar") or "")).strip()
            if ar and " " not in ar and not ar.startswith("ال") and ar[-1] not in "اىة":
                out.add(ar)
    except Exception as exc:  # noqa: BLE001 -- المعجم تحسين: القائمة الثابتة وحدها
        log.warning("تعذّرت قراءة أسماء الدول للممنوع من الصرف: %s", str(exc)[:100])
    return out - {strip_tashkeel(str(w)).strip() for w in dc.get("skip") or []}


def diptote_case(text: str, names: set[str]) -> str:
    """الممنوع من الصرف يُجرّ بالفتحة ولا ينوَّن (القضية 2116): كسرة آخر الاسم أو تنوينه ← فتحة (أو ضمة للرفع المنوَّن)، والاسم
    بسابقة حرف أو حرفين (بإسرائيل، وبإيران) كذلك. السكون والفتحة والضمة كما هي؛ الحركات وحدها تتغير. دالة خالصة."""
    if not names or not text:
        return text

    def fix(m: re.Match) -> str:
        w = m.group()
        bare = strip_tashkeel(w)
        # سابقة حرف أو حرفين (بإسرائيل، وبإيران)
        if not any(bare[j:] in names and all(c in _DIPTOTE_PREFIX for c in bare[:j]) for j in (0, 1, 2)):
            return w
        k = len(w)
        while k and _TASHKEEL_RE.match(w[k - 1]):
            k -= 1
        marks = w[k:]
        new = "".join(_DIPTOTE_CASE.get(c, c) for c in marks)
        return w[:k] + new
    return _WORD_RE.sub(fix, text)


_NUM_TAA_RE = re.compile("ة[ًٌٍَُِْ]?(?=\\s+و[ء-ي]*?(ون|ين)\\b)")


def join_number_taa(text: str) -> str:
    """عدد مركّب بالكلمات («أربعة وعشرون»): تاء آخر الجزء الأول تُشكَّل بتنوين يوافق إعراب العقد (ٌ مع «ون»، ٍ مع «ين») فلا يقف عندها
    الصوت (القضية 2116: «فرانس أربعة… وعشرين» سُمعت بوقفة، والتاء بلا حركة تُقرأ هاءً موقوفًا عليها). دالة خالصة."""
    return _NUM_TAA_RE.sub(lambda m: "ة" + ("ٌ" if m.group(1) == "ون" else "ٍ"), text or "")


def consistent_forms(text: str, nouns: list, memory: dict, cfg) -> str:
    """تشكيل العَلَم واحدًا في الريل كله (ملاحظة صاحب المشروع 21/11: «الحديدة» شُكّلت صحيحة أول مرة وخاطئة في المشهد التالي؛ كل
    مشهد يُشكَّل بنداء مستقل). يُفرض أولًا رسم reel.tts.consistent_forms.fixed (نطق المدن المحلي)، ثم أول رسم عرفه الريل لكل علم
    من أنواع kinds؛ ثم يُسجَّل في memory أول رسم لكل علم جديد من أعلام هذا المشهد. الحركات وحدها تتغير (حارس التشكيل لا يتأثر)،
    وحركة الإعراب على آخر حرف تبقى كما شُكّلت في موضعها. memory قاموس التركيب: {العلم بلا تشكيل: [كلماته مشكولة]}."""
    ccfg = cfg.path("reel.tts.consistent_forms") or {}
    if not ccfg.get("enabled") or not text:
        return text
    entries = {strip_tashkeel(k).strip(): str(v).split() for k, v in (ccfg.get("fixed") or {}).items() if k and v}
    for k, v in (memory or {}).items():
        entries.setdefault(k, v)
    for bare, forms in sorted(entries.items(), key=lambda kv: -len(kv[0])):
        toks = bare.split()
        if len(toks) != len(forms):
            continue
        words = [(m.start(), m.end(), m.group()) for m in _WORD_RE.finditer(text)]
        repl = []
        for i in range(len(words) - len(toks) + 1):
            new = []
            for j, form in enumerate(forms):
                w = words[i + j][2]
                f = force_form(w, form) if j == 0 else (force_form(w, form) if strip_tashkeel(w) == toks[j] else None)
                if f is None:
                    break
                new.append(f)
            if len(new) == len(toks):
                repl += [(words[i + j][0], words[i + j][1], new[j]) for j in range(len(toks))]
        for st, en, f in sorted(repl, reverse=True):
            text = text[:st] + f + text[en:]
    kinds = ccfg.get("kinds") or ["place", "person"]
    if memory is not None:
        words = [m.group() for m in _WORD_RE.finditer(text)]
        bare_words = [strip_tashkeel(w) for w in words]
        for n in nouns or []:
            if (n or {}).get("kind") not in kinds:
                continue
            bare = " ".join(strip_tashkeel(str(n.get("text") or "")).split())
            if not bare or bare in entries or bare in memory:
                continue
            toks = bare.split()
            for i in range(len(words) - len(toks) + 1):
                if bare_words[i:i + len(toks)] == toks:
                    memory[bare] = words[i:i + len(toks)]
                    break
    return text


def latin_names(text: str, nouns: list, cfg=None) -> tuple[str, list]:
    """نص النطق وحده: كل عَلَم أجنبي يُكتب برسمه اللاتيني الأصلي («دونالد ترامب» ← «Donald Trump») فيقرأه الصوت متعدد اللغات
    بنطقه الأصلي لا بأسلوب عربي (ملاحظة صاحب المشروع، ريل 1913). يعيد (النص، [(العربي، اللاتيني)]).

    المعروض على الشاشة لا يتغير أبدًا: هذا النص يذهب إلى المزوّد وحده. لا يُستبدل إلا علم وسمه النموذج أجنبيًا ومعه رسم
    لاتيني خالص وردت كلماته كلها في النص؛ والأطول كلماتٍ أولًا فلا يُبتر علم داخل علم. دالة خالصة."""
    valid = []
    for n in nouns or []:
        if not isinstance(n, dict) or not n.get("foreign") or not latin_kind_ok(n, cfg):
            continue
        latin = " ".join(str(n.get("latin") or "").split())
        toks = strip_tashkeel(str(n.get("text") or "")).split()
        # رسم فيه حرف عربي ليس الرسم الأصلي، وبلا حرف لاتيني لا يُنطق بغير العربية
        if toks and latin and _LATIN_RE.search(latin) and not _ARABIC_RE.search(latin):
            valid.append((toks, latin))
    if not valid:
        return text, []
    words = [(m.start(), m.end(), strip_tashkeel(m.group())) for m in _WORD_RE.finditer(text or "")]
    spans: dict[int, tuple[int, str]] = {}
    taken: set[int] = set()
    for toks, latin in sorted(valid, key=lambda v: -len(v[0])):
        for i in range(len(words) - len(toks) + 1):
            if [w[2] for w in words[i:i + len(toks)]] != toks or any(k in taken for k in range(i, i + len(toks))):
                continue
            spans[i] = (len(toks), latin)
            taken.update(range(i, i + len(toks)))
    if not spans:
        return text, []
    out, pos, used = [], 0, []
    for i, (start, _, _) in enumerate(words):
        if i not in spans:
            continue
        count, latin = spans[i]
        end = words[i + count - 1][1]
        out.append(text[pos:start])
        out.append(latin)
        used.append((" ".join(w[2] for w in words[i:i + count]), latin))
        pos = end
    out.append(text[pos:])
    return "".join(out), used


def latin_kind_ok(noun: dict, cfg=None) -> bool:
    """هل يُنطق هذا العَلَم برسمه الأجنبي؟ (طلب صاحب المشروع 21/11): أسماء الأشخاص وحدها، والمدن والجهات تُقرأ بالعربية
    («شنتشن» لا «Shenzhen»). علم بلا kind (مزيَّف قديم) يبقى كما كان. reel.tts.latin_names.kinds فارغة ← كل الأنواع."""
    kinds = (cfg.path("reel.tts.latin_names.kinds") if cfg is not None else None) or []
    kind = noun.get("kind")
    return not kinds or not kind or kind in kinds


# ───────────── الأرقام بالكلمات في نص النطق (طلب صاحب المشروع 21/11: الأصوات تنطق الأرقام بشكل غريب) ─────────────
# الرقم مكتوبًا بالأرقام يقرؤه ElevenLabs بلغة أخرى أو خانةً خانة («2026»، «1.4»). النطق بالكلمات من نداء التشكيل نفسه
# (numbers[].spoken، بإعرابه في سياقه)، وما لم يُعِده يُكتب هنا بقاعدة بسيطة. المعروض على الشاشة يبقى بالأرقام.

# الحرف العربي قبل الرقم مباشرة (و1,200) حرف عطف لا جزء من الرقم، فالحدّ أرقام ونقطة وحدها
_NUM_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(%?)(?!\d)")
_ONES = ["صفر", "واحد", "اثنان", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة", "ثمانية", "تسعة", "عشرة", "أحد عشر",
         "اثنا عشر", "ثلاثة عشر", "أربعة عشر", "خمسة عشر", "ستة عشر", "سبعة عشر", "ثمانية عشر", "تسعة عشر"]
_TENS = ["", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون", "ثمانون", "تسعون"]
_HUNDREDS = ["", "مئة", "مئتان", "ثلاثمئة", "أربعمئة", "خمسمئة", "ستمئة", "سبعمئة", "ثمانمئة", "تسعمئة"]
_SCALES = [("", "", "", ""), ("ألف", "ألفان", "آلاف", "ألف"), ("مليون", "مليونان", "ملايين", "مليون"),
           ("مليار", "ملياران", "مليارات", "مليار")]


def _below_thousand(n: int) -> str:
    parts = []
    if n >= 100:
        parts.append(_HUNDREDS[n // 100])
        n %= 100
    if n >= 20:
        parts.append((_ONES[n % 10] + " و" if n % 10 else "") + _TENS[n // 10])
    elif n:
        parts.append(_ONES[n])
    return " و".join(parts)


def number_words(n: int) -> str:
    """عدد صحيح بالكلمات (مرفوعًا، مذكرًا): احتياط لما لم يُعِده نداء التشكيل. دالة خالصة."""
    if n < 20:
        return _ONES[n]
    groups, scale = [], 0
    while n and scale < len(_SCALES):
        n, chunk = divmod(n, 1000)
        if chunk:
            one, two, few, many = _SCALES[scale]
            if not scale:
                groups.append(_below_thousand(chunk))
            elif chunk == 1:
                groups.append(one)
            elif chunk == 2:
                groups.append(two)
            elif chunk <= 10:
                groups.append(_below_thousand(chunk) + " " + few)
            else:
                groups.append(_below_thousand(chunk) + " " + many)
        scale += 1
    return " و".join(reversed(groups))


def _number_token_words(whole: str, frac: str | None, pct: str) -> str:
    words = number_words(int(whole.replace(",", "")))
    if frac:
        words += " فاصلة " + (number_words(int(frac)) if not frac.startswith("0") else " ".join(_ONES[int(d)] for d in frac))
    if pct:
        words += " بالمئة"
    return words


def spoken_numbers(text: str, nouns: list | None = None) -> str:
    """نص النطق وحده: كل رقم بالكلمات — ما أعاده نداء التشكيل لذلك الرقم أولًا (بإعرابه)، وإلا number_words. والشرطة
    المائلة بين كلمتين («أكتوبر/تشرين الأول») تُقرأ وقفة لا «سلاش». نطق فيه رقم أو حرف لاتيني لا يُقبل. دالة خالصة."""
    given: dict[str, list[str]] = {}
    for n in nouns or []:
        if isinstance(n, dict) and n.get("kind") == "number":
            spoken = str(n.get("spoken") or "").strip()
            if spoken and not re.search(r"[0-9A-Za-z٠-٩]", spoken):
                given.setdefault(str(n.get("text") or "").strip().rstrip("%"), []).append(spoken)

    def sub(m: re.Match) -> str:
        key = m.group(1) + (("." + m.group(2)) if m.group(2) else "")
        if given.get(key):
            return given[key].pop(0) if len(given[key]) > 1 else given[key][0]
        return _number_token_words(m.group(1), m.group(2), m.group(3))

    text = re.sub(r"(?<=[ء-يً-ْ])\s*/\s*(?=[ء-ي])", "، ", text or "")
    return _NUM_RE.sub(sub, text)


def spoken_line(sentence: str, nouns: list, cfg, latin: bool = False) -> tuple[str, list]:
    """نص النطق لجملة واحدة كما يرسله التركيب وأداة القياس: الوقف ← الأسماء الأجنبية برسمها (latin) ← الأرقام بالكلمات.
    يعيد (النص، الأسماء المستبدلة). الأرقام بعد الوقف كي لا يُسكَّن آخر رقم بالقاعدة: نطقه من نداء التشكيل بحركته."""
    spoken, used = apply_waqf(short_clause_comma(sentence, cfg)), []
    if cfg is None or cfg.path("reel.tts.taa_marbuta_ha", True):
        spoken = taa_sukun_to_ha(spoken)
    if latin:
        spoken, used = latin_names(spoken, nouns, cfg)
    if cfg is None or cfg.path("reel.tts.numbers.enabled", True):
        spoken = spoken_numbers(spoken, nouns)
        if cfg is None or cfg.path("reel.tts.numbers.join_taa", False):
            spoken = join_number_taa(spoken)
    return spoken, used


def short_clause_comma(sentence: str, cfg) -> str:
    """نص النطق بلا فاصلة تأتي بعد عبارة افتتاحية قصيرة (دالة خالصة؛ ريل b8c4eb7a6ce5): «وفي الكونغرس الأمريكي، ردّ…» قرأها الصوت
    بوقفة بعد ثلاث كلمات. تُحذف الفاصلة «،» إن كان ما بينها وبين أول الجملة أو الفاصلة السابقة بين min_words وmax_words كلمة؛ الكلمة الواحدة
    («برأيك،») تبقى وقفتها لأنها نداء أو تمهيد يُوقف عنده."""
    c = (cfg.path("reel.tts.short_clause_comma") or {}) if cfg is not None else {}
    if not c.get("enabled"):
        return sentence
    lo, hi = int(c.get("min_words", 2)), int(c.get("max_words", 3))
    parts = re.split(r"(،)", sentence)
    out, clause = [], 0
    for part in parts:
        if part == "،":
            if lo <= clause <= hi:
                continue
            out.append(part)
            clause = 0
            continue
        out.append(part)
        clause += len(part.split())
    return "".join(out)


def split_sentences(text: str) -> list[str]:
    """جمل عند . ؟ ! ؛ لا عند نقطة بين رقمين (1.4: ليس بعدها فراغ) ولا عند الفاصلة العربية «،»."""
    parts = _SENTENCE_END.split((text or "").strip())
    return [p.strip() for p in parts if p and p.strip()]
