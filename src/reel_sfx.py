"""مؤثرات الريل الصوتية من ElevenLabs (خطة «المجلس»، المرحلة 3؛ قرار صاحب المشروع 9/12).

الحركات الجديدة (دخول نافذة الكلام وخروجها، ورسم الإطار الذهبي، ومؤشر الأسئلة، وبطاقة السؤال) صامتة. الأصوات تُولَّد مرة واحدة لا لكل
ريل: كل مؤثر بعدة صيغ (variants) يختار صاحب المشروع منها بأذنه قبل أن يدخل أي ريل، فلا تُستهلك حروف الاشتراك إلا مرة. اشتراكه مدفوع،
وشروط ElevenLabs تجيز استعمال ما يُولَّد في خطة مدفوعة تجاريًا داخل الفيديو (لا بيعه ملفاتٍ وحده).

التوليد يجري في تشغيلة التركيب (`reel_render --pending`): هي وحدها فيها مفتاح ElevenLabs وتودِع مجلد الريلات في المستودع الخاص، فلا
تعديل workflow. الملفات في `reels/_sfx/` (كمخبأ المقاطع `reels/_cache`)، وإشعار واحد في صندوق صاحب المشروع بروابطها. لا يرفع أبدًا.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

SFX_URL = "https://api.elevenlabs.io/v1/sound-generation"
KEY_VAR = "ELEVENLABS_API_KEY"
TIMEOUT = 60


def sfx_dir() -> Path:
    """يُحسب وقت الاستدعاء من REELS_DIR (الاختبارات تغيّره)."""
    from . import config
    return Path(config.REELS_DIR) / "_sfx"


def _gcfg(cfg) -> dict:
    return cfg.path("reel.sfx.generate") or {}


def file_name(effect: str, k: int, cfg, set_no: int | None = None) -> str:
    """اسم الصيغة k. المجموعة 1 بالأسماء الأولى (enter_3.mp3)، وما بعدها {مؤثر}_s{n}_{k} (9/12: أوصاف جديدة بعد أن لم تعجب الأولى
    صاحبَ المشروع) فلا تُكتب فوق ما سمعه ولا يتخطاها التوليد لوجود الأولى. set_no None ← مجموعة التوليد الحالية."""
    g = _gcfg(cfg)
    ext = str(g.get("output_format", "mp3_44100_128")).split("_")[0]
    n = int(set_no if set_no is not None else g.get("set", 1) or 1)
    return f"{effect}_{k}.{ext}" if n <= 1 else f"{effect}_s{n}_{k}.{ext}"


def _post(url: str, headers: dict, body: dict, timeout: int) -> bytes:
    import requests
    resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}: {(resp.text or '')[:150]}")
    return resp.content


def generate_one(effect: dict, cfg, key: str, post=None) -> bytes:
    """صوت واحد. المدة محصورة في حدّي ElevenLabs (0.5–30 ث) فلا يُرفض الطلب بمدة من الإعداد."""
    g = _gcfg(cfg)
    post = post or _post
    seconds = min(max(float(effect.get("seconds", 1.0)), 0.5), 30.0)
    body = {"text": effect["prompt"], "duration_seconds": seconds,
            "prompt_influence": float(effect.get("prompt_influence", g.get("prompt_influence", 0.6))),
            "model_id": g.get("model_id", "eleven_text_to_sound_v2")}
    url = f"{g.get('url', SFX_URL)}?output_format={g.get('output_format', 'mp3_44100_128')}"
    audio = post(url, {"xi-api-key": key, "Content-Type": "application/json"}, body, TIMEOUT)
    if not audio:
        raise RuntimeError("استجابة بلا صوت")
    return audio


def _load_report(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def ensure(cfg, post=None, notify=None) -> dict:
    """يولّد ما ينقص من الصيغ ويحفظ report.json (الوصف والمدة لكل ملف، والأخطاء). أول مرة يكتمل فيها شيء جديد يُرسَل إشعار واحد بروابط
    الملفات. {generated, failed, skipped}؛ skipped سبب عدم التوليد (disabled · no_key). لا يرفع."""
    g = _gcfg(cfg)
    out = {"generated": [], "failed": [], "skipped": ""}
    if not g.get("enabled"):
        out["skipped"] = "disabled"
        return out
    key = os.environ.get(KEY_VAR, "").strip()
    if not key:
        out["skipped"] = "no_key"
        log.info("مؤثرات الريل: لا مفتاح ElevenLabs فلم تُولَّد")
        return out
    folder = sfx_dir()
    report_path = folder / "report.json"
    report = _load_report(report_path)
    files = report.setdefault("files", {})
    variants = max(int(g.get("variants", 1)), 1)
    effects = g.get("effects") or {}
    stop = False
    for name, effect in effects.items():
        if stop:
            break
        for k in range(1, variants + 1):
            fname = file_name(name, k, cfg)
            target = folder / fname
            if target.exists() and target.stat().st_size:
                continue
            try:
                audio = generate_one(effect, cfg, key, post)
            except Exception as exc:  # noqa: BLE001 — عطل صيغة لا يوقف غيرها ولا التركيب
                msg = str(exc).replace(key, "***")[:200]
                out["failed"].append({"file": fname, "error": msg})
                log.warning("تعذّر توليد مؤثر %s: %s", fname, msg)
                # 401/403 عطل المفتاح نفسه (صلاحية sound_generation)، فلا معنى لتكرار الطلب لكل صيغة
                if "HTTP 401" in msg or "HTTP 403" in msg:
                    stop = True
                    break
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target.write_bytes(audio)
            files[fname] = {"effect": name, "variant": k, "set": int(g.get("set", 1) or 1), "prompt": effect.get("prompt", ""),
                            "seconds": effect.get("seconds"), "at": datetime.now(timezone.utc).isoformat()}
            out["generated"].append(fname)
    if out["generated"] or out["failed"]:
        report["errors"] = out["failed"]
        report["notified"] = bool(report.get("notified")) and not out["generated"]
        folder.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    # الفشل كان يبقى في سجل Actions وحده فلم يعرف صاحب المشروع لماذا لم يصله شيء (تشغيلة 9/12: المفتاح بلا صلاحية
    # sound_generation). إشعار واحد لكل سبب جديد؛ السبب نفسه في تشغيلة تالية لا يُكرَّر.
    if out["failed"] and not out["generated"]:
        reason = out["failed"][0]["error"]
        sig = reason[:80]
        if report.get("failure_notified") != sig and _notify_failure(cfg, reason, notify):
            report["failure_notified"] = sig
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if out["generated"] and not report.get("notified"):
        if _notify(cfg, effects, variants, notify):
            report["notified"] = True
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def listing(cfg, effects: dict, variants: int) -> str:
    """نص الإشعار: لكل مؤثر وصفه العربي وروابط صيغه في المستودع الخاص، وكيف يُختار."""
    t = cfg.path("reel.sfx.texts") or {}
    base = str(cfg.path("reel.render.data_link_base", "") or "")
    from . import config
    sub = Path(config.REELS_DIR).name
    folder = sfx_dir()
    lines = [t.get("ready", "🔊 مؤثرات الريل جاهزة للسماع:")]
    for name, effect in effects.items():
        links = [f"[{k}]({base}{sub}/_sfx/{file_name(name, k, cfg)})" for k in range(1, variants + 1)
                 if (folder / file_name(name, k, cfg)).exists()]
        if links:
            lines.append(f"- {effect.get('label', name)}: " + " · ".join(links))
    lines.append(t.get("pick", "اختر رقمًا لكل مؤثر (أو «لا شيء») وأخبرني به."))
    return "\n".join(lines)


def _notify(cfg, effects: dict, variants: int, notify=None) -> bool:
    try:
        if notify is None:
            from . import notify as notify_mod
            notify = notify_mod.owner
        return bool(notify(listing(cfg, effects, variants), cfg))
    except Exception as exc:  # noqa: BLE001 — الإشعار لا يُفشل التركيب
        log.warning("تعذّر إشعار مؤثرات الريل: %s", exc)
        return False


def _notify_failure(cfg, reason: str, notify=None) -> bool:
    t = cfg.path("reel.sfx.texts") or {}
    hint = ""
    if "sound_generation" in reason:
        hint = t.get("permission_hint", "")
    text = t.get("failed", "⚠️ تعذّر توليد مؤثرات الريل: {reason}").format(reason=reason) + (f"\n{hint}" if hint else "")
    try:
        if notify is None:
            from . import notify as notify_mod
            notify = notify_mod.owner
        return bool(notify(text, cfg))
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر إشعار فشل المؤثرات: %s", exc)
        return False


def ensure_safe(cfg) -> dict:
    try:
        return ensure(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("مؤثرات الريل: %s", exc)
        return {"generated": [], "failed": [], "skipped": f"error: {exc}"[:200]}
