"""نقطة التحويل الوحيدة لنداءات Haiku (Issue #1416).

كل نموذج رخيص في المشروع يُكتب في config.yaml باسم مختصر «haiku»، وهذه الوحدة وحدها تعرف أي معرّف حقيقي
يقابله (``llm.haiku_model``). هكذا يُترك التراجع إلى الجيل السابق سطرًا واحدًا في الإعداد، لا بحثًا في ملفات
المصدر. نماذج Haiku 5 تحتاج معاملات لا تحتاجها الأجيال السابقة (تعطيل التفكير وخفض الجهد، وسقف أكبر لأن
المُرمِّز يعطي رموزًا أكثر للنص نفسه)، فتُضاف هنا بالشرط على النموذج المحلول لا في كل مستدعٍ.
"""
from __future__ import annotations

import logging
import math

from anthropic import BadRequestError

from .config import load_config

log = logging.getLogger(__name__)

ALIAS = "haiku"
HAIKU5_PREFIX = "claude-haiku-5"
# فوق هذا الحجم يُسعَّر الطلب بالطبقة الأغلى (وثائق Anthropic)
PRICE_TIER_INPUT_TOKENS = 100_000
# كلمات رسالة الـ400 التي تدل على أن سبب الرفض معاملات 5.x نفسها لا غيرها
_PARAM_WORDS = ("thinking", "output_config", "effort")

_DEFAULT = None
# أسباب الرفض التي سُجّل لها ERROR في هذه العملية: سطر واحد لكل عملية لا لكل نداء
_FALLBACK_LOGGED: set[str] = set()
# المعرّفات المحلولة التي رفضها الـAPI لمعاملات 5.x: النداءات التالية تُرسَل بلا المعاملات مباشرة
# بطلب واحد، وإلا دفعنا طلبين (مرفوض ثم معاد) عن كل نداء طوال التشغيل
_PARAMS_REJECTED: set[str] = set()
# السيناريو 2054: اقتباس المفكر سقط في كل ريل بـ«tool_choice: type "tool" and "any" are not supported…» لأن rank_model (Opus 5.5) يرفض
# فرض الأداة. النموذج الذي يرفضه يُرسَل له tool_choice auto (يقرأ كل مستدعٍ أداته من الرد ويسلك طريق فشله إن لم يستعملها)
_TOOL_CHOICE_REJECTED: set[str] = set()


def with_notes(system: str, cfg) -> str:
    """البرومبت ومعه القواعد التحريرية العامة (editorial_notes في config.yaml): جنسية المسؤول والمؤسسة عند أول ذكر، والأسماء الرسمية
    للوزارات (قرار صاحب المشروع 12/11). موضع واحد يقرؤه كل نداء يكتب نصًا يُعرض للمشاهد، فلا تتخلف قاعدة في برومبت عن آخر."""
    notes = str((cfg.get("editorial_notes") if cfg is not None else "") or "").strip()
    return (system or "") + ("\n" + notes if notes else "")


def tool_json(value, kind: type):
    """حقل أداة كما أرسله النموذج بنوعه المطلوب (dict أو list): كما هو، أو نص JSON يُحلّ (ولو تبعته بقايا وسم)، وإلا None.
    درس #1741 يتكرر في كل أداة متداخلة: هوك المواجهة لريل 12/11 سقط «لا زوج ولا جملة صالحة» بلا أي سبب مرفوض، والقائمة لا تُرى
    أزواجًا حين تصل نصًا."""
    if isinstance(value, kind):
        return value
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        import json
        try:
            got, _ = json.JSONDecoder().raw_decode(value.strip())
        except ValueError:
            return None
        return got if isinstance(got, kind) else None
    return None


def _reset_for_tests() -> None:
    _FALLBACK_LOGGED.clear()
    _PARAMS_REJECTED.clear()
    _TOOL_CHOICE_REJECTED.clear()


def _forced(kwargs: dict) -> bool:
    return isinstance(kwargs.get("tool_choice"), dict) and kwargs["tool_choice"].get("type") in ("tool", "any")


def send(client, **kwargs):
    """client.messages.create مع بديل فرض الأداة وحده (بلا حلّ أسماء النماذج ولا معاملات Haiku): لكل نداء مباشر لا يمر بـcreate.
    ريل a69df7faf228 (9/12): «المصحح» في التشكيل (Opus 5.5) نادى client.messages.create مباشرة بأداة مفروضة فرُفض في كل مشهد
    بـ«tool_choice: type "tool" and "any" are not supported» وعاد التشكيل بلا مراجعة؛ البديل كان في create وحدها. فكل نداء مباشر
    (tts، reel_script، editor، youtube_cluster، youtube_article) يمر من هنا، والنموذج الذي يرفض الفرض يُرسَل له auto بعدها مباشرة."""
    model = kwargs.get("model")
    if model in _TOOL_CHOICE_REJECTED and _forced(kwargs):
        kwargs["tool_choice"] = {"type": "auto"}
    try:
        return client.messages.create(**kwargs)
    except BadRequestError as exc:
        if "tool_choice" not in str(exc).lower() or not _forced(kwargs):
            raise
        _TOOL_CHOICE_REJECTED.add(model)
        if "tool_choice" not in _FALLBACK_LOGGED:
            _FALLBACK_LOGGED.add("tool_choice")
            log.error("رفض النموذج %s فرض الأداة (%s) — يُرسَل tool_choice auto", model, str(exc)[:200])
        kwargs["tool_choice"] = {"type": "auto"}
        return client.messages.create(**kwargs)


def default_cfg():
    """الإعداد الافتراضي يُحمَّل مرة واحدة؛ المستدعون الذين لا يمرّرون cfg (دوال الفرز والدمج…) يقرؤون منه."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = load_config()
    return _DEFAULT


def resolve(model, cfg=None):
    """«haiku» يصير ``llm.haiku_model``؛ أي اسم آخر كما هو."""
    if model == ALIAS:
        return (cfg or default_cfg()).path("llm.haiku_model", "claude-haiku-5-5")
    return model


def _is_haiku5(resolved) -> bool:
    return isinstance(resolved, str) and resolved.startswith(HAIKU5_PREFIX)


def haiku_params(model, cfg=None) -> dict:
    """معاملات Haiku 5 وحدها؛ التفكير مفعّل افتراضيًا في هذا الجيل ويُحسب من max_tokens، ولا حاجة له في
    الفرز والاستخلاص. غير Haiku 5 (4.5 وSonnet وOpus) لا يُمسّ."""
    cfg = cfg or default_cfg()
    resolved = resolve(model, cfg)
    if not _is_haiku5(resolved):
        return {}
    return {"thinking": {"type": cfg.path("llm.haiku_thinking", "disabled")},
            "output_config": {"effort": cfg.path("llm.haiku_effort", "low")}}


_CLIENT: list = []


def default_client():
    """عميل Anthropic واحد للعملية من ANTHROPIC_API_KEY، يُنشأ عند أول نداء بلا عميل."""
    if not _CLIENT:
        from anthropic import Anthropic
        from .config import env
        _CLIENT.append(Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True)))
    return _CLIENT[0]


def create(client, *, cfg=None, **kwargs):
    """بديل ``client.messages.create`` لكل نداء يمر بنموذج من الأسماء المختصرة أو بمعرّف صريح."""
    cfg = cfg or default_cfg()
    if client is None:
        # القضيتان 1991 و1997: كاريكاتير الهوك واقتباس المفكر مُرِّر لهما client=None (السيناريو من مسار العناوين لا ينشئ عميلًا)،
        # فسقطا بـ«'NoneType' object has no attribute 'messages'» في كل ريل منذ دمجهما. كل وحدة كانت تنشئ عميلها بنفسها، ونسيانه
        # في وحدة جديدة يُسقط ميزتها بصمت؛ فالمنفذ المشترك ينشئه مرة واحدة للعملية
        client = default_client()
    model = resolve(kwargs.get("model"), cfg)
    kwargs["model"] = model
    params = haiku_params(model, cfg)
    if params:
        # المُرمِّز يعطي نحو 30% رموزًا أكثر للنص نفسه، فالسقف القديم كان سيقطع ردودًا كانت تكتمل
        factor = float(cfg.path("llm.haiku_token_factor", 1.3))
        if "max_tokens" in kwargs:
            kwargs["max_tokens"] = math.ceil(kwargs["max_tokens"] * factor)
        if model not in _PARAMS_REJECTED:
            kwargs.update(params)
        else:
            params = {}
    try:
        resp = send(client, **kwargs)
    except BadRequestError as exc:
        text = str(exc).lower()
        if not params or not any(w in text for w in _PARAM_WORDS):
            raise
        _PARAMS_REJECTED.add(model)
        if "params" not in _FALLBACK_LOGGED:
            _FALLBACK_LOGGED.add("params")
            log.error("رفض النموذج %s معاملات thinking/output_config (%s) — إعادة النداء بدونها؛ "
                      "راجع llm.haiku_thinking وllm.haiku_effort", model, exc)
        for k in params:
            kwargs.pop(k, None)
        resp = send(client, **kwargs)
    if getattr(resp, "stop_reason", "") == "refusal":
        # نترك الرد كما هو: لا نص ولا أداة، فتسلك الدالة المستدعية طريق فشلها القائم
        log.warning("رفض النموذج %s الطلب (stop_reason=refusal): %s", model,
                    getattr(resp, "stop_details", None) or "بلا تفصيل")
    usage = getattr(resp, "usage", None)
    if (getattr(usage, "input_tokens", 0) or 0) > PRICE_TIER_INPUT_TOKENS:
        log.warning("طلب %s تجاوز %d رمز إدخال — يُسعَّر بالطبقة الأغلى", model, PRICE_TIER_INPUT_TOKENS)
    # كلفة كل نداء تصل دفتر الكلفة (costs) من هنا، فلا يغيب نداء عن كلفة الريل لأن وحدته لم تستدعِ record_usage
    try:
        from . import writer
        writer.record_usage(resp, model)
    except Exception as exc:  # noqa: BLE001 — الدفتر إخبار لا شرط للنداء
        log.debug("تعذّر تسجيل كلفة النداء: %s", exc)
    return resp
