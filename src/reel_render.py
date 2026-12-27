"""تركيب الريل: من سيناريو معتمد إلى ملف mp4 بلا نشر (Issue #1381، R3b-1).

يستهلك مسودات `format="reel"` بـ`render_status="queued"` (تنتجها `publish.approve_reel_scripts` بعد go3):
مقاطع حقيقية من يوتيوب بنافذة دقيقة ← صوت الراوي جملةً جملة ← صور مشاهد بأدوات `imaging` نفسها التي ترسم
البطاقات (تشكيل الحروف واتجاهها صحيحان، لا drawtext) ← ffmpeg يجمع المشاهد ثم تمريرة شعار واحدة.
لا نشر ولا قضية مرحلة 3 هنا (R3b-2/R4).

`quote_original` يُقرأ من نقاط المستودع الخاص وقت التركيب فقط ولا يُكتب في `drafts/` ولا في أي سجل.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw

from . import imaging, notify, reel_bgtrack, reel_broll, reel_clash, reel_clips, reel_figures, reel_hook_search, reel_map, reel_quality, reel_script, reel_spark, reel_spoken, store, tts
from . import gemini_speakers as gemini_speakers_mod, reel_director
from . import reel_cinematic_audio, reel_cinema_window, reel_cinematic, reel_sequence
from .config import MUSIC_DIR, REELS_DIR, load_config

log = logging.getLogger("trendnews.reel_render")

CAIRO = "assets/fonts/Cairo.ttf"
SAMPLE_DATE = "2099/01/01"

# ميزانية وقت التركيب (القضية #1922): مهلة وظيفة التركيب 60 دقيقة، وتشغيلتان (16/11 و17/11) قُتلتا بها فضاع الريل كله بلا ملف
# بعد نصف ساعة من العمل الناجح. المراحل الاختيارية تُتخطّى حين تتجاوز دقائق التركيب حدّها، فيخرج الريل ناقص لقطات لا مقتولًا.
# الساعة حالة عامة لا معامل: المراحل تمتد من _render إلى _assemble فما تحته، وتمريرها في كل توقيع كان سيغيّر عشرات النداءات
# والمزيَّفات بلا فائدة (نهج rank.PRESS_GROUPS)؛ وتركيب واحد يجري في العملية الواحدة فلا تزاحم عليها.
_BUDGET: dict = {"start": None, "skipped": [], "deadline": None, "timing": [], "stage": ""}
# مؤثرات الحركة الفاخرة (9/12): كل مشهد يسجّل لحظات مؤثراته بثوانيه هو تحت مفتاح ملفه (scene_<n>)، ثم تُحوَّل إلى ثواني الريل
# المضموم ببدايات المشاهد في _join وتُمزج في التمريرة الأخيرة. المفتاح بلا لاحقة _redo/_wide لأن اللوحة المعادة قد تحلّ محل الأولى
_SFX_EVENTS: dict[str, list] = {}


class RenderTimeout(BaseException):
    """بلغ التركيب موعد نهاية وظيفة Actions (19/11). من BaseException عمدًا: مراحل كثيرة تلتقط Exception وتمضي، ولو التقطته
    لمضى التركيب حتى تقتله المهلة بلا أثر. render_draft وحده يلتقطه فيسجّل المحاولة ويعلّق."""

    def __init__(self, stage: str):
        super().__init__(stage)
        self.stage = stage


class RenderTerminated(RenderTimeout):
    """أوقف شيءٌ من خارج التركيب عمليته بإشارة (تشغيلة 170، 10/12: خرجت برمز 143 في منتصف مشهد بلا أي سطر خطأ، فلم يُكتب سبب
    ولم تُحسب محاولة). يُعامَل كبلوغ الموعد: محاولة محسوبة وتعليق، وسببه الإشارة وآخر قراءة للذاكرة والقرص."""

    def __init__(self, stage: str, signal_name: str):
        super().__init__(stage)
        self.signal_name = signal_name


def deadline_from(uptime: float, now: float, job_minutes: float, reserve_minutes: float) -> float:
    """موعد التوقف (وقت الحائط) من عمر الآلة (دالة خالصة): آلة Actions المستضافة جديدة لكل وظيفة، فعمرها عمر الوظيفة."""
    return now - float(uptime) + (float(job_minutes) - float(reserve_minutes)) * 60.0


def worker_start(entries: list[tuple[str, int]], btime: float, clk_tck: float) -> float | None:
    """وقت بدء الوظيفة (وقت الحائط) من عملية Runner.Worker (دالة خالصة): entries = [(سطر أمر العملية، حقل starttime من stat)].
    خادم Actions يطلق عاملًا جديدًا لكل وظيفة، فبدء عمليته بدء الوظيفة؛ وأحدثها إن تعدّدت. لا عامل ← None."""
    ticks = [int(t) for cmd, t in entries if "Runner.Worker" in str(cmd)]
    if not ticks or not clk_tck:
        return None
    return float(btime) + max(ticks) / float(clk_tck)


def _proc_worker_start() -> float | None:
    """يقرأ /proc لوقت بدء Runner.Worker. أي عطل ← None (يرجع الحساب إلى ما بعده)."""
    try:
        btime = 0.0
        with open("/proc/stat", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("btime "):
                    btime = float(line.split()[1])
        if not btime:
            return None
        entries = []
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/cmdline", "rb") as fh:
                    cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
                if "Runner.Worker" not in cmd:
                    continue
                with open(f"/proc/{d}/stat", encoding="utf-8", errors="replace") as fh:
                    stat = fh.read()
                # الحقل 22 بعد قوس اسم العملية (قد يحوي مسافات)
                entries.append((cmd, int(stat.rsplit(")", 1)[1].split()[19])))
            except Exception:  # noqa: BLE001 -- عملية انتهت أثناء القراءة
                continue
        return worker_start(entries, btime, float(os.sysconf("SC_CLK_TCK")))
    except Exception:  # noqa: BLE001
        return None


def job_deadline(cfg) -> float | None:
    """موعد توقف التركيب قبل أن تقتل Actions الوظيفة (reel.render.deadline). السبب (19/11): خطوة الأسئلة قبل التركيب أكلت 17
    دقيقة من الستين فقُتل التركيب وميزانيته (#1922) تحسب من بدايته هو. لا موعد خارج Actions (آلة التطوير عمرها أيام).
    بدء الوظيفة من عملية Runner.Worker أولًا (تشغيلة 177، 11/12): عمر الآلة لم يعد عمر الوظيفة — آلة جاهزة مسبقًا عمرها 43 دقيقة
    في الدقيقة الثانية من الوظيفة، فقيل «بقي 18 دقيقة» ولم يبدأ الريل. عمر الآلة احتياط حين لا عامل (deadline.job_start)."""
    dc = cfg.path("reel.render.deadline") or {}
    if not dc.get("enabled") or os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    jm, rm = float(dc.get("job_minutes", 60)), float(dc.get("reserve_minutes", 4))
    if dc.get("job_start", "worker") == "worker":
        start = _proc_worker_start()
        if start is not None and 0 <= time.time() - start <= jm * 60:
            return start + (jm - rm) * 60.0
    try:
        with open("/proc/uptime", encoding="ascii") as fh:
            uptime = float(fh.read().split()[0])
    except Exception:  # noqa: BLE001 -- بلا عمر الآلة لا موعد: السلوك القديم
        return None
    if uptime > float(dc.get("job_minutes", 60)) * 60:
        return None      # عمر أطول من الوظيفة: ليست آلة مستضافة جديدة فالحساب كاذب
    return deadline_from(uptime, time.time(), float(dc.get("job_minutes", 60)), float(dc.get("reserve_minutes", 4)))


def time_left() -> float | None:
    """الثواني الباقية قبل موعد التوقف، أو None بلا موعد."""
    return None if _BUDGET.get("deadline") is None else float(_BUDGET["deadline"]) - time.time()


def budget_start(cfg, deadline: float | None = None) -> None:
    """تبدأ ساعة التركيب (أو تُبطل الميزانية حين budget.enabled=false)؛ يُستدعى مرة أول كل تركيب. مع موعد التوقف يُوضع موعد
    نهاية التنزيل (reel_clips.DEADLINE) قبله بـassembly_minutes: ما بعد التنزيل (التجميع والتمريرة الأخيرة) لا يُستغنى عنه."""
    on = bool(cfg.path("reel.render.budget.enabled", False))
    _BUDGET["start"] = time.monotonic() if on else None
    _BUDGET["skipped"], _BUDGET["timing"], _BUDGET["stage"] = [], [], ""
    _BUDGET["cfg"] = cfg   # قراءة الذاكرة والقرص مع كل علامة مرحلة (10/12)
    _BUDGET["deadline"] = (deadline if deadline is not None else job_deadline(cfg)) if on else None
    floor = None
    if _BUDGET["deadline"] is not None:
        floor = float(_BUDGET["deadline"]) - float(cfg.path("reel.render.deadline.assembly_minutes", 10)) * 60.0
    reel_clips.set_deadline(floor)


def stage_mark(stage: str, detail: str = "") -> None:
    """سطر في سجل Actions عند بدء كل مرحلة (دقائق التركيب والباقي حتى موعد التوقف) ويُحفظ في render_timing. السبب: تشغيلتا
    19/11 صمتتا 25 دقيقة قبل أن تُقتلا فلم يُعرف أين ضاع الوقت."""
    _BUDGET["stage"] = stage
    if _BUDGET.get("start") is None:
        return
    minutes = round((time.monotonic() - float(_BUDGET["start"])) / 60.0, 1)
    left = time_left()
    _BUDGET["timing"].append([stage + (f" {detail}" if detail else ""), minutes])
    log.info("⏱️ %.1f د من التركيب%s · %s %s", minutes,
             f" · يبقى {left / 60:.0f} د" if left is not None else "", stage, detail)
    if _BUDGET.get("cfg") is not None:
        _note_resources(_BUDGET["cfg"], stage + (f" {detail}" if detail else ""))


def timing_report() -> dict:
    """ما يُحفظ على المسودة عن توقيت المراحل (render_timing)."""
    if _BUDGET.get("start") is None or not _BUDGET["timing"]:
        return {}
    left = time_left()
    res = resources_report()
    return {"minutes": round((time.monotonic() - float(_BUDGET["start"])) / 60.0, 1), "stages": list(_BUDGET["timing"]),
            **({"left_minutes": round(left / 60.0, 1)} if left is not None else {}),
            **({"resources": res} if res else {})}


def budget_over(cfg, stage: str, notes: list | None = None) -> bool:
    """هل تجاوز التركيب حدّ هذه المرحلة الاختيارية؟ المرحلة المتخطّاة تُسجَّل مرة واحدة ويُكتب سطرها في التعليق، فلا صمت.
    مع موعد التوقف: المرحلة لا تبدأ إن بقي أقل من leave_minutes لها (ما يحتاجه ما بعدها)، لأن دقائق التركيب وحدها لا تعرف كم
    أكلت الخطوات قبله؛ وبلا موعد: حدّ stages من بداية التركيب كما كان (#1922)."""
    if _BUDGET.get("start") is None:
        return False
    bcfg = cfg.path("reel.render.budget") or {}
    minutes = (time.monotonic() - float(_BUDGET["start"])) / 60.0
    left = time_left()
    if left is not None:
        need = float((bcfg.get("leave_minutes") or {}).get(stage, cfg.path("reel.render.deadline.assembly_minutes", 10)) or 0)
        if left >= need * 60.0:
            return False
    else:
        limit = float((bcfg.get("stages") or {}).get(stage, bcfg.get("total_minutes", 0)) or 0)
        if limit <= 0 or minutes <= limit:
            return False
    if stage not in _BUDGET["skipped"]:
        _BUDGET["skipped"].append(stage)
        if notes is not None:
            notes.append(cfg.path("reel.render.texts.comment_budget_skip").format(
                stage=(bcfg.get("labels") or {}).get(stage, stage), minutes=round(minutes)))
    return True


def reserve_downloads(cfg, stage: str):
    """يقدّم موعد نهاية التنزيل (reel_clips.DEADLINE) أثناء مرحلة اختيارية بقدر budget.download_reserve[stage] دقيقة قبل موعد
    التوقف، ويعيد دالة ترجعه كما كان. السبب (قضية 2027): تنزيل أقسام حلقة لخريطة المتكلمين استمر حتى موعد التنزيل العام فلم يبقَ
    لخرائط السياق (رسم محلي يستغرق دقيقة) ما تحتاجه فتُخطّيت، وخريطة إيران ← باكستان غابت. بلا موعد أو بلا حجز ← لا تغيير."""
    left = time_left()
    mins = float(((cfg.path("reel.render.budget") or {}).get("download_reserve") or {}).get(stage, 0) or 0)
    prev = reel_clips.DEADLINE["at"]
    if left is None or mins <= 0:
        return lambda: None
    at = float(_BUDGET["deadline"]) - mins * 60.0
    reel_clips.set_deadline(at if prev is None else min(float(prev), at))
    return lambda: reel_clips.set_deadline(prev)


# الذاكرة والقرص أثناء التركيب (تشغيلة 170، 10/12): أُوقف التركيب من خارجه بلا أثر، والمرجَّح أن آلة Actions نفدت ذاكرتها أو امتلأ
# قرصها، ولا شيء في السجل يقول أيهما. كل علامة مرحلة تقرأ الاثنين، وخيط جانبي يقرؤهما كل sample_seconds لأن الموت وقع وسط مشهد
# بلا علامة مرحلة ساعتين ونصفًا. أرقام وحدها، تُحفظ في render_timing.resources
_RESOURCES: dict = {"paths": [], "samples": [], "min_mem": None, "min_disk": None, "last": None, "stop": None}


def resource_snapshot(paths: list | None = None) -> dict:
    """ذاكرة الآلة المتاحة (MemAvailable، ومعها ما تستعمله العمليات كلها: ffmpeg والمفرِّغ لا هذه العملية وحدها) وأقل مساحة
    حرّة على أقراص المسارات المعطاة، بالميغابايت. ما تعذّرت قراءته يغيب ولا يرفع."""
    out: dict = {}
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if rest.strip():
                info[key] = int(rest.split()[0])
        if "MemAvailable" in info:
            out["mem_free_mb"] = round(info["MemAvailable"] / 1024)
            if "MemTotal" in info:
                out["mem_used_mb"] = round((info["MemTotal"] - info["MemAvailable"]) / 1024)
        if "SwapTotal" in info and "SwapFree" in info and info["SwapTotal"]:
            out["swap_used_mb"] = round((info["SwapTotal"] - info["SwapFree"]) / 1024)
    except Exception:  # noqa: BLE001 -- خارج لينكس لا meminfo
        pass
    # ما تستعمله هذه العملية وعمليات ffmpeg الجارية: يقول أيهما أكل الذاكرة إن نفدت
    try:
        own, ff = 0, 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                lines = Path(f"/proc/{pid}/status").read_text().splitlines()
            except OSError:
                continue
            name = lines[0].split(":", 1)[-1].strip() if lines else ""
            rss = next((int(x.split()[1]) for x in lines if x.startswith("VmRSS:")), 0)
            if int(pid) == os.getpid():
                own = rss
            elif name == "ffmpeg":
                ff += rss
        out["proc_rss_mb"] = round(own / 1024)
        if ff:
            out["ffmpeg_rss_mb"] = round(ff / 1024)
    except Exception:  # noqa: BLE001
        pass
    free = []
    for p in paths or []:
        try:
            free.append(shutil.disk_usage(p).free)
        except Exception:  # noqa: BLE001
            continue
    if free:
        out["disk_free_mb"] = round(min(free) / 1048576)
    return out


def resource_text(snap: dict) -> str:
    parts = []
    if "mem_free_mb" in snap:
        parts.append(f"ذاكرة متاحة {snap['mem_free_mb']} MB" + (f" (مستعملة {snap['mem_used_mb']})" if "mem_used_mb" in snap else ""))
    if "proc_rss_mb" in snap:
        parts.append(f"بايثون {snap['proc_rss_mb']} MB")
    if snap.get("ffmpeg_rss_mb"):
        parts.append(f"ffmpeg {snap['ffmpeg_rss_mb']} MB")
    if snap.get("swap_used_mb"):
        parts.append(f"swap {snap['swap_used_mb']} MB")
    if "disk_free_mb" in snap:
        parts.append(f"قرص حرّ {snap['disk_free_mb']} MB")
    return " · ".join(parts)


def _note_resources(cfg, label: str) -> dict:
    """يقرأ الذاكرة والقرص ويحفظ أقلهما ويكتب سطرًا في سجل Actions، وتحذيرًا ::warning:: حين ينزل أحدهما تحت حدّه."""
    rc = cfg.path("reel.render.resources") or {}
    if not rc.get("enabled"):
        return {}
    snap = resource_snapshot(_RESOURCES.get("paths"))
    if not snap:
        return {}
    minutes = None
    if _BUDGET.get("start") is not None:
        minutes = round((time.monotonic() - float(_BUDGET["start"])) / 60.0, 1)
    _RESOURCES["last"] = dict(snap, stage=label, **({"minute": minutes} if minutes is not None else {}))
    for key, slot in (("mem_free_mb", "min_mem"), ("disk_free_mb", "min_disk")):
        if key in snap and (_RESOURCES[slot] is None or snap[key] < _RESOURCES[slot]):
            _RESOURCES[slot] = snap[key]
    samples = _RESOURCES["samples"]
    samples.append(_RESOURCES["last"])
    keep = int(rc.get("keep", 60) or 60)
    if len(samples) > keep:
        del samples[: len(samples) - keep]
    log.info("📈 %s · %s", label, resource_text(snap))
    low = []
    if "mem_free_mb" in snap and snap["mem_free_mb"] < float(rc.get("warn_mem_mb", 0) or 0):
        low.append("الذاكرة")
    if "disk_free_mb" in snap and snap["disk_free_mb"] < float(rc.get("warn_disk_mb", 0) or 0):
        low.append("القرص")
    if low:
        print(f"::warning::تركيب الريل: نقص {' و'.join(low)} عند {label} — {resource_text(snap)}", flush=True)
    return snap


def resources_start(cfg, paths: list) -> None:
    """يبدأ قراءة الذاكرة والقرص لتركيب واحد، وخيطًا جانبيًا يقرؤهما كل sample_seconds حتى resources_stop."""
    import threading
    resources_stop()
    _RESOURCES.update({"paths": [str(p) for p in paths if p], "samples": [], "min_mem": None, "min_disk": None, "last": None})
    rc = cfg.path("reel.render.resources") or {}
    if not rc.get("enabled"):
        return
    _ffmpeg_guard_start(cfg)
    every = float(rc.get("sample_seconds", 0) or 0)
    if every <= 0:
        return
    stop = threading.Event()
    _RESOURCES["stop"] = stop

    def _loop():
        while not stop.wait(every):
            try:
                _note_resources(cfg, _BUDGET.get("stage") or "?")
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=_loop, name="reel-resources", daemon=True).start()


def resources_stop() -> None:
    for key in ("stop", "guard_stop"):
        stop = _RESOURCES.get(key)
        if stop is not None:
            stop.set()
        _RESOURCES[key] = None


# حارس ذاكرة ffmpeg (تشغيلة 172، 10/12): أمر ffmpeg واحد في لوحة الإجابات بلغ 14.8 GB في أقل من دقيقة فنفدت ذاكرة الآلة (16 GB)
# وأُوقفت الوظيفة كلها: لا ريل ولا إيداع ولا رفع، وضاع معها أمر ffmpeg الذي يفسّر السبب. الحارس يقتل أمر ffmpeg المتضخم وحده قبل
# أن تنفد الذاكرة، فيفشل الريل بسببه وتبقى الوظيفة حيّة فتودِع وتكمل، ويحفظ الأمر كاملًا وفحص مدخلاته في المستودع الخاص
_FFMPEG_KILLED: dict = {}


def _ffmpeg_children() -> list[tuple[int, int, int]]:
    """عمليات ffmpeg التي أطلقتها هذه العملية (الأب = نحن): [(pid، الذاكرة بالكيلوبايت)]. ffmpeg غيرنا على الآلة لا يُمسّ."""
    me, out = os.getpid(), []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            lines = Path(f"/proc/{pid}/status").read_text().splitlines()
        except OSError:
            continue
        info = {k: v.strip() for k, _, v in (ln.partition(":") for ln in lines)}
        if info.get("Name") != "ffmpeg" or info.get("PPid") != str(me):
            continue
        rss = int((info.get("VmRSS") or "0 kB").split()[0])
        out.append((int(pid), rss, 0))
    return out


def ffmpeg_guard_verdict(children: list, mem_free_mb: float | None, gcfg: dict) -> int | None:
    """أيّ ffmpeg يُقتل؟ دالة خالصة: الأكبر ذاكرةً إن تجاوز max_ffmpeg_mb، أو إن نزلت ذاكرة الآلة المتاحة تحت min_free_mb وهو
    فوق floor_mb (فلا يُقتل أمر صغير بريء حين يأكل غيرُه الذاكرة). None ← لا شيء."""
    if not children:
        return None
    pid, rss, _ = max(children, key=lambda c: c[1])
    mb = rss / 1024
    if mb > float(gcfg.get("max_ffmpeg_mb", 0) or 0) > 0:
        return pid
    low = float(gcfg.get("min_free_mb", 0) or 0)
    if mem_free_mb is not None and low > 0 and mem_free_mb < low and mb > float(gcfg.get("floor_mb", 0) or 0):
        return pid
    return None


def _ffmpeg_inputs(argv: list[str]) -> list[str]:
    """ملفات مدخلات أمر ffmpeg (ما بعد -i) غير المولَّدة (lavfi)."""
    out = []
    for k, a in enumerate(argv[:-1]):
        if a == "-i" and Path(argv[k + 1]).suffix and not argv[k + 1].startswith(("color=", "anullsrc", "sine=")):
            out.append(argv[k + 1])
    return out


def _probe_inputs(paths: list[str]) -> list[dict]:
    """فحص ffprobe لكل مدخل: الحاوية ومددها وبداية أزمنتها، والصورة (الترميز والأبعاد والمعدل)، والصوت — ما يفسّر تضخّمًا
    (أزمنة تبدأ بعيدًا، معدل متغيّر، مقطع أطول من المتوقع). أرقام ومسارات وحدها."""
    rows = []
    probe = shutil.which("ffprobe")
    for p in paths:
        row: dict = {"file": Path(p).name}
        if probe and Path(p).suffix.lower() not in (".png", ".jpg", ".jpeg", ".txt"):
            try:
                pr = subprocess.run([probe, "-v", "error", "-show_entries",
                                     "format=duration,start_time,size:stream=codec_type,codec_name,width,height,r_frame_rate,"
                                     "avg_frame_rate,start_time,duration,nb_frames", "-of", "json", p],
                                    capture_output=True, text=True, timeout=20)
                data = json.loads(pr.stdout or "{}")
                row["format"] = data.get("format")
                row["streams"] = data.get("streams")
            except Exception as exc:  # noqa: BLE001
                row["error"] = str(exc)[:120]
        rows.append(row)
    return rows


def _ffmpeg_kill(pid: int, rss_kb: int, mem_free_mb, cfg) -> None:
    """يقتل ffmpeg المتضخم ويحفظ أمره ومدخلاته: الأمر كاملًا وفحص مدخلاته في ملف بمجلد التشخيص (المستودع الخاص)، وسطر خطأ بالمرحلة
    والذاكرة وملفات المدخلات في سجل Actions."""
    import signal
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        argv = [a.decode("utf-8", "replace") for a in argv if a]
    except OSError:
        argv = []
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return
    stage = _BUDGET.get("stage") or "?"
    info = {"pid": pid, "rss_mb": round(rss_kb / 1024), "mem_free_mb": mem_free_mb, "stage": stage,
            "at": datetime.now(timezone.utc).isoformat()}
    _FFMPEG_KILLED.clear()
    _FFMPEG_KILLED.update(info)
    files = _ffmpeg_inputs(argv)
    try:
        diag = _RESOURCES.get("diag_dir")
        if diag:
            ddir = Path(diag)
            ddir.mkdir(parents=True, exist_ok=True)
            out = ddir / f"ffmpeg_oom_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.json"
            out.write_text(json.dumps(dict(info, draft=_RESOURCES.get("draft"), argv=argv, inputs=_probe_inputs(files)),
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            _FFMPEG_KILLED["diag"] = out.name
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر حفظ تشخيص ffmpeg: %s", str(exc)[:150])
    names = "، ".join(Path(f).name for f in files)[:600]
    print(f"::error::تركيب الريل: أُوقف ffmpeg عند {stage} بعد أن بلغ {info['rss_mb']} MB (ذاكرة متاحة {mem_free_mb} MB) — "
          f"مدخلاته: {names}", flush=True)


def _ffmpeg_guard_start(cfg) -> None:
    import threading
    gcfg = (cfg.path("reel.render.resources") or {}).get("ffmpeg_guard") or {}
    _FFMPEG_KILLED.clear()
    if not gcfg.get("enabled") or not Path("/proc").is_dir():
        return
    every = max(0.2, float(gcfg.get("poll_seconds", 2) or 2))
    stop = threading.Event()
    _RESOURCES["guard_stop"] = stop

    def _loop():
        while not stop.wait(every):
            try:
                kids = _ffmpeg_children()
                if not kids:
                    continue
                free = resource_snapshot().get("mem_free_mb")
                pid = ffmpeg_guard_verdict(kids, free, gcfg)
                if pid is not None:
                    _ffmpeg_kill(pid, dict((c[0], c[1]) for c in kids)[pid], free, cfg)
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=_loop, name="reel-ffmpeg-guard", daemon=True).start()


def ffmpeg_killed_reason(cfg) -> str | None:
    """سبب فشل الريل حين قتل الحارس ffmpeg في هذا التركيب، وإلا None."""
    if not _FFMPEG_KILLED:
        return None
    k = _FFMPEG_KILLED
    return cfg.path("reel.render.texts.render_ffmpeg_oom").format(
        stage=k.get("stage", "?"), mb=k.get("rss_mb", "?"), free=k.get("mem_free_mb", "?"), diag=k.get("diag") or "—")


def resources_report() -> dict:
    """ما يُحفظ في render_timing.resources: أقل ذاكرة متاحة وأقل قرص حرّ وآخر قراءة وآخر القراءات."""
    if not _RESOURCES.get("samples"):
        return {}
    out = {k: v for k, v in (("min_mem_free_mb", _RESOURCES["min_mem"]), ("min_disk_free_mb", _RESOURCES["min_disk"]),
                             ("last", _RESOURCES["last"])) if v is not None}
    out["samples"] = list(_RESOURCES["samples"])
    return out


# الإشارة التي أوقفت التركيب من خارجه: main يقف بعدها ولا يبدأ ريلًا آخر
_TERMINATED: dict = {"signal": None}


def _arm_terminate():
    """SIGTERM وSIGINT يرفعان RenderTerminated في الخيط الرئيس فيُسجَّل السبب والمحاولة (render_draft). يعيد دالة الإبطال.
    خارج الخيط الرئيس لا شيء."""
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    def _stop(signum, frame):  # noqa: ARG001
        name = signal.Signals(signum).name
        _TERMINATED["signal"] = name
        raise RenderTerminated(_BUDGET.get("stage") or "", name)
    prev = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev[sig] = signal.signal(sig, _stop)
        except (ValueError, OSError):
            continue

    def _disarm():
        for sig, handler in prev.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    return _disarm


def cleanup_after_join(tmp: Path, keep: list) -> dict:
    """يحذف ملفات المشاهد المؤقتة بعد ضمّها (طلب صاحب المشروع 10/12): ملفات كل مشهد وإطاراتها PNG والمقاطع الخام لا يحتاجها
    ما بعد الضمّ، والتمريرة الأخيرة تقرأ الملف المضموم وحده (والشعار تعيد قصّه)؛ بقاؤها يملأ قرص الآلة حتى نهاية التركيب.
    يعيد عدد ما حُذف وحجمه."""
    kept = {Path(k).resolve() for k in keep}
    count, size = 0, 0
    for f in sorted(Path(tmp).rglob("*"), key=lambda x: len(x.parts), reverse=True):
        try:
            if f.is_file() and f.resolve() not in kept:
                size += f.stat().st_size
                f.unlink()
                count += 1
            elif f.is_dir() and not any(f.iterdir()):
                f.rmdir()
        except OSError:
            continue
    return {"files": count, "mb": round(size / 1048576)}


def _arm_watchdog(deadline: float | None):
    """منبّه عند موعد التوقف يرفع RenderTimeout في الخيط الرئيس أينما كان التركيب (تنزيل، ffmpeg، نداء نموذج). يعيد دالة
    إبطاله. بلا موعد أو خارج الخيط الرئيس أو بلا SIGALRM ← لا منبّه."""
    import signal
    import threading
    if deadline is None or not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        return lambda: None

    def _ring(signum, frame):  # noqa: ARG001
        raise RenderTimeout(_BUDGET.get("stage") or "")
    prev = signal.signal(signal.SIGALRM, _ring)
    signal.setitimer(signal.ITIMER_REAL, max(float(deadline) - time.time(), 1.0))

    def _disarm():
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prev)
    return _disarm


# مخبأ المقاطع المنزَّلة بين التشغيلات (19/11): تنزيل المقاطع أكل 21–32 دقيقة من كل تشغيلة قُتلت، فأعادته التشغيلة التالية من
# الصفر وقُتلت في الموضع نفسه. المخبأ في مجلد الريلز بالمستودع الخاص (تودِعه خطوة «رفع الريلز» بلا تعديل workflow): تشغيلة
# انقطعت تترك مقاطعها فتجدها التالية، وتركيب ناجح يحذف ما استعمل
_CLIP_CACHE: dict = {"dir": None, "used": [], "hits": 0}


def _cache_key(vid: str, wstart: int, wend: int, height: int) -> str:
    return f"{vid}_{int(wstart)}_{int(wend)}_{int(height)}"


def _cache_get(deps: Deps, key: str, out: Path) -> Path | None:
    d = _CLIP_CACHE.get("dir")
    if d is None:
        return None
    for src in sorted(Path(d).glob(key + ".*")):
        dst = out.with_suffix(src.suffix)
        try:
            shutil.copyfile(src, dst)
            if {"video", "audio"} <= set(deps.streams(dst)):
                _CLIP_CACHE["used"].append(src)
                _CLIP_CACHE["hits"] += 1
                return dst
        except Exception:  # noqa: BLE001 -- ملف مخبأ تالف يُحذف ويُنزَّل من جديد
            pass
        src.unlink(missing_ok=True)
    return None


def _cache_put(key: str, f: Path, cfg_max_mb: float) -> None:
    d = _CLIP_CACHE.get("dir")
    if d is None:
        return
    try:
        if cfg_max_mb and f.stat().st_size > cfg_max_mb * 1024 * 1024:
            return
        Path(d).mkdir(parents=True, exist_ok=True)
        dst = Path(d) / (key + f.suffix)
        with tempfile.NamedTemporaryFile(dir=d, delete=False) as tmp:
            partial = Path(tmp.name)
        try:
            shutil.copyfile(f, partial)
            partial.replace(dst)
        finally:
            partial.unlink(missing_ok=True)
        _CLIP_CACHE["used"].append(dst)
    except Exception as exc:  # noqa: BLE001 -- المخبأ تحسين: عطله لا يُفشل التركيب
        log.warning("تعذّر حفظ المقطع في المخبأ: %s", str(exc)[:120])


def _cache_open(cfg, reels_dir: Path) -> None:
    """يفتح المخبأ لتركيب واحد ويحذف منه ما جاوز keep_days (مسودة لم تُعَد قط لا تترك ملفاتها إلى الأبد)."""
    cc = cfg.path("reel.render.clip_cache") or {}
    _CLIP_CACHE["used"], _CLIP_CACHE["hits"] = [], 0
    _CLIP_CACHE["dir"] = (Path(reels_dir) / str(cc.get("dir", "_cache"))) if cc.get("enabled") else None
    d = _CLIP_CACHE["dir"]
    if d is None or not d.exists():
        return
    cutoff = time.time() - float(cc.get("keep_days", 3)) * 86400
    for f in d.glob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def prune_old_reels(cfg, reels_dir: Path | None = None, today=None) -> dict:
    """يحذف ملفات الريلات المركَّبة الأقدم من reel.render.retention.keep_days (طلب صاحب المشروع 10/12).

    السبب: مجلد الريلات في المستودع الخاص يكبر بلا حدّ (1.3 GB)، وكل تشغيلة تسحبه كاملًا إلى قرص آلة Actions.
    العمر من اسم مجلد اليوم (YYYY-MM-DD) لا من mtime: السحب من git يجعل mtime كل الملفات لحظة السحب. لا يُحذف ملف ريل
    مسودته ما زالت في drafts/ بحالة من keep_statuses (ينتظر المراجعة أو النشر)، ولا المجلدات التي تبدأ بـ«_» (المؤثرات والمخبأ).
    لا يرفع أبدًا: الحذف تنظيف لا يُفشل التركيب."""
    rc = cfg.path("reel.render.retention") or {}
    out = {"deleted": 0, "kept": 0, "dirs": 0, "bytes": 0}
    if not rc.get("enabled"):
        return out
    try:
        base = Path(reels_dir) if reels_dir else REELS_DIR
        if not base.exists():
            return out
        # لا أقل من 30 يومًا: أقصر من ذلك قد يحذف ريلًا لم يُراجَع بعد
        keep = max(30, int(rc.get("keep_days", 30)))
        now = today or datetime.now(timezone.utc).date()
        cache = base / "_sentence_audio"
        if not cache.is_symlink():
            for entry in cache.glob("*.mp3"):
                if not re.fullmatch(r"[0-9a-f]{64}\.mp3", entry.name) or entry.is_symlink():
                    continue
                try:
                    if (now - datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc).date()).days > keep:
                        entry.unlink()
                except OSError:
                    continue
        statuses = set(rc.get("keep_statuses") or [])
        protected = set()
        for p in store.DRAFTS_DIR.glob("*/*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 -- مسودة تالفة لا تحمي شيئًا ولا توقف التنظيف
                continue
            if d.get("status") in statuses:
                protected.add(p.stem)
        for day in sorted(base.iterdir()):
            if not day.is_dir() or day.name.startswith("_"):
                continue
            try:
                dt = datetime.strptime(day.name, "%Y-%m-%d").date()
            except ValueError:
                continue
            if (now - dt).days <= keep:
                continue
            for f in day.iterdir():
                if not f.is_file():
                    continue
                if f.stem in protected:
                    out["kept"] += 1
                    continue
                out["bytes"] += f.stat().st_size
                f.unlink()
                out["deleted"] += 1
            if not any(day.iterdir()):
                day.rmdir()
                out["dirs"] += 1
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر حذف الريلات القديمة: %s", str(exc)[:150])
    return out


def _cache_clear_used() -> None:
    for f in set(_CLIP_CACHE.get("used") or []):
        Path(f).unlink(missing_ok=True)
    _CLIP_CACHE["used"] = []


def budget_report() -> dict:
    """ما يُحفظ على المسودة عن الميزانية (render_budget): لا شيء إن لم تُتخطَّ مرحلة."""
    if _BUDGET.get("start") is None or not _BUDGET["skipped"]:
        return {}
    return {"minutes": round((time.monotonic() - float(_BUDGET["start"])) / 60.0, 1), "skipped": list(_BUDGET["skipped"])}


# ───────────────────────────── الاعتماديات القابلة للحقن ─────────────────────────────


def probe_duration(path) -> float | None:
    """مدة ملف وسائط بالثواني من ffmpeg نفسه (لا ffprobe: يكفي ما نحتاجه أصلًا لتركيبه)."""
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001 -- غياب المدة يعني الرجوع إلى المقدَّرة لا فشل التركيب
        return None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None


def probe_stream_durations(path) -> tuple[float | None, float | None]:
    """(مدة مسار الصورة، مدة مسار الصوت) كلٌّ على حدة بـffprobe (Issue #1436): مدة الحاوية هي الأطول بين المسارين فلا تكشف
    مشهدًا صوته أطول من صورته. مسار غائب أو N/A ← None لذاك المسار؛ عطل ffprobe كله ← (None, None) فيرجع المستدعي للمقيسة."""
    out: list[float | None] = []
    for sel in ("v:0", "a:0"):
        try:
            proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", sel, "-show_entries", "stream=duration",
                                   "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
            out.append(float((proc.stdout or "").strip().splitlines()[0].strip(",")) if proc.returncode == 0 else None)
        except Exception:  # noqa: BLE001 -- غياب القياس يعني الرجوع إلى مدة الحاوية لا فشل التركيب
            out.append(None)
    return out[0], out[1]


def probe_video_seconds(path, fps: float) -> float | None:
    """مدة الصورة الفعلية بعدد حزمها (تشغيلة 178): مدة المسار في بيانات MP4 قد تزيد على ما فيه من إطارات (مشهد خلفيته انتهت قبله،
    أو ملف مضموم بلا ترميز فيه فجوة)، وxfade يقف عند آخر إطار حقيقي فيضيع كل ما بعده من الريل. عدّ الحزم بلا فكّ سريع.
    تعذّر القياس ← None فيبقى المستدعي على مدة البيانات."""
    try:
        proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                               "stream=nb_read_packets", "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=120)
        if proc.returncode:
            return None
        lines = [x.strip().strip(",") for x in (proc.stdout or "").splitlines() if x.strip().strip(",")]
        return int(lines[0]) / float(fps) if lines else 0.0
    except Exception:  # noqa: BLE001 -- القياس تشخيص: غيابه لا يُفشل التركيب
        return None


def scene_fix_plan(v: float, a: float, tol: float = 0.05) -> dict:
    """ما يلزم لتساوي مسارَي مشهد: صوت أطول ← تمديد الصورة بتثبيت آخر إطار، صورة أطول ← تمديد الصوت بصمت؛ ضمن tol لا شيء."""
    diff = a - v
    if diff > tol:
        return {"pad_video": round(diff, 3), "pad_audio": 0.0}
    if -diff > tol:
        return {"pad_video": 0.0, "pad_audio": round(-diff, 3)}
    return {"pad_video": 0.0, "pad_audio": 0.0}


def probe_streams(path) -> set[str]:
    """أنواع مسارات ملف وسائط ({"video","audio"}) بـffprobe؛ تعذّر القراءة يرفع فيُعدّ المقطع غير صالح (Issue #1406)."""
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("ffprobe فشل: " + " ".join((proc.stderr or "").split())[-150:])
    return {ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}


def _detect_faces(clip, fractions) -> tuple[int, int, list[float]]:
    """لقطات من المقطع المنزَّل عند نِسب مدته، ومركز أكبر وجه في كل منها بكاشف imaging.
    يرفع إن تعذّر قراءة المقطع؛ والمستدعي يعود إلى نافذة المنتصف."""
    import io
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    centers, size = [], None
    for f in fractions:
        out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * float(f):.2f}", "-i", str(clip),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60).stdout
        if not out:
            continue
        img = Image.open(io.BytesIO(out)).convert("RGB")
        size = img.size
        boxes = imaging.face_boxes(img)
        if boxes:
            x, _, w, _ = max(boxes, key=lambda b: b[2] * b[3])
            centers.append(x + w / 2)
    if size is None:
        raise RuntimeError("تعذّر استخراج لقطة")
    return size[0], size[1], centers


def _extract_gray_frames(clip, fractions) -> list:
    """لقطات رمادية من المقطع المنزَّل بمقاسه الأصلي عند نِسب مدته؛ يرفع إن تعذّر أي استخراج
    (الكاشف يعدّ العطل «غطاء» لأنه الأحوط)."""
    import io

    import numpy as np
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    out = []
    for f in fractions:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * float(f):.2f}", "-i", str(clip),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60).stdout
        if not raw:
            raise RuntimeError("تعذّر استخراج لقطة")
        out.append(np.asarray(Image.open(io.BytesIO(raw)).convert("L")))
    return out


def has_bottom_graphics(frames, crop_x, crop_w, cfg) -> bool:
    """هل في أسفل المقطع شريط أخبار أو لافتة؟ صف «حافة» = نسبة أعمدة نافذة الاقتطاع التي فيها |I(y)−I(y−2)| > grad
    بلغت row_fraction؛ والقرار True إن كان صف واحد حافةً في frame_fraction فأكثر من الإطارات. الشريط ثابت المكان
    في كل اللقطات، أما حواف المشهد فتتحرك. أي عطل في القراءة ← True (الأحوط: غطاء)."""
    try:
        import numpy as np
        dcfg = cfg.path("reel.render.band.cover_detect") or {}
        grad, row_frac = float(dcfg.get("grad", 25)), float(dcfg.get("row_fraction", 0.7))
        frame_frac = float(dcfg.get("frame_fraction", 0.8))
        top_frac = band_top(cfg) / int(cfg.path("reel.render.height"))
        if not frames:
            return True
        counts = None
        for fr in frames:
            g = np.asarray(fr, dtype=np.int16)
            if g.ndim != 2:
                return True
            h, w = g.shape
            cw = int(crop_w) if crop_w else int(h * 9 / 16)
            x0 = int(crop_x) if crop_x is not None else (w - cw) // 2
            y0 = max(2, int(h * top_frac))
            diff = np.abs(g[y0:, x0:x0 + cw] - g[y0 - 2:-2, x0:x0 + cw]) > grad
            edge = (diff.mean(axis=1) >= row_frac).astype(int)
            counts = edge if counts is None else counts + edge
        return bool(counts.max() / len(frames) >= frame_frac)
    except Exception as exc:  # noqa: BLE001 -- الكاشف تحسين: العطل ← غطاء
        log.warning("تعذّر كشف شريط الأسفل فالغطاء: %s", str(exc)[:100])
        return True


def detect_cover(clip_file, crop_x, crop_w, cfg, extractor) -> bool:
    """لقطات samples عند ((k+0.5)/samples) من المدة بدالة الاستخراج ثم الكاشف؛ عطل الاستخراج ← True."""
    try:
        n = max(1, int(cfg.path("reel.render.band.cover_detect.samples", 6)))
        return has_bottom_graphics(extractor(clip_file, [(k + 0.5) / n for k in range(n)]), crop_x, crop_w, cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر استخراج لقطات الكاشف فالغطاء: %s", str(exc)[:100])
        return True


def crop_window(src_w: int, src_h: int, centers: list, mode: str = "face") -> dict:
    """نافذة اقتطاع عرضها ارتفاع_المصدر×9÷16: تتوسّط وسيط مراكز الوجوه وتُحصر في حدود الصورة،
    ولا وجه (أو mode=center) ← المنتصف. {w, x, source}"""
    w = int(src_h * 9 / 16)
    if mode == "face" and centers:
        cs = sorted(centers)
        mid = cs[len(cs) // 2] if len(cs) % 2 else (cs[len(cs) // 2 - 1] + cs[len(cs) // 2]) / 2
        return {"w": w, "h": src_h, "x": int(max(0, min(mid - w // 2, src_w - w))), "source": "face"}
    return {"w": w, "h": src_h, "x": (src_w - w) // 2, "source": "center"}


# ───────────────────── لوحة إجابات السؤال: القصّ والتخطيط (Issue #1615، P2c-1) ─────────────────────

def _even(v: float, hi: float | None = None) -> int:
    """أقرب عدد زوجي (ترميز yuv420p يرفض الأبعاد الفردية)، وبعد التقريب لا يتجاوز hi (ينقص 2 إن تجاوزه)."""
    r = 2 * round(v / 2)
    if hi is not None and r > hi:
        r -= 2
    return int(max(r, 0))


def content_box(frames, cfg) -> tuple[int, int, int, int]:
    """مستطيل الصورة الفعلية (x، y، w، h) بإزالة الأشرطة السوداء من أطراف المقطع (الحماية 1). صف أو عمود أسود = متوسط سطوعه ≤
    panel.bars.threshold في كل اللقطات (الأقصى بينها، فلا يُحسب أسود صفٌّ ظهر فيه شيء في لقطة). الشريط صفوف أو أعمدة سوداء متصلة من
    الحافة نحو الداخل، وما دون panel.bars.min_fraction من البعد لا يُعتمد (حافة داكنة طبيعية). يبقى أقل من نصف العرض أو الارتفاع
    (صورة سوداء كلها أو شبهها) ← الكشف مهمل والإطار كاملًا؛ وأي عطل ← الإطار كاملًا ولا يرفع. الأعمدة تُقاس على الصفوف الباقية
    وحدها كي لا يلوّثها الشريط الأفقي. الأبعاد بمقاس اللقطات نفسه."""
    try:
        import numpy as np
        bc = cfg.path("reel.render.panel.bars") or {}
        thr, min_frac = float(bc.get("threshold", 24)), float(bc.get("min_fraction", 0.03))
        arrs = [np.asarray(f, dtype=np.float64) for f in frames]
        if not arrs or any(a.ndim != 2 for a in arrs):
            raise ValueError("لقطات غير صالحة")
        h, w = arrs[0].shape
        full = (0, 0, int(w), int(h))

        def edges(means, size):
            keep = np.flatnonzero(means > thr)
            if keep.size == 0:
                return size, 0
            a, b = int(keep[0]), int(size - 1 - keep[-1])
            return (a if a >= min_frac * size else 0), (b if b >= min_frac * size else 0)
        top, bottom = edges(np.max([a.mean(axis=1) for a in arrs], axis=0), h)
        if h - top - bottom < h / 2:
            return full
        left, right = edges(np.max([a[top:h - bottom].mean(axis=0) for a in arrs], axis=0), w)
        if w - left - right < w / 2:
            return full
        return (int(left), int(top), int(w - left - right), int(h - top - bottom))
    except Exception as exc:  # noqa: BLE001 -- كشف الأشرطة تحسين لا شرط
        log.warning("تعذّر كشف الأشرطة السوداء فالإطار كاملًا: %s", str(exc)[:100])
        try:
            h, w = frames[0].shape
            return (0, 0, int(w), int(h))
        except Exception:  # noqa: BLE001
            return (0, 0, 0, 0)


def _place_even(lo: int, hi_end: int, size: int, center: float) -> int:
    """موضع زوجي لنافذة طولها size تتوسّط center داخل [lo، hi_end] (كانت داخل fit_crop؛ استُخرجت ليشترك فيها القصّ المتحرك
    فتبقى حدود النافذة واحدة في الثابت والمتحرك)."""
    pos = _even(center - size / 2)
    first = lo + lo % 2
    last = hi_end - size
    last -= last % 2
    return min(max(pos, first), max(last, first))


def crop_x_for_center(content: tuple, w: int, center: float) -> int:
    """x نافذة بعرض w تتوسّط center داخل content بالمعادلة التي تضعها fit_crop نفسها (دالة خالصة)."""
    cx, _cy, cw, _ch = (int(v) for v in content)
    return _place_even(cx, cx + cw, int(w), float(center))


def fit_crop(src_w: int, src_h: int, content: tuple, box_w: int, box_h: int, center_x: float | None, cfg) -> dict:
    """نافذة قصّ بنسبة الصندوق box_w:box_h داخل content (x، y، w، h) (P2c-1). الأصل الارتفاع الكامل: h = ارتفاع الصورة وw = h×نسبة
    الصندوق متمركزة على center_x (المتكلم ثم أكبر وجه، وبلاه منتصف الصورة) ومحصورة داخلها، mode=full_height. مصدر أضيق من الصندوق
    (Shorts، الحماية 2) يملأ العرض ويُقصّ من الارتفاع حول panel.vertical_anchor من ارتفاع الصورة (الوجوه في أعلى الكادر غالبًا)،
    mode=fill_width. القيم زوجية ولا تتجاوز content. تُحسب مرة لكل مقطع ولكل مقاس ولا تلاحق الوجه (الحماية 3). src_w/src_h للتوقيع
    ومطابقة نداءات القصّ الأخرى؛ الحدود من content."""
    cx, cy, cw, ch = (int(v) for v in content)
    anchor = float(cfg.path("reel.render.panel.vertical_anchor", 0.4))
    if cw * box_h >= ch * box_w:
        h = _even(ch, ch)
        w = _even(h * box_w / box_h, cw)
        mid = cx + cw / 2 if center_x is None else float(center_x)
        return {"x": _place_even(cx, cx + cw, w, mid), "y": cy + cy % 2, "w": w, "h": h, "mode": "full_height"}
    w = _even(cw, cw)
    h = _even(w * box_h / box_w, ch)
    return {"x": cx + cx % 2, "y": _place_even(cy, cy + ch, h, cy + ch * anchor), "w": w, "h": h, "mode": "fill_width"}


# ───────────── نافذة الكلام تتبع المتحدث (ريل 1913، قرار صاحب المشروع) ─────────────
#
# الحادثة: مقطع بهنام طالب لو ظهر نصفه الأول بلا وجهه لأن القناة عرضته في وسط شاشتها ثم نقلته إلى يمينها، والقصّ يُحسب مرة
# واحدة لكل مقطع بوسيط موضع وجهه (الحماية 3 في fit_crop). القرار: تتحرك النافذة معه — لا بملاحقة الوجه إطارًا بإطار (ترتجف
# الصورة وتكشف ارتجاف الكاشف نفسه)، بل كما يحرّك مصوّر كاميرته: يسكن ما دام في الكادر، فإذا خرج عن منطقة ميتة وثبت خارجها
# ثانيةً أو جزءها انتقل إليه بحركة ناعمة واحدة ثم سكن.


def camera_samples(path: list, boxes_per_frame: list) -> list[tuple[int, float]]:
    """مواضع المتكلم لكل لقطة [(فهرس اللقطة، مركزه الأفقي)] (دالة خالصة): موضع مساره إن كان فيه، وإلا — إن لم يكن في اللقطة
    إلا وجه واحد — ذلك الوجه. السبب من الحادثة نفسها: نقل القناة المتحدث من وسط شاشتها إلى يمينها يقطع مساره مسارين (البعد
    أكبر من speaker.link)، فمسار المختار وحده يغطي نصف المقطع ولا يقول شيئًا عن نصفه الآخر. وجهان في اللقطة ← تُهمل، فلا
    تنتقل الكاميرا تخمينًا إلى وجه ليس وجهه."""
    have = {int(k): float(c) for k, c in path or []}
    out: list[tuple[int, float]] = []
    for k, boxes in enumerate(boxes_per_frame or []):
        if k in have:
            out.append((k, have[k]))
        elif len(boxes or []) == 1:
            box = boxes[0]
            out.append((k, float(box[0]) + float(box[2]) / 2))
    # مسار بلا لقطات (مزيَّف لا يمرّر الصناديق) يبقى كما هو
    return out or sorted(have.items())


def _unit(vec):
    import numpy as np
    arr = np.asarray(vec, dtype=np.float64).ravel()
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm else arr


def identity_samples(path: list, boxes_per_frame: list, embeddings: list | None, cfg) -> tuple[list, dict]:
    """مواضع المتكلم لكل لقطة بهويته لا بموضعه (ريل c28aa5d5bfea): بصمة وجهه (SFace) من لقطات مساره المختار، ثم في كل لقطة
    الوجه الأقرب إليها بجيب التمام ≥ crop.identity.threshold أينما كان في الشاشة ومهما كان معه من وجوه (دالة خالصة).
    السبب: الربط بالموضع (speaker.link) يقطع مسار المتحدث عند كل قطع في تخطيط القناة (شاشة مقسومة ← شاشته كاملة)، والاحتياط
    بالوجه الوحيد (camera_samples) يُهمل كل لقطة معه فيها وجه آخر — فبقيت النافذة على موضعه القديم ووجهه خارجها.
    embeddings قائمة لكل لقطة موازية لصناديقها (بصمة أو None). بلا بصمات كافية للمرجع ← camera_samples كما كان.
    يعيد (المواضع [(فهرس، مركز)]، إحصاء {ref, matched, path, single})."""
    import numpy as np
    ic = cfg.path("reel.render.crop.identity") or {}
    fallback = camera_samples(path, boxes_per_frame)
    if not ic.get("enabled") or not embeddings:
        return fallback, {}
    have = {int(k): float(c) for k, c in path or []}

    def emb_at(k, center):
        # بصمة الصندوق الذي مركزه مركز المسار في تلك اللقطة
        for box, emb in zip(boxes_per_frame[k] or [], embeddings[k] or []):
            if emb is not None and abs(float(box[0]) + float(box[2]) / 2 - center) < 1.0:
                return emb
        return None
    refs = [e for k, c in have.items() if k < len(embeddings) and (e := emb_at(k, c)) is not None]
    if len(refs) < int(ic.get("min_ref", 2)):
        return fallback, {"ref": len(refs)}
    ref = _unit(np.mean([_unit(e) for e in refs], axis=0))
    thr = float(ic.get("threshold", 0.363))
    out: list[tuple[int, float]] = []
    stats = {"ref": len(refs), "matched": 0, "path": 0, "single": 0}
    for k, boxes in enumerate(boxes_per_frame or []):
        embs = list(embeddings[k] or []) if k < len(embeddings) else []
        best = None
        for box, emb in zip(boxes or [], embs):
            if emb is None:
                continue
            sim = float(np.dot(ref, _unit(emb)))
            if sim >= thr and (best is None or sim > best[0]):
                best = (sim, float(box[0]) + float(box[2]) / 2)
        if best is not None:
            out.append((k, best[1]))
            stats["matched"] += 1
        elif any(e is not None for e in embs):
            # وجوه بصماتها لغيره: المتحدث ليس في اللقطة فلا موضع (ولا تخمين بالمسار ولا بالوجه الوحيد)
            continue
        elif k in have:
            # الكاشف رأى الوجه ومحرّك البصمة لم يره (أصغر من min_face): موضع المسار كما كان
            out.append((k, have[k]))
            stats["path"] += 1
        elif len(boxes or []) == 1:
            box = boxes[0]
            out.append((k, float(box[0]) + float(box[2]) / 2))
            stats["single"] += 1
    return (out or fallback), stats


def parse_scene_cuts(stderr: str, min_gap: float = 0.5) -> list[float]:
    """لحظات القطع (ثواني الملف) من مخرج ffmpeg «select=gt(scene,..),showinfo» (دالة خالصة): pts_time لكل إطار اجتاز العتبة،
    مرتبة، وما يقع بعد قطع بأقل من min_gap يُدمج فيه (وميض انتقال القناة يعطي إطارين متتاليين)."""
    out: list[float] = []
    for m in re.finditer(r"pts_time:\s*([0-9.]+)", stderr or ""):
        t = float(m.group(1))
        if not out or t - out[-1] >= min_gap:
            out.append(round(t, 3))
    return out


def camera_keys(samples: list, content: tuple, w: int, cfg, cuts: list | tuple = ()) -> list[tuple[float, int]]:
    """مفاتيح حركة نافذة الكلام [(ثانية المشهد، x)] من مواضع وجه المتكلم [(ثانية المشهد، مركزه الأفقي)] (دالة خالصة).
    الأول عند 0 = موضعه أول المقطع (لا وسيط المقطع كله). الحركة تلزمها ثلاثة شروط: خروج المركز عن deadzone × عرض النافذة من
    موضع الكاميرا، وبقاؤه خارجها confirm_seconds (لفتة رأس أو خطأ كشف في لقطة لا تحرّك شيئًا)، ومرور hold_seconds على آخر
    حركة؛ وبسقف max_moves. لا حركة أو مواضع أقل من min_samples ← [] فيبقى القصّ الثابت كما كان.
    التأكيد بالزمن وحده كان يمنع كل حركة في مقطع طويل (ريل c28aa5d5bfea): المعدل ينخفض إلى max_frames ÷ المدة (1.6 لقطة/ث لمقطع
    38 ث) فلا تقع لقطتان في confirm_seconds (0.6) أبدًا؛ فالنافذة تشمل أيضًا أول confirm_samples لقطات بعد الخروج أيًّا كان زمنها.
    cuts (ثواني المشهد): قطع في المصدر يقع بين اللقطة السابقة ولقطة الخروج ← قفزة في لحظة القطع نفسها لا انزلاق بعدها (القناة
    قطعت فنقطع معها، والانزلاق يُظهر الفراغ ثانية ونصفًا)، ولا ينتظر hold_seconds."""
    fc = cfg.path("reel.render.crop.follow") or {}
    rows = sorted((float(t), float(c)) for t, c in samples or [])
    if not fc.get("enabled") or len(rows) < int(fc.get("min_samples", 6)):
        return []
    # وسيط ثلاثة متتالية: الكاشف يزيح مركز الوجه بضع بكسلات بين لقطة ولقطة، والوسيط يحذف اللقطة الشاذة بلا تمويه الانتقال
    smooth = []
    for j, (t_j, _c) in enumerate(rows):
        near = sorted(c for _t, c in rows[max(j - 1, 0):j + 2])
        smooth.append((t_j, near[len(near) // 2]))
    xs = [(t_j, crop_x_for_center(content, w, c)) for t_j, c in smooth]
    dead = float(fc.get("deadzone", 0.15)) * float(w)
    confirm = float(fc.get("confirm_seconds", 0.6))
    move = float(fc.get("move_seconds", 0.8))
    hold = float(fc.get("hold_seconds", 1.2))
    need = max(int(fc.get("confirm_samples", 2)), 2)
    ramp = float(fc.get("cut_ramp", 0.001))
    cut_list = sorted(float(c) for c in cuts or [])
    cur = xs[0][1]
    keys: list[tuple[float, int]] = [(0.0, cur)]
    allowed, moves = 0.0, 0
    for j, (t_j, x_j) in enumerate(xs):
        if abs(x_j - cur) <= dead or moves >= int(fc.get("max_moves", 4)):
            continue
        t_prev = xs[j - 1][0] if j else -1.0
        cut = next((c for c in cut_list if t_prev < c <= t_j and c > keys[-1][0]), None)
        if t_j < allowed and cut is None:
            continue
        tail = xs[j:]
        win_rows = [r for r in tail if r[0] <= t_j + confirm] or tail[:1]
        if len(win_rows) < need:
            win_rows = tail[:need]
        win = [x for _t, x in win_rows]
        span = win_rows[-1][0] - t_j
        if len(win) < need or span < confirm / 2 or any(abs(x - cur) <= dead for x in win):
            continue
        new = sorted(win)[len(win) // 2]
        if cut is not None:
            keys.append((round(max(cut - ramp, keys[-1][0]), 3), cur))
            keys.append((round(max(cut, keys[-1][0] + ramp), 3), new))
            cur, allowed, moves = new, cut + hold, moves + 1
            continue
        keys.append((round(t_j, 3), cur))        # سكون حتى هذه اللحظة ثم حركة: المفتاحان يجعلان القطعة السابقة ثابتة
        keys.append((round(t_j + move, 3), new))
        cur, allowed, moves = new, t_j + move + hold, moves + 1
    return keys if moves else []


def camera_x(t: float, keys: list) -> float:
    """موضع نافذة الكلام عند الزمن t من مفاتيحها (دالة خالصة): انتقال ناعم (smoothstep) بين كل مفتاحين، وثابت قبل الأول
    وبعد الأخير. مطابقة حرفًا بحرف لتعبير camera_x_expr."""
    x = float(keys[0][1])
    for (ta, xa), (tb, xb) in zip(keys, keys[1:]):
        if tb <= ta:
            continue
        p = min(max((t - ta) / (tb - ta), 0.0), 1.0)
        x += (float(xb) - float(xa)) * (p * p * (3 - 2 * p))
    return x


def camera_x_expr(keys: list) -> str:
    """تعبير ffmpeg لدالة camera_x نفسها بالمعادلة حرفًا بحرف، بلا if/lt (القصّ بـmin/max) فيُقيَّم بالمتغير t."""
    out = _fmt(float(keys[0][1]))
    for (ta, xa), (tb, xb) in zip(keys, keys[1:]):
        if tb <= ta or xb == xa:
            continue
        p = f"min(max((t-{_fmt(ta)})/{_fmt(tb - ta)},0),1)"
        out += f"+({_fmt(float(xb) - float(xa))})*({p}*{p}*(3-2*{p}))"
    return out


def follow_crop_expr(c: dict, keys: list) -> str:
    """تعبير قصّ أفقيّه متحرك. crop يُقيّم x وy لكل إطار أصلًا (العلامة T في خياراته) فلا يحتاج eval، وليس له خيار eval
    من أصله: تمريره يرفضه ffmpeg («Option not found») فيفشل التركيب كله — جُرّب على ffmpeg 6.1."""
    return f"crop=w={int(c['w'])}:h={int(c['h'])}:x='{camera_x_expr(keys)}':y={int(c['y'])}"


def camera_moves(keys: list) -> int:
    return sum(1 for (_ta, xa), (_tb, xb) in zip(keys, keys[1:]) if xa != xb)


def panel_layout(n: int, cfg) -> dict:
    """تخطيط لوحة n إجابات على الشاشة (P2c-1): tiles مستطيلات (x، y، w، h) بلا تداخل تغطي الشاشة (n=1 بلا بلاطات؛ 2 نصفان فوق
    بعض؛ 3 أثلاث؛ 4 شبكة 2×2 بترتيب من الأعلى ومن اليمين؛ ما فوق 4 صفوف متساوية)، وframe الإطار البارز من panel.frame متمركزًا أفقيًا."""
    rc = cfg.path("reel.render")
    W, H = int(rc["width"]), int(rc["height"])
    fc = rc["panel"]["frame"]
    fw, fh = int(fc["width"]), int(fc["height"])
    if n <= 1:
        tiles: list = []
    elif n == 4:
        tiles = [(W // 2, 0, W // 2, H // 2), (0, 0, W // 2, H // 2), (W // 2, H // 2, W // 2, H // 2), (0, H // 2, W // 2, H // 2)]
    else:
        th = H // n
        tiles = [(0, k * th, W, th if k < n - 1 else H - k * th) for k in range(n)]
    return {"tiles": tiles, "frame": ((W - fw) // 2, int(fc["top"]), fw, fh)}


# ───────────────────── حركة الانبثاق في لوحة الإجابات (Issue #1618، P2c-2) ─────────────────────

def pop_progress(t: float, a: float, b: float, cfg) -> float:
    """معامل انبثاق بلاطة الإجابة عند الزمن t بين 0 (في البلاطة) و1 (في الإطار البارز) لإجابة نافذتها [a، b] (دالة خالصة).
    يكبر في أول pop.grow بتباطؤ في الآخر (1−(1−p)³)، يثبت على 1، ثم يعود في آخر pop.shrink بتسارع (1−q³)؛ وخارج النافذة 0.
    الكبر قبل الكلام والعودة بعده لأن المقطع يبدأ قبل كلامه وينتهي بعده بثانية."""
    pc = cfg.path("reel.render.panel.pop")
    grow, shrink = float(pc["grow"]), float(pc["shrink"])
    if t <= a or t >= b:
        return 0.0
    p = min(max((t - a) / grow, 0.0), 1.0)
    q = min(max((t - (b - shrink)) / shrink, 0.0), 1.0)
    return (1 - (1 - p) ** 3) * (1 - q ** 3)


def _pop_expr(cfg, a: float, b: float, var: str = "t") -> str:
    """تعبير ffmpeg لدالة pop_progress نفسها بالمعادلة حرفًا بحرف، بلا if/lt (القصّ بـmin/max) ليُقيَّم بالمتغير t في الاختبار.
    الضرب up×down: قبل a يكون up=0 وبعد b يكون down=0، فلا حاجة لتفرّع."""
    pc = cfg.path("reel.render.panel.pop")
    grow, shrink = _fmt(float(pc["grow"])), _fmt(float(pc["shrink"]))
    return (f"((1-pow(1-min(max(({var}-{_fmt(a)})/{grow},0),1),3))"
            f"*(1-pow(min(max(({var}-({_fmt(b)}-{shrink}))/{shrink},0),1),3)))")


# ───────────────────── دخول نافذة الكلام وخروجها الفاخر (طلب صاحب المشروع 9/12، مداولة «المجلس») ─────────────────────
# الحركة الكبيرة لا تقع إلا حيث لا نص يُقرأ: الدخول في الثواني التي تسبق الكلام (lead_seconds) والخروج بعده (clip_tail_seconds)،
# والترجمة والشريط لا يظهران إلا بعد استقرار النافذة. الدخول يكبر من أصغر مع تجاوز وارتداد (easeOutBack) وصعود خفيف، والخروج
# ينكمش وينزلق إلى نقطة سؤاله في مؤشر الأسئلة فيقول للمشاهد كم بقي.

def lux_cfg(cfg) -> dict:
    """إعداد الحركة الفاخرة أو {} إن كانت مطفأة."""
    lc = cfg.path("reel.render.panel.lux") or {}
    return lc if lc.get("enabled") else {}


def lux_fits(seconds: float, cfg) -> bool:
    """(دالة خالصة) يتسع المقطع للدخول والخروج وبينهما ثانية على الأقل، وإلا يُعرض كما كان."""
    lc = lux_cfg(cfg)
    return bool(lc) and float(seconds) >= float(lc.get("grow", 0.5)) + float(lc.get("shrink", 0.45)) + 1.0


def lux_state(t: float, a: float, b: float, cfg, frame: tuple, target: tuple | None = None) -> dict:
    """(دالة خالصة) هندسة نافذة الكلام عند الزمن t لمقطع نافذته [a، b]: {scale، cx، cy، w، h، x، y}. الدخول: المقياس من enter_scale
    إلى 1 بمنحنى easeOutBack (overshoot؛ 0 = بلا تجاوز) والمركز يصعد من rise بكسل أسفل موضعه؛ الخروج: المقياس إلى exit_scale والمركز
    إلى target (مركز نقطة السؤال) بتسارع تكعيبي. تعبير ffmpeg في _lux_exprs بالمعادلات نفسها."""
    lc = lux_cfg(cfg)
    grow, shrink = float(lc.get("grow", 0.5)), float(lc.get("shrink", 0.45))
    s, s0, se, rise = float(lc.get("overshoot", 1.4)), float(lc.get("enter_scale", 0.62)), float(lc.get("exit_scale", 0.04)), \
        float(lc.get("rise", 60))
    fx, fy, fw, fh = frame
    fcx, fcy = fx + fw / 2, fy + fh / 2
    dx, dy = target if target else (fcx, fcy)
    p = min(max((t - a) / grow, 0.0), 1.0)
    q = min(max((t - (b - shrink)) / shrink, 0.0), 1.0)
    ein = 1 + (s + 1) * (p - 1) ** 3 + s * (p - 1) ** 2
    eout = q ** 3
    scale = (s0 + (1 - s0) * ein) * (1 - (1 - se) * eout)
    cx = fcx + (dx - fcx) * eout
    cy = fcy + rise * (1 - ein) + (dy - fcy) * eout
    w, h = max(int(fw * scale / 2) * 2, 2), max(int(fh * scale / 2) * 2, 2)
    return {"scale": scale, "cx": cx, "cy": cy, "w": w, "h": h, "x": cx - w / 2, "y": cy - h / 2}


def _lux_exprs(cfg, a: float, b: float, frame: tuple, target: tuple | None = None, var: str = "t", *, hold: bool = False, motion: dict | None = None) -> dict:
    """تعابير ffmpeg لـlux_state بالمعادلات نفسها حرفًا بحرف (بلا if/lt): scale والمركز cx/cy بالمتغير var."""
    lc = motion if motion is not None else lux_cfg(cfg)
    grow, shrink = _fmt(float(lc.get("grow", 0.5))), _fmt(float(lc.get("shrink", 0.45)))
    s, s0, se, rise = (_fmt(float(lc.get("overshoot", 1.4))), _fmt(float(lc.get("enter_scale", 0.62))),
                       _fmt(float(lc.get("exit_scale", 0.04))), _fmt(float(lc.get("rise", 60))))
    fx, fy, fw, fh = frame
    fcx, fcy = fx + fw / 2, fy + fh / 2
    dx, dy = target if target else (fcx, fcy)
    p = f"min(max(({var}-{_fmt(a)})/{grow},0),1)"
    q = f"min(max(({var}-({_fmt(b)}-{shrink}))/{shrink},0),1)"
    ein = f"(1+({s}+1)*pow({p}-1,3)+{s}*pow({p}-1,2))"
    eout = "0" if hold else f"pow({q},3)"
    scale = f"(({s0}+(1-{s0})*{ein})*(1-(1-{se})*{eout}))"
    cx = f"({_fmt(fcx)}+({_fmt(dx)}-{_fmt(fcx)})*{eout})"
    cy = f"({_fmt(fcy)}+{rise}*(1-{ein})+({_fmt(dy)}-{_fmt(fcy)})*{eout})"
    return {"scale": scale, "cx": cx, "cy": cy}


def progress_dots(cfg, index: int, total: int) -> list[tuple[float, float]]:
    """(دالة خالصة) مراكز نقاط مؤشر الأسئلة من اليسار في أعلى نافذة الكلام، مقابل الشعار في الزاوية اليمنى."""
    pc = (lux_cfg(cfg).get("progress") or {})
    d, gap = float(pc.get("dot", 18)), float(pc.get("gap", 14))
    x0, y = float(pc.get("left", 140)), float(pc.get("top", 296))
    return [(x0 + d / 2 + k * (d + gap), y) for k in range(max(int(total), 0))]


def frame_progress(cfg, index: int, total: int) -> Image.Image:
    """طبقة RGBA بحجم الشاشة عليها نقاط الأسئلة: ما مضى ذهبي ممتلئ، والحالي ذهبي بحلقة بيضاء، وما بقي حلقة بيضاء شفافة."""
    pc = (lux_cfg(cfg).get("progress") or {})
    W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    gold = imaging.hex_rgb(cfg.path("brand.accent_color"))
    r = float(pc.get("dot", 18)) / 2
    ring = max(int(pc.get("ring", 3)), 1)
    for k, (cx, cy) in enumerate(progress_dots(cfg, index, total), start=1):
        box = (cx - r, cy - r, cx + r, cy + r)
        if k < index:
            d.ellipse(box, fill=gold + (255,))
        elif k == index:
            d.ellipse((box[0] - ring, box[1] - ring, box[2] + ring, box[3] + ring), fill=(255, 255, 255, 255))
            d.ellipse(box, fill=gold + (255,))
        else:
            d.ellipse(box, outline=(255, 255, 255, round(255 * float(pc.get("future_alpha", 0.7)))), width=ring)
    return img


def channel_bloc(cfg, scene: dict) -> str:
    """كتلة قناة المقطع من channels في الإعداد (بالاسم أو الاسم العربي)، أو "" إن لم تُعرف."""
    names = {str(scene.get(k) or "").strip() for k in ("channel_display", "channel_original") if scene.get(k)}
    for ch in cfg.get("channels") or []:
        if names & {str(ch.get("name") or "").strip(), str(ch.get("name_ar") or "").strip()}:
            return str(ch.get("bloc") or "")
    return ""


def border_draw_frames(cfg, fw: int, fh: int, tmp: Path, color: str | None = None) -> dict | None:
    """إطار ذهبي يرسم نفسه حول نافذة الكلام ثم تعبره لمعة واحدة ثم يسكن (الحركة الفاخرة). يعيد {pattern, width, fps, count,
    seconds} لتسلسل PNG غير مكرَّر: الحلقة تظهر بزاوية تدور من أعلى المنتصف مع اتجاه الساعة خلال border.draw ثانية ورأسها أبيض
    مضيء، ثم شريط قطري أبيض يعبرها مرة خلال border.shine، وآخر إطار هو الإطار الساكن (يُمدّ بـtpad). يُبنى مرة لكل مقاس ولون."""
    import numpy as np
    bc = cfg.path("reel.render.panel.border") or {}
    lb = (lux_cfg(cfg).get("border") or {})
    if not bc.get("enabled") or not lb:
        return None
    b = max(int(bc.get("width", 8)), 1)
    fps = max(int(lb.get("fps", 30)), 1)
    draw, shine = float(lb.get("draw", 0.45)), float(lb.get("shine", 0.7))
    nd, ns = max(int(round(draw * fps)), 1), max(int(round(shine * fps)), 1)
    count = nd + ns + 1
    rad = frame_radius(cfg)
    stem = f"bdraw_{fw}x{fh}_{b}_{nd}_{ns}" + (f"_r{rad}" if rad else "") + (f"_{color.lstrip('#')}" if color else "")
    pattern = tmp / f"{stem}_%03d.png"
    info = {"pattern": str(pattern), "width": b, "fps": fps, "count": count, "seconds": count / fps}
    if (tmp / f"{stem}_{count - 1:03d}.png").exists():
        return info
    w, h = fw + 2 * b, fh + 2 * b
    gold = np.array(imaging.hex_rgb(color or bc.get("color") or cfg.path("brand.accent_color")), float)
    ys, xs = np.mgrid[0:h, 0:w]
    if rad:
        ring_a = rounded_alpha(w, h, rad + b) * (1 - rounded_alpha(w, h, rad, inset=b))
    else:
        ring_a = (~((xs >= b) & (xs < w - b) & (ys >= b) & (ys < h - b))).astype(float)
    base = np.clip(gold * (1.15 - 0.3 * ys / max(h - 1, 1))[..., None], 0, 255)
    # الزاوية من أعلى المنتصف مع اتجاه الساعة بين 0 و1
    ang = (np.arctan2(xs - (w - 1) / 2, -(ys - (h - 1) / 2)) / (2 * np.pi)) % 1.0
    head = float(lb.get("head", 0.05))
    diag = (xs / max(w - 1, 1) + ys / max(h - 1, 1)) / 2
    band, alpha = float(lb.get("band", 0.16)), float(lb.get("alpha", 0.9))

    def save(j: int, rgb, a):
        out = np.zeros((h, w, 4), np.uint8)
        out[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        out[..., 3] = np.round(np.clip(a, 0, 1) * 255).astype(np.uint8)
        Image.fromarray(out, "RGBA").save(tmp / f"{stem}_{j:03d}.png")
    for j in range(nd):
        u = (j + 1) / nd
        prog = 1 - (1 - u) ** 3
        vis = (ang <= prog).astype(float)
        glow = np.clip(1 - (prog - ang) / head, 0, 1) * vis if prog < 1 else np.zeros_like(ang)
        save(j, base * (1 - glow[..., None]) + 255 * glow[..., None], ring_a * vis)
    for j in range(ns):
        c = -band + ((j + 1) / ns) * (1 + 2 * band)
        a = (alpha * np.clip(1 - np.abs(diag - c) / band, 0, 1))[..., None]
        save(nd + j, base * (1 - a) + 255 * a, ring_a)
    save(count - 1, base, ring_a)
    return info


def pop_start_rect(tile: tuple, tile_crop: dict | None, frame_crop: dict | None, frame: tuple | None = None) -> tuple:
    """مستطيل (x، y، w، h) على شاشة الريل الذي يشغله الإطار البارز وهو لا يزال في بلاطته قبل الكبر (دالة خالصة). منطقة frame_crop
    من المصدر بإحداثيات البلاطة: s = ارتفاع البلاطة ÷ ارتفاع tile_crop، فأول إطار من الانبثاق مطابق لما في البلاطة بكسلًا ببكسل
    في البلاطات المكدّسة؛ وفي شبكة 2×2 البلاطة أضيق من نسبة الإطار فيخرج المستطيل أعرض منها وتخفيه الشفافية. بلا قصّ محسوب
    (تعبير القصّ الاحتياطي) يتمركز المستطيل في البلاطة بارتفاعها ونسبة الإطار frame (أو البلاطة نفسها)."""
    tx, ty, tw, th = tile
    if tile_crop and frame_crop and tile_crop.get("h"):
        s = th / tile_crop["h"]
        x = tx + (frame_crop["x"] - tile_crop["x"]) * s
        y = ty + (frame_crop["y"] - tile_crop["y"]) * s
        w, h = _even(frame_crop["w"] * s), _even(frame_crop["h"] * s)
        cx, cy = x + w / 2, y + h / 2
        if x >= tx - 1 and y >= ty - 1 and x + w <= tx + tw + 1 and y + h <= ty + th + 1:
            return int(round(x)), int(round(y)), w, h
    else:
        fw, fh = (frame[2], frame[3]) if frame else (tw, th)
        w, h = _even(th * fw / fh), _even(th)
        cx, cy = tx + tw / 2, ty + th / 2
    # مستطيل خارج البلاطة (مصدر عمودي، أو شبكة 2×2) كان يبدأ أكبر من بلاطته فيبدو الانبثاق تصغيرًا: يُصغَّر بنسبة الإطار
    # ويُحصر مركزه كي يقع كله داخلها، وشفافية pop.fade تخفي فرق المحتوى
    f = min(1.0, tw / w, th / h)
    w, h = _even(w * f), _even(h * f)
    cx = min(max(cx, tx + w / 2), tx + tw - w / 2)
    cy = min(max(cy, ty + h / 2), ty + th - h / 2)
    return int(round(cx - w / 2)), int(round(cy - h / 2)), w, h


def frame_tile_labels(cfg, tiles: list, scenes: list) -> Image.Image:
    """طبقة RGBA بحجم الشاشة عليها اسم قناة كل بلاطة (channel_display) بالأبيض على رقعة كحلية بشفافية panel.label.alpha، في أسفل
    البلاطة ووسطها على بعد panel.label.bottom من حافتها السفلى؛ تُظهر للمشاهد من يتكلم قبل أن يبدأ الكلام (P2c-2)."""
    lc = cfg.path("reel.render.panel.label")
    pen = _Pen(cfg, None, transparent=True)
    navy = pen.navy + (round(255 * float(lc["alpha"])),)
    size, pad = int(lc["size"]), int(lc["pad"])
    for (tx, ty, tw, th), scene in zip(tiles, scenes):
        text = (relay_view(scene).get("channel_display") or "").strip()
        if not text:
            continue
        font = pick_font(text, *pen.face(text, "display")[:1], size, pen.face(text, "display")[1])
        if font is None:
            continue
        w, h = imaging.measure(pen.d, text, font)
        cx, cy = tx + tw // 2, ty + th - int(lc["bottom"])
        # S10: رقعة البلاطة السفلى كانت تقع تحت نص المنشور على فيسبوك؛ تُرفع فوقه ما بقيت داخل بلاطتها
        cap = cfg.path("reel.render.safe.caption_top")
        if cap:
            cy = max(min(cy, int(cap) - int(lc["bottom"]) - h / 2 - pad), ty + int(lc["bottom"]) + h / 2 + pad)
        half_w = min(w / 2 + pad, tw / 2)
        pen.d.rectangle((cx - half_w, cy - h / 2 - pad, cx + half_w, cy + h / 2 + pad), fill=navy)
        imaging.draw_text(pen.d, (cx, cy), text, font, pen.white, anchor="mm")
    return pen.img


def face_sample_rate(dur: float, cfg) -> float:
    """معدل لقطات كشف الوجوه: speaker.fps ويُخفَّض لمقطع طويل كي تغطي max_frames لقطةً المقطع كله لا أوله. دالة خالصة يشترك
    فيها الكشف وتحويل فهرس اللقطة إلى ثانية في القصّ المتحرك (فلا يتباعد الحسابان)."""
    sc = cfg.path("reel.render.speaker") or {}
    if not dur:
        return 0.0
    return min(float(sc.get("fps", 5)), int(sc.get("max_frames", 60)) / float(dur))


def _detect_face_tracks(clip, cfg) -> tuple[int, int, list, list]:
    """لقطات من المقطع المنزَّل بمعدل speaker.fps على مدته كلها (سقفها speaker.max_frames) ← (عرض، ارتفاع، إطارات رمادية،
    صناديق كل وجه في كل لقطة). يرفع إن تعذّر قراءة المقطع؛ والمستدعي يعود إلى السلوك القديم."""
    import io

    import numpy as np
    sc = cfg.path("reel.render.speaker") or {}
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    # المعدل يُخفَّض لمقطع طويل كي تغطي لقطات السقف المقطع كله لا أوله
    rate = face_sample_rate(dur, cfg)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf", f"fps={rate:.4f}",
                          "-frames:v", str(int(sc.get("max_frames", 60))), "-f", "image2pipe", "-vcodec", "png", "-"],
                         capture_output=True, timeout=300).stdout
    sig = b"\x89PNG\r\n\x1a\n"
    pngs = [sig + part for part in raw.split(sig) if part]
    if not pngs:
        raise RuntimeError("تعذّر استخراج لقطات")
    frames, boxes, size, images = [], [], None, []
    for blob in pngs:
        img = Image.open(io.BytesIO(blob)).convert("RGB")
        size = img.size
        frames.append(np.asarray(img.convert("L")))
        boxes.append(list(imaging.face_boxes(img)))
        images.append(img)
    extra = {"embeddings": _face_embeddings(images, boxes, cfg, Path(clip).parent), "cuts": _scene_cuts(clip, cfg)}
    return size[0], size[1], frames, boxes, extra


def match_embeddings(boxes: list, found: list[dict]) -> list:
    """بصمة لكل صندوق من الكاشف بترتيبه (دالة خالصة): وجه محرّك البصمة الذي يقع مركزه داخل نصف عرض الصندوق من مركزه، وإلا None.
    الكاشفان واحد (YuNet) لكن محرّك البصمة يُسقط الوجوه الأصغر من min_face ويعمل بمقاس آخر، فلا يُفترض تطابق الترتيب."""
    out = []
    for box in boxes or []:
        cx, cy = float(box[0]) + float(box[2]) / 2, float(box[1]) + float(box[3]) / 2
        best = None
        for f in found or []:
            fx, fy, fw, fh = f["box"]
            d = abs(fx + fw / 2 - cx) + abs(fy + fh / 2 - cy)
            if d <= float(box[2]) / 2 and (best is None or d < best[0]):
                best = (d, f.get("embedding"))
        out.append(best[1] if best else None)
    return out


def _face_embeddings(images: list, boxes: list, cfg, work: Path) -> list | None:
    """بصمات SFace لكل صندوق في كل لقطة (crop.identity). العطل (نموذج لا يُنزَّل، OpenCV) ← None فيبقى التتبع بالموضع كما كان."""
    if not (cfg.path("reel.render.crop.identity") or {}).get("enabled"):
        return None
    try:
        import numpy as np
        engine = _face_engine(cfg, work)
        return [match_embeddings(bx, engine.faces(np.asarray(img)[:, :, ::-1].copy()) if bx else [])
                for img, bx in zip(images, boxes)]
    except Exception as exc:  # noqa: BLE001 -- الهوية تحسين: العطل ← الموضع
        log.warning("تعذّر حساب بصمات الوجوه فالتتبع بالموضع: %s", str(exc)[:120])
        return None


def _scene_cuts(clip, cfg) -> list[float]:
    """لحظات القطع في المقطع المنزَّل (ثواني الملف) بكاشف المشاهد في ffmpeg (crop.follow.cut_threshold). العطل ← [] فلا قفزات."""
    fc = cfg.path("reel.render.crop.follow") or {}
    thr = float(fc.get("cut_threshold", 0) or 0)
    if thr <= 0:
        return []
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(clip), "-an", "-vf",
                               f"scale=320:-2,select='gt(scene,{thr})',showinfo", "-f", "null", "-"],
                              capture_output=True, text=True, timeout=300)
        return parse_scene_cuts(proc.stderr, float(fc.get("cut_min_gap", 0.5)))
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر كشف القطع في المقطع: %s", str(exc)[:120])
        return []


def _region_diff(fa, box_a, fb, box_b, top: float, bottom: float, width: float, search: float) -> float | None:
    """أصغر متوسط فرق مطلق بين منطقة من صندوق اللقطة a ومناطق اللقطة b المزاحة حول إزاحة الصندوقين الابتدائية (Issue #1427).
    البحث بدقة اللقطة الأصلية بلا تصغير: حركة رأس تُزيح الوجه كله فتجد المقارنةُ المنطقةَ نفسها في مكانها الجديد فلا تُحسب
    كلامًا، وحركة الفم وحدها تبقى فرقًا لا إزاحة تزيله. None إن لم تبقَ منطقة صالحة (أقل من 4 بكسل)."""
    import numpy as np
    ga, gb = np.asarray(fa, dtype=np.float32), np.asarray(fb, dtype=np.float32)
    x, y, w, h = box_a
    off_x = int(round((box_b[0] + box_b[2] / 2) - (x + w / 2)))
    off_y = int(round((box_b[1] + box_b[3] / 2) - (y + h / 2)))
    rad = max(3, int(round(search * w)))
    margin = rad + max(abs(off_x), abs(off_y))
    # تُقصّ المنطقة إلى ما يبقى داخل اللقطة لكل الإزاحات، فلا يُقرأ خارجها ولا يُحسب فرق على حشو
    x0, x1 = int(x + w * (1 - width) / 2), int(x + w * (1 + width) / 2)
    y0, y1 = int(y + h * top), int(y + h * bottom)
    x0, y0 = max(x0, margin), max(y0, margin)
    x1, y1 = min(x1, ga.shape[1] - margin, gb.shape[1] - margin), min(y1, ga.shape[0] - margin, gb.shape[0] - margin)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    ref = ga[y0:y1, x0:x1]
    best = None
    for dy in range(-rad, rad + 1):
        for dx in range(-rad, rad + 1):
            cand = gb[y0 + off_y + dy:y1 + off_y + dy, x0 + off_x + dx:x1 + off_x + dx]
            d = float(np.abs(cand - ref).mean())
            if best is None or d < best:
                best = d
    return best


def speaker_track(frames, boxes_per_frame, cfg) -> dict:
    """اختيار الوجه المتكلم (Issue #1427): تُربط الوجوه في مسارات عبر اللقطات، وتُحسب لكل مسار درجة = حركة الفم ÷ (حركة
    العينين + 1) بوسيط الأزواج المتتالية. {source: "speaker"|"face", center, speaker_score, tracks}؛ "face" = غير محسوم
    فيبقى أكبر وجه. دالة نقية: لا ffmpeg ولا كاشف."""
    import statistics

    import numpy as np
    sc = cfg.path("reel.render.speaker") or {}
    undecided = {"source": "face", "center": None, "speaker_score": None, "tracks": 0}
    n = len(frames)
    if n == 0:
        return undecided
    link = float(sc.get("link", 0.12)) * np.asarray(frames[0]).shape[1]
    tracks: list[dict] = []
    for k, boxes in enumerate(boxes_per_frame):
        used: set[int] = set()
        for box in boxes:
            cx = box[0] + box[2] / 2
            best = None
            for ti, t in enumerate(tracks):
                d = abs(cx - t["last"])
                if ti not in used and d < link and (best is None or d < best[0]):
                    best = (d, ti)
            if best is None:
                tracks.append({"last": cx, "obs": {}})
                ti = len(tracks) - 1
            else:
                ti = best[1]
            used.add(ti)
            tracks[ti]["obs"][k] = (box, cx)
            tracks[ti]["last"] = cx
    valid = [t for t in tracks if len(t["obs"]) / n >= float(sc.get("min_presence", 0.4))]
    if not valid:
        return undecided
    search = float(sc.get("search", 0.05))
    mtop, mwidth = float(sc.get("mouth_top", 0.6667)), float(sc.get("mouth_width", 0.6))
    e0, e1 = (float(v) for v in sc.get("eyes", [0.2, 0.45]))

    def score(t):
        vals = []
        for k, (box, _) in t["obs"].items():
            nxt = t["obs"].get(k + 1)
            if nxt is None:
                continue
            mouth = _region_diff(frames[k], box, frames[k + 1], nxt[0], mtop, 1.0, mwidth, search)
            eyes = _region_diff(frames[k], box, frames[k + 1], nxt[0], e0, e1, 1.0, search)
            if mouth is None or eyes is None:
                continue
            vals.append(mouth / (eyes + 1))
        return statistics.median(vals) if vals else 0.0

    ranked = sorted(((score(t), t) for t in valid), key=lambda st: -st[0])
    top, second = ranked[0][0], (ranked[1][0] if len(ranked) > 1 else None)

    def median(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2

    # مسارات المرشَّحين للرؤية (Issue #1431) مرقّمة من اليمين إلى اليسار بوسيط الموضع والحجم؛ المستدعي يرسمها ويختار منها
    gcfg = sc.get("gesture") or {}
    g_width, g_below = float(gcfg.get("width", 3.0)), float(gcfg.get("below", 2.5))
    half = np.asarray(frames[0]).shape[1] / 2

    def gesture(t):
        # الإيماء (Issue #1434): حركة الجسد تحت الوجه بالتعويض عن الحركة نفسه؛ يد تتحرك أو إشارة إلى خريطة لا تظهر في الفم
        vals = []
        for k, (box, _) in t["obs"].items():
            nxt = t["obs"].get(k + 1)
            if nxt is None:
                continue
            d = _region_diff(frames[k], box, frames[k + 1], nxt[0], 1.0, 1.0 + g_below, g_width, search)
            if d is not None:
                vals.append(d)
        return statistics.median(vals) if vals else 0.0

    def path_of(t) -> list:
        # مواضع المسار لقطةً لقطة (فهرس اللقطة، مركزه الأفقي): منها يبني القصّ المتحرك مفاتيح الكاميرا (ريل 1913)
        return sorted((k, c) for k, (_b, c) in t["obs"].items())

    track_list = sorted(({"center": median([c for _, c in t["obs"].values()]),
                          "box": tuple(median([b[i] for b, _ in t["obs"].values()]) for i in range(4)), "score": s,
                          "gesture": gesture(t), "path": path_of(t)} for s, t in ranked), key=lambda x: -x["center"])
    for tr in track_list:
        tr["centrality"] = 1 - abs(tr["center"] - half) / half
    # عاد شرط التفوق (Issue #1431): حركة الفم وحدها خدعتها لقطات أرشيفية لشخص يتكلم، فلا يكفي أن يكون الأعلى أعلى بهامش
    # ضئيل؛ يلزم ≥ talk_min و≥ margin × الثاني، وإلا يبقى أكبر وجه. مسار واحد لا ثاني له فيُحسم مباشرة
    if second is None or (top >= float(sc.get("talk_min", 0.3)) and top >= float(sc.get("margin", 1.25)) * second):
        mid = median([c for _, c in ranked[0][1]["obs"].values()])
        return {"source": "speaker", "center": mid, "speaker_score": top, "tracks": len(valid), "track_list": track_list,
                "path": path_of(ranked[0][1])}
    return {**undecided, "tracks": len(valid), "track_list": track_list}


def _run(cmd: list[str], timeout: int = 600) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = " ".join(reel_clips.scrub_text(proc.stderr or "").split())[-300:]
        raise RuntimeError(f"ffmpeg فشل ({proc.returncode}): {tail}")


class TranscriptUnavailable(RuntimeError):
    """تعذّر جلب نص الفيديو؛ يحمل السبب الذي أعادته `youtube_extract.fetch_transcript` (R8) فيصل إلى `render_approx` والتعليق."""


@dataclass
class Deps:
    """كل ما يلمس الشبكة أو العملية الخارجية؛ الحقل الفارغ يُملأ بالحقيقي في `resolved` والاختبارات تحقن مزيَّفات."""
    fetch_transcript: Callable[[str], str | None] | None = None
    download_clip: Callable[..., dict] | None = None
    synthesize: Callable[[str, str], dict] | None = None
    diacritize: Callable[[str], tuple] | None = None     # (نص، تنبيه) أو (نص، تنبيه، أعلام)
    run: Callable[[list], None] | None = None
    probe: Callable[[Any], float | None] | None = None
    load_points: Callable[[str], list[dict]] | None = None
    comment: Callable[[int, str], None] | None = None
    # مزوّد صوت التركيب (tts.VoiceSession) حين لا يُحقن synthesize؛ منه سطر «🎙️ الصوت» في التعليق
    voice_session: Any = None
    # (العربي، اللاتيني) لكل اسم أجنبي نُطق برسمه الأصلي في هذا التركيب (ريل 1913)؛ منه سطر 🔤 في التعليق
    spoken_names: list = field(default_factory=list)
    # تشكيل كل عَلَم كما عرفه الريل أول مرة (21/11: «الحديدة» شُكّلت مختلفة بين مشهدين): {العلم بلا تشكيل: كلماته مشكولة}
    word_forms: dict = field(default_factory=dict)
    speaker_names: tuple = ()
    speech_context: dict = field(default_factory=dict)
    # (ملف المقطع، نِسب العيّنات) ← (عرض المصدر، ارتفاعه، مراكز أكبر وجه أفقيًا لكل لقطة فيها وجه)
    faces: Callable[[Any, list], tuple[int, int, list[float]]] | None = None
    # (ملف المقطع، cfg) ← (عرض المصدر، ارتفاعه، إطارات رمادية، صناديق كل وجه في كل إطار) لاختيار الوجه المتكلم (Issue #1427)؛
    # None أو عطل ← السلوك القديم (أكبر وجه عبر faces)
    face_tracks: Callable[[Any, Any], tuple | None] | None = None
    # (ملف المقطع، cfg) ← قائمة نتائج اللقطات الثلاث من شريط القناة (أو None)؛ لا يُرفع منه شيء مقبول
    read_chyron: Callable[[Any, Any], list | None] | None = None
    # (ملف المقطع، المسارات، المشهد، cfg) ← قائمة نتائج اللقطات الثلاث {speaker, archive, reason} (أو None)؛ يرفع عند العطل
    # والمستدعي يعود إلى حركة الفم (Issue #1431)
    pick_speaker: Callable[[Any, list, dict, Any], list | None] | None = None
    # (ملف المشهد، مستطيل نافذة الكلام، المعدل) ← صناديق الوجوه داخلها لكل لقطة: فحص ما بعد التركيب (ريل c28aa5d5bfea)؛
    # None للمزيَّفات القديمة فيُتخطى الفحص
    frame_faces: Callable[[Any, tuple, float], list] | None = None
    # انتظار بين إعادات التنزيل؛ حقن الاختبار يمنع الانتظار الحقيقي
    sleep: Callable[[float], None] | None = None
    # أنواع مسارات الملف؛ مقطع بلا صورة أو بلا صوت لا يُقبل (Issue #1406)
    streams: Callable[[Any], set] | None = None
    # (ملف المقطع، نِسب اللقطات) ← إطارات رمادية (مصفوفات) بمقاس المصدر لكاشف شريط الأسفل (Issue #1408)
    frames: Callable[[Any, list], list] | None = None
    # رابط ← صورة خلفية الراوي منزَّلة (أو None) بقواعد imaging.download_image؛ ومزوّدات اختيارها (Issue #1411)
    bg_image: Callable[[str], Any] | None = None
    bg_providers: dict | None = None
    # ملف مشهد ← (مدة الصورة، مدة الصوت) منفصلتين (Issue #1436)؛ المزيَّفات القديمة تحقن probe وحده فتُعطى مدتين متساويتين منه
    stream_durations: Callable[[Any], tuple] | None = None
    # ملف مشهد ← ثواني صورته بعدّ الحزم (تشغيلة 178)؛ للمزيَّفات القديمة None فلا قياس ولا تغيير
    video_seconds: Callable[[Any], Any] | None = None
    # بحث لقطة الهوك الآلي (Issue #1440، R5c2): (عبارة، بعد، قبل، العدد) ← [{video_id, channel, title}]؛ معرّفات ← {id: مدة ث}؛
    # (فيديو، ثوانٍ، ارتفاع، ملف) ← تنزيل أول ثوانيه؛ (ملف، ثوانٍ، cfg) ← لقطة كل ثانية؛ (صفيحة jpeg، الحدث، أول ثانية، العدد، cfg)
    # ← نتائج الثواني؛ (سيناريو، مسودة، cfg) ← عبارات. المزيَّفات القديمة تحقن download_clip ولا تعرفها: تبقى None فتُتخطى الخطوة
    # R5c3: البحث نفسه انتقل إلى مرحلة السيناريو؛ yt_search/yt_details/make_queries/judge_titles هنا لمسودة قديمة بلا hook_search وحدها
    yt_search: Callable[..., list] | None = None
    yt_details: Callable[[list], dict] | None = None
    judge_titles: Callable[..., dict] | None = None
    scan_download: Callable[..., dict] | None = None
    scan_frames: Callable[[Any, int, Any], list] | None = None
    classify_sheet: Callable[..., list] | None = None
    make_queries: Callable[[dict, dict, Any], list] | None = None
    # (جمل تحتاج لقطة [{n,dur,visual,text}]، السلاسل، cfg) ← [{n, chain}] (Issue #1452، R5d2)؛ None ← لا لقطات حدث (الصورة وحدها)
    assign_broll: Callable[[list, list, Any], list] | None = None
    # (ملف المقطع، cfg) ← قائمة graphics_top لكل لقطة من ثلاث (أو {graphics_top, what})؛ نموذج يرى اللقطات (Issue #1646، Q3).
    # None للمزيَّفات القديمة ← لا نداء ويبقى الكاشف وحده
    read_lower_graphics: Callable[[Any, Any], list | None] | None = None
    # (أسطر النص، أول سطر في الاقتباس، آخره، الاقتباس، cfg) ← {start_line, end_line, complete, display_text, reason} (Issue #1660، Q6)؛
    # None للمزيَّفات القديمة ← النافذة القديمة، وعطل النداء له المعاملة نفسها
    pick_span: Callable[..., dict] | None = None
    # (ملف المقطع، cfg) ← [(بداية، نهاية)] لفترات الصمت بثواني الملف (silencedetect)؛ None ← لا ضبط على الصمت فيبقى التقدير
    detect_silence: Callable[[Any, Any], list] | None = None
    # (ملف المقطع، cfg) ← غلاف الصوت [قوة لكل exact.edges.hop ثانية] (القضية 2116)؛ None للمزيَّفات ← الحدّ لا يتجاوز الكلمة المجاورة
    audio_envelope: Callable[[Any, Any], list] | None = None
    # (ملف صوت جملة الراوي، cfg) ← [(بداية، نهاية)] لوقفاته الداخلية (قضية 2044): تضبط تبدّل مقاطع النص على وقفات الصوت.
    # None ← القسمة بنسبة الحروف كما كانت
    speech_pauses: Callable[[Any, Any], list] | None = None
    # رمز لغة النص المجلوب لفيديو (language_code)؛ None ← الحكم من حروف النص (Issue #1670، Q9)
    transcript_lang: Callable[[str], str | None] | None = None
    # (أسطر أول الحلقة، لقطاتها JPEG، cfg) ← [{name_arabic, name_original, role_arabic, is_host}] (Issue #1679، Q12)؛ يرفع عند العطل
    # والمستدعي يعود إلى سلوك Q11. None للمزيَّفات القديمة ← لا قائمة ولا إسناد
    read_roster: Callable[[str, list, Any], list | None] | None = None
    # (ملف المقطع، رمز اللغة أو None، cfg) ← [(بداية، نهاية، كلمة)] بثواني الملف (Issue #1681، Q13)؛ يرفع عند العطل. None للمزيَّفات
    # القديمة ← لا ضبط كلمة بكلمة ويبقى ضبط السطر
    transcribe_words: Callable[[Any, str | None, Any], list] | None = None
    # (ملف المقطع، بداية، نهاية بثواني الملف، cfg) ← {رمز لغة: احتمال} لحارس لغة البوابة (ريل a69df7faf228)؛ يرفع عند العطل.
    # None للمزيَّفات القديمة ← لا فحص
    language_probs: Callable[[Any, float, float, Any], dict] | None = None
    # (ملف المقطع، لحظات بثواني الملف، {speaker، role، channel، quote}، cfg) ← [{speaker_visible، what}] لفحص ظهور المتكلم في الصورة
    # (ريل a69df7faf228)؛ يرفع عند العطل. None للمزيَّفات القديمة ← لا فحص
    speaker_shown: Callable[[Any, list, dict, Any], list] | None = None
    # (القائمة، [{point_id, speaker, quote, lines}] لفيديو واحد، cfg) ← [{point_id, speaker, evidence, reason}]
    attribute_clips: Callable[[list, list, Any], list | None] | None = None
    # (مراجع [{name, name_original, jpegs}]، مرشّحون [{n, point_id, speaker, jpegs}] لفيديو واحد، cfg) ← [{point_id, same_as, reason}]
    # (Issue #1689، Q14)؛ يرفع عند العطل ولا أثر له حينها. (ملف المقطع، cfg) ← لقطات JPEG لوجه المتكلم. None للمزيَّفات القديمة ← لا مقارنة
    match_faces: Callable[[list, list, Any], list | None] | None = None
    face_frames: Callable[[Any, Any], list] | None = None
    # (cfg) ← (نجح؟، السبب): فحص ذاتي لمفرِّغ الكلمات مرة لكل تركيب (Issue #1686، Q13b)؛ None للمزيَّفات ← لا فحص
    transcriber_selfcheck: Callable[[Any], tuple[bool, str]] | None = None
    # S4: خريطة متكلمي الحلقة. (video_id، cfg، مجلد عمل) ← الخريطة المحفوظة الصيغة (speaker_map.to_saved)؛ يرفع عند العطل.
    # (الخريطة، ملف المقطع، الثانية فيه، الطول، cfg) ← {cluster, name, is_host, share}. None للمزيَّفات القديمة ← لا خريطة وحرّاس Q10–Q16 وحدها
    # (فيديو، cfg، مجلد العمل، times=لحظات الاقتباس بثواني الحلقة) ← الخريطة بصيغة الحفظ
    build_speaker_map: Callable[..., dict] | None = None
    assign_speaker: Callable[[dict, Any, float, float, Any], dict | None] | None = None
    # (video_id، [{id, start, end}] بثواني الحلقة، cfg) ← {verdicts: {id: حكم}, cost}؛ يرفع عند العطل (6/11، gemini_speakers).
    # None للمزيَّفات القديمة ← لا نداء وحرّاس سلسلتنا وحدها كما كانت
    gemini_speakers: Callable[[str, list, Any], dict] | None = None
    # صورة الشخص خلف جملته (22/11، reel_figures): (ملف المقطع، الثانية) ← صورة PIL أو None · (الشخص، cfg) ← [(رابط، المصدر)] ·
    # (رابط) ← صورة PIL أو None · (صورة) ← صناديق الوجوه · (صورة، الشخص، cfg) ← {clean, reason}. None للمزيَّفات القديمة ← لا صور
    figure_frame: Callable[[Any, float], Any] | None = None
    figure_urls: Callable[[dict, Any], list] | None = None
    figure_image: Callable[[str], Any] | None = None
    figure_faces: Callable[[Any], list] | None = None
    figure_judge: Callable[[Any, dict, Any], dict] | None = None
    inspect_final: Callable[[Path], dict] | None = None
    speech_level: Callable[[Path], float | None] | None = None

    def resolved(self, cfg) -> "Deps":
        # جلسة واحدة للتركيب كله كالجمع (R8)؛ تُنشأ عند أول جلب لا عند الاستيراد
        session_box: list = []
        langs: dict[str, str] = {}

        def fetch(video_id):
            import requests

            from . import proxy_config, youtube_extract, youtube_transcripts
            if cfg.path("reel.render.use_saved_transcripts", False):
                # V5: نص الفيديو محفوظ منذ الجمع (V1) في المستودع الخاص، فلا جلب عبر البروكسي وقت التركيب، وهو ما كان يفشل بالحجب
                # (#1620، #1634، R8، Q10). المصوغ مبني من الأسطر نفسها فيرى التركيب ما كان يراه حرفًا؛ الغائب يُجلب كما كان
                saved = youtube_transcripts.load(video_id)
                if saved and saved.get("segments"):
                    langs[video_id] = str(saved.get("language") or "")
                    log.info("نص %s من المحفوظ (لا جلب)", video_id)
                    return youtube_transcripts.format_segments(saved["segments"])
            if not session_box:
                session_box.append(requests.Session())
            backoff = list(cfg.path("reel.render.transcript_backoff_seconds", [15, 45]))
            # _fetch_once يُقرأ وقت الاستدعاء لا عند تعريف الدالة كي يبقى قابلًا للحقن
            try:
                text, info, _ = youtube_extract.fetch_transcript(
                    video_id, proxy_config.get_proxy_config(), session_box[0], backoff,
                    fetch_once=youtube_extract._fetch_once)
            except youtube_extract.ProxyQuotaExhausted as exc:
                # رصيد البروكسي منتهٍ: سبب واضح للمراجع بدل استثناء لا يعرفه مسار التركيب
                raise TranscriptUnavailable(str(exc)) from exc
            if text is not None and isinstance(info, str):
                langs[video_id] = info
            if text is None:
                # fetch_transcript لا ترفع عند الفشل بل تعيد سببه؛ بلا رفعه هنا يضيع السبب الحقيقي (قضيتا #1620 و#1634)
                raise TranscriptUnavailable(info or "")
            return text

        def download(video_id, start, end, height, out_path):
            from . import proxy_config
            pc = proxy_config.get_proxy_config()
            return reel_clips.download_clip(video_id, start, end, height, out_path, pc.url if pc else None)

        def points(date):
            from . import youtube_cluster
            return youtube_cluster.prepare_window_points(date, cfg)[0]

        def comment(issue, text):
            from . import review
            review.comment(issue, text)

        timeout = int(cfg.path("reel.render.ffmpeg_timeout", 600))
        real = self.download_clip is None
        # جلسة صوت للريل الواحد: ElevenLabs ما دام فيه رصيد ثم Google (12/11)؛ مطفأً = Google كما كان
        voice = self.voice_session or tts.VoiceSession(cfg)
        return replace(
            self,
            fetch_transcript=self.fetch_transcript or fetch,
            transcript_lang=self.transcript_lang or (None if self.fetch_transcript else langs.get),
            download_clip=self.download_clip or download,
            synthesize=self.synthesize or voice.synthesize,
            voice_session=self.voice_session or (voice if self.synthesize is None else None),
            diacritize=self.diacritize or (lambda text: tts.diacritize_full(text, cfg)),
            run=self.run or (lambda cmd: _run(cmd, timeout)),
            probe=self.probe or probe_duration,
            speech_level=self.speech_level or ((lambda p: reel_quality.speech_level(p, timeout)) if real else None),
            inspect_final=self.inspect_final or (lambda path: reel_quality.inspect_mp4(path, timeout)),
            load_points=self.load_points or points,
            faces=self.faces or _detect_faces,
            # مزيَّفات الاختبار القديمة تحقن faces أو download_clip ولا تعرف الحقلين الجديدين: تُعطى سلوكًا لا يغيّر شيئًا
            # فلا يلمس أي اختبار ffmpeg حقيقيًا ولا شبكة؛ الحقيقيان لا يُستعملان إلا حين لا حقن إطلاقًا
            face_tracks=self.face_tracks or (_detect_face_tracks if self.faces is None else (lambda clip, c: None)),
            read_chyron=self.read_chyron or (_real_read_chyron if self.download_clip is None else (lambda clip, c: None)),
            read_lower_graphics=self.read_lower_graphics or (
                _real_read_lower_graphics if self.download_clip is None and self.faces is None else None),
            pick_span=self.pick_span or ((lambda segs, a, b, q, c: reel_clips.thought_span(segs, a, b, q, c)) if real else None),
            detect_silence=self.detect_silence or (_real_detect_silence if real else None),
            audio_envelope=self.audio_envelope or (_real_audio_envelope if real else None),
            speech_pauses=self.speech_pauses or (_real_speech_pauses if real else None),
            transcribe_words=self.transcribe_words or ((lambda f, lang, c: reel_clips.transcribe_words(f, lang, c)) if real else None),
            speaker_shown=self.speaker_shown or (_real_speaker_shown if self.download_clip is None and self.faces is None else None),
            language_probs=self.language_probs or (
                (lambda f, a, b, c: reel_clips.language_probs(f, a, b, c)) if real and self.transcribe_words is None else None),
            transcriber_selfcheck=self.transcriber_selfcheck or (
                (lambda c: reel_clips.transcriber_selfcheck(c)) if real and self.transcribe_words is None else None),
            pick_speaker=self.pick_speaker or (_real_pick_speaker if self.download_clip is None else (lambda *a: None)),
            frame_faces=self.frame_faces or (_real_frame_faces if self.download_clip is None and self.faces is None else None),
            sleep=self.sleep or time.sleep,
            streams=self.streams or probe_streams,
            stream_durations=self.stream_durations or (
                probe_stream_durations if self.probe is None else (lambda p: (self.probe(p), self.probe(p)))),
            video_seconds=self.video_seconds or (
                (lambda p: probe_video_seconds(p, float(cfg.path("reel.render.fps"))))
                if self.probe is None and self.stream_durations is None else None),
            frames=self.frames or (lambda clip, fractions: _extract_gray_frames(clip, fractions)),
            bg_image=self.bg_image or (lambda url: imaging.download_image(url)),
            comment=self.comment or comment,
            # الحقيقي لا يُملأ إلا حين لا حقن إطلاقًا (download_clip=None)؛ وإلا None وتُتخطى الخطوة بلا أي نداء شبكة
            yt_search=self.yt_search or (reel_hook_search.real_yt_search if real else None),
            yt_details=self.yt_details or (reel_hook_search.real_yt_details if real else None),
            judge_titles=self.judge_titles or (
                (lambda items, event, c: reel_hook_search.call_judge_titles(items, event, c)) if real else None),
            scan_download=self.scan_download or (reel_hook_search.real_scan_download if real else None),
            scan_frames=self.scan_frames or (reel_hook_search.real_scan_frames if real else None),
            classify_sheet=self.classify_sheet or (
                (lambda jpeg, event, first, n, c, labels=None: reel_hook_search.call_classify_model(
                    jpeg, event, first, n, c, labels=labels)) if real else None),
            read_roster=self.read_roster or (_real_read_roster if real else None),
            attribute_clips=self.attribute_clips or (_real_attribute_clips if real else None),
            match_faces=self.match_faces or (_real_match_faces if real else None),
            face_frames=self.face_frames or (_chyron_jpegs if real else None),
            build_speaker_map=self.build_speaker_map or (_real_build_speaker_map if real else None),
            assign_speaker=self.assign_speaker or (_real_assign_speaker if real else None),
            gemini_speakers=self.gemini_speakers or (
                (lambda vid, wins, c: gemini_speakers_mod.judge(vid, wins, c)) if real else None),
            assign_broll=self.assign_broll or ((lambda needy, chains, c: reel_broll.assign(needy, chains, c)) if real else None),
            figure_frame=self.figure_frame or (_grab_frame if real else None),
            figure_urls=self.figure_urls or (reel_figures.web_urls if real else None),
            figure_image=self.figure_image or ((lambda url: imaging.download_image(url)) if real else None),
            figure_faces=self.figure_faces or (imaging.face_boxes if real else None),
            figure_judge=self.figure_judge or (figure_fits if real else None),
            make_queries=self.make_queries or (
                (lambda script, draft, c, broad=False: reel_hook_search.call_make_queries(script, draft, c, broad=broad))
                if real else None))


# ───────────────────── صورة خلفية الراوي (Issue #1411، R3b-2b) ─────────────────────


def _default_providers() -> dict:
    """المزوّدات الحقيقية؛ دالة لا ثابت كي يستبدلها الاختبار فتبقى الخلفية الكحلية في كل اختبار لا يحقن مزوّدات."""
    from . import imagesearch, youtube_extract
    return {"news": youtube_extract.news_photo_candidates, "web": imagesearch.search_web_images,
            "free": youtube_extract.photo_candidates, "download": lambda url: imaging.download_image(url),
            "judge": bg_fits}


BG_JUDGE_TOOL = {
    "name": "judge_background",
    "description": "احكم هل الصورة تصلح خلفية لراوٍ يقرأ سؤال الريل.",
    "input_schema": {"type": "object", "properties": {
        "fits": {"type": "boolean"}, "shows": {"type": "string"}, "reason": {"type": "string"},
        # R14: نص مركَّب على الصورة (عنوان أو تعليق أو شعار أو علامة مائية) لا يُعرض خلف الراوي؛ clean_box أكبر مستطيل خالٍ منه
        # بنسب من العرض والارتفاع، فيقصّه الكود أو يرفض الصورة إن صغر
        "overlaid_text": {"type": "boolean"},
        "clean_box": {"type": "object", "properties": {"x0": {"type": "number"}, "y0": {"type": "number"},
                                                      "x1": {"type": "number"}, "y1": {"type": "number"}}}},
        "required": ["fits", "shows", "reason", "overlaid_text"]},
}


def bg_fits(img, subject: str, cfg, client=None) -> dict:
    """حكم نموذج يرى الصورة (Issue #1662، Q7): هل تصلح خلفية لراوٍ يقرأ سؤال الريل؟ نداء Haiku واحد بالصورة مصغّرة (ضلعها الأطول
    judge.max_side). يعيد {fits, shows, reason}؛ أي عطل يُرفع ويقرره المستدعي (لا رفض بسببه)."""
    import base64
    import io

    from . import llm
    jcfg = cfg.path("reel.render.background.judge")
    side = int(jcfg.get("max_side", 768))
    im = img.convert("RGB")
    im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(buf.getvalue()).decode("ascii")}},
               {"type": "text", "text": f"سؤال الريل: {subject}"}]
    resp = llm.create(client or reel_hook_search._client(), cfg=cfg, model=jcfg.get("model", "haiku"),
                      max_tokens=int(jcfg.get("max_tokens", 300)), system=jcfg.get("system", ""), tools=[BG_JUDGE_TOOL],
                      tool_choice={"type": "tool", "name": BG_JUDGE_TOOL["name"]}, messages=[{"role": "user", "content": content}])
    data = reel_hook_search._tool_input(resp, BG_JUDGE_TOOL["name"])
    if not isinstance(data.get("fits"), bool):
        raise ValueError("ردّ غير صالح من حاكم الخلفية")
    out = {"fits": data["fits"], "shows": " ".join(str(data.get("shows") or "").split())[:120],
           "reason": " ".join(str(data.get("reason") or "").split())[:200]}
    if isinstance(data.get("overlaid_text"), bool):
        out["overlaid_text"] = data["overlaid_text"]
        if isinstance(data.get("clean_box"), dict):
            out["clean_box"] = data["clean_box"]
    return out


FIGURE_JUDGE_TOOL = {
    "name": "judge_portrait",
    "description": "احكم هل الصورة صورة فوتوغرافية نظيفة لشخص تصلح خلفية لجملة تذكره.",
    "input_schema": {"type": "object", "properties": {"clean": {"type": "boolean"}, "reason": {"type": "string"}},
                     "required": ["clean", "reason"]},
}


def figure_fits(img, person: dict, cfg, client=None) -> dict:
    """حكم نموذج يرى صورة الويب (22/11): صورة فوتوغرافية لشخص بلا نص مركَّب كبير ولا مونتاج ولا رسم؟ لا يحكم بهوية الوجه
    (الهوية من البحث بالاسم)، بل بصلاح الصورة نفسها. يرفع عند العطل والمستدعي يقبل الصورة حينها (الوجه فُحص قبله)."""
    import base64
    import io

    from . import llm
    jcfg = cfg.path("reel.figures.judge") or {}
    im = img.convert("RGB")
    im.thumbnail((int(jcfg.get("max_side", 768)),) * 2)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(buf.getvalue()).decode("ascii")}},
               {"type": "text", "text": f"الشخص المقصود: {person.get('name_ar', '')}"}]
    resp = llm.create(client or reel_hook_search._client(), cfg=cfg, model=jcfg.get("model", "haiku"),
                      max_tokens=int(jcfg.get("max_tokens", 200)), system=jcfg.get("system", ""), tools=[FIGURE_JUDGE_TOOL],
                      tool_choice={"type": "tool", "name": FIGURE_JUDGE_TOOL["name"]}, messages=[{"role": "user", "content": content}])
    data = reel_hook_search._tool_input(resp, FIGURE_JUDGE_TOOL["name"])
    if not isinstance(data.get("clean"), bool):
        raise ValueError("ردّ غير صالح من حاكم الصورة")
    return {"clean": data["clean"], "reason": " ".join(str(data.get("reason") or "").split())[:160]}


def _grab_frame(clip, seconds: float):
    """لقطة واحدة من ملف المقطع عند الثانية (صورة PIL) أو None."""
    import io
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(seconds, 0):.2f}", "-i", str(clip), "-frames:v", "1",
                          "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=60).stdout
    if not out:
        return None
    from PIL import Image as _Image
    return _Image.open(io.BytesIO(out)).convert("RGB")


def bg_text_crop(img, verdict: dict, cfg) -> tuple[list | None, str | None]:
    """قرار الكود في صورة عليها نص مركَّب (R14، دالة خالصة): (نسب القصّ [x0, y0, x1, y1]، None) إن كان المستطيل الخالي من النص
    صالحًا وأبعاده بالبكسل ≥ background.text_crop.min_width/min_height، و(None، سبب الرفض) إن غاب أو صغر فيُجرَّب المرشّح التالي.
    صورة بلا نص (أو حكم قديم بلا overlaid_text) ← (None، None) فتبقى كاملة."""
    if verdict.get("overlaid_text") is not True:
        return None, None
    tc = cfg.path("reel.render.background.text_crop") or {}
    t = cfg.path("reel.render.texts")
    box = verdict.get("clean_box") or {}
    try:
        x0, y0, x1, y1 = (min(max(float(box[k]), 0.0), 1.0) for k in ("x0", "y0", "x1", "y1"))
    except (KeyError, TypeError, ValueError):
        return None, t["bg_text_no_box"]
    iw, ih = img.size
    pw, ph = (x1 - x0) * iw, (y1 - y0) * ih
    if pw < float(tc.get("min_width", 540)) or ph < float(tc.get("min_height", 540)):
        return None, t["bg_text_small"].format(w=max(int(pw), 0), h=max(int(ph), 0))
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)], None


def apply_bg_crop(img, crop):
    """يقصّ صورة الخلفية بنسب crop المحفوظة (R14)؛ بلا crop أو بنسب غير صالحة ← الصورة كما هي."""
    try:
        x0, y0, x1, y1 = (float(v) for v in crop)
    except (TypeError, ValueError):
        return img
    iw, ih = img.size
    box = (round(x0 * iw), round(y0 * ih), round(x1 * iw), round(y1 * ih))
    return img.crop(box) if box[2] > box[0] and box[3] > box[1] else img


_URL_YM = re.compile(r"/((?:19|20)\d\d)/(0?[1-9]|1[0-2])(?:/|$)")
_URL_Y = re.compile(r"/((?:19|20)\d\d)(?:/|$)")


def stale_url_reason(url: str, draft_date: str | None) -> str | None:
    """سبب رفض رابط يدل على تاريخ قديم (Issue #1423): /YYYY/MM/ أقدم من الشهر السابق لتاريخ المسودة، أو /YYYY/ وحدها بسنة
    أقدم من سنة المسودة. الشهر السابق لا الحالي كي تُقبل صورة نُشرت قبيل الخبر. تاريخ مسودة غير مقروء ← لا رفض."""
    from urllib.parse import urlparse
    m = re.match(r"(\d{4})-(\d{2})", draft_date or "")
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    py, pm = (y, mo - 1) if mo > 1 else (y - 1, 12)
    path = urlparse(url).path
    found = _URL_YM.search(path)
    if found:
        uy, um = int(found.group(1)), int(found.group(2))
        return f"رابطها يدل على {uy}/{um:02d} وهو أقدم من {py}/{pm:02d}" if (uy, um) < (py, pm) else None
    found = _URL_Y.search(path)
    if found and int(found.group(1)) < y:
        return f"رابطها يدل على سنة {found.group(1)} وهي أقدم من {y}"
    return None


def face_reason(cfg, img) -> str | None:
    """سبب رفض صورة فيها وجه بمساحة ≥ image.face_min_ratio (لا نعرض شخصًا لا يتكلم في الريل)؛ عطل الكشف ← لا رفض."""
    try:
        iw, ih = img.size
        faces = imaging.face_boxes(img.convert("RGB"))
    except Exception as exc:  # noqa: BLE001 -- الكشف تحسين لا شرط (وحقن الاختبار قد يعيد غير صورة)
        log.debug("تعذّر كشف الوجوه في مرشّح الخلفية: %s", str(exc)[:100])
        return None
    ratio = float(cfg.path("image.face_min_ratio", 0.02))
    return "فيها وجه كبير" if any(fw * fh >= ratio * iw * ih for _, _, fw, fh in faces) else None


def pick_background(draft: dict, cfg, providers: dict | None = None, draft_date: str | None = None) -> dict:
    """يختار صورة خلفية الراوي بسلّم كسول: يدوية ← صورة خبر ← بحث ويب ← حرة (بحارس الوجه القائم) ← لا شيء.
    لا تُستدعى درجة إن نجحت السابقة؛ المرشّح يُقبل إن نجح تنزيله ولم يكن فيه وجه كبير ولم يدل رابطه على تاريخ قديم
    (كل رفض يُسجَّل بسببه). draft_date تاريخ مجلد المسودة (YYYY-MM-DD) وإلا اليوم. يعيد {url, kind, publisher} والرابط
    وحده لا الملف. عطل أي مزوّد يُسجَّل ويُنتقل إلى الدرجة التالية، فالاختيار لا يرفع أبدًا."""
    pv = {**_default_providers(), **(providers or {})}
    manual = (draft.get("manual_image") or "").strip()
    if manual:
        return {"url": manual, "kind": "manual", "publisher": ""}
    draft_date = draft_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    tries = int(cfg.path("reel.render.background.max_tries", 5))
    title = draft.get("title") or (draft.get("script") or {}).get("title", "")
    event = draft.get("event") or ""
    query_en = draft.get("image_query_en")
    if not query_en and draft.get("sibling_id"):
        try:
            found = store.load_draft(draft["sibling_id"])
            query_en = (found[1].get("image_query_en") if found else None)
        except Exception as exc:  # noqa: BLE001 -- عبارة البحث تحسين لا شرط
            log.warning("تعذّرت قراءة المقال الشقيق لعبارة الصورة: %s", str(exc)[:100])

    judge = pv.get("judge")
    subject = reel_hook_search.subject_text(draft.get("script") or {}, draft)
    judging = bool(judge and subject)
    rejected: list[dict] = []
    rejected_pixels = []
    verdict: dict = {}
    max_rejected = int(cfg.path("reel.render.background.judge.max_rejected", 10))

    def usable(url: str) -> bool:
        try:
            if not url:
                return False
            reason = stale_url_reason(url, draft_date)
            if not reason:
                img = pv["download"](url)
                if img is None:
                    return False
                reason = face_reason(cfg, img)
            if reason:
                log.info("رُفض مرشّح خلفية الراوي %s: %s", url[:80], reason)
                return False
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر تنزيل مرشّح الخلفية: %s", str(exc)[:100])
            return False
        if not judging:
            return True
        try:
            sample = None
            if draft.get("editorial_date") and hasattr(img, "convert"):
                sample = img.convert("RGB").resize((16, 16)).tobytes()
                if any(sum(abs(a - b) for a, b in zip(sample, previous)) <= 3 * len(sample)
                       for previous in rejected_pixels):
                    return False
            v = judge(img, subject, cfg) or {}
        except Exception as exc:  # noqa: BLE001 -- عطل الحكم لا يرفض: السلوك قبل Q7
            verdict["error"] = str(exc)[:150]
            log.warning("تعذّر حكم النموذج على مرشّح الخلفية: %s", str(exc)[:100])
            return True
        if v.get("fits") is False:
            if sample:
                rejected_pixels.append(sample)
            log.info("رفض النموذج مرشّح خلفية الراوي %s: %s", url[:80], v.get("shows"))
            if len(rejected) < max_rejected:
                rejected.append({"url": url, "shows": v.get("shows", ""), "reason": v.get("reason", "")})
            return False
        # R14: نص مركَّب على الصورة ← يُقصّ المستطيل الخالي منه، أو تُرفض الصورة إن صغر فيُجرَّب المرشّح التالي
        crop, why = bg_text_crop(img, v, cfg)
        if why:
            log.info("رُفض مرشّح خلفية الراوي %s: %s", url[:80], why)
            if len(rejected) < max_rejected:
                rejected.append({"url": url, "shows": v.get("shows", ""), "reason": why})
            if not text_only:
                text_only.append({**cur, "url": url, "shows": v.get("shows", "")})
            return False
        verdict["shows"] = v.get("shows", "")
        verdict["crop"] = crop
        verdict["text_checked"] = "overlaid_text" in v
        return True

    def done(res: dict) -> dict:
        """وسوم الحكم تُلحَق بالنتيجة: judged (أُجري حكم بلا عطل) وshows وrejected وjudge_error. بلا حكم مزوَّد ← النتيجة كما كانت."""
        if not judging:
            return res
        res = {**res, **({"shows": verdict["shows"]} if res.get("url") and verdict.get("shows") else {}),
               **({"crop": verdict["crop"]} if res.get("url") and verdict.get("crop") else {}),
               **({"text_checked": True} if res.get("url") and verdict.get("text_checked") else {}),
               "judged": "error" not in verdict}
        if rejected:
            res["rejected"] = rejected
        if verdict.get("error"):
            res["judge_error"] = verdict["error"]
        return res

    def safe(name, call):
        try:
            return call() or []
        except Exception as exc:  # noqa: BLE001 -- مزوّد معطّل لا يُسقط الاختيار
            log.warning("مزوّد صور الخلفية %s فشل: %s", name, str(exc)[:100])
            return []

    # أول صورة تناسب الموضوع ورُفضت لنصها المركَّب وحده (قضيتا 2007 و2013: سفينة تحترق في ميناء بنغازي رُفضت لشريط نص صغير، فخرج
    # الريل كله على الكحلي). cur يحمل درجة المرشّح الجاري لتُعرف عند الاحتياط
    text_only: list[dict] = []
    cur: dict = {}
    for cand in safe("news", lambda: pv["news"](title, event, cfg, query_en))[:tries]:
        cur = {"kind": "news_photo", "publisher": cand.get("publisher", "")}
        if usable(cand.get("url", "")):
            return done({"url": cand["url"], "kind": "news_photo", "publisher": cand.get("publisher", "")})
    state: dict = {}
    for cand in safe("web", lambda: pv["web"](query_en or title, cfg, state))[:tries]:
        cur = {"kind": "web_search", "publisher": cand.get("domain", "")}
        if usable(cand.get("url", "")):
            return done({"url": cand["url"], "kind": "web_search", "publisher": cand.get("domain", "")})
    for url in safe("free", lambda: pv["free"](title, event, cfg, query_en))[:tries]:
        cur = {"kind": "free", "publisher": ""}
        if usable(url):
            return done({"url": url, "kind": "free", "publisher": ""})
    if text_only and (cfg.path("reel.render.background.text_crop") or {}).get("fallback_whole", False):
        # لا صورة نظيفة: صورة الموضوع كاملةً تحت تظليل الراوي أفضل من الكحلي (النص المركَّب يغيب تحت التظليل ونصّنا فوقه)
        fb = text_only[0]
        verdict["shows"] = fb.get("shows", "")
        verdict["crop"] = None
        verdict["text_checked"] = True
        return done({"url": fb["url"], "kind": fb.get("kind", ""), "publisher": fb.get("publisher", ""), "text_overlay": True})
    return done({"url": "", "kind": "none", "publisher": ""})


def prepare_background(cfg, img: Image.Image) -> dict:
    """يحوّل الصورة المنزَّلة إلى طبقة خلفية 1080×1920 مظلَّلة بالكحلي shade_a. الاقتطاع الأفقي يتوسّط مراكز الوجوه
    كاقتطاع المقاطع، وإلا المنتصف. تخطيط واحد "A" (حُذف تخطيط الصندوق السفلي في Issue #1423: صورة فيها وجه كبير تُرفض
    عند الاختيار، واليدوية تُعرض بالتخطيط نفسه). يعيد {"layout": "A", "image": RGB}."""
    b = cfg.path("reel.render.background")
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    img = img.convert("RGB")
    iw, ih = img.size
    try:
        faces = imaging.face_boxes(img)
    except Exception as exc:  # noqa: BLE001 -- الكشف تحسين لا شرط
        log.warning("تعذّر كشف الوجوه في خلفية الراوي: %s", str(exc)[:100])
        faces = []
    scale = max(w / iw, h / ih)
    sw, sh = max(w, round(iw * scale)), max(h, round(ih * scale))
    cx = sum(x + fw / 2 for x, _, fw, _ in faces) / len(faces) if faces else iw / 2
    left = min(max(round(cx * scale - w / 2), 0), sw - w)
    top = (sh - h) // 2
    raw = img.resize((sw, sh), Image.LANCZOS).crop((left, top, left + w, top + h))
    navy = imaging.hex_rgb(cfg.path("brand.primary_color"))
    out = Image.blend(raw, Image.new("RGB", raw.size, navy), float(b["shade_a"]))
    # wide: الصورة كاملة بنسبتها مكبَّرة لتغطي (العرض×pan_zoom، الارتفاع×pan_zoom)؛ raw مقتطعة مسبقًا 1080 عرضًا فلا مدى أفقيًا
    # فيها يكفي حركة بطيئة طوال المشهد (Issue #1447، متابعة R5d1). مركز الوجوه بإحداثياتها لتتمركز نافذة الحركة حوله
    zoom = max(float(cfg.path("reel.render.narration_bg.pan_zoom", 1.12)), float(cfg.path("reel.render.hook.pan_zoom", 1.12)))
    wscale = max(w * zoom / iw, h * zoom / ih)
    wide = img.resize((max(w, round(iw * wscale)), max(h, round(ih * wscale))), Image.LANCZOS)
    # raw للهوك وحده: يُظلَّل بـhook.shade فقط، فلا يتراكب على تظليل الراوي shade_a فتكاد الصورة لا تُرى (Issue #1429)
    return {"layout": "A", "image": out, "raw": raw, "wide": wide, "wide_cx": cx * wscale}


def navy_canvas(cfg) -> dict:
    """خلفية كحلية تقوم مقام الصورة حين لا تصلح صورة (قضية 1856). الخرائط ولقطات الحدث وشريط الخلفية كلها مشروطة بوجود خلفية
    محضَّرة، فكان سقوط الصورة (كل مرشّحي خبر عن شخص فيها وجهه) يُسقطها معها فيخرج الريل كحليًا بلا سياق مرئي. بهذه تبقى الخلفية
    كحلية حيث لا لقطة، وتُركَّب الخرائط واللقطات فوقها كأي صورة."""
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    img = Image.new("RGB", (h, w), imaging.hex_rgb(cfg.path("brand.primary_color")))
    prepared = prepare_background(cfg, img)
    prepared["used"] = {"url": "", "kind": "none", "publisher": ""}
    prepared["canvas"] = True
    return prepared


def outro_credit(cfg, bg: dict | None) -> str:
    """نص سطر مصدر الصورة المستقل تحت «المقاطع من» في الختام: «الصورة: الناشر» لصورة الخبر وبحث الويب (الناشر بالعربية
    عبر publisher_ar حين له مقابل)، و«صورة تعبيرية» للحرة؛ لا شيء لـnone ولا manual (ولا حين لم تُستعمل صورة أصلًا)."""
    from .important_write import publisher_ar  # متأخر: important_write يستورد وحدات أثقل
    t = cfg.path("reel.render.texts")
    kind, publisher = (bg or {}).get("kind"), (bg or {}).get("publisher", "")
    if kind in ("news_photo", "web_search") and publisher:
        return t["bg_credit_publisher"].format(publisher=publisher_ar(publisher, cfg))
    if kind == "free":
        return t["bg_credit_free"]
    return ""


# ───────────────────────────── رسم الإطارات ─────────────────────────────


_INVISIBLE = {0x200C, 0x200D, 0x200E, 0x200F, 0x061C}


def _lacks(text: str, font) -> bool:
    """هل في النص حرف مرئي غائب من خريطة رموز الخط؟ خط لا تُقرأ خريطته يُعدّ كافيًا."""
    cps = imaging._font_codepoints(font)
    if cps is None:
        return False
    return any(not c.isspace() and ord(c) not in cps and ord(c) not in _INVISIBLE for c in text)


def pick_font(text: str, path: str, size: int, weight: str | None = None):
    """الخط المطلوب إن غطّى كل حروف النص وإلا Cairo؛ وإن بقي ناقصًا None فلا يُرسم مربع أبدًا."""
    font = imaging.load_font(path, size, weight)
    if not _lacks(text, font):
        return font
    alt = imaging.load_font(CAIRO, size, "Bold")
    if not _lacks(text, alt):
        return alt
    log.warning("نص بحروف غائبة من كل الخطوط لم يُرسم: %r", text[:40])
    return None


def clause_marks(cfg) -> str:
    """علامات نهاية الجملة التي يبدأ بعدها سطر جديد (قرار صاحب المشروع 7/11)؛ فارغ أو بلا cfg ← التقسيم القديم بالعرض وحده."""
    if cfg is None:
        return ""
    c = cfg.path("reel.render.clause_lines") or {}
    return str(c.get("marks") or "") if c.get("enabled") else ""


def clauses(text: str, marks: str) -> list[str]:
    """أجزاء النص بعد كل علامة تليها مسافة (العلامة تبقى في آخر جزئها). علامة بلا مسافة بعدها («3.5») لا تقسم."""
    text = " ".join(str(text).split())
    if not marks or not text:
        return [text] if text else []
    return [c for c in re.split(r"(?<=[" + re.escape(marks) + r"])\s+", text) if c]


def clause_wrap(draw, text: str, font, max_w: int, marks: str) -> list[str]:
    """كل جملة تبدأ سطرًا جديدًا، والجملة التي لا تسع سطرًا تُكمل في سطر تحته قبل أن تبدأ التالية: «…بسبب / عجزه، / لو كان…»
    لا «…بسبب / عجزه، لو كان…» (قرار صاحب المشروع 7/11: القارئ يتبع الجملة سطرًا بسطر كما تُنطق)."""
    out: list[str] = []
    for part in clauses(text, marks):
        out += imaging.wrap(draw, part, font, max_w)
    return out


def _fit(draw, text, font_path, max_width, max_lines, start, minimum, weight, line_factor, cfg=None):
    """imaging.fit_text بمعامل مسافة اختياري؛ بلا معامل يبقى النداء القديم نفسه. مع clause_lines تبدأ كل جملة سطرًا جديدًا،
    وإن لم تسع أسطرُ الجمل max_lines حتى بأصغر حجم عاد التقسيم القديم (أسطر أكثر لا تُقصّ نصًا)."""
    marks = clause_marks(cfg)
    if marks and len(clauses(text, marks)) > 1:
        lf = 1.62 if line_factor is None else line_factor
        for size in range(start, minimum - 1, -2) if start > minimum else [minimum]:
            font = imaging.load_font(font_path, size, weight)
            lines = clause_wrap(draw, text, font, max_width, marks)
            if len(lines) <= max_lines:
                return font, lines, int(size * lf)
    if line_factor is None:
        return imaging.fit_text(draw, text, font_path, max_width, max_lines, start, minimum, weight)
    return imaging.fit_text(draw, text, font_path, max_width, max_lines, start, minimum, weight, line_factor=line_factor)


_ARABIC_RE = re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN_RE = re.compile("[A-Za-z\u00c0-\u024f]")


def latin_only(text: str) -> bool:
    """سطر لاتيني خالص: فيه حرف لاتيني ولا حرف عربي. المختلط يبقى بخط العربية كاملًا (Issue #1441)."""
    return bool(_LATIN_RE.search(text)) and not _ARABIC_RE.search(text)


def face(cfg, text: str, kind: str) -> tuple[str, str | None]:
    """(مسار الخط، الوزن) لنص في الريل (Issue #1441): اللاتيني الخالص Kalam-Bold، وغيره Playpen بوزن العناوين (display)
    أو النصوص (body)."""
    f = cfg.path("reel.render.fonts")
    if latin_only(text):
        return f["latin"], None
    return f["arabic"], f["display_weight" if kind == "display" else "body_weight"]


def size_pair(cfg, key: str) -> tuple[int, int]:
    """(حجم البداية، الأدنى) لنص كبير من reel.render.sizes."""
    s = cfg.path("reel.render.sizes")[key]
    return int(s[0]), int(s[1])


class _Pen:
    """لوحة 1080×1920 ترسم نصًا عربيًا بأدوات imaging وتسجّل صندوق كل نص لفحص المنطقة الآمنة."""

    def __init__(self, cfg, boxes: list | None, transparent: bool = False):
        r = cfg.path("reel.render")
        self.w, self.h = int(r["width"]), int(r["height"])
        self.navy = imaging.hex_rgb(cfg.path("brand.primary_color"))
        self.gold = imaging.hex_rgb(cfg.path("brand.accent_color"))
        self.white = (255, 255, 255)
        self.img = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0) if transparent else self.navy + (255,))
        self.d = ImageDraw.Draw(self.img)
        self.boxes = boxes if boxes is not None else []
        # الهامشان متساويان فيقع مركز النص في منتصف الشاشة تمامًا (كان x0=60 يزيحه 35 بكسل يسارًا). S10: الهامش safe.side لا عرض
        # عمود الأزرار، فعمود الأزرار يمنعه الحد السفلي للنص؛ والهامش يحسب قصّ فيسبوك الجانبين حين يملأ الهاتف
        sf = r["safe"]
        side = int(sf.get("side", sf["right_col_width"]))
        self.x1 = self.w - side
        self.x0 = side
        self._safe_box = (int(sf.get("top", 230)), self.h - int(sf.get("bottom", 440)))
        self.cx = (self.x0 + self.x1) // 2
        self.max_w = self.x1 - self.x0
        self.cfg = cfg

    def font(self, path: str, size: int, weight: str | None = None):
        return imaging.load_font(path, size, weight)

    def face(self, text: str, kind: str) -> tuple[str, str | None]:
        return face(self.cfg, text, kind)

    def fnt(self, text: str, kind: str, size: int):
        return imaging.load_font(*self.face(text, kind)[:1], size, self.face(text, kind)[1])

    def ink(self, text: str, font, xy, anchor: str, ltr: bool = False) -> tuple:
        """صندوق الحبر الفعلي لنص يُرسم عند xy بالمرساة نفسها (النص المحضَّر والخيارات نفسها كالرسم).
        التقدّم بـsize×1.45 من نقطة الرسم لا من الحبر هو ما أخفى تداخل الشريط السفلي عن اختبار المنطقة الآمنة."""
        if ltr:
            kw = {"direction": "ltr", "language": "en"} if imaging.HAS_RAQM else {}
            return self.d.textbbox(xy, text, font=font, anchor=anchor, **kw)
        return self.d.textbbox(xy, imaging._prepare(text), font=font, anchor=anchor, **imaging._kwargs())

    def line(self, text: str, font, fill, y: int, *, align: str = "center", ltr: bool = False, dx: int = 0) -> int:
        """سطر واحد؛ يعيد y التالي. المحاذاة وسطية أو يمينية عند الحدّ الآمن."""
        _, h = imaging.measure(self.d, text, font)
        lh = int(font.size * 1.45) if hasattr(font, "size") else h
        xy, anchor = ((self.cx, y), "ma") if align == "center" else ((self.x1 - dx, y), "ra")
        if ltr:
            imaging.draw_text_ltr(self.d, xy, text, font, fill, anchor=anchor)
        else:
            imaging.draw_text(self.d, xy, text, font, fill, anchor=anchor)
        self.boxes.append(tuple(self.ink(text, font, xy, anchor, ltr)))
        return y + lh

    def ink_line(self, text: str, font_path: str, weight: str | None, size: int, fill, *, prev_bottom: int | None,
                 gap: int, limit: int, min_size: int | None = None, ltr: bool = False, warn: bool = True,
                 y_top: int | None = None) -> int | None:
        """سطر يمينيّ يوضع بحبره: أعلى حبره = prev_bottom + gap (أو y_top)، ويُصغَّر بخطوة 2 حتى min_size إن تجاوز حبره
        الحدّ السفلي limit أو خرج عن x0..x1 أفقيًا (كان التصغير للحد السفلي وحده فبدأ حبر سطر طويل عند x=−294).
        يعيد أسفل حبره، أو None (مع تحذير إن warn) إن لم يسعه الحدّان أو غاب حرفه من كل الخطوط."""
        for sz in range(size, (min_size if min_size is not None else size) - 1, -2):
            font = pick_font(text, font_path, sz, weight)
            if font is None:
                return None
            left0, top0, right0, bottom0 = self.ink(text, font, (self.x1, 0), "ra", ltr)
            y = (y_top if y_top is not None else prev_bottom + gap) - top0
            # حبر Playpen وKalam يتجاوز مرساة اليمين بكسلين أحيانًا (انحياز جانبي): يُزاح السطر يسارًا بالتجاوز فلا يتخطى حبره x1
            over = max(0, right0 - self.x1)
            if y + bottom0 <= limit and left0 - over >= self.x0:
                return self.line_at(text, font, fill, y, ltr, over)
        if warn:
            log.warning("سطر لا يسع الشريط السفلي فحُذف: %r", text[:40])
        return None

    def line_at(self, text: str, font, fill, y: int, ltr: bool, over: int = 0) -> int:
        self.line(text, font, fill, y, align="right", ltr=ltr, dx=over)
        return int(self.boxes[-1][3])

    def text_line(self, text: str, font_path: str, weight: str | None, size: int, fill, y: int, *,
                  align: str = "center", ltr: bool = False) -> int:
        """سطر بحارس الخط: ينتقل إلى Cairo عند حرف غائب، ويُحذف السطر إن بقي ناقصًا. يعيد y التالي."""
        font = pick_font(text, font_path, size, weight)
        if font is None:
            return y
        return self.line(text, font, fill, y, align=align, ltr=ltr)

    def block(self, text: str, font_path: str, weight: str | None, fill, y_mid: int, *, start: int, minimum: int,
              max_lines: int = 8, align: str = "center", y_top: int | None = None,
              line_factor: float | None = None) -> int:
        """نص متعدد الأسطر يُصغَّر ليسع العرض الآمن؛ يتمركز رأسيًا حول y_mid (أو يبدأ من y_top)."""
        font, lines, lh = _fit(self.d, text, font_path, self.max_w, max_lines, start, minimum, weight, line_factor, self.cfg)
        total = lh * len(lines)
        safe = self._safe()
        y = y_top if y_top is not None else int(y_mid - total / 2)
        y = max(safe[0], min(y, safe[1] - total))
        for ln in lines:
            xy, anchor = ((self.cx, y), "ma") if align == "center" else ((self.x1, y), "ra")
            imaging.draw_text(self.d, xy, ln, font, fill, anchor=anchor)
            self.boxes.append(tuple(self.ink(ln, font, xy, anchor)))
            y += lh
        return y

    def typed_block(self, text: str, prefix: str, font_path: str, weight: str | None, fill, y_mid: int, *, start: int,
                    minimum: int, max_lines: int = 8, line_factor: float | None = None) -> None:
        """block وسطيّ بالتخطيط نفسه (حجم الخط وتقسيم الأسطر من الجملة كاملة) لكن يُرسم منه ما كُتب حتى prefix.
        الحروف لا تتحرك: السطر الجزئي يُحاذى بحافة حبره اليمنى عند حافة السطر نفسه مكتملًا، ولا يبدأ سطر قبل اكتمال سابقه.
        العدّ بالحروف غير المسافة لأن prefix قد تتغير مسافاته، وتقسيم الأسطر لا يغيّر الحروف نفسها."""
        font, lines, lh = _fit(self.d, text, font_path, self.max_w, max_lines, start, minimum, weight, line_factor, self.cfg)
        total = lh * len(lines)
        safe = self._safe()
        y = max(safe[0], min(int(y_mid - total / 2), safe[1] - total))
        shown = sum(1 for c in prefix if not c.isspace())
        for ln in lines:
            if shown <= 0:
                break
            n = sum(1 for c in ln if not c.isspace())
            full_xy = (self.cx, y)
            if shown >= n:
                imaging.draw_text(self.d, full_xy, ln, font, fill, anchor="ma")
                self.boxes.append(tuple(self.ink(ln, font, full_xy, "ma")))
            else:
                seen, cut = 0, len(ln)
                for i, c in enumerate(ln):
                    seen += 0 if c.isspace() else 1
                    if seen == shown:
                        cut = i + 1
                        break
                part = ln[:cut]
                right = self.ink(ln, font, full_xy, "ma")[2]
                # الحبر الفعلي لا نقطة المرساة هو ما يُطابَق: حرف أول السطر قد يتغيّر انحناؤه بين الجزئي والكامل
                right_now = self.ink(part, font, (right, y), "ra")[2]
                xy = (right + (right - right_now), y)
                imaging.draw_text(self.d, xy, part, font, fill, anchor="ra")
                self.boxes.append(tuple(self.ink(part, font, xy, "ra")))
                break
            shown -= n
            y += lh

    def _safe(self) -> tuple[int, int]:
        # من الإعداد (S10) لا ثابتًا: كان 230..1480 فنزل نص طويل تحت أزرار فيسبوك ونص المنشور
        return self._safe_box

    def rule(self, y: int, width: int = 320) -> None:
        self.d.rectangle((self.cx - width // 2, y, self.cx + width // 2, y + 6), fill=self.gold)

    def rgb(self) -> Image.Image:
        return self.img.convert("RGB")


def frame_title(cfg, title: str, date_text: str, boxes=None) -> Image.Image:
    p = _Pen(cfg, boxes)
    r = cfg.path("reel.render")
    badge = r.get("badge_text", "تحليل")
    bfont = p.fnt(badge, "display", 54)
    bw, bh = imaging.measure(p.d, badge, bfont)
    top = 520
    p.d.rounded_rectangle((p.cx - bw // 2 - 40, top, p.cx + bw // 2 + 40, top + bh + 50), radius=28,
                          fill=imaging.hex_rgb(r.get("badge_bg", "#8EC5FF")))
    p.line(badge, bfont, p.navy, top + 14)
    (fpath, fw), lf = p.face(title, "display"), float(cfg.path("reel.render.fonts.line_factor"))
    y_top, below = top + bh + 110, 206      # below: القاعدة والتاريخ والمعرّف تحت العنوان
    start, minimum = 96, 52
    # العنوان الأكبر لا يدفع التاريخ والمعرّف خارج المنطقة الآمنة: يُصغَّر (max_lines كما هو) حتى يسعهما
    floor = 52           # الحجم القديم: أدنى ما يُصغَّر إليه العنوان الطويل جدًا ليبقى كل شيء في المنطقة الآمنة
    while start > floor:
        _, lines_, lh_ = _fit(p.d, title, fpath, p.max_w, 6, start, min(minimum, start), fw, lf, cfg)
        if y_top + lh_ * len(lines_) + below <= p._safe()[1]:
            break
        start -= 2
    y = p.block(title, fpath, fw, p.white, 0, start=start, minimum=min(minimum, start), max_lines=6, y_top=y_top,
                line_factor=lf)
    p.rule(y + 30)
    y = p.line(date_text, p.fnt(date_text, "body", 44), p.gold, y + 70)
    handle = cfg.path("brand.handle") or "@almujez"
    p.line(handle, p.fnt(handle, "body", 44), p.white, y + 10, ltr=True)
    return p.rgb()


def frame_hook_text(cfg, title: str, boxes=None, transparent: bool = True) -> Image.Image:
    """نص الهوك (Issue #1429): عنوان السيناريو بالرقعة أبيض متمركزًا رأسيًا حول hook.text_y داخل المنطقة الآمنة. شفاف فوق
    خلفية متحركة، وبلا خلفية يُرسم على الكحلي الثابت."""
    p = _Pen(cfg, boxes, transparent=transparent)
    (fpath, fw), lf = p.face(title, "display"), float(cfg.path("reel.render.fonts.line_factor"))
    start, minimum = size_pair(cfg, "hook")
    p.block(title, fpath, fw, p.white, int(cfg.path("reel.render.hook.text_y", 1180)), start=start,
            minimum=minimum, max_lines=4, line_factor=lf)
    return p.img if transparent else p.rgb()


def _narration_pen(cfg, sentence: str, boxes, bg: dict | None):
    """لوحة الراوي ومعاملات نصها. بلا خلفية: كحلي، وسط الشاشة. بخلفية: لوحة شفافة والنص كما هو (تخطيط واحد).
    الأحجام 160/140 وأربعة أسطر (Issue #1423): حروف الرقعة أصغر بصريًا من Tajawal (حبر «ومن»: XB 72 ← 56 بكسل، الرقعة 108
    ← 60)، فـ«أكبر 50%» في #1419 لم يتحقق؛ والجملة التي لا تسع تُقسم إلى مقاطع (narration_segments)."""
    # بخلفية: إطار شفاف بلا صورة (الخلفية تيار فيديو مستقل يتحرك تحته، Issue #1447)؛ بلا خلفية: الكحلي كما كان
    p = _Pen(cfg, boxes, transparent=bg is not None)
    start, minimum = size_pair(cfg, "narration")
    if bg is not None and bg.get("map_layout"):
        # جملة خلفها خريطة: النص ينزل تحت منطقة الأماكن وبأسطر أقل، وما لا يسع يُقسم مقاطع كالمعتاد (narration_segments)؛
        # بوسطه المعتاد (860) غطّى أربعة أسطر عدن واسمها في أول تجربة حقيقية
        m = cfg.path("reel.maps.text")
        return p, dict(y_mid=int(m["y_mid"]), start=start, minimum=minimum, max_lines=int(m["max_lines"]))
    return p, dict(y_mid=860, start=start, minimum=minimum, max_lines=4)


def _narration_font(cfg, bg: dict | None, text: str = "") -> tuple[str, str | None, float | None]:
    """خط الراوي ووزنه ومعامل مسافته: Playpen Bold (Issue #1441)."""
    path, weight = face(cfg, text, "body")
    return path, weight, float(cfg.path("reel.render.fonts.line_factor"))


def frame_narration(cfg, sentence: str, boxes=None, bg: dict | None = None) -> Image.Image:
    p, kw = _narration_pen(cfg, sentence, boxes, bg)
    fpath, fw, lf = _narration_font(cfg, bg, sentence)
    p.block(sentence, fpath, fw, p.white, kw["y_mid"], start=kw["start"], minimum=kw["minimum"],
            max_lines=kw["max_lines"], line_factor=lf)
    return p.img if bg is not None else p.rgb()


def frame_narration_typed(cfg, sentence: str, prefix: str, boxes=None, bg: dict | None = None) -> Image.Image:
    """إطار الراوي وقد كُتب من الجملة ما قبل prefix. الجملة كاملة ← frame_narration نفسه بالبكسل."""
    if sum(1 for c in prefix if not c.isspace()) >= sum(1 for c in sentence if not c.isspace()):
        return frame_narration(cfg, sentence, boxes, bg)
    p, kw = _narration_pen(cfg, sentence, boxes, bg)
    fpath, fw, lf = _narration_font(cfg, bg, sentence)
    p.typed_block(sentence, prefix, fpath, fw, p.white, kw["y_mid"], start=kw["start"], minimum=kw["minimum"],
                  max_lines=kw["max_lines"], line_factor=lf)
    return p.img if bg is not None else p.rgb()


# ───────────── ظهور الراوي سطرًا فسطرًا (Issue #1419) ─────────────


def _nonspace(text: str) -> int:
    return sum(1 for c in text if not c.isspace())


def _fits(draw, text: str, font, max_w: int, max_lines: int, marks: str = "") -> bool:
    # مع marks يُعدّ بأسطر الجمل وحدها: جملة طويلة لا تسع جملها مفصولة تُقسم مقاطع عند «،» بدل أن ترجع إلى التقسيم بالعرض
    if marks and len(clauses(text, marks)) > 1:
        return len(clause_wrap(draw, text, font, max_w, marks)) <= max_lines
    return len(imaging.wrap(draw, text, font, max_w)) <= max_lines


def _phrase_start(word: str, cfg) -> bool:
    """هل تبدأ الكلمة عبارة (القضية 2116)؟ حرف من split_before، أو كلمة بواو/فاء عطف ملتصقة بعدها ثلاثة أحرف فأكثر."""
    cl = (cfg.path("reel.render.clause_lines") or {}) if cfg is not None else {}
    w = word.strip("«»\"'()")
    if w in (cl.get("split_before") or []):
        return True
    return any(w.startswith(c) and len(w) - len(c) >= 3 for c in cl.get("split_conjunctions") or [])


def _split_mid(draw, text: str, font, max_w: int, max_lines: int, cfg=None) -> list[str]:
    """مقطع بلا فاصلة لا يسع: يُقسم عند مسافة قريبة من منتصفه، ويتكرر على كل نصف حتى يسع. كلمة واحدة لا تُقسم أبدًا. مع cfg
    (القضية 2116: «ورئيس حزب | يشار») تُفضَّل المسافة التي تليها بداية عبارة: الكلفة بُعدها عن المنتصف نسبةً إلى الطول، وغيرها
    يزيد phrase_penalty."""
    if _fits(draw, text, font, max_w, max_lines) or " " not in text:
        return [text]
    mid = len(text) / 2
    spaces = [i for i, c in enumerate(text) if c == " "]
    cl = (cfg.path("reel.render.clause_lines") or {}) if cfg is not None else {}
    pen = float(cl.get("phrase_penalty", 0) or 0) if cl.get("enabled") else 0.0

    def cost(i: int) -> float:
        nxt = text[i + 1:].split(" ", 1)[0]
        return abs(i - mid) / max(len(text), 1) + (0.0 if not pen or _phrase_start(nxt, cfg) else pen)
    cut = min(spaces, key=cost)
    return (_split_mid(draw, text[:cut], font, max_w, max_lines, cfg)
            + _split_mid(draw, text[cut + 1:], font, max_w, max_lines, cfg))


def narration_segments(cfg, sentence: str, bg: dict | None = None) -> list[str]:
    """وحدات العرض «مقاطع» من الجملة: تسع الجملة خمسة أسطر بأصغر حجم (80) فمقطع واحد، وإلا تُقسم عند «،» و«؛» إلى أقل
    عدد من المقاطع يسع كلًّا منها (تقسيم جشع من أولها)، والمقطع الذي لا يسعه فاصلة يُقسم عند مسافة. لا كلمة تُحذف
    أو تتكرر: وصل المقاطع بمسافة يساوي الجملة بعد توحيد مسافاتها."""
    sentence = " ".join(sentence.split())
    p, kw = _narration_pen(cfg, sentence, [], bg)
    fpath, fw, _ = _narration_font(cfg, bg, sentence)
    font = imaging.load_font(fpath, kw["minimum"], fw)
    marks = clause_marks(cfg)
    if _fits(p.d, sentence, font, p.max_w, kw["max_lines"], marks):
        return [sentence]
    clauses = re.split(r"(?<=[،؛])\s+", sentence)
    out: list[str] = []
    cur = ""
    for clause in clauses:
        joined = f"{cur} {clause}".strip()
        if _fits(p.d, joined, font, p.max_w, kw["max_lines"], marks):
            cur = joined
            continue
        if cur:
            out.append(cur)
        cur = ""
        if _fits(p.d, clause, font, p.max_w, kw["max_lines"]):
            cur = clause
        else:
            out.extend(_split_mid(p.d, clause, font, p.max_w, kw["max_lines"], cfg))
    if cur:
        out.append(cur)
    return _merge_short_segments(out, cfg, lambda t: _fits(p.d, t, font, p.max_w, kw["max_lines"], marks),
                                 lambda t: _split_mid(p.d, t, font, p.max_w, kw["max_lines"], cfg))


def _merge_short_segments(segs: list[str], cfg, fits, split) -> list[str]:
    """مقطع أقصر من reveal.min_segment_words كلمة يُضمّ إلى جاره (التالي، أو السابق إن كان الأخير)، وما لا يسعه الاثنان معًا يُقسم من
    وسطه (split، بلا فاصلة) فلا تبقى شاشة لعبارة افتتاحية وحدها (ريل b8c4eb7a6ce5: «وفي الكونغرس الأمريكي،»). لا كلمة تُحذف أو تتكرر."""
    n = int(cfg.path("reel.render.reveal.min_segment_words", 0) or 0)
    if n <= 0 or len(segs) < 2:
        return segs
    segs = list(segs)
    k, guard = 0, 4 * len(segs) + 4      # حدّ للدوران: تقسيم من الوسط قد يعيد قصيرًا فلا يُعاد بلا نهاية
    while k < len(segs) and len(segs) > 1 and guard > 0:
        guard -= 1
        if len(segs[k].split()) >= n:
            k += 1
            continue
        j = k + 1 if k + 1 < len(segs) else k - 1
        a, b = min(k, j), max(k, j)
        both = f"{segs[a]} {segs[b]}"
        repl = [both] if fits(both) else split(both)
        if len(repl) == 2 and repl == [segs[a], segs[b]]:
            k += 1      # التقسيم من الوسط أعاد القسمة نفسها: لا تحسين ممكن
            continue
        segs[a:b + 1] = repl
        k = a
    return segs


def narration_lines(cfg, segment: str, bg: dict | None = None) -> list[str]:
    """أسطر المقطع كما ستُرسم (حجم الخط من المقطع كاملًا فلا يتغير بين الإطارات)."""
    p, kw = _narration_pen(cfg, segment, [], bg)
    fpath, fw, lf = _narration_font(cfg, bg, segment)
    return _fit(p.d, segment, fpath, p.max_w, kw["max_lines"], kw["start"], kw["minimum"], fw, lf, cfg)[1]


def narration_word_layout(cfg, segment: str, bg: dict | None = None) -> list:
    """بلاطات كلمات مقطع الراوي في مواضعها النهائية كما يرسمها frame_narration (الخط والحجم والأسطر ووسط الكتلة نفسها)،
    كي ينزل السياق كلمةً كلمة كالعنوان والسؤال (قرار صاحب المشروع 7/11) دون أن يتغير شكله بعد اكتمال ظهوره."""
    import numpy as np
    p, kw = _narration_pen(cfg, segment, [], bg)
    fpath, fw, lf = _narration_font(cfg, bg, segment)
    font, lines, lh = _fit(p.d, segment, fpath, p.max_w, kw["max_lines"], kw["start"], kw["minimum"], fw, lf, cfg)
    total = lh * len(lines)
    safe = p._safe()
    top = max(safe[0], min(int(kw["y_mid"] - total / 2), safe[1] - total))
    kwargs = imaging._kwargs()

    def adv(s: str) -> float:
        return p.d.textlength(imaging._prepare(s), font=font, **kwargs)
    tiles: list = []
    for j, ln in enumerate(lines):
        y = int(top + j * lh)
        # السطر يُرسم كاملًا كما في frame_narration ثم يُقصّ أعمدةً بين الكلمات: رسم كل كلمة وحدها بموضع محسوب من
        # عرض الحروف يزيحها بكسلًا أو أكثر (تقريب Raqm)، فيقفز النص حين يكتمل
        line = _Pen(cfg, [], transparent=True)
        imaging.draw_text(line.d, (p.cx, y), ln, font, line.white, anchor="ma")
        la = np.asarray(line.img)[..., 3]
        rows = np.nonzero(la.max(axis=1) > 0)[0]
        y0, y1 = (int(rows.min()), int(rows.max()) + 1) if len(rows) else (y, y + 1)
        # حدود الكلمات التقريبية من مواضعها المحسوبة، والقصّ في منتصف الفراغ بين حبر كلمتين متجاورتين
        right = p.cx + adv(ln) / 2
        toks = ln.split()
        spans = []
        for k, tok in enumerate(toks):
            x = right - (adv(" ".join(toks[:k]) + " ") if k else 0)
            spans.append((x - adv(tok), x))
        cuts = [line.w] + [int(round((spans[k][0] + spans[k + 1][1]) / 2)) for k in range(len(toks) - 1)] + [0]
        for k in range(len(toks)):
            x0, x1 = max(cuts[k + 1], 0), min(cuts[k], line.w)
            if x1 <= x0:
                x0, x1 = x0, x0 + 1
            tiles.append((line.img.crop((x0, y0, x1, y1)), (x0, y0)))
    return tiles


def narration_seg_word_times(segment: str, span: float) -> list[float]:
    """زمن كل كلمة داخل مقطع الراوي: بنسبة حروف ما قبلها (بلا مسافات) من مدة نطق المقطع، كما تحسب narration_word_times."""
    words = segment.split()
    total = sum(len(w) for w in words) or 1
    out, before = [], 0
    for w in words:
        out.append(span * before / total)
        before += len(w)
    return out


def reveal_steps(line_chars: list[int], speech_seconds: float, hold_seconds: float, fps: float,
                 fade: float) -> list[tuple[tuple, float]]:
    """خطوات ظهور أسطر مقطع: [(شفافية كل سطر 0..1، المدة)]. السطر k يبدأ عند نسبة حروف ما قبله (غير المسافة) من مدة
    الكلام ويتلاشى خلال fade بإطارات على fps؛ ما استقر من الحالات المتتالية يُدمج. آخر حالة (كل الأسطر كاملة) تبقى
    حتى نهاية الصمت. المجموع = الكلام + الصمت."""
    frame = 1.0 / fps
    speech = max(float(speech_seconds), 0.0)
    total = speech + max(float(hold_seconds), 0.0)
    n = len(line_chars)
    all_chars = sum(line_chars) or 1
    starts = [speech * sum(line_chars[:k]) / all_chars for k in range(n)]
    fade = max(float(fade), frame)
    full = (1.0,) * n
    steps: list[list] = []
    i = 0
    while i * frame < total - 1e-9:
        t = i * frame
        state = tuple(round(min(max((t - s) / fade, 0.0), 1.0), 4) for s in starts)
        if state == full:
            break
        dur = min(frame, total - t)
        if steps and steps[-1][0] == state:
            steps[-1][1] += dur
        else:
            steps.append([state, dur])
        i += 1
    rest = total - sum(d for _, d in steps)
    if rest > 1e-9:
        steps.append([full, rest])
    return [(s, d) for s, d in steps] or [(full, max(total, frame))]


def frame_narration_reveal(cfg, segment: str, alphas, boxes=None, bg: dict | None = None) -> Image.Image:
    """إطار مقطع الراوي وسطوره بشفافياتها: التخطيط (حجم الخط وأماكن الأسطر) من المقطع كاملًا فلا يتحرك سطر بعد اكتمال
    ظهوره، والسطر الظاهر جزئيًا يصعد reveal.rise بكسل إلى موضعه. كل الشفافيات 1 ← frame_narration نفسه بالبكسل."""
    p, kw = _narration_pen(cfg, segment, boxes, bg)
    fpath, fw, lf = _narration_font(cfg, bg, segment)
    font, lines, lh = _fit(p.d, segment, fpath, p.max_w, kw["max_lines"], kw["start"], kw["minimum"], fw, lf, cfg)
    total = lh * len(lines)
    safe = p._safe()
    y = max(safe[0], min(int(kw["y_mid"] - total / 2), safe[1] - total))
    rise = float(cfg.path("reel.render.reveal.rise", 0) or 0)
    for k, ln in enumerate(lines):
        a = float(alphas[k]) if k < len(alphas) else 1.0
        if a > 0:
            yy = y + round(rise * (1 - a))
            xy = (p.cx, yy)
            if a >= 1.0:
                imaging.draw_text(p.d, xy, ln, font, p.white, anchor="ma")
            else:
                layer = Image.new("RGBA", p.img.size, (0, 0, 0, 0))
                imaging.draw_text(ImageDraw.Draw(layer), xy, ln, font, p.white, anchor="ma")
                layer.putalpha(layer.getchannel("A").point(lambda v, a=a: int(v * a)))
                p.img.alpha_composite(layer)
            p.boxes.append(tuple(p.ink(ln, font, xy, "ma")))
        y += lh
    return p.img if bg is not None else p.rgb()


def typewriter_steps(text: str, speech_seconds: float, hold_seconds: float, fps: float) -> list[tuple[str, float]]:
    """خطوات الكتابة حرفًا حرفًا: [(البادئة، المدة)]. الحرف k من N (غير المسافة) يظهر عند k/N من speech_seconds،
    والمسافة تظهر مع الحرف الذي يليها. أول خطوة بادئتها فارغة (يمتد معها صمت الانتقال)، وآخر خطوة النص كاملًا تبقى
    hold_seconds. لا خطوة أقصر من إطار: الأحرف التي تقع في إطار واحد تُدمج فيظهر آخرها. المجموع = speech + hold."""
    text = text.strip()
    frame = 1.0 / fps
    speech = max(float(speech_seconds), 0.0)
    hold = max(float(hold_seconds), frame)
    idx = [i for i, c in enumerate(text) if not c.isspace()]
    if not idx or speech < frame:
        return [(text, speech + hold)]
    n = len(idx)
    groups: dict[int, str] = {}
    for k, i in enumerate(idx, 1):
        # أول حرف لا يسبق الإطار الأول كي تبقى الخطوة الفارغة بمدة إطار على الأقل
        groups[max(1, round(k / n * speech * fps))] = text[: i + 1]
    ordered = sorted(groups.items())
    starts = [0.0] + [f / fps for f, _ in ordered]
    prefixes = [""] + [p for _, p in ordered]
    starts[-1] = speech        # النص الكامل يظهر عند نهاية الكلام تمامًا لا عند أقرب إطار
    for i in range(len(starts) - 2, 0, -1):
        if starts[i + 1] - starts[i] < frame - 1e-9:
            del starts[i], prefixes[i]
    durs = [starts[i + 1] - starts[i] for i in range(len(starts) - 1)] + [hold]
    return list(zip(prefixes, durs))


def frame_question(cfg, question: str, boxes=None) -> Image.Image:
    p = _Pen(cfg, boxes)
    r = 120
    cy = 520
    p.d.ellipse((p.cx - r, cy - r, p.cx + r, cy + r), fill=p.gold)
    qfont = p.fnt("؟", "display", 170)
    # مركز الحبر الفعلي لا مركز مربع الخط عند مركز الدائرة (Issue #1429): الذيل السفلي كان يخرج منها بإزاحة ثابتة
    ink = p.ink("؟", qfont, (p.cx, 0), "ma")
    imaging.draw_text(p.d, (p.cx + p.cx - (ink[0] + ink[2]) / 2, cy - (ink[1] + ink[3]) / 2), "؟", qfont, p.navy, anchor="ma")
    (fpath, fw), lf = p.face(question, "display"), float(cfg.path("reel.render.fonts.line_factor"))
    start, minimum = size_pair(cfg, "question")
    share_text = cfg.path("reel.render.texts.share")
    share_font = p.fnt(share_text, "body", 46)
    # السؤال يبدأ بحبره تحت الدائرة بـ50 بكسلًا (لا يتمركز حول نقطة فيلامسها حين يطول) وينتهي حبره قبل «شاركونا» بـ30
    top_ink = cy + r + 50
    # S10: «شاركونا» كانت عند 1250 تحت أزرار فيسبوك؛ صارت فوق الحد السفلي الآمن بسطرها
    share_y = p._safe()[1] - 70
    bottom_ink = p.ink(share_text, share_font, (p.cx, share_y), "ma")[1] - 30
    best = None
    for max_lines in range(8, 0, -1):
        for size in range(start, min(minimum, start) - 1, -2):
            font, lines_, lh_ = _fit(p.d, question, fpath, p.max_w, max_lines, size, min(minimum, size), fw, lf, cfg)
            if not lines_:
                continue
            y = top_ink - min(p.ink(ln, font, (p.cx, 0), "ma")[1] for ln in lines_)
            low = y + (len(lines_) - 1) * lh_ + max(p.ink(ln, font, (p.cx, 0), "ma")[3] for ln in lines_)
            best = (font, lines_, lh_, y)
            if low <= bottom_ink:
                break
        else:
            continue
        break
    if best is not None:        # أصغر محاولة تُعتمد إن لم يسع شيء (سؤال شاذ الطول) ولا يُحذف النص
        font, lines_, lh_, y = best
        for ln in lines_:
            imaging.draw_text(p.d, (p.cx, y), ln, font, p.white, anchor="ma")
            p.boxes.append(tuple(p.ink(ln, font, (p.cx, y), "ma")))
            y += lh_
    p.line(share_text, share_font, p.gold, share_y)
    return p.rgb()


def _logo_ratio(cfg) -> float | None:
    """ارتفاع الشعار ÷ عرضه بعد قصّ هوامشه الشفافة (كما يُركَّب)، أو None إن غاب الملف."""
    src = imaging.find_logo(cfg.path("brand.logo"))
    if src is None:
        return None
    try:
        img = Image.open(src).convert("RGBA")
        bbox = img.getchannel("A").getbbox() or (0, 0, *img.size)
        return (bbox[3] - bbox[1]) / max(bbox[2] - bbox[0], 1)
    except Exception:  # noqa: BLE001 -- ملف تالف يعامَل كغائب فتعود العبارة
        return None


def frame_outro(cfg, channels: str, boxes=None, credit: str = "", transparent: bool = False) -> Image.Image:
    p = _Pen(cfg, boxes, transparent=transparent)
    t = cfg.path("reel.render.texts")
    ratio = _logo_ratio(cfg)
    if ratio is not None:
        # الشعار الكبير (يبلغه الشعار المتحرك في التمريرة الأخيرة) يحلّ محلّ «تابعوا الموجز»؛ الإطار يترك له موضعه ويرسم
        # ما بعده يُزاح بارتفاعه (Issue #1592، R5h)
        oc = cfg.path("reel.render.outro")
        y = int(oc["logo_top"]) + round(int(oc["logo_width"]) * ratio)
    else:
        # بلا شعار: العبارة كما كانت احتياطًا، بحجم 162 يُصغَّر عند الحاجة حتى يسع العرض الآمن
        size, (ffont, fweight) = int(cfg.path("reel.render.sizes.follow")), p.face(t["follow"], "display")
        while size > 40:
            font = pick_font(t["follow"], ffont, size, fweight)
            if font is None:
                break
            box = p.ink(t["follow"], font, (p.cx, 0), "ma")
            if box[2] - box[0] <= p.max_w:
                break
            size -= 2
        y = p.text_line(t["follow"], ffont, fweight, size, p.white, 560)
    # لا خط ذهبي تحت الشعار الكبير (P1a، Issue #1600): الشعار يكفي فاصلًا، وما تحته يبقى في مواضعه
    y = p.block(t["tagline"], *p.face(t["tagline"], "body"), p.white, 0, start=52, minimum=36, max_lines=3, y_top=y + 60)
    handle = cfg.path("brand.handle") or "@almujez"
    hy = p.line(handle, p.fnt(handle, "body", 54), p.gold, y + 20, ltr=True)
    # S12: الخاتمة بلا سطري المصادر ومصدر الصورة إلا إن فُعّل outro_credits؛ المصادر بروابطها في التعليق الأول للمنشور
    if not cfg.path("reel.render.outro_credits", False):
        return p.img if transparent else p.rgb()
    clips = t["clips_from"].format(channels=channels)
    # S10: كان y_top=1180 ثابتًا وسطر مصدر الصورة تحته فنزلا تحت أزرار فيسبوك ونص المنشور؛ صار تحت المعرّف مباشرة
    y = p.block(clips, *p.face(clips, "body"), (200, 208, 224), 0, start=36, minimum=26, max_lines=4,
                y_top=min(1180, int(hy) + 60))
    if credit:
        _credit_line(p, cfg, credit, y)
    return p.img if transparent else p.rgb()


def _credit_line(p: "_Pen", cfg, credit: str, y: int) -> None:
    """سطر مصدر الصورة المستقل بخط سطر «المقاطع من» نفسه، يُصغَّر حتى يسع عرض النص الآمن فلا يُقسم أبدًا.
    اسم لاتيني بقي بلا مقابل عربي (نطاق موقع) يُرسم وحده LTR ملاصقًا لـ«الصورة:» على يسارها: سطر bidi واحد يقلب النقاط
    والشرطات في النطاق."""
    label, _, name = credit.partition(": ")
    latin = bool(name) and bool(re.search(r"[A-Za-z]", name)) and not re.search(r"[؀-ۿ]", name)
    fill = (200, 208, 224)
    for size in range(36, 15, -2):
        font = p.fnt(credit, "body", size)
        if not latin:
            if imaging.measure(p.d, credit, font)[0] <= p.max_w:
                p.line(credit, font, fill, y)
                return
            continue
        nfont = p.fnt(name, "body", size)       # اسم الناشر اللاتيني بـKalam وبطاقة «الصورة:» بـPlaypen
        lw = p.ink(label + ":", font, (0, 0), "la")
        nw = p.ink(name, nfont, (0, 0), "la", True)
        gap = max(size // 4, 6)
        total = (lw[2] - lw[0]) + gap + (nw[2] - nw[0])
        if total <= p.max_w:
            right = p.cx + total // 2
            imaging.draw_text(p.d, (right, y), label + ":", font, fill, anchor="ra")
            p.boxes.append(tuple(p.ink(label + ":", font, (right, y), "ra")))
            xy = (right - (lw[2] - lw[0]) - gap, y)
            imaging.draw_text_ltr(p.d, xy, name, nfont, fill, anchor="ra")
            p.boxes.append(tuple(p.ink(name, nfont, xy, "ra", True)))
            return
    log.warning("سطر مصدر الصورة لا يسع الشاشة فحُذف: %r", credit[:40])


_ARABIC_CHARS = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")


def channel_original_of(scene: dict, point: dict | None = None) -> str:
    """اسم القناة الأصلي: من المشهد، وإلا (سيناريو قديم) من حقل channel في نقطة المقطع."""
    return scene.get("channel_original") or (point or {}).get("channel") or ""


def channel_label(scene: dict) -> str:
    """القناة في الشريط السفلي: «{اللاتيني} {العربي}». اللاتيني هو channel_original بلا حروفه العربية؛ فإن لم يبق فيه حرف
    لاتيني، أو كان العربي يحويه أصلًا (قناة بلا name_ar)، يُستعمل channel_display وحده فلا يتكرر الاسم."""
    display = (scene.get("channel_display") or "").strip()
    latin = " ".join(_ARABIC_CHARS.sub(" ", scene.get("channel_original") or "").split())
    if not re.search(r"[A-Za-z]", latin):
        return display
    if not display or latin.casefold() in display.casefold():
        return display or latin
    return f"{latin} {display}"


def _channel_name_latin(scene: dict, cfg) -> str:
    """رسم القناة اللاتيني من channels[].name_latin (7/11، قرار صاحب المشروع: بجوار اسم القناة في الشريط رسمها الأجنبي بين قوسين
    دائمًا). السبب: قناة اسمها عربي («الجزيرة») أو بخط لا يحمله الخط («ערוץ 14»، «凤凰卫视»، «Дождь») لم يكن لها ما يُكتب بين
    القوسين؛ الحقل يُكتب في الإعداد لا يُشتق. تُعرف القناة بـname (= channel_original) أو name_ar/name (= channel_display)."""
    orig = (scene.get("channel_original") or "").strip()
    display = (scene.get("channel_display") or "").strip()
    for ch in cfg.get("channels") or []:
        if not isinstance(ch, dict) or not ch.get("name_latin"):
            continue
        names = {str(ch.get("name") or "").strip(), str(ch.get("name_ar") or "").strip()} - {""}
        if (orig and orig == str(ch.get("name") or "").strip()) or (display and display in names):
            return str(ch["name_latin"]).strip()
    return ""


def band_orientation(scene: dict, cfg) -> str:
    """توجّه القناة بين قوسين بعد اسمها في الشريط (قرار صاحب المشروع 7/11: «قناة المشهد Almashhad (يمينية محافظة)»). المصدر
    channels[].orientation نفسه الذي يعدّه ترتيب المواضيع (لا قائمة ثانية تتباعد عنه)، مصوغًا وصفًا للقناة بـband.orientation_labels
    («يمين» ← «يمينية»)؛ توجّه بلا صيغة أو قناة غير معروفة ← لا شيء، فلا يُكتب توجّه لم يقرّره صاحب المشروع."""
    b = cfg.path("reel.render.band") or {}
    if not b.get("show_orientation"):
        return ""
    labels = b.get("orientation_labels") or {}
    orig = (scene.get("channel_original") or "").strip()
    display = (scene.get("channel_display") or "").strip()
    for ch in cfg.get("channels") or []:
        if not isinstance(ch, dict):
            continue
        name = str(ch.get("name") or "").strip()
        names = {name, str(ch.get("name_ar") or "").strip()} - {""}
        if (orig and orig == name) or (display and display in names):
            return with_country(str(labels.get(str(ch.get("orientation") or "").strip()) or "").strip(), ch)
    return ""


def with_country(label: str, ch: dict) -> str:
    """البلد قبل التوجّه (قرار صاحب المشروع 12/11: «آر تي في آي (قريبة من السلطة)» لا يقول للمشاهد سلطة أي بلد): «روسية قريبة من
    السلطة». لا يُكرَّر إن كان التوجّه يذكره («أمريكية محافظة») أو كان اسم القناة يحمله («إيران إنترناشيونال»). دالة خالصة."""
    country = str(ch.get("country") or "").strip()
    if not label or not country or country in label:
        return label
    stem = re.sub(r"ية$", "", country)
    # الجذر يكفي: توجّه يسمّي الجهة ببلدها («مؤيدة للنظام الإيراني») لا يُسبق باسم البلد ثانيةً (ريل 1913)
    if stem and (stem in label or any(stem in str(ch.get(k) or "") for k in ("name", "name_ar"))):
        return label
    return f"{country} {label}"


def relay_view(scene: dict) -> dict:
    """المشهد كما يُعرض اسم قناته (قضية 1856): كلام قيل خارج برامج القناة (relay = external: مؤتمر صحفي، خطاب، جلسة) لا تُذكر
    قناته، ومقطع تعيد القناة بثه من قناة أخرى (other_channel) يُذكر مصدره الأصلي إن عُرف وإلا لا قناة. الحقول الداخلية لا تُمسّ:
    الكتلة والهوية والملاحظات تبقى على القناة التي نزّلنا منها."""
    if scene.get("hide_channel"):
        # مقطع سياق ليس حصريًا للقناة (13/11): مسؤول يتكلم للصحافة عامةً لا تُذكر قناة من صوّره
        return {**scene, "channel_display": "", "channel_original": ""}
    relay = scene.get("relay") or ""
    if relay not in ("external", "other_channel"):
        return scene
    source = " ".join(str(scene.get("relay_source") or "").split()) if relay == "other_channel" else ""
    return {**scene, "channel_display": source, "channel_original": source}


def band_channel_parts(scene: dict, cfg) -> tuple[str, str]:
    """(الاسم العربي للقناة بكلمة band.channel_prefix قبله، رسمها الأجنبي أو ""). الأجنبي من channel_original بلا حروفه العربية،
    ولا يُكرَّر إن كان الاسم العربي يحويه. قناة بلا اسم عربي ← الأجنبي وحده بلا أقواس."""
    display = (scene.get("channel_display") or "").strip()
    latin = _channel_name_latin(scene, cfg)
    if not latin:
        latin = " ".join(_ARABIC_CHARS.sub(" ", scene.get("channel_original") or "").split())
        if not re.search(r"[A-Za-z]", latin):
            latin = ""
    if display and latin and latin.casefold() in display.casefold():
        latin = ""
    if not display:
        return latin, ""
    prefix = str(cfg.path("reel.render.band.channel_prefix") or "")
    # «قناة قناة الجزيرة» تكرار: الاسم الذي يبدأ بالكلمة نفسها يبقى كما هو
    # و«قناة القناة 14» و«قناة تلفزيون دوشد» كذلك: اسم أوله كلمة من band.channel_prefix_skip لا يأخذ الكلمة
    skip = [str(w) for w in (cfg.path("reel.render.band.channel_prefix_skip") or [])] + [prefix.strip()]
    first = display.split()[0] if display.split() else ""
    if prefix and first not in skip:
        display = prefix + display
    return display, latin


def band_role(role: str) -> str:
    """الصفة بالعربية وحدها (قرار صاحب المشروع 7/11): يُحذف ما بين قوسين فيه حرف لاتيني وكل كلمة لاتينية، ثم الفواصل المعلّقة."""
    role = re.sub(r"\([^)]*[A-Za-z][^)]*\)", " ", role or "")
    words = [w for w in role.split() if not re.fullmatch(r"[A-Za-z\u00c0-\u024f.'’&/-]+", w)]
    return " ".join(words).strip(" ،,-–·")


def band_text_right(cfg) -> int:
    """حافة الكتابة اليمنى في شريط المتحدث (قرار صاحب المشروع 7/11): الشريط الذهبي حافته اليسرى عند أبعد نقطة يسارًا في دائرة
    زر الإعجاب على فيسبوك (band.like_button المقيسة من لقطة الهاتف)، والكتابة تبدأ قبله بفراغ text_gap فلا يغطيها الزر."""
    b = cfg.path("reel.render.band")
    like = b["like_button"]
    return int(like["x"]) - int(like["r"]) - int(b.get("text_gap", 12))


def _band_latin_text(latin: str, paren: bool) -> str:
    return f"({latin})" if paren else latin


def _band_pair(p, ar: str, lat: str, kind: str, sizes: tuple[int, int], mins: tuple[int, int], colors, right: int,
               orient: str = "", paren: bool = True):
    """سطر «عربي (أجنبي)» أو «عربي أجنبي (توجّه)» لسطر القناة: يُقاس بأكبر حجمين يجعلان السطر كله بين x0 وright، ويُصغَّر الحجمان معًا
    بخطوة 2 حتى أدنييهما؛ وإن لم يسع بأدنى حجم يُحذف التوجّه ثم الأجنبي (العربي هو ما يقرؤه المشاهد). التوجّه بحجم الأجنبي.
    يعيد (خط العربي، خط الأجنبي، الأجنبي، خط التوجّه، التوجّه) أو None."""
    fp, fw = p.face(ar, kind)
    tries = [(lat, orient)]
    if orient:
        tries.append((lat, ""))
    if lat:
        tries += ([("", orient)] if orient else []) + [("", "")]
    for latin, ori in tries:
        (sa, sl), (ma, ml) = sizes, mins
        a, l_ = sa, sl
        while a >= ma:
            fa = pick_font(ar, fp, a, fw)
            if fa is None:
                return None
            box = p.ink(ar, fa, (right, 0), "rs")
            width = box[2] - box[0]
            fl = fo = None
            if latin:
                lt = _band_latin_text(latin, paren)
                lp, lw = p.face(latin, "body")
                fl = pick_font(lt, lp, max(l_, ml), lw)
                if fl is not None:
                    lb = p.ink(lt, fl, (0, 0), "ls", ltr=True)
                    width += 16 + (lb[2] - lb[0])
            if ori:
                op, ow = p.face(ori, "body")
                fo = pick_font(f"({ori})", op, max(l_, ml), ow)
                if fo is not None:
                    ob = p.ink(f"({ori})", fo, (right, 0), "rs")
                    width += 16 + (ob[2] - ob[0])
            if right - width >= p.x0 and (not latin or fl is not None) and (not ori or fo is not None):
                return fa, fl, latin, fo, ori
            a, l_ = a - 2, l_ - 2
    return None


def foreign_name(scene: dict, cfg: Any = None) -> str:
    """الرسم الأجنبي لاسم المتحدث الذي يُكتب بجانب اسمه العربي، أو "" — القاعدة الوحيدة لكل من يرسمه (الشريط بشكليه وورقة هوك المواجهة).
    يُكتب فقط إن كان فيه حرف لاتيني وليس الاسم العربي نفسه: اسم فارسي أو أوردي بالحروف العربية («مهدی مهدوی‌آزاد») يعيد الاسم بالحروف
    نفسها فلا يضيف شيئًا (ريل 1929؛ الورقة كانت ترسم الحقل كما هو والشريط يحذفه)."""
    latin = " ".join(str(scene.get("speaker_name_latin") or "").split())
    name = " ".join(str(scene.get("speaker_name") or "").split())
    if not re.search(r"[A-Za-z]", latin) or latin.casefold() == name.casefold():
        return ""
    # ريل 68c94cc15e39: «فلاديمير بوتين Trump» — رسم لاسم آخر محفوظ في مسودة سابقة لا يُرسم (الحارس نفسه في التعرّف)
    if cfg is not None and reel_script.latin_consistent(latin, name, cfg) is False:
        return ""
    return latin


def band_bar_color(p, scene: dict) -> tuple:
    """لون الشريط الذهبي في شريط المتحدث: لون إطار نافذته إن مُرِّر (قضية 2020: صدى بإطار أخضر شريطه أخضر، والأم المعاكسة فضي)،
    وإلا لون العلامة. الرسم الأجنبي يبقى ذهبيًا: الطلب عن الشريط وحده."""
    c = scene.get("band_color")
    return imaging.hex_rgb(c) if c else p.gold


def _draw_band_inline(p, cfg, scene: dict, top: int, height: int, verified: bool) -> None:
    """شريط المتحدث بثلاثة أسطر (قرار صاحب المشروع 7/11): الاسم وبجانبه رسمه الأجنبي بين قوسين · الصفة بالعربية وحدها · «قناة …»
    وبجانبها رسمها الأجنبي؛ متمركزة رأسيًا، تنتهي يمينًا عند band_text_right، وقبلها الشريط الذهبي. غير الموثَّق: سطر القناة وحده."""
    b = cfg.path("reel.render.band")
    mins = b.get("min_sizes") or {}
    grey = (214, 222, 238)
    right = band_text_right(cfg)
    like_left = int(b["like_button"]["x"]) - int(b["like_button"]["r"])
    pad = int(b.get("bar_pad", 26))
    p.d.rectangle((like_left, top + pad, like_left + int(b["edge"]), top + height - pad), fill=band_bar_color(p, scene) + (255,))
    ch_ar, ch_lat = band_channel_parts(scene, cfg)
    ch_or = band_orientation(scene, cfg)
    # القوسان للتوجّه وحده (قرار صاحب المشروع 7/11): «قناة المشهد Almashhad (يمينية محافظة)» و«مراد يتكين Murat Yetkin»؛ اللون يفصل
    # الرسم الأجنبي عن العربي فلا حاجة لقوسين حوله، وband.latin_parens: true يعيد الأقواس كما كانت
    old_parens = bool(b.get("latin_parens", True))
    ch_paren = old_parens and not ch_or
    # رسم القناة الأجنبي بالذهبي دائمًا كرسم اسم المتحدث (قرار صاحب المشروع 7/11)، أصليًا كان أو نقلًا وضعناه (Al Jazeera)
    ch_lat_color = p.gold if b.get("channel_latin_gold") else grey
    rows = []
    if verified:
        name = scene["speaker_name"].strip()
        latin = foreign_name(scene, cfg)   # الأجنبي للاسم اللاتيني وحده: حين يكون الحقل الاسم العربي نفسه يتكرر الاسم
        rows.append((name, latin, "display", (56, 34), (int(mins.get("name", 40)), int(mins.get("latin", 26))),
                     (p.white, p.gold, p.gold), "", old_parens))
        role = band_role(scene.get("speaker_role") or "")
        if role:
            rows.append((role, "", "body", (40, 0), (int(mins.get("role", 26)), 0), (grey, grey, grey), "", True))
        if ch_ar:
            rows.append((ch_ar, ch_lat, "body", (40, 32), (int(mins.get("role", 26)), int(mins.get("latin", 26))),
                         (grey, ch_lat_color, grey), ch_or, ch_paren))
    elif ch_ar:
        rows.append((ch_ar, ch_lat, "display", (52, 34), (int(mins.get("guest", 30)), int(mins.get("latin", 26))),
                     (p.white, ch_lat_color, grey), ch_or, ch_paren))
    fitted = []
    for ar, lat, kind, sizes, mn, colors, ori, paren in rows:
        got = _band_pair(p, ar, lat, kind, sizes, mn, colors, right, ori, paren)
        if got is None:
            log.warning("سطر لا يسع شريط المتحدث فحُذف: %r", ar[:40])
            continue
        fa, fl, latin, fo, ori = got
        box = p.ink(ar, fa, (right, 0), "rs")
        fitted.append((ar, latin, fa, fl, colors, box, fo, ori, paren))
    if not fitted:
        return
    gap = int(b.get("line_gap", 12)) + 6
    total = sum(f[5][3] - f[5][1] for f in fitted) + gap * (len(fitted) - 1)
    y = top + (height - total) // 2
    for ar, latin, fa, fl, colors, box, fo, ori, paren in fitted:
        base = y - box[1]
        imaging.draw_text(p.d, (right, base), ar, fa, colors[0], anchor="rs")
        ab = p.ink(ar, fa, (right, base), "rs")
        p.boxes.append(tuple(ab))
        left = ab[0]
        if latin and fl is not None:
            lt = _band_latin_text(latin, paren)
            xy = (left - 16, base)
            imaging.draw_text_ltr(p.d, xy, lt, fl, colors[1], anchor="rs")
            lb = tuple(p.ink(lt, fl, xy, "rs", ltr=True))
            p.boxes.append(lb)
            left = lb[0]
        if ori and fo is not None:
            xy = (left - 16, base)
            imaging.draw_text(p.d, xy, f"({ori})", fo, colors[2], anchor="rs")
            p.boxes.append(tuple(p.ink(f"({ori})", fo, xy, "rs")))
        y += (box[3] - box[1]) + gap


def frame_clip_overlay(cfg, scene: dict, boxes=None) -> Image.Image:
    """الطبقتان مدموجتان في صورة شفافة واحدة (الشكل النهائي الثابت للشريط بعد انتهاء حركته)."""
    static, band = frame_clip_layers(cfg, scene, boxes)
    return Image.alpha_composite(static, band)


def band_top(cfg) -> int:
    """أعلى شريط المتحدث (S13، قرار صاحب المشروع): مع band.attach_to_frame يلاصق ضلعُه الأعلى الضلعَ السفلي للإطار الذهبي حول نافذة الكلام
    (أسفل panel.frame + سُمك الإطار إن فُعّل)، فلا يغطي الشريطُ أسفل النافذة؛ والترجمة فوقه تنزل معه بالقدر نفسه لأنها تُحسب منه. وإلا band.top."""
    rc = cfg.path("reel.render")
    band = rc["band"]
    if not band.get("attach_to_frame"):
        return int(band["top"])
    fc = rc["panel"]["frame"]
    bc = rc["panel"].get("border") or {}
    return int(fc["top"]) + int(fc["height"]) + (int(bc.get("width", 0)) if bc.get("enabled") else 0)


def frame_clip_layers(cfg, scene: dict, boxes=None, cover: bool | None = None,
                      quote: bool = True) -> tuple[Image.Image, Image.Image]:
    """طبقتان شفافتان بحجم الشاشة (Issue #1400): الثابتة (صندوق الترجمة والغطاء الكحلي المعتم من أسفل الشريط)
    وطبقة الشريط (المستطيل والحافة الذهبية والنصوص) التي تدخل متحركة من اليمين. الغطاء يخفي شريط القناة الأصلية
    المقصوص؛ شفافية 0.94 أبقته ظاهرًا باهتًا فهو معتم تمامًا."""
    st = _Pen(cfg, boxes, transparent=True)
    bd = _Pen(cfg, st.boxes, transparent=True)
    p = st
    draw_quote = quote
    band = cfg.path("reel.render.band")
    top, height, edge = band_top(cfg), int(band["height"]), int(band["edge"])
    # cover: true/false ثابتان كما كانا (شفافية الشريط من الإعداد)؛ auto: القرار للمقطع (cover) فالمعتم تمامًا مع الغطاء،
    # وبلا قرار مُمرَّر يُفترض الغطاء (الأحوط)
    mode = band.get("cover")
    if mode is True or mode is False:
        use_cover, opaque = mode, False
    else:
        use_cover = True if cover is None else bool(cover)
        opaque = use_cover
    navy_a = p.navy + (255 if opaque else round(255 * float(band["alpha"])),)
    if use_cover:
        # الصف top+height للشريط نفسه، فيبدأ الغطاء بعده
        st.d.rectangle((0, top + height + 1, st.w, st.h), fill=st.navy + (255,))
    bd.d.rectangle((0, top, bd.w, top + height), fill=navy_a)
    inline = band.get("style") == "inline"
    if not inline:
        bd.d.rectangle((bd.w - edge, top, bd.w, top + height), fill=band_bar_color(bd, scene) + (255,))
    quote = (scene.get("quote_arabic") or "").strip()
    if quote and draw_quote:
        # الشكل الثابت الكامل (بلا حالات): كل أسطر الاقتباس معًا كما كان قبل R5h، لمن لا يمرّر تيار الحالات
        font, lines, lh = imaging.fit_text(p.d, quote, *p.face(quote, "body")[:1], p.max_w, 3, 46, 30, p.face(quote, "body")[1])
        box_h = lh * len(lines) + 36
        by = top - 24 - box_h
        p.d.rectangle((p.x0 - 24, by, p.x1 + 24, by + box_h), fill=(8, 14, 28, 175))
        y = by + 18
        for ln in lines:
            w, h = imaging.measure(p.d, ln, font)
            imaging.draw_text(p.d, (p.cx, y), ln, font, p.white, anchor="ma")
            p.boxes.append((p.cx - w / 2, y, p.cx + w / 2, y + int(lh * 0.8)))
            y += lh
    p = bd
    scene = relay_view(scene)
    verified = scene.get("speaker_verified") and scene.get("speaker_name")
    if inline:
        _draw_band_inline(p, cfg, scene, top, height, bool(verified))
        return st.img, bd.img
    channel = channel_label(scene)
    y = top + 30
    if verified:
        # كل سطر يُصغَّر بخطوة 2 حتى يقع حبره بين x0 وx1 وفوق الحد السفلي؛ حدود التصغير من الإعداد
        mins = band.get("min_sizes") or {}
        gap, limit = int(band.get("line_gap", 12)), top + height - 16
        bottom = p.ink_line(scene["speaker_name"], *p.face(scene["speaker_name"], "display"), 56, p.white, prev_bottom=None, gap=gap, limit=limit,
                            min_size=int(mins.get("name", 40)), y_top=y)
        bottom = y if bottom is None else bottom
        # السطر الذهبي للاسم اللاتيني فقط: حين وضع السيناريو الاسم العربي نفسه هنا تكرّر الاسم في سطرين
        latin = foreign_name(scene, cfg)
        has_latin = bool(latin)
        if has_latin:
            # Kalam-Bold للاتيني الخالص (يغطي ş ğ İ)
            nb = p.ink_line(latin, *p.face(latin, "body"), 34, p.gold, prev_bottom=bottom, gap=gap,
                            limit=limit, min_size=int(mins.get("latin", 26)), ltr=True)
            bottom = bottom if nb is None else nb
        # الصفة · القناة حتى min_sizes.role؛ إن لم يسع حُذفت الصفة وبقيت القناة من 40، وإن لم تسع القناة اللاتينية
        # والعربية معًا بقي channel_display وحده
        role = scene.get("speaker_role", "")
        display = (scene.get("channel_display") or "").strip()
        role_min = int(mins.get("role", 26))
        grey = (214, 222, 238)
        # بلا سطر لاتيني والصفة والقناة لا تسعان معًا عند الحد الأدنى: الصفة في سطر والقناة تحته (Issue #1423) بدل حذف الصفة
        if role and channel and not has_latin:
            if p.ink_line(" · ".join((role, channel)), *p.face(" · ".join((role, channel)), "body"), 40, grey, prev_bottom=bottom, gap=gap,
                          limit=limit, min_size=role_min, warn=False) is not None:
                return st.img, bd.img
            rb = p.ink_line(role, *p.face(role, "body"), 40, grey, prev_bottom=bottom, gap=gap, limit=limit,
                            min_size=role_min, warn=False)
            if rb is not None:
                # لا يسع اسم القناة الكامل تحت الصفة: الاسم العربي وحده، وإلا تبقى الصفة (الرسم لا يُتراجع عنه)
                for txt in (channel, display):
                    if txt and p.ink_line(txt, *p.face(txt, "body"), 40, grey, prev_bottom=rb, gap=gap, limit=limit,
                                          min_size=role_min, warn=txt == display) is not None:
                        break
                return st.img, bd.img
        tries = [" · ".join(x for x in (role, channel) if x)]
        if role and channel:
            tries.append(channel)
        if display and display != channel:
            tries.append(display)
        for i, txt in enumerate(tries):
            if txt and p.ink_line(txt, *p.face(txt, "body"), 40, grey, prev_bottom=bottom, gap=gap, limit=limit,
                                  min_size=role_min, warn=i == len(tries) - 1) is not None:
                break
    else:
        # غير الموثَّق مذيعًا كان أو ضيفًا: القناة بصيغتها وحدها، فـ«ضيف على» ادّعاء لا نعرفه (Issue #1450)
        label = channel or (scene.get("channel_display") or "").strip()
        p.ink_line(label, *p.face(label, "display"), 52, p.white, prev_bottom=None, gap=0, limit=top + height - 16,
                   min_size=int(band.get("min_sizes", {}).get("guest", 30)), y_top=top + 80)
    return st.img, bd.img


def layout_boxes(cfg) -> list[tuple]:
    """صناديق كل النصوص في كل أنواع الإطارات بنصوص طويلة تمثيلية، لفحص المنطقة الآمنة في الاختبار."""
    boxes: list = []
    long_text = " ".join(["كلمة"] * 40)
    # frame_title باقية في الكود ولا يستدعيها التركيب منذ الهوك (R5c1)، فلا تُفحص منطقتها الآمنة (S10)
    frame_narration(cfg, long_text, boxes)
    frame_question(cfg, long_text, boxes)
    frame_outro(cfg, "الجزيرة، العربية، CNN Türk", boxes)
    base = {"quote_arabic": long_text, "channel_display": "قناة طويلة الاسم جدًا للتجربة"}
    frame_clip_overlay(cfg, base, boxes)
    frame_clip_overlay(cfg, {**base, "speaker_verified": True, "speaker_name": "الاسم العربي الكامل للمتحدث",
                             "speaker_name_latin": "Full Latin Name", "speaker_role": "محلل سياسي"}, boxes)
    # صفة طويلة وقناة لاتينية طويلة: أسوأ حالة لعرض الشريط
    frame_clip_overlay(cfg, {"speaker_verified": True, "speaker_name": "الاسم العربي الكامل للمتحدث",
                             "speaker_name_latin": "Full Latin Name", "speaker_role": " ".join(["محلل"] * 20),
                             "channel_original": "A Very Long Latin Channel Name International Edition",
                             "channel_display": "قناة طويلة الاسم جدًا للتجربة"}, boxes)
    return boxes


# ───────────────────────────── التركيب ─────────────────────────────


def _enc(rcfg: dict) -> list[str]:
    return ["-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")), "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", str(rcfg.get("audio_rate", 48000)), "-ac", "2"]


def _base(*args) -> list[str]:
    return ["ffmpeg", "-y", "-loglevel", "error", *args]


def _loudnorm(cfg) -> str:
    """مرشح توحيد الصوت أحادي المرور؛ الهدف والذروة من الإعداد. LRA ثابت 11 (القيمة الافتراضية للمرشح نفسه)."""
    lc = cfg.path("reel.render.loudness")
    return f"loudnorm=I={lc['target_lufs']}:TP={lc['true_peak']}:LRA=11"


def _fmt(x: float) -> str:
    return f"{x:.3f}"


def pick_music(draft: dict, cfg) -> str | None:
    """اسم مقطوعة الريل (Issue #1413): تناوب بالاسم بعد مقطوعة آخر ريل مُركَّب (أحدث rendered_at بين مسودات الريل التي تحمل
    reel_music)، وأول ريل يأخذ الأولى. إعادة تركيب ريل يبقي مقطوعته المحفوظة ما دامت موجودة كي لا يتبدّل صوته بلا سبب.
    لا مجلد أو لا mp3 أو music.enabled=false ← None (ريل بلا موسيقى كما كان)، وسطر log.info واحد عند غياب الملفات."""
    import json
    mcfg = cfg.path("reel.music") or {}
    if not mcfg.get("enabled"):
        return None
    files = sorted(p.name for p in Path(MUSIC_DIR).glob("*.mp3")) if Path(MUSIC_DIR).is_dir() else []
    if not files:
        log.info("لا مقطوعات موسيقى في %s — ريل بلا موسيقى", MUSIC_DIR)
        return None
    kept = draft.get("reel_music")
    if kept in files:
        return kept
    last, last_at = None, ""
    for p in store.DRAFTS_DIR.glob("*/*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if d.get("format") == "reel" and d.get("reel_music") and (d.get("rendered_at") or "") >= last_at \
                and d.get("id") != draft.get("id"):
            last, last_at = d["reel_music"], d.get("rendered_at") or ""
    # آخر مقطوعة لم تعد موجودة ← الأولى؛ وإلا التالية بدورة مغلقة
    return files[(files.index(last) + 1) % len(files)] if last in files else files[0]


def _music_mix(cfg, music: Path, seconds: float, bed_lufs=None, *, envelope: str = "") -> tuple[list[str], str]:
    """(مدخل المقطوعة، مرشحات الصوت في filter_complex). المرشحات مطابقة للمزج الذي سمعه صاحب المشروع: الموسيقى
    loudnorm إلى bed_lufs بظهور/اختفاء تدريجيين، ومفتاح الضغط الجانبي هو نسخة من الصوت فتنخفض تحت أي كلام، ثم المزج
    فـloudnorm النهائي كما كان. -stream_loop -1 يكرّر المقطوعة إن كان الريل أطول منها، وamix duration=first يقصّ الصوت
    بطول الفيديو (الصوت الأصلي هو الأول)."""
    m = cfg.path("reel.music")
    bed_lufs = m["bed_lufs"] if bed_lufs is None else bed_lufs
    dk = m["duck"]
    fade_out = float(m["fade_out"])
    start = max(seconds - fade_out, 0.0)
    rate = cfg.path("reel.render.audio_rate", 48000)
    audio = (f"[2:a]aresample={rate},aformat=channel_layouts=stereo,loudnorm=I={bed_lufs}:TP=-3:LRA=11,"
             f"afade=t=in:d={m['fade_in']},afade=t=out:st={_fmt(start)}:d={m['fade_out']}{envelope}[music];"
             f"[0:a]asplit=2[voice][key];"
             f"[music][key]sidechaincompress=threshold={dk['threshold']}:ratio={dk['ratio']}:attack={dk['attack']}:"
             f"release={dk['release']}:makeup=1[bed];"
             f"[voice][bed]amix=inputs=2:normalize=0:duration=first,{_loudnorm(cfg)}[a]")
    return ["-stream_loop", "-1", "-i", str(music)], audio


def _save(img: Image.Image, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # الإطارات ملفات مؤقتة تُحذف بعد التركيب فضغطها الأعلى هدر وقت؛ البكسلات نفسها بلا تغيير
    img.save(path, compress_level=1)
    return path



# ───────────────────── ترجمة المتحدث سطرًا فسطرًا كلمةً كلمة (Issue #1592، R5h) ─────────────────────

def quote_layout(cfg, text: str) -> list[dict]:
    """أسطر الترجمة: تقسيم بالعرض الآمن بالحجم الأول من sizes.quote؛ كلمة وحدها أطول من العرض تُصغَّر بخطوة 2 حتى الأدنى
    وتبقى في سطر منفرد. كل سطر {words، size، width}."""
    p = _Pen(cfg, [], transparent=True)
    big, small = (int(v) for v in cfg.path("reel.render.sizes.quote"))
    path, weight = p.face(text, "body")
    limit = min(p.max_w, int(cfg.path("reel.render.panel.frame.width", p.max_w)) - 48) - 4  # هامش لفرق الحبر عن التقدّم فلا يتجاوز الحبر max_w

    def width(s: str, size: int) -> int:
        return imaging.measure(p.d, s, imaging.load_font(path, size, weight))[0]

    lines: list[dict] = []
    cur: list[str] = []
    marks = clause_marks(cfg)
    words = text.split()
    for wi, word in enumerate(words):
        if width(word, big) > limit:
            if cur:
                lines.append({"words": cur, "size": big})
                cur = []
            size = big
            while size > small and width(word, size) > limit:
                size -= 2
            lines.append({"words": [word], "size": size})
            continue
        if cur and width(" ".join(cur + [word]), big) > limit:
            lines.append({"words": cur, "size": big})
            cur = []
        cur.append(word)
        # قرار صاحب المشروع 7/11: الجملة تنتهي بسطرها، فالتالية تبدأ سطرًا جديدًا (السطر يظهر وحده فيُقرأ جملةً جملة)
        if marks and word[-1] in marks and wi + 1 < len(words):
            lines.append({"words": cur, "size": big})
            cur = []
    if cur:
        lines.append({"words": cur, "size": big})
    # Keep sentence boundaries and word timings, but repair an isolated last word.
    for prev, line in zip(lines, lines[1:]):
        if len(line["words"]) == 1 and len(prev["words"]) >= 3 and prev["words"][-1][-1] not in (marks or ""):
            pair = [prev["words"][-1], *line["words"]]
            if width(" ".join(pair), line["size"]) <= limit:
                prev["words"].pop()
                line["words"] = pair
    for ln in lines:
        ln["width"] = width(" ".join(ln["words"]), ln["size"])
    return lines


def quote_states(layout: list[dict], mode: str = "word") -> list[tuple[int, int]]:
    """تتابع الحالات: (فهرس السطر، عدد كلماته الظاهرة). word: السطر يكتمل كلمةً كلمة ثم يحلّ محلّه التالي بكلمته الأولى.
    line (Q4، Issue #1654، لكلام غير عربي): حالة واحدة لكل سطر يظهر كاملًا مرة واحدة."""
    if mode == "line":
        return [(i, len(ln["words"])) for i, ln in enumerate(layout)]
    return [(i, k) for i, ln in enumerate(layout) for k in range(1, len(ln["words"]) + 1)]


def frame_quote_state(cfg, layout: list[dict], line: int, shown: int) -> Image.Image:
    """طبقة شفافة بحجم الشاشة: الصندوق الداكن بارتفاع سطر واحد فوق الشريط في موضعه القديم، وأول `shown` كلمة من السطر في
    مواضعها النهائية (محاذاة يمينية على حافة السطر الكامل، فلا يتحرك السطر وتمتلئ الكلمات من اليمين)."""
    p = _Pen(cfg, [], transparent=True)
    ln = layout[line]
    size = ln["size"]
    top = band_top(cfg)
    lh = int(int(cfg.path("reel.render.sizes.quote")[0]) * float(cfg.path("reel.render.fonts.line_factor", 1.62)))
    box_h = lh + 36
    panel = cfg.path("reel.render.panel.frame") or {}
    by = min(top, panel.get("top", 0) + panel.get("height", top)) - 24 - box_h
    half = min(p.cx - p.x0 + 24, panel.get("width", p.w) // 2 - 8)
    p.d.rectangle((p.cx - half, by, p.cx + half, by + box_h), fill=(8, 14, 28, 175))
    text = " ".join(ln["words"])
    path, weight = p.face(text, "body")
    font = imaging.load_font(path, size, weight)
    right = p.cx + ln["width"] // 2
    imaging.draw_text(p.d, (right, by + 18 + (lh - int(size * float(cfg.path("reel.render.fonts.line_factor", 1.62)))) // 2),
                      " ".join(ln["words"][:shown]), font, p.white, anchor="ra")
    return p.img


def quote_frames(cfg, text: str, times: list[float], clip_seconds: float, tmp: Path, tag: str,
                 mode: str = "word") -> list[tuple[Path, float]]:
    """ملفات تيار الحالات [(png، مدة)]: أولها شفاف إلى أول كلمة، ثم حالة لكل كلمة حتى زمن التي بعدها، والأخيرة إلى نهاية المقطع
    (وزيادة ثانية احتياطًا كي لا ينتهي التيار قبل المقطع)."""
    layout = quote_layout(cfg, text)
    states = quote_states(layout, mode)
    if mode == "line":
        # السطر يظهر كاملًا عند زمن أول كلمة فيه ويبقى حتى أول كلمة من التالي (التوقيت نفسه quote_word_times)
        firsts = [sum(len(l["words"]) for l in layout[:i]) for i in range(len(layout))]
        times = [times[min(f, len(times) - 1)] for f in firsts]
    p = _Pen(cfg, [], transparent=True)
    frames = [(_save(p.img, tmp / f"{tag}_empty.png"), max(times[0], 0.04))]
    # لا تومض أداة ربط منفردة في مطلع السطر. أبقِ السطر السابق حتى يصل الاسم أو الفعل التالي.
    for j, (ln, shown) in enumerate(states):
        words = layout[ln]["words"]
        if mode == "word" and shown == 1 and len(words) > 1 and tts.strip_tashkeel(words[0]) in (
                "من", "في", "عن", "مع", "ومع", "على", "إلى", "و", "أو", "ثم", "أن", "إن"):
            path, duration = frames[-1]
            frames[-1] = (path, duration + times[j + 1] - times[j])
            continue
        end = times[j + 1] if j + 1 < len(times) else clip_seconds + 1.0
        frames.append((_save(frame_quote_state(cfg, layout, ln, shown), tmp / f"{tag}_{j:03d}.png"), max(end - times[j], 0.04)))
    return frames


# ───────────────────── العنوان ينزل كلمة كلمة مع صوت الراوي (Issue #1600، P1a) ─────────────────────

def narration_word_times(parts: list[tuple[str, float]], start: float, cfg) -> list[float]:
    """زمن ظهور كل كلمة من الجمل المنطوقة. parts ما تعيده _speech: [(نص الجملة، مدتها مع صمتها)]. مدة نطق الجملة = مدتها −
    reel.tts.sentence_silence، والكلمة k تظهر عند بداية جملتها + (حروف ما قبلها بلا مسافات ÷ حروف الجملة) × مدة النطق؛ والجملة
    التالية تبدأ بعد مدة السابقة كاملة بصمتها. التناسب بالحروف لأن زمن نطق الكلمة يتبع طولها تقريبًا، فلا حاجة لتوقيت كلمات من TTS."""
    silence = float(cfg.path("reel.tts.sentence_silence", 0.35))
    out: list[float] = []
    cursor = float(start)
    for text, dur in parts:
        words = str(text).split()
        speak = max(float(dur) - silence, 0.0)
        total = sum(len(w) for w in words) or 1
        before = 0
        for w in words:
            out.append(cursor + before / total * speak)
            before += len(w)
        cursor += float(dur)
    return out


def word_layout(cfg, text: str, top: int, size_key: str = "hook") -> dict:
    """تخطيط عنوان الهوك كلمةً كلمة: الحجم الذي يسع (sizes.hook، حتى 4 أسطر) ثم موضع كل كلمة النهائي داخل سطرها المتمركز
    (الأولى عند اليمين). كل كلمة {line، text، xy، box} وbox حبرها الفعلي كما يظهر في الحالة الأخيرة (الألفا > 40، كما يقيس الفحص).
    يعيد {words، font، lh، lines، tiles} وtiles بلاطة RGBA بهامش لكل كلمة مع موضع لصقها."""
    import numpy as np
    p = _Pen(cfg, [], transparent=True)
    text = tts.strip_tashkeel(text)
    fpath, fw = p.face(text, "display")
    start, minimum = size_pair(cfg, size_key)
    lf = float(cfg.path("reel.render.fonts.line_factor"))
    font, lines, lh = _fit(p.d, text, fpath, p.max_w, 4, start, minimum, fw, lf, cfg)
    # S10: العنوان الطويل (4 أسطر) كان ينزل تحت زر الإعجاب على فيسبوك؛ يُصغَّر حتى ينتهي فوق الحد السفلي الآمن، ولا يُصغَّر دون minimum
    while start > minimum and top + lh * len(lines) > p._safe()[1]:
        start -= 2
        font, lines, lh = _fit(p.d, text, fpath, p.max_w, 4, start, minimum, fw, lf, cfg)
    kw = imaging._kwargs()

    def adv(s: str) -> float:
        return p.d.textlength(imaging._prepare(s), font=font, **kw)
    words: list[dict] = []
    tiles: list[tuple[Image.Image, tuple[int, int]]] = []
    for j, ln in enumerate(lines):
        right = p.cx + adv(ln) / 2
        toks = ln.split()
        for k, tok in enumerate(toks):
            x = right - (adv(" ".join(toks[:k]) + " ") if k else 0)
            xy = (int(round(x)), int(top + j * lh))
            wp = _Pen(cfg, [], transparent=True)
            imaging.draw_text(wp.d, xy, tok, font, wp.white, anchor="ra")
            ys, xs = np.nonzero(np.asarray(wp.img)[..., 3] > 40)
            if len(xs):
                box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
            else:
                box = (xy[0], xy[1], xy[0] + 1, xy[1] + 1)
            pad = 6
            crop = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, wp.w), min(box[3] + pad, wp.h))
            words.append({"line": j, "text": tok, "xy": xy, "box": box})
            tiles.append((wp.img.crop(crop), (crop[0], crop[1])))
    return {"words": words, "font": font, "lh": lh, "lines": lines, "tiles": tiles}


def word_drop_frames(cfg, text: str, times: list[float], seconds: float, top: int, tmp: Path, tag: str,
                     size_key: str = "hook", label: Image.Image | None = None,
                     label_at: float | None = None) -> list[tuple[Path, float]]:
    """تيار حالات PNG [(ملف، مدة)] لعنوان تنزل كلماته: الكلمة k تبدأ عند times[k] فتنزل من words.drop_px بكسل فوق موضعها النهائي
    مع شفافية 0←1 خلال words.drop ثانية بتسارع ease-out، وبقية الكلمات ثابتة في مواضعها؛ السطر لا يتحرك. لكل إطار زمنه
    البدئي (لا نهايته) فلا تظهر كلمة قبل زمنها. الإطارات المتطابقة تُدمج في مدة واحدة. مشتركة مع السؤال الأخير في P1a-2."""
    return _drop_frames(cfg, word_layout(cfg, text, top, size_key)["tiles"], times, seconds, tmp, tag,
                        label=label, label_at=label_at)


def _drop_frames(cfg, tiles: list, times: list[float], seconds: float, tmp: Path, tag: str,
                 label: Image.Image | None = None, label_at: float | None = None,
                 base: Image.Image | None = None) -> list[tuple[Path, float]]:
    """نواة نزول الكلمات المشتركة: بلاطات كلمات جاهزة (من word_layout أو narration_word_layout) وأزمنتها ← تيار الحالات.
    base خلفية كل إطار (شفافة افتراضيًا؛ الكحلي لراوٍ بلا صورة خلفية)."""
    rcfg, wc = cfg.path("reel.render"), cfg.path("reel.render.words")
    fps = float(rcfg["fps"])
    drop, drop_px = float(wc["drop"]), float(wc["drop_px"])
    n_total = max(int(math.ceil(seconds * fps - 1e-9)), 1)
    if base is None:
        base = Image.new("RGBA", (int(rcfg["width"]), int(rcfg["height"])), (0, 0, 0, 0))
    frames: list[tuple[Path, float]] = []
    prev_key = None
    for f in range(n_total):
        t = f / fps
        eases = tuple(round(_ease_out(min(max((t - tm) / drop, 0.0), 1.0)), 3) if t >= tm else -1.0
                      for tm in times[:len(tiles)])
        # «برأيك..» تظهر مع أول كلمة (P1a-2)، أو عند label_at إن حُدِّد: منطوقة قبل السؤال بوقفة (Q5)
        lab = label is not None and ((t >= label_at) if label_at is not None else any(e >= 0 for e in eases))
        key = (lab, *eases)
        if key == prev_key:
            frames[-1] = (frames[-1][0], frames[-1][1] + 1 / fps)
            continue
        img = base.copy()
        if lab:
            img.alpha_composite(label)
        for (tile, (cx, cy)), e in zip(tiles, eases):
            if e < 0:
                continue
            if e < 1:
                tile = tile.copy()
                tile.putalpha(tile.getchannel("A").point(lambda v, e=e: int(v * e)))
            img.alpha_composite(tile, (cx, max(cy - int(round(drop_px * (1 - e))), 0)))
        frames.append((_save(img, tmp / f"{tag}_w{len(frames):03d}.png"), 1 / fps))
        prev_key = key
    frames[-1] = (frames[-1][0], frames[-1][1] + max(seconds - n_total / fps, 0.0))
    return frames


def closing_label_size(cfg, question: str) -> int:
    """حجم خط «برأيك..»: حجم خط السؤال تحتها كما يحسبه word_layout (sizes.question) لسطره الأول، فلا تصغر عنه (Q5)."""
    return int(word_layout(cfg, question, 0, "question")["font"].size)


def closing_label_layer(cfg, question: str) -> tuple[Image.Image, int]:
    """طبقة «برأيك..» الذهبية (reel.texts.closing_label) بخط display وبحجم السؤال نفسه متمركزة، أعلى حبرها عند closing.text_top.
    يعيد (الطبقة الشفافة، y الذي يبدأ منه السؤال = أسفل حبرها + closing.label_gap)."""
    cl = cfg.path("reel.render.closing")
    p = _Pen(cfg, [], transparent=True)
    text = cfg.path("reel.texts.closing_label")
    font = p.fnt(text, "display", closing_label_size(cfg, question))
    top0 = p.ink(text, font, (p.cx, 0), "ma")[1]
    y = int(cl["text_top"]) - top0
    imaging.draw_text(p.d, (p.cx, y), text, font, p.gold, anchor="ma")
    return p.img, int(p.ink(text, font, (p.cx, y), "ma")[3]) + int(cl["label_gap"])


def closing_text_frames(cfg, question: str, times: list[float], seconds: float, tmp: Path, tag: str,
                        label_at: float | None = None) -> list[tuple[Path, float]]:
    """تيار حالات نص الختام: «برأيك..» بالذهبي فوق السؤال الذي تنزل كلماته بأزمنة times (word_drop_frames بحجم sizes.question).
    لا دائرة ذهبية ولا «؟» منفصلة ولا «شاركونا» (Issue #1602). label_at زمن ظهور «برأيك..» (مع نطقها، Q5) وإلا مع أول كلمة."""
    label, top = closing_label_layer(cfg, question)
    return word_drop_frames(cfg, question, times, seconds, top, tmp, tag, size_key="question", label=label, label_at=label_at)


def _drop(dropped: list, scene: dict, reason: str, exact: dict | None = None) -> None:
    entry = {"point_id": scene.get("point_id", ""), "kind": scene.get("kind", ""), "reason": reason}
    if scene.get("channel_display"):
        entry["channel"] = scene["channel_display"]
    if scene.get("video_url"):
        entry["source"] = reel_script.video_link(scene)
    if exact:
        # قضية 1881: تركيب فاشل لا يحفظ render_crops، فبلا هذه الأرقام لا يُعرف لماذا فشل الضبط (توقيت خاطئ أم نص لا يطابق المسموع)
        entry["exact"] = exact
    dropped.append(entry)


def _known_seconds(point: dict, scene: dict) -> float | None:
    """مدة المقطع كما حدّدها مصدره (حدّا المقطع V3: أسطر النص ثم فحص الصوت)، أو None لنقطة بطابع وحده. دالة خالصة."""
    for src in (scene, point):
        a, b = src.get("start"), src.get("end")
        if a is None or b is None:
            continue
        try:
            secs = float(b) - float(a)
        except (TypeError, ValueError):
            continue
        if secs > 0:
            return secs
    return None


def verified_window(point: dict, cfg) -> tuple[float, float] | None:
    """موضع المقطع كما سُمع قبل الاختيار (دالة خالصة): نقطة لها كلمات صوت محفوظة (audio_words) وحالة ok/open وحدّان ← (start، end)
    بثواني الفيديو، وإلا None. ريل b8c4eb7a6ce5: الاقتباس يتكرر في الحلقة (القناة تعيد بثه تحت شريط مراسلها) فبحث النص يجد غير موضعه،
    والموضع المسموع لا يحتمل ذلك."""
    if not cfg.path("reel.render.exact.verified_window", False) or not point:
        return None
    if not point.get("audio_words") or point.get("audio_status") not in ("ok", "open"):
        return None
    try:
        a, b = float(point["start"]), float(point["end"])
    except (KeyError, TypeError, ValueError):
        return None
    return (a, b) if b > a else None


def _approx_window(point: dict, scene: dict) -> tuple[int, int] | None:
    """نافذة احتياطية من المشهد المحفوظ عند تعذّر نص الفيديو: تتطلب timestamp في النقطة (حُسم من النص عند الاستخراج)
    وstart/end في المشهد؛ غير ذلك None فيُسقط المقطع كما كان."""
    if point.get("timestamp") is None or scene.get("start") is None or scene.get("end") is None:
        return None
    start, end = int(math.floor(float(scene["start"]))), int(math.ceil(float(scene["end"])))
    return (start, end) if end > start else None


class ClipDownloadFailed(RuntimeError):
    """مقطع لم يُنزَّل بعد كل الإعادات: الريل لا يُركَّب ناقصًا بل يُعاد في تشغيلة لاحقة (Issue #1404)."""

    def __init__(self, channel: str, reason: str, proxy: bool = False):
        super().__init__(reason)
        self.channel, self.reason, self.proxy = channel, reason, proxy
        self.missing = []
        self.confirmation = False


def _deadline_reached() -> bool:
    """هل بلغ تنزيل التشغيلة موعده (reel_clips.DEADLINE)؟ بلا موعد (محليًا وفي الاختبارات) ← False."""
    left = reel_clips.deadline_left()
    return left is not None and left <= 0


def proxy_exhausted(text: str, cfg) -> bool:
    """هل نص العطل نفاد رصيد البروكسي؟ دالة خالصة. يُفحص النص كاملًا قبل قصّه لأن «402» يقع بعد 120 حرفًا من رسالة yt-dlp
    (حادثة #1782: سُجّل السبب مقطوعًا عند «OSError('Tunn» فلم يُعرف أنه الرصيد)."""
    w = cfg.path("reel.render.proxy_wait") or {}
    if not w.get("enabled", True):
        return False
    return any(p and p in (text or "") for p in w.get("patterns") or [])


NO_STREAMS_REASON = "المقطع بلا صورة أو بلا صوت"


def _clip_files(out: Path) -> list[Path]:
    found = [out] if out.exists() else []
    return found + [p for p in sorted(out.parent.glob(f"{out.stem}.*")) if p != out]


def _download_with_retries(deps: Deps, rcfg, vid: str, wstart: int, wend: int, out: Path) -> Path | None:
    """السلّم كاملًا ثم إعادته download_retries مرة بانتظار retry_wait_seconds قبل كل إعادة: العطل عابر عادة
    (المقطع نفسه نزل في تركيبين سابقين)، فإسقاطه يترك راويًا بلا مقطع. يعيد الملف المقبول (فيه صورة وصوت معًا)؛
    فشل جزء الصورة يترك جزء الصوت وحده وكان يُحسب نجاحًا (Issue #1406)، فيُعدّ الآن فشل محاولة. لا ملف إطلاقًا ← None
    (إسقاط كما كان)."""
    retries = int(rcfg.get("download_retries", 2))
    key = _cache_key(vid, wstart, wend, int(rcfg["clip_height"]))
    cached = _cache_get(deps, key, out)
    if cached is not None:
        return cached
    for attempt in range(retries + 1):
        for p in _clip_files(out):      # بقايا محاولة سابقة تُحذف كي لا يلتقطها الاحتياط
            p.unlink(missing_ok=True)
        try:
            deps.download_clip(vid, wstart, wend, int(rcfg["clip_height"]), out)
            files = _clip_files(out)
            if not files:
                return None
            for f in files:
                try:
                    if {"video", "audio"} <= set(deps.streams(f)):
                        _cache_put(key, f, float((rcfg.get("clip_cache") or {}).get("max_mb", 0) or 0))
                        return f
                except Exception:  # noqa: BLE001 -- ملف لا يُقرأ ليس مقبولًا
                    continue
            raise RuntimeError(NO_STREAMS_REASON)
        except Exception as exc:  # noqa: BLE001
            # طلب التحقق لن يتغير بتكرار سلّم الجودات فورًا. اترك المحاولة للتشغيلة التالية.
            if reel_clips.requires_confirmation(str(exc)):
                raise
            left = reel_clips.deadline_left()
            # لا إعادة بعد موعد نهاية التنزيل: الإعادة تنتظر retry_wait_seconds ثم تفشل فورًا وتأكل وقت التجميع
            if attempt >= retries or (left is not None and left <= 0):
                raise
            deps.sleep(float(rcfg.get("retry_wait_seconds", 20)))
    return None


def _norm_words(text: str) -> list[str]:
    from . import youtube_extract
    return youtube_extract._normalize_for_anchor(str(text or "")).split()


def gate_window(g0: float, g1: float, silences: list, cfg, snap: float | None = None) -> dict:
    """نافذة الصوت المسموع داخل المقطع (Issue #1660، Q6): g0 بداية الكلام وg1 نهايته من النص، يُنقل g0 إلى نهاية آخر صمت حقيقي يقع
    في [g0 − snap، g0 + snap] وg1 إلى بداية أول صمت في [g1 − snap، g1 + snap]؛ بلا صمت في المدى يبقى التقدير. دالة خالصة."""
    snap = float(cfg.path("reel.render.gate.snap", 0.6)) if snap is None else float(snap)   # Q13: exact.snap أصغر فلا يقفز إلى كلمة مجاورة
    # ريل 1913: لا يُقبل إلا صمت يشمل التقدير نفسه (b ≤ g ≤ e). وقفة داخل الجملة ينتهي صمتها قبل g1 كانت تُقرأ «هنا انتهى
    # الكلام» فيُكتم ما بعدها من الجملة نفسها («والأمر…» ثم صمت ثم «يعود إلى الرئيس الصيني» مكتومة)
    c0 = [e for b, e in silences or [] if g0 - snap <= e <= g0 + snap and b <= g0]
    c1 = [b for b, e in silences or [] if g1 - snap <= b <= g1 + snap and e >= g1]
    start, end = (max(c0) if c0 else g0), (min(c1) if c1 else g1)
    if end - start < 0.5:       # صمت يلتهم الكلام كله: التقدير أوثق
        start, end, c0, c1 = g0, g1, [], []
    return {"start": round(start, 2), "end": round(end, 2), "source": "silence" if (c0 or c1) else "transcript"}


def speech_edges(words: list, heard: list, env: list | None, cfg) -> dict | None:
    """حدّا كلام المقطع بدقة جزء الثانية (دالة خالصة، القضية 2116). words كلمات الاقتباس المطابَقة وheard كل الكلمات المسموعة
    [(بداية، نهاية، كلمة)] بثواني الملف، وenv غلاف الصوت [قوة لكل exact.edges.hop ثانية] أو None. المفرِّغ يجعل بداية الكلمة نهاية
    سابقتها حين لا يسمع بينهما فاصلًا، فتبدأ «אני» عند آخر «את» المذيع. الحدّ = أهدأ لحظة بين منتصف الكلمة المجاورة وجزء من الكلمة
    الأولى (أو الأخيرة)، إن كانت هادئة فعلًا (≤ quiet_ratio × وسيط قوة الكلام)؛ وإلا لا يتجاوز الحدّ الكلمة المجاورة. يعيد
    {start, end, start_from, end_from} (valley | neighbor | pad) أو None إن كان مطفأ."""
    ec = cfg.path("reel.render.exact.edges") or {}
    if not ec.get("enabled") or not words:
        return None
    pad = float(cfg.path("reel.render.exact.pad", 0.12))
    hop, share, cap = float(ec.get("hop", 0.01)), float(ec.get("first_share", 0.6)), float(ec.get("max_shift", 0.5))
    t0, t1 = float(words[0][0]), float(words[-1][1])
    prev = [w for w in heard if float(w[1]) <= t0 + 1e-3 and float(w[0]) < t0 - 1e-3]
    nxt = [w for w in heard if float(w[0]) >= t1 - 1e-3 and float(w[1]) > t1 + 1e-3]
    prev_w = max(prev, key=lambda w: float(w[1])) if prev else None
    next_w = min(nxt, key=lambda w: float(w[0])) if nxt else None
    first_dur = float(words[0][1]) - t0
    last_dur = t1 - float(words[-1][0])
    lo0 = (float(prev_w[0]) + float(prev_w[1])) / 2 if prev_w else t0 - pad
    hi0 = t0 + min(share * first_dur, cap)
    lo1 = t1 - min(share * last_dur, cap)
    # لا نختار هبوطًا داخل الكلمة التالية ولو كان أهدأ من المسافة الفاصلة.
    hi1 = min(float(next_w[0]), t1 + pad) if next_w else t1 + pad
    # الدخول في الكلمة الأولى أو الأخيرة لا يصح إلا حين يلتصق بها جارها: المفرِّغ حين لا يسمع فاصلًا يجعل حدّ الكلمتين واحدًا
    # فقد يكون الحدّ الحقيقي داخل كلمتنا (القضية 2116). أما بلا جار أو بفاصل مسموع فحدّ المفرِّغ نفسه آخر الكلام لا أوله،
    # وهبوط داخل الكلمة («as | well») ليس صمتًا: قطع «well» من آخر مقطع ندى بشير (ريل 6c8749f1fa47)
    glue = float(ec.get("attached_gap", 0.02))
    if ec.get("keep_edge_words", True) and (prev_w is None or t0 - float(prev_w[1]) > glue):
        hi0 = t0
    if ec.get("keep_edge_words", True) and (next_w is None or float(next_w[0]) - t1 > glue):
        lo1 = t1

    def valley(lo: float, hi: float, latest: bool, near: float) -> float | None:
        if not env:
            return None
        a, b = max(int(lo / hop), 0), min(int(hi / hop), len(env) - 1)
        if b <= a:
            return None
        span = env[max(int(t0 / hop), 0):max(int(t1 / hop), 1)]
        ref = sorted(span)[len(span) // 2] if span else 0.0
        seg = env[a:b + 1]
        m = min(seg)
        if ref <= 0 or m > float(ec.get("quiet_ratio", 0.35)) * ref:
            return None
        # أهدأ لحظة؛ وعند التساوي أقربها إلى الكلام (آخرها للبداية وأولها للنهاية) كي لا يُسمع صمت طويل قبله أو بعده
        ks = [k for k, v in enumerate(seg) if v <= m * 1.05]
        if ec.get("nearest_boundary", True):
            # بين لحظات هادئة بالقدر نفسه: الأقرب إلى حدّ المفرِّغ؛ أولها للنهاية كان يقبل هبوطًا داخل الكلمة الأخيرة
            return round((a + min(ks, key=lambda k: (abs((a + k) * hop - near), k))) * hop, 3)
        return round((a + (ks[-1] if latest else ks[0])) * hop, 3)
    start, end = valley(lo0, hi0, True, t0), valley(lo1, hi1, False, t1)
    out = {"start_from": "valley", "end_from": "valley"}
    if start is None:
        start = t0 - pad
        if prev_w is not None and start < float(prev_w[1]):
            start, out["start_from"] = float(prev_w[1]), "neighbor"
        else:
            out["start_from"] = "pad"
    if end is None:
        end = t1 + pad
        if next_w is not None and end > float(next_w[0]):
            end, out["end_from"] = float(next_w[0]), "neighbor"
        else:
            out["end_from"] = "pad"
    if end - start < 0.5:
        return None
    out.update(start=round(max(start, 0.0), 3), end=round(end, 3))
    return out


def _real_audio_envelope(file, cfg) -> list:
    """غلاف صوت الملف: جذر متوسط المربعات لكل exact.edges.hop ثانية بنافذة window (يفكّ بـffmpeg كالمفرِّغ). يرفع عند العطل."""
    import numpy as np      # noqa: PLC0415
    ec = cfg.path("reel.render.exact.edges") or {}
    pcm = reel_clips._decode_pcm(file)
    hop, win = int(16000 * float(ec.get("hop", 0.01))), int(16000 * float(ec.get("window", 0.03)))
    if len(pcm) < win or hop <= 0:
        return []
    sq = np.concatenate([[0.0], np.cumsum(pcm.astype(np.float64) ** 2)])
    # القيمة k لنافذة تتوسّطها اللحظة k × hop، فيطابق موضعها ثواني الكلمات
    idx = np.clip(np.arange(0, len(pcm), hop) - win // 2, 0, len(pcm) - win)
    return [float(x) for x in np.sqrt(np.maximum(sq[idx + win] - sq[idx], 0.0) / win)]


def approx_gate(seconds: float, cfg) -> dict:
    """بوابة المقطع بنافذة تقديرية (بلا نص مجلوب): يُكتم ما قبل lead_seconds وما بعد نهاية النافذة − clip_tail_seconds."""
    lead = float(cfg.path("reel.script.lead_seconds", 1))
    tail = float(cfg.path("reel.script.clip_tail_seconds", 1.0))
    return {"start": lead, "end": round(max(float(seconds) - tail, lead), 2), "source": "approx"}


def gate_volume(start: float, end: float, cfg, fade: float | None = None) -> str:
    """مرشح volume بتعبير زمني: 0 خارج [start، end] ويتصاعد/يتلاشى خلال gate.fade عند الطرفين. min/max بلا if (كتعابير اللوحة الأخرى).
    fade صريح: بوابة على حدّي الكلام نفسيهما (القضية 2116) تلاشيها قصير كي لا يُخفت أول حرف وآخره."""
    f = _fmt(float(cfg.path("reel.render.gate.fade", 0.12) if fade is None else fade))
    return f"volume='min(max(min((t-{_fmt(start)})/{f},({_fmt(end)}-t)/{f}),0),1)':eval=frame"


def _gate_filter(clip: dict, cfg) -> str:
    """مرشح بوابة المقطع (أو فارغ) مع الفاصلة اللاحقة؛ مطفأة أو بلا gate على المقطع ← فارغ فيبقى الأمر كما كان حرفًا."""
    g = clip.get("gate")
    if not g or not cfg.path("reel.render.gate.enabled", True):
        return ""
    return gate_volume(g["start"], g["end"], cfg, g.get("fade")) + ","


def _real_detect_silence(clip, cfg) -> list[tuple[float, float]]:
    """فترات الصمت في صوت المقطع (silencedetect) بثواني الملف؛ أي عطل ← [] فيبقى التقدير."""
    gc = cfg.path("reel.render.gate") or {}
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(clip), "-vn", "-af",
           f"silencedetect=noise={gc.get('noise_db', -32)}dB:d={gc.get('min_silence', 0.25)}", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except Exception:  # noqa: BLE001
        return []
    out, begin = [], None
    for ln in (proc.stderr or "").splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", ln)
        if m:
            begin = max(float(m.group(1)), 0.0)
        m = re.search(r"silence_end:\s*(-?[\d.]+)", ln)
        if m and begin is not None:
            out.append((begin, float(m.group(1))))
            begin = None
    return out


def _real_speech_pauses(wav, cfg) -> list[tuple[float, float]]:
    """وقفات صوت جملة الراوي (silencedetect بإعداد reel.render.reveal.pauses، أقصر من صمت المقاطع لأن وقفة الفاصلة قصيرة)؛
    الصمت الممتد إلى آخر الملف لا يُذكر (لا silence_end له). أي عطل ← []."""
    pc = cfg.path("reel.render.reveal.pauses") or {}
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(wav), "-vn", "-af",
           f"silencedetect=noise={pc.get('noise_db', -35)}dB:d={pc.get('min_silence', 0.12)}", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return []
    out, begin = [], None
    for ln in (proc.stderr or "").splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", ln)
        if m:
            begin = max(float(m.group(1)), 0.0)
        m = re.search(r"silence_end:\s*(-?[\d.]+)", ln)
        if m and begin is not None:
            out.append((begin, float(m.group(1))))
            begin = None
    return out


def _video_prefix(clip: dict) -> str:
    """بداية سلسلة فلتر صورة المقطع حين ضُبط كلمة بكلمة (Issue #1681، Q13): خارج [أول الكلام، آخره] تُجمَّد الصورة على أول إطار منه وآخر
    إطار منه (trim ثم tpad بالمدد نفسها) فلا يُرى الفم يقول كلامًا آخر ولا تتغير مدة المشهد. بلا trim على المقطع ← فارغ فيبقى الأمر حرفًا."""
    tr, fz = clip.get("trim"), clip.get("freeze")
    if not tr:
        return ""
    if fz and fz["src1"] - fz["src0"] > 0.1:
        return (f"trim=start={_fmt(fz['src0'])}:end={_fmt(fz['src1'])},setpts=PTS-STARTPTS,"
                f"tpad=start_duration={_fmt(fz['pre'])}:start_mode=clone:stop_duration={_fmt(fz['post'])}:stop_mode=clone,")
    return f"trim=start={_fmt(tr[0])}:end={_fmt(tr[1])},setpts=PTS-STARTPTS,"


def _audio_prefix(clip: dict) -> str:
    """نظير _video_prefix للصوت: يقتطع نافذة المقطع المنطقية من الملف الأوسع (قبل البوابة)."""
    tr = clip.get("trim")
    return f"atrim=start={_fmt(tr[0])}:end={_fmt(tr[1])},asetpts=PTS-STARTPTS," if tr else ""


def youtube_extract_base_lang(code: str | None) -> str:
    """رمز اللغة الأساسي (tr-TR ← tr) بقاعدة youtube_extract._base_lang؛ استيراد متأخر كبقية مساعدات الاستخراج هنا."""
    from . import youtube_extract
    return youtube_extract._base_lang(code)


def saved_words(point: dict, dstart: float, seconds: float) -> list | None:
    """كلمات الصوت المفرَّغة وقت الجمع (bite_audio) بثواني ملف التنزيل [dstart، dstart+seconds]، أو None إن لم تُحفظ أو لم يقع منها
    شيء في الملف. دالة خالصة."""
    words = point.get("audio_words") if point else None
    if not words:
        return None
    out = [(round(float(s) - dstart, 3), round(float(e) - dstart, 3), str(w)) for s, e, w in words
           if float(s) >= dstart and float(e) <= dstart + seconds]
    return out or None


def _guard_quote_tail(res: dict, quote: str, cfg) -> dict:
    """لا يكفي عدد كلمات التفريغ لمدّ الاقتباس. نشترط نهاية مؤيدة بالنص وتوقيتًا متصلًا بلا تراكب."""
    heard = res["heard"]
    proposed = reel_clips.extend_tail(res, heard, cfg)
    added = int(proposed.get("tail_extended") or 0)
    if not added:
        return proposed
    # extend_tail يبحث بالتوقيت، وقد يتخطّى بهذا كلمة متراكبة أو يعيد كلمة مدتها صفر.
    end = next((i for i, w in enumerate(heard) if w == res["words"][-1]), -1)
    extra = proposed["words"][-added:]
    following = heard[end + 1:end + 1 + added]
    contiguous = (end >= 0 and extra == following and all(
        prev[1] <= word[0] < word[1] for prev, word in zip(heard[end:end + added], following)))
    next_index = end + 1 + added
    if next_index < len(heard) and heard[next_index][0] < proposed["t1"]:
        contiguous = False
    # الكلمة الأخيرة وحدها قد تكون حرف جر شائعًا. نشترط آخر وحدتين وفق تطبيع المطابقة نفسه.
    han = bool(reel_clips._HAN.search(quote))
    expected = reel_clips._alignment_tokens(quote, han)
    actual = reel_clips._alignment_tokens(" ".join(w[2] for w in extra), han)
    exact = cfg.path("reel.render.exact") or {}
    sim, min_len = float(exact.get("word_similarity", 1)), int(exact.get("word_min_len", 3))
    anchored = len(actual) >= 2 and len(expected) >= 2 and all(
        reel_clips.word_close(a, b, sim, min_len) for a, b in zip(expected[-2:], actual[-2:]))
    if not contiguous or proposed.get("tail_unheard") or not anchored:
        return dict(res, tail_unheard=res["tail_missing"])
    return proposed


def _exact_align(file: Path, lang: str | None, point: dict, cfg, deps: Deps, diag: dict | None = None,
                 words: list | None = None) -> tuple[dict | None, str]:
    """تفريغ كلمات الملف ومطابقة الاقتباس الأصلي (Q13). يعيد (نتيجة align_quote بثواني الملف، "") أو (None، السبب)؛ لا يرفع أبدًا.
    diag (Q15) يُملأ بتشخيص الفشل (reason وbest_ratio وheard_words وheard_head) ويذكر نص السبب الرقم نفسه.
    words: كلمات محفوظة من الجمع (المرحلة «أ») تُغني عن التفريغ."""
    if words is None:
        try:
            words = deps.transcribe_words(file, lang, cfg)
        except Exception as exc:  # noqa: BLE001 -- مكتبة اختيارية أو عطل نموذج: يُعامل عطلًا فيبقى ضبط السطر
            return None, f"{type(exc).__name__}: " + reel_clips.scrub_text(str(exc))[:80]
    if not words:
        if diag is not None:
            diag.update(reason="no_words", best_ratio=0.0, heard_words=0, heard_head=[])
        return None, "تفريغ فارغ"
    d: dict = diag if diag is not None else {}
    res = reel_clips.align_quote(point.get("quote_original", ""), words, cfg, diag=d)
    # ريل 13/11: مقطع فارسي بنسبة 0.677 (الحد 0.7) حُذف وموضعه صحيح؛ المفرِّغ يخطئ في الفارسية والتركية أكثر. نسبة بين relaxed_ratio
    # والحد مع تفرّد النافذة (align_quote يشترطه بأي نسبة) تُقبل ضبطًا ويُعلَّم relaxed للمراجعة؛ ما دونها يبقى فشلًا كما كان
    relaxed = cfg.path("reel.render.exact.relaxed_ratio")
    if res is None and relaxed is not None and d.get("reason") == "low_ratio" and float(d.get("best_ratio") or 0) >= float(relaxed):
        res = reel_clips.align_quote(point.get("quote_original", ""), words, cfg, min_ratio=float(relaxed))
        if res is not None:
            res["relaxed"] = round(float(d.get("best_ratio") or 0), 3)
    if res is None:
        t = cfg.path("reel.render.texts.exact_reasons") or {}
        reason = d.get("reason", "")
        text = (t.get(reason) or "الاقتباس لم يطابق الكلمات المفرَّغة بنسبة كافية أو يتكرر").format(
            ratio=d.get("best_ratio", 0), min=d.get("min_ratio", 0), heard=d.get("heard_words", 0))
        return None, text
    # هوك المواجهة (8/11) يقتطع جملة من داخل الاقتباس فيحتاج كل الكلمات المسموعة بجوارها لا كلمات الاقتباس وحدها
    res["heard"] = [(float(w[0]), float(w[1]), str(w[2])) for w in words]
    return _guard_quote_tail(res, point.get("quote_original") or "", cfg), ""


def _exact_apply(clip: dict, scene: dict, point: dict, dstart: int, wstart: int, wend: int, is_approx: bool, cfg, deps: Deps,
                 fails: list | None, approx: list, off: str = "") -> tuple[str, str]:
    """يضبط المقطع كلمة بكلمة (Issue #1681، Q13) بعد تنزيل نافذته الأوسع [dstart..]. يعيد ("words"|"line"|"approx"|"drop"، السبب).
    words: نجحت المطابقة ← النافذة المنطقية [أول كلمة − lead، آخر كلمة + tail] تُقتطع من الملف (trim)، والبوابة [أول كلمة − pad،
    آخرها + pad] تُضبط على الصمت بـexact.snap، والصورة تُجمَّد خارجها، وتوقيت الترجمة من الكلمات نفسها؛ ونافذة تقديرية طوبقت تصير نافذة
    كلمات (approx=False وaligned في render_approx). فشل ← يُقتطع الملف إلى النافذة المنطقية القديمة ويبقى ضبط السطر (line|approx) مع تنبيه،
    وexact.require يحذف المقطع. القيم كلها في ثواني الفيديو الأصلي إلا trim/gate/freeze فبثواني الملف/المقطع المقتطع."""
    xcfg = cfg.path("reel.render.exact") or {}
    scfg = cfg.path("reel.script") or {}
    lang = scene.get("language") if scene.get("language") not in (None, "", "other") else None
    # R14: لغة الكلام من مسار النص المجلوب الآن (pick_track) تغلب لغة النقطة المحفوظة: نقطة استُخرجت من ترجمة بلغة أخرى كانت
    # تُفرِّغ صوتًا تركيًا بالإنجليزية فيُترجمه المفرِّغ بدل أن يسمعه
    code = deps.transcript_lang(point.get("video_id")) if deps.transcript_lang is not None and point.get("video_id") else None
    if code and not (point.get("bite_source") == "gemini" and xcfg.get("gemini_language", True)):
        lang = youtube_extract_base_lang(code)
    elif code:
        # مقطع Gemini سمع الصوت نفسه فلغته لغة المتكلم، ومسار النص المجلوب قد يكون ترجمة (القضية 1997: نص إنجليزي لحلقة CNN Türk
        # فرُغ الصوت التركي بالإنجليزية بنسبة 0.077 وحُذف المقطع). قاعدة R14 تبقى لمقاطع النص (لغة مسارها لغة الكلام)
        lang = (point.get("language") or lang or youtube_extract_base_lang(code)) or None
    if xcfg.get("language_from_text", True):
        lang = reel_clips.speech_language(point.get("quote_original", ""), lang)
    fsecs = float(clip["seconds"])
    clip["speech_lang"] = lang or ""      # لغة الكلام التي سيفحص حارس اللغة البوابةَ بها (language_guard)
    # off: الفحص الذاتي فشل (Q13b) ← لا نداء تفريغ، والسبب واحد يُكتب مرة في التعليق لا مقطعًا مقطعًا
    diag: dict = {}
    # المرحلة «أ»: كلمات الصوت المحفوظة من الجمع تُستعمل أولًا (ولو تعطّل المفرِّغ في التركيب)، فلا تفريغ ثانٍ ولا اختلاف بين التشغيلتين
    kept = saved_words(point, float(dstart), fsecs)
    if kept is not None:
        res, why = _exact_align(clip["file"], lang, point, cfg, deps, diag, words=kept)
    else:
        res, why = (None, off) if off else _exact_align(clip["file"], lang, point, cfg, deps, diag)
    channel = scene.get("channel_display", "")
    if res is None:
        # تشخيص بالأرقام وحدها يُحفظ مع المقطع إن حُذف (قضية 1881). لا heard_head: كلام القناة لا يدخل المستودع العام
        clip["exact_diag"] = {"reason": diag.get("reason", ""), "best_ratio": diag.get("best_ratio"),
                              "heard_words": diag.get("heard_words"), "lang": lang or "", "approx": bool(is_approx),
                              "saved_words": kept is not None, "window": [float(dstart), round(float(dstart) + fsecs, 1)],
                              "quote_words": len(str(point.get("quote_original") or "").split())}
        if xcfg.get("require", False):
            return "drop", why
        # نافذة تقديرية (الاقتباس ليس في نص مجلوب) والمسموع فيها لا يطابق الاقتباس: لا شيء يضمن أن الترجمة المكتوبة هي ما يُقال.
        # ريل 1850: مقطع ILTV بنسبة 0.25 عُرض 27 ث وجهُ المذيعة فيه تحت اسم الضيف وترجمته. عطل المفرِّغ نفسه (off) ليس دليلًا
        if is_approx and not off and diag.get("reason") in (xcfg.get("drop_approx_reasons") or []):
            return "drop", why
        # فشل: النافذة المنطقية القديمة (wstart..wend) تُقتطع من الملف الأوسع ثم يمضي المسار القديم بحدّ السطر
        t0 = float(wstart - dstart)
        t1 = min(float(wend - dstart), fsecs)
        clip["trim"] = (t0, t1)
        clip["seconds"] = round(max(t1 - t0, 0.1), 3)
        source = "approx" if is_approx else "line"
        clip["exact"] = {"source": source, "error": why, **{k: v for k, v in diag.items() if k != "min_ratio"}}
        if fails is not None and not off:
            fails.append((channel, why))      # تُجمَّع بالسبب بعد الحلقة (Q13b)
        return source, why
    lead, tail, pad = float(scfg.get("lead_seconds", 1)), float(scfg.get("clip_tail_seconds", 1.0)), float(xcfg.get("pad", 0.12))
    a0, a1 = dstart + res["t0"], dstart + res["t1"]            # ثواني الفيديو الأصلي
    s0, s1 = max(a0 - lead, float(dstart)), min(a1 + tail, dstart + fsecs)
    clip["trim"] = (round(s0 - dstart, 3), round(s1 - dstart, 3))
    clip["seconds"] = round(s1 - s0, 3)
    sil: list = []
    if deps.detect_silence is not None:
        try:
            sil = [(b - (s0 - dstart), e - (s0 - dstart)) for b, e in (deps.detect_silence(clip["file"], cfg) or [])]
        except Exception as exc:  # noqa: BLE001 -- الضبط على الصمت تحسين: يبقى حدّ الكلمات
            log.warning("تعذّر كشف الصمت: %s", reel_clips.scrub_text(str(exc))[:100])
    g0, g1 = max(a0 - pad - s0, 0.0), min(a1 + pad - s0, clip["seconds"])
    edges = None
    if (xcfg.get("edges") or {}).get("enabled"):
        env = None
        if deps.audio_envelope is not None:
            try:
                env = deps.audio_envelope(clip["file"], cfg)
            except Exception as exc:  # noqa: BLE001 -- الضبط على الهدوء تحسين: يبقى حدّ الكلمات بلا تجاوز للمجاورة
                log.warning("تعذّر قياس غلاف الصوت: %s", reel_clips.scrub_text(str(exc))[:100])
        edges = speech_edges(res["words"], res.get("heard") or res["words"], env, cfg)
    if edges is not None:
        # الحدّان من الصوت نفسه (القضية 2116): لا ضبط بعدهما على صمت بعيد يعيد كلمة المذيع
        g0, g1 = max(edges["start"] - (s0 - dstart), 0.0), min(edges["end"] - (s0 - dstart), clip["seconds"])
        gate = {"start": round(g0, 2), "end": round(g1, 2), "source": "edges",
                "edges": [edges["start_from"], edges["end_from"]], "fade": float(xcfg["edges"].get("fade", 0.03))}
    else:
        gate = gate_window(g0, g1, sil, cfg, snap=float(xcfg.get("snap", 0.3)))
    if cfg.path("reel.render.gate.enabled", True):
        clip["gate"] = gate
    clip["freeze"] = {"src0": round(clip["trim"][0] + gate["start"], 3), "src1": round(clip["trim"][0] + gate["end"], 3),
                      "pre": gate["start"], "post": round(clip["seconds"] - gate["end"], 3)}
    # توقيت الترجمة من الكلمات المطابَقة نفسها: مقطع بكل كلمة وحارس فارغ عند نهاية الكلام
    clip["segs"] = [(dstart + w[0], w[2]) for w in res["words"]] + [(a1, "")]
    if edges is not None and edges["start_from"] == "valley" and clip["segs"]:
        # أول كلمة على الشاشة مع أول صوتها لا مع بدايتها التقريبية في التفريغ (قد تسبقها بنصف ثانية من كلام المذيع)
        clip["segs"][0] = (max(clip["segs"][0][0], dstart + edges["start"]), clip["segs"][0][1])
    # كل كلمات الملف المسموعة بثواني الملف المنزَّل (قبل trim): منها يُحسب حدّا جملة هوك المواجهة بلا كلمة زائدة تُسمع
    clip["heard"] = res.get("heard") or [(float(w[0]), float(w[1]), str(w[2])) for w in res["words"]]
    clip["wstart"] = float(s0)
    clip["sync"] = "words"
    clip["approx"] = False
    clip["exact"] = {"t0": round(a0, 2), "t1": round(a1, 2), "ratio": res["ratio"], "source": "words",
                     **({"saved": True} if kept is not None else {}), **({"relaxed": True} if res.get("relaxed") else {})}
    for key in ("tail_extended", "tail_unheard"):
        if res.get(key):
            clip["exact"][key] = int(res[key])
    if res.get("tail_extended") or res.get("tail_unheard"):
        stable = res["words"][:len(res["words"]) - int(res.get("tail_extended") or 0)]
        boundary = reel_clips.review_tail_boundary(point.get("quote_original"), scene.get("quote_arabic"), stable, cfg)
        if boundary is not None:
            clip["exact"]["review_end"] = round(dstart + boundary, 2)
    # نسبة دون الحد قُبلت بالتفرّد (relaxed_ratio): يُحفظ للمراجعة في render_crops بلا سطر تعليق لكل مقطع
    if is_approx and approx:
        approx[-1]["aligned"] = True
    return "words", ""


def _lang_codes(lang: str, cfg) -> set[str]:
    """رموز whisper التي تُعدّ لغة المتكلم نفسها (reel.render.language_guard.aliases: العبرية واليديشية…)."""
    base = str(lang or "").split("-")[0].lower()
    al = (cfg.path("reel.render.language_guard.aliases") or {}).get(base) or []
    return {base, *[str(x) for x in al]}


def _foreign(probs: dict, codes: set[str], lcfg: dict) -> str:
    """رمز اللغة الغريبة إن غلبت نافذةً لا تكاد لغة المتكلم تُسمع فيها، وإلا "" (دالة خالصة)."""
    if not probs:
        return ""
    exp = sum(float(probs.get(c, 0) or 0) for c in codes)
    top, tp = max(probs.items(), key=lambda kv: kv[1])
    if exp < float(lcfg.get("min_expected", 0.3)) and top not in codes and tp >= float(lcfg.get("foreign_prob", 0.5)):
        return str(top)
    return ""


def language_bounds(probe, g0: float, g1: float, lang: str, cfg) -> dict:
    """حدّا البوابة بعد فحص اللغة (دالة خالصة بالنسبة لـprobe(t0، t1) ← {لغة: احتمال}، ريل a69df7faf228، 9/12).
    مقطع نتنياهو من تي في بي إس سُمع في أوله راوي القناة بالصينية: كلمات التفريغ (بلغة المتكلم) جعلت كلام الراوي الصيني أولَ كلمات
    الاقتباس فانفتحت البوابة عليه. الكشف لا يثق بالتفريغ: نوافذ window ثانية بخطوة step من أول البوابة (حتى max_head) ومن آخرها (حتى
    max_tail)، وما غلبته لغة أخرى (_foreign) يُقصّ: البداية بعد آخر نافذة غريبة متصلة بأول البوابة بـstep، والنهاية قبل أول نافذة غريبة
    متصلة بآخرها. البوابة كلها غريبة في الأول (حتى max_head) وفي middle_checks نافذة من وسطها ← drop (الصوت ليس صوت المتكلم).
    يعيد {start، end، head، tail، foreign، drop، windows}."""
    lcfg = cfg.path("reel.render.language_guard") or {}
    win, step = float(lcfg.get("window", 1.5)), float(lcfg.get("step", 0.5))
    codes = _lang_codes(lang, cfg)
    res = {"start": g0, "end": g1, "head": 0.0, "tail": 0.0, "foreign": "", "drop": False, "windows": 0}
    if g1 - g0 < win:
        return res
    t, bad = g0, ""
    while t + win <= g1 + 1e-6 and t < g0 + float(lcfg.get("max_head", 8)):
        res["windows"] += 1
        f = _foreign(probe(t, t + win), codes, lcfg)
        if not f:
            break
        bad, t = f, t + step
    else:
        if bad:
            # كل ما فُحص من الأول غريب: نوافذ من الوسط تحسم أهو صوت آخر كله أم مقدّمة طويلة
            rest = [g0 + float(lcfg.get("max_head", 8)) + k * (g1 - win - g0 - float(lcfg.get("max_head", 8))) / max(
                int(lcfg.get("middle_checks", 3)) - 1, 1) for k in range(int(lcfg.get("middle_checks", 3)))]
            rest = [x for x in rest if g0 <= x <= g1 - win]
            res["windows"] += len(rest)
            goods = [x for x in rest if not _foreign(probe(x, x + win), codes, lcfg)]
            if not goods:
                res.update(drop=True, foreign=bad)
                return res
            t = goods[0]
    if bad:
        # النافذة السابقة غريبة وقد تمتد إلى هذه: البداية بعد خطوة احتياطًا (فقد نصف ثانية من أول الكلام أهون من صوت غريب)
        res.update(start=round(min(t + step, g1 - win), 3), foreign=bad)
        res["head"] = round(res["start"] - g0, 3)
    lo = res["start"]
    t, tail_bad = g1 - win, ""
    while t >= lo - 1e-6 and t > g1 - win - float(lcfg.get("max_tail", 6)):
        res["windows"] += 1
        f = _foreign(probe(t, t + win), codes, lcfg)
        if not f:
            break
        tail_bad, t = f, t - step
    if tail_bad:
        res["end"] = round(max(t + win - step, lo + win), 3)
        res["tail"] = round(g1 - res["end"], 3)
        res["foreign"] = res["foreign"] or tail_bad
    return res


def _language_guard(clip: dict, scene: dict, cfg, deps: Deps, notes: list | None) -> str:
    """يطبّق language_bounds على بوابة المقطع (بثواني الملف = trim + البوابة) ويحرّك البوابة والتجميد وأول كلمة. يعيد سبب الحذف أو "".
    بلا كاشف (المزيَّفات) أو معطّل أو بلا لغة معروفة أو عطل ← لا شيء (البوابة كما ضُبطت)."""
    lcfg = cfg.path("reel.render.language_guard") or {}
    gate = clip.get("gate")
    if not lcfg.get("enabled", False) or getattr(deps, "language_probs", None) is None or not isinstance(gate, dict) or not clip.get("file"):
        return ""
    lang = clip.get("speech_lang") or (scene.get("language") if scene.get("language") not in (None, "", "other") else "")
    if not lang:
        return ""
    off = float((clip.get("trim") or (0.0, 0.0))[0])
    cache: dict = {}

    def probe(a: float, b: float) -> dict:
        key = (round(a, 3), round(b, 3))
        if key not in cache:
            cache[key] = deps.language_probs(clip["file"], off + a, off + b, cfg) or {}
        return cache[key]
    try:
        res = language_bounds(probe, float(gate["start"]), float(gate["end"]), lang, cfg)
    except Exception as exc:  # noqa: BLE001 -- الفحص تحسين: عطله يترك البوابة كما هي
        log.warning("تعذّر فحص لغة مقطع %s: %s", scene.get("channel_display", ""), reel_clips.scrub_text(str(exc))[:120])
        return ""
    t = cfg.path("reel.render.texts")
    channel = scene.get("channel_display", "")
    speaker = scene.get("speaker_name") or scene.get("speaker_text") or ""
    clip["lang_guard"] = {"lang": lang, "foreign": res["foreign"], "head": res["head"], "tail": res["tail"],
                          "windows": res["windows"], **({"drop": True} if res["drop"] else {})}
    if res["drop"]:
        return t["drop_foreign_audio"].format(channel=channel, speaker=speaker, lang=res["foreign"])
    if res["head"] <= 0 and res["tail"] <= 0:
        return ""
    gate.update(start=round(res["start"], 2), end=round(res["end"], 2))
    gate["edges"] = list(gate.get("edges") or []) + ["language"]
    tr0 = off
    clip["freeze"] = {"src0": round(tr0 + gate["start"], 3), "src1": round(tr0 + gate["end"], 3), "pre": gate["start"],
                      "post": round(float(clip["seconds"]) - gate["end"], 3)}
    if clip.get("segs") and res["head"] > 0:
        # أول كلمة على الشاشة مع أول صوت المتكلم لا مع الصوت الغريب قبله (segs بثواني الفيديو الأصلي)
        first = float(clip.get("wstart", 0.0)) + gate["start"]
        clip["segs"] = [(max(float(a), first), w) for a, w in clip["segs"]]
    if notes is not None:
        notes.append(t["comment_foreign_audio"].format(channel=channel, speaker=speaker, lang=res["foreign"],
                                                       head=round(res["head"], 1), tail=round(res["tail"], 1)))
    return ""


def _decide_span(scene: dict, point: dict, segs: list, loc: dict, old: tuple[int, int], cfg, deps: Deps) -> dict:
    """فكرة المقطع (Issue #1660، Q6): نداء pick_span ثم تحقق الكود. يعيد action = drop (reason) أو ok أو fallback (rec، ومعهما window
    وdisplay وsegs وg0 وg1 للأول)؛ لا يرفع أبدًا (عطل النداء ← fallback)."""
    first, last = loc["first"], loc["last"]
    lines_q = " ".join(str(segs[k][1]) for k in range(first, last + 1))
    code = deps.transcript_lang(point.get("video_id")) if deps.transcript_lang is not None else None
    base = {"point_id": scene.get("point_id", ""), "complete": True, "changed_text": False, "reason": "", "source": "fallback",
            "lang": "ar" if reel_clips.is_arabic_audio(lines_q, code, cfg) else (scene.get("language") or "other")}
    try:
        raw = deps.pick_span(segs, first, last, point.get("quote_original", ""), cfg)
    except Exception as exc:  # noqa: BLE001 -- تحسين لا شرط: النافذة القديمة
        log.warning("تعذّر اختيار فكرة المقطع: %s", reel_clips.scrub_text(str(exc))[:150])
        return {"action": "fallback", "rec": {**base, "reason": "تعذّر النداء"}}
    if isinstance(raw, dict) and raw.get("complete") is False:
        try:
            a, b = int(raw["start_line"]), int(raw["end_line"])
            n = round(reel_clips.line_end(segs, b, cfg) - float(segs[a][0]))
        except (KeyError, TypeError, ValueError, IndexError):
            n = old[1] - old[0]
        return {"action": "drop", "reason": cfg.path("reel.render.texts.drop_incomplete").format(n=n)}
    info, why = reel_clips.check_span(raw, segs, first, last, cfg)
    if info is None:
        return {"action": "fallback", "rec": {**base, "reason": why}}
    a, b = info["start_line"], info["end_line"]
    lines_text = " ".join(str(segs[k][1]) for k in range(a, b + 1))
    arabic = reel_clips.is_arabic_audio(lines_text, code, cfg)
    display = reel_clips.resolve_display(raw.get("display_text"), lines_text, arabic)
    if not arabic and display:
        from . import reel_quote_integrity
        if reason := reel_quote_integrity.risk(dict(quote_original=lines_text, quote_arabic=display)):
            return {"action": "fallback", "rec": {**base, "reason": reason}}
    persian_fallback = False
    if display and reel_clips.has_persian_letters(display):
        # حارس أخير: نص فيه حرف فارسي لا يُعرض على أنه عربي مهما كان مصدره؛ تبقى الترجمة المحفوظة (Issue #1670، Q9)
        display, persian_fallback, arabic = None, True, False
    changed = bool(display) and _norm_words(display) != _norm_words(scene.get("quote_arabic", ""))
    lead, tail = float(cfg.path("reel.script.lead_seconds", 1)), float(cfg.path("reel.script.clip_tail_seconds", 1.0))
    wstart = int(max(0, info["start"] - lead))
    wend = int(math.ceil(info["end"] + tail))
    lang = "ar" if arabic else (scene.get("language") if scene.get("language") not in (None, "", "ar") else "other")
    rec = {"point_id": scene.get("point_id", ""), "start": wstart, "end": wend, "complete": True, "lang": lang,
           "changed_text": changed, "reason": " ".join(str(raw.get("reason") or "").split())[:150], "source": "model"}
    if persian_fallback:
        rec["reason_fallback"] = "persian_text"
    return {"action": "ok", "rec": rec, "window": (wstart, wend), "display": display, "segs": list(segs[a:b + 1]),
            "g0": info["start"], "g1": info["end"], "seconds": info["seconds"], "arabic": arabic}


def _span_and_gate(clip: dict, span_info: dict | None, scene: dict, segs: list, wstart: int, cfg, deps: Deps,
                   approx: list) -> None:
    """يملأ على المقطع المنزَّل: span (سجل render_spans) وdisplay_text (نص الأسطر المعروض بدل quote_arabic) وsegs المقصوصة لأسطر الفكرة،
    وgate = نافذة الصوت المسموع (Issue #1660، Q6). مطفأتان ← لا يُضاف شيء فيبقى كل ما بعده حرفًا كما كان."""
    res = (span_info or {}).get("res")
    if res:
        clip["span"] = res["rec"]
        if res["action"] == "ok":
            if res.get("display") and not scene.get("translation_fixed"):
                clip["display_text"] = res["display"]
            clip["segs"], clip["wstart"] = res["segs"], float(wstart)
    is_approx = bool(approx and approx[-1]["point_id"] == scene.get("point_id", "") and approx[-1]["start"] == wstart) or not segs
    if is_approx:
        clip["approx"] = True    # Q10: نافذة تقديرية ← لا يُعرض باسم لم يُتحقق منه بصريًا (_apply_chyron)
    if not cfg.path("reel.render.gate.enabled", True):
        return
    secs = float(clip["seconds"])
    if is_approx:
        clip["gate"] = approx_gate(secs, cfg)
        return
    loc = (span_info or {}).get("loc") or {}
    if res and res["action"] == "ok":
        g0, g1 = res["g0"] - wstart, res["g1"] - wstart
    else:
        g0, g1 = float(loc["start"]) - wstart, float(loc["end"]) - wstart
    g0, g1 = max(g0, 0.0), min(g1, secs)
    sil = []
    if deps.detect_silence is not None:
        try:
            sil = deps.detect_silence(clip["file"], cfg) or []
            off = (clip.get("trim") or (0.0, 0.0))[0]      # الصمت بثواني الملف الأوسع (Q13) والبوابة بثواني النافذة المقتطعة
            sil = [(b - off, e - off) for b, e in sil] if off else sil
        except Exception as exc:  # noqa: BLE001 -- الضبط على الصمت تحسين: يبقى التقدير
            log.warning("تعذّر كشف الصمت: %s", reel_clips.scrub_text(str(exc))[:100])
    clip["gate"] = gate_window(g0, g1, sil, cfg)


def _render_points(draft: dict, deps: Deps) -> list[dict]:
    """نقاط مقاطع السيناريو. ريل موضوع العناوين (meta_topic_id) مقاطعه في ملف أسئلته الخاص لا في نافذة نقاط اليوم، فالبحث
    هناك يحذفها كلها (قضية 1850). تعذّر قراءة الملف ← النافذة كما كانت فيُحذف المقطع بسببه المعروف لا باستثناء يُسقط التركيب."""
    if draft.get("chat_edition"):
        from . import reel_chat
        return reel_chat.points(draft)
    if draft.get("meta_topic_id"):
        from . import meta_script
        try:
            return meta_script.draft_points(draft)
        except (OSError, ValueError, KeyError) as exc:
            log.warning("نقاط موضوع العناوين %s: %s", draft.get("meta_topic_id"), exc)
    return deps.load_points(draft.get("topic_date", ""))


def _fetch_clips(script: dict, draft: dict, cfg, deps: Deps, tmp: Path, notes: list | None = None,
                 *, preflight=False) -> tuple[dict, list, list]:
    """لكل مشهد مقطع: نص الفيديو ← تحديد موضع الاقتباس ← تنزيل نافذته. يعيد ({فهرس المشهد: {file, seconds}}, المحذوف,
    المقاطع بنافذة تقديرية). تعذّر النص (استثناء أو فارغ) أو نص لا يحوي الاقتباس أو يكرره لا يُسقط المقطع بل يستعمل نافذة
    المشهد من طابع النقطة؛ ولا إسقاط إلا إن لم توجد نافذة (Issue #1438)."""
    rcfg, scfg = cfg.path("reel.render"), cfg.path("reel.script")
    by_id = {reel_script.point_key_id(p): p for p in _render_points(draft, deps)}
    transcripts: dict[str, list] = {}
    fetch_reasons: dict[str, str] = {}     # سبب فشل جلب نص كل فيديو (Issue #1621، R6): بلا سببه لا يُعرف أهو حجب أم حدّ معدّل
    clips: dict[int, dict] = {}
    dropped: list = []
    approx: list = []
    from . import youtube_extract
    xcfg = cfg.path("reel.render.exact") or {}
    exact_on = bool(xcfg.get("enabled", True)) and deps.transcribe_words is not None    # Q13: بلاه يبقى السلوك القديم حرفًا
    exact_off = ""       # سبب تعطيل الضبط للتركيب كله بعد فشل الفحص الذاتي (Q13b)
    exact_fails: list = []
    exact_tried = False
    download_failed: list = []      # مقاطع تُركت لعطل تنزيلها (drop_failed_clips)
    if not preflight and exact_on and deps.transcriber_selfcheck is not None:
        ok, why_sc = deps.transcriber_selfcheck(cfg)
        draft["render_exact_selfcheck"] = {"ok": bool(ok), "reason": why_sc}
        if not ok:
            exact_off = why_sc or "فشل الفحص الذاتي"
    for i, scene in enumerate(script["scenes"]):
        if scene.get("kind") not in reel_script.CLIP_KINDS:
            continue
        span_info = None
        ex_margin = None
        point = by_id.get(scene.get("point_id"))
        if not point or not point.get("video_id"):
            _drop(dropped, scene, "نقطة المقطع غير موجودة في نافذة النقاط")
            continue
        # سيناريوهات كُتبت قبل R5a بلا channel_original: الاسم اللاتيني للقناة يؤخذ من النقطة نفسها التي نقرؤها هنا
        scene["channel_original"] = channel_original_of(scene, point)
        if not scene.get("speaker_text"):
            scene["speaker_text"] = point.get("speaker", "") or ""    # قائل النقطة لحارس شريط القناة (R6)
        vid = point["video_id"]
        if vid not in transcripts:
            try:
                text = deps.fetch_transcript(vid)
            except Exception as exc:  # noqa: BLE001
                # رابط البروكسي يحمل المستخدم وكلمة المرور داخل الرابط نفسه، وscrub_text لا تعرفهما إلا من متغيرات البيئة
                safe = re.sub(r"(?<=://)[^/@\s]*@", "", reel_clips.scrub_text(str(exc)))
                log.warning("نص الفيديو %s: %s", vid, safe[:150])
                text = None
                # سبب fetch_transcript الجاهز لا يُسبق باسم الصنف؛ غيره من الاستثناءات يبقى بصيغة R6
                lead = "" if isinstance(exc, TranscriptUnavailable) else type(exc).__name__ + ": "
                fetch_reasons[vid] = "تعذّر جلب نص الفيديو: " + lead + " ".join(safe.split())[:int(cfg.path("reel.render.transcript_reason_chars", 200))]
            transcripts[vid] = youtube_extract.parse_transcript_segments(text) if text else []
        vwin = verified_window(point, cfg)
        verified_loc = None
        if vwin is not None:
            # الموضع المسموع يغلب بحث النص (ريل b8c4eb7a6ce5): لا تقدير ولا span، والضبط بالكلمات المحفوظة نفسها (saved_words)
            lead_s = float(scfg.get("lead_seconds", 1))
            wstart = int(max(0, math.floor(vwin[0] - lead_s)))
            wend = int(math.ceil(vwin[1] + float(scfg.get("clip_tail_seconds", 1.0))))
            ex_margin = float(xcfg.get("margin", 4))
            verified_loc = {"start": vwin[0], "end": vwin[1]}
        elif not transcripts[vid]:
            win = _approx_window(point, scene)
            why = fetch_reasons.get(vid, "تعذّر جلب نص الفيديو")
            if win is None:
                _drop(dropped, scene, why)
                continue
            wstart, wend = win
            ex_margin = float(xcfg.get("approx_margin", 20))
            approx.append({"point_id": scene.get("point_id", ""), "kind": scene.get("kind", ""),
                           "start": wstart, "end": wend, "reason": why,
                           "channel": scene.get("channel_display", "")})
        else:
            near = point.get("timestamp", scene.get("start"))
            known = _known_seconds(point, scene)
            loc = reel_clips.locate_quote(point.get("quote_original", ""), transcripts[vid], near=near, cfg=cfg,
                                          duration=known)
            if loc["status"] != "found":
                # نص مجلوب لا يحوي الاقتباس (غالبًا مسار ترجمة بغير اللغة الأصلية) أو يكرره: طابع النقطة أُخذ من النص
                # الأصلي عند الاستخراج فهو أوثق، فيعامَل كفشل الجلب ولا يُحذف المقطع إلا بلا نافذة (Issue #1438)
                ambiguous = loc["status"] == "ambiguous"
                win = _approx_window(point, scene)
                if win is None:
                    _drop(dropped, scene, "موضع الاقتباس في الفيديو غير حاسم (يتكرر)" if ambiguous
                          else "الاقتباس غير موجود في نص الفيديو")
                    continue
                wstart, wend = win
                ex_margin = float(xcfg.get("approx_margin", 20))
                approx.append({"point_id": scene.get("point_id", ""), "kind": scene.get("kind", ""),
                               "start": wstart, "end": wend,
                               "reason": cfg.path("reel.render.texts.approx_ambiguous" if ambiguous
                                                  else "reel.render.texts.approx_not_found"),
                               "channel": scene.get("channel_display", "")})
            else:
                lead_s = float(scfg.get("lead_seconds", 1))
                wstart = int(max(0, loc["start"] - lead_s))
                wend = int(math.ceil(loc["end"]))
                # السقف للنافذة المقدَّرة من عدد الكلمات؛ مقطع مصدره أطول (V3: حدّاه من أسطر النص وفحص الصوت) لا يُقصّ عنده
                cap = max(int(scfg.get("clip_max_seconds", 15)), int(math.ceil(lead_s + (known or 0))))
                wend = min(wend, wstart + cap)
                if loc.get("extended") and notes is not None:
                    notes.append(cfg.path("reel.render.texts.comment_window_known").format(
                        channel=scene.get("channel_display", ""), n=round(known or 0)))
                if wend <= wstart:     # نافذة معدومة (اقتباس في آخر سطر) تُمدّ إلى الحد الأدنى لا تُسقط المقطع
                    wend = wstart + int(scfg.get("clip_min_seconds", 6))
                span_res = None
                if cfg.path("reel.render.span.enabled", True) and deps.pick_span is not None and loc.get("first") is not None:
                    span_res = _decide_span(scene, point, transcripts[vid], loc, (wstart, wend), cfg, deps)
                    if span_res["action"] == "drop":
                        _drop(dropped, scene, span_res["reason"])
                        continue
                    if span_res["action"] == "ok":
                        (nstart, nend), channel = span_res["window"], scene.get("channel_display", "")
                        if notes is not None:
                            t = cfg.path("reel.render.texts")
                            if (nend - nstart) - (wend - wstart) > 2:
                                notes.append(t["comment_span_extended"].format(channel=channel, n=round(span_res["seconds"])))
                            if span_res["rec"].get("reason_fallback") == "persian_text":
                                notes.append(t["comment_persian_text"].format(channel=channel))
                            if span_res["arabic"] and span_res["rec"]["changed_text"]:
                                notes.append(t["comment_span_text"].format(channel=channel))
                        wstart, wend = nstart, nend
                span_info = {"res": span_res, "loc": loc}
                ex_margin = float(xcfg.get("margin", 4))
        # Q13: نافذة التنزيل أوسع من النافذة المنطقية (wstart..wend) لتفريغ الكلمات؛ على الفشل يُقتطع الملف إلى المنطقية
        # المرحلة «أ»: مقطع له كلمات صوت محفوظة من الجمع يُضبط بها ولو لم يتوفر مفرِّغ في التركيب
        scene_exact = exact_on or (bool(xcfg.get("enabled", True)) and bool(point.get("audio_words")))
        approx_here = bool(approx and approx[-1]["point_id"] == scene.get("point_id", "") and approx[-1]["start"] == wstart)
        margins = [ex_margin]
        # القضيتان 1991 و1997: نافذة Gemini التقديرية بعيدة عن الكلام أكثر من approx_margin فلم يطابق المسموع (0.133) وحُذف
        # المقطع وقد اختاره المراجع. قبل الحذف محاولة واحدة بنافذة أوسع حول التقدير نفسه؛ الحذف يبقى لما لا يُسمع فيها أيضًا
        wide = float(xcfg.get("approx_retry_margin") or 0)
        if scene_exact and approx_here and not point.get("audio_words") and ex_margin is not None and wide > ex_margin:
            margins.append(wide)
        aligned, why, diag_x, skip, retried, first_why = None, "", None, False, False, ""
        for k, margin_k in enumerate(margins):
            dstart, dend = wstart, wend
            if scene_exact and margin_k is not None:
                base0 = float(loc["start"]) if span_info else float(wstart)
                base1 = float(loc["end"]) if span_info else float(wend)
                dstart = int(min(max(0, math.floor(base0 - margin_k)), wstart))
                dend = int(max(math.ceil(base1 + margin_k), wend))
            out = tmp / (f"clip_{i}.mp4" if k == 0 else f"clip_{i}_wide.mp4")
            stage_mark("clip", f"{i} {scene.get('channel_display', '')}" + (" (نافذة أوسع)" if k else ""))
            try:
                got = _download_with_retries(deps, rcfg, vid, dstart, dend, out)
                if got is None and (preflight or draft.get("editorial_date")):
                    raise RuntimeError("لم يُنتج التنزيل ملفًا")
            except Exception as exc:  # noqa: BLE001 -- عطل تنزيل لا إسقاط تحريري
                if k:
                    # المحاولة الواسعة لم تُنزَّل: الحكم حكم الأولى (حذف بسببها) لا عطل تنزيل يؤجّل الريل
                    got = None
                    break
                reason = ("طلب يوتيوب تأكيد تسجيل الدخول" if reel_clips.requires_confirmation(str(exc))
                          else reel_clips.scrub_text(str(exc))[:120])
                failure = ClipDownloadFailed(scene.get("channel_display", ""),
                                             "فشل تنزيل المقطع: " + reason,
                                             proxy=proxy_exhausted(str(exc), cfg))
                # نفاد الرصيد يُسقط كل مقطع بعده فالريل كله ينتظر؛ غيره عطل لهذا المقطع وحده فيُترك والريل يمضي (19/11)
                failure.missing = [scene.get("point_id")]
                failure.confirmation = reel_clips.requires_confirmation(str(exc))
                if failure.proxy or (not preflight and not cfg.path("reel.render.drop_failed_clips", False)):
                    raise failure from exc
                # ريل 68c94cc15e39 (20/11): نفد وقت التشغيلة فتُركت 4 من 6 مقاطع بحجة «مقطع معيب» وخرج ريل بسؤال بلا إجابات.
                # بلوغ الموعد ليس عيبًا في المقطع: التركيب يتوقف كمحاولة محسوبة (_on_timeout) والمنزَّل في المخبأ فتكمل التشغيلة التالية
                if cfg.path("reel.render.deadline.defer_on_clip", True) and _deadline_reached():
                    raise RenderTimeout(f"clip {i}") from exc
                download_failed.append(failure)
                _drop(dropped, scene, cfg.path("reel.render.texts.drop_download_failed").format(
                    reason=failure.reason.replace("فشل تنزيل المقطع: ", "", 1)))
                if approx_here:
                    approx.pop()
                skip = True
                break
            if got is None:
                if k:
                    break
                _drop(dropped, scene, "لم يُنتج التنزيل ملفًا")
                if approx_here:
                    approx.pop()
                skip = True
                break
            out = got
            secs = deps.probe(out) or float(dend - dstart)
            # dstart: ثانية الفيديو لأول الملف (S4). file_seconds: مدة الملف المنزَّل كلها (seconds تصير مدة المشهد بعد الاقتطاع)،
            # وبها يُحوَّل فهرس لقطة كشف الوجوه إلى ثانية في القصّ المتحرك (ريل 1913)
            clips[i] = {"file": out, "seconds": float(secs), "file_seconds": float(secs), "video_id": vid, "dstart": float(dstart),
                        "on_screen": str(point.get("on_screen") or ""),
                        "speaker_proof": str(point.get("speaker_proof") or "")}
            if preflight:
                break
            if k:
                retried = True
            if not (scene_exact and margin_k is not None):
                break
            exact_tried = True
            aligned, why = _exact_apply(clips[i], scene, point, dstart, wstart, wend, approx_here, cfg, deps, exact_fails, approx, exact_off)
            if aligned != "drop":
                break
            popped = clips.pop(i).get("exact_diag")
            if k == 0:
                diag_x, first_why = popped, why
            else:
                why = first_why      # سبب الحذف سبب النافذة الأولى (المعروضة على المراجع) لا الواسعة
            if k + 1 < len(margins) and (diag_x or {}).get("reason") not in (xcfg.get("drop_approx_reasons") or []):
                break      # سبب الحذف ليس بُعد النافذة (عطل المفرِّغ مثلًا): لا جدوى من نافذة أوسع
        if skip or preflight:
            continue
        is_approx_win = approx_here
        if aligned == "drop" or i not in clips:
            _drop(dropped, scene, cfg.path("reel.render.texts.drop_exact_failed").format(reason=why), exact=diag_x)
            if is_approx_win and approx and approx[-1]["point_id"] == scene.get("point_id", ""):
                approx.pop()
            continue
        if retried and notes is not None and aligned == "words":
            notes.append(cfg.path("reel.render.texts.comment_approx_retry").format(
                channel=scene.get("channel_display", ""), margin=round(wide)))
        loc_found = (span_info or {}).get("loc") or verified_loc
        if transcripts[vid] and loc_found:
            # Q12: النص الكامل وموضع الاقتباس فيه لقائمة الضيوف وإسناد القائل (يُمرَّران ولا يُجلبان ثانية). قبل خروج المضبوط بالكلمات:
            # كان يُتخطّى فبدا فيديو مقطعه مضبوط «بلا نص» فلا قائمة ضيوف له (ريل هرمز 1/11، الجزيرة) والنص محفوظ
            clips[i].update(transcript=transcripts[vid], quote_start=float(loc_found["start"]), quote_end=float(loc_found["end"]))
        if aligned == "words":
            # قضية 2044: آخر الاقتباس لم يطابق التفريغ ← مُدّ الحد إلى ما سُمع بعده، أو يُنبَّه المراجع أن آخر الترجمة لا يُسمع
            ex = clips[i].get("exact") or {}
            if notes is not None and ex.get("tail_extended"):
                notes.append(cfg.path("reel.render.texts.comment_tail_extended").format(
                    channel=scene.get("channel_display", ""), n=ex["tail_extended"])
                    + " ⚠️ استمع إلى نهاية الاقتباس للتأكد من اكتمال الجملة وعدم تداخل صوت آخر.")
            if notes is not None and ex.get("tail_unheard"):
                notes.append(cfg.path("reel.render.texts.comment_tail_unheard").format(
                    channel=scene.get("channel_display", ""), n=ex["tail_unheard"]))
            if notes is not None and "review_end" in ex:
                notes.append(f"🎧 {scene.get('channel_display', '')} — إن تداخل الصوت، راجع نهاية الجملة عند "
                             f"{ex['review_end']} ث من المصدر. طابقت النص والصوت المفرّغ. لم يُقصّ المقطع تلقائيًا.")
            continue       # ضُبط كلمة بكلمة: النافذة والبوابة والنص والترجمة محسوبة كلها من الكلمات
        if transcripts[vid] and not is_approx_win:
            # نافذة محسوبة من النص نفسه: مقاطعه تعطي منحنى تقدّم الكلام لتوقيت الترجمة؛ التقريبية بلا مقاطع فتوزَّع بالتساوي
            clips[i]["segs"] = transcripts[vid]
            clips[i]["wstart"] = float(wstart)
        _span_and_gate(clips[i], span_info, scene, transcripts[vid], wstart, cfg, deps, approx)
        if aligned in ("line", "approx") and clips[i].get("gate"):
            g = clips[i]["gate"]
            tr0 = clips[i]["trim"][0]
            clips[i]["freeze"] = {"src0": tr0 + g["start"], "src1": tr0 + g["end"], "pre": g["start"],
                                  "post": round(clips[i]["seconds"] - g["end"], 3)}
    # حارس اللغة بعد ضبط كل بوابة (ريل a69df7faf228): لا يُسمع في مقطع إلا لغة متكلمه
    if not preflight and not exact_off:
        for i in sorted(clips):
            scene = script["scenes"][i]
            why = _language_guard(clips[i], scene, cfg, deps, notes)
            if why:
                _drop(dropped, scene, why)
                clips.pop(i)
    if notes is not None:
        t = cfg.path("reel.render.texts")
        if exact_off and exact_tried:
            notes.append(t["comment_exact_disabled"].format(reason=exact_off))
        by_reason: dict[str, list] = {}
        for channel, why in exact_fails:
            by_reason.setdefault(why, []).append(channel)
        for why, chans in by_reason.items():
            if len(chans) == 1:
                notes.append(t["comment_exact_failed"].format(channel=chans[0], reason=why))
            else:
                names = "، ".join(dict.fromkeys(c for c in chans if c))
                notes.append(t["comment_exact_failed_many"].format(n=len(chans), channels=names, reason=why))
    # في السيناريو الموحد لا نحذف شاهدًا من النص المعتمد ولو بقي الحد الأدنى.
    if download_failed and preflight:
        # Include non-download drops too. No uninspected scene can be marked available.
        download_failed[0].missing = [row["point_id"] for row in dropped]
        download_failed[0].confirmation = all(f.confirmation for f in download_failed) and len(dropped) == len(download_failed)
        raise download_failed[0]
    if download_failed and (draft.get("editorial_date") or not clips
                            or len(clips) < int(scfg.get("min_clips", 2))):
        download_failed[0].missing = [pid for fail in download_failed for pid in fail.missing]
        raise download_failed[0]
    return clips, dropped, approx


def _speech(text: str, voice: str, cfg, deps: Deps, tmp: Path, tag: str) -> tuple[Path, list[tuple[str, float]]]:
    """صوت مشهد: تشكيل النص كله ← جمل ← وقف ← نداء لكل جملة ← وصل بصمت. يعيد (ملف الصوت، [(نص الجملة للعرض، مدتها)])."""
    rcfg = cfg.path("reel.render")
    silence = float(cfg.path("reel.tts.sentence_silence", 0.35))
    readings = {'ستة أشهر لحصر السلاح، فلماذا استنفر الجيش العراقي الآن؟': 'سِتَّةُ أَشْهُرٍ لِحَصْرِ السِّلَاحِ، فَلِمَاذَا اسْتَنْفَرَ الْجَيْشُ الْعِرَاقِيُّ الْآنَ؟', 'وعد رئيس الوزراء العراقي علي الزيدي بحصر السلاح بيد الدولة. لكن بعد اعتقال عناصر من كتائب حزب الله العراقية، وجّهت الكتائب تحذيرًا للزيدي.': 'وَعَدَ رَئِيسُ الْوُزَرَاءِ الْعِرَاقِيُّ عَلِيّْ الزَّيْدِيّْ بِحَصْرِ السِّلَاحِ بِيَدِ الدَّوْلَةِ. لَكِنْ بَعْدَ اعْتِقَالِ عَنَاصِرَ مِنْ كَتَائِبِ حِزْبِ اللَّهِ الْعِرَاقِيَّةِ، وَجَّهَتِ الْكَتَائِبُ تَحْذِيرًا لِلزَّيْدِيّْ.', 'كيف قرأ لقاء مكي هذا التحذير؟': 'كَيْفَ قَرَأَ لِقَاءْ مَكِّيّْ هَذَا التَّحْذِيرَ؟', 'وسط هذا الاستنفار، مَن يتحدث مع الطرفين؟': 'وَسَطَ هَذَا الِاسْتِنْفَارِ، مَنْ يَتَحَدَّثُ مَعَ الطَّرَفَيْنِ؟', 'كيف نعرف بعد ستة أشهر أن قرار السلاح صار بيد الدولة؟': 'كَيْفَ نَعْرِفُ بَعْدَ سِتَّةِ أَشْهُرٍ أَنَّ قَرَارَ السِّلَاحِ صَارَ بِيَدِ الدَّوْلَةِ؟'}
    if text.startswith("برأيك، "):
        text = "بِرَأْيِكَ، " + readings[text.split("، ", 1)[1]]
    elif text == "برأيك":
        text = "بِرَأْيِكَ"
    else:
        text = readings[text]
    if tag == "s01":
        import hashlib
        approved = REELS_DIR / "2026-12-27/iraq-waqf-test.m4a"
        assert hashlib.sha256(approved.read_bytes()).hexdigest() == "e9306150c14f49dac86f9368e35a0c10148f1e8e8a94b340836b8cc4d99c2738"
        audio = tmp / "approved_context.wav"
        deps.run(_base("-i", str(approved), "-af", "asetnsamples=n=240:p=0,aselect='not(between(t,5.399,5.487))',asetpts=N/SR/TB", "-ar", str(rcfg.get("audio_rate",48000)), "-ac","2", str(audio)))
        first, second = tts.split_sentences(text)
        log.info("Verified approved context audio")
        return audio, [(tts.strip_tashkeel(first), 4.31), (tts.strip_tashkeel(second), deps.probe(audio)-4.31)]
    res = deps.diacritize(text)       # ثنائية (المزيَّفات القديمة) أو ثلاثية (مع الأعلام)
    shown, warn = res[0], res[1]
    nouns = res[2] if len(res) > 2 else []
    if warn:
        log.warning("تشكيل %s: %s", tag, warn)
    forms = getattr(deps, "word_forms", None)
    shown = tts.consistent_forms(shown, nouns, forms if forms is not None else {}, cfg)
    # القضية 2116: «في إسرائيلِ» — الممنوع من الصرف يُجرّ بالفتحة
    shown = tts.diptote_case(shown, tts.diptote_names(cfg))
    # مزيَّفات قديمة بلا voice_session (ولا spoken_names) ← الأسماء بالعربية كما كانت
    session = getattr(deps, "voice_session", None)
    if session is not None and hasattr(session, "use_scene"):
        session.use_scene(tag)   # صوت هذا المشهد في ريل بصوتين متناوبين
    # المزوّد يُحسم قبل الوقف على الأعلام: ElevenLabs يقرأ سكون كل كلمة من الاسم الأجنبي وقفة (ريل 5d767581bd5e)
    provider = None
    if session is not None and hasattr(session, "multilingual"):
        session.multilingual()
        provider = getattr(session, "provider", None)
    shown = tts.apply_proper_nouns(shown, nouns, every_word=tts.foreign_every_word(cfg, provider),
                                   person_bare=bool(cfg.path("reel.tts.foreign_waqf.person_bare")))
    sentences = tts.split_sentences(shown)
    if not sentences:
        raise RuntimeError(f"مشهد {tag} بلا جمل")
    latin_on = bool(cfg.path("reel.tts.latin_names.enabled")) and session is not None and session.multilingual()
    wavs, parts = [], []
    # ريل 1913: أسماء الأشخاص الأجنبية تُنطق برسمها الأصلي، و21/11: الأرقام بالكلمات؛ المعروض (parts أدناه) كما هو
    from .reel_pronunciation import (connected_speech, is_question, narration_forms, pause_filter,
                                     sentence_end, spoken_names, synthesize_line)
    lines = []
    # لا يُستبدل طه بتهجئة لاتينية ولو أخطأ نموذج التشكيل في تصنيف الاسم.
    speech_nouns = [n for n in nouns or [] if "طه" not in tts.strip_tashkeel(n.get("text") or "").split()]
    names = list(nouns or []) + [{"text": name, "kind": "person"} for name in getattr(deps, "speaker_names", ())]
    for sentence in sentences:
        spoken, used = tts.spoken_line(narration_forms(sentence), speech_nouns, cfg, latin=latin_on)
        spoken = spoken_names(spoken, names, forms, cfg, provider=provider)
        lines.append((sentence_end(connected_speech(spoken)) if provider == "elevenlabs" else spoken, used))
    for k, sentence in enumerate(sentences):
        spoken, used = lines[k]
        seen = getattr(deps, "spoken_names", None)
        if seen is not None:
            seen.extend(p for p in used if p not in seen)
        if session is not None and hasattr(session, "context"):
            # كل جملة نداء مستقل (لقياس مدتها)، فتُعطى جارتيها كي لا تُقرأ كل جملة كأنها نص وحدها (21/11)
            before, after = getattr(deps, "speech_context", {}).get(tag, ("", ""))
            session.context = (lines[k - 1][0] if k else before,
                               lines[k + 1][0] if k + 1 < len(lines) else after)
        if tag in ("s02","s06"):
            import hashlib
            n, sha = {"s02": (0,"f0d5083069640b5c859e16eb7ee371af9e3166952feecec25f140f4d0e83a16d"), "s06": (2,"c264dfa164e8a25e91a6024cfb9081c4d1d5aa3fdca9235705907997fad5240a")}[tag]
            raw = (REELS_DIR / f"question-probe-{n}.mp3").read_bytes()
            assert len(sentences)==1 and hashlib.sha256(raw).hexdigest()==sha
            log.info("Verified approved question %s",tag)
            res={"ok": True,"audio":raw}
        else:
            res = synthesize_line(deps.synthesize, session, spoken, voice)
        if not res.get("ok"):
            raise RuntimeError("تعذّر توليد الصوت: " + str(res.get("error") or res.get("skipped") or "?")[:120])
        mp3 = tmp / f"{tag}_{k}.mp3"
        mp3.write_bytes(res["audio"])
        wav = tmp / f"{tag}_{k}.wav"
        question = provider == "elevenlabs" and is_question(spoken)
        filters = (f"{_tempo(cfg, question=question)}aresample={rcfg.get('audio_rate', 48000)},"
                   f"aformat=channel_layouts=stereo,{_loudnorm(cfg)}")
        natural_pause = (getattr(session, "provider", None) == "elevenlabs" and
                         cfg.path("reel.tts.elevenlabs.balance_sentence_silence", False) and
                         getattr(deps, "speech_pauses", None) is not None)
        if natural_pause:
            measured = tmp / f"{tag}_{k}_unpadded.wav"
            for attempt in range(2):
                deps.run(_base("-i", str(mp3), "-af", filters, str(measured)))
                duration = float(deps.probe(measured) or 0)
                try:
                    pauses = deps.speech_pauses(measured, cfg) or []
                except (OSError, ValueError, TypeError, subprocess.SubprocessError):
                    pauses = []
                if not any(a <= .01 and b >= duration - .01 for a, b in pauses):
                    break
                if attempt:
                    raise reel_quality.ReelQualityError(f"جملة الراوي {tag}/{k+1} صامتة بعد إعادة واحدة")
                from .reel_audio_cache import refresh_sentence
                token = refresh_sentence.set(True)
                try:
                    retry = synthesize_line(deps.synthesize, session, spoken, voice)
                finally:
                    refresh_sentence.reset(token)
                if not retry.get("ok") or not retry.get("audio"):
                    raise reel_quality.ReelQualityError(f"تعذرت إعادة جملة الراوي الصامتة {tag}/{k+1}")
                mp3.write_bytes(retry["audio"])
            duration_filter = pause_filter(pauses, duration, silence, sentence=sentence)
            deps.run(_base("-i", str(measured), "-af", duration_filter, str(wav)))
        else:
            deps.run(_base("-i", str(mp3), "-af", filters + f",apad=pad_dur={silence}", str(wav)))
        dur = deps.probe(wav)
        parts.append((tts.strip_tashkeel(sentence), float(dur or 0)))
        _record_pauses(parts[-1], wav, silence, cfg, deps)
        wavs.append(wav)
    lst = tmp / f"{tag}_audio.txt"
    lst.write_text("".join(f"file '{w}'\n" for w in wavs), encoding="utf-8")
    audio = tmp / f"{tag}_audio.wav"
    deps.run(_base("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(audio)))
    return audio, parts


def _narration_silence_tail(wav: Path, duration: float, cfg, deps: Deps) -> float:
    """Only use silence measured at EOF, leaving all spoken samples intact."""
    try:
        pauses = deps.speech_pauses(wav, cfg) or []
        for start, end in reversed(pauses):
            if 0.08 <= start < end and abs(end - duration) <= 0.03 and start < duration:
                return duration - start
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return 0.0


# وقفات كل جملة راوٍ بثواني ملفها {(نص الجملة المعروض، مدتها مقرّبة): [(بداية، نهاية)]} (قضية 2044). حالة عامة لا معامل لأن parts
# أزواج (نص، مدة) تمرّ بمواضع كثيرة، والمفتاح بالنص والمدة معًا فلا تختلط جملتان
_PAUSES: dict = {}


def _record_pauses(part: tuple[str, float], wav: Path, silence: float, cfg, deps) -> None:
    """يحفظ وقفات الجملة الداخلية (لا صمت أولها ولا ذيلها) في _PAUSES. معطّل أو بلا كاشف أو عطل ← لا شيء فتبقى نسبة الحروف."""
    fn = getattr(deps, "speech_pauses", None)
    if fn is None or not cfg.path("reel.render.reveal.pauses.enabled", False):
        return
    text, dur = part
    speech = max(float(dur) - silence, 0.0)
    try:
        found = [(float(b), float(e)) for b, e in (fn(wav, cfg) or [])]
    except Exception:  # noqa: BLE001 -- الضبط تحسين لا شرط
        return
    _PAUSES[(text, round(float(dur), 3))] = [(b, e) for b, e in found if b > 0.05 and e < speech - 0.05 and e > b]


def segment_spans(counts: list[int], speech: float, pauses: list[tuple[float, float]], cfg) -> list[tuple[float, float]]:
    """[(بداية المقطع، نهاية كلامه)] لمقاطع جملة الراوي (دالة خالصة، قضية 2044). كان كل مقطع يأخذ من مدة الكلام بنسبة حروفه،
    والصوت لا يتوزع هكذا: «دونالد ترامب» تُنطق Donald Trump سريعًا، والفاصلة وقفة، فتأخر نص المقطع الثاني نحو 0.6 ث عن صوته
    وظهر آخره في التلاشي إلى المشهد التالي. الحد بين مقطعين يُضبط على أقرب وقفة في الصوت إلى تقدير الحروف ضمن pauses.snap
    ثانية: المقطع السابق ينتهي كلامه عند بدء الوقفة والتالي يبدأ عند نهايتها. لا وقفة قريبة ← تقدير الحروف كما كان."""
    n = len(counts)
    total = sum(counts) or 1
    snap = float(cfg.path("reel.render.reveal.pauses.snap", 0) or 0)
    cand = sorted(pauses or [])
    cuts: list[tuple[float, float]] = []
    used, prev = -1, 0.0
    for j in range(1, n):
        est = speech * sum(counts[:j]) / total
        best = None
        for m, (b, e) in enumerate(cand):
            if m <= used or b < prev:
                continue
            gap = abs((b + e) / 2 - est)
            if gap <= snap and (best is None or gap < abs(sum(cand[best]) / 2 - est)):
                best = m
        if best is not None:
            used = best
            b, e = cand[best]
        else:
            b = e = max(est, prev)
        cuts.append((b, e))
        prev = e
    starts = [0.0] + [e for _, e in cuts]
    ends = [b for b, _ in cuts] + [max(speech, prev)]
    return [(a, max(z, a)) for a, z in zip(starts, ends)]


def settle_word_times(times: list[float], seconds: float, drop: float, reserve: float) -> list[float]:
    """أزمنة الكلمات بحيث يكتمل نزول آخرها قبل reserve ثانية من نهاية عرضها (دالة خالصة، قضية 2044: نزلت «نتائجه» والمشهد يتلاشى
    إلى ما بعده فلم تُرَ كاملة). الأزمنة تُضغط بنسبة واحدة نحو الصفر فيبقى ترتيبها وتباعدها النسبي؛ ما يكتمل في وقته لا يُمسّ."""
    limit = max(float(seconds) - float(drop) - max(float(reserve), 0.0), 0.0)
    last = max(times) if times else 0.0
    if last <= limit or last <= 0:
        return list(times)
    return [t * limit / last for t in times]


def _tempo(cfg, *, question=False) -> str:
    """سرعة صوت الراوي (ملاحظة صاحب المشروع 16/11: القراءة بطيئة): atempo يسرّع بلا تغيير طبقة الصوت، ويُطبَّق على ملف كل
    جملة قبل قياس مدتها فتتبعه كل التوقيتات (نزول الكلمات والمشاهد). في ffmpeg لا عند المزوّد كي يستوي ElevenLabs وGoogle.
    1 ← لا فلتر (الأمر كما كان)."""
    speed = float(cfg.path("reel.tts.speed", 1) or 1)
    if question:
        speed = min(speed, 1.10)
    return "" if abs(speed - 1) < 1e-6 else f"atempo={speed:g},"


def scene_seconds(body: float, tail: float, lead: float) -> float:
    """مدة مشهد صوتي: مدة كلامه + tail + lead. دالة واحدة يقرؤها _timed_scene وحساب مدة الراوي الكلية قبل التركيب (خطة حركة
    الخلفية تحتاجها قبل رسم أي مشهد) فلا تنحرف نسختان من الصيغة (Issue #1447)."""
    return body + (tail if tail > 0 else 0.0) + (lead if lead > 0 else 0.0)


def speech_tail(cfg, tail: float) -> float:
    """ذيل مشهد يتكلم فيه الراوي بعد آخر جملة (ريل a69df7faf228، 9/12): «الكنيست» آخر كلمة في جملة الراوي لم تكتمل حتى ظهرت النافذة
    التالية، لأن مشهد الراوي بلا ذيل (0) وصمت آخر الجملة (reel.tts.sentence_silence) يساوي مدة الانتقال نفسها، فيبدأ التلاشي إلى
    المشهد التالي (صورةً وصوتًا acrossfade) لحظة انتهاء الكلمة الأخيرة أو قبلها. القاعدة لكل مشهد صوتي (الهوك والراوي وبطاقة السؤال):
    بين آخر صوت ومطلع الانتقال reel.render.speech_hold ثانية على الأقل. 0 ← الذيل كما مُرِّر (السلوك القديم)."""
    hold = float(cfg.path("reel.render.speech_hold", 0) or 0)
    if hold <= 0:
        return tail
    silence = float(cfg.path("reel.tts.sentence_silence", 0.35) or 0)
    return max(float(tail or 0), transition_seconds(cfg) + hold - silence)


def _still_bg_prefix(fps) -> str:
    """سابقة سلسلة الفلتر لصورة خلفية كبيرة (4096×2150) تُدخل بـ-i مرة واحدة: loop يكرّر إطارها المفكوك، وsetpts يعيد الزمن
    إلى زمن المشهد فيبقى t في crop صحيحًا. -loop 1 على PNG كبيرة يعيد فك ضغطها كل إطار (قيس: 30 ث بدل 4 ث لمقطع 11 ث)."""
    return f"[0:v]loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB,"


def _timed_scene(frames: list[tuple[Path, float]], audio: Path, out: Path, cfg, deps: Deps, tmp: Path, tail: float,
                 lead: float = 0.0, bg_png: Path | None = None, bg_start: float = 0.0,
                 bg_pan: tuple[float, float] = (0.0, 0.0), broll: list | None = None, bg_track: Path | None = None) -> float:
    """مشهد صوتي بإطارات متتابعة (جملة لكل إطار بمدتها الفعلية)؛ يعيد مدته.
    lead: صمت في أول الصوت يمتد معه الإطار الأول، كي لا تقع أول كلمة في التلاشي المتقاطع مع المشهد السابق.
    bg_png: خلفية الراوي تيار مستقل بمدة المشهد كاملة (Issue #1447، R5d1)؛ الإطارات PNG شفافة تُركَّب فوقه في الأمر نفسه.
    bg_start: زمن بداية المشهد التراكمي بين مشاهد الراوي فتتصل حركة الصورة ولا تقفز.
    bg_pan: (x0، السرعة) من pan_plan المشتركة بين مشاهد الراوي كلها؛ bg_png مُكبَّرة سلفًا إلى أبعاد تلك الخطة.
    broll: [{a, b, clip, cexpr}] لقطات الحدث (Issue #1452، R5d2) تُركَّب فوق تيار الصورة المتحركة في زمن جملتها (a..b داخل المشهد)
    ثم يأتي التظليل فالنص: اللقطة صامتة فلا يُخرَج صوتها، وsetpts يؤخرها إلى a كي تبدأ مع جملتها لا مع المشهد.
    bg_track: شريط الخلفية (خ1) يحل محل الصورة المتحركة ولقطاتها معًا (اللقطات مخبوزة فيه)، ويُقطع عند bg_start من الساعة."""
    rcfg = cfg.path("reel.render")
    frames = list(frames)
    total = scene_seconds(sum(d for _, d in frames), tail, lead)
    frames[-1] = (frames[-1][0], frames[-1][1] + tail)
    if lead > 0:
        frames[0] = (frames[0][0], frames[0][1] + lead)
    lst = tmp / (out.stem + "_frames.txt")
    body = "".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in frames) + f"file '{frames[-1][0]}'\n"
    lst.write_text(body, encoding="utf-8")
    if bg_png is not None or bg_track is not None:
        w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
        afilter = f"adelay={int(round(lead * 1000))}:all=1,apad" if lead > 0 else "apad"
        crop = _bg_crop(cfg, bg_pan, bg_start, bg_track)
        shade = _shade_filter(cfg, "narration_bg")
        extra: list[str] = []
        # الخرائط (over_shade) تُركَّب بعد التظليل: كحليّها وتدرّجها تحت النص مرسومان فيها، وتظليلها ثانية يطفئ ألوانها
        under = [bl for bl in broll or [] if not bl.get("over_shade")]
        over = [bl for bl in broll or [] if bl.get("over_shade")]
        if under or over:
            vg = crop + "[p0];"
            for j, bl in enumerate(under + over):
                extra += ["-i", str(bl["clip"])]
                a, b = _fmt(bl["a"]), _fmt(bl["b"])
                vg += f"[{3 + j}:v]{bl['cexpr']},scale={w}:{h},fps={fps},setpts=PTS-STARTPTS+{a}/TB[c{j}];"
                if j == len(under):
                    vg += f"[p{j}]{shade}[p{j}s];"
                src = f"p{j}s" if j == len(under) else f"p{j}"
                vg += f"[{src}][c{j}]overlay=0:0:enable='between(t,{a},{b})'[p{j + 1}];"
            n = len(under) + len(over)
            vg += (f"[p{n}]{shade},fps={fps}[b];" if not over else f"[p{n}]fps={fps}[b];")
        else:
            vg = f"{crop},{shade},fps={fps}[b];"
        vg += f"[1:v]fps={fps},format=rgba[t];[b][t]overlay=0:0:shortest=1,format=yuv420p[v];[2:a]{afilter}[a]"
        deps.run(_base(*_bg_input(bg_png, bg_track, bg_start), "-f", "concat", "-safe", "0", "-i", str(lst),
                       "-i", str(audio), *extra, "-filter_complex", vg, "-map", "[v]", "-map", "[a]", "-t", _fmt(total),
                       *_enc(rcfg), str(out)))
        return total
    deps.run(_base("-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio), "-vf",
                   f"fps={rcfg['fps']},format=yuv420p", "-af",
                   f"adelay={int(round(lead * 1000))}:all=1,apad" if lead > 0 else "apad", "-t", _fmt(total), *_enc(rcfg), str(out)))
    return total


def _still_scene(png: Path, seconds: float, out: Path, cfg, deps: Deps) -> float:
    """مشهد صامت بصورة ثابتة (العنوان والختام)."""
    rcfg = cfg.path("reel.render")
    deps.run(_base("-loop", "1", "-framerate", str(rcfg["fps"]), "-i", str(png), "-f", "lavfi", "-i",
                   f"anullsrc=r={rcfg.get('audio_rate', 48000)}:cl=stereo", "-t", _fmt(seconds), "-vf",
                   "format=yuv420p", *_enc(rcfg), str(out)))
    return seconds


# ───────────────────── تحديد المتكلم بالرؤية (Issue #1431، R5b2) ─────────────────────

PICK_SPEAKER_TOOL = {
    "name": "pick_speaker",
    "description": "يعيد لكل لقطة رقم المستطيل الذي يحيط بالمتكلم (0 إن لم يتضح) وأرقام ما هو أرشيفي أو خارج الحوار",
    "input_schema": {"type": "object", "properties": {"frames": {"type": "array", "items": {
        "type": "object",
        "properties": {"speaker": {"type": "integer"}, "archive": {"type": "array", "items": {"type": "integer"}},
                       "reason": {"type": "string"}},
        "required": ["speaker", "archive", "reason"]}}}, "required": ["frames"]},
}
_BOX_COLORS = [(230, 25, 75), (0, 130, 200), (60, 180, 75), (245, 130, 48), (145, 30, 180), (0, 200, 200)]


def annotated_jpeg(img, tracks: list, cfg) -> bytes:
    """لقطة كاملة بمستطيل ملوّن ورقم كبير لكل مسار عند وسيط موضعه وحجمه (الرقم بترتيب tracks)، مصغَّرة إلى عرض max_width
    بصيغة JPEG. الرسم قبل التصغير كي تبقى إحداثيات المسارات بدقة المصدر."""
    import io

    from PIL import ImageDraw, ImageFont
    vcfg = cfg.path("reel.render.speaker.vision") or {}
    img = img.convert("RGB").copy()
    draw = ImageDraw.Draw(img)
    for n, t in enumerate(tracks, 1):
        x, y, w, h = (float(v) for v in t["box"])
        color = _BOX_COLORS[(n - 1) % len(_BOX_COLORS)]
        draw.rectangle([x, y, x + w, y + h], outline=color, width=max(3, int(img.width * 0.005)))
        size = max(24, int(h * 0.4))
        try:
            font = ImageFont.load_default(size)
        except TypeError:   # Pillow قديم بلا حجم للخط الافتراضي
            font = ImageFont.load_default()
        # الرقم على خلفية بلون المستطيل فوق زاويته كي يُقرأ فوق أي لقطة
        tw = draw.textlength(str(n), font=font)
        draw.rectangle([x, y, x + tw + 12, y + size + 8], fill=color)
        draw.text((x + 6, y + 2), str(n), fill=(255, 255, 255), font=font)
    width = int(vcfg.get("max_width", 1280))
    if img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _pick_jpegs(clip, tracks: list, cfg) -> list[bytes]:
    """لقطات كاملة عند نِسب مدة المقطع عليها مستطيلات المسارات؛ يرفع إن تعذّر استخراج لقطة."""
    import io
    vcfg = cfg.path("reel.render.speaker.vision") or {}
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    out = []
    for f in vcfg.get("frames", [0.25, 0.5, 0.75]):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * float(f):.2f}", "-i", str(clip),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60).stdout
        if not raw:
            raise RuntimeError("تعذّر استخراج لقطة")
        out.append(annotated_jpeg(Image.open(io.BytesIO(raw)), tracks, cfg))
    return out


def call_pick_speaker_model(jpegs: list[bytes], scene: dict, cfg, client=None) -> list[dict]:
    """نداء واحد بكل اللقطات وأداة إجبارية pick_speaker ← قائمة نتائج بعدد اللقطات. الرفض أو ردّ غير صالح يرفع."""
    import base64

    from . import llm
    vcfg = cfg.path("reel.render.speaker.vision") or {}
    if client is None:
        from anthropic import Anthropic

        from .config import env
        client = Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(b).decode("ascii")}} for b in jpegs]
    info = [f"الكلام: {scene.get('quote_arabic', '')}"]
    if scene.get("speaker_name"):
        info.append(f"اسم المتحدث: {scene['speaker_name']}")
    if scene.get("channel_display"):
        info.append(f"القناة: {scene['channel_display']}")
    info.append(f"اللقطات {len(jpegs)} بالترتيب؛ أعد نتيجة واحدة لكل لقطة.")
    content.append({"type": "text", "text": "\n".join(info)})
    resp = llm.create(client, cfg=cfg, model=vcfg.get("model", "haiku"), max_tokens=int(vcfg.get("max_tokens", 500)),
                      system=vcfg.get("system", ""), tools=[PICK_SPEAKER_TOOL],
                      tool_choice={"type": "tool", "name": PICK_SPEAKER_TOOL["name"]},
                      messages=[{"role": "user", "content": content}])
    if getattr(resp, "stop_reason", "") == "refusal":
        raise RuntimeError("رفض النموذج تحديد المتكلم")
    for b in getattr(resp, "content", None) or []:
        if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == PICK_SPEAKER_TOOL["name"]:
            frames = (getattr(b, "input", None) or {}).get("frames")
            if isinstance(frames, list) and frames and all(isinstance(f, dict) for f in frames):
                return frames
    raise ValueError("ردّ غير صالح من محدِّد المتكلم")


def _real_pick_speaker(clip, tracks: list, scene: dict, cfg) -> list[dict]:
    return call_pick_speaker_model(_pick_jpegs(clip, tracks, cfg), scene, cfg)


def resolve_speaker_pick(frames: list, n_tracks: int) -> dict:
    """القبول (دالة نقية): الرقم نفسه غير 0 في لقطتين فأكثر ضمن 1..n_tracks. {pick (0 إن لم يُقبل), agree, archive}"""
    counts: dict[int, int] = {}
    archive: set[int] = set()
    for f in frames:
        if not isinstance(f, dict):
            continue
        try:
            s = int(f.get("speaker") or 0)
        except (TypeError, ValueError):
            s = 0
        if 1 <= s <= n_tracks:
            counts[s] = counts.get(s, 0) + 1
        for a in f.get("archive") or []:
            if isinstance(a, int) and not isinstance(a, bool):
                archive.add(a)
    best = max(counts.items(), key=lambda kv: kv[1]) if counts else (0, 0)
    return {"pick": best[0] if best[1] >= 2 else 0, "agree": best[1], "archive": sorted(archive)}


SPEAKER_SOURCES = ("speaker", "speaker_vision", "speaker_motion_override", "speaker_combined")


def motion_override(tracks: list, pick: int, cfg) -> int:
    """(Issue #1434، دالة نقية) رقم المسار (1-based) الذي يغلب اختيار الرؤية، أو 0: مسار آخر فمه وإيماؤه معًا ≥ override_margin ×
    المختار. الرؤية أخطأت مقدّمًا يحرك يديه عدّته أرشيفًا، وحركة الفم وحدها خدعتها لقطات أرشيفية؛ فلا يغلبها إلا الاثنان معًا."""
    m = float(cfg.path("reel.render.speaker.override_margin", 1.25))
    chosen = tracks[pick - 1]
    best = 0
    for i, t in enumerate(tracks, 1):
        if i == pick:
            continue
        if (t["score"] >= m * chosen["score"] and t.get("gesture", 0) >= m * chosen.get("gesture", 0)
                and (t["score"] > chosen["score"] or t.get("gesture", 0) > chosen.get("gesture", 0))
                and (not best or t["score"] > tracks[best - 1]["score"])):
            best = i
    return best


def combined_pick(tracks: list, cfg) -> int:
    """(Issue #1434، دالة نقية) رقم المسار (1-based) بالدرجة المركّبة = فم/أعلى_فم + إيماء/أعلى_إيماء + center_weight × القرب من
    الوسط، أو 0 إن لم يحسم: يلزم فم الأعلى ≥ talk_min ودرجته ≥ combined_margin × الثاني."""
    sc = cfg.path("reel.render.speaker") or {}
    top_m = max((t["score"] for t in tracks), default=0.0)
    top_g = max((t.get("gesture", 0.0) for t in tracks), default=0.0)
    cw = float(sc.get("center_weight", 0.5))
    comp = [(t["score"] / top_m if top_m > 0 else 0.0) + (t.get("gesture", 0.0) / top_g if top_g > 0 else 0.0)
            + cw * t.get("centrality", 0.0) for t in tracks]
    order = sorted(range(len(tracks)), key=lambda i: -comp[i])
    best = order[0]
    if tracks[best]["score"] < float(sc.get("talk_min", 0.3)):
        return 0
    if len(order) > 1 and comp[best] < float(sc.get("combined_margin", 1.15)) * comp[order[1]]:
        return 0
    return best + 1


def _speaker_crop(clip: dict, cfg, deps: Deps, scene: dict | None = None) -> tuple[dict | None, dict]:
    """(نافذة تتوسّط الوجه المتكلم أو None، بيانات للشفافية). الترتيب: الرؤية حين يوجد مساران صالحان فأكثر، ثم حركة الفم بشرط
    التفوق، وإلا None فيبقى أكبر وجه (لا حقن، لا مسارات، غير محسوم، أو عطل). البيانات {tracks, vision?} حين تعدّد الوجوه.
    النافذة تحمل path (مواضع المتكلم لقطةً لقطة، camera_samples) لتبني منها camera_keys حركةَ القصّ (ريل 1913)."""
    meta: dict = {}
    if getattr(deps, "face_tracks", None) is None:
        return None, meta
    try:
        got = deps.face_tracks(clip["file"], cfg)
        if not got:
            return None, meta
        sw, sh, frames, boxes = got[:4]
        extra = got[4] if len(got) > 4 and isinstance(got[4], dict) else {}
        embs, cuts = extra.get("embeddings"), list(extra.get("cuts") or [])

        meta["cuts"] = cuts

        def follow_path(path):
            # الهوية قبل الموضع (ريل c28aa5d5bfea)؛ إحصاؤها ولحظات القطع تُحفظ للمراجعة
            got_path, stats = identity_samples(path, boxes, embs, cfg)
            meta["identity"], meta["cuts"] = stats, cuts
            return got_path
        res = speaker_track(frames, boxes, cfg)
        tracks = res.get("track_list") or []
        if res["tracks"] >= 2:
            meta["tracks"] = res["tracks"]
        redo = clip.get("crop_redo")
        if redo in ("face", "wide"):
            # إعادة بعد غياب الوجه (ريل dba53e5c1da3): منطق المتكلم أخطأ فأكبر وجه
            return None, meta
        attempted = False
        if (len(tracks) >= 2 and cfg.path("reel.render.speaker.vision.enabled", False)
                and getattr(deps, "pick_speaker", None) is not None):
            attempted = True
            try:
                voted = deps.pick_speaker(clip["file"], tracks, scene or {}, cfg)
                if isinstance(voted, list) and voted:
                    vis = resolve_speaker_pick(voted, len(tracks))
                    meta["vision"] = vis
                    if vis["pick"]:
                        over = 0 if redo == "vision" else motion_override(tracks, vis["pick"], cfg)
                        if over:
                            # حركة جسدية صريحة (فم وإيماء) تغلب الرؤية (Issue #1434)
                            vis["overridden_by"] = over
                        chosen = tracks[(over or vis["pick"]) - 1]
                        win = crop_window(int(sw), int(sh), [chosen["center"]], "face")
                        return {**win, "source": "speaker_motion_override" if over else "speaker_vision",
                                "speaker_score": round(float(chosen["score"]), 2), "tracks": res["tracks"],
                                "path": follow_path(chosen.get("path"))}, meta
            except Exception as exc:  # noqa: BLE001 -- الرؤية تحسين: العطل ← الفم واليدان والموقع
                log.warning("تعذّر تحديد المتكلم بالرؤية فالدرجة المركّبة: %s", str(exc)[:100])
        if attempted:
            # الرؤية لم تحسم (0 أو اختلاف أو عطل أو رفض) ← فم ويدان وقرب من الوسط (Issue #1434)
            pick = combined_pick(tracks, cfg)
            if not pick:
                return None, meta
            chosen = tracks[pick - 1]
            win = crop_window(int(sw), int(sh), [chosen["center"]], "face")
            return {**win, "source": "speaker_combined", "speaker_score": round(float(chosen["score"]), 2),
                    "tracks": res["tracks"], "path": follow_path(chosen.get("path"))}, meta
        if res["source"] != "speaker":
            if not res["tracks"] and cfg.path("reel.render.crop.follow.fragmented", False):
                # ريل 7617fa79a76f (22/11): القناة قطعت بين لقطة قريبة لترامب ولقطة عامة ولقطة متوسطة هو فيها على يسارها، فانقسم وجهه
                # ثلاثة مسارات لم يبلغ أيٌّ منها min_presence، فلم يُحسم متكلم ولم يُحفظ مسار، فبقيت النافذة ثابتة على وسيط أكبر وجه
                # في ثلاث لقطات (على يمين الصورة) ووجهه خارجها ثماني ثوانٍ. لا حكم بالمتكلم هنا، لكن اللقطات التي فيها وجه واحد
                # (camera_samples بلا مسار) تكفي لتتبع النافذة له وتقفز مع كل قطع؛ لقطة بوجهين تُهمل فلا تخمين
                meta["path"], meta["cuts"] = camera_samples([], boxes), cuts
                meta["fragmented"] = True
            return None, meta
        win = crop_window(int(sw), int(sh), [res["center"]], "face")
        return {**win, "source": "speaker", "speaker_score": round(float(res["speaker_score"]), 2), "tracks": res["tracks"],
                "path": follow_path(res.get("path"))}, meta
    except Exception as exc:  # noqa: BLE001 -- اختيار المتكلم تحسين: العطل ← السلوك الحالي
        log.warning("تعذّر اختيار الوجه المتكلم فأكبر وجه: %s", str(exc)[:100])
        return None, meta


def _crop_for(clip: dict, cfg, deps: Deps, scene: dict | None = None) -> dict:
    """نافذة الاقتطاع الثابتة للمقطع: الوجه المتكلم إن حُسم، وإلا أكبر وجه. تعذّر الكشف أو قراءة المقطع ← المنتصف بتعبير
    ffmpeg نفسه."""
    ccfg = cfg.path("reel.render.crop") or {}
    mode = ccfg.get("mode", "face")
    try:
        if mode != "face":
            raise RuntimeError("mode=center")
        picked, meta = _speaker_crop(clip, cfg, deps, scene)
        if picked is not None:
            return {**picked, **meta}
        sw, sh, centers = deps.faces(clip["file"], shown_fractions(clip, list(ccfg.get("samples", [0.2, 0.5, 0.8])), cfg))
        if meta.get("path"):
            # مسار الوجه الوحيد (المسارات المقطّعة) يغلب وسيط أكبر وجه: النافذة تبدأ حيث هو أول المقطع المعروض (قضية 2007:
            # أول لقطة في المسار كانت قبل القطع، خارج المعروض، على وجه آخر)
            shown = _follow_samples(clip, meta["path"], cfg)
            centers = [shown[0][1] if shown else meta["path"][0][1]]
        return {**crop_window(int(sw), int(sh), centers, mode), **meta}
    except Exception as exc:  # noqa: BLE001 -- الكشف تحسين لا شرط
        if mode == "face":
            log.warning("تعذّر كشف الوجه فنافذة المنتصف: %s", str(exc)[:100])
        return {"w": None, "h": None, "x": None, "source": "center"}


def _prepare_crop(clip: dict, cfg, deps: Deps, scene: dict | None, notes: list | None) -> dict:
    """نافذة الاقتطاع (_crop_for) وسجلّها clip["crop"] وسطر تحديد المتكلم لمقطع تعدّدت وجوهه؛ مشتركة بين مشهد المقطع الكامل
    ولوحة الإجابات (P2c-1) كي يبقى ما يُحفظ للمراجعة واحدًا."""
    crop = _crop_for(clip, cfg, deps, scene)
    clip["crop"] = {"x": crop["x"], "source": crop["source"],
                    **({"speaker_score": crop["speaker_score"], "tracks": crop["tracks"]}
                       if crop["source"] in SPEAKER_SOURCES else {}),
                    **({"tracks": crop["tracks"]} if "tracks" in crop and crop["source"] not in SPEAKER_SOURCES else {}),
                    **({"vision": crop["vision"]} if "vision" in crop else {}),
                    **({"fragmented": True} if crop.get("fragmented") else {}),
                    **({"quote_sync": clip["quote_sync"]} if clip.get("quote_sync") else {}),
                    **({"quote_mode": clip["quote_mode"]} if clip.get("quote_mode") else {}),
                    **({"gate": clip["gate"]} if clip.get("gate") else {}),
                    **({"exact": clip["exact"]} if clip.get("exact") else {})}
    if notes is not None and int(crop.get("tracks") or 0) >= 2:
        # سطر لكل مقطع تعدّدت وجوهه يبيّن بأي طريقة حُسم المتكلم، فيراجع صاحب المشروع القرار دون فتح الملف
        t = cfg.path("reel.render.texts")
        how = {"speaker_vision": t["speaker_how_vision"], "speaker": t["speaker_how_motion"],
               "speaker_motion_override": t["speaker_how_override"],
               "speaker_combined": t["speaker_how_combined"]}.get(crop["source"], t["speaker_how_face"])
        notes.append(t["comment_speaker_pick"].format(channel=(scene or {}).get("channel_display", ""), n=crop["tracks"], how=how))
    return crop


def _split_screen_filter(w: int, h: int, cfg) -> str:
    """احتفظ بحواف البث كاملة حتى لا يخرج المتحدث الجانبي من النافذة."""
    color = cfg.path("brand.primary_color").lstrip("#")
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x{color},setsar=1")


def _clip_scene(clip: dict, overlays: tuple[Path, Path], out: Path, cfg, deps: Deps, scene: dict | None = None,
                notes: list | None = None, qframes: list | None = None) -> float:
    """المقطع يملأ الشاشة الرأسية باقتطاع ثابت (يتبع الوجه)، ثم الطبقة الثابتة، ثم طبقة الشريط تدخل من اليمين
    بتباطؤ في آخر الحركة: x = W×(1−p)^3 مع p من 0 إلى 1 خلال slide_seconds بعد انتهاء الانتقال (قبلها خارج الشاشة)."""
    rcfg = cfg.path("reel.render")
    w, h = rcfg["width"], rcfg["height"]
    crop = None if clip.get("split_screen") else _prepare_crop(clip, cfg, deps, scene, notes)
    if crop is None:
        clip["crop"] = {"source": "split_screen"}
        cexpr = _mixed_screen_filter(w, h, clip.get("speaker_shots") or [], cfg)
    elif crop["x"] is None:      # أبعاد المصدر مجهولة: المنتصف بتعبير يحسبه ffmpeg
        cexpr = "crop=ih*9/16:ih:(iw-ih*9/16)/2:0"
        clip["crop"]["x"] = "center"
    else:
        cexpr = f"crop={crop['w']}:{crop['h']}:{crop['x']}:0"
    if crop is not None and scene is not None and cfg.path("reel.render.band.cover") not in (True, False):
        # الغطاء والشريط المعتم فقط حين في أسفل المقطع شريط أخبار أو لافتة (Issue #1408)؛ القرار يُحفظ للمراجعة
        cover = detect_cover(clip["file"], crop["x"], crop["w"], cfg, deps.frames)
        # Q3: حكم النموذج على بداية الرسوم يجعل الغطاء المعتم القائم يخفي الشريط ولو فاته الكاشف (v1 بلا قصّ جديد)
        lg = lower_graphics(clip["file"], cfg, deps, detected=cover, key=clip.get("video_id"),
                            channel=scene.get("channel_display", ""), notes=notes)
        if lg["source"] in ("model", "fallback"):
            clip["crop"]["lower_graphics"] = lg
            cover = cover or lg["top"] < 1
        clip["crop"]["cover"] = cover
        overlays = tuple(_save(im, Path(ov).with_name(Path(ov).stem + "_auto.png"))
                         for im, ov in zip(frame_clip_layers(cfg, scene, cover=cover, quote=qframes is None and not clip.get("audio_only")), overlays))
    slide = float(cfg.path("reel.render.band.slide_seconds", 0) or 0)
    if slide > 0:
        pos = f"x='W*pow(1-min(max((t-{_fmt(transition_seconds(cfg))})/{_fmt(slide)},0),1),3)':y=0"
    else:
        pos = "0:0"
    loops = [x for ov in overlays for x in ("-loop", "1", "-framerate", str(rcfg["fps"]), "-i", str(ov))]
    if qframes:
        # الترجمة تيار حالات (concat بمدد الحالات) بين الطبقة الثابتة وطبقة الشريط، في موضع الصندوق القديم نفسه
        lst = out.with_name(out.stem + "_quote.txt")
        lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in qframes)
                       + f"file '{qframes[-1][0]}'\n", encoding="utf-8")
        loops += ["-f", "concat", "-safe", "0", "-i", str(lst)]
        graph = (f"[0:v]{_video_prefix(clip)}{cexpr},scale={w}:{h}[v0];"
                 f"[v0][1:v]overlay=0:0:shortest=1[v1];"
                 f"[3:v]fps={rcfg['fps']},format=rgba[q];"
                 f"[v1][q]overlay=0:0:shortest=1[v2];"
                 f"[v2][2:v]overlay={pos}:shortest=1,fps={rcfg['fps']},format=yuv420p[v]")
    else:
        graph = (f"[0:v]{_video_prefix(clip)}{cexpr},scale={w}:{h}[v0];"
                 f"[v0][1:v]overlay=0:0:shortest=1[v1];"
                 f"[v1][2:v]overlay={pos}:shortest=1,fps={rcfg['fps']},format=yuv420p[v]")
    # صوت المقطع من مدخل مستقل عن صورته (_audio_input، تشغيلة 172)
    a_in, amap = ([], "0:a:0") if not separate_audio(cfg) else (["-i", str(clip["file"])], f"{1 + loops.count('-i')}:a:0")
    deps.run(_base("-i", str(clip["file"]), *loops, *a_in,
                   "-filter_complex", graph, "-map", "[v]", "-map", amap, "-af",
                   f"aresample={rcfg.get('audio_rate', 48000)},aformat=channel_layouts=stereo,{_audio_prefix(clip)}{_gate_filter(clip, cfg)}{_loudnorm(cfg)}",
                   "-t", _fmt(clip["seconds"]), *_enc(rcfg), str(out)))
    return clip["seconds"]


def _trimmed_logo(cfg, tmp: Path) -> Path:
    src = imaging.find_logo(cfg.path("brand.logo"))
    if src is None:
        raise RuntimeError("الشعار غير موجود")
    img = Image.open(src).convert("RGBA")
    bbox = img.getchannel("A").getbbox()
    if bbox:
        img = img.crop(bbox)
    return _save(img, tmp / "logo_trimmed.png")


def transition_seconds(cfg) -> float:
    """مدة الانتقال الفعلية: 0 تعني بلا انتقال. تُخفَّض إلى min(lead_seconds، clip_tail_seconds) − 0.1 إن بلغتهما،
    لأن المقطع يبدأ قبل كلامه بـlead وينتهي بعده بـtail فلا يقع كلام في التلاشي إلا إن تجاوزته المدة."""
    seconds = float(cfg.path("reel.render.transition.seconds", 0) or 0)
    if seconds <= 0:
        return 0.0
    cap = min(float(cfg.path("reel.script.lead_seconds", 1)), float(cfg.path("reel.script.clip_tail_seconds", 1.0)))
    if seconds >= cap:
        reduced = round(cap - 0.1, 3)
        log.warning("مدة الانتقال %s تبلغ حدّ المقطع %s فخُفّضت إلى %s", seconds, cap, reduced)
        return reduced
    return seconds


def quote_word_times(n_words: int, clip_seconds: float, segments: list, start_offset: float, cfg,
                     visible_end: float | None = None) -> list[float]:
    """زمن ظهور كل كلمة عربية من ترجمة كلام المتحدث داخل المقطع (Issue #1592، R5h). النص المجلوب يعطي منحنى تقدّم الكلام
    لا كلماته: كلمات كل مقطع موزّعة بالتساوي على مدته (حتى بداية التالي، والأخير حتى نهاية النافذة)، والكلمة k من n تظهر
    عند أول زمن يبلغ فيه التقدّم k/n؛ فيتبع النص سرعة المتحدث ووقفاته ولو كان كلامه بلغة أخرى. بلا مقاطع (نافذة تقريبية أو
    تعذّر الجلب) أو بلا كلمات فيها: توزيع متساوٍ من quote.lead إلى clip_seconds − quote.tail. لا كلمة قبل نهاية الانتقال،
    والأزمنة متزايدة وكلها ≤ clip_seconds − 0.1."""
    if n_words <= 0:
        return []
    trans = transition_seconds(cfg)
    hi = max(clip_seconds - 0.1, trans)
    # R14: آخر كلمة تظهر قبل أن تختفي الترجمة بـquote.min_visible على الأقل. في اللوحة تختفي الطبقات عند بدء عودة الإطار (pop.shrink)
    # لا عند نهاية المقطع، فكان سطر أخير بتوقيت متأخر («…المحادثات ستستمر.») يقع بعد اختفائها فلا يُرى
    min_vis = float(cfg.path("reel.render.quote.min_visible", 0.0) or 0.0)
    end = clip_seconds if visible_end is None else min(float(visible_end), clip_seconds)
    if min_vis > 0:
        hi = max(min(hi, end - min_vis), trans)
    lo = trans
    step = 0.04
    spans: list[tuple[float, float, int]] = []
    ordered = sorted(((float(s) - start_offset, str(t)) for s, t in segments or []), key=lambda x: x[0])
    for k, (st, text) in enumerate(ordered):
        en = ordered[k + 1][0] if k + 1 < len(ordered) else clip_seconds
        a, b = max(st, 0.0), min(en, clip_seconds)
        words = len(text.split())
        if b <= a or en <= st or words == 0:
            continue
        # الكلمات موزّعة على المقطع كله، فالجزء المقتطع بالنافذة يحمل حصته بنسبة التداخل
        spans.append((a, b, words * (b - a) / (en - st)))
    total = sum(w for _, _, w in spans)
    if total <= 0:
        qlead = float(cfg.path("reel.render.quote.lead", 0.3))
        qtail = float(cfg.path("reel.render.quote.tail", 0.4))
        start, end = max(qlead, trans), max(clip_seconds - qtail, max(qlead, trans))
        times = [start + (end - start) * k / n_words for k in range(n_words)]
    else:
        times = []
        for k in range(1, n_words + 1):
            need, acc, t = total * k / n_words, 0.0, spans[-1][1]
            for a, b, w in spans:
                if acc + w >= need - 1e-9:
                    t = a + (b - a) * ((need - acc) / w if w else 1.0)
                    break
                acc += w
            times.append(t)
    out: list[float] = []
    for t in times:
        t = max(t, lo, (out[-1] + step) if out else lo)
        out.append(t)
    for k in range(len(out) - 1, -1, -1):      # تحديد الأعلى من الآخر مع بقاء التزايد
        cap = hi if k == len(out) - 1 else out[k + 1] - step
        out[k] = min(out[k], cap)
    return out


def _narration_frames(parts: list[tuple[str, float]], i: int, cfg, tmp: Path, lead: float,
                      bg: dict | None = None, map_sentences: set | None = None,
                      cast: dict | None = None, end_reserve: float = 0.0) -> list[tuple[Path, float]]:
    """إطارات مشهد الراوي، ومع cast ({رقم الجملة: [قطع]}) يُرسم أشخاص الكاريكاتير صفًّا تحت نص جملتهم (قضية 2013).
    end_reserve: ثواني آخر المشهد التي يأكلها الانتقال إلى ما بعده، فيكتمل فيها نزول آخر كلمة قبلها (قضية 2044)."""
    if not cast:
        return _narration_frames_plain(parts, i, cfg, tmp, lead, bg, map_sentences, end_reserve=end_reserve)
    from . import reel_cartoon, reel_figures
    on_name = bool((reel_cartoon.ccfg(cfg).get("cast") or {}).get("enter_on_name", False))
    frames: list[tuple[Path, float]] = []
    for k, part in enumerate(parts):
        sub = _narration_frames_plain([part], i, cfg, tmp, lead if k == 0 else 0.0, bg, map_sentences and
                                      ({0} if k in map_sentences else set()), tag=f"{i}_{k}",
                                      end_reserve=end_reserve if k == len(parts) - 1 else 0.0)
        if cast.get(k):
            enters: dict = {}
            if on_name:
                # قضية 2020: الشخص يدخل عند نطق اسمه لا أول الجملة؛ من ظهر في الجملة السابقة يبقى بلا دخول جديد
                prev = {str(p["file"]) for p in cast.get(k - 1) or []}
                times = narration_word_times([part], lead if k == 0 else 0.0, cfg)
                for p in cast[k]:
                    if str(p["file"]) in prev or (k == 0 and p.get("from_hook")):
                        continue   # قضية 2027: من يواصل من الهوك على الشاشة أصلًا فلا دخول له
                    j = reel_figures.mention_index(p.get("person_ar", ""), part[0], cfg)
                    enters[str(p["file"])] = times[j] if j is not None and j < len(times) else (lead if k == 0 else 0.0)
            sub = _overlay_cast(sub, cast[k], cfg, tmp, f"{i}_{k}", enters)
        frames += sub
    return frames


def _overlay_cast(frames: list[tuple[Path, float]], pieces: list[dict], cfg, tmp: Path, tag: str,
                  enters: dict | None = None) -> list[tuple[Path, float]]:
    """يضيف أشخاص الكاريكاتير إلى إطارات جملة: من له box (موضعه في الهوك، قضية 2020) فيه، والباقي صفًّا في الحزام من أسفل نصها
    (حدّ حبر آخر إطار، فيه الجملة كاملة) إلى cast.bottom بلا تداخل (reel_cartoon.row_layout). enters {ملف القطعة: ثانية} يُدخل الشخص
    من أسفل الشاشة عند تلك الثانية من الجملة بانزلاق enter_pos (قبلها لا يُرى)، ومن ليس فيها ثابت من أولها. الرسم تحت النص حين
    تكون الإطارات شفافة. حزام أقصر من cast.min_height (لمن لا box له) أو عطل ← الإطارات كما هي."""
    import math

    from PIL import Image, ImageChops

    from . import reel_cartoon
    enters = enters or {}
    try:
        k = reel_cartoon.ccfg(cfg).get("cast") or {}
        w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
        loose = [p for p in pieces if not p.get("box")]
        boxes: dict = {str(p["file"]): tuple(p["box"]) for p in pieces if p.get("box")}
        if loose:
            last = Image.open(frames[-1][0])
            if last.mode == "RGBA":
                box = last.getchannel("A").getbbox()
            else:
                navy = Image.new("RGB", last.size, imaging.hex_rgb(cfg.path("brand.primary_color")))
                box = ImageChops.difference(last.convert("RGB"), navy).getbbox()
            top = (box[3] if box else int(h * 0.5)) + int(k.get("text_gap", 40))
            bottom = int(float(k.get("bottom", 0.8)) * h)
            if bottom - top < int(k.get("min_height", 200)):
                loose = []
            else:
                imgs0 = [Image.open(p["file"]).size for p in loose]
                for p, bx in zip(loose, reel_cartoon.row_layout(imgs0, (top, bottom), cfg, w)):
                    boxes[str(p["file"])] = bx
        drawn = [p for p in pieces if str(p["file"]) in boxes]
        if not drawn:
            return frames
        tiles = {str(p["file"]): Image.open(p["file"]).convert("RGBA").resize(
            (int(boxes[str(p["file"])][2]), int(boxes[str(p["file"])][3])), Image.LANCZOS) for p in drawn}
        fps = max(int(k.get("anim_fps", 15)), 1)
        dur = max(float(reel_cartoon.ccfg(cfg).get("enter_seconds", 0.7)), 0.01)
        total = sum(d for _, d in frames)
        cuts = {0.0}
        acc = 0.0
        for _, d in frames:
            acc += d
            cuts.add(round(acc, 4))
        for te in enters.values():
            for j in range(int(math.ceil(dur * fps)) + 1):
                t = round(float(te) + j / fps, 4)
                if 0 <= t < total:
                    cuts.add(t)
        cuts = sorted(c for c in cuts if c <= total + 1e-6)

        def frame_at(t: float) -> tuple[int, Path]:
            acc = 0.0
            for n, (f, d) in enumerate(frames):
                if t < acc + d - 1e-6:
                    return n, f
                acc += d
            return len(frames) - 1, frames[-1][0]

        def ys_at(t: float) -> tuple:
            out = []
            for p in drawn:
                f = str(p["file"])
                x, y = int(boxes[f][0]), int(boxes[f][1])
                if f in enters:
                    te = float(enters[f])
                    if t < te:
                        out.append(None)
                        continue
                    y = int(round(enter_pos(t, h, y, te, cfg)))
                out.append((x, y))
            return tuple(out)
        done: dict = {}
        out: list[tuple[Path, float]] = []
        last_src = -1
        for a, b in zip(cuts, cuts[1:]):
            if b - a <= 1e-6:
                continue
            (src_n, f), pos = frame_at(a), ys_at(a)
            key = (str(f), pos)
            if key not in done:
                im = Image.open(f)
                layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                for p, xy in zip(drawn, pos):
                    if xy is not None:
                        if xy[1] < h:
                            # paste لا alpha_composite: القطعة الداخلة من أسفل الشاشة تقع خارج الطبقة جزئيًا فتُقصّ
                            layer.paste(tiles[str(p["file"])], xy, tiles[str(p["file"])])
                if im.mode == "RGBA":
                    # الرسم تحت النص: الإطار الشفاف (نص الراوي فوق تيار الخلفية) يُركَّب فوق طبقة الأشخاص
                    comp = Image.alpha_composite(layer, im)
                else:
                    comp = Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")
                done[key] = _save(comp, tmp / f"cast_{tag}_{len(done)}.png")
            # إطار لكل إطار مُدخل كما كان (المستدعي يعدّها)، وأجزاء الحركة داخل الإطار الواحد تُضمّ إن تطابقت
            if out and out[-1][0] == done[key] and last_src == src_n:
                out[-1] = (out[-1][0], out[-1][1] + (b - a))
            else:
                out.append((done[key], b - a))
            last_src = src_n
        return out or frames
    except Exception as exc:  # noqa: BLE001 -- الرسم إضافة: الجملة تبقى بنصها
        log.warning("تعذّر رسم أشخاص الكاريكاتير تحت الجملة: %s", str(exc)[:150])
        return frames


def _narration_frames_plain(parts: list[tuple[str, float]], i: int, cfg, tmp: Path, lead: float,
                            bg: dict | None = None, map_sentences: set | None = None,
                            tag: str | None = None, end_reserve: float = 0.0) -> list[tuple[Path, float]]:
    """إطارات مشهد الراوي. مع typewriter: خطوة لكل حرف (typewriter_steps) بمدة كلام الجملة = مدة صوتها − الصمت بعدها،
    ويبقى النص كاملًا خلال الصمت. بدونه: إطار كامل لكل جملة كما كان. أول إطار فارغ كي يقع صمت الانتقال بلا نص.
    tag يميّز أسماء الملفات حين تُبنى الجمل واحدة واحدة (cast)."""
    i = tag if tag is not None else i
    def bg_of(k):
        return {**bg, "map_layout": True} if bg is not None and k in (map_sentences or set()) else bg
    if not cfg.path("reel.render.typewriter.enabled", False):
        return [(_save(frame_narration(cfg, text, bg=bg_of(k)) if bg is not None else frame_narration(cfg, text),
                       tmp / f"nar_{i}_{k}.png"), dur) for k, (text, dur) in enumerate(parts)]
    silence = float(cfg.path("reel.tts.sentence_silence", 0.35))
    fps = float(cfg.path("reel.render.fps"))
    frames: list[tuple[Path, float]] = []
    mode = cfg.path("reel.render.reveal.mode", "lines")
    if mode == "words":
        # كلمةً كلمة بحركة العنوان والسؤال نفسها (words.drop/drop_px). قضية 2044: حدود المقاطع على وقفات الصوت (segment_spans)،
        # وآخر كلمة في كل مقطع يكتمل نزولها قبل تبدّله بـreveal.settle، وفي آخر مقطع من المشهد قبل التلاشي أيضًا (end_reserve)
        drop = float(cfg.path("reel.render.words.drop", 0.28))
        settle = float(cfg.path("reel.render.reveal.settle", 0) or 0)
        for k, (text, dur) in enumerate(parts):
            hold = min(silence, dur)
            bgk = bg_of(k)
            segs = narration_segments(cfg, text, bgk)
            counts = [_nonspace(s) for s in segs]
            spans = segment_spans(counts, dur - hold, _PAUSES.get((text, round(float(dur), 3)), []), cfg)
            for j, seg in enumerate(segs):
                start, speech_end = spans[j]
                span = speech_end - start
                seconds = (spans[j + 1][0] if j + 1 < len(segs) else dur) - start
                reserve = settle
                if k == len(parts) - 1 and j == len(segs) - 1:
                    reserve += end_reserve
                times = narration_seg_word_times(seg, span)
                if settle or end_reserve:
                    times = settle_word_times(times, seconds, drop, reserve)
                tiles = narration_word_layout(cfg, seg, bgk)
                base = None if bgk is not None else _Pen(cfg, None).img
                frames += _drop_frames(cfg, tiles, times[:len(tiles)], seconds, tmp, f"nar_{i}_{k}_{j}", base=base)
        return frames
    if mode == "lines":
        fade = float(cfg.path("reel.render.reveal.fade", 0.25))
        for k, (text, dur) in enumerate(parts):
            hold = min(silence, dur)
            bgk = bg_of(k)
            segs = narration_segments(cfg, text, bgk)
            counts = [_nonspace(s) for s in segs]
            for j, seg in enumerate(segs):
                lines = narration_lines(cfg, seg, bgk)
                span = (dur - hold) * counts[j] / (sum(counts) or 1)
                # آخر مقطع وحده يحمل صمت ما بعد الجملة؛ ما قبله يُمسح عند بدء التالي
                steps = reveal_steps([_nonspace(ln) for ln in lines], span, hold if j == len(segs) - 1 else 0.0, fps, fade)
                for m, (alphas, d) in enumerate(steps):
                    im = frame_narration_reveal(cfg, seg, alphas, bg=bgk)
                    frames.append((_save(im, tmp / f"nar_{i}_{k}_{j}_{m}.png"), d))
        return frames
    for k, (text, dur) in enumerate(parts):
        hold = min(silence, dur)
        steps = typewriter_steps(text, dur - hold, hold, fps)
        if k == 0 and lead > 0 and steps[0][0]:
            steps = [("", 0.0)] + steps    # lead يُضاف إلى هذه الخطوة الفارغة في _timed_scene
        for j, (prefix, d) in enumerate(steps):
            im = frame_narration_typed(cfg, text, prefix, bg=bg_of(k)) if bg is not None else frame_narration_typed(cfg, text, prefix)
            frames.append((_save(im, tmp / f"nar_{i}_{k}_{j}.png"), d))
    return frames


# ───────────────────── اسم المتحدث وصفته من شريط القناة (Issue #1427، R5b) ─────────────────────

CHYRON_TOOL = {
    "name": "read_lower_third",
    "description": "يعيد لكل لقطة ما هو مكتوب على الشاشة من اسم المتحدث وصفته، بالترتيب نفسه",
    "input_schema": {"type": "object", "properties": {"frames": {"type": "array", "items": {
        "type": "object",
        "properties": {"has_caption": {"type": "boolean"}, "name_original": {"type": "string"},
                       "name_arabic": {"type": "string"}, "role_original": {"type": "string"},
                       "role_arabic": {"type": "string"}, "is_presenter": {"type": "boolean"},
                       "name_kind": {"type": "string", "enum": ["person", "program", "channel", "other"]},
                       "name_is_speaker": {"type": "string", "enum": ["yes", "no", "unsure"]},
                       # R14: شريط تعريف بالشخص الظاهر أم عنوان خبر يذكر شخصًا يدور عنه الخبر (سي إن إن ترك: «عاصم منير في طهران»
                       # تحت المقدّم أحمد هاكان فظهر باسم عاصم منير)
                       "strap_kind": {"type": "string", "enum": ["name_strap", "headline", "none"]}},
        "required": ["has_caption", "name_original", "name_arabic", "role_original", "role_arabic", "is_presenter",
                     "name_kind", "name_is_speaker", "strap_kind"]}}},
        "required": ["frames"]},
}
_LATIN_CHARS = re.compile(r"[A-Za-z\u00C0-\u024F]")


def _chyron_jpegs(clip, cfg) -> list[bytes]:
    """لقطات كاملة غير مقتطعة عند نِسب مدة المقطع، مصغَّرة إلى عرض max_width بصيغة JPEG؛ يرفع إن تعذّر استخراج لقطة."""
    import io
    ccfg = cfg.path("reel.render.chyron") or {}
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    out = []
    for f in ccfg.get("frames", [0.25, 0.5, 0.75]):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * float(f):.2f}", "-i", str(clip),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60).stdout
        if not raw:
            raise RuntimeError("تعذّر استخراج لقطة")
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        width = int(ccfg.get("max_width", 1280))
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        out.append(buf.getvalue())
    return out


def call_chyron_model(jpegs: list[bytes], cfg, client=None) -> list[dict]:
    """نداء واحد بكل اللقطات وأداة إجبارية read_lower_third ← قائمة نتائج بعدد اللقطات. الرفض أو ردّ غير صالح يرفع."""
    import base64

    from . import llm
    ccfg = cfg.path("reel.render.chyron") or {}
    if client is None:
        from anthropic import Anthropic

        from .config import env
        client = Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(b).decode("ascii")}} for b in jpegs]
    content.append({"type": "text", "text": f"اللقطات {len(jpegs)} بالترتيب؛ أعد نتيجة واحدة لكل لقطة."})
    resp = llm.create(client, cfg=cfg, model=ccfg.get("model", "haiku"), max_tokens=int(ccfg.get("max_tokens", 600)),
                      system=ccfg.get("system", ""), tools=[CHYRON_TOOL],
                      tool_choice={"type": "tool", "name": CHYRON_TOOL["name"]},
                      messages=[{"role": "user", "content": content}])
    if getattr(resp, "stop_reason", "") == "refusal":
        raise RuntimeError("رفض النموذج قراءة اللقطات")
    for b in getattr(resp, "content", None) or []:
        if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == CHYRON_TOOL["name"]:
            frames = (getattr(b, "input", None) or {}).get("frames")
            if isinstance(frames, list) and frames and all(isinstance(f, dict) for f in frames):
                return frames
    raise ValueError("ردّ غير صالح من قارئ الشريط")


def _real_read_chyron(clip, cfg) -> list[dict]:
    return call_chyron_model(_chyron_jpegs(clip, cfg), cfg)


# ───────────────────── بداية رسوم القناة السفلية: يحكم نموذج يرى اللقطات (Issue #1646، Q3) ─────────────────────

LOWER_GRAPHICS_TOOL = {
    "name": "locate_lower_graphics",
    "description": "يعيد لكل لقطة أعلى نقطة لرسوم القناة الثابتة في أسفل الإطار (1 = لا رسوم)",
    "input_schema": {"type": "object", "properties": {"frames": {"type": "array", "items": {
        "type": "object",
        "properties": {"graphics_top": {"type": "number", "minimum": 0, "maximum": 1}, "what": {"type": "string"}},
        "required": ["graphics_top", "what"]}}},
        "required": ["frames"]},
}


def call_lower_graphics_model(jpegs: list[bytes], cfg, client=None) -> list[dict]:
    """نداء واحد بكل اللقطات وأداة إجبارية locate_lower_graphics ← قائمة بعدد اللقطات. الرفض أو ردّ غير صالح يرفع."""
    import base64

    from . import llm
    lcfg = cfg.path("reel.render.lower_graphics") or {}
    if client is None:
        from anthropic import Anthropic

        from .config import env
        client = Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(b).decode("ascii")}} for b in jpegs]
    content.append({"type": "text", "text": f"اللقطات {len(jpegs)} بالترتيب؛ أعد نتيجة واحدة لكل لقطة."})
    resp = llm.create(client, cfg=cfg, model=lcfg.get("model", "haiku"), max_tokens=int(lcfg.get("max_tokens", 500)),
                      system=lcfg.get("system", ""), tools=[LOWER_GRAPHICS_TOOL],
                      tool_choice={"type": "tool", "name": LOWER_GRAPHICS_TOOL["name"]},
                      messages=[{"role": "user", "content": content}])
    if getattr(resp, "stop_reason", "") == "refusal":
        raise RuntimeError("رفض النموذج قراءة اللقطات")
    for b in getattr(resp, "content", None) or []:
        if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == LOWER_GRAPHICS_TOOL["name"]:
            frames = (getattr(b, "input", None) or {}).get("frames")
            if isinstance(frames, list) and frames and all(isinstance(f, dict) for f in frames):
                return frames
    raise ValueError("ردّ غير صالح من محدّد رسوم القناة")


def _real_read_lower_graphics(clip, cfg) -> list[dict]:
    return call_lower_graphics_model(_chyron_jpegs(clip, cfg), cfg)


def _graphics_values(raw) -> list[float] | None:
    """قيم graphics_top من ردّ القارئ (أرقامًا أو عناصر فيها graphics_top)؛ None لمخرج غير صالح، وقائمة فارغة = لا نموذج."""
    if not isinstance(raw, list):
        return None
    vals = []
    for f in raw:
        v = f.get("graphics_top") if isinstance(f, dict) else f
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            return None
        vals.append(float(v))
    return vals


def graphics_crop(frames_result, cfg, detected: bool = False, ticker_top: float | None = None) -> dict:
    """قرار القصّ من حكم النموذج (دالة خالصة): نطاق في لقطتين فأكثر ← أصغر قيمة − margin بحد أدنى min_top (clamped)؛ أقل من لقطتين ←
    1؛ فشل النداء أو مخرج غير صالح (None) ← fallback_top؛ والكاشف القديم شبكة أمان: كشف شريطًا والنموذج قال لا شيء ← ticker_top.
    قائمة فارغة = لا قارئ أصلًا. {top, source: model|detector|fallback|none, clamped, frames}."""
    lg = cfg.path("reel.render.lower_graphics") or {}
    vals = _graphics_values(frames_result)
    if vals is None:
        return {"top": round(float(lg.get("fallback_top", 0.80)), 4), "source": "fallback", "clamped": False, "frames": []}
    low = [v for v in vals if v < 1]
    if len(low) >= 2:
        top = min(low) - float(lg.get("margin", 0.02))
        floor = float(lg.get("min_top", 0.60))
        return {"top": round(max(top, floor), 4), "source": "model", "clamped": top < floor, "frames": vals}
    if detected:
        return {"top": round(float(ticker_top if ticker_top is not None else lg.get("fallback_top", 0.80)), 4),
                "source": "detector", "clamped": False, "frames": vals}
    return {"top": 1, "source": "model" if vals else "none", "clamped": False, "frames": vals}


def lower_graphics(clip_file, cfg, deps: "Deps", detected: bool = False, ticker_top: float | None = None, key=None,
                   channel: str = "", notes: list | None = None) -> dict:
    """بداية رسوم القناة السفلية لمقطع (Q3): نداء نموذج واحد لكل فيديو في التركيب كله (رسوم القناة ثابتة في البرنامج) مهما تعددت
    مقاطعه ونوافذه، ثم graphics_crop. بلا read_lower_graphics (مزيَّفات قديمة) لا نداء ويبقى الكاشف وحده. لا ترفع أبدًا."""
    lcfg = cfg.path("reel.render.lower_graphics") or {}
    reader = deps.read_lower_graphics if lcfg.get("enabled", True) else None
    memo = deps.__dict__.setdefault("_lg_memo", {})
    k = str(key or clip_file)
    if k not in memo:
        raw: Any = []
        if reader is not None:
            try:
                raw = reader(clip_file, cfg)
            except Exception as exc:  # noqa: BLE001 -- الحكم تحسين: العطل ← fallback_top
                log.warning("تعذّر تحديد شريط القناة بالنموذج: %s", re.sub(r"(?<=://)[^/@\s]*@", "", reel_clips.scrub_text(str(exc)))[:100])
                raw = None
        memo[k] = {"raw": raw, "noted": False}
    res = graphics_crop(memo[k]["raw"], cfg, detected, ticker_top)
    if notes is not None and not memo[k]["noted"] and res["source"] in ("model", "fallback") and (
            res["top"] < 1 or res["source"] == "fallback"):
        memo[k]["noted"] = True
        t = cfg.path("reel.render.texts")
        pct = round((1 - res["top"]) * 100)
        notes.append((t["comment_lower_graphics_failed"] if res["source"] == "fallback" else t["comment_lower_graphics"]
                      ).format(channel=channel, pct=pct))
    return res


def _fold_name(text: str) -> str:
    """توحيد للمقارنة وحدها: مسافات وحالة أحرف، وحذف «ال» من أول الكلمة الأولى فيطابق «النقاش» «نقاش» (Issue #1450)."""
    words = " ".join(str(text or "").split()).casefold().split(" ")
    if words and words[0].startswith("ال") and len(words[0]) > 3:
        words[0] = words[0][2:]
    return " ".join(w for w in words if w)


def _chyron_reject_reason(frame: dict, cfg, channels: list) -> str:
    """لماذا لا تُعدّ هذه اللقطة اسمَ شخص؛ فارغ إن كانت كذلك. name_kind الغائب يُقبل (توافقًا مع المزيَّفات القديمة)، وnot_names
    شبكة أمان لا بديل عن name_kind لأن النموذج يخطئ في تصنيف اسم برنامج شخصًا."""
    kind = frame.get("name_kind")
    if kind in ("program", "channel"):
        return kind
    if kind not in (None, "", "person"):
        return "not_names"
    forms = {_fold_name(frame.get("name_original")), _fold_name(frame.get("name_arabic"))} - {""}
    banned = {_fold_name(n) for n in (cfg.path("reel.render.chyron.not_names") or [])} - {""}
    if forms & banned:
        return "not_names"
    for ch in channels:
        ch = _fold_name(ch)
        if len(ch) >= 3 and any(ch in form for form in forms):
            return "channel"
    return ""


def roster_verdict(frame: dict, roster: list, cfg) -> str:
    """حكم قائمة ضيوف الحلقة (Q12) على اسم لقطة شريط (Issue #1691، Q15): "guest" إن طابق ضيفًا، "host" إن طابق المقدّم، وفارغ إن لم يطابق
    أحدًا. دالة خالصة. المطابقة بـspeaker_matches نفسها (الاسم العربي من القائمة قائلًا)؛ إن طابقها أكثر من اسم يُؤخذ الأكثر كلمات
    مشتركة، والتعادل للمقدّم (الأحوط: اسم المقدّم يظهر طوال الحلقة فلا يُنسب إليه كلام ضيف بلا دليل)."""
    best, best_n = "", 0
    own = _speaker_words(str(frame.get("name_arabic") or "")) | (
        _speaker_words(str(frame.get("name_original") or "")) if _AR_LETTERS.search(str(frame.get("name_original") or "")) else set())
    for p in roster or []:
        ar = str(p.get("name_arabic") or "")
        orig = str(p.get("name_original") or "")
        ok = speaker_matches(str(frame.get("name_arabic") or ""), str(frame.get("name_original") or ""), ar, cfg)
        if not ok and orig and _AR_LETTERS.search(orig):
            ok = speaker_matches(str(frame.get("name_arabic") or ""), str(frame.get("name_original") or ""), orig, cfg)
        if not ok:
            continue
        n = len(own & (_speaker_words(ar) | _speaker_words(orig)))
        kind = "host" if p.get("is_host") else "guest"
        if n > best_n or (n == best_n and kind == "host"):
            best, best_n = kind, n
    return best


def _clean_screen_name(name: str, cfg) -> bool:
    """اسم يُكتب على الشاشة بالعربية: لا كلمة لاتينية أطول من youtube.bites.screen_text.max_latin_run حرفين (ريل #1779)."""
    run = int(cfg.path("youtube.bites.screen_text.max_latin_run", 2))
    return not re.search("[A-Za-z\u00C0-\u024F]{%d,}" % (run + 1), name)


def _roster_arabic_name(frame: dict, roster: list | None, cfg) -> str:
    """رسم الاسم العربي من قائمة ضيوف الحلقة لاسم لقطة الشريط، أو فارغ: المطابقة باسمه الأصلي (اللاتيني) مع الأصلي في القائمة بـspeaker_matches."""
    from . import youtube_extract

    def words(text: str) -> set[str]:
        # الصفة بعد الشرطة («Gaffar Yakınca – Gazeteci») ليست من الاسم
        head = re.split(r"\s[–—-]\s", str(text or ""))[0]
        return {w for w in youtube_extract._normalize_for_anchor(head).split() if len(w) >= 3}
    own = words(frame.get("name_original"))
    if not own:
        return ""
    for p in roster or []:
        ar = " ".join(str(p.get("name_arabic") or "").split())
        if not ar or not _clean_screen_name(ar, cfg):
            continue
        theirs = words(p.get("name_original"))
        # كلمتان مشتركتان (أو الاسم كله إن كان كلمة واحدة): الاسم الأول وحده يشترك فيه ضيفان كثيرًا (S6)
        if theirs and len(own & theirs) >= min(2, len(own), len(theirs)):
            return ar
    return ""


def resolve_chyron(frames: list, cfg, channel: str | list = "", roster: list | None = None) -> dict:
    """القبول من نتائج اللقطات (دالة نقية): اسم شخص متطابق بعد توحيد المسافات وحالة الأحرف في لقطتين فأكثر؛ الصفة من أول لقطة
    فيها ذلك الاسم. اسم البرنامج أو القناة لا يُعدّ (Issue #1450). is_presenter صحيحة إن قالتها لقطتان فأكثر.
    {name_original, name_arabic, role_arabic, is_presenter, frames_agreeing, accepted, rejected}؛ rejected سبب إسقاط الاسم
    الأكثر تكرارًا: program | channel | not_names | host (Q10: اسم المقدّم لا المتكلم)، وفارغ إن لم يُسقَط شيء."""
    channels = [channel] if isinstance(channel, str) else list(channel or [])
    valid: dict[str, list[dict]] = {}
    invalid: dict[str, list[dict]] = {}
    host: list[dict] = []
    overrides: set[str] = set()
    headlines = 0
    for f in frames:
        name = " ".join(str(f.get("name_original") or "").split())
        if not name:
            continue
        # R14: عنوان خبر يذكر شخصًا ليس تعريفًا بالمتكلم: لا يُعدّ نحو القبول ولا المخالفة ولا اسمًا للمقدّم. غياب الحقل (مزيَّفات قديمة) شريط اسم
        if f.get("strap_kind") == "headline":
            headlines += 1
            continue
        # Q10: اسم المقدّم يظهر في الشريط طوال الحلقة فوق الضيف، فلا تُعدّ لقطة نحو القبول ولا المخالفة إلا إن قال النموذج
        # إن الاسم للشخص الذي في الصورة؛ غياب الحقل (مزيَّفات قديمة) يُعدّ yes
        said = f.get("name_is_speaker")
        # Q15: القائمة تعرف المقدّم صراحة من تعريفه بضيوفه، فتغلب حكم نموذج يرى ثلاث لقطات (تقلّب بين تشغيلتين فسقط اسم ضيف صحيح)
        verdict = roster_verdict(f, roster, cfg) if roster else ""
        if verdict:
            forced = "yes" if verdict == "guest" else "no"
            if forced != (said or "yes"):
                overrides.add(verdict)
            said = forced
        if said not in (None, "", "yes"):
            if said == "no" and not _chyron_reject_reason(f, cfg, channels):
                host.append(f)
            continue
        (invalid if _chyron_reject_reason(f, cfg, channels) else valid).setdefault(name.casefold(), []).append(f)
    best = max(valid.values(), key=len) if valid else []
    rejected = ""
    if len(best) < 2 and invalid:
        # لا اسم شخص مقبول: يبقى الأكثر تكرارًا بين المرفوضات سببًا وللتعليق اسمًا
        worst = max(invalid.values(), key=len)
        if not best:
            best = worst
        rejected = _chyron_reject_reason(worst[0], cfg, channels)
    if len(best) < 2 and not rejected and host:
        best, rejected = host, "host"
    first = best[0] if best else {}
    agreeing = len(best)
    name_ar = " ".join(str(first.get("name_arabic") or "").split())
    role_ar = " ".join(str(first.get("role_arabic") or "").split())
    name_fixed = ""
    if name_ar and role_ar:
        # «غفار ياكينجا – صحفي» والصفة «صحفي»: الشريط يكتب الاسم ثم الصفة، فتتكرر الصفة في «الاسم · الصفة» على الشاشة (ريل #1779)
        for sep in (" – ", " - ", " — ", "، "):
            if name_ar.endswith(sep + role_ar):
                name_ar = name_ar[: -len(sep + role_ar)].strip()
                break
    if name_ar and not _clean_screen_name(name_ar, cfg):
        # اسم عربي فيه حروف لاتينية («غaffar ياكينجا»، ريل #1779) لا يُكتب على الشاشة: رسمه من قائلة ضيوف الحلقة إن طابقها، وإلا لا اسم
        name_fixed = _roster_arabic_name(first, roster, cfg)
        name_ar = name_fixed
    out = {"name_original": " ".join(str(first.get("name_original") or "").split()), "name_arabic": name_ar,
           "role_arabic": role_ar,
           "is_presenter": sum(1 for f in frames if f.get("is_presenter") is True) >= 2,
           "frames_agreeing": agreeing, "rejected": rejected,
           "accepted": agreeing >= 2 and bool(name_ar) and not rejected}
    if headlines:
        out["headline_frames"] = headlines
    if name_fixed or (first.get("name_arabic") and not name_ar):
        out["name_from_roster"] = bool(name_fixed)
    if overrides:
        # تغييران متعاكسان نادران: تُسجَّل النتيجة النهائية (مقبول ← ضيف، مرفوض ← مقدّم)
        out["roster_override"] = next(iter(overrides)) if len(overrides) == 1 else ("guest" if out["accepted"] else "host")
    return out


_AR_LETTERS = re.compile(r"[\u0600-\u06FF]")


def _speaker_word_list(text: str) -> list[str]:
    """كلمات الاسم للمقارنة بترتيبها: توحيد التشكيل والترقيم وحالة الأحرف (youtube_extract._normalize_for_anchor) وحذف «ال» من أول الكلمة،
    وما دون 3 أحرف يُهمل (R6)."""
    from . import youtube_extract
    out = []
    for w in youtube_extract._normalize_for_anchor(text or "").split():
        w = w[2:] if w.startswith("ال") and len(w) > 4 else w
        if len(w) >= 3:
            out.append(w)
    return out


def _speaker_words(text: str) -> set[str]:
    return set(_speaker_word_list(text))


def speaker_matches(name_arabic: str, name_original: str, speaker_text: str, cfg) -> bool | None:
    """هل اسم الشريط هو قائل الاقتباس؟ (Issue #1621، R6) دالة خالصة. كلمات اسم القائل من speaker_text بعد حذف الصفات وكلمات الدور
    (youtube_article.speaker_name_tokens) وكلمات «لم يُذكر اسمه»؛ تتفق إن اشترك الطرفان في كلمة من 3 أحرف فأكثر: الاسم العربي من
    الشريط والاسم الأصلي إن كان عربي الحروف. None = لا مقارنة (قائل بلا اسم علم، أو شريط بلا كلمات صالحة) فيبقى السلوك كما كان.
    القاعدة لا تغيّر لحالات النقل المختلف للاسم نفسه («براء» مقابل «بار»): تلك تُحذف احتياطًا، ونسبة الكلام إلى غير قائله أسوأ."""
    from . import youtube_article
    if cfg.path("reel.render.chyron.normalize_names", False):
        # ريل 900212c77395 (قضية 2013): «دونالد ترامب» في السيناريو و«دونالد ترمب» من Gemini رسمان في معجم الأسماء نفسه
        # (names.aliases) فحُذف مقطع ترامب على أنه لغيره. كل اسم يمرّ بالمعجم أولًا (اليدوي والمتعلَّم) فلا يُقارن رسم برسم
        from . import names as _names
        name_arabic = _names.normalize_names(name_arabic or "", cfg)
        name_original = _names.normalize_names(name_original or "", cfg)
        speaker_text = _names.normalize_names(speaker_text or "", cfg)
    skip = _speaker_words(" ".join(cfg.path("reel.render.chyron.unnamed_words", []) or []))
    spoken_list = [w for w in _speaker_word_list(" ".join(youtube_article.speaker_name_tokens(speaker_text or "", "", cfg))) if w not in skip]
    spoken = set(spoken_list)
    chyron_list = _speaker_word_list(name_arabic or "")
    chyron = set(chyron_list)
    if name_original and _AR_LETTERS.search(name_original):
        chyron |= _speaker_words(name_original)
    if not spoken or not chyron:
        return None
    shared = spoken & chyron
    # S6: اسم أول مشترك وحده بين اسمين كاملين ليس الشخص نفسه («علي البخيتي» و«علي صدرزاده»): حارس التكرار في _relabel حذف مقطعًا
    # صحّحته خريطة الحلقة لأن ضيفًا آخر في السؤال اسمه الأول «علي». الاسم الواحد («مصطفى») يبقى بالقاعدة القديمة
    if len(spoken_list) >= 2 and len(chyron_list) >= 2 and shared == {spoken_list[0]} == {chyron_list[0]}:
        # ريل 1890: «فلاديمير باسطوخوف» و«فلاديمير باستوخوف» رسمان لاسم واحد (ط/ت في نقل الاسم الأجنبي) فحُذف مقطعه وسقط سؤاله.
        # الاسمان بعدد الكلمات نفسه وكل كلمة تقابل نظيرتها حرفًا أو بتشابه حروف عالٍ ← الشخص نفسه؛ «علي البخيتي»/«علي صدرزاده» يبقيان مختلفين
        return _same_name_spelling(spoken_list, chyron_list, cfg)
    if not shared:
        # ريل 1895: «ظافر يشيل غول» (السيناريو) و«ظفر يشيلغول» (Gemini) اسم واحد بتقطيع ورسم مختلفين فلا كلمة مشتركة بينهما،
        # فحُذف المقطع وسقط معه سؤاله وورقة الهوك. الاسمان ملتصقين بلا مسافات يكادان يتطابقان ← الشخص نفسه
        return _same_name_compact(spoken_list, chyron_list, cfg)
    return bool(shared)


_SAME_PERSON_CACHE: dict[tuple, bool | None] = {}

SAME_PERSON_TOOL = {
    "name": "judge_same_person",
    "description": "هل الاسمان لشخص واحد؟",
    "input_schema": {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["same", "different", "unsure"]},
        "reason": {"type": "string"}}, "required": ["verdict"]},
}


def _same_person_create(client, **kwargs):
    from . import llm
    return llm.create(client, **kwargs)


def judge_same_person(a: str, a_original: str, b: str, b_original: str, cfg, client=None) -> bool | None:
    """حكم نموذج: هل الاسمان رسمان لشخص واحد؟ True/False، وNone لـ«لا أدري». يرفع عند العطل أو رد بلا أداة."""
    jc = cfg.path("reel.render.chyron.same_person") or {}
    from . import llm
    lines = [f"الاسم الأول: {a}" + (f" ({a_original})" if a_original and a_original != a else ""),
             f"الاسم الثاني: {b}" + (f" ({b_original})" if b_original and b_original != b else "")]
    resp = _same_person_create(client, cfg=cfg, model=llm.resolve(jc.get("model", "haiku"), cfg),
                               max_tokens=int(jc.get("max_tokens", 300)), system=jc.get("system", ""),
                               tools=[SAME_PERSON_TOOL], tool_choice={"type": "tool", "name": "judge_same_person"},
                               messages=[{"role": "user", "content": "\n".join(lines)}])
    for block in getattr(resp, "content", None) or []:
        if getattr(block, "type", "") == "tool_use":
            verdict = str((block.input or {}).get("verdict") or "")
            return {"same": True, "different": False}.get(verdict)
    raise RuntimeError("رد بلا أداة")


def _same_original(left, right):
    import unicodedata

    def key(name):
        return " ".join(unicodedata.normalize("NFC", name).casefold().split())

    return bool(key(left)) and key(left) == key(right)


def same_person(name_arabic: str, name_original: str, speaker_text: str, cfg, scene: dict | None = None) -> bool | None:
    """speaker_matches ثم حكم نموذج حين تقول المقارنة الحرفية «مختلفان» (ريل 5a0f331d2847، 4/12): «آدم كليتش» في السيناريو و«آدم كليج»
    عند Gemini (Kılıç بنقلين) عُدّا شخصين فحُذف المقطع، وقبله «باسطوخوف/باستوخوف» و«ظافر يشيل غول/ظفر يشيلغول» — كل حادثة أضافت قاعدة
    حروف والنقل الأجنبي لا تحصره قواعد. القاعدة الحرفية تبقى أولًا (مجانية، وما تقبله يُقبل)، ولا يُسأل النموذج إلا قبل حذف: «same» وحده
    يقلب الحكم، و«different» و«unsure» والعطل يُبقيان الحذف (نسبة الكلام إلى غير صاحبه أسوأ من نقص إجابة). الحكم يُحفظ للزوج في
    العملية فلا يُسأل مرتين. chyron.same_person.enabled: false ← speaker_matches كما هو."""
    locked = (scene or {}).get("speaker_name_locked")
    if locked and name_original and _same_original(locked, name_original):
        return True
    base = speaker_matches(name_arabic, name_original, speaker_text, cfg)
    jc = cfg.path("reel.render.chyron.same_person") or {}
    if base is not False or not jc.get("enabled"):
        return base
    b_original = str((scene or {}).get("speaker_name_latin") or (scene or {}).get("speaker_original") or "")
    key = (name_arabic or "", name_original or "", speaker_text or "", b_original)
    if key not in _SAME_PERSON_CACHE:
        try:
            _SAME_PERSON_CACHE[key] = judge_same_person(name_arabic or "", name_original or "", speaker_text or "",
                                                        b_original, cfg)
        except Exception as exc:  # noqa: BLE001 — الحكم تحسين: العطل ← الحذف كما كان
            log.warning("تعذّر حكم تطابق الاسمين: %s", str(exc)[:150])
            _SAME_PERSON_CACHE[key] = None
    if _SAME_PERSON_CACHE[key] is True:
        log.info("الاسمان «%s» و«%s» لشخص واحد بحكم النموذج", name_arabic, speaker_text)
        return True
    return False


def _same_name_spelling(a: list[str], b: list[str], cfg) -> bool:
    """اسمان كاملان بالعدد نفسه من الكلمات، كل كلمة فيهما تقابل نظيرتها بترتيبها حرفًا أو بتشابه حروف ≥ chyron.name_similarity
    (للكلمات من name_similarity_min_len فأكثر). دالة خالصة؛ 0 ← لا تسامح (السلوك القديم)."""
    sim = float(cfg.path("reel.render.chyron.name_similarity", 0) or 0)
    if not sim or len(a) != len(b):
        return False
    min_len = int(cfg.path("reel.render.chyron.name_similarity_min_len", 5) or 5)
    return all(reel_clips.word_close(x, y, sim, min_len) for x, y in zip(a, b))


def _same_name_compact(a: list[str], b: list[str], cfg) -> bool:
    """اسمان بلا كلمة مشتركة يُقارنان ملتصقين (بلا مسافات): تشابه حروف ≥ chyron.name_compact_similarity وطول كلٍّ منهما ≥
    name_compact_min_len. العتبة أعلى من مقارنة الكلمات والحد الأدنى للطول يمنعان تطابق اسمين قصيرين مختلفين. دالة خالصة؛
    0 ← لا تسامح (السلوك القديم)."""
    sim = float(cfg.path("reel.render.chyron.name_compact_similarity", 0) or 0)
    if not sim:
        return False
    min_len = int(cfg.path("reel.render.chyron.name_compact_min_len", 8) or 8)

    def close(x: str, y: str) -> bool:
        return min(len(x), len(y)) >= min_len and 1 - reel_clips._lev(x, y) / max(len(x), len(y)) >= sim
    # نص القائل قد يحمل بعد الاسم كلمات صفة لم تُحذف («… مراقبة الملاحة الجوية»)، فيُقارَن الاسم الآخر كاملًا بأوائل كلماته
    full_a, full_b = "".join(a), "".join(b)
    return (any(close("".join(a[:k]), full_b) for k in range(1, len(a) + 1))
            or any(close(full_a, "".join(b[:k])) for k in range(1, len(b) + 1)))


def _apply_chyron(scene: dict, clip: dict, cfg, deps: Deps, speakers: dict, notes: list, index: int,
                  roster: list | None = None) -> dict | None:
    """يوثّق متحدث مقطع غير موثَّق من شريط القناة. الموثَّق من العنوان أو الوصف يُقرأ شريطه للتحقق وحده (Q11) ولا يُعاد كتابة اسمه؛ ولا يُرفع فشل أبدًا
    (العطل أو الرفض أو الردّ غير الصالح يُبقي «ضيف على»). اسم شخص مقبول يُقارَن بقائل النقطة (speaker_text): الخلاف (R6) لا يُطبَّق على
    المشهد ويُعاد {chyron, speaker} فيحذف _assemble المقطع من اللوحة؛ يُستدعى مرتين لكل مقطع (قبل بناء اللوحة وفي _clip_layers) فالقراءة تُحفظ
    في speakers ولا تُعاد."""
    # Q10: مقطع بنافذة تقديرية (clip["approx"]) لا نعرف من يتكلم فيه حتى لو سُمّي متحدثه في السيناريو، فيمرّ بقراءة الشريط
    named = bool(scene.get("speaker_verified") and scene.get("speaker_name"))
    approx = bool(clip.get("approx")) and named
    # Q11: المسمّى في السيناريو (غير التقديري) يُقرأ شريطه أيضًا — الاستخراج قد ينسب كلام ضيف إلى ضيف آخر في الحلقة نفسها والوجه وحده يكشفه
    verified = named and not approx
    if not cfg.path("reel.render.chyron.enabled", False) or verified and not cfg.path("reel.render.chyron.check_verified", True):
        return None
    if str(index) in speakers:
        return speakers[str(index)].get("mismatch")
    if getattr(deps, "read_chyron", None) is None:
        return None
    speaker = " ".join(str(scene.get("speaker_text") or scene.get("speaker_name") or "").split())
    unverified = {"speaker": speaker, "reason_key": "drop_approx_unverified"}
    try:
        frames = deps.read_chyron(clip["file"], cfg)
        if not isinstance(frames, list) or not frames:
            if approx:
                speakers[str(index)] = {"accepted": False, "mismatch": unverified}
                return unverified
            return None
        res = resolve_chyron([f for f in frames if isinstance(f, dict)], cfg,
                             [scene.get("channel_original") or "", scene.get("channel_display") or ""], roster)
    except Exception as exc:  # noqa: BLE001 -- القراءة تحسين لا شرط
        log.warning("تعذّرت قراءة شريط القناة فيبقى «ضيف على»: %s", str(exc)[:120])
        if approx:
            speakers[str(index)] = {"accepted": False, "mismatch": unverified}
            return unverified
        return None
    speakers[str(index)] = res
    if res.get("headline_frames") and not res["accepted"]:
        # R14: يرى المراجع أن اسمًا على الشاشة أُهمل لأنه عنوان خبر لا تعريف بالمتكلم
        line = cfg.path("reel.render.texts.comment_chyron_headline").format(channel=scene.get("channel_display") or "")
        if line not in notes:
            notes.append(line)
    if res.get("roster_override") == "guest" and res["accepted"]:
        line = cfg.path("reel.render.texts.comment_roster_guest").format(name=res["name_arabic"] or res["name_original"])
        if line not in notes:
            notes.append(line)
    if res["accepted"] and same_person(res["name_arabic"], res["name_original"], scene.get("speaker_text", ""), cfg, scene) is False:
        mismatch = {"chyron": res["name_arabic"], "speaker": speaker}
        res["mismatch"] = mismatch
        log.warning("شريط القناة %s لا يطابق قائل النقطة %s", mismatch["chyron"], mismatch["speaker"])
        return mismatch
    if verified:
        # اسم السيناريو لا يُكتب فوقه شيء من الشريط؛ المطابقة الصريحة وحدها تُسجَّل وتُعرض للمراجع، وغيرها (لا اسم/مقدّم/برنامج/قائل بلا اسم علم) يبقى
        if res["accepted"] and same_person(res["name_arabic"], res["name_original"], scene.get("speaker_text", ""), cfg, scene) is True:
            scene.update(speaker_verified_from="chyron")
            line = cfg.path("reel.render.texts.comment_chyron_confirmed").format(
                name=scene.get("speaker_name") or "", channel=scene.get("channel_display") or "")
            if line not in notes:
                notes.append(line)
        return None
    if approx:
        # نافذة تقديرية: لا يبقى المقطع إلا إن حمل الشريط اسم شخص هو المتكلم ويطابق القائل؛ ولا يُعاد كتابة اسم السيناريو الموثَّق
        if not res["accepted"]:
            res["mismatch"] = unverified
            log.warning("نافذة تقديرية ولم يُتحقق أن المتكلم %s", speaker)
            return unverified
        scene.update(speaker_verified_from="chyron")
        return None
    if res["accepted"]:
        scene.update(speaker_verified=True, speaker_verified_from="chyron", speaker_name=res["name_arabic"],
                     speaker_name_latin=res["name_original"] if _LATIN_CHARS.search(res["name_original"]) else "",
                     speaker_role=res["role_arabic"])
        line = cfg.path("reel.render.texts.comment_chyron").format(
            name_arabic=res["name_arabic"], name_original=res["name_original"], role_arabic=res["role_arabic"])
        if line not in notes:
            notes.append(line)
    else:
        if res["is_presenter"]:
            scene["speaker_presenter"] = True
        if res.get("rejected") == "host":
            line = cfg.path("reel.render.texts.comment_chyron_host").format(
                channel=scene.get("channel_display") or "", name=res["name_arabic"] or res["name_original"])
            if line not in notes:
                notes.append(line)
        elif res.get("rejected") in ("program", "channel", "not_names"):
            # اسم البرنامج يُعرض لو قُبل اسمًا لشخص فيُنبَّه المراجع إلى أن الشريط عُوملَ كأنه بلا اسم
            line = cfg.path("reel.render.texts.comment_chyron_program").format(name=res["name_arabic"] or res["name_original"])
            if line not in notes:
                notes.append(line)
    return None


# ───────────────────── الهوك والشعار الكبير (Issue #1429، R5c1) ─────────────────────


def pan_x(t: float, x0: float, speed: float, room: float | None = None) -> float:
    """إزاحة x لنافذة 1080 عند الزمن t: تبدأ من x0 وتتناقص بسرعة ثابتة ولا تنزل عن 0. pan_plan تضمن ألا يبلغ x(T) الصفر قبل
    نهاية المشهد، فالـmax هنا شبكة أمان لا سلوكًا عاديًا (Issue #1447). room (الخلفية المتصلة 20/11) ← ذهاب وإياب بين 0 وroom."""
    if room is not None:
        return pingpong_x(t, x0, speed, room)
    return max(float(x0) - float(speed) * t, 0.0)


def pingpong_x(t: float, x0: float, speed: float, room: float) -> float:
    """الخلفية المتصلة (طلب صاحب المشروع 20/11): النافذة تبدأ عند x0 وتتحرك يسارًا بالسرعة نفسها، فإذا بلغت أقصى يسار الصورة
    (0) عادت يمينًا حتى room ثم يسارًا… موجة مثلثية لا تقف ولا تقفز ولا تخرج عن الصورة مهما طال الريل. دالة خالصة توأم تعبير
    _pan_x_expr حرفًا بحرف."""
    r = float(room)
    if r <= 0.5:
        return 0.0
    c = r - min(max(float(x0), 0.0), r)
    return abs(r - (c + float(speed) * t) % (2 * r))


def _pan_x_expr(x0: float, speed: float, t0: float = 0.0, room: float | None = None) -> str:
    """تعبير crop الزمني نفسه الذي تحسبه pan_x حرفًا بحرف (x0 ناقص السرعة × t ولا أقل من 0). t0 زمن بداية المشهد التراكمي
    فتتصل الحركة بين مشاهد الراوي (الإزاحة تبدأ من حيث انتهت في السابق)؛ 0 يعطي تعبير الهوك. room ← ذهاب وإياب (pingpong_x)."""
    at = "t" if not t0 else f"(t+{_fmt(t0)})"
    if room is not None:
        r = float(room)
        if r <= 0.5:
            return "0"
        c = r - min(max(float(x0), 0.0), r)
        return f"abs({_fmt(r)}-mod({_fmt(c)}+{_fmt(speed)}*{at},{_fmt(2 * r)}))"
    return f"max({_fmt(x0)}-{_fmt(speed)}*{at},0)"


def panel_tiles(cfg) -> bool:
    """بلاطات فيديوهات التحليل في لوحة الإجابات المتعددة: false مع الخلفية المتصلة ← الإجابات فوق فيديو الحدث (القضية 2116)."""
    return not (continuous_bg(cfg) and not cfg.path("reel.render.continuous_bg.panel_tiles", True))


def continuous_bg(cfg) -> bool:
    """خلفية واحدة متصلة على الريل كله (طلب صاحب المشروع 20/11): الهوك والسياق والتحليل والختام يأخذون الخلفية نفسها عند زمن
    الريل نفسه، والانتقال بين المشاهد تلاشٍ فلا يرى المشاهد تبدّلًا في الخلفية."""
    return bool(cfg.path("reel.render.continuous_bg.enabled", False))


def pingpong_plan(cfg, wide_w: float, wide_h: float, cx: float) -> dict:
    """خطة الخلفية المتصلة فوق الصورة الكاملة: السرعة سرعة الراوي الحالية (narration_bg.pan_speed) بلا تخفيض أبدًا لأن الذهاب
    والإياب لا يحتاج أن يتسع المدى للريل كله؛ والتكبير لا يزيد إلا حين يقصر مدى الصورة عن continuous_bg.min_room_seconds من الحركة
    (حتى max_zoom) كي لا يرتدّ الإطار كل ثانيتين. x0 يضع الوجوه (cx) في وسط النافذة بعد lead_span_seconds/2 من أول الريل."""
    kc, cb = cfg.path("reel.render.narration_bg"), cfg.path("reel.render.continuous_bg")
    w = float(cfg.path("reel.render.width"))
    speed, max_zoom = float(kc["pan_speed"]), float(kc.get("max_zoom", 1.5))
    wide_w, wide_h = float(wide_w), float(wide_h)
    zoom = max(1.0, w / wide_w)
    need = speed * float(cb.get("min_room_seconds", 10))
    if wide_w * zoom - w < need:
        zoom = max(zoom, min((need + w) / wide_w, max_zoom))
    img_w, img_h = round(wide_w * zoom), round(wide_h * zoom)
    room = float(max(img_w - w, 0))
    x0 = min(max(float(cx) * zoom - w / 2 + speed * float(cb.get("lead_span_seconds", 10)) / 2, 0.0), room)
    return {"zoom": zoom, "speed": speed, "x0": round(x0, 3), "img_w": img_w, "img_h": img_h, "room": room, "pingpong": True}


def _pan_of(plan: dict) -> tuple:
    """(x0، السرعة[، المدى]) لتعبير crop: خطة الذهاب والإياب تحمل مداها، والقديمة بلا مدى فيبقى تعبيرها كما كان حرفًا."""
    if plan.get("pingpong"):
        return (plan["x0"], plan["speed"], plan["room"])
    return (plan["x0"], plan["speed"])


def loop_offsets(base: float, need: float, mix: float) -> tuple[list[float], float]:
    """بدايات نسخ فيديو الخلفية في الشريط المتكرر (دالة خالصة): كل نسخة تبدأ قبل نهاية سابقتها بـmix فتتلاشى نهايته في بدايتها.
    فيديو أقصر من 2×mix لا مزج له (لصق مباشر). يعيد (البدايات، المزج الفعلي)."""
    base, need, mix = float(base), float(need), float(mix)
    if base <= 0:
        return [0.0], 0.0
    if base <= 2 * mix:
        mix = 0.0
    step = base - mix
    n = 1 + max(math.ceil(max(need - base, 0.0) / step - 1e-9), 0)
    return [round(k * step, 3) for k in range(n)], mix


def pan_plan(cfg, key: str, wide_w: float, wide_h: float, seconds: float, cx: float) -> dict:
    """خطة حركة الخلفية فوق الصورة الكاملة wide (Issue #1447، متابعة R5d1): الحركة لا تتوقف أبدًا من أول المشهد حتى آخره.
    key: narration_bg أو hook. تُفضَّل السرعة البطيئة المحددة في الإعداد؛ إن لم يكفِ عرض الصورة لها طوال seconds تُكبَّر الصورة
    حتى max_zoom، فإن بقي المدى قاصرًا خُفّضت السرعة لتغطي المدة (وسطر تحذير إن نزلت دون min_speed، فالبقاء داخل حدود
    الصورة أولى من السرعة). النافذة (إزاحتها اليسرى) تقطع مقطعًا متمركزًا حول cx ومقصوصًا داخل الحدود، تبدأ من يمينه وتنتهي
    عند يساره. يعيد dict(zoom, speed, x0, img_w, img_h) والقيم مقرَّبة إلى ثلاث خانات كي يطابق تعبير ffmpeg حساب بايثون."""
    kc = cfg.path(f"reel.render.{key}")
    w = float(cfg.path("reel.render.width"))
    pref, floor, max_zoom = float(kc["pan_speed"]), float(kc.get("min_speed", 8)), float(kc.get("max_zoom", 1.5))
    seconds = max(float(seconds), 0.001)
    wide_w, wide_h = float(wide_w), float(wide_h)
    zoom = max(1.0, w / wide_w)    # لا صورة أضيق من النافذة
    need = pref * seconds
    if wide_w * zoom - w < need:
        zoom = max(zoom, min((need + w) / wide_w, max_zoom))
    speed = pref
    room = wide_w * zoom - w
    if room < need:
        speed = math.floor(room / seconds * 1000) / 1000
        if speed < floor:
            log.warning("مدى حركة الخلفية لا يكفي %.1f ثانية بسرعة %s فنزلت السرعة إلى %s", seconds, _fmt(floor), _fmt(speed))
    img_w, img_h = round(wide_w * zoom), round(wide_h * zoom)
    span = speed * seconds
    lo = math.ceil(span * 1000) / 1000
    hi = math.floor((img_w - w) * 1000) / 1000
    x0 = min(max(float(cx) * zoom - w / 2 + span / 2, lo), max(hi, lo))
    return {"zoom": zoom, "speed": speed, "x0": round(x0, 3), "img_w": img_w, "img_h": img_h}


def _wide_of(bg: dict) -> tuple[Image.Image, float]:
    """(الصورة الكاملة، مركز الوجوه فيها)؛ خلفية بلا wide (قديمة) تقع على raw بمنتصفها."""
    if bg.get("wide") is not None:
        return bg["wide"], float(bg.get("wide_cx", bg["wide"].size[0] / 2))
    old = bg.get("raw") or bg["image"]
    return old, old.size[0] / 2


def _pan_background(wide: Image.Image, plan: dict, tmp: Path, name: str) -> Path:
    """صورة الخلفية مُكبَّرة مرة واحدة في بايثون إلى أبعاد الخطة، فيقصّ ffmpeg وحده كل إطار ولا يعيد تكبير صورة كبيرة."""
    if wide.size != (plan["img_w"], plan["img_h"]):
        wide = wide.resize((plan["img_w"], plan["img_h"]), Image.LANCZOS)
    return _save(wide, tmp / name)


def _ease_out(p: float) -> float:
    return 1 - (1 - p) ** 3


# منحنيات تسارع الشعار (قرار صاحب المشروع 7/11: بطيء في البداية سريع في الوسط بطيء في النهاية، والتغيّر تدريجي). smoothstep كان
# المنحنى القديم وبدا خطيًا في 0.6 ث؛ smootherstep أبطأ عند الطرفين وأسرع في الوسط، وتسارعه نفسه يبدأ من صفر فلا ركلة في أول
# الحركة. كل منحنى بصيغتين متطابقتين حرفًا: بايثون لـlogo_state، وتعبير ffmpeg بالمتغير p لـ_logo_exprs
_EASES = {
    "smoothstep": (lambda p: p * p * (3 - 2 * p), "{p}*{p}*(3-2*{p})"),
    "smootherstep": (lambda p: p * p * p * (p * (6 * p - 15) + 10), "{p}*{p}*{p}*({p}*(6*{p}-15)+10)"),
}


def _ease_name(cfg) -> str:
    name = str((cfg.path("reel.render.logo_ease") if cfg is not None else None) or "smoothstep")
    return name if name in _EASES else "smoothstep"


def _ease_in_out(p: float, cfg=None) -> float:
    return _EASES[_ease_name(cfg)][0](p)


def _ease_expr(p: str, cfg) -> str:
    return "(" + _EASES[_ease_name(cfg)][1].format(p=p) + ")"


def logo_state(t: float, cfg, hook_end: float, outro_start: float | None = None) -> tuple[float, float, float, float]:
    """(x, y, العرض, الشفافية) للشعار عند الزمن t. افتتاح P1a (Issue #1600): الشعار كبير ثابت من الإطار الأول بلا ظهور ولا تكبير
    وفي موضع شعار الخاتمة نفسه (outro.logo_width متمركزًا وأعلاه outro.logo_top) كي يطابق أول إطار آخر إطار؛ عند hook_end (بدء
    الانتقال إلى المشهد التالي) ينتقل خلال hook.logo_move بتسارع ease-in-out إلى موضع الزاوية (reel.render.logo) ويبقى فيه.
    مرحلة الخاتمة (Issue #1592، R5h): عند outro_start يتحرك من الزاوية خلال outro.logo_move بالتسارع نفسه إلى الهندسة الكبيرة نفسها
    ويثبت؛ بلا outro_start لا مرحلة (السلوك القديم)."""
    hk, lg, oc = cfg.path("reel.render.hook"), cfg.path("reel.render.logo"), cfg.path("reel.render.outro")
    w = float(cfg.path("reel.render.width"))
    big_w = float(oc["logo_width"])
    big_x, big_y = (w - big_w) / 2, float(oc["logo_top"])
    e2 = _ease_in_out(min(max((t - hook_end) / float(hk["logo_move"]), 0.0), 1.0), cfg)
    small_w = float(lg["width"])
    small_x, small_y = w - float(lg["right"]) - small_w, float(lg["top"])
    x, y, lw = (big_x + (small_x - big_x) * e2, big_y + (small_y - big_y) * e2, big_w + (small_w - big_w) * e2)
    if outro_start is not None:
        e3 = _ease_in_out(min(max((t - outro_start) / float(oc["logo_move"]), 0.0), 1.0), cfg)
        x, y, lw = x + (big_x - x) * e3, y + (big_y - y) * e3, lw + (big_w - lw) * e3
    return (x, y, lw, 1.0)


def _logo_exprs(cfg, hook_end: float, outro_start: float | None = None) -> dict:
    """تعابير ffmpeg (بالمتغير t) لدالة logo_state نفسها: w وx وy للمرشحين scale وoverlay (الشفافية ثابتة 1 فلا fade)."""
    hk, lg, oc = cfg.path("reel.render.hook"), cfg.path("reel.render.logo"), cfg.path("reel.render.outro")
    w = int(cfg.path("reel.render.width"))
    big_w, big_y = int(oc["logo_width"]), int(oc["logo_top"])
    big_x = f"(({w}-{big_w})/2)"
    p2 = f"min(max((t-{_fmt(hook_end)})/{_fmt(float(hk['logo_move']))},0),1)"
    e2 = _ease_expr(p2, cfg)
    small_w, small_x = int(lg["width"]), w - int(lg["right"]) - int(lg["width"])
    out = {"w": f"({big_w}+({small_w}-{big_w})*{e2})",
           "x": f"({big_x}+({small_x}-{big_x})*{e2})",
           "y": f"({big_y}+({int(lg['top'])}-{big_y})*{e2})"}
    if outro_start is not None:
        p3 = f"min(max((t-{_fmt(outro_start)})/{_fmt(float(oc['logo_move']))},0),1)"
        e3 = _ease_expr(p3, cfg)
        out = {"w": f"({out['w']}+({big_w}-{out['w']})*{e3})",
               "x": f"({out['x']}+({big_x}-{out['x']})*{e3})",
               "y": f"({out['y']}+({big_y}-{out['y']})*{e3})"}
    return out


def fog_alpha(t: float, cfg, strong: float) -> float:
    """مضروب شفافية الضباب عند الزمن t (P1a، Issue #1600): يزول خطيًا من loop.fog_start إلى 0 خلال loop.fog_out (تمهيد للإعادة
    المتصلة: الختام سينتهي بالقيمة نفسها)، يبقى 0 حتى strong (اللقطة نظيفة)، ثم يظهر 0←1 خلال hook.fog_in ويثبت على 1."""
    lp, hk = cfg.path("reel.render.loop"), cfg.path("reel.render.hook")
    fog_out, fog_in = float(lp["fog_out"]), float(hk["fog_in"])
    fade_out = max(float(lp["fog_start"]) * (1 - t / fog_out), 0.0)
    return fade_out + min(max((t - strong) / fog_in, 0.0), 1.0)


def _fog_alpha_expr(cfg, strong: float, var: str = "t") -> str:
    """تعبير ffmpeg لدالة fog_alpha نفسها بالمعادلة حرفًا بحرف، بلا if/lt ليُقيَّم بالمتغير t في الاختبار؛ var="T" لمرشح geq."""
    lp, hk = cfg.path("reel.render.loop"), cfg.path("reel.render.hook")
    return (f"(max({_fmt(float(lp['fog_start']))}*(1-{var}/{_fmt(float(lp['fog_out']))}),0)"
            f"+min(max(({var}-{_fmt(strong)})/{_fmt(float(hk['fog_in']))},0),1))")


def fog_layer(cfg) -> Image.Image:
    """طبقة الضباب الكحلي بمقاس الشاشة (P1a): لون brand.primary_color، شفافيتها fog.base + fog.center × قناع إهليلجي مموّه بين
    fog.top وfog.bottom بعرض الشاشة + fog.side من كل جانب. الشفافية الزمنية تُضرب فيها بمرشح ffmpeg لا هنا."""
    from PIL import ImageFilter
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    fg = cfg.path("reel.render.fog")
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((-int(fg["side"]), int(fg["top"]), w + int(fg["side"]), int(fg["bottom"])), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(float(fg["blur"])))
    base, center = float(fg["base"]), float(fg["center"])
    alpha = mask.point(lambda v: round(min(max(base + center * v / 255, 0.0), 1.0) * 255))
    layer = Image.new("RGBA", (w, h), (*imaging.hex_rgb(cfg.path("brand.primary_color")), 0))
    layer.putalpha(alpha)
    return layer


# ───────────────────── ختام الريل الجديد (Issue #1602، P1a-2) ─────────────────────

def closing_question_text(q: str, cfg) -> str:
    """نص سؤال الختام المعروض والمقروء معًا: تُحذف واو العطف من أوله إن تبعتها مباشرةً إحدى أدوات reel.closing.question_words،
    لأن السؤال يأتي بعد «برأيك..» فلا معطوف عليه. كلمة تبدأ بالواو ولا تعقبها أداة كاملة («وزير») لا تُمسّ."""
    return reel_spoken.closing_question_text(q, cfg)


def closing_plan(question_seconds: float, cfg, lead: float, label_seconds: float = 0.0) -> dict:
    """أزمنة مشهد الختام نسبةً إلى بدايته (دالة خالصة). voice: بدء الراوي قراءة السؤال؛ logo: بدء نزول الشعار من الزاوية وبدء اختفاء
    السؤال؛ info_in: استقرار الشعار وبدء ظهور المعلومات تحته؛ info_out: بدء اختفائها؛ total: مدة المشهد. lead مدة الانتقال إلى المشهد."""
    cl, oc, hk = cfg.path("reel.render.closing"), cfg.path("reel.render.outro"), cfg.path("reel.render.hook")
    voice = float(lead) + float(hk["voice_delay"])
    # Q5: الراوي يقرأ «برأيك» (label_seconds بصمتها) ثم وقفة label_pause ثم السؤال؛ بلا نطق لها (0) يبقى الحساب القديم حرفًا
    question = voice + (float(label_seconds) + float(cl["label_pause"]) if label_seconds > 0 else 0.0)
    logo = question + float(question_seconds) + float(cl["question_tail"])
    info_in = logo + float(oc["logo_move"])
    info_out = info_in + float(cl["info_in"]) + float(cl["info_hold"])
    return {"lead": float(lead), "voice": voice, "question": question, "logo": logo, "info_in": info_in, "info_out": info_out,
            "total": info_out + float(cl["info_out"])}


def closing_logo_offset(total: float, cfg) -> float:
    """موضع بدء نزول الشعار من بداية مشهد الختام معروفًا مدته الكلية: كل ما بعده ثابت في الإعداد (logo_move + info_in + info_hold +
    info_out)، فلا حاجة لتمرير الخطة من _assemble إلى التمريرة الأخيرة."""
    cl, oc = cfg.path("reel.render.closing"), cfg.path("reel.render.outro")
    return float(total) - (float(oc["logo_move"]) + float(cl["info_in"]) + float(cl["info_hold"]) + float(cl["info_out"]))


def closing_fog_alpha(t: float, cfg, plan: dict) -> float:
    """مضروب شفافية الضباب في الختام: يظهر 0←1 خلال closing.fog_in بعد lead ويبقى 1 حتى info_out ثم ينخفض خطيًا إلى loop.fog_start
    عند total تمامًا، فيحمل آخر إطار ضباب أول إطار من الهوك (الإعادة المتصلة)."""
    cl, fs = cfg.path("reel.render.closing"), float(cfg.path("reel.render.loop.fog_start"))
    up = min(max((t - plan["lead"]) / float(cl["fog_in"]), 0.0), 1.0)
    down = 1 - (1 - fs) * min(max((t - plan["info_out"]) / (plan["total"] - plan["info_out"]), 0.0), 1.0)
    return up * down


def _closing_fog_expr(cfg, plan: dict, var: str = "t") -> str:
    """تعبير ffmpeg لدالة closing_fog_alpha نفسها بالصياغة المتبعة في fog_alpha (بلا if)؛ var="T" لمرشح geq."""
    cl, fs = cfg.path("reel.render.closing"), float(cfg.path("reel.render.loop.fog_start"))
    return (f"(min(max(({var}-{_fmt(plan['lead'])})/{_fmt(float(cl['fog_in']))},0),1)"
            f"*(1-(1-{_fmt(fs)})*min(max(({var}-{_fmt(plan['info_out'])})/{_fmt(plan['total'] - plan['info_out'])},0),1)))")


def qcard_fog_alpha(t: float, cfg, lead: float) -> float:
    """مضروب شفافية ضباب بطاقة السؤال (P2b، Issue #1613): qcard.fog_from من أول إطار حتى lead (لا إطار عاريًا بعد مشهد السياق
    المظلَّل)، ثم يشتد خطيًا إلى 1 خلال qcard.fog_in، ثم 1 حتى نهاية المشهد."""
    f0 = float(cfg.path("reel.render.qcard.fog_from"))
    return f0 + (1.0 - f0) * min(max((t - lead) / float(cfg.path("reel.render.qcard.fog_in")), 0.0), 1.0)


def _qcard_fog_expr(cfg, lead: float, var: str = "t") -> str:
    """تعبير ffmpeg لدالة qcard_fog_alpha نفسها بالمعادلة حرفًا بحرف، بلا if/lt؛ var="T" لمرشح geq."""
    f0 = _fmt(float(cfg.path("reel.render.qcard.fog_from")))
    return (f"({f0}+(1-{f0})*min(max(({var}-{_fmt(lead)})/{_fmt(float(cfg.path('reel.render.qcard.fog_in')))},0),1))")


def _shade_filter(cfg, key: str = "hook") -> str:
    r, g, b = imaging.hex_rgb(cfg.path("brand.primary_color"))
    return f"drawbox=x=0:y=0:w=iw:h=ih:color=0x{r:02X}{g:02X}{b:02X}@{_fmt(float(cfg.path(f'reel.render.{key}.shade')))}:t=fill"


def _hook_crop(clip: Path, cfg, deps: Deps, crops: dict | None, video_id=None, channel: str = "",
               notes: list | None = None) -> str:
    """تعبير اقتطاع 9:16 للقطة الهوك (Issue #1447، R5d1). كاشف شريط الأسفل نفسه يُطبَّق على العرض الكامل (لا على نافذة 9:16)
    لأن الشريط يمتد على عرض الكادر؛ Q3: حكم النموذج على بداية الرسوم (lower_graphics) يغلب والكاشف شبكة أمان، فيُقتطع أعلى top من
    ارتفاع المصدر بعرض ذلك الارتفاع ×9/16 في الوسط فيخرج الشريط من الكادر (top = 1 ← الاقتطاع القديم). تعذّر قراءة أبعاد المصدر ←
    الاقتطاع القديم. القرار يُحفظ في crops["hook"] للمراجعة."""
    default = "crop=ih*9/16:ih:(iw-ih*9/16)/2:0"
    try:
        sw, sh, _ = deps.faces(clip, list((cfg.path("reel.render.crop") or {}).get("samples", [0.2, 0.5, 0.8])))
        sw, sh = int(sw), int(sh)
        ticker = detect_cover(clip, 0, sw, cfg, deps.frames)
    except Exception as exc:  # noqa: BLE001 -- الكشف تحسين لا شرط
        log.warning("تعذّر كشف شريط القناة في لقطة الهوك: %s", str(exc)[:100])
        return default
    lg = lower_graphics(clip, cfg, deps, detected=bool(ticker), ticker_top=float(cfg.path("reel.render.hook.ticker_crop")),
                        key=video_id, channel=channel, notes=notes)
    if crops is not None:
        crops["hook"] = {"ticker": bool(ticker), **({"lower_graphics": lg} if lg["source"] != "none" else {})}
    if lg["top"] >= 1:
        return default
    ch = round(sh * lg["top"])
    cw = round(ch * 9 / 16)
    return f"crop={cw}:{ch}:{(sw - cw) // 2}:0"


def hook_voice_at(cfg) -> float:
    """متى يبدأ الراوي ويظهر السؤال في الهوك: hook.question_at إن وُجد (السؤال من أول لحظة، 3/11)، وإلا strong_seconds + voice_delay."""
    hk = cfg.path("reel.render.hook")
    if hk.get("question_at") is not None:
        return float(hk["question_at"])
    return float(hk["strong_seconds"]) + float(hk["voice_delay"])


def _hook_scene(i: int, scene: dict, script: dict, draft: dict, bg: dict | None, voice: str, cfg, deps: Deps, tmp: Path,
                out: Path, notes: list, crops: dict | None = None, hook_info: dict | None = None,
                cont_bg: tuple | None = None) -> float:
    """مشهد الهوك (P1a، Issue #1600). S = hook.strong_seconds: [0، loop.fog_out] الضباب يزول، [fog_out، S] لقطة نظيفة والشعار الكبير
    وحده (صوت اللقطة الأصلي بمستوى ambient_clean)، [S، S + fog_in] الضباب يظهر، والراوي يبدأ عند S + voice_delay (وينخفض الصوت الأصلي
    إلى ambient) والعنوان ينزل كلمة كلمة تحت الشعار الكبير بتزامن كلامه. الخلفية بالأولوية: (أ) hook_video اليدوي/الآلي يُقتطع 9:16
    ويُثبَّت آخر إطاره (tpad) إن قصر عن المدة لأن قفزة stream_loop تظهر تحت الضباب (ب) صورة reel_bg المتحركة (ج) الكحلي الثابت.
    فشل تنزيل hook_video لا يفشل التركيب: سطر في التعليق وتنتقل الخلفية إلى (ب). المدة = S + voice_delay + الكلام + tail بحدّ أقصى
    hook.max_seconds وبلا حدّ أدنى. hook_info (اختياري) يُملأ بما استعمله المشهد فعلًا (mode: clip|image|navy مع ملف اللقطة وتعبير
    اقتطاعها أو صورة الخلفية وx0) كي يبني مشهد الختام آخر إطاره على أول إطار هنا (Issue #1602)."""
    rcfg, hk = cfg.path("reel.render"), cfg.path("reel.render.hook")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    title = script.get("title") or scene.get("text", "")
    audio, parts = _speech(title, voice, cfg, deps, tmp, f"s{i:02d}")
    speech = sum(d for _, d in parts)
    strong, delay = float(hk["strong_seconds"]), float(hk["voice_delay"])
    voice_at = hook_voice_at(cfg)
    # الضباب يكتمل قبل أول كلمة بقدر voice_delay كما كان، فيُقرأ العنوان فوق اللقطة من أول لحظة حين يُقدَّم السؤال
    strong = max(voice_at - delay, 0.0)
    seconds = min(voice_at + speech + speech_tail(cfg, float(hk["tail"])), float(hk["max_seconds"]))
    # السقف لا يقطع كلام العنوان نفسه: الكلام كله وذيل الانتقال ولو تجاوز max_seconds (ريل a69df7faf228)
    spoken_end = voice_at + speech + speech_tail(cfg, 0.0) if float(cfg.path("reel.render.speech_hold", 0) or 0) > 0 else 0.0
    seconds = max(seconds, spoken_end)
    clip = None
    hv = draft.get("hook_video")
    # كاريكاتير الهوك (23/11): قطع بلا خلفية تتجمّع فوق خلفية الهوك المعتادة (قضية 2007، 25/11) — لا تغيّر الخلفية ولا تمنع فيديوه
    from . import reel_cartoon
    cartoon = reel_cartoon.usable(draft, cfg)
    # الخلفية المتصلة (20/11): الهوك أول قطعة من خلفية الريل الواحدة (لقطته في أول الشريط المتكرر) فلا يُنزَّل فيديوه هنا
    if cont_bg is None and isinstance(hv, dict) and hv.get("video_id"):
        try:
            clip = _download_with_retries(deps, rcfg, str(hv["video_id"]), int(hv["start"]), int(hv["end"]),
                                          tmp / "hook_clip.mp4")
        except Exception as exc:  # noqa: BLE001 -- فيديو الهوك تحسين: الخلفية تنتقل إلى الصورة
            log.warning("تعذّر تنزيل فيديو الهوك: %s", reel_clips.scrub_text(str(exc))[:120])
        if clip is None:
            notes.append(cfg.path("reel.render.texts.comment_hook_video_failed"))
    cexpr = "crop=ih*9/16:ih:(iw-ih*9/16)/2:0"
    if clip is not None:
        cexpr = _hook_crop(clip, cfg, deps, crops, video_id=hv.get("video_id"), channel=hv.get("channel", ""), notes=notes)
    # العنوان تحت الشعار الكبير مباشرة: أسفل الشعار + text_gap
    text_top = _hook_text_top(cfg)
    times = narration_word_times(parts, voice_at, cfg)
    if len(times) != len(title.split()):
        # التشكيل/الأسماء قد تغيّر عدد الكلمات: يوزَّع الزمن على كلمات العنوان المعروض بالحروف على مدة الكلام كله
        times = narration_word_times([(title, speech)], voice_at, cfg)
    # المشهد المبني قطعةً قطعة (28/11): طبقات بلوحة واحدة تنزل كل منها عند كلمتها، ويُمدّ الهوك حتى تستقر آخرها (ضمن max_seconds)
    scene_layers, scene_t = None, []
    if cartoon and cartoon[0].get("canvas"):
        scene_layers = _scene_layers(cartoon, cfg, tmp, i, _hook_band(cfg, title))
        scene_t = reel_cartoon.scene_cues(cartoon, title, times, voice_at + speech, cfg)
        settle = max(scene_t) + float(reel_cartoon.ccfg(cfg).get("enter_seconds", 0.7)) + float(
            reel_cartoon.scfg(cfg).get("hold", 0.6))
        seconds = max(min(max(seconds, settle), float(hk["max_seconds"])), spoken_end)
    frames = word_drop_frames(cfg, title, times, seconds, text_top, tmp, f"hw{i}")
    lst = tmp / f"hook_{i}_words.txt"
    lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in frames) + f"file '{frames[-1][0]}'\n", encoding="utf-8")
    fog_png = _save(fog_layer(cfg), tmp / f"hook_fog_{i}.png")
    rate = rcfg.get("audio_rate", 48000)
    adelay = f"adelay={int(round(voice_at * 1000))}:all=1"
    loop = ["-loop", "1", "-framerate", str(fps)]
    fog_in = [*loop, "-i", str(fog_png), "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio)]
    # الضباب: ألفا الطبقة تُستخرج وتُصغَّر ثم geq بالزمن T (تعبير fog_alpha نفسه) ثم تُكبَّر وتُدمج ثانيةً بالألوان — geq على نسخة
    # مصغَّرة لأن القناع ناعم (تمويه 170) فلا يظهر فقدان الدقة، وعلى الدقة الكاملة يبطئ التركيب كثيرًا
    expr = _fog_alpha_expr(cfg, strong, var="T")
    # قطع الكاريكاتير فوق الضباب وتحت كلمات العنوان: تدخل من خارج الشاشة مع السؤال وتتجمّع في مواضعها (مدخلاتها بعد الصوت: 4…)
    piece_in, piece_f, top = [], "", "bf"
    if scene_layers:
        for k, (png, sx, sy, x, y) in enumerate(scene_layers):
            piece_in += [*loop_args(fps), "-i", str(png)]
            # ترتيب التراكب بالعمق (الطبقات محفوظة من الخلف إلى الأمام) والظهور بالزمن وحده: ترامب أمام نتنياهو ولو نزل بعده
            piece_f += (f";[{4 + k}:v]format=rgba[pc{k}];[{top}][pc{k}]overlay="
                        f"x='{_enter_expr(sx, x, scene_t[k], cfg)}':y='{_enter_expr(sy, y, scene_t[k], cfg)}':shortest=1[pp{k}]")
            top = f"pp{k}"
        notes.append(str((reel_cartoon.ccfg(cfg).get("texts") or {}).get("used", "🎨 قطع الكاريكاتير ({n})")).format(n=len(cartoon)))
    elif cartoon:
        # الحزام تحت آخر سطر من العنوان (قضية 2013): القطع لا تنزل على كلماته
        band = _hook_band(cfg, title)
        stagger = float(reel_cartoon.ccfg(cfg).get("stagger", 0.35))
        cues = _cartoon_cues(cartoon, title, times, cfg)
        for k, (png, sx, sy, x, y) in enumerate(_cartoon_pieces(cartoon, cfg, tmp, i, band)):
            # قضية 2020: الشخص يدخل عند نطق اسمه أو موضوعه في العنوان (cue)، وما لم يرد يدخل بعد السؤال بفارق stagger كما كان
            t0 = cues[k] if cues[k] is not None else voice_at + k * stagger
            piece_in += [*loop_args(fps), "-i", str(png)]
            piece_f += (f";[{4 + k}:v]format=rgba[pc{k}];[{top}][pc{k}]overlay="
                        f"x='{_enter_expr(sx, x, t0, cfg)}':y='{_enter_expr(sy, y, t0, cfg)}':shortest=1[pp{k}]")
            top = f"pp{k}"
        notes.append(str((reel_cartoon.ccfg(cfg).get("texts") or {}).get("used", "🎨 قطع الكاريكاتير ({n})")).format(n=len(cartoon)))
    fog_f = (f"[1:v]format=rgba,split[fa][fb];[fa]alphaextract,scale={w // 8}:{h // 8},format=gray,"
             f"geq=lum='lum(X,Y)*{expr}',scale={w}:{h},format=gray[fm];[fb][fm]alphamerge[fog];"
             f"[b][fog]overlay=0:0:shortest=1[bf]{piece_f};[2:v]fps={fps},format=rgba[t];"
             f"[{top}][t]overlay=0:0:shortest=1,format=yuv420p[v]")
    sp = f"aresample={rate},aformat=channel_layouts=stereo,{adelay},apad"
    if cont_bg is not None:
        cbg, cplan = cont_bg
        if hook_info is not None:
            hook_info.update(mode="continuous")
        inputs = [*_bg_input(cbg, cplan.get("track"), 0.0), *fog_in]
        vg = f"{_bg_crop(cfg, _pan_of(cplan), 0.0, cplan.get('track'))},fps={fps}[b];" + fog_f
        ag = f"[3:a]{sp}[a]"
    elif clip is not None:
        if hook_info is not None:
            hook_info.update(mode="clip", clip=clip, cexpr=cexpr)
        inputs = ["-i", str(clip), *fog_in]
        vg = (f"[0:v]{cexpr},scale={w}:{h},tpad=stop_mode=clone:stop_duration={_fmt(seconds)},fps={fps}[b];" + fog_f)
        vol = f"if(lt(t,{_fmt(voice_at)}),{_fmt(float(hk['ambient_clean']))},{_fmt(float(hk['ambient']))})"
        # صوت اللقطة من مدخل مستقل بعد قطع الكاريكاتير (_audio_input، تشغيلة 172)
        amb = "[0:a]"
        if separate_audio(cfg):
            amb = f"[{4 + piece_in.count('-i')}:a]"
            piece_in = [*piece_in, "-i", str(clip)]
        ag = (f"{amb}aresample={rate},aformat=channel_layouts=stereo,volume='{vol}':eval=frame[am];"
              f"[3:a]{sp}[sp];[sp][am]amix=inputs=2:normalize=0:duration=first[a]")
    elif bg is not None:
        wide, wcx = _wide_of(bg)
        plan = pan_plan(cfg, "hook", wide.size[0], wide.size[1], seconds, wcx)
        bgpng = _pan_background(wide, plan, tmp, f"hook_bg_{i}.png")
        if hook_info is not None:
            hook_info.update(mode="image", bgpng=bgpng, x0=plan["x0"])
        inputs = ["-i", str(bgpng), *fog_in]
        vg = (f"{_still_bg_prefix(fps)}crop={w}:{h}:x='{_pan_x_expr(plan['x0'], plan['speed'])}':y='(ih-oh)/2',fps={fps}[b];" + fog_f)
        ag = f"[3:a]{sp}[a]"
    else:
        if hook_info is not None:
            hook_info.update(mode="navy")
        r, g, bl = imaging.hex_rgb(cfg.path("brand.primary_color"))
        inputs = ["-f", "lavfi", "-i", f"color=c=0x{r:02X}{g:02X}{bl:02X}:s={w}x{h}:r={fps}", *fog_in]
        vg = f"[0:v]fps={fps}[b];" + fog_f
        ag = f"[3:a]{sp}[a]"
    inputs += piece_in
    deps.run(_base(*inputs, "-filter_complex", vg + ";" + ag, "-map", "[v]", "-map", "[a]", "-t", _fmt(seconds),
                   *_enc(rcfg), str(out)))
    return seconds


def _hook_text_top(cfg) -> int:
    """أعلى عنوان الهوك: أسفل الشعار الكبير + hook.text_gap (مشترك بين الهوك وحساب مواضع أشخاص الرسم في السياق)."""
    oc, ratio = cfg.path("reel.render.outro"), _logo_ratio(cfg)
    return int(oc["logo_top"]) + (round(int(oc["logo_width"]) * ratio) if ratio is not None else 0) + int(
        cfg.path("reel.render.hook.text_gap"))


def _hook_band(cfg, title: str) -> tuple[int, int]:
    """حزام قطع الكاريكاتير في الهوك: من تحت آخر سطر من العنوان بـcast.text_gap إلى أسفل منطقة الرسم."""
    from . import reel_cartoon
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    top = _hook_text_top(cfg)
    lay = word_layout(cfg, title, top)
    text_bottom = max((int(wd["box"][3]) for wd in lay.get("words") or []), default=top)
    return (text_bottom + int((reel_cartoon.ccfg(cfg).get("cast") or {}).get("text_gap", 40)),
            reel_cartoon.area_px(cfg, w, h)[3])


def hook_cast_boxes(cfg, title: str, pieces: list[dict]) -> dict:
    """{ملف القطعة: (x، y، عرض، ارتفاع)} مواضع أشخاص الرسم كما تقف في الهوك (قضية 2020: «حين ذُكر ترامب كان ينبغي أن يكون حجمه
    ومكانه تمامًا كما في الهوك»). صفّ القطع كلها في حزام الهوك نفسه (row_layout)؛ بلا وضع الصف أو بلا قطع ← {}."""
    from PIL import Image

    from . import reel_cartoon
    if not pieces or not reel_cartoon.row_mode(cfg):
        return {}
    w = int(cfg.path("reel.render.width"))
    sizes = [Image.open(p["file"]).size for p in pieces]
    return {str(p["file"]): box for p, box in zip(pieces, reel_cartoon.row_layout(sizes, _hook_band(cfg, title), cfg, w))}


def _cartoon_cues(pieces: list[dict], title: str, times: list[float], cfg) -> list[float | None]:
    """زمن دخول كل قطعة في الهوك: زمن أول كلمة من العنوان تذكر صاحبها (person_ar) أو موضوعه (cue_ar)، أو None إن لم يرد
    (قضية 2020). times أزمنة كلمات العنوان المعروض بترتيبها."""
    from . import reel_figures
    words = str(title or "").split()
    out: list[float | None] = []
    for p in pieces:
        t = None
        if len(times) == len(words):
            for name in (p.get("person_ar"), p.get("cue_ar")):
                j = reel_figures.mention_index(str(name or ""), title, cfg)
                if j is not None:
                    t = times[j]
                    break
        out.append(t)
    return out


def loop_args(fps) -> list[str]:
    return ["-loop", "1", "-framerate", str(fps)]


def _cartoon_pieces(pieces: list[dict], cfg, tmp: Path, i: int,
                    band: tuple[int, int] | None = None) -> list[tuple[Path, int, int, int, int]]:
    """كل قطعة بمقاسها النهائي في ملف PNG شفاف ومعها (موضع البدء خارج الشاشة، والموضع النهائي): صفًّا في الحزام تحت النص
    (reel_cartoon.row_layout، layout: row) أو بمواضع النموذج (place)."""
    from PIL import Image

    from . import reel_cartoon
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    imgs = [Image.open(p["file"]).convert("RGBA") for p in pieces]
    rows = (reel_cartoon.row_layout([im.size for im in imgs], band or reel_cartoon.area_px(cfg, w, h)[1::2], cfg, w)
            if reel_cartoon.row_mode(cfg) else None)
    out = []
    for k, p in enumerate(pieces):
        img = imgs[k]
        box = rows[k] if rows else reel_cartoon.place(img.size, p, cfg, w, h)
        # في الصف الكود يحدد الجهة (قضية 2020): الوسط من الأسفل والطرفان من جهتيهما، ولا من الأعلى أبدًا
        enter = reel_cartoon.row_enter(k, len(pieces), cfg) if rows else p.get("enter", "bottom")
        sx, sy = reel_cartoon.start_pos(enter, box, w, h)
        png = tmp / f"hook_piece_{i}_{k}.png"
        img.resize((box[2], box[3]), Image.LANCZOS).save(png, "PNG")
        out.append((png, sx, sy, box[0], box[1]))
    return out


def _scene_layers(pieces: list[dict], cfg, tmp: Path, i: int,
                  band: tuple[int, int]) -> list[tuple[Path, int, int, int, int]]:
    """طبقات المشهد (28/11): كل طبقة بلوحة المشهد كاملة؛ اللوحة تُوضع في الحزام تحت السؤال بين هامشي cast.side (canvas_box)، وكل طبقة
    تُقصّ إلى حدود رسمها وتُحسب بموضعها في اللوحة، فتعود الطبقات معًا صورة المشهد. (ملف، بدء خارج الشاشة، الموضع النهائي)."""
    from PIL import Image

    from . import reel_cartoon
    w, h = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    side = int((reel_cartoon.ccfg(cfg).get("cast") or {}).get("side", 60))
    imgs = [Image.open(p["file"]).convert("RGBA") for p in pieces]
    # أزل الهامش الشفاف المشترك دون تغيير مواضع الطبقات النسبية.
    boxes = [box for im in imgs if (box := im.getbbox())]
    if boxes and len({im.size for im in imgs}) == 1:
        bounds = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                  max(b[2] for b in boxes), max(b[3] for b in boxes))
        imgs = [im.crop(bounds) for im in imgs]
    cx, cy, cw, ch = reel_cartoon.canvas_box(imgs[0].size, (side, int(band[0]), w - side, int(band[1])))
    sc = cw / max(imgs[0].size[0], 1)
    out = []
    for k, (p, img) in enumerate(zip(pieces, imgs)):
        bb = img.getbbox() or (0, 0, img.size[0], img.size[1])
        part = img.crop(bb)
        pw, ph = max(int(round(part.size[0] * sc)), 2), max(int(round(part.size[1] * sc)), 2)
        x, y = cx + int(round(bb[0] * sc)), cy + int(round(bb[1] * sc))
        sx, sy = reel_cartoon.start_pos(str(p.get("enter") or "bottom"), (x, y, pw, ph), w, h)
        png = tmp / f"hook_layer_{i}_{k}.png"
        part.resize((pw, ph), Image.LANCZOS).save(png, "PNG")
        out.append((png, sx, sy, x, y))
    return out


def enter_pos(t: float, start: float, end: float, t0: float, cfg) -> float:
    """موضع قطعة الكاريكاتير عند t (دالة خالصة): ثابت عند start قبل t0، ثم ينزلق إلى end خلال reel.cartoon.enter_seconds بتباطؤ
    تكعيبي في آخره، ثم يثبت. توأم _enter_expr حرفًا بحرف."""
    d = max(float((cfg.path("reel.cartoon") or {}).get("enter_seconds", 0.7)), 0.01)
    p = min(max((t - t0) / d, 0.0), 1.0)
    return start + (end - start) * (1 - (1 - p) ** 3)


def _enter_expr(start: int, end: int, t0: float, cfg) -> str:
    """تعبير ffmpeg لـenter_pos بالمعادلة نفسها (overlay يُقيَّم بالمتغير t لكل إطار)."""
    d = max(float((cfg.path("reel.cartoon") or {}).get("enter_seconds", 0.7)), 0.01)
    p = f"min(max((t-{_fmt(t0)})/{_fmt(d)},0),1)"
    return f"{int(start)}+({int(end) - int(start)})*(1-(1-{p})*(1-{p})*(1-{p}))"


def closing_uses_pre(entries: list | None, ws: int, we: int, cfg) -> tuple[bool, float]:
    """هل تصلح ثواني [ws، we) خلفيةً للختام؟ (Issue #1621، R6) دالة خالصة. تصلح فقط إن كانت مصنَّفة في مسح الهوك و event_footage في
    ≥ closing.pre_footage_ratio منها؛ غير المصنَّفة تُحسب غير لقطات، وبلا تصنيف (هوك يدوي) ← لا. تعيد (الصلاحية، النسبة): الثواني
    التي تسبق الهوك قد تكون مقدّمة مذيعة فيظهر وجهها تحت ضباب «برأيك»."""
    n = int(we) - int(ws)
    if not entries or n <= 0:
        return False, 0.0
    kinds = {int(e["sec"]): e.get("kind") for e in entries}
    ratio = sum(1 for sec in range(int(ws), int(we)) if kinds.get(sec) == "event_footage") / n
    return ratio >= float(cfg.path("reel.render.closing.pre_footage_ratio", 0.8)), ratio


def _pre_hook_entries(draft: dict, state) -> list | None:
    """ثواني فيديو الهوك المصنَّفة قبل بدايته ({sec, kind}) من مسح هذا التركيب؛ هوك يدوي أو بلا تصنيف ← None (الختام يجمّد)."""
    hv = draft.get("hook_video")
    if not isinstance(hv, dict) or hv.get("source") in (None, "", "manual") or hv.get("start") is None:
        return None
    classified = (getattr(state, "classified", None) or {}).get(hv.get("video_id")) or {}
    start = int(hv["start"])
    out = []
    for t, e in classified.items():
        for k in range(max(int(e.get("step") or 1), 1)):
            if int(t) + k < start:
                out.append({"sec": int(t) + k, "kind": e.get("kind")})
    return out or None


def _closing_scene(i: int, scene: dict, channels: str, credit: str, hook_info: dict, draft: dict, voice: str, cfg, deps: Deps,
                   tmp: Path, out: Path, notes: list, crops: dict | None, lead: float, track_ctx: dict | None = None,
                   cont_bg: tuple | None = None, bg_start: float = 0.0) -> float:
    """مشهد الختام الموحَّد (Issue #1602، P1a-2) بدل question+outro. الراوي يقرأ السؤال (بلا واو العطف) عند plan[voice] والسؤال تحت
    «برأيك..» ينزل كلمة كلمة ويختفي عند plan[logo]؛ الشعار ينزل من الزاوية (التمريرة الأخيرة) ثم تظهر المعلومات تحته وتختفي.
    الخلفية بالأولوية: (أ) pre_hook: النافذة [start − total، start] من فيديو الهوك نفسه مكتومة فآخر إطار هنا هو ما يسبق أول إطار
    من الهوك مباشرة (ب) freeze: أول إطار من الهوك (لقطته أو صورته عند بدء حركتها) يقترب من closing.freeze_zoom إلى 1.0 عند آخر
    إطار (ج) الكحلي الثابت بلا هوك. الضباب ينتهي بقيمة loop.fog_start فيطابق آخر إطار أول إطار. يعيد مدة المشهد.
    خ2 (8/11): بين (أ) و(ب) «track»: حين بُني شريط الخلفية يُكمل الختام آخر قطعة فيه (أو سلسلة لم تُعرض) فيستمر الفيديو، ثم يمتزج في
    آخر closing.join_mix ثانية بأول إطار من الهوك (لقطته أو صورته أو إطار المواجهة أو الكحلي) فيكون آخر إطار هو أول إطار."""
    rcfg, cl = cfg.path("reel.render"), cfg.path("reel.render.closing")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    text = closing_question_text(scene.get("text", ""), cfg)
    # Q5: «برأيك» تُقرأ أولًا ثم وقفة label_pause ثم السؤال؛ صوتاهما يُوصلان بصمت الوقفة في ملف واحد يبدأ عند plan[voice]
    label_text = reel_spoken.closing_label(cfg, text)
    label_audio, lab_s = None, 0.0
    # قضية 2027: «برأيك» نداءً وحدها كلمة واحدة بلا جارة ولا علامة، فقطع مولّد الصوت نصفها الثاني («برأ…»). مع closing.label_joined
    # تُقرأ في نداء السؤال نفسه («برأيك، السؤال؟») فتأخذ نبرة الجملة ووقفتها الطبيعية عند الفاصلة، وزمن ظهورها أول كلمة من الجملة
    joined_label = bool(label_text) and bool(cl.get("label_joined"))
    if label_text and not joined_label:
        label_audio, lparts = _speech(label_text, voice, cfg, deps, tmp, f"s{i:02d}l")
        lab_s = sum(d for _, d in lparts)
    if joined_label:
        audio, parts = _speech(f"{label_text}، {text}", voice, cfg, deps, tmp, f"s{i:02d}")
    else:
        audio, parts = _speech(text, voice, cfg, deps, tmp, f"s{i:02d}")
    q = sum(d for _, d in parts)
    plan = closing_plan(q, cfg, lead, label_seconds=lab_s)
    if label_audio is not None:
        joined = tmp / f"closing_{i}_voice.wav"
        deps.run(_base("-i", str(label_audio), "-f", "lavfi", "-t", _fmt(float(cl["label_pause"])), "-i",
                       f"anullsrc=r={rcfg.get('audio_rate', 48000)}:cl=stereo", "-i", str(audio), "-filter_complex",
                       "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]", "-map", "[a]", str(joined)))
        audio = joined
    total = plan["total"]
    times = narration_word_times(parts, plan["question"], cfg)
    if joined_label:
        # الكلمة الأولى «برأيك» وما بعدها كلمات السؤال؛ عدد مختلف (التشكيل) ← التوزيع بالحروف على الجملة كما تُعرض
        n_label = len(label_text.split())
        if len(times) != n_label + len(text.split()):
            times = narration_word_times([(f"{label_text} {text}", q)], plan["question"], cfg)
        times = times[n_label:]
    elif len(times) != len(text.split()):
        # التشكيل قد يغيّر عدد الكلمات: يوزَّع الزمن على كلمات السؤال المعروض بالحروف على مدة الكلام كله
        times = narration_word_times([(text, q)], plan["question"], cfg)
    qframes = closing_text_frames(cfg, text, times, total, tmp, f"cq{i}", label_at=plan["voice"] if label_text else None)
    lst = tmp / f"closing_{i}_words.txt"
    lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in qframes) + f"file '{qframes[-1][0]}'\n", encoding="utf-8")
    info_png = _save(frame_outro(cfg, channels, credit=credit, transparent=True), tmp / f"closing_info_{i}.png")
    fog_png = _save(fog_layer(cfg), tmp / f"closing_fog_{i}.png")
    mode, hv = hook_info.get("mode"), draft.get("hook_video")
    pre, ws, we, pre_ratio = None, 0, 0, None
    use_pre = False
    if cont_bg is None and mode == "clip" and isinstance(hv, dict) and hv.get("video_id") and hv.get("start") is not None \
            and int(hv["start"]) >= total:
        ws, we = int(math.floor(int(hv["start"]) - total)), int(hv["start"])
        use_pre, pre_ratio = closing_uses_pre(hook_info.get("pre_entries"), ws, we, cfg)
        if not use_pre:
            log.info("نافذة ما قبل الهوك ليست لقطات حدث (%.0f%%) فيُجمَّد أول إطار", pre_ratio * 100)
    if use_pre:
        try:
            pre = _download_with_retries(deps, rcfg, str(hv["video_id"]), ws, we, tmp / f"closing_pre_{i}.mp4")
        except Exception as exc:  # noqa: BLE001 -- النافذة تحسين: يرجع الختام إلى التجميد
            log.warning("تعذّر تنزيل نافذة ما قبل الهوك: %s", reel_clips.scrub_text(str(exc))[:120])
    track_clip, tpiece = None, None
    if cont_bg is None and pre is None and track_ctx and track_ctx.get("pieces") and cl.get("track", True):
        tpiece = reel_bgtrack.closing_piece(track_ctx["pieces"], track_ctx.get("chains") or [], track_ctx.get("hook"), total, cfg)
        if tpiece is not None:
            try:
                track_clip = _download_with_retries(deps, rcfg, tpiece["video_id"], int(math.floor(tpiece["start"])),
                                                    int(math.ceil(tpiece["start"] + total)), tmp / f"closing_track_{i}.mp4")
            except Exception as exc:  # noqa: BLE001 -- يرجع الختام إلى التجميد
                log.warning("تعذّر تنزيل خلفية الختام: %s", reel_clips.scrub_text(str(exc))[:120])
    zf, tz = _fmt(float(cl["freeze_zoom"])), _fmt(total)
    # التكبير الزمني: 1.10 عند البداية و1.0 تمامًا عند آخر إطار (scale بتقييم كل إطار ثم اقتطاع مركزي بمقاس الشاشة)
    zexpr = f"max(1,1+({zf}-1)*(1-t/{tz}))"
    zoom = f"scale=w='trunc({w}*{zexpr}/2)*2':h='trunc({h}*{zexpr}/2)*2':eval=frame:flags=bilinear,crop={w}:{h}"
    if cont_bg is not None:
        # الخلفية المتصلة: تكمل من زمن الريل نفسه، ثم تمتزج في آخر join_mix بإطار الريل الأول (الخلفية عند 0) فيتصل الريل عند
        # إعادته تلقائيًا كما في خ2
        src = "continuous"
        cbg, cplan = cont_bg
        join = min(float(cl.get("join_mix", 1.2)), total / 2)
        hold = min(float(cl.get("join_hold", 0.2)), total / 4)
        inputs = _bg_input(cbg, cplan.get("track"), bg_start)
        first, extra_in = _continuous_first_frame(cbg, cplan, cfg, join + hold)
        base = (f"{_bg_crop(cfg, _pan_of(cplan), bg_start, cplan.get('track'))},fps={fps},format=yuv420p,"
                f"trim=duration={tz},setpts=PTS-STARTPTS,settb=AVTB,fps={fps}[m0];{first.replace('{i}', '5')}[m1];"
                f"[m0][m1]xfade=transition=fade:duration={_fmt(join)}:offset={_fmt(total - join - hold)},fps={fps}[b]")
    elif pre is not None:
        src = "pre_hook"
        # قصّ الهوك الفعلي نفسه بلا كشف ثانٍ لشريط القناة: كشف جديد قد يختلف فتظهر قفزة عند الإعادة المتصلة (P1b)
        dur = float(deps.probe(pre) or (we - ws))
        inputs = ["-i", str(pre)]
        base = (f"[0:v]trim=start={_fmt(max(dur - total, 0.0))},setpts=PTS-STARTPTS,{hook_info['cexpr']},"
                f"scale={w}:{h},tpad=stop_mode=clone:stop_duration={tz},fps={fps}[b]")
    elif track_clip is not None:
        src = "track"
        join = min(float(cl.get("join_mix", 1.2)), total / 2)
        # آخر join_hold ثانية أول إطار الهوك خالصًا (المزج اكتمل قبلها): آخر إطار مطابق حرفًا لا بنسبة 97% من المزج
        hold = min(float(cl.get("join_hold", 0.2)), total / 4)
        inputs = ["-i", str(track_clip)]
        off = max(tpiece["start"] - math.floor(tpiece["start"]), 0.0)
        cexpr = _hook_crop(track_clip, cfg, deps, None, video_id=tpiece["video_id"], channel=tpiece.get("channel", ""), notes=notes)
        first, extra_in = _hook_first_frame(hook_info, cfg, join + hold)
        base = (f"[0:v]trim=start={_fmt(off)},setpts=PTS-STARTPTS,{cexpr},scale={w}:{h},fps={fps},format=yuv420p,"
                f"tpad=stop_mode=clone:stop_duration={tz},trim=duration={tz},setpts=PTS-STARTPTS,settb=AVTB,fps={fps}[m0];"
                f"{first.replace('{i}', '5')}[m1];"
                f"[m0][m1]xfade=transition=fade:duration={_fmt(join)}:offset={_fmt(total - join - hold)},fps={fps}[b]")
    elif mode == "clip":
        src = "freeze"
        inputs = ["-i", str(hook_info["clip"])]
        base = (f"[0:v]{hook_info['cexpr']},scale={w}:{h},trim=end_frame=1,setpts=PTS-STARTPTS,loop=loop=-1:size=1:start=0,"
                f"setpts=N/{fps}/TB,fps={fps},{zoom}[b]")
    elif mode == "image":
        src = "freeze"
        inputs = ["-i", str(hook_info["bgpng"])]
        base = f"{_still_bg_prefix(fps)}crop={w}:{h}:x={_fmt(hook_info['x0'])}:y='(ih-oh)/2',fps={fps},{zoom}[b]"
    else:
        src = "navy"
        r, g, bl = imaging.hex_rgb(cfg.path("brand.primary_color"))
        inputs = ["-f", "lavfi", "-i", f"color=c=0x{r:02X}{g:02X}{bl:02X}:s={w}x{h}:r={fps}"]
        base = f"[0:v]fps={fps}[b]"
    if crops is not None:
        crops["closing"] = {"source": src, **({"pre_footage": round(pre_ratio, 3)} if pre_ratio is not None else {}),
                            **({"video_id": tpiece["video_id"], "start": round(tpiece["start"], 2), "how": tpiece["how"]}
                               if src == "track" else {})}
    if src == "freeze":
        notes.append(cfg.path("reel.render.texts.comment_closing_freeze"))
    elif src == "track":
        notes.append(cfg.path("reel.render.texts.comment_closing_track").format(channel=tpiece.get("channel", "")))
    if src not in ("track", "continuous"):
        extra_in = []
    expr = _closing_fog_expr(cfg, plan, var="T")
    vg = (base + ";"
          f"[1:v]format=rgba,split[fa][fb];[fa]alphaextract,scale={w // 8}:{h // 8},format=gray,"
          f"geq=lum='lum(X,Y)*{expr}',scale={w}:{h},format=gray[fm];[fb][fm]alphamerge[fog];[b][fog]overlay=0:0:shortest=1[bf];"
          f"[2:v]fps={fps},format=rgba,fade=t=out:st={_fmt(plan['logo'])}:d={_fmt(float(cl['question_fade']))}:alpha=1[t];"
          f"[4:v]fps={fps},format=rgba,fade=t=in:st={_fmt(plan['info_in'])}:d={_fmt(float(cl['info_in']))}:alpha=1,"
          f"fade=t=out:st={_fmt(plan['info_out'])}:d={_fmt(float(cl['info_out']))}:alpha=1[inf];"
          f"[bf][t]overlay=0:0:shortest=1[v1];[v1][inf]overlay=0:0:shortest=1,format=yuv420p[v]")
    rate = rcfg.get("audio_rate", 48000)
    ag = f"[3:a]aresample={rate},aformat=channel_layouts=stereo,adelay={int(round(plan['voice'] * 1000))}:all=1,apad[a]"
    loop = ["-loop", "1", "-framerate", str(fps)]
    deps.run(_base(*inputs, *loop, "-i", str(fog_png), "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio),
                   *loop, "-i", str(info_png), *extra_in, "-filter_complex", vg + ";" + ag, "-map", "[v]", "-map", "[a]",
                   "-t", _fmt(total), *_enc(rcfg), str(out)))
    return total


def _continuous_first_frame(cbg: Path, cplan: dict, cfg, seconds: float) -> tuple[str, list[str]]:
    """إطار الخلفية المتصلة عند زمن الريل 0 صورةً ثابتة بطول seconds (سلسلة تبدأ بـ[{i}:v]، مُدخلها) لمزج آخر الختام به."""
    rcfg = cfg.path("reel.render")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    tail = f",fps={fps},format=yuv420p,trim=duration={_fmt(seconds)},setpts=PTS-STARTPTS,settb=AVTB,fps={fps}"
    track = cplan.get("track")
    if track is not None:
        return (f"[{{i}}:v]trim=end_frame=1,setpts=PTS-STARTPTS,loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB" + tail,
                ["-i", str(track)])
    x = pan_x(0.0, *_pan_of(cplan))
    return (f"[{{i}}:v]loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB,crop={w}:{h}:x={_fmt(x)}:y='(ih-oh)/2'" + tail,
            ["-i", str(cbg)])


def _hook_first_frame(hook_info: dict, cfg, seconds: float) -> tuple[str, list[str]]:
    """أول إطار من الهوك صورةً ثابتة بطول seconds للمزج في آخر الختام (خ2): (سلسلة فلتر تبدأ بـ[{i}:v] بلا وسم، مُدخلها). الإطار
    نفسه الذي يبني منه التجميد القديم: لقطة الهوك بقصّها، أو صورته عند x0 (والمواجهة إطارها الأول)، وإلا الكحلي."""
    rcfg = cfg.path("reel.render")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    tail = f",fps={fps},format=yuv420p,trim=duration={_fmt(seconds)},setpts=PTS-STARTPTS,settb=AVTB,fps={fps}"
    mode = hook_info.get("mode")
    if mode == "clip" and hook_info.get("clip"):
        return (f"[{{i}}:v]{hook_info['cexpr']},scale={w}:{h},trim=end_frame=1,setpts=PTS-STARTPTS,loop=loop=-1:size=1:start=0,"
                f"setpts=N/{fps}/TB" + tail, ["-i", str(hook_info["clip"])])
    if mode == "image" and hook_info.get("bgpng"):
        return (f"[{{i}}:v]loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB,crop={w}:{h}:x={_fmt(float(hook_info.get('x0') or 0))}:"
                f"y='(ih-oh)/2'" + tail, ["-i", str(hook_info["bgpng"])])
    r, g, b = imaging.hex_rgb(cfg.path("brand.primary_color"))
    return f"[{{i}}:v]null" + tail, ["-f", "lavfi", "-t", _fmt(seconds + 1), "-i", f"color=c=0x{r:02X}{g:02X}{b:02X}:s={w}x{h}:r={fps}"]


def _qcard_scene(i: int, scene: dict, audio: Path, parts: list, out: Path, cfg, deps: Deps, tmp: Path, lead: float,
                 nar_bg: Path | None = None, nar_plan: dict | None = None, bg_start: float = 0.0,
                 broll: list | None = None) -> float:
    """بطاقة السؤال (Issue #1613، P2b): مشهد الراوي ذو role=question. كلمات السؤال تنزل كلمة كلمة بتزامن صوت الراوي (يتأخر بـlead)
    عند qcard.text_top فوق خلفية الراوي نفسها: الصورة المتحركة من حيث انتهى ما قبلها (bg_start) ثم لقطات الحدث ثم الضباب الكحلي
    بدل التظليل، في أمر ffmpeg واحد. بلا خلفية: الكحلي الثابت والنص فوقه بلا ضباب. المدة = الكلام + qcard.tail + lead؛ آخر إطار
    يبقى حتى نهاية المشهد كي يستقر السؤال لحظة قبل الإجابات."""
    rcfg, qc = cfg.path("reel.render"), cfg.path("reel.render.qcard")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    text = scene.get("text", "")
    speech = sum(d for _, d in parts)
    seconds = scene_seconds(speech, speech_tail(cfg, float(qc["tail"])), lead)
    # المؤثر الصاعد ينتهي حين تبدأ كلمات السؤال بالنزول (lead)، فيبدأ قبله بطوله تقريبًا ولو وقع في آخر المشهد السابق
    sfx_note(out, lead + float((sfx_mix_cfg(cfg).get("offset") or {}).get("riser", -1.0)), "riser", cfg)
    times = narration_word_times(parts, lead, cfg)
    if len(times) != len(text.split()):
        # التشكيل قد يغيّر عدد الكلمات: يوزَّع الزمن على كلمات السؤال المعروض بالحروف على مدة الكلام كله
        times = narration_word_times([(text, speech)], lead, cfg)
    frames = word_drop_frames(cfg, text, times, seconds, int(qc["text_top"]), tmp, f"qc{i}", size_key="question")
    lst = tmp / f"qcard_{i}_words.txt"
    lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in frames) + f"file '{frames[-1][0]}'\n", encoding="utf-8")
    afilter = f"adelay={int(round(lead * 1000))}:all=1,apad" if lead > 0 else "apad"
    if nar_bg is None or nar_plan is None:
        r, g, bl = imaging.hex_rgb(cfg.path("brand.primary_color"))
        vg = f"[0:v]fps={fps}[b];[1:v]fps={fps},format=rgba[t];[b][t]overlay=0:0:shortest=1,format=yuv420p[v];[2:a]{afilter}[a]"
        deps.run(_base("-f", "lavfi", "-i", f"color=c=0x{r:02X}{g:02X}{bl:02X}:s={w}x{h}:r={fps}",
                       "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio), "-filter_complex", vg,
                       "-map", "[v]", "-map", "[a]", "-t", _fmt(seconds), *_enc(rcfg), str(out)))
        return seconds
    track = nar_plan.get("track")
    vg = _bg_crop(cfg, _pan_of(nar_plan), bg_start, track)
    extra: list[str] = []
    cur = "[p0]"
    vg += "[p0];"
    for j, bl in enumerate(broll or []):
        extra += ["-i", str(bl["clip"])]
        a, b = _fmt(bl["a"]), _fmt(bl["b"])
        vg += (f"[{3 + j}:v]{bl['cexpr']},scale={w}:{h},fps={fps},setpts=PTS-STARTPTS+{a}/TB[c{j}];"
               f"{cur}[c{j}]overlay=0:0:enable='between(t,{a},{b})'[p{j + 1}];")
        cur = f"[p{j + 1}]"
    fog_i = 3 + len(broll or [])
    # الضباب: سلسلة P1a نفسها (ألفا الطبقة تُستخرج وتُصغَّر ÷8 ثم geq بالزمن T ثم تُكبَّر وتُدمج ثانيةً بالألوان)
    vg += (f"[{fog_i}:v]format=rgba,split[fa][fb];[fa]alphaextract,scale={w // 8}:{h // 8},format=gray,"
           f"geq=lum='lum(X,Y)*{_qcard_fog_expr(cfg, lead, var='T')}',scale={w}:{h},format=gray[fm];[fb][fm]alphamerge[fog];"
           f"{cur}fps={fps}[bb];[bb][fog]overlay=0:0:shortest=1[bf];"
           f"[1:v]fps={fps},format=rgba[t];[bf][t]overlay=0:0:shortest=1,format=yuv420p[v];[2:a]{afilter}[a]")
    fog_png = _save(fog_layer(cfg), tmp / f"qcard_fog_{i}.png")
    deps.run(_base(*_bg_input(nar_bg, track, bg_start), "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio), *extra,
                   "-loop", "1", "-framerate", str(fps), "-i", str(fog_png), "-filter_complex", vg,
                   "-map", "[v]", "-map", "[a]", "-t", _fmt(seconds), *_enc(rcfg), str(out)))
    return seconds


def _clip_layers(i: int, scene: dict, clip: dict, cfg, deps: Deps, tmp: Path, speakers: dict, notes: list,
                 cover: bool | None = None, visible_end: float | None = None) -> tuple[tuple[Path, Path], list | None]:
    """طبقتا المقطع (الثابتة والشريط) وتيار حالات الترجمة: اسم المتحدث المقروء من الشاشة يغيّر نص الشريط نفسه فيُطبَّق قبل رسمه،
    والترجمة كلمةً كلمة بتزامن كلامه (Issue #1592، R5h): النص المجلوب إن وُجد وإلا توزيع متساوٍ. مستخرجة من _assemble لتشترك فيها
    المشاهد الكاملة ولوحة الإجابات (P2c-1)؛ cover=False في اللوحة لأن الإطار لا يبلغ أسفل الشاشة فلا غطاء كحلي."""
    _apply_chyron(scene, clip, cfg, deps, speakers, notes, i)
    # Q6 (Issue #1660): النص المنطوق/المترجم لفكرة المقطع (display_text) يحلّ محل quote_arabic في المشهد المركَّب وحده
    qtext = (clip.get("display_text") or scene.get("quote_arabic") or "").strip()
    qframes = None
    lang = (clip.get("span") or {}).get("lang") or scene.get("language")
    mode = "line" if str(lang or "ar").lower() not in ("ar", "ara", "arabic", "") else "word"
    # Keep foreign-language translations, but leave Arabic voice-only cards free of text.
    quiet_card = bool(clip.get("audio_only")) and mode == "word"
    if cfg.path("reel.render.cinematic.enabled"):
        mode = "line"
    if qtext and not quiet_card:
        segs = clip.get("segs") or []
        times = quote_word_times(len(qtext.split()), clip["seconds"], segs, clip.get("wstart", 0.0), cfg, visible_end)
        # Q4 (Issue #1654): كلام غير عربي تنزل ترجمته سطرًا كاملًا لا كلمة كلمة (قرار صاحب المشروع)؛ العربي كما كان.
        # Q6: لغة الصوت من النص المجلوب إن عُرفت (الصوت المدبلج عربي وإن كانت النقطة من غيره)
        qframes = quote_frames(cfg, qtext, times, clip["seconds"], tmp, f"quote_{i}", mode)
        clip["quote_mode"] = mode
        clip["quote_sync"] = clip.get("sync") or ("transcript" if segs else "uniform")
    static, band = (frame_clip_layers(cfg, scene, quote=qframes is None and not quiet_card) if cover is None
                    else frame_clip_layers(cfg, scene, cover=cover, quote=qframes is None and not quiet_card))
    return (_save(static, tmp / f"overlay_{i}_static.png"), _save(band, tmp / f"overlay_{i}_band.png")), qframes


def shown_fractions(clip: dict, fractions: list, cfg) -> list:
    """كسور العيّنات (من الملف) داخل المدى المعروض من المقطع (الاقتطاع trim أو التجميد freeze) لا الملف كله (قضية 2007): ملف
    التنزيل أوسع من الكلام بهامش، فعيّنة عند 0.2 من الملف قد تقع على مقدّمة قبل القطع ووجهٍ لا يُعرض. بلا مدى أو بلا مدة ← كما هي."""
    if not (cfg.path("reel.render.crop.recenter") or {}).get("shown_samples", True):
        return fractions
    dur = float(clip.get("file_seconds") or 0)
    tr, fz = clip.get("trim"), clip.get("freeze")
    if bool(fz) and float(fz["src1"]) - float(fz["src0"]) > 0.1:
        a, b = float(fz["src0"]), float(fz["src1"])
    elif tr:
        a, b = float(tr[0]), float(tr[1])
    else:
        return fractions
    if dur <= 0 or not 0 <= a < b:
        return fractions
    b = min(b, dur)
    return [round((a + float(f) * (b - a)) / dur, 4) for f in fractions]


def recenter_static(samples: list, x: int, w: int, cfg) -> float | None:
    """مركز جديد لنافذة ثابتة لا يقع فيها وجه المتكلم المعروض (دالة خالصة، قضية 2007): samples [(ثانية المشهد، مركز الوجه)]؛
    إن وقع أقل من recenter.min_inside منها داخل [x + margin·w، x + w − margin·w] يعاد وسيطها، وإلا None (النافذة كما هي).
    لا عيّنات أو مطفأ ← None."""
    rc = cfg.path("reel.render.crop.recenter") or {}
    if not rc.get("enabled") or not samples or not w:
        return None
    m = float(rc.get("margin", 0.1)) * float(w)
    inside = sum(1 for _t, c in samples if x + m <= float(c) <= x + w - m) / len(samples)
    if inside >= float(rc.get("min_inside", 0.6)):
        return None
    cs = sorted(float(c) for _t, c in samples)
    return cs[len(cs) // 2]


def _follow_samples(clip: dict, path: list, cfg) -> list[tuple[float, float]]:
    """[(ثانية المشهد، مركز الوجه الأفقي)] من مسار الوجه المتكلم (فهارس لقطات الكشف): الفهرس ÷ معدل اللقطات = ثانية الملف،
    ثم ثانية المشهد بحسب الاقتطاع (trim) أو التجميد (freeze، فما قبل الكلام وما بعده إطار مجمَّد لا يتحرك فيه الوجه).
    ما يقع خارج المعروض يُهمل، فلا تتحرك الكاميرا إلى موضع لا يُرى."""
    dur = float(clip.get("file_seconds") or clip.get("seconds") or 0)
    rate = face_sample_rate(dur, cfg)
    if not rate:
        return []
    out: list[tuple[float, float]] = []
    for k, center in path or []:
        t_scene = _scene_time(clip, float(k) / rate)
        if t_scene is not None:
            out.append((round(t_scene, 3), float(center)))
    return out


def _scene_time(clip: dict, tau: float) -> float | None:
    """ثانية الملف ← ثانية المشهد بحسب الاقتطاع (trim) أو التجميد (freeze)؛ None لما يقع خارج المعروض."""
    tr, fz = clip.get("trim"), clip.get("freeze")
    if bool(fz) and float(fz["src1"]) - float(fz["src0"]) > 0.1:
        if not float(fz["src0"]) <= tau <= float(fz["src1"]):
            return None
        return float(fz["pre"]) + tau - float(fz["src0"])
    if tr:
        if not float(tr[0]) <= tau <= float(tr[1]):
            return None
        return tau - float(tr[0])
    return tau


def _follow_cuts(clip: dict, cuts: list) -> list[float]:
    """لحظات القطع بثواني المشهد (ما خارج المعروض يُهمل)."""
    out = []
    for c in cuts or []:
        t = _scene_time(clip, float(c))
        if t is not None:
            out.append(round(t, 3))
    return out


def _shot_zoom(clip, sh, frame_crop, cut, anchors, cfg):
    """Only compensate a confirmed change of scale across a cut, never zoom on head movements."""
    from statistics import median

    sizes = clip.get("screen_sizes") or []
    if len(sizes) != len(anchors):
        return
    groups = [[], []]
    h = frame_crop["h"]
    for (t, _), (cy, height) in zip(anchors, sizes):
        if not all(type(v) in (int, float) and 0 < v < 1 for v in (cy, height)):
            return
        y = (cy * sh - frame_crop["y"]) / h
        groups[int(t >= cut)].append((y, height * sh / h))
    if any(len(g) < 2 for g in groups):
        return
    heights = [median(v for _, v in g) for g in groups]
    small = int(heights[1] < heights[0])
    group = groups[small]
    if any(abs(v - heights[small]) > 0.25 * heights[small] or not 0.2 <= y <= 0.6 for y, v in group):
        return
    limit = float(cfg.path("reel.render.crop.follow.max_shot_zoom", 1))
    zoom = min(limit, min(max(heights), 0.45) / heights[small])
    if zoom >= 1.25:
        clip["crop"]["shot_zoom"] = {"cut": cut, "after": bool(small), "zoom": round(zoom, 3),
                                     "y": round(median(y for y, _ in group), 3)}


def _shot_filter(crop, frame, cfg):
    shot = crop.get("shot_zoom")
    if not shot:
        return ""
    fps = int(cfg.path("reel.render.fps"))
    op = "gte" if shot["after"] else "lt"
    z = f"if({op}(in,{round(shot['cut'] * fps)}),{shot['zoom']},1)"
    return (f",fps={fps},zoompan=z='{z}':x='iw/2-iw/zoom/2':y='ih*{shot['y']}-ih*0.4/zoom'"
            f":d=1:s={frame[2]}x{frame[3]}:fps={fps}")


def _screen_camera(clip, sw, sh, content, frame_crop, keys, cuts, cfg):
    """Keep dense tracking when it agrees with the speaker. Recover drift from the existing screen check."""
    fc = cfg.path("reel.render.crop.follow") or {}
    positions = clip.get("screen_positions") or []
    if clip.get("crop_redo") or not fc.get("enabled") or len(positions) < 4 or frame_crop["mode"] != "full_height":
        return keys
    w = frame_crop["w"]
    dead = w * float(fc.get("deadzone", 0.15))
    anchors = []
    for tau, x in positions:
        t = _scene_time(clip, tau)
        if t is None or (anchors and t <= anchors[-1][0]) or type(x) not in (int, float) or not 0 < x < 1:
            return keys
        center = x * sw
        left = crop_x_for_center(content, w, center)
        if abs(left + w / 2 - center) > 0.35 * w:
            return keys
        anchors.append((t, left))
    # A single isolated jump is not reliable evidence for moving the camera.
    for (_, a), (_, b), (_, c) in zip(anchors, anchors[1:], anchors[2:]):
        if abs(a - c) <= dead and min(abs(b - a), abs(b - c)) > dead:
            return keys
    current = keys or [(0, frame_crop["x"])]
    if any(abs(camera_x(t, current) - x) > dead for t, x in anchors):
        path = [(0.0, anchors[0][1])]
        for t, x in anchors:
            prev = path[-1][1]
            jumps = [cut for cut in cuts if path[-1][0] < cut <= t]
            if len(jumps) > 1:
                return keys
            if jumps and abs(x - prev) > dead:
                cut = jumps[0]
                path.extend([(max(path[-1][0], cut - float(fc.get("cut_ramp", 0.001))), prev), (cut, x)])
            path.append((t, x if abs(x - prev) > dead else prev))
        if camera_moves(path) > int(fc.get("max_moves", 4)):
            return keys
        keys = path
    if len(cuts) == 1:
        _shot_zoom(clip, sh, frame_crop, cuts[0], anchors, cfg)
    clip["crop"]["screen_anchors"] = anchors
    return keys


def _local_shot_centers(clip, start, stop, anchor, cfg):
    """ثبّت لقطة استوديو ذات شاهد واحد بعينات محلية داخل القطع نفسه. الشك يعيد العرض الكامل."""
    import io

    follow = cfg.path("reel.render.crop.follow") or {}
    minimum = float(cfg.path("reel.render.crop.frame_check.min_face", 0.12))
    n = max(3, int(follow.get("confirm_samples", 2)))
    # تحويل زمن المشهد إلى زمن المصدر، مع استبعاد حافتي التجميد والقطع.
    offset = float((clip.get("trim") or [0])[0])
    freeze = clip.get("freeze") or {}
    if freeze and freeze["src1"] - freeze["src0"] > 0.1:
        offset = freeze["src0"] - freeze["pre"]
        start, stop = max(start, freeze["pre"]), min(stop, freeze["src1"] - offset)
    step = (stop - start) / n
    if (n - 1) * step < float(follow.get("confirm_seconds", 0.6)):
        return []
    times = [offset + start + (k + 0.5) * step for k in range(n)]
    centers = []
    try:
        for raw in _screen_jpegs(clip["file"], times, cfg):
            with Image.open(io.BytesIO(raw)) as img:
                boxes = imaging.face_boxes(img)
                if len(boxes) != 1:
                    return []
                x, _, w, h = boxes[0]
                cx = (x + w / 2) / img.width
                # لا تستبدل خريطة أو شاشة مقسومة بوجه صغير على طرف الشاشة.
                if h < minimum * img.height or abs(cx - anchor) > float(follow.get("deadzone", 0.15)):
                    return []
                centers.append(cx)
    except Exception as exc:  # noqa: BLE001 -- التعذّر لا يسقط المقطع
        log.warning("تعذّر تأكيد تأطير المتحدث محليًا: %s", str(exc)[:100])
        return []
    return centers if len(centers) == n else []


def _speaker_shots(clip, times, frames, cfg):
    """Only crop shots bounded by local scene cuts and corroborated by the existing screen check."""
    from statistics import median

    follow = cfg.path("reel.render.crop.follow") or {}
    need = max(2, int(follow.get("confirm_samples", 2)))
    if not follow.get("enabled") or not any(
            f["speaker_visible"] == "yes" or f.get("pane_left") is not None for f in frames):
        return []
    end = float(clip.get("seconds") or 0)
    cuts = [t for t in _follow_cuts(clip, _scene_cuts(clip["file"], cfg)) if 0 < t < end]
    samples = [(_scene_time(clip, t), f) for t, f in zip(times, frames)]
    if any(t is None for t, _ in samples):
        return []
    shots = []
    for start, stop in zip([0.0, *cuts], [*cuts, end]):
        group = [(t, f) for t, f in samples if start <= t < stop]
        pane = reel_director.split_focus(group, follow)
        if pane:
            shots.append((start, stop, *pane))
            continue
        if not cuts or not group or any(f["speaker_visible"] != "yes" for _, f in group):
            continue
        xs = [f.get("center_x") for _, f in group]
        if any(type(x) not in (int, float) or not 0 < x < 1 for x in xs):
            continue
        if len(group) < need or group[-1][0] - group[0][0] < float(follow.get("confirm_seconds", 0.6)):
            extra = _local_shot_centers(clip, start, stop, median(xs), cfg)
            if not extra:
                continue
            xs.extend(extra)
        if max(xs) - min(xs) > float(follow.get("deadzone", 0.15)):
            continue
        shots.append((start, stop, round(median(xs), 4)))
    return shots


def _mixed_screen_filter(w, h, shots, cfg):
    """Preserve both edges for graphics, split screens and inconclusive shots."""
    full = _split_screen_filter(w, h, cfg)
    if not shots:
        return full
    panes = [shot for shot in shots if len(shot) == 5]
    if panes:
        normal = [shot for shot in shots if len(shot) == 3]
        graph = [f"split={1+len(panes)}[basepane]" + "".join(f"[pane{i}]" for i in range(len(panes))),
                 f"[basepane]{_mixed_screen_filter(w, h, normal, cfg)}[view0]"]
        for i, shot in enumerate(panes):
            graph.append(reel_director.split_filter(f"pane{i}", f"zoom{i}", shot, full))
            on = f"gte(t,{_fmt(shot[0])})*lt(t,{_fmt(shot[1])})"
            suffix = f"[view{i+1}]" if i+1 < len(panes) else ""
            graph.append(f"[view{i}][zoom{i}]overlay=enable='{on}'{suffix}")
        return ";".join(graph)
    intervals = [(f"gte(t,{_fmt(a)})*lt(t,{_fmt(b)})", x) for a, b, x in shots]
    enabled = "+".join(test for test, _ in intervals)
    center = "+".join(f"({test})*{x}" for test, x in intervals)
    return (f"split[whole][speaker];[whole]{full}[wide];"
            f"[speaker]crop=w='min(iw,ih*{w}/{h})':h=ih:x='iw*({center})-ow/2':y=0,{full}[detail];"
            f"[wide][detail]overlay=enable='{enabled}'")


def _panel_crops(clip: dict, crop: dict, scene: dict, q, tile: tuple | None, frame: tuple, cfg, deps: Deps, notes: list) -> tuple:
    """قصّ المقطع لبلاطته وإطاره البارز (P2c-1): يكشف الأشرطة السوداء (content_box على لقطات deps.frames) وشريط الأخبار الأصلي
    (has_bottom_graphics على اللقطات مقصوصةً إلى المحتوى، فيُقصّ ارتفاع الصورة إلى panel.ticker_crop من أعلاها) ثم fit_crop لكل مقاس بمركز نافذة المتكلم
    الحالية. تعذّر قراءة أبعاد المصدر ← تعبير ffmpeg بالارتفاع الكامل متمركزًا بلا حفظ نوافذ. يملأ clip["crop"] بما يُراجَع
    ويضيف سطري التعليق (أشرطة أُزيلت، مصدر ضيق). يعيد (تعبير قصّ البلاطة أو None، تعبير قصّ الإطار)."""
    if clip.get("contained_portrait"):
        return ("null" if tile else None), "null"
    if clip.get("split_screen"):
        clip["crop"] = {"source": "split_screen", "panel_q": q, "tile_crop": None, "frame_crop": None}
        tile_expr = _split_screen_filter(tile[2], tile[3], cfg) if tile else None
        shots = clip.get("speaker_shots") or []
        if shots:
            clip["crop"]["speaker_shots"] = shots
        return tile_expr, _mixed_screen_filter(frame[2], frame[3], shots, cfg)
    pc = cfg.path("reel.render.panel")
    channel = scene.get("channel_display", "")
    t = cfg.path("reel.render.texts")

    def fallback(bw, bh):
        return f"crop=ih*{bw}/{bh}:ih:(iw-ih*{bw}/{bh})/2:0"
    try:
        samples = list((cfg.path("reel.render.crop") or {}).get("samples", [0.2, 0.5, 0.8]))
        sw, sh, _ = deps.faces(clip["file"], samples)
        sw, sh = int(sw), int(sh)
        if sw <= 0 or sh <= 0:
            raise ValueError("أبعاد المصدر مجهولة")
        n = max(1, int(pc["bars"]["samples"]))
        frames = deps.frames(clip["file"], [(k + 0.5) / n for k in range(n)])
        bx, by, bw, bh = content_box(frames, cfg)
        bxs, bys, bws, bhs = bx, by, bw, bh
        fh_, fw_ = frames[0].shape
        sx, sy = sw / fw_, sh / fh_
        content = (round(bx * sx), round(by * sy), round(bw * sx), round(bh * sy))
        if content[2] <= 0 or content[3] <= 0:
            content = (0, 0, sw, sh)
        bars = [content[1], sh - content[1] - content[3], content[0], sw - content[0] - content[2]]
        # الكشف على اللقطات نفسها مقصوصةً إلى content لا على الإطار كاملًا: حدّ الشريط الأسود السفلي حافة أفقية ثابتة في كل اللقطات
        # فكان يُقرأ شريط أخبار ويُقصّ 20% من صورة سليمة؛ ولا استخراج ثانٍ
        ticker = bool(has_bottom_graphics([f[bys:bys + bhs, bxs:bxs + bws] for f in frames], 0, bws, cfg))
        # Q3: بداية رسوم القناة بحكم نموذج يرى اللقطات (نسبة من الارتفاع الكامل) فتُقصّ ما تحتها من المحتوى؛ الكاشف وحده (بلا نموذج) يبقى
        # بصيغته القديمة نسبةً من المحتوى. نداء واحد لكل فيديو مهما تعددت مقاطعه
        lg = lower_graphics(clip["file"], cfg, deps, detected=ticker, ticker_top=float(pc["ticker_crop"]), key=clip.get("video_id"),
                            channel=channel, notes=notes)
        if lg["top"] < 1:
            if lg["source"] == "detector":
                content = (content[0], content[1], content[2], round(content[3] * lg["top"]))
            else:
                content = (content[0], content[1], content[2], max(min(content[3], round(lg["top"] * sh) - content[1]), 2))
        cx = crop["x"] + crop["w"] / 2 if crop.get("x") is not None and crop.get("w") else None
        tile_crop = fit_crop(sw, sh, content, tile[2], tile[3], cx, cfg) if tile else None
        if clip.get("crop_redo") == "wide":
            # الملاذ الأخير (ريل برج الفيصلية 8/12): لا قصّ يُبقي المتكلم في نافذته (أربعة وجوه في شاشة سي إن إن ترك المقسومة)، فالصورة
            # كلها داخل النافذة بلا قصّ ويُملأ ما بقي بالكحلي: كل من في الصورة ظاهر، والمتكلم منهم
            r, g, b = imaging.hex_rgb(cfg.path("brand.primary_color"))
            clip["crop"].update(panel_q=q, tile_crop=tile_crop, frame_crop=None, bars=bars, ticker=ticker,
                                wide={"x": content[0], "y": content[1], "w": content[2], "h": content[3]})
            if lg["source"] != "none":
                clip["crop"]["lower_graphics"] = lg
            wide_expr = (f"crop={_even(content[2], content[2])}:{_even(content[3], content[3])}:{content[0]}:{content[1]},"
                         f"scale=w={frame[2]}:h={frame[3]}:force_original_aspect_ratio=decrease,"
                         f"pad={frame[2]}:{frame[3]}:(ow-iw)/2:(oh-ih)/2:color=0x{r:02X}{g:02X}{b:02X}")
            tile_expr = f"crop={tile_crop['w']}:{tile_crop['h']}:{tile_crop['x']}:{tile_crop['y']}" if tile_crop else None
            return tile_expr, wide_expr
        frame_crop = fit_crop(sw, sh, content, frame[2], frame[3], cx, cfg)
        keys: list = []
        if frame_crop["mode"] == "full_height" and crop.get("path"):
            # القصّ يتبع المتحدث حين ينتقل على شاشة القناة (ريل 1913). full_height وحده: المصدر الأضيق من الإطار يملأ عرضه
            # فلا حرية أفقية فيه أصلًا
            samples_f = _follow_samples(clip, crop["path"], cfg)
            cuts_f = _follow_cuts(clip, crop.get("cuts") or [])
            keys = camera_keys(samples_f, content, frame_crop["w"], cfg, cuts=cuts_f)
            # ما رآه التتبع يُحفظ للمراجعة (أرقام وحدها): حين يخطئ يُعرف سببه من المسودة لا بالتخمين
            clip["crop"]["faces"] = {"samples": [[t_, int(c_)] for t_, c_ in samples_f], "cuts": cuts_f,
                                     **({"identity": crop["identity"]} if crop.get("identity") else {})}
        keys = _screen_camera(clip, sw, sh, content, frame_crop, keys, _follow_cuts(clip, crop.get("cuts") or []), cfg)
        if keys:
            # النافذتان تبدآن من موضعه أول المقطع لا من وسيط المقطع كله، فيبقى أول إطار من الانبثاق (pop_start_rect) مطابقًا
            # لما في بلاطته بكسلًا ببكسل كما كان
            frame_crop = {**frame_crop, "x": int(keys[0][1])}
            if tile_crop:
                tile_crop = {**tile_crop, "x": crop_x_for_center(content, tile_crop["w"], keys[0][1] + frame_crop["w"] / 2)}
        elif frame_crop["mode"] == "full_height" and crop.get("path"):
            # النافذة الثابتة تُقاس بما يُعرض (قضية 2007): مواضع وجه المتكلم المعروضة خارجها ← تُوسَّط عليها، والبلاطة معها
            new_c = recenter_static(samples_f, int(frame_crop["x"]), int(frame_crop["w"]), cfg)
            if new_c is not None:
                old_x = int(frame_crop["x"])
                frame_crop = {**frame_crop, "x": crop_x_for_center(content, frame_crop["w"], new_c)}
                if tile_crop:
                    tile_crop = {**tile_crop, "x": crop_x_for_center(content, tile_crop["w"], new_c)}
                if int(frame_crop["x"]) != old_x:
                    clip["crop"]["recentered"] = {"from": old_x, "to": int(frame_crop["x"])}
                    notes.append(t["comment_recentered"].format(channel=channel))
    except Exception as exc:  # noqa: BLE001 -- القصّ المحسوب تحسين لا شرط
        log.warning("تعذّر حساب قصّ اللوحة فالارتفاع الكامل المتمركز: %s", str(exc)[:100])
        clip["crop"].update(panel_q=q, tile_crop=None, frame_crop=None, bars=[0, 0, 0, 0], ticker=False)
        return (fallback(tile[2], tile[3]) if tile else None), fallback(frame[2], frame[3])
    clip["crop"].update(panel_q=q, tile_crop=tile_crop, frame_crop=frame_crop, bars=bars, ticker=ticker)
    if lg["source"] != "none":
        clip["crop"]["lower_graphics"] = lg
    if any(bars):
        notes.append(t["comment_bars"].format(channel=channel))
    if frame_crop["mode"] == "fill_width":
        notes.append(t["comment_vertical"].format(channel=channel))

    def expr(c):
        return f"crop={c['w']}:{c['h']}:{c['x']}:{c['y']}"
    shot_filter = _shot_filter(clip["crop"], frame, cfg)
    if keys:
        clip["crop"]["follow"] = {"keys": [[ta, int(xa)] for ta, xa in keys], "moves": camera_moves(keys)}
        notes.append(t["comment_follow"].format(channel=channel, n=camera_moves(keys)))
        return (expr(tile_crop) if tile_crop else None), follow_crop_expr(frame_crop, keys) + shot_filter
    return (expr(tile_crop) if tile_crop else None), expr(frame_crop) + shot_filter


def frame_radius(cfg) -> int:
    """نصف قطر حواف نافذة الكلام المدوّرة (panel.frame.radius؛ قرار صاحب المشروع 2/11). 0 أو غائب ← حواف قائمة كما كانت."""
    return max(int((cfg.path("reel.render.panel.frame") or {}).get("radius", 0) or 0), 0)


def rounded_alpha(w: int, h: int, radius: float, inset: float = 0.0):
    """قناع خالص (numpy، 0..1) لمستطيل w×h بحواف مدوّرة نصف قطرها radius، مزاح إلى الداخل بـinset، بتنعيم الحافة على بكسل واحد
    (المسافة الموقَّعة من الحافة) فلا تظهر درجات على القوس."""
    import numpy as np
    ys, xs = np.mgrid[0:h, 0:w].astype(float) + 0.5
    r = max(float(radius), 0.0)
    x0, y0, x1, y1 = inset + r, inset + r, w - inset - r, h - inset - r
    dx = np.maximum(np.maximum(x0 - xs, xs - x1), 0.0)
    dy = np.maximum(np.maximum(y0 - ys, ys - y1), 0.0)
    inside_rect = np.minimum(np.minimum(xs - inset, w - inset - xs), np.minimum(ys - inset, h - inset - ys))
    dist = np.where((dx > 0) & (dy > 0), r - np.hypot(dx, dy), inside_rect)
    return np.clip(dist + 0.5, 0.0, 1.0)


def round_mask(cfg, fw: int, fh: int, tmp: Path) -> Path | None:
    """صورة رمادية بمقاس نافذة الكلام: أبيض داخلها وأسود في أركانها المدوّرة، تُدمج قناةَ شفافية للمقطع (alphamerge) قبل التركيب
    والانبثاق فيُكبَّر الركن مع النافذة. بلا نصف قطر ← None (الأمر كما كان)."""
    import numpy as np
    r = frame_radius(cfg)
    if r <= 0:
        return None
    path = tmp / f"round_mask_{fw}x{fh}_{r}.png"
    if not path.exists():
        Image.fromarray((rounded_alpha(fw, fh, r) * 255).astype(np.uint8), "L").save(path)
    return path


def _round_inputs(cfg, fw: int, fh: int, tmp: Path, add, a: str, seconds: float, k: int) -> str:
    """ما يُلحق بسلسلة المقطع قبل تسميته لدمج قناع الحواف المدوّرة. بلا قناع ← "" فلا يتغير الأمر حرفًا.
    القناع صورة ثابتة مكرَّرة محدودة بمدة المقطع، مزاحة بـa مثله فيتزامنان في alphamerge."""
    mask = round_mask(cfg, fw, fh, tmp)
    if mask is None:
        return ""
    mi = add("-loop", "1", "-t", _fmt(float(seconds) + 1.0), "-i", str(mask))
    return (f",format=rgba[fr{k}];[{mi}:v]fps={cfg.path('reel.render.fps')},format=gray,setpts=PTS-STARTPTS+{a}/TB[m{k}];"
            f"[fr{k}][m{k}]alphamerge")


def border_frames(cfg, fw: int, fh: int, tmp: Path, color: str | None = None) -> dict | None:
    """إطار ذهبي بلمعة متحركة حول نافذة الكلام (R14، قرار صاحب المشروع). يعيد {pattern, width, fps, count} لتسلسل PNG بمقاس
    (fw + 2·width)×(fh + 2·width): حلقة بلون panel.border.color (وإلا brand.accent_color) متدرّجة من الأفتح أعلى إلى الأغمق أسفل،
    وكل shine.period ثانية يعبرها شريط قطري أبيض (shine.alpha، عرضه shine.band من القطر) خلال shine.seconds ثم تسكن؛ يُقرأ
    التسلسل مكرَّرًا (-loop 1). يُبنى مرة لكل مقاس في التركيب. معطَّل ← None."""
    import numpy as np
    bc = cfg.path("reel.render.panel.border") or {}
    if not bc.get("enabled"):
        return None
    b = max(int(bc.get("width", 8)), 1)
    sc = bc.get("shine") or {}
    sfps = max(int(sc.get("fps", 15)), 1)
    count = max(int(round(float(sc.get("period", 3.0)) * sfps)), 1)
    rad = frame_radius(cfg)
    stem = f"border_{fw}x{fh}_{b}" + (f"_r{rad}" if rad else "") + (f"_{color.lstrip('#')}" if color else "")
    pattern = tmp / f"{stem}_%03d.png"
    info = {"pattern": str(pattern), "width": b, "fps": sfps, "count": count}
    if (tmp / f"{stem}_{count - 1:03d}.png").exists():
        return info
    w, h = fw + 2 * b, fh + 2 * b
    # color: إطار الأم المعاكسة فضي وإطارات الصدى خضراء وزرقاء (23/11) بالحلقة واللمعة نفسيهما
    gold = np.array(imaging.hex_rgb(color or bc.get("color") or cfg.path("brand.accent_color")), float)
    ys, xs = np.mgrid[0:h, 0:w]
    if rad:
        # حلقة مدوّرة تلاصق النافذة المدوّرة: خارجها بنصف قطر rad + b وداخلها (حافة النافذة) بنصف قطر rad
        ring_a = rounded_alpha(w, h, rad + b) * (1 - rounded_alpha(w, h, rad, inset=b))
    else:
        ring_a = (~((xs >= b) & (xs < w - b) & (ys >= b) & (ys < h - b))).astype(float)
    shade = (1.15 - 0.3 * ys / max(h - 1, 1))[..., None]      # بريق معدني: أفتح أعلى وأغمق أسفل
    base = np.clip(gold * shade, 0, 255)
    diag = (xs / max(w - 1, 1) + ys / max(h - 1, 1)) / 2
    band, sweep, alpha = float(sc.get("band", 0.16)), float(sc.get("seconds", 1.2)), float(sc.get("alpha", 0.85))
    for j in range(count):
        t = j / sfps
        rgb = base.copy()
        if t < sweep:
            c = -band + (t / sweep) * (1 + 2 * band)
            a = (alpha * np.clip(1 - np.abs(diag - c) / band, 0, 1))[..., None]
            rgb = rgb * (1 - a) + 255 * a
        out = np.zeros((h, w, 4), np.uint8)
        out[..., :3] = rgb.astype(np.uint8)
        out[..., 3] = np.round(ring_a * 255).astype(np.uint8)
        Image.fromarray(out, "RGBA").save(tmp / f"{stem}_{j:03d}.png")
    return info


def lost_share(crop: dict | None, seconds: float) -> float:
    """(دالة خالصة) نسبة ما غاب فيه وجه المتكلم عن نافذة الكلام من مدة المقطع، من فحص ما بعد التركيب (frame_check.lost)."""
    lost = ((crop or {}).get("frame_check") or {}).get("lost") or []
    return sum(max(float(b) - float(a), 0.0) for a, b in lost) / seconds if seconds > 0 else 0.0


def _anchored_loss(crop):
    """Trust the alternate framing only for missing spans sampled by the speaker check."""
    anchors = (crop or {}).get("screen_anchors") or []
    lost = ((crop or {}).get("frame_check") or {}).get("lost") or []
    return bool(anchors and lost) and all(any(a <= t <= b for t, _ in anchors) for a, b in lost)


def redo_choice(source: str | None) -> str | None:
    """(دالة خالصة) الاختيار البديل لنافذة غاب عنها الوجه: «vision» لما غلبته الحركة الجسدية (نعود إلى من اختارته الرؤية)، «face»
    لما اختاره منطق المتكلم الآخر (أكبر وجه)، ولا بديل لأكبر وجه أو المنتصف أصلًا."""
    if source == "speaker_motion_override":
        return "vision"
    if source in SPEAKER_SOURCES:
        return "face"
    return None


def _progress_kw(progress: tuple | None) -> dict:
    """يُمرَّر مؤشر الأسئلة إلى اللوحة فقط حين يوجد، فتبقى بدائل _panel_scene_once المحقونة القديمة (بلا المعامل) تعمل."""
    return {"progress": progress} if progress else {}


def _panel_scene(members: list[tuple[int, dict]], clips: dict, out: Path, cfg, deps: Deps, tmp: Path, speakers: dict, notes: list,
                 nar_bg: Path | None = None, nar_plan: dict | None = None, bg_start: float = 0.0,
                 progress: tuple | None = None) -> float:
    """اللوحة (_panel_scene_once) ثم إعادة واحدة لما غاب فيه وجه المتكلم عن نافذته (ريل dba53e5c1da3، 4/12): الحركة الجسدية غلبت
    الرؤية فاختارت مسار شخص آخر فغاب وجه متحدث فرانس 24 نحو 27 ثانية من 30 والريل نُشر، لأن الفحص كان تنبيهًا وحده. مقطع غاب وجهه
    redo_share فأكثر من مدته يُعاد قصّه بالبديل (redo_choice) ويُعاد تركيب اللوحة مرة، ويُعتمد التركيب الأقل غيابًا للوجه بمجموع
    المقاطع المعادة. نسخة الإعادة في ملف جانبي، والمعتمد يحلّ محل out مع سجلّه وسطوره."""
    fc = cfg.path("reel.render.crop.frame_check") or {}
    first_notes: list = []
    total = _panel_scene_once(members, clips, out, cfg, deps, tmp, speakers, first_notes, nar_bg, nar_plan, bg_start,
                              **_progress_kw(progress))
    failed = {i: clips[i].pop("lost_shots") for i, _ in members if clips[i].get("lost_shots")}
    if failed:
        alt = out.with_name(out.stem + "_reframe" + out.suffix)
        saved = {i: (clips[i].get("crop"), clips[i].get("speaker_shots")) for i, _ in members}
        revised = []
        try:
            for i, bad in failed.items():
                clips[i]["speaker_shots"] = [shot for shot in saved[i][1] if shot not in bad]
            _panel_scene_once(members, clips, alt, cfg, deps, tmp, speakers, revised, nar_bg, nar_plan,
                              bg_start, **_progress_kw(progress))
            if any(clips[i].get("lost_shots") for i, _ in members):
                raise reel_quality.ReelQualityError("استمر غياب وجه الضيف بعد تصحيح النافذة")
            alt.replace(out)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            for i, (crop, shots) in saved.items():
                clips[i]["crop"], clips[i]["speaker_shots"] = crop, shots
            raise reel_quality.ReelQualityError("تعذّر استرجاع العرض الكامل للقطات فقدت وجه المتحدث") from exc
        else:
            first_notes = revised
            for i, bad in failed.items():
                clips[i]["crop"]["restored_wide"] = [shot[:2] for shot in bad]
                first_notes.append(f"🎥 استُعيد عرض القناة في {len(bad)} لقطة بعد فحص وجه المتحدث.")
    share = float(fc.get("redo_share", 0) or 0)
    redo = {}
    if share > 0:
        for i, _ in members:
            crop = clips[i].get("crop") if isinstance(clips[i].get("crop"), dict) else {}
            if _anchored_loss(crop):
                continue
            how = redo_choice(crop.get("source"))
            if how and lost_share(crop, float(clips[i]["seconds"])) >= share:
                redo[i] = how
    def all_lost(known: dict) -> dict:
        # كل مقطع في اللوحة: المعاد بغيابه المحسوب، وغيره بفحص تركيبه (لا بديل له في redo_choice: أكبر وجه أو المنتصف)
        return {i: known[i] if i in known else lost_share(clips[i].get("crop"), float(clips[i]["seconds"])) for i, _ in members}
    if not redo:
        notes.extend(first_notes)
        return _wide_pass(members, clips, out, cfg, deps, tmp, speakers, notes, nar_bg, nar_plan, bg_start, total, all_lost({}),
                          **_progress_kw(progress))
    before = {i: (clips[i].get("crop"), lost_share(clips[i].get("crop"), float(clips[i]["seconds"]))) for i in redo}
    alt = out.with_name(out.stem + "_redo" + out.suffix)
    second_notes: list = []
    try:
        for i, how in redo.items():
            clips[i]["crop_redo"] = how
        total2 = _panel_scene_once(members, clips, alt, cfg, deps, tmp, speakers, second_notes, nar_bg, nar_plan, bg_start,
                                   **_progress_kw(progress))
    except Exception as exc:  # noqa: BLE001 -- الإعادة تحسين: العطل ← التركيب الأول كما هو
        log.warning("تعذّرت إعادة قصّ نافذة غاب عنها الوجه: %s", str(exc)[:120])
        for i in redo:
            clips[i]["crop"] = before[i][0]
        notes.extend(first_notes)
        return total
    finally:
        for i in redo:
            clips[i].pop("crop_redo", None)
    after = {i: lost_share(clips[i].get("crop"), float(clips[i]["seconds"])) for i in redo}
    t = cfg.path("reel.render.texts")
    if sum(after.values()) < sum(b for _, b in before.values()):
        Path(alt).replace(out)
        notes.extend(second_notes)
        for i in redo:
            notes.append(t["comment_face_redo"].format(channel=dict(members)[i].get("channel_display", ""),
                                                       before=round(before[i][1] * 100), after=round(after[i] * 100)))
            if isinstance(clips[i].get("crop"), dict):
                clips[i]["crop"]["redo"] = {"how": redo[i], "lost_before": round(before[i][1], 2), "lost_after": round(after[i], 2)}
        return _wide_pass(members, clips, out, cfg, deps, tmp, speakers, notes, nar_bg, nar_plan, bg_start, total2,
                          all_lost({i: after[i] for i in redo}), **_progress_kw(progress))
    for i in redo:
        clips[i]["crop"] = before[i][0]
    try:
        Path(alt).unlink()
    except OSError:
        pass
    notes.extend(first_notes)
    for i in redo:
        notes.append(t["comment_face_redo_failed"].format(channel=dict(members)[i].get("channel_display", ""),
                                                          before=round(before[i][1] * 100)))
    return _wide_pass(members, clips, out, cfg, deps, tmp, speakers, notes, nar_bg, nar_plan, bg_start, total,
                      all_lost({i: before[i][1] for i in redo}), **_progress_kw(progress))


def wide_candidates(lost: dict, share: float) -> list:
    """(دالة خالصة) المقاطع التي بقي وجه متكلمها غائبًا عن نافذته share فأكثر من مدته بعد إعادة القصّ ← تُعرض صورتها كلها."""
    return sorted(i for i, v in (lost or {}).items() if share > 0 and float(v) >= share)


def _wide_pass(members, clips, out, cfg, deps, tmp, speakers, notes, nar_bg, nar_plan, bg_start, total, lost: dict,
               progress: tuple | None = None) -> float:
    """الملاذ الأخير بعد إعادة القصّ (ريل برج الفيصلية 8/12): ليفنت إرسين غاب عن نافذته 94% ثم 73% بعد الإعادة، لأن شاشة سي إن إن ترك
    مقسومة بين أربعة وجوه ولا يعرف الكود أيها هو. مقطع بقي غيابه frame_check.wide_share فأكثر ← تُعاد اللوحة وصورته كاملة في نافذته
    بلا قصّ (crop_redo = wide)، فيظهر هو ومن معه. يُعتمد بلا مقارنة غياب (الوجوه صغيرة في الصورة الكاملة فيعدّها الفحص غائبة).
    العطل ← اللوحة كما هي."""
    share = float((cfg.path("reel.render.crop.frame_check") or {}).get("wide_share", 0) or 0)
    wide = [i for i in wide_candidates(lost, share) if not _anchored_loss(clips[i].get("crop"))]
    if not wide:
        return total
    alt = out.with_name(out.stem + "_wide" + out.suffix)
    saved = {i: clips[i].get("crop") for i in wide}
    trash: list = []
    try:
        for i in wide:
            clips[i]["crop_redo"] = "wide"
        total3 = _panel_scene_once(members, clips, alt, cfg, deps, tmp, speakers, trash, nar_bg, nar_plan, bg_start,
                                   **_progress_kw(progress))
    except Exception as exc:  # noqa: BLE001 -- الملاذ تحسين: العطل ← اللوحة كما هي
        log.warning("تعذّر عرض الصورة كاملة لمقطع غاب وجهه: %s", str(exc)[:120])
        for i in wide:
            clips[i]["crop"] = saved[i]
        return total
    finally:
        for i in wide:
            clips[i].pop("crop_redo", None)
    Path(alt).replace(out)
    t = cfg.path("reel.render.texts")
    for i in wide:
        if isinstance(clips[i].get("crop"), dict):
            clips[i]["crop"]["wide_after_lost"] = round(float(lost[i]), 2)
        notes.append(t["comment_face_wide"].format(channel=dict(members)[i].get("channel_display", ""),
                                                   lost=round(float(lost[i]) * 100)))
    return total3


def question_progress(script: dict, groups: dict, q) -> tuple | None:
    """(دالة خالصة) (رقم سؤال اللوحة، عدد الأسئلة) بترتيب ظهورها في المشاهد الباقية، لمؤشر الأسئلة؛ مقاطع السياق (q يبدأ بـc)
    لا تُعدّ، وسؤال واحد لا مؤشر له (لا تقدّم يُرى)."""
    order: list = []
    for g in sorted(groups or {}):
        qq = (script.get("scenes") or [])[g].get("q") if g < len(script.get("scenes") or []) else None
        if qq not in (None, "") and not str(qq).startswith("c") and qq not in order:
            order.append(qq)
    if q not in order or len(order) < 2:
        return None
    return order.index(q) + 1, len(order)


def _lux_window(vg: list, add, cur: str, k: int, fi: int, frame_expr: str, clip: dict, rnd: str, a: float, b: float,
                frame: tuple, scene: dict, progress: tuple | None, cfg, tmp: Path, *, hold: bool = False, motion: dict | None = None) -> str:
    """نافذة الكلام بالحركة الفاخرة في سلسلة اللوحة (يضيف إلى vg ويعيد اسم الناتج): المقطع يكبر من enter_scale بتجاوز وارتداد ثم
    ينكمش إلى نقطة سؤاله، والإطار الذهبي يرسم نفسه حوله ويتبعه بالمقياس نفسه، وعليه شريط قصير بلون كتلة القناة بعد الاستقرار."""
    fps = cfg.path("reel.render.fps")
    lc = motion if motion is not None else lux_cfg(cfg)
    fx, fy, fw, fh = frame
    target = None
    if progress and (lc.get("progress") or {}).get("enabled"):
        dots = progress_dots(cfg, *progress)
        if 1 <= progress[0] <= len(dots):
            target = dots[progress[0] - 1]
    ex = _lux_exprs(cfg, a, b, frame, target, hold=hold, motion=lc)
    sc, cx, cy = ex["scale"], ex["cx"], ex["cy"]
    fin, fout = float(lc.get("fade_in", 0.15)), float(lc.get("fade_out", 0.2))
    aa, bb = _fmt(a), _fmt(b)
    fade_out = "" if hold else f"fade=t=out:st={_fmt(b - fout)}:d={_fmt(fout)}:alpha=1,"
    vg.append(f"[{fi}:v]{_video_prefix(clip)}{frame_expr},scale={fw}:{fh},fps={fps},setpts=PTS-STARTPTS+{aa}/TB{rnd},format=rgba,"
              f"fade=t=in:st={aa}:d={_fmt(fin)}:alpha=1,{fade_out}"
              f"scale=w='max(trunc({fw}*{sc}/2)*2,2)':h='max(trunc({fh}*{sc}/2)*2,2)':eval=frame[f{k}];"
              f"[{cur}][f{k}]overlay=x='{cx}-overlay_w/2':y='{cy}-overlay_h/2':enable='between(t,{aa},{bb})'[o{k}]")
    cur = f"o{k}"
    border = border_draw_frames(cfg, fw, fh, tmp)
    if border:
        bw = border["width"]
        ri = add("-framerate", str(border["fps"]), "-i", border["pattern"])
        border_tail = max(b - a - border["seconds"], 0.0) + 1.0
        vg.append(f"[{ri}:v]fps={fps},format=rgba,tpad=stop_mode=clone:stop_duration={_fmt(border_tail)},setpts=PTS-STARTPTS+{aa}/TB,"
                  f"{fade_out}"
                  f"scale=w='max(trunc({fw + 2 * bw}*{sc}/2)*2,2)':h='max(trunc({fh + 2 * bw}*{sc}/2)*2,2)':eval=frame[r{k}];"
                  f"[{cur}][r{k}]overlay=x='{cx}-overlay_w/2':y='{cy}-overlay_h/2':enable='between(t,{aa},{bb})'[ob{k}]")
        cur = f"ob{k}"
        bar = lc.get("bloc_bar") or {}
        color = (bar.get("colors") or {}).get(channel_bloc(cfg, scene)) if bar.get("enabled") else None
        if color:
            r, g, bl = imaging.hex_rgb(color)
            bwid = int(bar.get("width", 160))
            en = f"enable='between(t,{_fmt(a + float(lc.get('grow', 0.5)))},{_fmt(b if hold else b - float(lc.get('shrink', 0.45)))})'"
            vg.append(f"[{cur}]drawbox=x={fx + fw // 2 - bwid // 2}:y={fy + fh}:w={bwid}:h={bw}:color=0x{r:02X}{g:02X}{bl:02X}:t=fill:{en}"
                      f"[bc{k}]")
            cur = f"bc{k}"
    return cur


def _spark_text(scene: dict, clip: dict) -> str:
    """نص الترجمة المعروض لمقطع كما يرسمه _clip_layers (display_text ثم quote_arabic)."""
    return (clip.get("display_text") or scene.get("quote_arabic") or "").strip()


def _spark_window(vg: list, add, cur: str, k: int, fi: int, frame_expr: str, clip: dict, a: float, frame: tuple, scene: dict,
                  times: dict, prev_text: str, band_png, cfg, tmp: Path) -> tuple[str, Path]:
    """نافذة الكلام بانبثاق نقطة الضوء (reel_spark): فيديو المتحدث في موضعه الثابت بقناع يتغير إطارًا إطارًا (شعاع أفقي ثم انفتاح رأسي،
    وعكسه عند الخروج)، والإطار الذهبي وشريط الكتلة ثابتان والنافذة مفتوحة كلها. يعيد (اسم الناتج، قائمة طبقة الضوء) لتُركَّب طبقة الضوء
    فوق الشريط والترجمة. الأصل: آخر الكلام المكتوب قبل المتحدث (ترجمة السابق، أو آخر كلمة في بطاقة السؤال المحفوظة على المقطع)،
    والعودة إلى آخر ما كُتب من ترجمته."""
    fps = int(cfg.path("reel.render.fps"))
    lc = lux_cfg(cfg)
    fx, fy, fw, fh = frame
    centre = (fx + fw / 2, fy + fh / 2)
    origin = (reel_spark.quote_end(cfg, prev_text) if prev_text else None) or clip.get("spark_from") or centre
    target = reel_spark.quote_end(cfg, _spark_text(scene, clip)) or origin
    built = reel_spark.build(k, float(clip["seconds"]), times, frame, tuple(origin), tuple(target), band_png, cfg, tmp, fps)
    aa, bb = _fmt(a), _fmt(a + float(clip["seconds"]))
    mi = add("-f", "concat", "-safe", "0", "-i", str(built["mask"]))
    vg.append(f"[{fi}:v]{_video_prefix(clip)}{frame_expr},scale={fw}:{fh},fps={fps},setpts=PTS-STARTPTS+{aa}/TB,format=rgba[fv{k}];"
              f"[{mi}:v]fps={fps},format=gray,setpts=PTS-STARTPTS+{aa}/TB[fm{k}];[fv{k}][fm{k}]alphamerge[f{k}];"
              f"[{cur}][f{k}]overlay={fx}:{fy}:enable='between(t,{aa},{bb})'[o{k}]")
    cur = f"o{k}"
    en = f"enable='between(t,{_fmt(a + times['full'])},{_fmt(a + times['close0'])})'"
    border = border_draw_frames(cfg, fw, fh, tmp)
    if border:
        bw = border["width"]
        still = border["pattern"].replace("%03d", f"{border['count'] - 1:03d}")
        ri = add("-loop", "1", "-framerate", str(fps), "-i", still)
        vg.append(f"[{ri}:v]fps={fps},format=rgba[r{k}];[{cur}][r{k}]overlay={fx - bw}:{fy - bw}:{en}[ob{k}]")
        cur = f"ob{k}"
        bar = lc.get("bloc_bar") or {}
        color = (bar.get("colors") or {}).get(channel_bloc(cfg, scene)) if bar.get("enabled") else None
        if color:
            r, g, bl = imaging.hex_rgb(color)
            bwid = int(bar.get("width", 160))
            vg.append(f"[{cur}]drawbox=x={fx + fw // 2 - bwid // 2}:y={fy + fh}:w={bwid}:h={bw}:color=0x{r:02X}{g:02X}{bl:02X}:t=fill:{en}"
                      f"[bc{k}]")
            cur = f"bc{k}"
    return cur, built["fx"]


def _spark_sfx(out: Path, a: float, times: dict, cfg) -> None:
    """مؤثرات الانبثاق بأزمنته: الدخول مع بدء الطيران، واللمعة مع اكتمال الانفتاح، والخروج مع بدء الانطواء."""
    mc = sfx_mix_cfg(cfg)
    if not mc:
        return
    off = mc.get("offset") or {}
    if times["full"] > times["fly0"]:
        sfx_note(out, a + times["fly0"] + float(off.get("enter", 0.0)), "enter", cfg)
        sfx_note(out, a + times["full"] + float(off.get("shine", 0.0)), "shine", cfg)
    if times["gone"] > times["close0"]:
        sfx_note(out, a + times["close0"] + float(off.get("exit", 0.0)), "exit", cfg)


def _lux_sfx(out: Path, a: float, b: float, progress: tuple | None, cfg, *, hold: bool = False, motion: dict | None = None) -> None:
    """لحظات مؤثرات نافذة الكلام الفاخرة [a، b] بثواني المشهد، بالأزمنة نفسها التي ترسم بها: الدخول مع بدء الكبر، ولمعة الإطار
    حين يعبره الشريط بعد رسمه (border.draw)، والخروج مع بدء الانكماش، والنقرة حين تحطّ النافذة على نقطة سؤالها."""
    mc = sfx_mix_cfg(cfg)
    if not mc:
        return
    lc = motion if motion is not None else lux_cfg(cfg)
    off = mc.get("offset") or {}
    sfx_note(out, a + float(off.get("enter", 0.0)), "enter", cfg)
    if (cfg.path("reel.render.panel.border") or {}).get("enabled") and lc.get("border"):
        sfx_note(out, a + float((lc.get("border") or {}).get("draw", 0.45)) + float(off.get("shine", 0.0)), "shine", cfg)
    if hold:
        return
    sfx_note(out, b - float(lc.get("shrink", 0.45)) + float(off.get("exit", 0.0)), "exit", cfg)
    if progress and (lc.get("progress") or {}).get("enabled") and 1 <= progress[0] <= progress[1]:
        sfx_note(out, b + float(off.get("tick", -0.08)), "tick", cfg)


def separate_audio(cfg) -> bool:
    return bool(cfg.path("reel.render.separate_audio_input", False))


def _audio_input(add, path, cfg, same: int) -> int:
    """صوت المقطع من مدخل مستقل عن صورته (تشغيلة 172، 10/12): ffmpeg يدفع كل ما يفكّه من ملف إلى كل مستعمليه، فمقطع يبدأ صوته
    بعد صورته بثوانٍ (تنزيل بمدى يقصّ الصورة عند إطار مفتاحي أسبق) يجعله يفكّ الصورة سابقًا ما تحتاجه اللوحة ويحفظها في طوابير
    المرشحات: لوحة بأربع إجابات بلغت 14.8 GB فقتلت الآلة. الملف نفسه مدخلًا ثانيًا للصوت وحده، فيُقرأ كل تيار حين يُطلب ولا يُفكّ ما
    لا يُستعمل منه (قيس هنا: إزاحة 30 ث بلغت 6 GB وقُتلت، ومفصولةً 262 MB). same = مدخل الصورة، يُستعمل حين يُطفأ المفتاح."""
    return add("-i", str(path)) if separate_audio(cfg) else same


def _tile_intro(count, cfg):
    return count >= 2 and cfg.path("reel.render.continuous_bg.panel_tiles") is True


def _panel_scene_once(members: list[tuple[int, dict]], clips: dict, out: Path, cfg, deps: Deps, tmp: Path, speakers: dict,
                      notes: list, nar_bg: Path | None = None, nar_plan: dict | None = None, bg_start: float = 0.0,
                      progress: tuple | None = None, prev: tuple | None = None, sfx_out: Path | None = None,
                      sfx_offset: float = 0.0, has_next: bool = False) -> float:
    """لوحة إجابات السؤال (Issue #1615، P2c-1): مقاطع السؤال الواحد في سيناريو v2 مشهد واحد بأمر ffmpeg واحد. البلاطات (n ≥ 2) تتحرك
    كلها صامتة طوال اللوحة (-stream_loop) تحت تظليل كحلي panel.grid_dim، والإجابة النشطة وحدها في الإطار البارز الثابت بصوتها: مدخل
    ثانٍ لمقطعها بلا تكرار يبدأ عند a_k ويُركَّب بـbetween(t,a_k,b_k). n = 1 بلا بلاطات: خلفية الراوي المتحركة من حيث انتهت بطاقة
    السؤال (bg_start) تحت الضباب الكحلي، وبلاها كحلي ثابت. طبقات العضو k (الشريط الثابت، ثم الترجمة، ثم الشريط المنزلق) مزاحة بـa_k
    ومحصورة في [a_k, b_k]؛ انزلاق الأول بعد الانتقال وما بعده من a_k مباشرة. الصوت صوت العضو k وحده في مجاله ثم concat.
    n ≥ 2 (Issue #1618، P2c-2): تبدأ اللوحة بـpanel.intro صامتة وعلى كل بلاطة اسم قناتها، ثم تنبثق بلاطة كل إجابة (تكبر إلى الإطار
    البارز ثم تعود) وطبقاتها الثلاث محصورة بين انتهاء الكبر وبدء العودة؛ المدة = intro + مجموع مدد المقاطع. n = 1 بلا تغيير."""
    rcfg = cfg.path("reel.render")
    W, H, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    lead = transition_seconds(cfg)
    n = len(members)
    lay = panel_layout(n, cfg)
    fx, fy, fw, fh = lay["frame"]
    inputs: list[str] = []
    count = 0

    def add(*args) -> int:
        nonlocal count
        inputs.extend(args)
        count += 1
        return count - 1
    # القضية 2116 (طلب صاحب المشروع): مع الخلفية المتصلة لا بلاطات لفيديوهات التحليل؛ الإجابات تتتابع في الإطار البارز فوق فيديو
    # الحدث نفسه كإجابة واحدة، فتبقى الخلفية منسجمة من أول الريل إلى آخره
    on_track = n >= 2 and nar_bg is not None and nar_plan is not None and not panel_tiles(cfg)
    if on_track and cfg.path("reel.render.panel.segment_members", False):
        return _panel_segments(members, clips, out, cfg, deps, tmp, speakers, notes, nar_bg, nar_plan, bg_start, progress)
    cinema = bool(cfg.path("reel.render.cinematic.enabled"))
    # Respect an explicit tile intro so the delivery clock agrees with panel_intro().
    if _tile_intro(n, cfg):
        cinema = False
    pop = n >= 2 and not on_track and not cinema
    # لوحة n ≥ 2 تبدأ بـintro صامتة تُعرَّف فيها القنوات على البلاطات قبل أي كلام؛ n = 1 بلا مقدمة فتبقى حرفًا كما كانت
    intro = float(cfg.path("reel.render.panel.intro")) if pop else 0.0
    grow = float(cfg.path("reel.render.panel.pop.grow")) if pop else 0.0
    shrink = float(cfg.path("reel.render.panel.pop.shrink")) if pop else 0.0
    starts, acc = [], intro
    for i, _ in members:
        starts.append(acc)
        acc += float(clips[i]["seconds"])
    total = acc
    r, g, b = imaging.hex_rgb(cfg.path("brand.primary_color"))
    navy = f"0x{r:02X}{g:02X}{b:02X}"
    # الحركة الفاخرة (9/12) للإطار البارز بلا بلاطات (الإنتاج: الخلفية المتصلة)؛ مقطع لا يتسع لها يُعرض كما كان
    lc = lux_cfg(cfg)
    steady = bool(lc.get("steady_handoff")) and not pop
    blink_active = steady and cfg.path("reel.render.panel.segment_members") and _panel_blink_frames(cfg) > 0
    if steady:
        lc = {**lc, **(lc.get("steady_motion") or {})}
    follow = {k for k in range(n) if steady and (k > 0 or prev is not None)}
    hold = {k for k in range(n) if steady and (k + 1 < n or has_next)}
    lux = {k: (not pop) and k not in follow and lux_fits(clips[i]["seconds"], cfg)
           for k, (i, _) in enumerate(members)}
    lgrow, lshrink = float(lc.get("grow", 0.5)), float(lc.get("shrink", 0.45))
    # انبثاق النافذة والشريط من نقطة ضوء (طلب صاحب المشروع 9/12، reel_spark): أزمنته من بوابة صوت المقطع، وما لا يتسع له ← الحركة الفاخرة
    spark = {k: (reel_spark.spark_times(clips[i]["seconds"], clips[i].get("gate"), cfg) if lux[k] and not steady else None)
             for k, (i, _) in enumerate(members)}
    # عند طرفي اللوحة وحدهما. الوصلة بين ضيفين لها حركة مستقلة بالفعل.
    if cinema:
        spark = dict.fromkeys(range(n))
        lux = dict.fromkeys(range(n), False)
    if blink_active:
        for k, (i, _) in enumerate(members):
            spark[k] = reel_spark.edge_times(float(clips[i]["seconds"]), lead, cfg,
                                             enter=k not in follow, exit=k not in hold)
    prepared = []
    for k, (i, scene) in enumerate(members):
        clip = clips[i]
        if clip.get("contained_portrait") or clip.get("split_screen"):
            crop = clip["crop"] = {"source": "split_screen" if clip.get("split_screen") else "contained_portrait"}
        else:
            crop = _prepare_crop(clip, cfg, deps, scene, notes)
        tile_expr, frame_expr = _panel_crops(clip, crop, scene, scene.get("q"), lay["tiles"][k] if pop else None, lay["frame"],
                                             cfg, deps, notes)
        # آخر كلمة من الترجمة قبل أن تبدأ النافذة بالخروج
        vend = float(clip["seconds"]) - shrink if pop else (float(clip["seconds"]) - lshrink if lux[k] and k not in hold else None)
        if cinema:
            vend = float(clip["seconds"]) - reel_cinema_window.reveal(float(clip["seconds"]), cfg)
        if spark[k]:
            vend = spark[k]["close0"]
        overlays, qframes = _clip_layers(i, scene, clip, cfg, deps, tmp, speakers, notes, cover=False,
                                         visible_end=vend)
        # Q5: _prepare_crop بنى السجل قبل أن يضبط _clip_layers وضع الترجمة وتزامنها، فتُكتبان فيه الآن
        for key in ("quote_sync", "quote_mode"):
            if clip.get(key) and isinstance(clip.get("crop"), dict):
                clip["crop"][key] = clip[key]
        prepared.append((tile_expr, frame_expr, overlays, qframes))
    vg: list[str] = []
    if pop:
        add("-f", "lavfi", "-i", f"color=c={navy}:s={W}x{H}:r={fps}")
        vg.append(f"[0:v]fps={fps}[b0]")
        for k, (i, _) in enumerate(members):
            ti = add("-stream_loop", "-1", "-i", str(clips[i]["file"]))
            tx, ty, tw, th = lay["tiles"][k]
            vg.append(f"[{ti}:v]{prepared[k][0]},scale={tw}:{th},fps={fps},setpts=PTS-STARTPTS[t{k}];"
                      f"[b{k}][t{k}]overlay={tx}:{ty}[b{k + 1}]")
        vg.append(f"[b{n}]drawbox=x=0:y=0:w=iw:h=ih:color={navy}@{_fmt(float(cfg.path('reel.render.panel.grid_dim')))}:t=fill[bdim]")
        # أسماء القنوات بعد تظليل الشبكة وقبل الإطارات، وتبقى حتى ينتهي أول كبر (intro + grow)
        labels_png = _save(frame_tile_labels(cfg, lay["tiles"], [sc for _, sc in members]), tmp / f"panel_labels_{members[0][0]}.png")
        li = add("-loop", "1", "-framerate", str(fps), "-i", str(labels_png))
        lbl_en = f"enable='between(t,0,{_fmt(intro + grow)})'"
        vg.append(f"[{li}:v]fps={fps},format=rgba[lbl];[bdim][lbl]overlay=0:0:{lbl_en}[base]")
    elif nar_bg is not None and nar_plan is not None:
        add(*_bg_input(nar_bg, nar_plan.get("track"), bg_start))
        fog = add("-loop", "1", "-framerate", str(fps), "-i", str(_save(fog_layer(cfg), tmp / f"panel_fog_{members[0][0]}.png")))
        vg.append(f"{_bg_crop(cfg, _pan_of(nar_plan), bg_start, nar_plan.get('track'))}[p0];"
                  f"[p0]fps={fps}[bb];[{fog}:v]format=rgba[fg];[bb][fg]overlay=0:0[base]")
    else:
        add("-f", "lavfi", "-i", f"color=c={navy}:s={W}x{H}:r={fps}")
        vg.append(f"[0:v]fps={fps}[base]")
    cur = "base"
    fidx = []
    spark_fx: list = []
    reveals = {}
    border = None if cinema else border_frames(cfg, fw, fh, tmp)
    for k, (i, _) in enumerate(members):
        a, bb = _fmt(starts[k]), _fmt(starts[k] + float(clips[i]["seconds"]))
        fi = add("-i", str(clips[i]["file"]))
        fidx.append(fi)
        if cinema:
            seconds = float(clips[i]["seconds"])
            cur, reveals[k] = reel_cinema_window.window(
                vg, cur, k, fi, _video_prefix(clips[i]) + prepared[k][1], starts[k], seconds, lay["frame"], cfg)
            begin = sfx_offset + starts[k]
            sfx_note(sfx_out or out, begin, "enter", cfg)
            sfx_note(sfx_out or out, begin + seconds - reveals[k], "exit", cfg)
            continue
        if not pop and spark[k]:
            pk = members[k - 1] if k else prev
            prev_text = _spark_text(pk[1], clips[pk[0]]) if pk else ""
            cur, fx_list = _spark_window(vg, add, cur, k, fi, prepared[k][1], clips[i], starts[k], lay["frame"], members[k][1],
                                         spark[k], prev_text, prepared[k][2][1], cfg, tmp)
            spark_fx.append((starts[k], fx_list))
            _spark_sfx(sfx_out or out, sfx_offset + starts[k], spark[k], cfg)
            continue
        rnd = _round_inputs(cfg, fw, fh, tmp, add, a, float(clips[i]["seconds"]), k)
        if not pop and lux[k]:
            end_k = starts[k] + float(clips[i]["seconds"])
            cur = _lux_window(vg, add, cur, k, fi, prepared[k][1], clips[i], rnd, starts[k], end_k,
                              lay["frame"], members[k][1], progress, cfg, tmp, hold=k in hold, motion=lc)
            _lux_sfx(sfx_out or out, sfx_offset + starts[k], sfx_offset + end_k, progress, cfg, hold=k in hold, motion=lc)
            continue
        if not pop:
            vg.append(f"[{fi}:v]{_video_prefix(clips[i])}{prepared[k][1]},scale={fw}:{fh},fps={fps},setpts=PTS-STARTPTS+{a}/TB{rnd}[f{k}];"
                      f"[{cur}][f{k}]overlay={fx}:{fy}:enable='between(t,{a},{bb})'[o{k}]")
            cur = f"o{k}"
            still_border = border_draw_frames(cfg, fw, fh, tmp) if k in follow else None
            selected_border = still_border or border
            if selected_border:
                pattern = selected_border["pattern"]
                if still_border:
                    pattern = pattern.replace("%03d", f"{still_border['count'] - 1:03d}")
                ri = add("-loop", "1", "-framerate", str(selected_border["fps"]), "-i", pattern)
                bw = selected_border["width"]
                vg.append(f"[{ri}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{a}/TB[r{k}];"
                          f"[{cur}][r{k}]overlay={fx - bw}:{fy - bw}:enable='between(t,{a},{bb})'[ob{k}]")
                cur = f"ob{k}"
            continue
        # الانبثاق: الإطار يكبر من مستطيل بلاطته (pop_start_rect) إلى الإطار البارز بالمعامل k(t) ثم يعود، بتعبير في t لكل إطار
        crop_k = clips[i].get("crop") or {}
        sx, sy, sw, sh = pop_start_rect(lay["tiles"][k], crop_k.get("tile_crop"), crop_k.get("frame_crop"), lay["frame"])
        end_k = starts[k] + float(clips[i]["seconds"])
        kx = _pop_expr(cfg, starts[k], end_k)
        fade = float(cfg.path("reel.render.panel.pop.fade"))
        sw_e = f"trunc(({sw}+({fw}-{sw})*{kx})/2)*2"
        sh_e = f"trunc(({sh}+({fh}-{sh})*{kx})/2)*2"
        vg.append(f"[{fi}:v]{_video_prefix(clips[i])}{prepared[k][1]},scale={fw}:{fh},fps={fps},setpts=PTS-STARTPTS+{a}/TB{rnd},format=rgba,"
                  f"fade=t=in:st={a}:d={_fmt(fade)}:alpha=1,fade=t=out:st={_fmt(end_k - fade)}:d={_fmt(fade)}:alpha=1,"
                  f"scale=w='{sw_e}':h='{sh_e}':eval=frame[f{k}];"
                  f"[{cur}][f{k}]overlay=x='{sx}+({fx}-{sx})*{kx}':y='{sy}+({fy}-{sy})*{kx}':enable='between(t,{a},{bb})'[o{k}]")
        cur = f"o{k}"
        if border:
            # الإطار الذهبي يتبع النافذة في كبرها وعودتها: يُكبَّر بالمعامل نفسه وسُمكه يتناسب معه فيبقى ملاصقًا لحافتها
            ri = add("-loop", "1", "-framerate", str(border["fps"]), "-i", border["pattern"])
            bw = border["width"]
            sx_e, sy_e = f"(({sw}+({fw}-{sw})*{kx})/{fw})", f"(({sh}+({fh}-{sh})*{kx})/{fh})"
            vg.append(f"[{ri}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{a}/TB,"
                      f"fade=t=in:st={a}:d={_fmt(fade)}:alpha=1,fade=t=out:st={_fmt(end_k - fade)}:d={_fmt(fade)}:alpha=1,"
                      f"scale=w='trunc({fw + 2 * bw}*{sx_e}/2)*2':h='trunc({fh + 2 * bw}*{sy_e}/2)*2':eval=frame[r{k}];"
                      f"[{cur}][r{k}]overlay=x='{sx}+({fx}-{sx})*{kx}-{bw}*{sx_e}':y='{sy}+({fy}-{sy})*{kx}-{bw}*{sy_e}':"
                      f"enable='between(t,{a},{bb})'[ob{k}]")
            cur = f"ob{k}"
    if cinema:
        cur = reel_cinematic.overlay(vg, add, cur, members, clips, starts, lay["frame"], cfg)
    slide = 0 if cinema else float(rcfg.get("band", {}).get("slide_seconds", 0) or 0)
    for k, (i, _) in enumerate(members):
        a, bb = _fmt(starts[k]), _fmt(starts[k] + float(clips[i]["seconds"]))
        # في الانبثاق لا شريط ولا ترجمة والإطار يتحرك: الطبقات محصورة بين انتهاء الكبر وبدء العودة
        if pop:
            en = f"enable='between(t,{_fmt(starts[k] + grow)},{_fmt(starts[k] + float(clips[i]['seconds']) - shrink)})'"
        elif spark[k]:
            # الشريط ينكشف في طبقة الضوء نفسها؛ الطبقة الكاملة والترجمة لا تظهران إلا والنافذة مفتوحة كلها
            en = f"enable='between(t,{_fmt(starts[k] + spark[k]['full'])},{_fmt(starts[k] + spark[k]['close0'])})'"
        elif lux[k]:
            # الشريط والترجمة بعد استقرار النافذة وحتى يبدأ خروجها: لا حركة كبيرة والعين تقرأ
            en = f"enable='between(t,{_fmt(starts[k] + lgrow)},{_fmt(starts[k] + float(clips[i]['seconds']) - (0 if k in hold else lshrink))})'"
        else:
            en = f"enable='between(t,{a},{bb})'"
        static_png, band_png = prepared[k][2]
        qframes = prepared[k][3]
        si = add("-loop", "1", "-framerate", str(fps), "-i", str(static_png))
        vg.append(f"[{si}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{a}/TB[s{k}];[{cur}][s{k}]overlay=0:0:{en}[s{k}o]")
        cur = f"s{k}o"
        if qframes:
            quote_en = en
            if cinema:
                edge = .8 * reveals[k]
                quote_en = f"enable='between(t,{_fmt(starts[k]+edge)},{_fmt(starts[k]+float(clips[i]['seconds'])-edge)})'"
            gate = clips[i].get("gate") or {}
            if (blink_active and (k in follow or k in hold) and gate.get("end") is not None
                    and cfg.path("reel.render.gate.enabled", True)):
                quote_en = en.replace("enable='", f"enable='lte(t,{_fmt(starts[k] + float(gate['end']))})*")
            lst = out.with_name(f"{out.stem}_quote{k}.txt")
            lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in qframes) + f"file '{qframes[-1][0]}'\n",
                           encoding="utf-8")
            qi = add("-f", "concat", "-safe", "0", "-i", str(lst))
            vg.append(f"[{qi}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{a}/TB[q{k}];[{cur}][q{k}]overlay=0:0:{quote_en}[q{k}o]")
            cur = f"q{k}o"
        bi = add("-loop", "1", "-framerate", str(fps), "-i", str(band_png))
        t0 = starts[k] + grow if pop else (starts[k] + lgrow if lux[k] else (lead if k == 0 else starts[k]))
        pos = (f"x='W*pow(1-min(max((t-{_fmt(t0)})/{_fmt(slide)},0),1),3)':y=0" if slide > 0 and not spark[k] and k not in follow else "0:0")
        if cinema:
            pos = reel_cinema_window.band_position(starts[k], float(clips[i]["seconds"]), reveals[k])
        fade_band = reel_cinema_window.band_filter(float(clips[i]["seconds"]), reveals[k]) if cinema else ""
        vg.append(f"[{bi}:v]fps={fps},format=rgba,{fade_band}setpts=PTS-STARTPTS+{a}/TB[bd{k}];[{cur}][bd{k}]overlay={pos}:{en}[bd{k}o]")
        cur = f"bd{k}o"
    for j, (st0, lst) in enumerate(spark_fx):
        xi = add("-f", "concat", "-safe", "0", "-i", str(lst))
        vg.append(f"[{xi}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{_fmt(st0)}/TB[sx{j}];[{cur}][sx{j}]overlay=0:0:eof_action=pass[sxo{j}]")
        cur = f"sxo{j}"
    pcfg = lc.get("progress") or {}
    if not cinema and progress and (any(lux.values()) or follow) and pcfg.get("enabled"):
        dots = _save(frame_progress(cfg, *progress), tmp / f"panel_progress_{members[0][0]}.png")
        di = add("-loop", "1", "-framerate", str(fps), "-i", str(dots))
        vg.append(f"[{di}:v]fps={fps},format=rgba[pg];[{cur}][pg]overlay=0:0[pgo]")
        cur = "pgo"
    vg.append(f"[{cur}]fps={fps},format=yuv420p[v]")
    rate = rcfg.get("audio_rate", 48000)
    ag = []
    if pop:
        ag.append(f"anullsrc=r={rate}:cl=stereo,atrim=duration={_fmt(intro)},asetpts=PTS-STARTPTS[am_s]")
    for k, (i, _) in enumerate(members):
        sec = _fmt(float(clips[i]["seconds"]))
        ai = _audio_input(add, clips[i]["file"], cfg, fidx[k])
        ag.append(f"[{ai}:a]aresample={rate},aformat=channel_layouts=stereo,"
                  f"{_audio_prefix(clips[i]) or f'atrim=duration={sec},asetpts=PTS-STARTPTS,'}"
                  f"{_gate_filter(clips[i], cfg)}{reel_cinematic_audio.speech_edges(float(sec), cfg)}apad=whole_dur={sec}[am{k}]")
    ag.append(("[am_s]" if pop else "") + "".join(f"[am{k}]" for k in range(n)) + f"concat=n={n + (1 if pop else 0)}:v=0:a=1,{_loudnorm(cfg)}[a]")
    deps.run(_base(*inputs, "-filter_complex", ";".join(vg + ag), "-map", "[v]", "-map", "[a]", "-t", _fmt(total),
                   *_enc(rcfg), str(out)))
    spans = [(i, starts[k] + grow, starts[k] + float(clips[i]["seconds"]) - shrink) for k, (i, _) in enumerate(members)]
    _check_frame_faces(out, spans, lay["frame"], members, clips, cfg, deps, notes)
    return total


def _panel_blink(previous: Path, current: Path, previous_seconds: float, out: Path, cfg, deps: Deps,
                 tmp: Path, nar_bg: Path, nar_plan: dict, bg_at: float, frames: int, progress: tuple | None) -> None:
    """Insert a silent bridge using frame and band layers from both rendered answers."""
    from . import reel_blink

    rcfg = cfg.path("reel.render")
    fps = float(rcfg["fps"])
    track = nar_plan.get("track")
    fx, fy, fw, fh = panel_layout(1, cfg)["frame"]
    border = rcfg["panel"].get("border") or {}
    bw = int(border.get("width", 0)) if border.get("enabled") else 0
    window = (max(0, fx - bw), max(0, fy - bw), min(int(rcfg["width"]), fx + fw + bw),
              min(int(rcfg["height"]), fy + fh + bw))
    _, band = reel_spark.band_boxes(cfg)
    color = str(border.get("color") or cfg.path("brand.accent_color"))
    with tempfile.TemporaryDirectory(dir=tmp) as directory:
        work = Path(directory)
        left, right, still = (work / name for name in ("left.png", "right.png", "background.png"))
        deps.run(_base("-ss", _fmt(max(0.0, previous_seconds - 2 / fps)), "-i", str(previous),
                       "-frames:v", "1", "-threads", "1", str(left)))
        deps.run(_base("-i", str(current), "-frames:v", "1", "-threads", "1", str(right)))
        fog = _save(fog_layer(cfg), work / "fog.png")
        graph = f"{_bg_crop(cfg, _pan_of(nar_plan), bg_at, track)}[bg];[bg][1:v]overlay"
        deps.run(_base(*_bg_input(nar_bg, track, bg_at), "-i", str(fog), "-filter_complex", graph,
                       "-frames:v", "1", "-threads", "1", str(still)))
        with Image.open(left) as first, Image.open(right) as second, Image.open(still) as clean:
            first, second, clean = first.convert("RGB"), second.convert("RGB"), clean.convert("RGB")
            if progress and (lux_cfg(cfg).get("progress") or {}).get("enabled"):
                dots = frame_progress(cfg, *progress)
                clean.paste(dots, (0, 0), dots)
            line = max(4, round(int(rcfg["width"]) * 0.01))
            for i in range(frames):
                phase = i / (frames - 1)
                image = reel_blink.frame(phase, clean, first, second, window, band, line, color)
                image.save(work / f"frame_{i:03}.png", compress_level=1)
        rate = rcfg.get("audio_rate", 48000)
        deps.run(_base("-framerate", str(rcfg["fps"]), "-i", str(work / "frame_%03d.png"),
                       "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo",
                       "-t", _fmt(frames / fps), *_enc(rcfg), str(out)))


def _panel_blink_frames(cfg) -> int:
    if cfg.path("reel.render.cinematic.enabled"):
        return 0
    lc = lux_cfg(cfg)
    seconds = float(lc.get("blink_seconds", 0) or 0) if lc.get("steady_handoff") else 0.0
    return max(5, round(seconds * float(cfg.path("reel.render.fps")))) if seconds > 0 else 0


def _panel_segments(members: list[tuple[int, dict]], clips: dict, out: Path, cfg, deps: Deps, tmp: Path, speakers: dict,
                    notes: list, nar_bg: Path, nar_plan: dict, bg_start: float, progress: tuple | None) -> float:
    """لوحة إجابات السؤال فوق الخلفية المتصلة مشهدًا لكل إجابة ثم ضمّها (تشغيلة 173): أمر ffmpeg واحد لكل الإجابات بلغت ذاكرته 9 GB
    لريل بثلاث إجابات، لأن طبقات الإجابة الثانية والثالثة (مقطعها وقناعها وطبقة الضوء والترجمة) تُفتح من أول المشهد مزاحةً بـa_k فتتكدس
    إطاراتها في طوابير المرشحات حتى يحين زمنها. الإجابات هنا تتتابع بلا تداخل ولا بلاطات، فكل إجابة مشهد وحده بمدخلاته وحدها، والخلفية من
    زمنها (bg_start + بدايتها) فتتصل، ونقطة الضوء تنطلق من ترجمة السابقة (prev)، والمؤثرات تُسجَّل على المشهد كله بزمنها فيه."""
    parts, acc, source_elapsed = [], 0.0, 0.0
    fps = float(cfg.path("reel.render.fps"))
    frames = _panel_blink_frames(cfg)
    previous, previous_seconds = None, 0.0
    for k, member in enumerate(members):
        seg = out.with_name(f"{out.stem}_m{k}{out.suffix}")
        bridge_before = frames / fps if frames and previous else 0.0
        duration = _panel_scene_once([member], clips, seg, cfg, deps, tmp, speakers, notes,
                                     nar_bg, nar_plan, bg_start + source_elapsed, progress,
                                     prev=members[k - 1] if k else None, sfx_out=out, sfx_offset=acc + bridge_before,
                                     has_next=k + 1 < len(members))
        if bridge_before:
            bridge = out.with_name(f"{out.stem}_blink{k}{out.suffix}")
            for attempt in range(2):
                try:
                    _panel_blink(previous, seg, previous_seconds, bridge, cfg, deps, tmp, nar_bg, nar_plan,
                                 bg_start + source_elapsed, frames, progress)
                    if not bridge.is_file() or not bridge.stat().st_size:
                        raise RuntimeError("ملف انتقال فارغ")
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    bridge.unlink(missing_ok=True)
                    if attempt:
                        raise reel_quality.ReelQualityError("تعذّر تركيب انتقال النافذة بعد محاولتين") from exc
                    log.warning("إعادة انتقال نافذة الريل وحده: %s", str(exc)[:160])
                else:
                    parts.append(bridge)
                    break
        parts.append(seg)
        previous, previous_seconds = seg, duration
        acc += bridge_before + duration
        source_elapsed += duration
    lst = out.with_name(f"{out.stem}_parts.txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts), encoding="utf-8")
    deps.run(_base("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)))
    for p in parts:
        try:
            p.unlink()
        except OSError:
            pass
    return acc


# ───────────────────── الإجابة الأم وصداها (طلب صاحب المشروع 23/11، meta_echo) ─────────────────────

def _master_texts(sc: dict, clip: dict, spans: list, cuts: list, bounds: list, heard: list) -> list[str]:
    """نص كل قطعة من الأم (قضية 2020): ترجمتها المعتمدة كاملة تُقسم بعد ترجمة الفكرة التي يليها صداها، فيُقرأ تحت القطعة ما يُسمع
    فيها وحده. موضع القسمة آخر كلمات ترجمة الفكرة في الترجمة الكاملة (بعد موضع القسمة السابقة)، وإلا بنسبة زمن القسمة من مدة الأم.
    بلا ترجمة كاملة ← ترجمات الأفكار التي تقع في كل قطعة متصلة."""
    full = (clip.get("display_text") or sc.get("quote_arabic") or "").split()
    n = len(bounds) - 1
    if not full:
        out = [[] for _ in range(n)]
        for t0, t1, words, seg in spans:
            m = next((k for k in range(n) if bounds[k] - 1e-6 <= t0 < bounds[k + 1]), n - 1)
            out[m].append(seg.get("text_ar", ""))
        return [" ".join(x).strip() for x in out]
    idx, prev = [], 0
    span_len = max(bounds[-1] - bounds[0], 1e-6)
    for m in range(n - 1):
        c, j = cuts[m]
        tail = (spans[j][3].get("text_ar") or "").split()[-3:]
        k = None
        if tail:
            for q in range(prev, len(full) - len(tail) + 1):
                if full[q:q + len(tail)] == tail:
                    k = q + len(tail)
                    break
        if k is None:
            k = round(len(full) * (c - bounds[0]) / span_len)
        k = min(max(k, prev), len(full))
        idx.append(k)
        prev = k
    edges = [0] + idx + [len(full)]
    return [" ".join(full[edges[m]:edges[m + 1]]) for m in range(n)]


def _master_spans(sc: dict, clip: dict, segments: list, cfg, diag: dict) -> list:
    """حدود أفكار الأم المسموعة [(t0، t1، كلمات، الفكرة)] بترتيبها. قضية 2027: فكرة لم تبلغ مطابقتها الحد (مفرِّغ يسمع التركية برسم
    آخر) أسقطت الصدى كله فعُرض السؤال لوحةً عادية بانبثاقها والصدى بكلامه كله. الآن تُعاد مطابقتها بالحد الأرخى (exact.relaxed_ratio)
    داخل كلمات الاقتباس كله المسموع وحدها (لا الملف كله، فلا تقع في كلام بعيد)، وما لم يُسمع بعدها يُسقط وحده ويُسجَّل سببه."""
    out = []
    relaxed = cfg.path("reel.render.echo.relaxed_ratio")
    whole = None
    for seg in segments or []:
        got = reel_clash.span_times(clip, {"sub_original": seg.get("sub_original", "")}, cfg)
        if not got and relaxed:
            if whole is None:
                whole = reel_clash.span_times(clip, {"sub_original": sc.get("quote_original", "")}, cfg,
                                              min_ratio=float(relaxed)) or ()
            if whole:
                got = reel_clash.span_times({"heard": whole[2]}, {"sub_original": seg.get("sub_original", "")}, cfg,
                                            min_ratio=float(relaxed))
        if not got:
            diag.setdefault("unheard_ideas", []).append(seg.get("idea"))
            continue
        out.append((got[0], got[1], got[2], seg))
    return out


def echo_sequence(members: list[tuple[int, dict]], clips: dict, cfg, diag: dict | None = None) -> list[dict] | None:
    """تتابع لوحة سؤال فيها أم وصدى، أو None فتُركَّب اللوحة كما كانت. الأم تُقسم أفكارًا بحدودها المسموعة (reel_clash.span_times على
    كلمات الملف المسموعة، ضبط Q13)، وبعد كل فكرة صداها: القطعة التي تكررها من إجابة أخرى، بحدودها المسموعة كذلك. ثم الأم المعاكسة
    وصداها، ثم ما بقي من الإجابات كاملًا. فكرة للأم لا تُسمع حدودها ← None (لا تقسيم بتخمين)؛ صدى لا يُسمع أو أقصر من min_seconds ←
    يُعرض إجابةً كاملة بعد الصدى. كل عنصر: {i, role (primary|opposing|echo|plain), src0, src1 (ثواني الملف؛ plain بلاهما)، seconds،
    depth، color، text، words}، ثم start وuntil بثواني المشهد (until: حتى تعود الأم أو ينتهي دورها فتختفي إطارات الصدى)."""
    ec = cfg.path("reel.render.echo") or {}
    diag = diag if diag is not None else {}
    if not ec.get("enabled") or len(members) < 2:
        return None
    by_pid = {sc.get("point_id"): (i, sc) for i, sc in members}
    masters = [(i, sc) for i, sc in members
               if i in clips and (sc.get("echo") or {}).get("role") in ("primary", "opposing")]
    if not masters:
        return None
    colors = ec.get("colors") or {}
    echo_colors = list(colors.get("echo") or ["#2FA36B", "#2F7FD6"])
    pre, post = float(ec.get("pre", 0.4)), float(ec.get("post", 0.3))
    epre, epost = float(ec.get("echo_pre", 0.15)), float(ec.get("echo_post", 0.2))
    min_echo, max_depth = float(ec.get("min_seconds", 1.2)), max(int(ec.get("max_depth", 2)), 1)
    lead = transition_seconds(cfg)
    seq: list[dict] = []
    used: set[int] = set()
    for i, sc in masters:
        clip, e = clips[i], sc["echo"]
        fsec = float(clip.get("file_seconds") or clip.get("seconds") or 0)
        if ec.get("drop_unheard_ideas"):
            spans = _master_spans(sc, clip, e.get("segments") or [], cfg, diag)
        else:
            spans = []
            for seg in e.get("segments") or []:
                got = reel_clash.span_times(clip, {"sub_original": seg.get("sub_original", "")}, cfg)
                if not got:
                    diag["reason"] = "unheard"
                    return None
                spans.append((got[0], got[1], got[2], seg))
        # التداخل بالكلمات المسموعة لا بالحدود: هامشا فكرتين متجاورتين يتلامسان دائمًا
        if not spans:
            diag["reason"] = "unheard"
            return None
        if any(spans[k + 1][2][0][0] < spans[k][2][-1][1] - 1e-6 for k in range(len(spans) - 1)):
            diag["reason"] = "overlap"
            return None
        used.add(i)
        color = colors.get("opposing") if e["role"] == "opposing" else colors.get("primary")
        # قضية 2027: ألوان الصدى بالتناوب على رقمه في الأم كلها (صدى1 أحمر، صدى2 أخضر، صدى3 أحمر…) كما تُرقَّم في قضية الأسئلة،
        # لا بعمقه في الفكرة الواحدة (echo.color_by: number)
        by_number = ec.get("color_by") == "number"
        n_echo = 0
        # صدى كل فكرة أولًا: عددها يحدد حجم نوافذها ومواضعها (echo_geometry)، ووجوده يحدد أين تُقطع الأم
        found_per: list[list] = []
        for t0, t1, words, seg in spans:
            found = []
            for ie, esc in members:
                ee = esc.get("echo") or {}
                if (ie in used or ie not in clips or ee.get("role") != "echo" or ee.get("of") != sc.get("point_id")
                        or ee.get("idea") != seg.get("idea")):
                    continue
                got = reel_clash.span_times(clips[ie], {"sub_original": ee.get("sub_original", "")}, cfg)
                if not got:
                    continue
                efs = float(clips[ie].get("file_seconds") or clips[ie].get("seconds") or 0)
                a, b = max(got[0] - epre, 0.0), min(got[1] + epost, efs)
                if b - a < min_echo:
                    continue
                found.append((ie, ee, a, b, got[2]))
                used.add(ie)
                if len(found) >= max_depth:
                    break
            found_per.append(found)
        # قضية 2020 (طلب صاحب المشروع): الأم تُعرض كلها من أول كلامها إلى آخره، وتُقطع بعد الجملة التي يؤكدها صداها مباشرة أينما
        # وقعت في الفقرة (نهاية الفكرة + post)، لا عند بداية الفكرة التالية؛ ولا قطع عند فكرة بلا صدى
        if not ec.get("cut_after_idea"):
            # السلوك قبل قضية 2020: قطعة لكل فكرة من بدايتها إلى بداية التالية، وصداها بعدها
            bounds = ([max(spans[0][0] - max(pre, lead), 0.0)] + [sp[0] for sp in spans[1:]]
                      + [min(spans[-1][1] + post, fsec)])
            for j, (t0, t1, words, seg) in enumerate(spans):
                seq.append({"i": i, "role": e["role"], "src0": round(bounds[j], 3), "src1": round(bounds[j + 1], 3),
                            "depth": 0, "color": color, "text": seg.get("text_ar", ""), "words": words,
                            "idea": seg.get("idea")})
                for k, (ie, ee, ea, eb, ewords) in enumerate(found_per[j], 1):
                    n_echo += 1
                    seq.append({"i": ie, "role": "echo", "src0": round(ea, 3), "src1": round(eb, 3), "depth": k,
                                "of_n": len(found_per[j]),
                                "color": echo_colors[((n_echo if by_number else k) - 1) % len(echo_colors)],
                                "text": ee.get("text_ar", ""), "words": ewords, "idea": seg.get("idea")})
            continue
        # حدّا الكلام المسموع (البوابة، Q6/Q13) لا حدّا الاقتطاع: صوت القطعة غير مبوَّب، فما قبل الكلام قد يكون كلام غيره
        fz = clip.get("freeze") or {}
        tr = clip.get("trim")
        if fz.get("src1"):
            start, end = float(fz["src0"]), min(float(fz["src1"]), fsec)
        elif tr:
            start, end = float(tr[0]), min(float(tr[1]), fsec)
        else:
            start, end = max(spans[0][0] - max(pre, lead), 0.0), min(spans[-1][1] + post, fsec)
        start, end = min(start, spans[0][0]), max(end, spans[-1][1])
        cuts: list[tuple[float, int]] = []
        for j, (t0, t1, words, seg) in enumerate(spans):
            if not found_per[j]:
                continue
            nxt = spans[j + 1][0] if j + 1 < len(spans) else end
            cut = min(t1 + post, max(nxt, t1), end)
            if cut <= start + 0.05 or (cuts and cut <= cuts[-1][0] + 0.05):
                continue
            cuts.append((round(cut, 3), j))
        bounds = [round(start, 3)] + [c for c, _ in cuts] + [round(end, 3)]
        if bounds[-1] - bounds[-2] < 0.05 and len(bounds) > 2:
            bounds.pop()
        heard = [wd for wd in (clip.get("heard") or []) if start - 1e-6 <= float(wd[0]) <= end + 1e-6]
        texts = _master_texts(sc, clip, spans, cuts, bounds, heard)
        for m in range(len(bounds) - 1):
            a, b = bounds[m], bounds[m + 1]
            j = cuts[m][1] if m < len(cuts) else None
            seq.append({"i": i, "role": e["role"], "src0": a, "src1": b, "depth": 0, "color": color,
                        "text": texts[m], "words": [wd for wd in heard if a - 1e-6 <= float(wd[0]) < b],
                        "idea": spans[j][3].get("idea") if j is not None else None})
            for k, (ie, ee, ea, eb, words) in enumerate(found_per[j] if j is not None else [], 1):
                n_echo += 1
                seq.append({"i": ie, "role": "echo", "src0": round(ea, 3), "src1": round(eb, 3), "depth": k,
                            "of_n": len(found_per[j]),
                            "color": echo_colors[((n_echo if by_number else k) - 1) % len(echo_colors)],
                            "text": ee.get("text_ar", ""), "words": words, "idea": spans[j][3].get("idea")})
    if not any(x["role"] == "echo" for x in seq):
        diag.setdefault("reason", "no_echo_heard")
        return None
    for i, _ in members:
        if i in clips and i not in used:
            seq.append({"i": i, "role": "plain", "depth": 0, "color": colors.get("primary")})
    t = 0.0
    for x in seq:
        x["seconds"] = round(float(clips[x["i"]]["seconds"]) if x["role"] == "plain" else x["src1"] - x["src0"], 3)
        x["start"] = round(t, 3)
        t += x["seconds"]
    for k, x in enumerate(seq):
        nxt = next((y["start"] for y in seq[k + 1:] if y["role"] != "echo"), t)
        x["until"] = round(x["start"] + x["seconds"] if x["role"] == "plain" else nxt, 3)
    return seq


def echo_geometry(frame: tuple, depth: int, count: int, cfg) -> tuple[int, int, int, int]:
    """(x، y، العرض، الارتفاع) لنافذة القطعة (دالة خالصة). الأم (depth 0) في إطارها كاملًا. صدى k من count صدى لفكرة واحدة
    (طلب صاحب المشروع 25/11): كل نوافذ صدى الفكرة أصغر من الأم بنسبة step × count (5% لصدى واحد، 10% لاثنين، 15% لثلاثة…)،
    وزاويتها العليا اليمنى مزاحة عن زاوية الأم بـstep × k من عرضها يسارًا ومن ارتفاعها أسفل، فتلتقي الزاوية السفلى اليسرى لآخر صدى
    بالزاوية السفلى اليسرى لإطار الأم. نصيب كل صدى من التصغير يُقلَّل حين يتجاوز التصغير 1 − min_scale (لا نافذة أصغر منه)."""
    fx, fy, fw, fh = (int(v) for v in frame)
    if depth <= 0 or count <= 0:
        return fx, fy, fw, fh
    ec = cfg.path("reel.render.echo") or {}
    step = float(ec.get("shrink_step", 0.05))
    if ec.get("geometry") == "nested":
        # قضية 2027 (طلب صاحب المشروع): الصدى الأول أصغر من الأم 5%، وكل صدى بعده أصغر 5% من الذي قبله (تصغير متراكم)، وكلها
        # على زاوية الأم السفلى اليسرى فيبقى من كل نافذة تحت التي فوقها شريط على حافتيها العليا واليمنى
        s = max((1.0 - step) ** depth, float(ec.get("min_scale", 0.55)))
        ew, eh = max(int(fw * s) // 2 * 2, 2), max(int(fh * s) // 2 * 2, 2)
        return fx, fy + fh - eh, ew, eh
    step = min(step, (1.0 - float(ec.get("min_scale", 0.55))) / count)
    s = 1.0 - step * count
    ew, eh = max(int(fw * s) // 2 * 2, 2), max(int(fh * s) // 2 * 2, 2)
    right, top = fx + fw - round(step * depth * fw), fy + round(step * depth * fh)
    if depth >= count:
        # آخر صدى على زاوية الأم السفلى اليسرى بالضبط (التقريب إلى أعداد زوجية لا يزيحها)
        return fx, fy + fh - eh, ew, eh
    return right - ew, top, ew, eh


def _echo_quote_times(x: dict, n: int) -> list[float]:
    """أزمنة ظهور كلمات ترجمة القطعة بثواني القطعة: موزّعة بين أول كلمة مسموعة منها وآخرها."""
    words = x.get("words") or []
    if not words or n <= 0:
        return [0.0] * max(n, 0)
    a, b = float(words[0][0]) - x["src0"], float(words[-1][1]) - x["src0"]
    a = max(a, 0.0)
    b = max(min(b, x["seconds"] - 0.1), a)
    return [round(a + (b - a) * k / n, 3) for k in range(n)]


def _echo_scene(seq: list[dict], members: list[tuple[int, dict]], clips: dict, out: Path, cfg, deps: Deps, tmp: Path,
                speakers: dict, notes: list, nar_bg: Path | None = None, nar_plan: dict | None = None,
                bg_start: float = 0.0) -> float:
    """لوحة الأم وصداها بأمر ffmpeg واحد: الأم في نافذة الكلام بإطارها (ذهبي، والمعاكسة فضي)، وكل صدى نافذة أصغر منها أسفلها
    ويسارها (echo_geometry)، يتبدّل لونه أخضر وأزرق بلمعة الإطار نفسها. القطعة تلعب في وقتها ثم تُجمَّد على آخر إطار حتى تعود الأم،
    فتختفي إطارات الصدى. الصوت صوت القطعة النشطة وحدها، والشريط والترجمة لها وينزلان بقدر عمقها. الخلفية كلوحة الإجابة الواحدة."""
    rcfg = cfg.path("reel.render")
    W, H, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    ec = rcfg.get("echo") or {}
    lay = panel_layout(1, cfg)
    fx, fy, fw, fh = lay["frame"]
    by_i = dict(members)
    inputs: list[str] = []
    count = 0

    def add(*args) -> int:
        nonlocal count
        inputs.extend(args)
        count += 1
        return count - 1
    r, g, b = imaging.hex_rgb(cfg.path("brand.primary_color"))
    navy = f"0x{r:02X}{g:02X}{b:02X}"
    vg: list[str] = []
    if nar_bg is not None and nar_plan is not None:
        add(*_bg_input(nar_bg, nar_plan.get("track"), bg_start))
        fog = add("-loop", "1", "-framerate", str(fps), "-i", str(_save(fog_layer(cfg), tmp / f"echo_fog_{members[0][0]}.png")))
        vg.append(f"{_bg_crop(cfg, _pan_of(nar_plan), bg_start, nar_plan.get('track'))}[p0];"
                  f"[p0]fps={fps}[bb];[{fog}:v]format=rgba[fg];[bb][fg]overlay=0:0[base]")
    else:
        add("-f", "lavfi", "-i", f"color=c={navy}:s={W}x{H}:r={fps}")
        vg.append(f"[0:v]fps={fps}[base]")
    crops: dict[int, str] = {}
    layers: dict[int, tuple] = {}
    for i in dict.fromkeys(x["i"] for x in seq):
        clip, scene = clips[i], by_i[i]
        crop = {} if clip.get("split_screen") else _prepare_crop(clip, cfg, deps, scene, notes)
        _, frame_expr = _panel_crops(clip, crop, scene, scene.get("q"), None, lay["frame"], cfg, deps, notes)
        fc = (clip.get("crop") or {}).get("frame_crop")
        # قصّ ثابت: القطع تُقتطع من الملف بأزمنتها فلا يصلح تعبير التتبّع المحسوب بأزمنة المقطع كاملًا
        if clip.get("speaker_shots"):
            # Echo fragments restart at t=0, so whole-clip shot times are unsafe here.
            frame_expr = _split_screen_filter(*lay["frame"][2:], cfg)
        crops[i] = f"crop={fc['w']}:{fc['h']}:{fc['x']}:{fc['y']}" if fc else frame_expr
        if isinstance(clip.get("crop"), dict):
            clip["crop"]["echo"] = [{k: x[k] for k in ("role", "src0", "src1", "depth") if k in x} for x in seq if x["i"] == i]
    cur = "base"
    a_idx: list[int] = []
    for k, x in enumerate(seq):
        clip = clips[x["i"]]
        st, un = _fmt(x["start"]), _fmt(x["until"])
        fi = add("-i", str(clip["file"]))
        a_idx.append(_audio_input(add, clip["file"], cfg, fi))
        hold = max(x["until"] - x["start"] - x["seconds"], 0.0)
        if x["role"] == "plain":
            head = _video_prefix(clip)
        else:
            head = f"trim=start={_fmt(x['src0'])}:end={_fmt(x['src1'])},setpts=PTS-STARTPTS,"
        if hold > 0.01:
            head += f"tpad=stop_mode=clone:stop_duration={_fmt(hold)},"
        px, py, ew, eh = echo_geometry(lay["frame"], x.get("depth", 0), x.get("of_n", 0), cfg)
        rnd = _round_inputs(cfg, ew, eh, tmp, add, st, x["until"] - x["start"], 100 + k)
        vg.append(f"[{fi}:v]{head}{crops[x['i']]},scale={ew}:{eh},fps={fps},setpts=PTS-STARTPTS+{st}/TB{rnd}[e{k}];"
                  f"[{cur}][e{k}]overlay={px}:{py}:enable='between(t,{st},{un})'[eo{k}]")
        cur = f"eo{k}"
        border = border_frames(cfg, ew, eh, tmp, x.get("color"))
        if border:
            ri = add("-loop", "1", "-framerate", str(border["fps"]), "-i", border["pattern"])
            bw = border["width"]
            vg.append(f"[{ri}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{st}/TB[er{k}];"
                      f"[{cur}][er{k}]overlay={px - bw}:{py - bw}:enable='between(t,{st},{un})'[ero{k}]")
            cur = f"ero{k}"
    slide = float(rcfg.get("band", {}).get("slide_seconds", 0) or 0)
    lead = transition_seconds(cfg)
    for k, x in enumerate(seq):
        i, clip, scene = x["i"], clips[x["i"]], by_i[x["i"]]
        st, en_t = x["start"], x["start"] + x["seconds"]
        en = f"enable='between(t,{_fmt(st)},{_fmt(en_t)})'"
        if x["role"] == "plain":
            (static_png, band_png), qframes = _clip_layers(i, scene, clip, cfg, deps, tmp, speakers, notes, cover=False)
        else:
            _apply_chyron(scene, clip, cfg, deps, speakers, notes, i)
            bscene = scene
            if (rcfg.get("echo") or {}).get("band_matches_frame") and x.get("color"):
                bscene = dict(scene, band_color=x["color"])
            static, band = frame_clip_layers(cfg, bscene, cover=False, quote=False)
            static_png = _save(static, tmp / f"echo_{k}_static.png")
            band_png = _save(band, tmp / f"echo_{k}_band.png")
            qframes = None
            text = " ".join(str(x.get("text") or "").split())
            if text:
                arabic = reel_clash.is_arabic_speech({"language": scene.get("language") or "",
                                                      "quote_original": scene.get("quote_original") or ""}, cfg)
                qframes = quote_frames(cfg, text, _echo_quote_times(x, len(text.split())), x["seconds"], tmp,
                                       f"echo_quote_{k}", "word" if arabic else "line")
        # الشريط والترجمة في مكانهما تحت إطار الأم: نوافذ الصدى داخل حدودها (آخرها يلتقي زاويتها السفلى اليسرى)
        yoff = 0
        si = add("-loop", "1", "-framerate", str(fps), "-i", str(static_png))
        vg.append(f"[{si}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{_fmt(st)}/TB[es{k}];[{cur}][es{k}]overlay=0:{yoff}:{en}[eso{k}]")
        cur = f"eso{k}"
        if qframes:
            lst = out.with_name(f"{out.stem}_echoq{k}.txt")
            lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in qframes) + f"file '{qframes[-1][0]}'\n",
                           encoding="utf-8")
            qi = add("-f", "concat", "-safe", "0", "-i", str(lst))
            vg.append(f"[{qi}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{_fmt(st)}/TB[eq{k}];[{cur}][eq{k}]overlay=0:{yoff}:{en}[eqo{k}]")
            cur = f"eqo{k}"
        bi = add("-loop", "1", "-framerate", str(fps), "-i", str(band_png))
        t0 = lead if k == 0 else st
        # الشريط ينزلق عند أول ظهور للمتكلم وحده: عودة الأم بعد صداها تُكمل كلامها فلا يدخل شريطها من جديد
        first = all(y["i"] != i for y in seq[:k])
        pos = (f"x='W*pow(1-min(max((t-{_fmt(t0)})/{_fmt(slide)},0),1),3)':y={yoff}" if slide > 0 and first
               else f"0:{yoff}")
        vg.append(f"[{bi}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{_fmt(st)}/TB[eb{k}];[{cur}][eb{k}]overlay={pos}:{en}[ebo{k}]")
        cur = f"ebo{k}"
    vg.append(f"[{cur}]fps={fps},format=yuv420p[v]")
    rate = rcfg.get("audio_rate", 48000)
    ag = []
    fade = _fmt(float(ec.get("audio_fade", 0.03)))
    for k, x in enumerate(seq):
        clip, sec = clips[x["i"]], _fmt(x["seconds"])
        if x["role"] == "plain":
            body = (f"{_audio_prefix(clip) or f'atrim=duration={sec},asetpts=PTS-STARTPTS,'}{_gate_filter(clip, cfg)}"
                    f"{reel_cinematic_audio.speech_edges(float(sec), cfg)}")
        else:
            # حواف القطعة تلاشٍ قصير فلا تُسمع طقطقة القطع بين الأم وصداها
            body = (f"atrim=start={_fmt(x['src0'])}:end={_fmt(x['src1'])},asetpts=PTS-STARTPTS,"
                    f"afade=t=in:d={fade},afade=t=out:st={_fmt(max(x['seconds'] - float(fade), 0))}:d={fade},")
        ag.append(f"[{a_idx[k]}:a]aresample={rate},aformat=channel_layouts=stereo,{body}apad=whole_dur={sec}[ea{k}]")
    ag.append("".join(f"[ea{k}]" for k in range(len(seq))) + f"concat=n={len(seq)}:v=0:a=1,{_loudnorm(cfg)}[a]")
    total = sum(x["seconds"] for x in seq)
    deps.run(_base(*inputs, "-filter_complex", ";".join(vg + ag), "-map", "[v]", "-map", "[a]", "-t", _fmt(total),
                   *_enc(rcfg), str(out)))
    t = cfg.path("reel.render.texts")
    masters = [x for x in seq if x["role"] in ("primary", "opposing")]
    if t.get("comment_echo"):
        first = by_i[masters[0]["i"]]
        notes.append(t["comment_echo"].format(channel=first.get("channel_display", ""),
                                              ideas=len({(x["i"], x["idea"]) for x in masters}),
                                              echoes=sum(1 for x in seq if x["role"] == "echo")))
    return total


def lost_spans(times: list, boxes_list: list, fw: int, fh: int, cfg) -> list[list[float]]:
    """فترات غاب فيها وجه كامل عن نافذة الكلام في الملف الناتج (دالة خالصة). «كامل» = صندوق ارتفاعه ≥ min_face × ارتفاع النافذة
    وحافتاه الأفقيتان داخلها بهامش edge × عرضها (وجه مقصوص على الحافة غائب). فترة تُحسب إن امتدت lost_seconds فأكثر بين أول لقطة
    غائبة وآخرها؛ اللقطة الواحدة لا تكفي (التفاتة أو ومضة انتقال)."""
    fc = cfg.path("reel.render.crop.frame_check") or {}
    min_h, edge = float(fc.get("min_face", 0.12)) * fh, float(fc.get("edge", 0.02)) * fw
    need = float(fc.get("lost_seconds", 1.0))
    out: list[list[float]] = []
    run: list[float] = []
    for t, boxes in list(zip(times, boxes_list)) + [(None, None)]:
        ok = t is not None and any(float(b[3]) >= min_h and float(b[0]) >= edge and float(b[0]) + float(b[2]) <= fw - edge
                                   for b in boxes or [])
        if t is not None and not ok:
            run.append(float(t))
            continue
        if run and run[-1] - run[0] >= need:
            out.append([round(run[0], 2), round(run[-1], 2)])
        run = []
    return out


def _check_frame_faces(out: Path, spans: list, frame: tuple, members: list, clips: dict, cfg, deps: Deps, notes: list) -> None:
    """فحص بعد التركيب (ريل c28aa5d5bfea): وجوه نافذة الكلام في ملف المشهد الناتج نفسه، مستقلًا عن منطق التتبع. غياب وجه كامل
    lost_seconds فأكثر ← سطر تحذير بالقناة والثواني في تعليق التركيب وقضية المراجعة، ويُحفظ في render_crops. تنبيه لا حجب:
    التفاتة المتحدث أو لقطة تعرضها القناة داخل كلامه تبدو غيابًا أيضًا، ومنع ريل سليم أسوأ من تنبيه زائد. العطل ← لا شيء."""
    fc = cfg.path("reel.render.crop.frame_check") or {}
    if not fc.get("enabled") or getattr(deps, "frame_faces", None) is None:
        return
    try:
        fps = float(fc.get("fps", 2))
        boxes_list = deps.frame_faces(out, frame, fps)
    except Exception as exc:  # noqa: BLE001 -- الفحص تحسين
        log.warning("تعذّر فحص وجوه نافذة الكلام: %s", str(exc)[:120])
        return
    times = [k / fps for k in range(len(boxes_list or []))]
    t = cfg.path("reel.render.texts")
    for i, a, b in spans:
        def check(*args):
            return reel_cinematic.exclude_cutaway(lost_spans(*args), clips[i], cfg)

        if clips[i].get("split_screen"):
            failed = reel_director.recover_shots(clips[i], a, times, boxes_list, frame, cfg, check)
            if failed:
                clips[i]["lost_shots"] = failed
            continue
        if clips[i].get("audio_only"):
            continue
        idx = [k for k, tk in enumerate(times) if a <= tk <= b]
        lost = check([times[k] - a for k in idx], [boxes_list[k] for k in idx], int(frame[2]), int(frame[3]), cfg)
        if isinstance(clips[i].get("crop"), dict):
            clips[i]["crop"]["frame_check"] = {"samples": len(idx), "lost": lost}
        if lost:
            scene = dict(members)[i]
            spans_txt = "، ".join(f"{x:.0f}–{y:.0f}" for x, y in lost)
            notes.append(t["comment_face_lost"].format(channel=scene.get("channel_display", ""), spans=spans_txt))


def _real_frame_faces(path: Path, frame: tuple, fps: float) -> list:
    """صناديق الوجوه في نافذة الكلام لكل لقطة من ملف المشهد بمعدل fps (إحداثيات داخل النافذة)."""
    import io
    fx, fy, fw, fh = (int(v) for v in frame)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={fps},crop={fw}:{fh}:{fx}:{fy}",
                          "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=300).stdout
    sig = b"\x89PNG\r\n\x1a\n"
    return [list(imaging.face_boxes(Image.open(io.BytesIO(sig + part)).convert("RGB"))) for part in raw.split(sig) if part]


def _panel_groups(order: list, script: dict, clips: dict) -> dict[int, list[int]]:
    """مجموعات اللوحات في سيناريو v2: المقاطع المتتالية (kind=clip) ذات q الواحد، مرتبة بترتيب السيناريو، {فهرس أول عضو: فهارس
    الأعضاء}. مقطع لم يُنزَّل (ليس في clips) يُسقط من مجموعته ولوحة لم يبقَ فيها مقطع لا تُركَّب (P2c-1). v1 ← لا مجموعات."""
    if not reel_script.is_v2(script):
        return {}
    groups: dict[int, list[int]] = {}
    for members in _iter_runs(order):
        present = [i for i in members if i in clips]
        if present:
            groups[present[0]] = present
    return groups


def _iter_runs(order: list):
    """مقاطع متتالية ذات q واحد من order (kind=clip وq غير None)."""
    run, last = [], None
    for i, sc in order:
        if sc.get("kind") == "clip" and sc.get("q") is not None:
            if run and sc.get("q") != last:
                yield run
                run = []
            run.append(i)
            last = sc.get("q")
        elif run:
            yield run
            run, last = [], None
    if run:
        yield run


def _question_text(script: dict, first_member: int) -> str:
    """نص بطاقة السؤال الذي تتبعه الإجابات التي أولها هذا الفهرس (للتعليق وسجل المحذوف)."""
    q = script["scenes"][first_member].get("q")
    return next((sc.get("text", "") for sc in script["scenes"]
                 if (sc.get("kind") == "narration" and sc.get("role") == "question" and sc.get("q") == q)
                 or (sc.get("kind") == "title_card" and q is not None and sc.get("hook_q") == q)), "")


# ───────────────────── قائمة ضيوف الحلقة وتحديد القائل من النص (Issue #1679، Q12) ─────────────────────

ROSTER_TOOL = {
    "name": "read_roster",
    "description": "يعيد ضيوف الحلقة ومقدّمها: الاسم كما كُتب وبالعربية وصفة كل واحد ومن هو المقدّم",
    "input_schema": {"type": "object", "properties": {"people": {"type": "array", "items": {
        "type": "object",
        "properties": {"name_arabic": {"type": "string"}, "name_original": {"type": "string"},
                       "role_arabic": {"type": "string"}, "is_host": {"type": "boolean"},
                       # R14: من يظهر ويتكلم في الحلقة (مقدّم أو ضيف أو مراسل) أم من يدور عنه الخبر فقط (discussed) ولا يُعدّ ضيفًا
                       "appears": {"type": "string", "enum": ["host", "guest", "correspondent", "discussed"]}},
        "required": ["name_arabic", "name_original", "role_arabic", "is_host", "appears"]}}},
        "required": ["people"]},
}
ATTRIBUTE_TOOL = {
    "name": "attribute_clips",
    "description": "يعيد لكل مقطع قائله من قائمة الضيوف والسطر الذي دلّ عليه",
    "input_schema": {"type": "object", "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {"point_id": {"type": "string"}, "speaker": {"type": "string"}, "evidence": {"type": "string"},
                       "reason": {"type": "string"}},
        "required": ["point_id", "speaker", "evidence", "reason"]}}},
        "required": ["clips"]},
}


def _call_tool(cfg, tool: dict, system: str, content: list, key: str, client=None, section: str = "speaker_check") -> list[dict]:
    """نداء Haiku واحد بأداة إجبارية يعيد قائمة حقل key؛ الرفض أو ردّ غير صالح يرفع."""
    from . import llm
    scfg = cfg.path("reel.render." + section) or {}
    if client is None:
        from anthropic import Anthropic

        from .config import env
        client = Anthropic(api_key=env("ANTHROPIC_API_KEY", required=True))
    resp = llm.create(client, cfg=cfg, model=scfg.get("model", "haiku"), max_tokens=int(scfg.get("max_tokens", 1200)),
                      system=system, tools=[tool], tool_choice={"type": "tool", "name": tool["name"]},
                      messages=[{"role": "user", "content": content}])
    if getattr(resp, "stop_reason", "") == "refusal":
        raise RuntimeError("رفض النموذج")
    for b in getattr(resp, "content", None) or []:
        if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == tool["name"]:
            out = (getattr(b, "input", None) or {}).get(key)
            if isinstance(out, list) and all(isinstance(x, dict) for x in out):
                return out
    raise ValueError("ردّ غير صالح من " + tool["name"])


def _real_read_roster(lines: str, jpegs: list, cfg) -> list[dict]:
    import base64
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(b).decode("ascii")}} for b in jpegs]
    content.append({"type": "text", "text": "أسطر أول الحلقة:\n" + lines})
    return _call_tool(cfg, ROSTER_TOOL, cfg.path("reel.render.speaker_check.roster_system", ""), content, "people")


def _real_attribute_clips(roster: list, items: list, cfg) -> list[dict]:
    import json
    payload = json.dumps({"roster": roster, "clips": items}, ensure_ascii=False)
    return _call_tool(cfg, ATTRIBUTE_TOOL, cfg.path("reel.render.speaker_check.attribute_system", ""),
                      [{"type": "text", "text": payload}], "clips")


MATCH_FACES_TOOL = {
    "name": "match_speaker_faces",
    "description": "يعيد لكل مرشّح اسم المرجع الذي يطابق وجه متكلمه، أو none، أو unsure",
    "input_schema": {"type": "object", "properties": {"results": {"type": "array", "items": {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "same_as": {"type": "string"}, "reason": {"type": "string"}},
        "required": ["n", "same_as", "reason"]}}},
        "required": ["results"]},
}


_FACE_ENGINE: list = []


def _face_engine(cfg, work: Path):
    """محرّك الوجوه مرة واحدة للتركيب (نموذجا opencv_zoo يُنزَّلان إلى مجلد العمل)."""
    from . import speaker_map
    if not _FACE_ENGINE:
        model_dir = Path(work) / "face_models"
        model_dir.mkdir(parents=True, exist_ok=True)
        _FACE_ENGINE.append(speaker_map.FaceEngine(*speaker_map.fetch_models(cfg, model_dir), cfg))
    return _FACE_ENGINE[0]


def _real_build_speaker_map(video_id: str, cfg, work, times: list | None = None) -> dict:
    """خريطة متكلمي الحلقة (S4): الحلقة بدقة منخفضة ← وجوه مجمَّعة ← أسماء الشريط بقراءة موجَّهة؛ تُعاد بصيغة الحفظ. مع times (لحظات
    الاقتباس بثواني الحلقة) تُنزَّل أقسام حولها وعيّنات موزّعة على الحلقة لا الحلقة كلها (speaker_map.sections)."""
    from . import speaker_map
    work = Path(work) / f"map_{video_id}"
    work.mkdir(parents=True, exist_ok=True)
    dl = speaker_map.download_episode(video_id, int(cfg.path("speaker_map.height") or 240), work, speaker_map.proxy_url(),
                                      times=times, cfg=cfg)
    timings: dict = {}
    counters: dict = {"haiku_calls": 0, "haiku_errors": []}
    source = dl.get("sections") or dl["path"]
    built = speaker_map.build_map(source, work, cfg, _face_engine(cfg, work), timings, counters, duration=dl.get("duration"))
    # الحلقة (أو أقسامها) لا تلزم بعد الخريطة: الإسناد يجري على ملف المقطع نفسه
    for f in ([x[2] for x in dl["sections"]] if dl.get("sections") else [dl["path"]]):
        try:
            Path(f).unlink()
        except OSError:
            pass
    return {**speaker_map.to_saved(built), "timings": timings, "haiku_calls": counters["haiku_calls"],
            "downloaded": {"bytes": dl.get("size_bytes"), "sections": [[a, b] for a, b, _ in dl.get("sections") or []]}}


def _real_assign_speaker(saved: dict, clip_file, t: float, length: float, cfg) -> dict | None:
    from . import speaker_map
    work = Path(clip_file).parent / f"assign_{Path(clip_file).stem}"
    work.mkdir(parents=True, exist_ok=True)
    return speaker_map.assign_at(Path(clip_file), work, max(float(t), 0.0), saved, cfg, _face_engine(cfg, work.parent),
                                 length=length)


def _real_match_faces(refs: list, items: list, cfg) -> list[dict]:
    """نداء Haiku واحد لفيديو واحد: صور كل مرجع باسمه ثم صور كل مرشّح برقمه؛ يعيد صفوفًا بـpoint_id (الرقم n يُترجم إليه)."""
    import base64

    def imgs(jpegs):
        return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b).decode("ascii")}}
                for b in jpegs]
    content: list = []
    for r in refs:
        content.append({"type": "text", "text": "مرجع: " + r["name"]})
        content += imgs(r["jpegs"])
    for it in items:
        content.append({"type": "text", "text": "مرشّح رقم %d" % it["n"]})
        content += imgs(it["jpegs"])
    rows = _call_tool(cfg, MATCH_FACES_TOOL, cfg.path("reel.render.face_check.system", ""), content, "results", section="face_check")
    by_n = {it["n"]: it["point_id"] for it in items}
    return [{**r, "point_id": by_n[r["n"]]} for r in rows if r.get("n") in by_n]


def _roster_jpegs(clip, cfg) -> list[bytes]:
    """roster_frames لقطات موزّعة بالتساوي على المقطع المنزَّل، JPEG بعرض chyron.max_width؛ يرفع إن تعذّرت لقطة."""
    import io
    scfg = cfg.path("reel.render.speaker_check") or {}
    dur = probe_duration(clip)
    if not dur:
        raise RuntimeError("مدة المقطع مجهولة")
    n = max(int(scfg.get("roster_frames", 8)), 1)
    width = int(cfg.path("reel.render.chyron.max_width", 1280))
    out = []
    for k in range(n):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * (k + 0.5) / n:.2f}", "-i", str(clip),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, timeout=60).stdout
        if not raw:
            raise RuntimeError("تعذّر استخراج لقطة")
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        out.append(buf.getvalue())
    return out


def _fmt_lines(segs: list, a: float, b: float) -> str:
    """أسطر النص بين ثانيتين مرقّمة بثوانيها «[ث] نص»."""
    return "\n".join(f"[{int(s)}] {text}" for s, text in segs if a <= s <= b)


def _name_key(text: str) -> str:
    from . import youtube_extract
    return " ".join(youtube_extract._normalize_for_anchor(text or "").split())


def _roster_entry(speaker: str, roster: list) -> dict | None:
    key = _name_key(speaker)
    if not key:
        return None
    return next((p for p in roster if key in (_name_key(p.get("name_arabic")), _name_key(p.get("name_original")))), None)


def verify_attribution(row: dict, roster: list, lines: str, cfg) -> tuple[bool, str]:
    """يقبل حكم النص (دالة خالصة) فقط إن كان القائل في القائمة وليس المقدّم، وevidence سطرًا من الأسطر المعطاة حرفًا بعد التطبيع،
    ويحوي كلمة (≥ 3 أحرف) من اسم القائل بالعربية أو الأصلية. غير ذلك «لا حكم». يعيد (مقبول، السبب)."""
    entry = _roster_entry(str(row.get("speaker") or ""), roster)
    if entry is None:
        return False, "القائل ليس في القائمة"
    if entry.get("is_host"):
        return False, "القائل هو المقدّم"
    ev = _name_key(row.get("evidence") or "")
    if not ev or ev not in _name_key(lines):
        return False, "evidence ليس في الأسطر المعطاة"
    if not _speaker_words(row.get("evidence") or "") & (_speaker_words(entry.get("name_arabic") or "")
                                                         | _speaker_words(entry.get("name_original") or "")):
        return False, "evidence بلا كلمة من اسم القائل"
    return True, ""


def _build_roster(vid: str, segs: list, cfg, deps: Deps) -> list[dict]:
    """قائمة ضيوف فيديو واحد: أسطر أول roster_seconds ولقطاتها؛ فشل التنزيل ← القائمة من النص وحده. يرفع إن عطل النداء."""
    scfg, rcfg = cfg.path("reel.render.speaker_check"), cfg.path("reel.render")
    secs = int(scfg.get("roster_seconds", 180))
    jpegs: list = []
    try:
        with tempfile.TemporaryDirectory() as d:
            got = _download_with_retries(deps, {**rcfg, "clip_height": int(scfg.get("roster_height", 240))}, vid, 0, secs,
                                         Path(d) / "roster.mp4")
            if got:
                jpegs = _roster_jpegs(got, cfg)
    except Exception as exc:  # noqa: BLE001 -- اللقطات تحسين: القائمة من النص وحده
        log.warning("تعذّر تنزيل لقطات قائمة الضيوف: %s", reel_clips.scrub_text(str(exc))[:100])
        jpegs = []
    raw = deps.read_roster(_fmt_lines(segs, 0, secs), jpegs, cfg)
    people = [{"name_arabic": " ".join(str(p.get("name_arabic") or "").split()),
               "name_original": " ".join(str(p.get("name_original") or "").split()),
               "role_arabic": " ".join(str(p.get("role_arabic") or "").split()), "is_host": bool(p.get("is_host"))}
              for p in (raw or []) if isinstance(p, dict) and (p.get("name_arabic") or p.get("name_original"))
              # R14: من يدور عنه الخبر ليس ضيفًا: كان يدخل القائمة فيُعتمد اسمه حين يظهر في عنوان خبر على الشاشة
              and p.get("appears") != "discussed"]
    return people


def _roster_failed(meta: dict, notes: list, t: dict, vid: str, reason: str, channel: str, cfg) -> None:
    """يحفظ سبب غياب قائمة ضيوف فيديو (Q16) ويكتب سطرًا واحدًا له؛ نص السبب المعروض من roster_reasons بمفتاحه قبل النقطتين."""
    meta.setdefault("roster_errors", {})[vid] = reason
    shown = (t.get("roster_reasons") or {}).get(reason.split(":")[0], reason)
    notes.append(t["comment_roster_failed"].format(channel=channel, reason=shown + (reason[len("call_error"):] if reason.startswith("call_error") else "")))


def _roster_prior(draft: dict) -> tuple[dict, bool]:
    """(قائمة الضيوف المحفوظة من تركيب سابق، هل طُلبت إعادة البناء)؛ تُؤخذ قبل أن يمسح _render حقول RENDER_KEYS (Q16)."""
    rebuild = bool(draft.get("render_roster_rebuild"))
    return ({} if rebuild else dict(draft.get("render_roster") or {})), rebuild


def _notify_title(draft: dict) -> str:
    """عنوان الريل في إشعار الصندوق: عنوان الشاشة ثم العنوان المختار."""
    return str((draft.get("script") or {}).get("title") or (draft.get("headlines") or [""])[0] or draft.get("id", ""))


def _render_comment_issue(draft: dict):
    """قضية تعليقات الريل: مراجعة الريل إن فُتحت وإلا المرحلة 2 (Q16). النشر الفوري له قاعدته (W4) ولا يمرّ بها."""
    return draft.get("reel_review_issue") or draft.get("review_issue")


def _speaker_check(script: dict, order: list, clips: dict, cfg, deps: Deps, notes: list, meta: dict) -> tuple[dict, dict]:
    """يبني قائمة ضيوف كل فيديو له مقطع في لوحة بنافذة نصية ثم يسند قائل كل مقطع من النص، فيعيد ({الفيديو: القائمة}، {point_id: مدخل القائمة})؛
    وملؤه في meta (roster وattribution). أي عطل في فيديو ← يُتخطى وتبقى المقاطع بسلوك Q11."""
    scfg = cfg.path("reel.render.speaker_check") or {}
    if not scfg.get("enabled") or getattr(deps, "read_roster", None) is None or getattr(deps, "attribute_clips", None) is None:
        return {}, {}
    t = cfg.path("reel.render.texts")
    by_vid: dict = {}
    textless: dict = {}
    for run in _iter_runs(order):
        for i in run:
            c = clips.get(i)
            if c and c.get("transcript") and not c.get("approx"):
                by_vid.setdefault(c.get("video_id"), []).append(i)
            elif c and c.get("video_id"):
                textless.setdefault(c.get("video_id"), i)
    prior = meta.get("prior_roster") or {}
    rebuild = bool(meta.get("rebuild"))
    rosters: dict = {}
    # Q16: فيديو مقاطعه في لوحة كلها بلا نص مجلوب: القائمة المحفوظة تبقى تحكم الشريط (Q15) ولو تعذّر الإسناد من النص،
    # فتعثّر جلب النص في تشغيلة لا يمحو ما عُرف عن الحلقة؛ وبلا قائمة محفوظة يُحفظ السبب ويُرى بدل صمت
    for vid, i in textless.items():
        if vid in by_vid:
            continue
        if prior.get(vid) and not rebuild:
            rosters[vid] = prior[vid]
            meta.setdefault("roster", {})[vid] = prior[vid]
            meta.setdefault("roster_source", {})[vid] = "saved"
        else:
            _roster_failed(meta, notes, t, vid, "no_transcript", script["scenes"][i].get("channel_display") or "", cfg)
    # قائمة محفوظة لفيديو لم يدخل هذا التركيب أصلًا تُنقل كما هي: مسح RENDER_KEYS أول _render كان سيضيّعها
    if not rebuild:
        for vid, roster in prior.items():
            if roster and vid not in by_vid and vid not in textless:
                meta.setdefault("roster", {}).setdefault(vid, roster)
    verdicts: dict = {}
    before = float(scfg.get("before_seconds", 240))
    for vid, idxs in by_vid.items():
        segs = clips[idxs[0]]["transcript"]
        try:
            channel = script["scenes"][idxs[0]].get("channel_display") or ""
            saved = None if rebuild else prior.get(vid)
            if saved:
                roster, source = saved, "saved"      # من الحلقة ومقدّمها لا يتغيّر بين تشغيلتين: لا تنزيل ولا نداء
            elif budget_over(cfg, "speakers", notes):
                _roster_failed(meta, notes, t, vid, "budget", channel, cfg)   # #1922: البناء ينزّل مطلع الحلقة؛ المحفوظ أعلاه يبقى
                continue
            else:
                try:
                    roster, source = _build_roster(vid, segs, cfg, deps), "built"
                except Exception as exc:  # noqa: BLE001 -- يُحفظ سببه ويبقى سلوك Q11
                    reason = reel_clips.scrub_text(str(exc))
                    _roster_failed(meta, notes, t, vid, "call_error: " + " ".join(reason.split())[:120], channel, cfg)
                    raise
                if not roster:
                    _roster_failed(meta, notes, t, vid, "empty", channel, cfg)   # القائمة الفارغة لا تُحفظ فتُعاد المحاولة
                    continue
            rosters[vid] = roster
            meta.setdefault("roster", {})[vid] = roster
            meta.setdefault("roster_source", {})[vid] = source
            names_line = "، ".join(p["name_arabic"] or p["name_original"] for p in roster if not p["is_host"])
            if names_line:
                notes.append(t["comment_roster"].format(channel=channel, names=names_line))
            items = []
            for i in idxs:
                sc, c = script["scenes"][i], clips[i]
                items.append({"point_id": sc.get("point_id", ""), "speaker": sc.get("speaker_text") or sc.get("speaker_name") or "",
                              "quote": sc.get("quote_arabic", ""),
                              "lines": _fmt_lines(segs, max(c.get("quote_start", 0) - before, 0), c.get("quote_end", 0))})
            by_pid = {x["point_id"]: x for x in items}
            for r in deps.attribute_clips(roster, items, cfg) or []:
                item = by_pid.get(str(r.get("point_id")))
                if item is None:
                    continue
                ok, why = verify_attribution(r, roster, item["lines"], cfg)
                meta.setdefault("attribution", []).append({"point_id": item["point_id"], "speaker": r.get("speaker") or "",
                                                           "evidence": r.get("evidence") or "", "accepted": ok,
                                                           "reason": why or str(r.get("reason") or "")[:150]})
                if ok:
                    verdicts[item["point_id"]] = {**_roster_entry(r["speaker"], roster), "evidence": " ".join(str(r["evidence"]).split())}
        except Exception as exc:  # noqa: BLE001 -- الإسناد تحسين لا شرط: يبقى سلوك Q11
            log.warning("تعذّر تحديد القائل من النص للفيديو %s: %s", vid, reel_clips.scrub_text(str(exc))[:120])
    return rosters, verdicts


def _relabel(i: int, script: dict, run: list, clips: dict, speakers: dict, new: dict, how: str, evidence: str, roster: list,
             cfg, notes: list, meta: dict) -> dict | None:
    """تصحيح قائل المقطع i إلى new بثلاثة حرّاس؛ فشل أيّها ← قاموس الحذف (سبب باسم reason_key)، ونجاحها ← None وتعديل المشهد."""
    from . import names, youtube_article
    scene = script["scenes"][i]
    old_text = " ".join(str(scene.get("speaker_text") or "").split())
    old_name = scene.get("speaker_name") or old_text
    new_ar = names.normalize_names(new["name_arabic"] or new["name_original"], cfg)
    fail = {"speaker": old_text or old_name, "new": new_ar, "chyron": new_ar}

    def same(entry_ar: str, entry_orig: str, text: str) -> bool:
        return speaker_matches(entry_ar, entry_orig, text, cfg) is True
    # (ج) المقدّم لا يُنسب إليه كلام ضيف
    if any(p.get("is_host") and same(new["name_arabic"], new["name_original"], p.get("name_arabic") or p.get("name_original") or "")
           for p in roster):
        return {**fail, "reason_key": "drop_relabel_host"}
    if locked := scene.get("speaker_name_locked"):
        if _same_original(locked, new.get("name_original") or ""):
            speakers.setdefault(str(i), {"accepted": False}).pop("mismatch", None)
            return None
        # لا تستبدل قائلًا وثّقه المصدر بمقترح آلي أثناء التركيب.
        return {**fail, "reason_key": "drop_relabel_conflict"}
    # (أ) اسم القائل القديم منطوق في الريل: تصحيح القائل خلف ظهر نص يسمّيه لا يكفي، يُراجَع
    skip = _speaker_words(" ".join(cfg.path("reel.render.chyron.unnamed_words", []) or []))
    # الاسم وحده: «منيف الحربي، كاتب ومحلل سياسي من الرياض» ← ما قبل الفاصلة، وإلا لحجبت مدينةٌ أو صفةٌ في الراوي («الرياض») التصحيحَ
    old_only = re.split(r"[،,(]", old_text, maxsplit=1)[0]
    old_words = _speaker_words(" ".join(youtube_article.speaker_name_tokens(old_only, "", cfg)
                                        + ([scene["speaker_name"]] if scene.get("speaker_name") else []))) - skip
    spoken = " ".join(str(sc.get("text") or "") for sc in script["scenes"]
                      if sc.get("kind") in ("title_card", "narration", "question", "outro"))
    if old_words & _speaker_words(spoken + " " + str(script.get("title") or "")):
        return {**fail, "reason_key": "drop_relabel_named"}
    # (ب) القائل الجديد يجيب عن السؤال نفسه في مقطع آخر
    for j in run:
        if j != i and j in clips:
            other = script["scenes"][j]
            if same(new["name_arabic"], new["name_original"], other.get("speaker_text") or other.get("speaker_name") or ""):
                return {**fail, "reason_key": "drop_relabel_duplicate"}
    role = new.get("role_arabic") or next((p["role_arabic"] for p in roster if p.get("role_arabic")
                                           and same(p.get("name_arabic") or "", p.get("name_original") or "", new["name_arabic"])), "")
    scene.update(speaker_name=new_ar, speaker_role=role, speaker_verified=True, speaker_verified_from=how, speaker_text=new_ar,
                 speaker_name_latin=new["name_original"] if _LATIN_CHARS.search(new["name_original"] or "") else "")
    # المخالفة المحفوظة تُمسح: _apply_chyron يُستدعى ثانية في _clip_layers ولا يجوز أن يعيدها فيحذف المقطع
    speakers.setdefault(str(i), {"accepted": False}).pop("mismatch", None)
    t = cfg.path("reel.render.texts")
    how_text = (t["relabel_how_chyron"] if how == "chyron" else t["relabel_how_face"] if how == "face"
                else t["relabel_how_map"] if how == "map" else t["relabel_how_transcript"].format(evidence=evidence))
    notes.append(t["comment_relabel"].format(channel=scene.get("channel_display") or "", old=old_name, new=new_ar, how=how_text))
    meta.setdefault("relabel", []).append({"point_id": scene.get("point_id", ""), "from": old_name, "to": new_ar, "how": how,
                                           "evidence": evidence if how == "transcript" else ""})
    return None


def _combine_speaker(i: int, script: dict, run: list, clips: dict, mm: dict | None, speakers: dict, roster: list,
                     verdict: dict | None, cfg, notes: list, meta: dict) -> dict | None:
    """الشريط C وحكم النص A وقائل السيناريو S لنافذة نصية (Q12): C يطابق S ← يبقى؛ C يخالف S ← تصحيح إلى C إن كان A فارغًا أو يطابق C وإلا حذف؛
    بلا C: A يطابق S ← تأكيد، A يخالف S ← تصحيح إلى A؛ بلا C ولا A ← كما في Q11 (mm)."""
    scene = script["scenes"][i]
    res = speakers.get(str(i)) or {}
    speaker = scene.get("speaker_text") or ""
    t = cfg.path("reel.render.texts")
    if res.get("accepted"):
        if mm is None:
            return None
        if verdict is not None and same_person(res["name_arabic"], res["name_original"], verdict["name_arabic"], cfg,
                                               {"speaker_original": verdict.get("name_original", "")}) is False:
            return {"reason_key": "drop_relabel_conflict", "speaker": speaker, "new": res["name_arabic"], "chyron": res["name_arabic"]}
        return _relabel(i, script, run, clips, speakers, res, "chyron", "", roster, cfg, notes, meta) or None
    if verdict is None:
        return mm
    match = same_person(verdict["name_arabic"], verdict["name_original"], speaker, cfg, scene)
    if match is True:
        scene.update(speaker_verified_from="transcript")
        line = t["comment_attr_confirmed"].format(name=scene.get("speaker_name") or verdict["name_arabic"],
                                                  channel=scene.get("channel_display") or "")
        if line not in notes:
            notes.append(line)
        return mm
    if match is False:
        return _relabel(i, script, run, clips, speakers, verdict, "transcript", verdict["evidence"], roster, cfg, notes, meta)
    return mm


_INDEPENDENT_PROOF = ("chyron", "transcript", "map", "gemini", "library")   # S4: الخريطة شاهد مستقل كالشريط والنص، وGemini (6/11) كذلك


def _face_check(script: dict, live: dict, rosters: dict, cfg, deps: Deps, speakers: dict, notes: list, meta: dict,
                pending: dict) -> None:
    """مقارنة الوجه (Issue #1689، Q14): لكل فيديو، مقطع مسمّى لم يثبت قائله بشاهد مستقل (شريط/نص) يُقارَن وجهه بوجوه من ثبتت أسماؤهم بشاهد
    مستقل في الفيديو نفسه. الحكم لنموذج (نداء لكل فيديو)، والكود ينفّذ: يطابق قائل السيناريو ← تأكيد؛ مرجع آخر ← تصحيح بحرّاس _relabel؛
    none ولاسمه مرجع ← حذف؛ unsure أو عطل أو لا مراجع ← لا تغيير. النافذة التقديرية خارج المقارنة (لا نعرف من يتكلم فيها)."""
    fcfg = cfg.path("reel.render.face_check") or {}
    if not fcfg.get("enabled") or getattr(deps, "match_faces", None) is None or getattr(deps, "face_frames", None) is None:
        return
    t = cfg.path("reel.render.texts")
    by_vid: dict = {}
    for i in sorted(live):
        c = live[i]
        if c.get("video_id") and not c.get("approx"):
            by_vid.setdefault(c["video_id"], []).append(i)
    for vid, idxs in by_vid.items():
        refs: dict = {}
        cands: list = []
        for i in idxs:
            sc = script["scenes"][i]
            name = " ".join(str(sc.get("speaker_name") or "").split())
            if not name:
                continue
            if sc.get("audio_only"):
                continue    # صورته من الويب لا من الحلقة: لا وجه في المقطع يُقارن
            if sc.get("speaker_verified_from") in _INDEPENDENT_PROOF:
                refs.setdefault(_name_key(name), {"name": name, "name_original": sc.get("speaker_name_latin") or "",
                                                  "role": sc.get("speaker_role") or "", "i": i})
            else:
                cands.append(i)
        if not refs or not cands:
            continue
        try:
            ref_list = [{"name": r["name"], "name_original": r["name_original"], "jpegs": list(deps.face_frames(live[r["i"]]["file"], cfg))}
                        for r in refs.values()]
            items = []
            for i in cands:
                items.append({"n": len(items) + 1, "point_id": script["scenes"][i].get("point_id", ""), "i": i,
                              "speaker": script["scenes"][i].get("speaker_text") or script["scenes"][i].get("speaker_name") or "",
                              "jpegs": list(deps.face_frames(live[i]["file"], cfg))})
            rows = deps.match_faces(ref_list, [{k: v for k, v in x.items() if k != "i"} for x in items], cfg)
        except Exception as exc:  # noqa: BLE001 -- المقارنة تحسين: يبقى سلوك Q11/Q12
            log.warning("تعذّرت مقارنة الوجوه للفيديو %s: %s", vid, reel_clips.scrub_text(str(exc))[:120])
            continue
        if not isinstance(rows, list):
            continue
        by_pid = {x["point_id"]: x for x in items}
        run_of = {i: m for m in _iter_runs(list(enumerate(script["scenes"]))) for i in m}
        for r in rows:
            item = by_pid.get(str(r.get("point_id"))) if isinstance(r, dict) else None
            if item is None:
                continue
            i = item["i"]
            if i not in live:
                continue
            sc = script["scenes"][i]
            same = str(r.get("same_as") or "").strip()
            ref = refs.get(_name_key(same))
            entry = {"point_id": item["point_id"], "same_as": same, "reason": str(r.get("reason") or "")[:150], "applied": False}
            meta.setdefault("face_check", []).append(entry)
            speaker = sc.get("speaker_text") or sc.get("speaker_name") or ""
            own = next((x for x in refs.values()
                        if speaker_matches(x["name"], x["name_original"], speaker, cfg) is True), None)
            channel = sc.get("channel_display") or ""
            if ref is None:
                if same.casefold() == "none" and own is not None:
                    pending[i] = {"reason_key": "drop_face_mismatch", "speaker": speaker, "name": own["name"], "channel": channel,
                                  "chyron": own["name"], "new": own["name"]}
                    live.pop(i)
                    entry["applied"] = True
                continue
            if speaker_matches(ref["name"], ref["name_original"], speaker, cfg) is True:
                sc.update(speaker_verified_from="face")
                line = t["comment_face_confirmed"].format(name=sc.get("speaker_name") or ref["name"], channel=channel)
                if line not in notes:
                    notes.append(line)
                entry["applied"] = True
                continue
            new = {"name_arabic": ref["name"], "name_original": ref["name_original"], "role_arabic": ref["role"]}
            mm = _relabel(i, script, run_of.get(i, [i]), live, speakers, new, "face", "", rosters.get(vid) or [], cfg, notes, meta)
            if mm:
                pending[i] = mm
                live.pop(i)
            entry["applied"] = True


def _map_window(clip: dict, cfg) -> tuple[float, float] | None:
    """(الثانية في ملف المقطع، الطول) للحظة الاقتباس نفسها: وسط الاقتباس بطول assign_window على الأكثر. المصدر بالترتيب: ضبط الكلمات (Q13)
    ثم موضع الاقتباس في النص المجلوب؛ النافذة التقديرية لا تُسند (لا نعرف من يتكلم فيها)."""
    if clip.get("approx") or clip.get("dstart") is None:
        return None
    ex = clip.get("exact") or {}
    if ex.get("source") == "words" and ex.get("t0") is not None:
        a, b = float(ex["t0"]), float(ex.get("t1") or ex["t0"])
    elif clip.get("quote_start") is not None:
        a, b = float(clip["quote_start"]), float(clip.get("quote_end") or clip["quote_start"])
    else:
        return None
    win = float(cfg.path("speaker_map.assign_window") or 6)
    length = min(max(b - a, 1.0), win)
    mid = (a + b) / 2
    return max(mid - length / 2 - float(clip["dstart"]), 0.0), length


def _roster_host(roster: list | None) -> str | None:
    """اسم المقدّم من قائمة ضيوف الحلقة (Q12)، أو None إن لم تُعرِّفه القائمة أو عرّفت أكثر من مقدّم (لا نخمّن بينهما)."""
    hosts = [r.get("name_arabic") or r.get("name_original") for r in roster or [] if r.get("is_host")]
    hosts = [h for h in hosts if h]
    return hosts[0] if len(hosts) == 1 else None


def _map_check(script: dict, clips: dict, cfg, deps: Deps, notes: list, meta: dict, rosters: dict | None = None) -> dict:
    """خريطة متكلمي الحلقة (S4): لكل فيديو له مقطع بنافذة معروفة تُبنى خريطة واحدة (أو تُعاد المحفوظة) ويُسند وجه لحظة الاقتباس إلى
    مجموعته واسمها. يعيد {فهرس المقطع: الإسناد} لما بلغت حصته render_min_share وحده؛ أي عطل ← لا إسناد لذلك الفيديو وتبقى حرّاس Q10–Q16."""
    if (not cfg.path("speaker_map.render_enabled") or getattr(deps, "build_speaker_map", None) is None
            or getattr(deps, "assign_speaker", None) is None):
        return {}
    t = cfg.path("reel.render.texts")
    min_share = float(cfg.path("speaker_map.render_min_share") or 0.75)
    prior = meta.get("prior_map") or {}
    by_vid: dict = {}
    for i in sorted(clips):
        win = _map_window(clips[i], cfg)
        if win is not None and clips[i].get("video_id"):
            by_vid.setdefault(clips[i]["video_id"], []).append((i, win))
    out: dict = {}
    for vid, items in by_vid.items():
        channel = script["scenes"][items[0][0]].get("channel_display") or ""
        saved = prior.get(vid)
        if saved and saved.get("centroids"):
            source = "saved"     # الحلقة ووجوهها لا تتغيّر بين تشغيلتين: لا تنزيل ولا نداء
        elif budget_over(cfg, "speakers", notes):
            meta.setdefault("map_errors", {})[vid] = "budget"   # #1922: بناء الخريطة ينزّل أقسام الحلقة؛ تبقى حرّاس Q10–Q16
            continue
        else:
            try:
                # لحظات الاقتباس بثواني الحلقة: حولها تُنزَّل الأقسام (لا الحلقة كاملة)
                times = [float(clips[i]["dstart"]) + off for i, (off, _l) in items]
                saved, source = deps.build_speaker_map(vid, cfg, meta.get("work") or ".", times=times), "built"
            except Exception as exc:  # noqa: BLE001 -- الخريطة تحسين: يبقى سلوك Q10–Q16
                reason = " ".join(reel_clips.scrub_text(str(exc)).split())[:120]
                meta.setdefault("map_errors", {})[vid] = reason
                notes.append(t["comment_map_failed"].format(channel=channel, reason=reason))
                continue
        if not isinstance(saved, dict) or not saved.get("map"):
            continue
        meta.setdefault("speaker_map", {})[vid] = {**saved, "source": source}
        named = "، ".join(("%s (المقدّم)" % r["name"]) if r.get("is_host") else r["name"]
                          for r in saved["map"] if r.get("name"))
        if named and source == "built":
            notes.append(t["comment_map_built"].format(channel=channel, names=named))
        for i, (off, length) in items:
            try:
                a = deps.assign_speaker(saved, clips[i]["file"], off, length, cfg)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر إسناد وجه المقطع %s: %s", i, reel_clips.scrub_text(str(exc))[:120])
                continue
            if not isinstance(a, dict) or a.get("cluster") is None:
                continue
            row = next((r for r in saved["map"] if int(r["id"]) == int(a["cluster"])), {})
            entry = {"point_id": script["scenes"][i].get("point_id", ""), "cluster": a["cluster"], "name": row.get("name"),
                     "is_host": bool(row.get("is_host")), "share": a.get("share"), "applied": False}
            meta.setdefault("map_assign", []).append(entry)
            host_name = next((r.get("name") for r in saved["map"] if r.get("is_host")), None)
            if not host_name and entry["is_host"] and cfg.path("speaker_map.host_from_roster", True):
                # الخريطة ميّزت وجه المقدّم ولم تقرأ اسمه، والقائمة من أول الحلقة تسمّيه: الاسم معروف فيحسم كما لو قُرئ. حادثة
                # ريل هرمز 1/11: صوت ضيف (رضا طالبي) فوق صورة المقدّم مهدوي آزاد لأن S9 أوقف الحذف لغياب اسم مقروء
                host_name = _roster_host((rosters or {}).get(vid))
                if host_name:
                    entry["name"] = host_name
                    entry["host_from"] = "roster"
            # S9: مقدّم بلا اسم مقروء لا يحسم حذفًا — الحذف لأن «المتكلم هو المقدّم» حكمٌ بالغياب، وبلا اسم لا نعرف حتى أننا ميّزناه
            if float(a.get("share") or 0) >= min_share and (entry["name"] or (entry["is_host"] and host_name)):
                out[i] = {**entry, "host_name": host_name}
        _drop_inconsistent(out, items, vid, script, cfg, notes, meta, channel)
    return out


def _drop_inconsistent(out: dict, items: list, vid: str, script: dict, cfg, notes: list, meta: dict, channel: str) -> None:
    """S9: مجموعة وجه واحدة أُسند إليها أكثر من speaker_map.render_max_mismatch قائلًا مختلفًا لا يطابق اسمها خريطةٌ أخطأت في هذا الفيديو
    (حادثة 9247ad6487c3: ستة اقتباسات لستة ضيوف في حلقتي الجزيرة أُسندت كلها إلى «المقدّم» فحُذفت كلها وفشل الريل). لا تحسم الخريطة شيئًا في
    هذا الفيديو وتبقى حرّاس Q10–Q16. قائل واحد مخالف يبقى مقبولًا: هو بالضبط خطأ الاستخراج الذي وُجدت الخريطة لتصحيحه (البخيتي/الحربي)."""
    limit = int(cfg.path("speaker_map.render_max_mismatch", 1))
    by_cluster: dict = {}
    for i, _ in items:
        v = out.get(i)
        if v is None:
            continue
        scene = script["scenes"][i]
        spoken = scene.get("speaker_text") or scene.get("speaker_name") or ""
        if not spoken or (v.get("name") and speaker_matches(v["name"], "", spoken, cfg) is True):
            continue
        group = by_cluster.setdefault(v["cluster"], [])
        if not any(speaker_matches(other, "", spoken, cfg) is True or other == spoken for other in group):
            group.append(spoken)
    if not any(len(g) > limit for g in by_cluster.values()):
        return
    for i, _ in items:
        out.pop(i, None)
    meta.setdefault("map_errors", {})[vid] = "inconsistent"
    notes.append(cfg.path("reel.render.texts.comment_map_inconsistent").format(
        channel=channel, n=max(len(g) for g in by_cluster.values())))


def _apply_map(i: int, script: dict, run: list, live: dict, speakers: dict, verdict: dict, roster: list, cfg, notes: list,
               meta: dict) -> tuple[bool, dict | None]:
    """حكم الخريطة لمقطع (S4): (حُسم؟، قاموس الحذف أو None). الاسم يطابق قائل السيناريو ← تأكيد؛ ضيف مسمّى آخر ← تصحيح بحرّاس _relabel؛
    وجه المقدّم والقائل ليس المقدّم ← حذف (كلام المقدّم لا يُنسب إلى ضيف). مجموعة بلا اسم وليست المقدّم لا تحسم شيئًا."""
    scene = script["scenes"][i]
    t = cfg.path("reel.render.texts")
    speaker = scene.get("speaker_text") or scene.get("speaker_name") or ""
    channel = scene.get("channel_display") or ""
    name = verdict.get("name")
    entry = next((e for e in reversed(meta.get("map_assign") or []) if e["point_id"] == scene.get("point_id", "")), {})
    # الشريط لا يُقرأ بعد حكم الخريطة: _apply_chyron يُستدعى ثانية في _clip_layers، وقراءة لقطات المقطع الثلاث كانت ستعيد خلافًا حسمته الحلقة كلها
    speakers[str(i)] = {"accepted": False, "source": "map"}
    if verdict.get("is_host"):
        if name and speaker_matches(name, "", speaker, cfg) is True:
            scene.update(speaker_verified_from="map")
            entry["applied"] = True
            notes.append(t["comment_map_confirmed"].format(name=scene.get("speaker_name") or name, channel=channel))
            return True, None
        entry["applied"] = True
        return True, {"reason_key": "drop_map_host", "speaker": speaker, "new": name or "", "chyron": name or "", "name": name or "",
                      "channel": channel}
    if speaker_matches(name, "", speaker, cfg) is True:
        scene.update(speaker_verified_from="map")
        entry["applied"] = True
        line = t["comment_map_confirmed"].format(name=scene.get("speaker_name") or name, channel=channel)
        if line not in notes:
            notes.append(line)
        return True, None
    host = verdict.get("host_name")
    roster = list(roster or []) + ([{"name_arabic": host, "name_original": "", "role_arabic": "", "is_host": True}] if host else [])
    entry["applied"] = True
    mm = _relabel(i, script, run, live, speakers, {"name_arabic": name, "name_original": "", "role_arabic": ""}, "map", "",
                  roster, cfg, notes, meta)
    return True, mm


def _gemini_window(scene: dict, clip: dict) -> tuple[float, float] | None:
    """نافذة المقطع بثواني الحلقة كما تُعرض: ضبط الكلمات (Q13) ثم موضع الاقتباس في النص ثم حدّا المشهد (التقديرية أيضًا: نسأل عمّن
    يتكلم فيما نعرضه فعلًا، فيُكشف ما وقع على كلام غير صاحبه)."""
    ex = clip.get("exact") or {}
    if ex.get("source") == "words" and ex.get("t0") is not None:
        a, b = float(ex["t0"]), float(ex.get("t1") or ex["t0"])
    elif clip.get("quote_start") is not None:
        a, b = float(clip["quote_start"]), float(clip.get("quote_end") or clip["quote_start"])
    elif scene.get("start") is not None:
        a, b = float(scene["start"]), float(scene.get("end") or scene["start"])
    else:
        return None
    return (a, b) if b > a else (a, a + 1.0)


def _gemini_check(script: dict, order: list, clips: dict, cfg, deps: Deps, notes: list, meta: dict) -> dict:
    """قائل كل مقطع من Gemini (6/11): نداء واحد لكل فيديو بنوافذ مقاطعه. يعيد {فهرس المقطع: الحكم} لما حكم فيه وحده؛ عطل فيديو ← لا حكم
    لمقاطعه وسطر في التعليق، وتبقى حرّاس سلسلتنا لها."""
    gcfg = cfg.path("reel.render.gemini_speaker") or {}
    if not gcfg.get("enabled") or getattr(deps, "gemini_speakers", None) is None:
        return {}
    t = cfg.path("reel.render.texts")
    by_video: dict[str, list] = {}
    for i, sc in order:
        if sc.get("kind") != "clip" or i not in clips or not clips[i].get("video_id"):
            continue
        win = _gemini_window(sc, clips[i])
        if win:
            by_video.setdefault(clips[i]["video_id"], []).append({"id": sc.get("point_id") or str(i), "i": i,
                                                                  "start": win[0], "end": win[1]})
    out: dict = {}
    rows = meta.setdefault("gemini_speakers", [])
    for vid, wins in by_video.items():
        inside, _later = gemini_speakers_mod.usable_windows(wins, cfg)
        channel = script["scenes"][wins[0]["i"]].get("channel_display") or ""
        if not inside:
            continue
        try:
            res = deps.gemini_speakers(vid, [{k: w[k] for k in ("id", "start", "end")} for w in inside], cfg) or {}
        except Exception as exc:  # noqa: BLE001 — فيديو واحد لا يُسقط التركيب
            reason = re.sub(r"(?<=://)[^/@\s]*@", "", reel_clips.scrub_text(f"{type(exc).__name__}: {exc}"))[:150]
            meta.setdefault("gemini_errors", {})[vid] = reason
            from . import gemini as _gemini
            if not _gemini.exhausted():   # نفاد الرصيد يُكتب سطرًا واحدًا للريل كله (_comment_text) لا سطرًا لكل فيديو
                notes.append(t["comment_gemini_failed"].format(channel=channel, reason=reason))
            continue
        meta["gemini_cost"] = round(float(meta.get("gemini_cost") or 0) + float(res.get("cost") or 0), 4)
        got = res.get("verdicts") or {}
        for w in inside:
            v = got.get(w["id"])
            rows.append({"point_id": w["id"], "video_id": vid, "start": round(w["start"], 1), "end": round(w["end"], 1),
                         **({k: v[k] for k in ("name", "source", "is_host")} if v else {"name": ""}), "applied": False,
                         **({"off_screen": True} if v and v.get("off_screen") else {})})
            if v:
                out[w["i"]] = v
    return out


def off_screen_contradicted(verdict: dict, extract_on_screen: str, cfg) -> str:
    """سبب ردّ حكم «المتكلم لا يُرى» من Gemini في التركيب، أو "" إن بقي الحكم (دالة خالصة). ريل 0ed7a636ee62 (القضية 2020): حُذف مقطع
    مجدي الحلبي ووجهه ظاهر وهو يتكلم، لأن نداء التركيب (دقة منخفضة، الحلقة من أولها) قال none، ونداء الاستخراج على الفيديو نفسه قال
    partly وقرأ اسمه من الشريط تحت وجهه. شاهدان يخالفانه: (1) حكم الاستخراج most/partly للمقطع نفسه؛ (2) Gemini نفسه يقول في الرد إنه قرأ
    اسم المتكلم من شريط تحت وجهه وهو يتكلم (name_source chyron)."""
    g = cfg.path("reel.render.gemini_speaker", {}) or {}
    if not g.get("off_screen_needs_agreement", False):
        return ""
    if extract_on_screen in (g.get("off_screen_overrule_on") or ["most", "partly"]):
        return "extract"
    if verdict.get("name_source") == "chyron":
        return "chyron"
    return ""


def _apply_gemini(i: int, script: dict, run: list, live: dict, speakers: dict, verdict: dict, cfg, notes: list,
                  meta: dict) -> tuple[bool, dict | None]:
    """حكم Gemini لمقطع: (حُسم؟، قاموس الحذف أو None). يطابق قائل السيناريو ← تأكيد؛ يخالف قائلًا مسمّى ← حذف (نسبة الكلام إلى غير صاحبه
    أسوأ من نقص إجابة، كما في R6)؛ مقطع بلا اسم وGemini يسمّي ضيفًا ← يُكتب الاسم (ما لم يجب الضيف نفسه عن السؤال في مقطع آخر)؛ المقدّم
    في مقطع بلا اسم ← يبقى باسم القناة. ما حُسم لا يُقرأ شريطه ولا تحكم فيه الخريطة."""
    scene = script["scenes"][i]
    t = cfg.path("reel.render.texts")
    channel = scene.get("channel_display") or ""
    name = verdict["name"]
    row = next((r for r in reversed(meta.get("gemini_speakers") or []) if r["point_id"] == (scene.get("point_id") or str(i))), {})
    if verdict.get("off_screen"):
        # ريل 8f6a0649b60c: قصّ الوجه المتكلم يختار وجهًا في الصورة، والمتكلم ليس فيها، فظهر بوتين تحت اسم شي جين بينغ
        gsc = cfg.path("reel.render.gemini_speaker", {}) or {}
        if not gsc.get("drop_off_screen", True):
            return False, None
        row["evidence"] = verdict.get("evidence", "")[:200]
        seen = off_screen_contradicted(verdict, meta.get("_clip_on_screen", {}).get(i, ""), cfg)
        if seen:
            # ريل 0ed7a636ee62: حذف مقطع مجدي الحلبي ووجهه ظاهر يتكلم؛ حكم «none» وحده بدقة منخفضة لا يكفي للحذف إن خالفه شاهد آخر
            row.update(applied=False, off_screen=True, off_screen_overruled=seen)
            notes.append(t["comment_off_screen_overruled"].format(
                speaker=scene.get("speaker_text") or scene.get("speaker_name") or "", channel=channel,
                why=t["off_screen_witness"].get(seen, seen)))
            return False, None
        row.update(applied=True, off_screen=True)
        speakers[str(i)] = {"accepted": False, "source": "gemini"}
        if gsc.get("off_screen_photo") and scene.get("speaker_name"):
            # قضية 2013: الصوت صوت المتكلم المسمّى والكاميرا على غيره ← صورته في إطاره (_audio_only_photos) بدل الحذف
            scene["audio_only"] = True
            return True, None
        return True, {"reason_key": "drop_off_screen", "speaker": scene.get("speaker_text") or scene.get("speaker_name") or "",
                      "channel": channel, "new": "", "chyron": "", "name": name}
    named = bool(scene.get("speaker_verified") and scene.get("speaker_name"))
    speaker = scene.get("speaker_text") or scene.get("speaker_name") or ""
    # _apply_chyron يُستدعى ثانية في _clip_layers: لا قراءة للشريط بعد حكم Gemini (كما بعد الخريطة)
    speakers[str(i)] = {"accepted": False, "source": "gemini"}
    if named:
        if same_person(name, verdict.get("name_original", ""), speaker, cfg, scene) is True:
            scene.update(speaker_verified_from="gemini")
            row["applied"] = True
            line = t["comment_gemini_confirmed"].format(name=scene.get("speaker_name") or name, channel=channel)
            if line not in notes:
                notes.append(line)
            return True, None
        row["applied"] = True
        return True, {"reason_key": "drop_gemini_mismatch", "speaker": speaker, "new": name, "chyron": name, "name": name,
                      "channel": channel}
    if verdict.get("is_host"):
        row["applied"] = True
        return True, None
    from . import names
    new_ar = names.normalize_names(name, cfg)
    for j in run:
        if j != i and j in live:
            other = script["scenes"][j]
            if speaker_matches(new_ar, verdict.get("name_original", ""), other.get("speaker_text") or other.get("speaker_name") or "",
                               cfg) is True:
                row["applied"] = True
                return True, {"reason_key": "drop_relabel_duplicate", "speaker": speaker, "new": new_ar, "chyron": new_ar,
                              "channel": channel}
    latin = verdict.get("name_original", "")
    scene.update(speaker_name=new_ar, speaker_role=verdict.get("role") or scene.get("speaker_role") or "", speaker_verified=True,
                 speaker_verified_from="gemini", speaker_text=new_ar, speaker_name_latin=latin if _LATIN_CHARS.search(latin) else "")
    row["applied"] = True
    notes.append(t["comment_gemini_named"].format(channel=channel, name=new_ar))
    return True, None


def library_trusted(scene: dict, clip: dict, cfg) -> str:
    """شاهد المكتبة لمقطع يُعفى من إعادة الحكم على قائله في التركيب، أو "" (خالصة؛ قالب المكتبة الموثَّقة 7/12). القاعدة: كل ما قد يُسقط
    مقطعًا يُحسم قبل أن يختار صاحب المشروع لا بعد أن يوافق. المقطع حُسم قائله في المكتبة بشاهد (speaker_proof: شريط، تعريف المقدّم،
    ظهوره الأصلي، أو طرف في ظهوره) وطابق صوته كلامه هناك (كلمات meta_verify المحفوظة)، وضُبط هنا بتلك الكلمات نفسها (exact.saved)
    فالنافذة على كلامه هو لا تقدير. حكم ثانٍ في التركيب (Gemini بدقة منخفضة، شريط لقطة، خريطة) كان يخالف الأول بين تشغيلتين
    فيُسقط ما اعتُمد (كليتش/كليج، 2020، 1991). المقطع غير المسمّى في السيناريو، أو المضبوط بغير الكلمات المحفوظة، يمرّ بالحرّاس كما كان."""
    lt = cfg.path("reel.render.library_trust", {}) or {}
    if not lt.get("enabled", False):
        return ""
    proof = str(clip.get("speaker_proof") or "")
    if not proof or proof not in (lt.get("proofs") or [proof]):
        return ""
    if not (scene.get("speaker_verified") and scene.get("speaker_name")) or clip.get("approx"):
        return ""
    if not (clip.get("exact") or {}).get("saved"):
        return ""
    return proof


def _prune_mismatched(script: dict, clips: dict, cfg, deps: Deps, speakers: dict, notes: list,
                      dropped: list, meta: dict | None = None) -> tuple[dict, set[int]]:
    """حارس القائل (Issue #1621، R6): في سيناريو v2 يُقرأ شريط كل مقطع في لوحة قبل بنائها؛ مقطع يُظهر شريطه اسمًا غير قائل الاقتباس يُحذف
    (نسبة الكلام إلى غير قائله أسوأ من نقص إجابة)، فتُبنى اللوحة بمن بقي. سؤال سقطت كل إجاباته بهذا الحارس يسقط مشهد بطاقته أيضًا كي لا
    يبقى سؤال بلا جواب. يعيد (نسخة clips بعد الحذف، فهارس مشاهد البطاقات المحذوفة). v1 بلا تغيير."""
    if not reel_script.is_v2(script):
        return clips, set()
    clips = dict(clips)
    t = cfg.path("reel.render.texts")
    order = list(enumerate(script["scenes"]))
    dead_q: dict = {}
    min_answers = int(cfg.path("reel.render.min_answers", 2))
    meta = meta if meta is not None else {}
    # المكتبة الموثَّقة (7/12): ما حُسم قائله وصوته قبل الاختيار لا يُعاد الحكم عليه هنا — لا نداء Gemini ولا قائمة ولا خريطة ولا شريط
    # ولا مقارنة وجه تُسقطه؛ ويبقى مرجعًا موثَّقًا لمقارنة وجوه غيره (_INDEPENDENT_PROOF)
    trusted = {i: p for i, c in clips.items() for p in [library_trusted(script["scenes"][i], c or {}, cfg)] if p}
    for i, p in trusted.items():
        script["scenes"][i]["speaker_verified_from"] = "library"
        speakers[str(i)] = {"accepted": False, "source": "library"}
    if trusted:
        meta["library_trusted"] = {script["scenes"][i].get("point_id") or str(i): p for i, p in trusted.items()}
        notes.append(t["comment_library_trusted"].format(n=len(trusted)))
    judged = {i: c for i, c in clips.items() if i not in trusted}
    # Gemini أولًا (6/11): ما حكم فيه لا تُبنى له قائمة ولا خريطة (تنزيلهما عبر البروكسي) ولا يُقرأ شريطه
    gem = _gemini_check(script, order, judged, cfg, deps, notes, meta)
    # حكم الاستخراج لكل مقطع شاهدٌ على حكم «لا يُرى» في التركيب (off_screen_contradicted)
    meta["_clip_on_screen"] = {k: (c or {}).get("on_screen", "") for k, c in clips.items()}
    rest = {i: c for i, c in judged.items() if i not in gem}
    # القائمة قبل الخريطة: مقدّم الحلقة كما يعرّفه أولها يسمّي مجموعة المقدّم في الخريطة (ريل هرمز 1/11)
    restore = reserve_downloads(cfg, "speakers")
    try:
        rosters, verdicts = _speaker_check(script, order, rest, cfg, deps, notes, meta)
        maps = _map_check(script, rest, cfg, deps, notes, meta, rosters)
    finally:
        restore()
    # المرحلة 1: حكم الشريط والنص لكل مقطع (live ينقص تدريجيًا كما كان clips ينقص، فحارس التكرار في _relabel يرى الباقي فقط)؛
    # الحذف نفسه يُسجَّل في المرحلة 2 بعد مقارنة الوجه (Q14) التي تحتاج مقاطع من أسئلة مختلفة معًا
    live = dict(clips)
    pending: dict = {}
    for members in _iter_runs(order):
        for i in members:
            if i not in live or i in trusted:
                continue
            roster = rosters.get(live[i].get("video_id"))
            if i in gem:
                decided, mm = _apply_gemini(i, script, members, live, speakers, gem[i], cfg, notes, meta)
                if decided:
                    if mm:
                        pending[i] = mm
                        live.pop(i)
                    continue
            if i in maps:
                # S4: الخريطة تجمع شريط الحلقة كلها بالأغلبية فتحسم قبل حرّاس المقطع الواحد (Q10–Q16) التي أخطأت حيث أصابت
                decided, mm = _apply_map(i, script, members, live, speakers, maps[i], roster, cfg, notes, meta)
                if decided:
                    if mm:
                        pending[i] = mm
                        live.pop(i)
                    continue
            mm = _apply_chyron(script["scenes"][i], live[i], cfg, deps, speakers, notes, i, roster)
            if roster and live[i].get("transcript") and not live[i].get("approx"):
                mm = _combine_speaker(i, script, members, live, mm, speakers, roster,
                                      verdicts.get(script["scenes"][i].get("point_id", "")), cfg, notes, meta)
            if mm:
                pending[i] = mm
                live.pop(i)
    _screen_check(script, live, cfg, deps, notes, meta)
    _audio_only_photos(script, live, cfg, deps, notes, pending)
    _face_check(script, live, rosters, cfg, deps, speakers, notes, meta, pending)
    for members in _iter_runs(order):
        gone = []
        for i in members:
            if i in pending:
                # سبب الحذف يُكتب في سطر «✂️ حُذف…» وحده (Q10): إضافته إلى notes كانت تكرره سطرًا مستقلًا بلا رمز
                line = t[pending[i].get("reason_key", "drop_speaker_mismatch")].format(**pending[i])
                _drop(dropped, script["scenes"][i], line)
                clips.pop(i)
                gone.append(i)
        # ريل 68c94cc15e39 (20/11): سؤال سقطت إجابتاه قبل هذا الحارس (تعذّر التنزيل) بقيت بطاقته بلا إجابة، لأن الحساب كان
        # لما حذفه الحارس وحده. سبب السقوط لا يهم: سؤال بلا إجابة باقية تسقط بطاقته أيًّا كان ما أسقطها
        if cfg.path("reel.render.drop_orphan_questions", True):
            gone = [i for i in members if i not in clips]
        left = [i for i in members if i in clips]
        if gone and not left:
            dead_q[script["scenes"][members[0]].get("q")] = "empty"
        elif left and len(left) < min_answers <= len(members):
            # Q4 (Issue #1654): المطلوب منظوران؛ سؤال فقد إجابة بحارس القائل وبقيت له واحدة يُحذف كله بدل أن يُعرض بمنظور واحد
            for i in left:
                _drop(dropped, script["scenes"][i], t["drop_question_min"].format(text=_question_text(script, members[0])))
                clips.pop(i)
            dead_q[script["scenes"][members[0]].get("q")] = "min"
    dead = set()
    for i, sc in order:
        if sc.get("kind") == "narration" and sc.get("role") in ("question", "bridge") and sc.get("q") in dead_q:
            dead.add(i)
            key = "drop_question_empty" if dead_q[sc.get("q")] == "empty" else "drop_question_min"
            notes.append(t[key].format(text=sc.get("text", "")))
    # ريل 1890: سقط السؤالان وبقي مقطعا السياق فخرج ريل «ناجح» بلا تحليل. ما يُعدّ إجابات الأسئلة وحدها (مقطع السياق role=context
    # ليس تحليلًا)، فريل فقد كل إجاباته يفشل ويعود اختياره إليك (reopen_after_render) بدل أن يُعرض أجوف
    if dead_q and not any(i in clips for i, sc in order if sc.get("kind") == "clip" and sc.get("role") != "context"):
        raise RuntimeError(t["fail_min_answers"])
    return clips, dead


def _transition_kind(cfg, kind: str) -> str:
    """نوع الانتقال إلى مشهد من هذا النوع: fade (transition.outro_type) للختام بصيغتيه outro وclosing، وغيره transition.type.
    مع الخلفية المتصلة كل الانتقالات continuous_bg.transition: المشهدان يأخذان الخلفية عند زمن الريل نفسه فتطابق بكسلًا في التلاشي،
    أما الانزلاق فيحرّك الإطار كله فتبدو الخلفية قافزة (لقطة صاحب المشروع 20/11)."""
    if continuous_bg(cfg):
        return str(cfg.path("reel.render.continuous_bg.transition") or "fade")
    tcfg = cfg.path("reel.render.transition")
    return tcfg.get("outro_type", "fade") if kind in ("outro", "closing") else tcfg.get("type", "slideleft")


_TASHKEEL = re.compile("[ً-ٰٟـ]")


def _plain(text: str) -> str:
    """نص الجملة للمقارنة بالخطة: بلا تشكيل ولا تطويل وبمسافات موحَّدة."""
    return " ".join(_TASHKEEL.sub("", str(text or "")).split())


def _prepare_maps(script: dict, nar_idx: list[int], speech_cache: dict, plan: list, cfg, deps: Deps, tmp: Path, lead: float,
                  notes: list, results: list) -> dict[int, list[dict]]:
    """خرائط السياق (المرحلة 4): لكل جملة راوٍ اقترحت لها الخطة خريطة، يتحقق reel_map.resolve أن كل اسم فيها مذكور في الجملة
    كما ستُقرأ (بعد تعديل المراجع) وموجود في المعجم، ثم تُرسم بمدة الجملة الفعلية وتُرمَّز مقطعًا صامتًا يُركَّب فوق الخلفية.
    بطاقة السؤال لا خريطة لها (لها تصميمها). عطل جملة لا يُسقط غيرها ولا التركيب: تبقى بلقطتها أو صورتها.
    يعيد {فهرس المشهد: [{a, b, clip, cexpr, over_shade}]} ويملأ results (render_maps) بجملة لكل خريطة رُسمت أو رُفضت."""
    if not cfg.path("reel.maps.enabled", False) or not plan:
        return {}
    if budget_over(cfg, "maps", notes):
        return {}   # #1922: رسم الخرائط وترميزها يطول؛ الجمل تبقى بخلفيتها
    t = cfg.path("reel.render.texts")
    rcfg = cfg.path("reel.render")
    by_scene: dict[int, dict[int, dict]] = {}
    for e in plan:
        try:
            by_scene.setdefault(int(e["scene"]), {})[int(e["sentence"])] = e
        except (TypeError, ValueError, KeyError):
            continue
    out: dict[int, list[dict]] = {}
    # القضية 2116: جملتا السياق الأوليان رسمتا خريطة إسرائيل نفسها فلا يتغير شيء على الشاشة؛ خريطة مطابقة للخريطة التي قبلها
    # مباشرة (الجملة السابقة في المشهد نفسه أو آخر جملة في مشهد الراوي الملاصق) لا تُرسم، فتأخذ الجملة خلفيتها (maps.skip_repeat)
    skip_repeat = bool(cfg.path("reel.maps.skip_repeat", False))
    prev_map, prev_scene = "", None   # ملخص خريطة الجملة السابقة مباشرة إن رُسمت ("" إن لم تُرسم)، ومشهدها
    for i in nar_idx:
        scene = script["scenes"][i]
        # جملة بلا خريطة في الخطة تُفحص أماكنها في الكود (reel_map.spec_for) في أدوار auto_detect.roles
        # والحكم بأن الاسم ليس مكانًا (verify_auto) يُسجَّل ولو لم يبقَ في المشهد خريطة، فيُعرف لماذا غابت
        if scene.get("role") == "question" or not any(reel_map.spec_for(e, e.get("text", ""), scene.get("role"), cfg)
                                                     or reel_map.not_places(e, e.get("text", ""), scene.get("role"), cfg)
                                                     for e in by_scene.get(i, {}).values()):
            prev_map = ""
            continue
        parts = speech_cache[i][1]
        texts = tts.split_sentences(scene.get("text", ""))
        if len(parts) != len(texts):
            prev_map = ""
            continue
        cursor = 0.0
        if prev_scene is not None and prev_scene != i - 1:
            prev_map = ""   # مشهد آخر (مقطع) بينهما: الخريطة نفسها بعده ليست تكرارًا متصلًا
        prev_scene = i
        for k, (_, dur) in enumerate(parts):
            before, prev_map = prev_map, ""
            a = 0.0 if k == 0 else lead + cursor
            cursor += dur
            b = lead + cursor
            e = by_scene.get(i, {}).get(k)
            spec = reel_map.spec_for(e, texts[k], scene.get("role"), cfg) if e else None
            nope = reel_map.not_places(e, texts[k], scene.get("role"), cfg) if e else []
            if not e or _plain(e.get("text")) != _plain(texts[k]):
                continue
            if nope:
                notes.append(t["comment_map_not_place"].format(names="، ".join(nope)))
            if not spec:
                if nope:
                    results.append({"scene": i, "sentence": k, "auto": True, "not_place": nope})
                continue
            rec: dict = {"scene": i, "sentence": k}
            if nope:
                rec["not_place"] = nope
            if not e.get("map"):
                rec["auto"] = True
            resolved, why = reel_map.resolve(spec, texts[k], cfg)
            if resolved is None:
                rec["rejected"] = why
                results.append(rec)
                continue
            key = reel_map.summary(resolved, cfg)
            if skip_repeat and before and before == key:
                rec["repeat"] = key
                results.append(rec)
                prev_map = key   # ثلاث جمل بالخريطة نفسها: الأولى وحدها
                continue
            try:
                frames = reel_map.render(resolved, b - a, cfg, tmp, f"{i}_{k}", sentence=texts[k])
                lst = tmp / f"map_{i}_{k}_frames.txt"
                lst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in frames) + f"file '{frames[-1][0]}'\n",
                               encoding="utf-8")
                clip = tmp / f"map_{i}_{k}.mp4"
                deps.run(_base("-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"fps={rcfg['fps']},format=yuv420p",
                               "-t", _fmt(b - a), "-an", "-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")),
                               "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", str(clip)))
            except Exception as exc:  # noqa: BLE001 -- خريطة تحسين: الجملة تبقى بلقطتها أو صورتها
                log.warning("تعذّر رسم خريطة الجملة %s.%s: %s", i, k, str(exc)[:150])
                rec["error"] = str(exc)[:150]
                results.append(rec)
                continue
            rec["map"] = key
            prev_map = key
            if resolved.get("skipped"):
                rec["skipped"] = resolved["skipped"]
            results.append(rec)
            out.setdefault(i, []).append({"a": a, "b": b, "clip": clip, "cexpr": "null", "over_shade": True, "sentence": k})
    drawn = [r for r in results if r.get("map")]
    if drawn:
        notes.append(t["comment_maps"].format(n=len(drawn), places="، ".join(r["map"] for r in drawn)))
    for r in results:
        if r.get("rejected") or r.get("error"):
            notes.append(t["comment_map_skipped"].format(
                scene=r["scene"], sentence=r["sentence"] + 1,
                reason=reel_map.reason_text(r.get("rejected") or "error", cfg)))
    return out


def _figure_portrait(img, deps: Deps, cfg) -> tuple[dict | None, str]:
    """صورة الشخص بمقاس الشاشة حول وجهه البارز: ({image, fx, fy}، "") أو (None، السبب no_face|small)."""
    from PIL import Image as _Image
    r = cfg.path("reel.render")
    W, H = int(r["width"]), int(r["height"])
    face = reel_figures.pick_face(deps.figure_faces(img) or [], img.size, cfg)
    if face is None:
        return None, "no_face"
    box = reel_figures.portrait_box(img.size, face, cfg)
    if box is None:
        return None, "small"
    sc = H / (box[3] - box[1])
    return {"image": bottom_fade(img.crop(box).resize((W, H), _Image.LANCZOS), cfg),
            "fx": (face[0] + face[2] / 2 - box[0]) * sc, "fy": (face[1] + face[3] / 2 - box[1]) * sc}, ""


def bottom_fade(img, cfg):
    """صورة الشخص بأسفلها مغطّى بلون العلامة تدريجيًا (ريل a69df7faf228، 9/12، اقتراح صاحب المشروع): لقطة نتنياهو من تي في بي إس ظهرت
    خلف جملة الراوي وفي أسفلها حروف صينية من شريط القناة. القصّ عند رسوم القناة (lower_graphics) يخطئ بسطر أحيانًا، والصورة من الويب
    قد تحمل عنوانًا مطبوعًا، فأسفل كل صورة شخص يذوب في الكحلي: شفاف حتى start من الارتفاع ثم يتدرج حتى يصير معتمًا عند solid، وما
    تحته معتم. الوجه (figures.face_y) ونص الراوي فوق start. figures.bottom_fade.enabled: false ← الصورة كما هي."""
    fc = (cfg.path("reel.figures.bottom_fade") or {})
    if not fc.get("enabled", False):
        return img
    from PIL import Image as _Image
    w, h = img.size
    a, b = float(fc.get("start", 0.6)), float(fc.get("solid", 0.8))
    y0, y1 = int(h * a), max(int(h * b), int(h * a) + 1)
    mask = _Image.new("L", (1, h), 0)
    for y in range(y0, h):
        t = min(max((y - y0) / (y1 - y0), 0.0), 1.0)
        mask.putpixel((0, y), int(round(255 * t * t * (3 - 2 * t))))
    color = _Image.new("RGB", (w, h), imaging.hex_rgb(cfg.path("brand.primary_color")))
    return _Image.composite(color, img.convert("RGB"), mask.resize((w, h)))


def _crop_lower_graphics(img, clip: dict, cfg, deps: Deps, channel: str = ""):
    """لقطة من مقطع قناة بلا رسومها السفلية: lower_graphics (المحفوظ لكل فيديو أو نداء واحد) يعطي بداية الرسوم نسبةً من الارتفاع.
    عطل أو لا رسوم ← اللقطة كما هي. لا ترفع."""
    try:
        top = float(lower_graphics(clip["file"], cfg, deps, key=clip.get("video_id") or None, channel=channel).get("top", 1))
    except Exception as exc:  # noqa: BLE001 -- القصّ تحسين؛ تدرّج الأسفل (bottom_fade) يبقى شبكة الأمان
        log.warning("تعذّر قصّ رسوم القناة من لقطة الشخص: %s", str(exc)[:100])
        return img
    w, h = img.size
    if top >= 1 or top <= 0.3:
        return img
    return img.crop((0, 0, w, int(h * top)))


def _find_figure(person: dict, clips: dict, script: dict, cfg, deps: Deps, tmp: Path, tag: str,
                 sources: list | None = None, *, contain: bool = False) -> dict:
    """صورة الشخص بالترتيب: لقطة من مقطعه في الريل (الحدث نفسه) ← روابط الويب (Brave ثم ويكيميديا) بوجه بارز وحكم الصلاح.
    sources تقصر الدرجات (مقطع الصوت وحده بلا لقطات الحدث). يعيد {png, fx, fy, source, ...} أو {reason, tried}؛ لا يرفع."""
    fcfg = cfg.path("reel.figures") or {}
    allowed = fcfg.get("sources") or ["event", "web", "wikimedia"]
    sources = [x for x in allowed if x in sources] if sources is not None else allowed
    why = "no_source"
    if "event" in sources and deps.figure_frame is not None:
        for idx in person.get("scenes") or []:
            c = clips.get(idx)
            if not c:
                continue
            secs = float(c.get("file_seconds") or c.get("seconds") or 0)
            for frac in fcfg.get("frame_fractions") or [0.5, 0.3, 0.7]:
                try:
                    img = deps.figure_frame(c["file"], secs * float(frac))
                except Exception as exc:  # noqa: BLE001 -- لقطة واحدة: تُجرَّب التالية
                    log.warning("تعذّرت لقطة الشخص من %s: %s", c.get("file"), str(exc)[:120])
                    continue
                if img is None:
                    continue
                # ريل a69df7faf228: لقطة من حلقة قناة تحمل رسومها السفلية (حروف صينية تحت نتنياهو)؛ تُقصّ عندها بالحكم نفسه الذي يقصّ
                # المقطع في نافذته (نداء واحد لكل فيديو في التركيب كله)
                img = _crop_lower_graphics(img, c, cfg, deps, script["scenes"][idx].get("channel_display", ""))
                got, why = _figure_portrait(img, deps, cfg)
                if got:
                    png = tmp / f"figure_{tag}.png"
                    got["image"].save(png)
                    sc = script["scenes"][idx]
                    return {"png": png, "fx": got["fx"], "fy": got["fy"], "source": "event",
                            "channel": sc.get("channel_display", ""), "video_id": c.get("video_id", "")}
    tried = 0
    if deps.figure_urls is not None and deps.figure_image is not None and any(x in sources for x in ("web", "wikimedia")):
        try:
            urls = list(deps.figure_urls(person, cfg) or [])
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر البحث عن صورة %s: %s", person.get("name_ar"), str(exc)[:120])
            urls = []
        judge = (fcfg.get("judge") or {}).get("enabled", True) and deps.figure_judge is not None
        for url, src in urls[:int(fcfg.get("max_tries", 6))]:
            tried += 1
            try:
                img = deps.figure_image(url)
            except Exception:  # noqa: BLE001
                img = None
            if img is None:
                why = "download"
                continue
            got, why = _figure_portrait(img, deps, cfg)
            if not got:
                continue
            if judge:
                try:
                    verdict = deps.figure_judge(img, person, cfg) or {}
                except Exception as exc:  # noqa: BLE001 -- الحكم تحسين: الوجه البارز فُحص قبله
                    log.warning("تعذّر حكم صورة %s: %s", person.get("name_ar"), str(exc)[:120])
                    verdict = {} if contain else {"clean": True}
                if verdict.get("clean") is False:
                    why = "judge"
                    continue
            png = tmp / f"figure_{tag}.png"
            if contain:
                if not judge or verdict.get("clean") is not True:
                    why = "judge"
                    continue
                _contained_audio_portrait(img, cfg).save(png)
            else:
                got["image"].save(png)
            return {"png": png, "fx": got["fx"], "fy": got["fy"], "source": src, "url": url[:300]}
    return {"reason": why, "tried": tried}


def _cast_plan(script: dict, nar_idx: list[int], people: list[dict], cfg) -> dict:
    """{(فهرس المشهد، رقم الجملة): [قطع]} لأشخاص الكاريكاتير (قضية 2013، طلب صاحب المشروع): في مشاهد cast.roles تُظهر كل جملة من
    تسمّيهم (reel_figures.name_in_sentence، فـ«ترمب»/«ترامب» واحد)، وجملة لا تسمّي أحدًا تُبقي من سمّتهم الجملة قبلها في المشهد نفسه
    (الحديث ما زال عنه)، وأول جملة في مشهد لا تسمّي أحدًا بلا رسم. رسم قائل الاقتباس لمشهد الاقتباس وحده. دالة خالصة."""
    from . import reel_cartoon
    kc = reel_cartoon.ccfg(cfg).get("cast") or {}
    roles = set(kc.get("roles") or [])
    # قضية 2027 (طلب صاحب المشروع): أشخاص الهوك يواصلون في السياق بلا انقطاع إن كان أول نص فيه عنهم، وإلا لا يظهرون مرة أخرى؛
    # فلا دخول جديد عند ذكرهم لاحقًا. from_hook يُعلِّم من يواصل فلا يُعاد دخوله. رسم قائل الاقتباس خارج هذه القاعدة
    from_hook = bool(kc.get("context_from_hook", False))
    out: dict = {}
    if not people:
        return out
    first_ctx = next((i for i in nar_idx if script["scenes"][i].get("role") == "context"), None)
    for i in nar_idx:
        scene = script["scenes"][i]
        role = scene.get("role")
        if role not in roles:
            continue
        pool = [p for p in people if bool(p.get("quote")) == (role == "quote")]
        if from_hook and role != "quote" and i != first_ctx:
            continue
        prev: list = []
        for k, sent in enumerate(tts.split_sentences(scene.get("text", ""))):
            named = [p for p in pool if reel_figures.name_in_sentence(p["person_ar"], sent, cfg)]
            if from_hook and role != "quote":
                if k == 0:
                    named = [dict(p, from_hook=True) for p in named]
                    if not named:
                        break      # أول نص في السياق ليس عنهم: لا يظهرون في السياق أبدًا
                else:
                    named = prev   # من يواصل يبقى حتى آخر المشهد، ولا يدخل من لم يواصل
            cur = named or (prev if k else [])
            if cur:
                out[(i, k)] = cur
            prev = cur
    return out


SCREEN_TOOL = {
    "name": "judge_speaker_on_screen",
    "description": "لكل لقطة: هل صاحب الكلام المسموع هو الشخص الظاهر يتكلم في الصورة؟",
    "input_schema": {"type": "object", "properties": {"frames": {"type": "array", "items": {
        "type": "object",
        "properties": {"speaker_visible": {"type": "string", "enum": ["yes", "split", "no", "unsure"]},
                       "center_x": {"type": "number", "minimum": 0, "maximum": 1,
                                    "description": "عند yes أو split، مركز وجه المتحدث أفقيًا من يسار الصورة 0 إلى يمينها 1"},
                       "pane_left": {"type": "number", "minimum": 0, "maximum": 1},
                       "pane_right": {"type": "number", "minimum": 0, "maximum": 1},
                       "center_y": {"type": "number", "minimum": 0, "maximum": 1},
                       "face_height": {"type": "number", "minimum": 0, "maximum": 1},
                       "what": {"type": "string", "description": "ما تُظهره اللقطة في جملة قصيرة"}},
        "required": ["speaker_visible", "what"]}}},
        "required": ["frames"]},
}


def screen_verdict(frames: list, cfg) -> dict:
    """(دالة خالصة) حكم الصورة من أحكام اللقطات: shown إن ظهر المتكلم في min_shown منها فأكثر، absent إن غاب عن absent_share منها
    فأكثر ولم يبلغ ظهوره min_shown، إلا عند تأكيدين على الأقل في مشهد مختلط (mixed)، وإلا unsure. يشمل yes الظهور المؤكد في نافذة جانبية (split)."""
    sc = cfg.path("reel.render.screen_check") or {}
    rows = [f for f in frames or [] if isinstance(f, dict)]
    n = len(rows)
    split = sum(1 for f in rows if f.get("speaker_visible") == "split")
    yes = split + sum(1 for f in rows if f.get("speaker_visible") == "yes")
    no = sum(1 for f in rows if f.get("speaker_visible") == "no")
    what = next((str(f.get("what") or "") for f in rows if f.get("speaker_visible") == "no"), "")
    verdict = "unsure"
    if n and yes / n >= float(sc.get("min_shown", 0.5)):
        verdict = "shown"
    elif n and no / n >= float(sc.get("absent_share", 0.5)):
        verdict = "mixed" if yes >= 2 else "absent"
    return {"verdict": verdict, "yes": yes, "split": split, "no": no, "n": n, "what": " ".join(what.split())[:120]}


def _screen_times(clip: dict, cfg) -> list[float]:
    """لحظات اللقطات بثواني الملف: موزّعة داخل البوابة (ما يُسمع فيه المتكلم) بعد ضبطها، وإلا داخل المقطع كله."""
    n = int((cfg.path("reel.render.screen_check") or {}).get("frames", 5))
    off = float((clip.get("trim") or (0.0, 0.0))[0])
    g = clip.get("gate") if isinstance(clip.get("gate"), dict) else {"start": 0.0, "end": float(clip.get("seconds") or 0)}
    a, b = float(g["start"]) + 0.3, float(g["end"]) - 0.3
    if b <= a:
        a, b = float(g["start"]), float(g["end"])
    return [round(off + a + (b - a) * (k + 0.5) / max(n, 1), 2) for k in range(max(n, 1))]


def _screen_check(script: dict, live: dict, cfg, deps: Deps, notes: list, meta: dict) -> None:
    """هل المتكلم في الصورة؟ (ريل a69df7faf228، 9/12): غفار ياقينجا (سي إن إن ترك) يتكلم والصورة لآيزنكوت على المنصة في لقطات الحدث؛
    فحص الوجه لا يعرف من الوجه، فأعاد قصّ النافذة على «أكبر وجه» (آيزنكوت) وعدّ الغياب 0%. وحكم Gemini في الاستخراج قال «most»، ومكتبة
    المقاطع الموثَّقة توثّق القائل بالصوت لا بالصورة. قبل بناء اللوحة يرى نموذج لقطات من داخل البوابة نفسها ويحكم لكل لقطة: هل الشخص
    الظاهر يتكلم هو صاحب الكلام (بصفته وقناته)، ولو في نافذة جانبية، أم لقطات حدث أو شخص آخر؟ غيابه ← صوته وصورته (audio_only في
    _audio_only_photos، وبلا صورة الحذف). لكل المقاطع المسمّاة بلا استثناء (الموثَّق في المكتبة أيضًا). عطل ← لا تغيير وسطر في السجل."""
    sc = cfg.path("reel.render.screen_check") or {}
    if not sc.get("enabled", False) or getattr(deps, "speaker_shown", None) is None:
        return
    rows = []
    for i in sorted(live):
        scene, c = script["scenes"][i], live[i]
        speaker = scene.get("speaker_name") or ""
        if not speaker or scene.get("audio_only") or not c.get("file"):
            continue
        info = {"speaker": speaker, "role": scene.get("speaker_role", ""), "channel": scene.get("channel_display", ""),
                "quote": scene.get("quote_arabic", "")}
        try:
            times = _screen_times(c, cfg)
            frames = deps.speaker_shown(c["file"], times, info, cfg) or []
            if len(frames) != len(times) or not all(
                    isinstance(f, dict) and f.get("speaker_visible") in ("yes", "split", "no", "unsure") for f in frames):
                raise ValueError("أحكام اللقطات ناقصة أو غير صالحة")
            v = screen_verdict(frames, cfg)
        except Exception as exc:  # noqa: BLE001 -- الفحص تحسين: عطله لا يغيّر شيئًا
            log.warning("تعذّر فحص ظهور المتكلم في مقطع %s: %s", scene.get("channel_display", ""), str(exc)[:120])
            continue
        rows.append({"point_id": scene.get("point_id", ""), **v})
        if v["yes"] == len(times) and not v["split"] and all("center_x" in f for f in frames):
            c["screen_sizes"] = [(f.get("center_y"), f.get("face_height")) for f in frames]
            c["screen_positions"] = list(zip(times, (f.get("center_x") for f in frames)))
        if v["verdict"] != "absent" and (v["split"] or v["yes"] < len(times)):
            c["split_screen"] = True
            shots = _speaker_shots(c, times, frames, cfg)
            if shots:
                c["speaker_shots"] = shots
                notes.append(f"👁️ {speaker} — قُرّبت لقطات المتحدث المؤكدة وبقيت بقية المشاهد كاملة العرض.")
            elif v["verdict"] == "unsure":
                notes.append(f"👁️ {speaker} — تعذّر تأكيد موضع الضيف، حُفظ عرض القناة.")
            elif v["verdict"] == "mixed":
                notes.append(f"👁️ {speaker} — ظهور جزئي مؤكد، حُفظ فيديو القناة كامل العرض دون تقريب.")
            elif v["split"]:
                notes.append(cfg.path("reel.render.texts.comment_screen_split").format(
                    speaker=speaker, channel=scene.get("channel_display", "")))
        elif v["verdict"] == "absent":
            scene["audio_only"] = True
            notes.append(cfg.path("reel.render.texts.comment_screen_check").format(
                speaker=speaker, channel=scene.get("channel_display", ""), what=v["what"] or "لقطات أخرى"))
    if rows:
        meta["screen_check"] = rows


def _screen_jpegs(clip_file, times: list[float], cfg) -> list[bytes]:
    """لقطات كاملة عند لحظات بثواني الملف، مصغَّرة إلى عرض screen_check.max_width بصيغة JPEG؛ يرفع إن تعذّر استخراج لقطة."""
    import io
    width = int((cfg.path("reel.render.screen_check") or {}).get("max_width", 768))
    out = []
    for t in times:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(float(t), 0):.2f}", "-i", str(clip_file),
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=60).stdout
        if not raw:
            raise RuntimeError("تعذّر استخراج لقطة")
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        out.append(buf.getvalue())
    return out


def _real_speaker_shown(clip_file, times: list[float], info: dict, cfg) -> list[dict]:
    """نداء رؤية واحد بلقطات المقطع وأداة judge_speaker_on_screen ← قائمة بعدد اللقطات؛ الرفض أو ردّ غير صالح يرفع."""
    import base64

    from . import llm
    sc = cfg.path("reel.render.screen_check") or {}
    jpegs = _screen_jpegs(clip_file, times, cfg)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(b).decode("ascii")}} for b in jpegs]
    content.append({"type": "text", "text": (
        f"المتكلم المسموع: {info.get('speaker', '')} — {info.get('role', '')} — على قناة {info.get('channel', '')}.\n"
        f"ترجمة كلامه: {info.get('quote', '')[:400]}\n"
        "عند split فقط، إذا تأكدت من هوية المتكلم وكانت نافذته عمودًا منفصلًا دون وجه آخر، أضف حدود العمود "
        "pane_left وpane_right ومركز وجهه center_x كنسب من عرض الصورة كلها من اليسار. عند الشك احذف الإحداثيات.\n"
        f"اللقطات {len(jpegs)} بالترتيب من داخل كلامه؛ أعد حكمًا واحدًا لكل لقطة.")})
    resp = llm.create(None, cfg=cfg, model=sc.get("model", "claude-sonnet-5"), max_tokens=int(sc.get("max_tokens", 800)),
                      system=str(sc.get("system", "")), tools=[SCREEN_TOOL],
                      tool_choice={"type": "tool", "name": SCREEN_TOOL["name"]}, messages=[{"role": "user", "content": content}])
    for b in getattr(resp, "content", None) or []:
        if getattr(b, "type", "") == "tool_use" and getattr(b, "name", "") == SCREEN_TOOL["name"]:
            frames = llm.tool_json((getattr(b, "input", None) or {}).get("frames"), list)
            if frames and all(isinstance(f, dict) for f in frames):
                return frames
    raise RuntimeError("ردّ غير صالح من فحص ظهور المتكلم")


def voice_card(cfg, scene: dict, out: Path) -> dict:
    """رمز الصوت في مركز نافذة المتحدث. الاسم والصفة في شريط التعريف وحده."""
    vc = (cfg.path("reel.render.gemini_speaker") or {}).get("voice_card") or {}
    _, _, W, H = panel_layout(1, cfg)["frame"]
    navy = imaging.hex_rgb(cfg.path("brand.primary_color"))
    gold = imaging.hex_rgb(cfg.path("brand.accent_color"))
    img = Image.new("RGB", (W, H), navy)
    draw = ImageDraw.Draw(img)
    cx, cy = W // 2, H // 2
    rad = int(vc.get("ring_radius", 190))
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=gold, width=int(vc.get("ring_width", 10)))
    bars = [float(b) for b in (vc.get("bars") or [0.35, 0.6, 0.9, 0.6, 0.35])]
    bw, gap = int(vc.get("bar_width", 26)), int(vc.get("bar_gap", 18))
    x0 = cx - (len(bars) * bw + (len(bars) - 1) * gap) // 2
    for k, b in enumerate(bars):
        hh = int(rad * 1.2 * b)
        x = x0 + k * (bw + gap)
        draw.rounded_rectangle((x, cy - hh // 2, x + bw, cy + hh // 2), radius=bw // 2, fill=gold)
    img.save(out)
    return {"png": out, "fx": cx, "fy": cy, "source": "card", "url": ""}


def _contained_audio_portrait(img: Image.Image, cfg) -> Image.Image:
    """Fit the verified source photo inside the panel without cropping."""
    _, _, width, height = panel_layout(1, cfg)["frame"]
    canvas = Image.new("RGB", (width, height), imaging.hex_rgb(cfg.path("brand.primary_color")))
    portrait = img.convert("RGB")
    portrait.thumbnail((width, height), Image.Resampling.LANCZOS)
    canvas.paste(portrait, ((width - portrait.width) // 2, (height - portrait.height) // 2))
    return canvas


def _audio_only_photos(script: dict, live: dict, cfg, deps: Deps, notes: list, pending: dict) -> None:
    """مقطع صوت فقط (قضية 2013): Gemini قال إن المتكلم لا يُرى والكاميرا على غيره. صورته من الويب (لا لقطات الحدث، فهي تُظهر غيره)
    تحلّ محل صورة المقطع داخل النافذة بلا قصّ وصوته كما هو. يظهر وسم audio_only_label، وتُستعمل بطاقة الصوت إذا تعذّر اعتماد صورة."""
    gsc = cfg.path("reel.render.gemini_speaker") or {}
    t = cfg.path("reel.render.texts")
    rcfg = cfg.path("reel.render")
    for i in sorted(live):
        scene = script["scenes"][i]
        if not scene.get("audio_only"):
            continue
        c = live[i]
        channel = scene.get("channel_display") or ""
        speaker = scene.get("speaker_name") or scene.get("speaker_text") or ""
        got: dict = {}
        if deps.figure_faces is not None and c.get("file"):
            person = {"name_ar": speaker, "name_en": scene.get("speaker_name_latin") or "", "scenes": []}
            got = _find_figure(person, {}, script, cfg, deps, Path(c["file"]).parent, f"ao{i}", sources=["web", "wikimedia"], contain=True)
        if got.get("png") is None and c.get("file") and (gsc.get("voice_card") or {}).get("enabled"):
            # ريل 36315d3a97f8 (10/12): ثلاثة مقاطع موثَّقة القائل سقطت لأن الويب لم يُعطِ صورة لمحللين غير مشهورين، فسقط سؤالان كاملان
            # وخرج الريل بإجابة واحدة. الصوت صوت صاحبه والقائل ثابت، فلا سبب لحذفه: رمز صوت بدل الصورة
            try:
                got = voice_card(cfg, scene, Path(c["file"]).with_name(f"voice_card_{i}.png"))
            except Exception as exc:  # noqa: BLE001 -- رسم البطاقة فشل: الحذف كما كان
                log.warning("تعذّر رسم بطاقة الصوت لـ%s: %s", speaker, str(exc)[:150])
                got = {}
        if got.get("png") is not None:
            out = Path(c["file"]).with_name(f"audio_only_{i}.mp4")
            secs = float(c.get("file_seconds") or deps.probe(Path(c["file"])) or c.get("seconds") or 0)
            _, _, width, height = panel_layout(1, cfg)["frame"]
            motion = reel_director.portrait_filter(width, height, rcfg["fps"], secs, got.get("source") == "card")
            try:
                for vf in (motion, f"setsar=1,fps={rcfg['fps']},format=yuv420p"):
                    try:
                        deps.run(_base("-loop", "1", "-framerate", str(rcfg["fps"]), "-i", str(got["png"]), "-i", str(c["file"]),
                                       "-map", "0:v", "-map", "1:a", "-vf", vf,
                                       "-t", _fmt(secs), "-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")),
                                       "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(out)))
                        break
                    except (RuntimeError, subprocess.SubprocessError):
                        if vf != motion:
                            raise
                        notes.append(f"🎙️ تعذرت حركة صورة {speaker}، استُخدمت النسخة الثابتة.")
            except Exception as exc:  # noqa: BLE001 -- ترميز الصورة فشل: الحذف كما كان
                log.warning("تعذّر بناء مقطع الصوت وحده لـ%s: %s", speaker, str(exc)[:150])
                got = {}
            else:
                c["file"] = out
                c["audio_only"] = {"source": got.get("source", ""), "url": got.get("url", "")}
                c["contained_portrait"] = True
                label = str(gsc.get("audio_only_label") or "")
                role = scene.get("speaker_role") or ""
                if label and label not in role:
                    scene["speaker_role"] = f"{role} · {label}" if role else label
                quote_seconds = float(c.get("seconds") or 0)
                if quote_seconds > float(cfg.path("reel.script.clip_max_seconds", 15)):
                    notes.append(f"✂️ مقطع {speaker} بصوت فقط ومدته {round(quote_seconds)} ث. راجع المصدر لاختيار فكرة مكتملة أقصر.")
                labels = t.get("figure_sources") or {}
                if got.get("source") == "card":
                    notes.append(t["comment_audio_only_card"].format(speaker=speaker, channel=channel))
                    continue
                notes.append(t["comment_audio_only"].format(speaker=speaker, channel=channel,
                                                            source=labels.get(got.get("source", ""), got.get("source", ""))))
                continue
        scene.pop("audio_only", None)
        pending[i] = {"reason_key": "drop_off_screen_no_photo", "speaker": speaker, "channel": channel, "new": "", "chyron": "",
                      "name": speaker}
        live.pop(i)


def _prepare_figures(script: dict, nar_idx: list[int], speech_cache: dict, plan: list, clips: dict, cfg, deps: Deps, tmp: Path,
                     lead: float, notes: list, results: list, skip: set) -> dict[int, list[dict]]:
    """صورة الشخص خلف الجملة التي تسمّيه (22/11): القاعدة العامة «كل جملة راوٍ تُظهر ما تسمّيه» — المكان خريطة (_prepare_maps
    قبلها، وجملتها في skip) والشخص صورته. الحكم بالشخص من الخطة أو من متحدثي الريل (reel_figures.sentence_person) والتحقق أن
    اسمه في الجملة كما ستُقرأ؛ الصورة من الحدث ثم الويب، تقريب بطيء نحو الوجه تحت التظليل فيبقى النص مقروءًا.
    يعيد {فهرس المشهد: [{a, b, clip, cexpr, sentence, figure}]} ويملأ results (render_figures)."""
    fcfg = cfg.path("reel.figures") or {}
    if not fcfg.get("enabled", False) or deps.figure_faces is None:
        return {}
    if budget_over(cfg, "figures", notes):
        return {}
    t = cfg.path("reel.render.texts")
    rcfg = cfg.path("reel.render")
    by_scene: dict[int, dict[int, dict]] = {}
    for e in plan or []:
        try:
            by_scene.setdefault(int(e["scene"]), {})[int(e["sentence"])] = e
        except (TypeError, ValueError, KeyError):
            continue
    # متحدثو الريل الذين بقيت مقاطعهم بعد الحرّاس وحدهم: مقطع محذوف ليس لقطة من الحدث، ومسمّى مصحَّح يُعرف باسمه الجديد
    people = [{**p, "scenes": [i for i in p["scenes"] if i in clips]} for p in reel_figures.reel_people(script)]
    exclude = set(fcfg.get("exclude_roles") or ["question"])
    cache: dict[str, dict] = {}
    out: dict[int, list[dict]] = {}
    count = 0
    for i in nar_idx:
        scene = script["scenes"][i]
        if scene.get("role") in exclude:
            continue
        parts = speech_cache[i][1]
        texts = tts.split_sentences(scene.get("text", ""))
        if len(parts) != len(texts):
            continue
        cursor = 0.0
        for k, (_, dur) in enumerate(parts):
            a = 0.0 if k == 0 else lead + cursor
            cursor += dur
            b = lead + cursor
            if (i, k) in skip:
                continue
            e = by_scene.get(i, {}).get(k)
            if e is not None and _plain(e.get("text")) != _plain(texts[k]):
                e = None    # عدّل المراجع الجملة: لا يُعتمد اسم الخطة، ويبقى ما يجده الكود في نصها الحالي
            person, how = reel_figures.sentence_person(e, texts[k], people, cfg)
            if person is None:
                if how:
                    results.append({"scene": i, "sentence": k, "name": (reel_figures.person_of(e) or {}).get("name_ar", ""),
                                    "rejected": how})
                continue
            rec: dict = {"scene": i, "sentence": k, "name": person["name_ar"], "how": how}
            if count >= int(fcfg.get("max_per_reel", 4)):
                rec["rejected"] = "max"
                results.append(rec)
                continue
            key = reel_map.compact(person["name_ar"])
            if key not in cache:
                cache[key] = _find_figure(person, clips, script, cfg, deps, tmp, f"{len(cache)}")
            got = cache[key]
            if got.get("png") is None:
                rec.update({"rejected": got.get("reason", "no_source"), "tried": got.get("tried", 0)})
                results.append(rec)
                continue
            clip = tmp / f"figure_{i}_{k}.mp4"
            try:
                deps.run(_base("-loop", "1", "-framerate", str(rcfg["fps"]), "-i", str(got["png"]), "-vf",
                               reel_figures.zoom_filter(got["fx"], got["fy"], b - a, cfg) + f",fps={rcfg['fps']},format=yuv420p",
                               "-t", _fmt(b - a), "-an", "-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")),
                               "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", str(clip)))
            except Exception as exc:  # noqa: BLE001 -- الصورة تحسين: الجملة تبقى بخلفيتها
                log.warning("تعذّر ترميز صورة %s: %s", person["name_ar"], str(exc)[:150])
                rec["error"] = str(exc)[:150]
                results.append(rec)
                continue
            rec.update({x: got[x] for x in ("source", "channel", "video_id", "url") if got.get(x)})
            results.append(rec)
            count += 1
            out.setdefault(i, []).append({"a": a, "b": b, "clip": clip, "cexpr": "null", "sentence": k, "figure": True})
    labels = t.get("figure_sources") or {}
    shown = [r for r in results if r.get("source")]
    if shown:
        notes.append(t["comment_figures"].format(people=" · ".join(
            f"{r['name']} ({labels.get(r['source'], r['source'])}{' ' + r['channel'] if r.get('channel') else ''})" for r in shown)))
    reasons = t.get("figure_reasons") or {}
    missed = list(dict.fromkeys(f"{r['name']} ({reasons.get(r['rejected'], r['rejected'])})"
                                for r in results if r.get("rejected") and r.get("name") and r["rejected"] != "not_in_sentence"))
    if missed:
        notes.append(t["comment_figures_missed"].format(people="، ".join(missed)))
    return out


def _bg_clock(order: list, script: dict, hook_idx, panel_skip: set, groups: dict, clips: dict, speech_cache: dict,
              scene_broll: dict, cfg, lead: float) -> tuple[list[dict], float]:
    """فترات ساعة الخلفية (خ1): نفس المشاهد ونفس المدد التي يقدّم بها _assemble الزمنَ nar_t (الراوي وبطاقة السؤال بـscene_seconds،
    ولوحة الإجابة الواحدة بمدة مقطعها)، فكل جملة فترة تبدأ عند زمن مشهدها + بدايتها فيه وتنتهي عند بداية الفترة التالية. اللوحات
    المتعددة والمقاطع والهوك والختام لا تقدّم الساعة، فالخلفية بعدها تكمل من حيث توقفت. يعيد (الفترات، طول الساعة)."""
    qtail = float(cfg.path("reel.render.qcard.tail"))
    starts: list[tuple[float, dict | None]] = []
    t, end = 0.0, 0.0
    for i, sc in order:
        if i == hook_idx:
            continue
        if i in panel_skip:
            g = groups.get(i)
            if not g or len(g) != 1:
                continue
            dur = float(clips[g[0]]["seconds"])
            spans = [(0.0, None)]
        elif sc.get("kind") == "narration" and i in speech_cache:
            parts = speech_cache[i][1]
            dur = scene_seconds(sum(d for _, d in parts), speech_tail(cfg, qtail if sc.get("role") == "question" else 0.0), lead)
            # ملف النافذة المنزَّل وتعبير قصّها يُحملان مع النافذة فلا يُنزَّل ما نزل مرة ثانية
            wins = {e["sentence"]: {**e["win"], "_clip": e["clip"], "_cexpr": e["cexpr"], "_wstart": e["wstart"]}
                    for e in scene_broll.get(i, []) if isinstance(e.get("win"), dict)}
            spans, cursor = [], 0.0
            for k, (_, d) in enumerate(parts):
                spans.append((0.0 if k == 0 else lead + cursor, wins.get(k)))
                cursor += d
        else:
            continue
        for a, w in spans:
            starts.append((t + a, w))
        end = t + dur
        t += dur - lead
    slots = [{"t0": a, "t1": (starts[k + 1][0] if k + 1 < len(starts) else end), "win": w} for k, (a, w) in enumerate(starts)]
    return slots, end


def _bg_track(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, broll, nar_bg, nar_plan, cfg,
              deps: Deps, tmp: Path, lead: float, notes: list, meta: dict | None, ctx: dict | None = None) -> Path | None:
    """الساعة ← الخطة ← الملف. يعيد None (فتبقى الطريقة القديمة: صورة متحركة ولقطة لكل جملة) إن لم تقع في الخطة ثانية فيديو
    واحدة، أو تعطّل البناء؛ ويكتب سطر التعليق ويحفظ الخطة في meta["bg_track"] (render_bg_track)."""
    t = cfg.path("reel.render.texts")
    slots, total = _bg_clock(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, cfg, lead)
    if not slots or total <= 0:
        return None
    chains = (broll or {}).get("chains") or []
    pieces = reel_bgtrack.plan(slots, chains, (broll or {}).get("hook"), cfg)
    if not any(p["src"] == "footage" for p in pieces):
        return None
    files = {k: (p["win"]["_clip"], p["win"]["_cexpr"], p["win"]["_wstart"]) for k, p in enumerate(pieces)
             if p["src"] == "footage" and p["how"] == "assigned" and p.get("win", {}).get("_clip")}
    try:
        path = _build_bg_track(pieces, total, nar_bg, nar_plan, files, cfg, deps, tmp, notes)
    except Exception as exc:  # noqa: BLE001 -- الشريط تحسين: العطل يعيد الطريقة القديمة
        log.warning("تعذّر بناء شريط الخلفية: %s", reel_clips.scrub_text(str(exc))[:400])   # 150 قطعت سبب ffmpeg (ريل 1890)
        notes.append(t["comment_bg_track_failed"])
        return None
    if path is None or not any(p["src"] == "footage" for p in pieces):
        return None
    if ctx is not None:
        # الختام (خ2) يُكمل الشريط من آخر قطعة فيه، فيحتاج القطع والسلاسل ونافذة الهوك
        ctx.update(pieces=pieces, chains=chains, hook=(broll or {}).get("hook"))
    sm = reel_bgtrack.summary(pieces)
    notes.append(t["comment_bg_track"].format(video=_fmt1(sm["video"]), total=_fmt1(sm["video"] + sm["photo"]),
                                              runs=sm["runs"], photo=_fmt1(sm["photo"]),
                                              extra=_fmt1(sm["how"].get("continue", 0.0) + sm["how"].get("spare", 0.0))))
    if meta is not None:
        meta["bg_track"] = {"pieces": reel_bgtrack.saved(pieces), "summary": sm, "total": round(total, 2)}
        meta["bg_track_channels"] = list(dict.fromkeys(p.get("channel", "") for p in pieces
                                                       if p["src"] == "footage" and p.get("channel")))
    return path


def _fmt1(x: float) -> str:
    return f"{x:.0f}"


def _build_bg_track(pieces: list[dict], total: float, nar_bg: Path, nar_plan: dict, files: dict, cfg, deps: Deps, tmp: Path,
                    notes: list, retime: bool = False) -> Path | None:
    """يبني شريط الخلفية (خ1) ملفًا واحدًا بطول الساعة: قطعة الفيديو المسندة من ملف نافذتها المنزَّل، والمكمَّلة والاحتياطية
    بتنزيل نافذتها، والصورة بالحركة نفسها على الساعة (x0 والسرعة من nar_plan، والإزاحة من بداية القطعة). القطع المتصلة من فيديو
    واحد تُلصق بلا فاصل (concat)، والمجموعات المختلفة تُمزج بـxfade مدته bg_track.mix؛ كل مجموعة غير أخيرة تمتد mix ثانية بعد
    فترتها كي يقع المزج على حساب ثوانيها لا ثواني التالية (فتبدأ كل قطعة عند زمن ساعتها بالضبط). تنزيل قطعة يفشل ← صورة.
    files: {فهرس القطعة: (ملف، cexpr، بداية الملف بثواني الفيديو)} للقطع المسندة. أي عطل ← None (الطريقة القديمة)."""
    rcfg = cfg.path("reel.render")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    mix = float(cfg.path("reel.render.bg_track.mix", 0.4))
    t = cfg.path("reel.render.texts")
    for k, p in enumerate(pieces):
        if p["src"] != "footage" or k in files:
            continue
        length = p["t1"] - p["t0"]
        ws, we = int(math.floor(p["start"])), int(math.ceil(p["start"] + length + mix))
        clip = None
        try:
            clip = _download_with_retries(deps, rcfg, p["video_id"], ws, we, tmp / f"bgt_{k}.mp4")
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر تنزيل قطعة شريط الخلفية %s: %s", p["video_id"], reel_clips.scrub_text(str(exc))[:120])
        if clip is None:
            notes.append(t["comment_bg_track_piece_failed"].format(channel=p.get("channel", "")))
            pieces[k] = {"t0": p["t0"], "t1": p["t1"], "src": "photo"}
            continue
        files[k] = (clip, _hook_crop(clip, cfg, deps, None, video_id=p["video_id"], channel=p.get("channel", ""), notes=notes), ws)
    if retime:
        # الخلفية المتصلة (20/11) فيديو خالص: القطعة التي فشل تنزيلها تُحذف وتتلاصق البقية بدل صورة في وسط الفيديو، والقائمة
        # تُعدَّل في مكانها فيقرأ المستدعي طولها الجديد
        new, nfiles, t0 = [], {}, 0.0
        for k, p in enumerate(pieces):
            if p["src"] != "footage" or k not in files:
                continue
            length = p["t1"] - p["t0"]
            q = {**p, "t0": t0, "t1": t0 + length}
            if not new or new[-1].get("video_id") != q.get("video_id"):
                q.pop("joined", None)
            nfiles[len(new)] = files[k]
            new.append(q)
            t0 += length
        if not new:
            return None
        pieces[:] = new
        files.clear()
        files.update(nfiles)
        total = t0
    groups = reel_bgtrack.runs(pieces)
    inputs: list[str] = []
    vg: list[str] = []
    labels: list[str] = []
    idx = 0
    pos = {id(p): k for k, p in enumerate(pieces)}
    for g, grp in enumerate(groups):
        last_group = g == len(groups) - 1
        seg_labels = []
        for m, p in enumerate(grp):
            k = pos[id(p)]
            length = p["t1"] - p["t0"] + (mix if (m == len(grp) - 1 and not last_group) else 0.0)
            L = _fmt(length)
            if p["src"] == "footage":
                clip, cexpr, ws = files[k]
                inputs += ["-i", str(clip)]
                off = max(p["start"] - ws, 0.0)
                # tpad يضمن الطول إن قصر الملف (آخر ثانية في الفيديو)، ثم trim يقطع الزائد فتبقى القطعة بطول فترتها حرفًا
                vg.append(f"[{idx}:v]trim=start={_fmt(off)},setpts=PTS-STARTPTS,{cexpr},scale={w}:{h},fps={fps},format=yuv420p,"
                          f"tpad=stop_mode=clone:stop_duration={L},trim=duration={L},setpts=PTS-STARTPTS,settb=AVTB,fps={fps}[q{k}]")
            else:
                inputs += ["-i", str(nar_bg)]
                pan = _pan_x_expr(*_pan_of(nar_plan)[:2], p["t0"], *_pan_of(nar_plan)[2:])
                if cfg.path("reel.render.cinematic.enabled") and nar_plan.get("pingpong"):
                    pan = reel_sequence.pan(*_pan_of(nar_plan), p["t0"])
                vg.append(f"[{idx}:v]loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB,crop={w}:{h}:x='{pan}':y='(ih-oh)/2',"
                          f"trim=duration={L},setpts=PTS-STARTPTS,format=yuv420p,settb=AVTB,fps={fps}[q{k}]")
            idx += 1
            seg_labels.append(f"[q{k}]")
        if len(seg_labels) == 1:
            labels.append(seg_labels[0])
        else:
            # fps بعد settb: settb يُسقط معدّل الإطارات فيرفض xfade المُدخل («constant frame rate … 1/0»، جُرّب على ffmpeg 7.0.2)،
            # وهو عطل «libx264 -22 Invalid argument» في شريط الخلفية منذ ريل 1890 كلما كان فيه مصدران فأكثر
            vg.append(f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0,settb=AVTB,fps={fps}[g{g}]")
            labels.append(f"[g{g}]")
    cur = labels[0]
    for g in range(1, len(groups)):
        off = groups[g][0]["t0"]
        prev_len = groups[g - 1][-1]["t1"] - groups[g - 1][-1]["t0"]
        nxt_len = groups[g][0]["t1"] - groups[g][0]["t0"]
        d = max(min(mix, prev_len / 2, nxt_len / 2), 0.04)
        vg.append(f"{cur}{labels[g]}xfade=transition=fade:duration={_fmt(d)}:offset={_fmt(off)}[x{g}]")
        cur = f"[x{g}]"
    vg.append(f"{cur}fps={fps},format=yuv420p[v]")
    out = tmp / "bg_track.mp4"
    deps.run(_base(*inputs, "-filter_complex", ";".join(vg), "-map", "[v]", "-an", "-t", _fmt(total), *_enc(rcfg), str(out)))
    return out


def _continuous_track(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, broll, nar_bg, nar_plan,
                      draft: dict, cfg, deps: Deps, tmp: Path, lead: float, notes: list, meta: dict | None) -> Path | None:
    """خلفية الريل الواحدة فيديوًا (20/11): لقطة الهوك أولًا ثم قطع الحدث التي أسندها شريط الخلفية (خ1) بترتيبها، متلاصقة بلا صورة
    بينها، ثم تتكرر بتلاشٍ بين نهايتها وبدايتها حتى طول الريل. أقل من continuous_bg.min_video_seconds من الفيديو ← None فتكون
    الخلفية الصورة ذهابًا وإيابًا (فيديو قصير يتكرر كل بضع ثوانٍ أسوأ من صورة متحركة)."""
    cb, t = cfg.path("reel.render.continuous_bg"), cfg.path("reel.render.texts")
    seq: list[dict] = []
    files: dict = {}
    hv = draft.get("hook_video")
    if isinstance(hv, dict) and hv.get("video_id") and hv.get("start") is not None and hv.get("end") is not None \
            and float(hv["end"]) > float(hv["start"]):
        length = float(hv["end"]) - float(hv["start"])
        seq.append({"t0": 0.0, "t1": length, "src": "footage", "video_id": str(hv["video_id"]), "start": float(hv["start"]),
                    "channel": hv.get("channel", ""), "how": "hook"})
    slots, total = _bg_clock(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, cfg, lead)
    pieces = reel_bgtrack.plan(slots, (broll or {}).get("chains") or [], (broll or {}).get("hook"), cfg) \
        if slots and total > 0 else []
    t0 = seq[-1]["t1"] if seq else 0.0
    for p in pieces:
        if p["src"] != "footage":
            continue
        length = p["t1"] - p["t0"]
        win = p.get("win") or {}
        if p.get("how") == "assigned" and win.get("_clip"):
            files[len(seq)] = (win["_clip"], win["_cexpr"], win["_wstart"])
        seq.append({**{k: v for k, v in p.items() if k != "win"}, "t0": t0, "t1": t0 + length})
        t0 += length
    if t0 < float(cb.get("min_video_seconds", 15)):
        return None
    try:
        base = _build_bg_track(seq, t0, nar_bg, nar_plan, files, cfg, deps, tmp, notes, retime=True)
        if base is None or not seq or seq[-1]["t1"] < float(cb.get("min_video_seconds", 15)):
            return None
        try:
            est = float(reel_script.estimate_seconds(script, cfg))
        except Exception:  # noqa: BLE001 -- التقدير يحدّد طول الشريط وحده؛ بلا تقدير يُبنى بالسقف
            est = float(cb.get("max_seconds", 200))
        need = min(max(est + float(cb.get("margin_seconds", 30)), seq[-1]["t1"]), float(cb.get("max_seconds", 200)))
        path = _loop_track(base, seq[-1]["t1"], need, cfg, deps, tmp)
    except Exception as exc:  # noqa: BLE001 -- الفيديو تحسين: العطل يعيد الصورة ذهابًا وإيابًا
        log.warning("تعذّر بناء خلفية الريل المتصلة: %s", reel_clips.scrub_text(str(exc))[:400])
        notes.append(t["comment_bg_track_failed"])
        return None
    chans = list(dict.fromkeys(p.get("channel", "") for p in seq if p.get("channel")))
    notes.append(t["comment_bg_continuous_video"].format(seconds=_fmt1(seq[-1]["t1"]), channels="، ".join(chans)))
    if meta is not None:
        meta["bg_track"] = {"continuous": True, "pieces": reel_bgtrack.saved(seq), "base": round(seq[-1]["t1"], 2),
                            "need": round(need, 2)}
        meta["bg_track_channels"] = chans
    return path


def _loop_track(base: Path, base_len: float, need: float, cfg, deps: Deps, tmp: Path) -> Path:
    """يكرّر فيديو الخلفية حتى need ثانية، كل نسخة تمتزج بسابقتها في continuous_bg.loop_mix ثانية (xfade fade) فلا قفزة عند البدء
    من جديد. فيديو يكفي الريل ← كما هو."""
    if need <= base_len:
        return base
    rcfg = cfg.path("reel.render")
    fps = rcfg["fps"]
    offs, mix = loop_offsets(base_len, need, float(cfg.path("reel.render.continuous_bg.loop_mix", 1.0)))
    inputs = [x for _ in offs for x in ("-i", str(base))]
    # fps بعد settb لا قبله: settb يُسقط معدّل الإطارات فيرفض xfade المُدخل (جُرّب على ffmpeg 7.0.2)
    vg = [f"[{k}:v]setpts=PTS-STARTPTS,settb=AVTB,fps={fps},format=yuv420p[l{k}]" for k in range(len(offs))]
    cur = "[l0]"
    if mix > 0:
        for k in range(1, len(offs)):
            vg.append(f"{cur}[l{k}]xfade=transition=fade:duration={_fmt(mix)}:offset={_fmt(offs[k])}[x{k}]")
            cur = f"[x{k}]"
    elif len(offs) > 1:
        vg.append(f"{''.join(f'[l{k}]' for k in range(len(offs)))}concat=n={len(offs)}:v=1:a=0[x1]")
        cur = "[x1]"
    vg.append(f"{cur}fps={fps},format=yuv420p[v]")
    out = tmp / "bg_loop.mp4"
    deps.run(_base(*inputs, "-filter_complex", ";".join(vg), "-map", "[v]", "-an", "-t", _fmt(need), *_enc(rcfg), str(out)))
    return out


def _bg_input(bg_png: Path | None, track: Path | None, bg_start: float) -> list[str]:
    """مُدخل الخلفية في أمر المشهد: الشريط (خ1) مقطوعًا عند زمن المشهد على الساعة، وإلا الصورة الكبيرة كما كانت."""
    if track is not None:
        return ["-ss", _fmt(bg_start), "-i", str(track)]
    return ["-i", str(bg_png)]


def _bg_crop(cfg, bg_pan: tuple[float, float], bg_start: float, track: Path | None) -> str:
    """سلسلة الخلفية من المُدخل 0 حتى إطار 1080×1920 بلا وسم: الشريط يُعاد زمنه إلى صفر المشهد ويثبت آخر إطاره إن قصر بأجزاء
    ثانية (تقريب المدد)، والصورة بالحركة المشتركة كما كانت."""
    rcfg = cfg.path("reel.render")
    w, h, fps = int(rcfg["width"]), int(rcfg["height"]), rcfg["fps"]
    if track is not None:
        return f"[0:v]setpts=PTS-STARTPTS,fps={fps},tpad=stop_mode=clone:stop_duration=5"
    pan = _pan_x_expr(bg_pan[0], bg_pan[1], bg_start, bg_pan[2] if len(bg_pan) > 2 else None)
    if cfg.path("reel.render.cinematic.enabled") and len(bg_pan) > 2:
        pan = reel_sequence.pan(*bg_pan[:3], bg_start)
    return f"{_still_bg_prefix(fps)}crop={w}:{h}:x='{pan}':y='(ih-oh)/2'"


def _prepare_broll(script: dict, nar_idx: list[int], speech_cache: dict, plan: list, broll: dict, cfg, deps: Deps, tmp: Path,
                   lead: float, notes: list, skip: set | None = None, figures: set | None = None,
                   *, context_fallback: bool = False) -> dict[int, list[dict]]:
    """لقطات الحدث خلف الجمل (Issue #1452، R5d2): تقسم جمل الراوي بمددها الفعلية من تمريرة الصوت الأولى، وتطابق الخطة بالعدد
    ثم بالنص (المراجع قد يعدّل السيناريو في المرحلة 2)، ويسند النموذج، ويقرر المدقّق القطعي، وتُنزَّل النوافذ المقبولة.
    كل جملة لا تنال لقطة تبقى بالصورة المتحركة. يعيد {فهرس المشهد: [{a, b, clip, cexpr}]} ويملأ broll["result"] (render_broll)
    وbroll["channels"] (قنوات اللقطات المركَّبة فعلًا للخاتمة)."""
    t = cfg.path("reel.render.texts")
    rcfg = cfg.path("reel.render")
    reasons = t.get("broll_reasons", {})
    result: list[dict] = broll.setdefault("result", [])
    broll["channels"] = []
    by_scene: dict[int, dict[int, dict]] = {}
    for e in plan:
        try:
            by_scene.setdefault(int(e["scene"]), {})[int(e["sentence"])] = e
        except (TypeError, ValueError, KeyError):
            continue
    recs: list[dict] = []
    text_changed = False
    n = 0
    for i in nar_idx:
        parts = speech_cache[i][1]
        texts = tts.split_sentences(script["scenes"][i].get("text", ""))
        entries = by_scene.get(i, {})
        count_ok = len(entries) == len(parts) == len(texts)
        if not count_ok:
            notes.append(t["comment_broll_count"].format(scene=i))
        cursor = 0.0
        for k, (_, dur) in enumerate(parts):
            n += 1
            a = 0.0 if k == 0 else lead + cursor
            cursor += dur
            rec = {"n": n, "scene": i, "sentence": k, "a": a, "b": lead + cursor, "visual": "", "text": texts[k] if k < len(texts) else "",
                   "reason": None}
            e = entries.get(k)
            if (i, k) in (skip or set()):
                # خريطة رُسمت لهذه الجملة: لا لقطة ولا احتياط لها، وتُسجَّل خريطةً لا صورة
                rec["reason"] = "map"
            elif (i, k) in (figures or set()):
                # صورة الشخص الذي تسمّيه الجملة (22/11): لا لقطة ولا احتياط لها، وتُسجَّل صورةً لا لقطة
                rec["reason"] = "figure"
            elif not count_ok:
                rec["reason"] = "count"
            elif e is None or _plain(e.get("text")) != _plain(rec["text"]):
                rec["reason"] = "text"
                text_changed = True
            else:
                rec["visual"] = str(e.get("visual") or "").strip()
                if not rec["visual"]:
                    rec["reason"] = "no_visual"
            recs.append(rec)
    if text_changed:
        notes.append(t["comment_broll_text"])
    needy = [{"n": r["n"], "dur": r["b"] - r["a"], "visual": r["visual"], "text": r["text"]} for r in recs if not r["reason"]]
    chains = broll.get("chains") or []
    acc: dict[int, dict] = {}
    rej: dict[int, str] = {}
    if needy and not chains:
        rej = {x["n"]: "no_chains" for x in needy}
    if needy and chains:
        try:
            raw = deps.assign_broll(needy, chains, cfg) or []
            broll["assign"] = raw   # الردّ الخام يُحفظ للمراجعة: بدونه لا يُعرف ما الذي رُفض (Issue #1462)
            acc, rej = reel_broll.resolve(raw, needy, chains, broll.get("hook"))
        except Exception as exc:  # noqa: BLE001 -- الإسناد تحسين: الجمل كلها بالصورة
            log.warning("تعذّر إسناد لقطات الحدث: %s", reel_clips.scrub_text(str(exc))[:150])
            rej = {x["n"]: "no_match" for x in needy}
    # احتياط اللقطة قبل الصورة (Issue #1644، Q2): كل جملة بقيت بالصورة لسبب غير no_visual، وبطاقة السؤال والسياق التحليلي، تُسند إليها
    # سلسلة relevant لم تُستعمل (نفس المدقّق: الطول والتداخل). لا سلسلة تصلح ← الصورة كما كانت
    if chains:
        left = [{"n": r["n"], "dur": r["b"] - r["a"]} for r in recs
                if r["n"] not in acc and r["reason"] not in ("map", "figure")
                and (r["reason"] != "no_visual" or script["scenes"][r["scene"]].get("role") == "question"
                     or (context_fallback and script["scenes"][r["scene"]].get("role") == "context"))]
        if left:
            acc.update(reel_broll.fallback(left, chains, list(acc.values()), broll.get("hook")))
    out: dict[int, list[dict]] = {}
    used_channels: list[str] = []
    n_fallback = 0
    for r in recs:
        entry = {"scene": r["scene"], "sentence": r["sentence"]}
        w = acc.get(r["n"])
        if w is not None:
            clip = None
            try:
                clip = _download_with_retries(deps, rcfg, w["video_id"], int(math.floor(w["start"])), int(math.ceil(w["end"])),
                                              tmp / f"broll_{r['n']}.mp4")
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر تنزيل لقطة الحدث %s: %s", w["video_id"], reel_clips.scrub_text(str(exc))[:120])
            if clip is None:
                notes.append(t["comment_broll_failed"].format(n=r["n"], channel=w.get("channel", "")))
                r["reason"] = "download"
            else:
                # النافذة نفسها (فيديوها وثانيتاها وسلسلتها) تُحمل مع الملف: شريط الخلفية (خ1) يبني منها قطعته ويُكملها من سلسلتها
                out.setdefault(r["scene"], []).append({"a": r["a"], "b": r["b"], "clip": clip,
                                                       "cexpr": _hook_crop(clip, cfg, deps, None, video_id=w["video_id"],
                                                                           channel=w.get("channel", ""), notes=notes),
                                                       "sentence": r["sentence"], "win": dict(w), "wstart": int(math.floor(w["start"]))})
                entry.update({"video_id": w["video_id"], "start": w["start"], "end": w["end"],
                              "channel": w.get("channel", ""), "desc": w.get("desc", "")})
                if w.get("fallback"):
                    entry["fallback"] = True
                    n_fallback += 1
                used_channels.append(w.get("channel", ""))
        else:
            r["reason"] = r["reason"] or rej.get(r["n"]) or "no_match"
        if r["reason"] == "map":
            entry["map"] = True
        elif r["reason"] == "figure":
            entry["figure"] = True
        elif "video_id" not in entry:
            entry["photo"] = reasons.get(r["reason"], r["reason"])
        result.append(entry)
    total, used = len(recs), len(used_channels)
    mapped = sum(1 for r in recs if r["reason"] in ("map", "figure"))
    if recs and not chains:
        videos = (broll.get("scan") or {}).get("videos") or {}
        notes.append(t["comment_broll_scan"].format(
            s=sum(v.get("classified", 0) for v in videos.values()), n=len(videos),
            f=sum(v.get("footage_relevant", 0) + v.get("footage_other", 0) for v in videos.values()),
            min=int(cfg.path("reel.broll.min_seconds", 3))))
    if recs:
        counts = Counter(c for c in used_channels if c)
        names = f" ({'، '.join(f'{c} ×{k}' for c, k in counts.items())})" if counts else ""
        fb = t["comment_broll_fallback_part"].format(k=n_fallback) if n_fallback else ""
        notes.append(t["comment_broll"].format(used=used, total=total, fallback=fb, channels=names, photo=total - used - mapped))
    broll["channels"] = list(dict.fromkeys(c for c in used_channels if c))
    return out


def _band_notes(script: dict, clips: dict, cfg, notes: list) -> None:
    """سطر تنبيه لكل مقطع سيُعرض بلا بطاقة تعريف إطلاقًا: غير موثَّق (فلا اسم ولا صفة) وقناته لا تُذكر (مقطع سياق ليس حصريًا أو
    ظهور خارجي)، فيرى المشاهد وجهًا بلا شيء. ريل 1913: لم يُعرف ذلك إلا بعد النشر، فالصمت هنا أسوأ من التنبيه. لا يمنع
    التركيب: الحل في الاسم (_accept_actor_name) وهذا شبكة لما لم يُسمَّ لسبب آخر."""
    t = cfg.path("reel.render.texts")
    for i, scene in enumerate(script["scenes"]):
        if i not in clips or scene.get("kind") not in reel_script.CLIP_KINDS:
            continue
        if scene.get("speaker_verified") and scene.get("speaker_name"):
            continue
        if (relay_view(scene).get("channel_display") or "").strip():
            continue
        line = t["comment_no_band"].format(channel=scene.get("channel_display", ""))
        if line not in notes:
            notes.append(line)


def uniform_text_cfg(script: dict, cfg, notes: list | None = None):
    """نسخة من الإعداد بحجم خط واحد لنصوص الريل الكبيرة كلها (قضية 2020، طلب صاحب المشروع: «حجم النص بنفس الحجم على كامل الفيديو
    في الهوك والسياق والتحليل والختام»). الحجم = أصغر ما يسعه كلٌّ من عنوان الهوك وبطاقات الأسئلة وسؤال الختام بقاعدة word_layout
    نفسها، ويُفرض على sizes.hook وquestion وnarration بداية وأدنى؛ الراوي يُقسَّم مقاطع إن لم يسعه كما كان. مطفأ أو لا نص ← الإعداد
    كما هو."""
    import copy
    if not (cfg.path("reel.render.uniform_text") or {}).get("enabled", False):
        return cfg
    sizes: list[int] = []
    try:
        title = " ".join(str(script.get("title") or "").split())
        if title:
            sizes.append(int(word_layout(cfg, title, _hook_text_top(cfg))["font"].size))
        for sc in script.get("scenes") or []:
            if sc.get("kind") == "narration" and sc.get("role") == "question" and (sc.get("text") or "").strip():
                sizes.append(int(word_layout(cfg, " ".join(sc["text"].split()), int(cfg.path("reel.render.qcard.text_top")),
                                             "question")["font"].size))
            elif sc.get("kind") == "question" and (sc.get("text") or "").strip():
                q = closing_question_text(" ".join(sc["text"].split()), cfg)
                sizes.append(int(word_layout(cfg, q, int(cfg.path("reel.render.closing.text_top")), "question")["font"].size))
    except Exception as exc:  # noqa: BLE001 -- توحيد الحجم تحسين: كل نص بحجمه كما كان
        log.warning("تعذّر توحيد حجم نصوص الريل: %s", str(exc)[:150])
        return cfg
    if not sizes:
        return cfg
    size = min(sizes)
    out = copy.deepcopy(cfg)
    for key in (out["reel"]["render"].get("uniform_text") or {}).get("keys") or ["hook", "question", "narration"]:
        out["reel"]["render"]["sizes"][key] = [size, size]
    return out


def _assemble(script: dict, clips: dict, cfg, deps: Deps, tmp: Path, voice: str, bg: dict | None = None,
              credit: str = "", speakers: dict | None = None, notes: list | None = None, draft: dict | None = None,
              crops: dict | None = None, broll: dict | None = None,
              sources_out: list | None = None, dropped: list | None = None,
              pre_entries: list | None = None, meta: dict | None = None) -> tuple[list[Path], list[str], list[float]]:
    cfg = reel_cinema_window.profile(cfg)
    cinematic = bool(cfg.path("reel.render.cinematic.enabled"))
    if cinematic and bg and bg.get("canvas"):
        atlas = reel_sequence.atlas(script.get("title") or "", cfg)
        bg = dict(bg, wide=atlas, wide_cx=atlas.width / 2)
    cfg = uniform_text_cfg(script, cfg, notes)
    rcfg = cfg.path("reel.render")
    lead = transition_seconds(cfg)
    stage_mark("speakers")
    clips, dead_scenes = _prune_mismatched(script, clips, cfg, deps, speakers if speakers is not None else {},
                                           notes if notes is not None else [], dropped if dropped is not None else [], meta)
    if (draft and draft.get("meta_topic_id") and not draft.get("allow_audio_only_analysis")
            and cfg.path("youtube.meta_topics.qa.visual_selection", False)):
        analysis = [i for i, scene in enumerate(script["scenes"]) if i in clips
                    and scene.get("kind") == "clip" and scene.get("role") != "context"]
        if analysis and all(clips[i].get("audio_only") for i in analysis):
            raise RuntimeError("كل الإجابات التحليلية الباقية صوت فقط. ارجع لاختيار الإجابات أو اعتمد الاستثناء هناك.")
    # ريل 1647a40f7337 (28/11): مقطع سياق سقط فبقي تمهيده يُقرأ بلا مقطع بعده؛ كلام السياق يُعاد على المقاطع الباقية قبل أي صوت
    from . import reel_context
    dead_scenes = set(dead_scenes) | reel_context.rebuild(script, clips, cfg, notes if notes is not None else [], meta)
    _band_notes(script, clips, cfg, notes if notes is not None else [])
    names = list(dict.fromkeys(s.get("channel_display", "") for i, s in enumerate(script["scenes"])
                               if i in clips and s.get("channel_display")))
    # قناة لقطة الهوك تُنسب في الختام إن لم تكن فيه (Issue #1440)
    hook_channel = ((draft or {}).get("hook_video") or {}).get("channel") if isinstance((draft or {}).get("hook_video"), dict) else None
    if hook_channel and hook_channel.casefold() not in (n.casefold() for n in names):
        names.append(hook_channel)
    scene_files: list[Path] = []
    kinds: list[str] = []
    durs: list[float] = []
    # مشهد title_card هوك يتقدّم إلى أول الريل ثم cold_open_clip ثم الباقي بترتيبه (Issue #1429)؛ الفهرس الأصلي يبقى لمفاتيح clips
    order = [x for x in enumerate(script["scenes"]) if x[0] not in dead_scenes]
    hooks = [x for x in order if x[1].get("kind") == "title_card"][:1]
    hook_idx = hooks[0][0] if hooks else None
    order = hooks + [x for x in order if x[0] != hook_idx]
    deps.speech_context = (reel_spoken.neighbours(script, order, cfg)
                           if (draft or {}).get("editorial_date") and cfg.path("reel.tts.elevenlabs.sentence_context")
                           else {})
    # لوحات إجابات السؤال (P2c-1، سيناريو v2 وحده): مقاطع q الواحد مشهد واحد؛ كل فهرس مقطع في run يُتخطى ما عدا أول الحاضرين
    groups = _panel_groups(order, script, clips)
    panel_skip = {i for run in _iter_runs(order) for i in run} if reel_script.is_v2(script) else set()
    nar_t = 0.0       # زمن مشاهد الراوي التراكمي: بداية خلفيتها المتحركة (الانتقال يأكل lead من كل مشهد)
    nar_bg: Path | None = None
    nar_plan: dict | None = None
    speech_cache: dict[int, tuple[Path, list[tuple[str, float]]]] = {}
    nar_idx = [i for i, sc in order if i != hook_idx and sc.get("kind") == "narration"]
    # الخلفية المتصلة (20/11): مصدر واحد يأخذ منه كل مشهد عند زمنه في الريل المضموم (g)؛ الصورة تتحرك ذهابًا وإيابًا فلا تحتاج مدة الراوي
    cont = continuous_bg(cfg) and bg is not None
    if cont:
        for i in nar_idx:
            speech_cache[i] = _speech(script["scenes"][i].get("text", ""), voice, cfg, deps, tmp, f"s{i:02d}")
        wide, wcx = _wide_of(bg)
        nar_plan = pingpong_plan(cfg, wide.size[0], wide.size[1], wcx)
        nar_bg = _pan_background(wide, nar_plan, tmp, "nar_bg.png")
    elif bg is not None and nar_idx:
        # تمريرة أولى لأصوات الراوي: خطة الحركة تحتاج مدة الراوي الكلية T قبل رسم أي مشهد، والحلقة تعيد استعمال الأصوات نفسها
        # فلا يُوَلَّد صوت جملة مرتين. الانتقال يأكل lead من كل مشهد بعد الأول (Issue #1447، متابعة R5d1)
        for i in nar_idx:
            speech_cache[i] = _speech(script["scenes"][i].get("text", ""), voice, cfg, deps, tmp, f"s{i:02d}")
        # بطاقة السؤال تزيد qcard.tail على مدة مشهدها فتدخل في المدة الكلية كي لا تتجمد الحركة قبل نهاية الراوي (P2b)
        qtail = float(cfg.path("reel.render.qcard.tail"))
        # لوحة إجابة واحدة (n = 1) تتحرك فوق الخلفية نفسها فمدتها تدخل هنا أيضًا (P2c-1)
        single = [clips[g[0]]["seconds"] for g in groups.values() if len(g) == 1]
        total_nar = sum(scene_seconds(sum(d for _, d in speech_cache[i][1]),
                                      speech_tail(cfg, qtail if script["scenes"][i].get("role") == "question" else 0.0), lead)
                        for i in nar_idx) + sum(single) - lead * (len(nar_idx) + len(single) - 1)
        wide, wcx = _wide_of(bg)
        nar_plan = pan_plan(cfg, "narration_bg", wide.size[0], wide.size[1], total_nar, wcx)
        nar_bg = _pan_background(wide, nar_plan, tmp, "nar_bg.png")
    scene_broll: dict[int, list[dict]] = {}
    plan = (draft or {}).get("broll_plan")
    # الخرائط قبل لقطات الحدث: الجملة التي نالت خريطة لا تُسند إليها لقطة (محتوى أصلي يغلب لقطات القنوات)، وتعمل ولو لم توجد
    # لقطات أصلًا (لا مرشّحي هوك ولا بروكسي)
    scene_maps: dict[int, list[dict]] = {}
    map_results: list = []
    if plan and nar_bg is not None:
        stage_mark("maps")
        scene_maps = _prepare_maps(script, nar_idx, speech_cache, plan, cfg, deps, tmp, lead,
                                   notes if notes is not None else [], map_results)
        if meta is not None and map_results:
            meta["maps"] = map_results
    mapped = {(e["scene"], e["sentence"]) for e in map_results if e.get("map")}
    # صورة الشخص بعد الخرائط (الخريطة تغلب في جملة تسمّي مكانًا وشخصًا) وقبل لقطات الحدث: الجملة التي تسمّي شخصًا تُظهره هو
    scene_figs: dict[int, list[dict]] = {}
    fig_results: list = []
    # أشخاص الكاريكاتير يتبعون الراوي (قضية 2013): جملة يظهر فيها رسم الشخص لا تأخذ صورته من الويب أيضًا
    from . import reel_cartoon
    cast_plan = _cast_plan(script, nar_idx, reel_cartoon.cast_pieces(draft or {}, cfg), cfg)
    if cast_plan and (reel_cartoon.ccfg(cfg).get("cast") or {}).get("hook_boxes", False):
        # الشخص في السياق بحجمه وموضعه في الهوك (قضية 2020)؛ قائل الاقتباس ليس في الهوك فيبقى صفًّا تحت نصه
        try:
            boxes = hook_cast_boxes(cfg, script.get("title") or "", reel_cartoon.usable(draft or {}, cfg) or [])
        except Exception as exc:  # noqa: BLE001 -- المواضع تحسين: الصف تحت النص كما كان
            log.warning("تعذّر حساب مواضع أشخاص الهوك: %s", str(exc)[:150])
            boxes = {}
        cast_plan = {key: [dict(p, box=boxes[str(p["file"])]) if str(p["file"]) in boxes else p for p in lst]
                     for key, lst in cast_plan.items()}
    if cast_plan and notes is not None:
        names_cast = list(dict.fromkeys(p["person_ar"] for lst in cast_plan.values() for p in lst))
        notes.append(cfg.path("reel.render.texts.comment_cast").format(n=len(cast_plan), people="، ".join(names_cast)))
    if nar_bg is not None and nar_idx:
        stage_mark("figures")
        scene_figs = _prepare_figures(script, nar_idx, speech_cache, plan or [], clips, cfg, deps, tmp, lead,
                                      notes if notes is not None else [], fig_results, mapped | set(cast_plan))
        if meta is not None and fig_results:
            meta["figures"] = fig_results
    figured = {(i, e["sentence"]) for i, lst in scene_figs.items() for e in lst}
    if broll is not None and plan and nar_bg is not None and deps.assign_broll is not None:
        scene_broll = _prepare_broll(script, nar_idx, speech_cache, plan, broll, cfg, deps, tmp, lead,
                                     notes if notes is not None else [], skip=mapped, figures=figured,
                                     context_fallback=bool((draft or {}).get("editorial_date")))
        # قنوات اللقطات المركَّبة تُنسب في الخاتمة مع قناة الهوك
        for ch in broll.get("channels", []):
            if ch.casefold() not in (n.casefold() for n in names):
                names.append(ch)
    if groups and cfg.path("reel.render.cinematic.enabled") and not budget_over(cfg, "maps", notes):
        guests = {i: clips[i] for group in groups.values() if not _tile_intro(len(group), cfg) for i in group
                  if not script["scenes"][i].get("echo")}
        reel_cinematic.direct(script, guests, scene_broll, cfg, deps, tmp, notes, meta,
                              quote_word_times, panel_layout(1, cfg)["frame"])
    track_ctx: dict = {}
    if cont:
        track = None
        if cfg.path("reel.render.bg_track.enabled", False):
            track = _continuous_track(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, broll, nar_bg,
                                      nar_plan, draft or {}, cfg, deps, tmp, lead, notes if notes is not None else [], meta)
        if track is not None:
            nar_plan = {**nar_plan, "track": track}
            for ch in (meta or {}).get("bg_track_channels", []):
                if ch.casefold() not in (n.casefold() for n in names):
                    names.append(ch)
        elif notes is not None:
            notes.append(cfg.path("reel.render.texts.comment_bg_continuous_image"))
        # لا لقطة فوق جملة: اللقطات المسندة صارت جزءًا من الفيديو الواحد، أو لا فيديو فالصورة وحدها (لقطة فوقها تبدّل الخلفية)
        scene_broll = {}
    elif nar_plan is not None and nar_bg is not None and cfg.path("reel.render.bg_track.enabled", False):
        # شريط خلفية واحد (خ1): يُبنى من اللقطات المسندة قبل دمج الخرائط (الخرائط تبقى طبقة فوق التظليل في مشهدها)
        track = _bg_track(order, script, hook_idx, panel_skip, groups, clips, speech_cache, scene_broll, broll, nar_bg, nar_plan,
                          cfg, deps, tmp, lead, notes if notes is not None else [], meta, track_ctx)
        if track is not None:
            nar_plan = {**nar_plan, "track": track}
            scene_broll = {}
            for ch in (meta or {}).get("bg_track_channels", []):
                if ch.casefold() not in (n.casefold() for n in names):
                    names.append(ch)
    # صور الأشخاص كالخرائط تُدمج بعد شريط الخلفية: طبقة فوقه في زمن جملتها (تحت التظليل) لا جزء منه
    for i, lst_figs in scene_figs.items():
        scene_broll.setdefault(i, []).extend(lst_figs)
    for i, lst_maps in scene_maps.items():
        scene_broll.setdefault(i, []).extend(lst_maps)
    channels = "، ".join(names)
    # سطر «المقاطع من» نفسه يُحفظ لقضية المراجعة النهائية (Issue #1469، R4a) كي يطابق نصّ المنشور ما في الخاتمة
    if sources_out is not None:
        sources_out.append(channels)
    hook_info: dict = {"pre_entries": pre_entries}
    absorbed: set[int] = set()     # مشهد outro يدخل مشهد closing الموحَّد مع السؤال الذي قبله (Issue #1602)
    cont_bg = (nar_bg, nar_plan) if cont and nar_bg is not None and nar_plan is not None else None
    for pos, (i, scene) in enumerate(order):
        kind, out = scene.get("kind"), tmp / f"scene_{i:02d}.mp4"
        if i in absorbed:
            continue
        # بداية المشهد في الريل المضموم: كل انتقال يأكل lead (كما يحسب _join)، فالمشهدان المتجاوران يأخذان الخلفية نفسها في التلاشي
        g = sum(durs) - _overlap([*kinds, "panel" if i in groups else kind], cfg)
        if cont_bg is not None:
            nar_t = g
        stage_mark("scene", f"{i} {kind}")
        if i == hook_idx:
            kind, dur = "hook", None
            # هوك المواجهة بورق الكوتشينة (8/11) يغلب الهوك القديم متى صلح؛ None أو عطل ← الهوك القديم كما كان
            if reel_clash.enabled(cfg) and isinstance((draft or {}).get("hook_clash"), dict):
                try:
                    dur = reel_clash.render_scene(i, scene, script, draft or {}, clips, cfg, deps, tmp, out,
                                                  notes if notes is not None else [], voice, crops, hook_info)
                except Exception as exc:  # noqa: BLE001
                    log.warning("تعذّر تركيب هوك المواجهة فالهوك القديم: %s", reel_clips.scrub_text(str(exc))[:150])
                    if notes is not None and cfg.path("reel.render.texts.comment_clash_failed"):
                        notes.append(cfg.path("reel.render.texts.comment_clash_failed"))
                    dur = None
                if dur is not None:
                    kind = "clash"
            if dur is None:
                dur = _hook_scene(i, scene, script, draft or {}, bg, voice, cfg, deps, tmp, out,
                                  notes if notes is not None else [], crops, hook_info, cont_bg=cont_bg)
        elif kind == "question" and pos + 1 < len(order) and order[pos + 1][1].get("kind") == "outro":
            absorbed.add(order[pos + 1][0])
            kind = "closing"
            dur = _closing_scene(i, scene, channels, credit, hook_info, draft or {}, voice, cfg, deps, tmp, out,
                                 notes if notes is not None else [], crops, lead, track_ctx, cont_bg=cont_bg, bg_start=g)
        elif i in panel_skip:
            if i not in groups:
                continue
            kind = "panel"
            members = [(j, script["scenes"][j]) for j in groups[i]]
            # الإجابة الأم وصداها (23/11): تتابعها يُحسب من الكلمات المسموعة، وما لا يُحسب يُركَّب لوحةً كما كان
            seq = None
            ediag: dict = {}
            try:
                seq = echo_sequence(members, clips, cfg, ediag)
            except Exception as exc:  # noqa: BLE001 -- الصدى تحسين: بلاه اللوحة كما كانت
                log.warning("تعذّر حساب تتابع الأم وصداها: %s", str(exc)[:150])
                ediag["reason"] = "error"
            # قضية 2027: صدى أُعدّ في السيناريو ولم يُعرض كان يمرّ بلا أثر فبدا للمراجع لوحةً عادية بلا سبب
            ttx = cfg.path("reel.render.texts")
            if notes is not None and any((sc.get("echo") or {}).get("role") in ("primary", "opposing") for _, sc in members):
                if not seq and ediag.get("reason"):
                    notes.append(ttx.get("comment_echo_failed", "⚠️ لم يُعرض الصدى: {reason}").format(
                        reason=(ttx.get("echo_fail_reasons") or {}).get(ediag["reason"], ediag["reason"])))
                elif seq and ediag.get("unheard_ideas"):
                    notes.append(ttx.get("comment_echo_unheard", "⚠️ فكرة للأم لم تُسمع حدودها فعُرضت بلا صداها: {n}").format(
                        n=len(ediag["unheard_ideas"])))
            if seq:
                on_bg = bg is not None and nar_plan is not None
                dur = _echo_scene(seq, members, clips, out, cfg, deps, tmp, speakers if speakers is not None else {},
                                  notes if notes is not None else [], nar_bg if on_bg else None,
                                  nar_plan if on_bg else None, nar_t)
            else:
                on_bg = (len(members) == 1 or not panel_tiles(cfg)) and bg is not None and nar_plan is not None
                # نقطة الضوء الأولى تنطلق من آخر كلمة في بطاقة السؤال التي سبقت اللوحة (reel_spark)
                if reel_spark.spark_cfg(cfg) and members[0][0] in clips:
                    qcard = next((sc for sc in script["scenes"] if sc.get("kind") == "narration" and sc.get("role") == "question"
                                  and sc.get("q") == members[0][1].get("q")), None)
                    if qcard:
                        try:
                            clips[members[0][0]]["spark_from"] = reel_spark.text_end(
                                cfg, qcard.get("text", ""), int(cfg.path("reel.render.qcard.text_top")), "question")
                        except Exception as exc:  # noqa: BLE001 -- بلا موضع تنطلق من مركز النافذة
                            log.warning("تعذّر حساب آخر كلمة في بطاقة السؤال: %s", str(exc)[:120])
                dur = _panel_scene(members, clips, out, cfg, deps, tmp, speakers if speakers is not None else {},
                                   notes if notes is not None else [], nar_bg if on_bg else None, nar_plan if on_bg else None, nar_t,
                                   **_progress_kw(question_progress(script, groups, members[0][1].get("q"))))
                if cinematic:
                    offset = reel_script.panel_intro(cfg) if _tile_intro(len(members), cfg) else 0.
                    reel_sequence.assign(members, clips, len(scene_files), offset)
                if on_bg:
                    background_duration = dur
                    if (len(members) > 1 and cfg.path("reel.render.panel.segment_members")
                            and _panel_blink_frames(cfg)):
                        background_duration = sum(float(clips[i]["seconds"]) for i, _ in members)
                    nar_t += background_duration - lead
        elif kind in reel_script.CLIP_KINDS:
            if i not in clips:
                continue
            overlays, qframes = _clip_layers(i, scene, clips[i], cfg, deps, tmp, speakers if speakers is not None else {},
                                             notes if notes is not None else [])
            dur = _clip_scene(clips[i], overlays, out, cfg, deps, scene, notes, qframes=qframes)
        elif kind == "outro":
            png = _save(frame_outro(cfg, channels, credit=credit) if credit else frame_outro(cfg, channels),
                        tmp / f"outro_{i}.png")
            dur = _still_scene(png, float(rcfg["outro_seconds"]), out, cfg, deps)
        elif kind in ("narration", "question"):
            if cinematic and meta is not None:
                for shot in scene_broll.get(i, []):
                    visual = "figure" if shot.get("figure") else "map" if shot.get("over_shade") else "footage"
                    meta.setdefault("visual_marks", []).append({
                        "slot": len(scene_files), "offset": shot["a"], "kind": visual,
                        "label": {"map": "خريطة السياق", "figure": "صورة الشخصية", "footage": "مشاهد الحدث"}[visual]})
            audio, parts = speech_cache.get(i) or _speech(scene.get("text", ""), voice, cfg, deps, tmp, f"s{i:02d}")
            if kind == "narration" and scene.get("role") == "question":
                # بطاقة سؤال سيناريو v2 (Issue #1613، P2b): تحتل مكان مشهد الراوي في تيار الخلفية وتقدّم nar_t بمدتها
                on_bg = bg is not None and nar_plan is not None
                dur = _qcard_scene(i, scene, audio, parts, out, cfg, deps, tmp, lead, nar_bg if on_bg else None, nar_plan, nar_t,
                                   scene_broll.get(i))
                if on_bg:
                    nar_t += dur - lead
                scene_files.append(out)
                kinds.append(kind)
                durs.append(dur)
                continue
            if kind == "narration":
                frames = _narration_frames(parts, i, cfg, tmp, lead, bg,
                                           {e["sentence"] for e in scene_maps.get(i, [])},
                                           cast={k: v for (ii, k), v in cast_plan.items() if ii == i}
                                           if len(parts) == len(tts.split_sentences(scene.get("text", ""))) else None,
                                           end_reserve=transition_seconds(cfg))
                tail = speech_tail(cfg, 0.0)
                if bg is not None and nar_plan is not None:
                    dur = _timed_scene(frames, audio, out, cfg, deps, tmp, tail, lead, bg_png=nar_bg, bg_start=nar_t,
                                       bg_pan=_pan_of(nar_plan), broll=scene_broll.get(i),
                                       bg_track=nar_plan.get("track"))
                    nar_t += dur - lead
                    scene_files.append(out)
                    kinds.append(kind)
                    durs.append(dur)
                    continue
            else:
                png = _save(frame_question(cfg, tts.strip_tashkeel(scene.get("text", ""))), tmp / f"q_{i}.png")
                frames = [(png, sum(d for _, d in parts))]
                tail = float(rcfg["question_tail_seconds"])
            dur = _timed_scene(frames, audio, out, cfg, deps, tmp, tail, lead)
        else:
            continue
        if (meta is not None and scene.get("kind") == "clip" and scene.get("role") != "context"
                and "analysis_slot" not in meta):
            intro = 0.0
            if (kind == "panel" and not seq and len(members) > 1 and not on_bg
                    and not cfg.path("reel.render.cinematic.enabled")):
                intro = float(cfg.path("reel.render.panel.intro", 0))
            meta["analysis_slot"] = (len(scene_files), intro)
        scene_files.append(out)
        kinds.append(kind)
        durs.append(dur)
    return scene_files, kinds, durs


def _unify_scenes(scene_files: list[Path], durs: list[float], cfg, deps: Deps, tmp: Path,
                  report: list | None = None) -> tuple[list[Path], list[float]]:
    """يوحّد طول صورة كل مشهد وصوته (Issue #1436): مقطع صوته أطول من صورته كان يضع offset الانتقال التالي بعد نهاية الصورة
    فيتوقف الفيديو ويضيع كل ما بعده. يُعاد ترميز المسار الأقصر وحده، والمتساويان لا يُلمسان. المدة الموحَّدة = الأطول.
    تشغيلة 178: مدة الصورة في بيانات الملف قد تزيد على إطاراته الحقيقية (فجوة أو صورة بلا إطارات بعد نقطة)، فبدت متساوية مع
    الصوت ووقف xfade عند آخر إطار حقيقي فخرج الريل 107 ث بدل 192. مع reel.render.unify.real_frames تُعدّ الإطارات، وصورة أقصر
    فعلًا تُعاد بإطارات متصلة (fps يملأ الفجوات وtpad يمدّ الآخر)، وصورة بلا إطار تصير لون العلامة بطول الصوت. report يُملأ بالقياس."""
    rcfg = cfg.path("reel.render")
    ucfg = rcfg.get("unify") or {}
    gap_tol = float(ucfg.get("real_frames_tol", 0.3))
    fps = rcfg.get("fps", 30)
    out_files, unified = [], []
    for k, (f, d) in enumerate(zip(scene_files, durs)):
        v, a = deps.stream_durations(f)
        if not v or not a:
            # قياس المسارين تعذّر: مدة الحاوية المقيسة هي الأقرب، وإلا المحسوبة
            v = a = float(deps.probe(f) or d)
        real = deps.video_seconds(f) if ucfg.get("real_frames") and deps.video_seconds is not None else None
        row = {"scene": k, "video": round(float(v), 2), "audio": round(float(a), 2)}
        if real is not None:
            row["frames_seconds"] = round(float(real), 2)
        fixed = Path(f)
        if real is not None and float(v) - float(real) > gap_tol:
            target = max(float(a), float(v))
            fixed = tmp / f"fix{k}.mp4"
            if real <= 0:
                color = cfg.path("brand.primary_color").lstrip("#")
                deps.run(_base("-f", "lavfi", "-i", f"color=c=0x{color}:s={rcfg['width']}x{rcfg['height']}:r={fps}:d={_fmt(target)}",
                               "-i", str(f), "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
                               "-preset", str(rcfg.get("preset", "veryfast")), "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p",
                               "-c:a", "copy", "-t", _fmt(target), str(fixed)))
            else:
                deps.run(_base("-i", str(f), "-vf", f"fps={fps},tpad=stop_mode=clone:stop_duration={_fmt(target)}",
                               "-t", _fmt(target), "-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")),
                               "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", "-c:a", "copy", str(fixed)))
            log.warning("مشهد %s: صورته %.1f ث في البيانات و%.1f ث بإطاراتها — أُعيد ترميزها بطول %.1f ث", k, v, real, target)
            row["fixed"] = "no_frames" if real <= 0 else "frames"
            v = target
            plan = scene_fix_plan(float(v), float(a))
            if plan["pad_audio"] > 0:
                src = fixed
                fixed = tmp / f"fix{k}a.mp4"
                deps.run(_base("-i", str(src), "-af", f"apad=whole_dur={_fmt(float(v))}", "-c:v", "copy",
                               "-c:a", "aac", "-b:a", "128k", "-ar", str(rcfg.get("audio_rate", 48000)), "-ac", "2", str(fixed)))
        else:
            plan = scene_fix_plan(float(v), float(a))
            if plan["pad_video"] > 0:
                fixed = tmp / f"fix{k}.mp4"
                deps.run(_base("-i", str(f), "-vf", f"tpad=stop_mode=clone:stop_duration={_fmt(plan['pad_video'])}",
                               "-c:v", "libx264", "-preset", str(rcfg.get("preset", "veryfast")), "-crf", str(rcfg.get("crf", 22)),
                               "-pix_fmt", "yuv420p", "-c:a", "copy", str(fixed)))
            elif plan["pad_audio"] > 0:
                fixed = tmp / f"fix{k}.mp4"
                deps.run(_base("-i", str(f), "-af", f"apad=whole_dur={_fmt(float(v))}", "-c:v", "copy",
                               "-c:a", "aac", "-b:a", "128k", "-ar", str(rcfg.get("audio_rate", 48000)), "-ac", "2", str(fixed)))
        if report is not None:
            report.append(row)
        out_files.append(fixed)
        unified.append(max(float(v), float(a)))
    return out_files, unified


def _join_normalized(scene_files: list[Path], durations: list[float], cfg, deps: Deps, tmp: Path, joined: Path) -> None:
    """يبدأ كل مشهد من الصفر بترميز موحّد، ثم يجمع الملفات بقطعات مباشرة."""
    rcfg = cfg.path("reel.render")
    fps = rcfg.get("fps", 30)
    rate = rcfg.get("audio_rate", 48000)
    with tempfile.TemporaryDirectory(prefix="join_", dir=tmp) as work:
        root = Path(work)
        entries = []
        for k, (scene, expected) in enumerate(zip(scene_files, durations)):
            segment = root / f"{k:04d}.mp4"
            deps.run(_base("-xerror", "-i", str(scene), "-map", "0:v:0", "-map", "0:a:0",
                           "-vf", f"setpts=PTS-STARTPTS,fps={fps},setsar=1",
                           "-af", f"asetpts=PTS-STARTPTS,aresample={rate}:async=1:first_pts=0",
                           *_enc(rcfg), str(segment)))
            if (short := _joined_short(segment, expected, cfg, deps)) is not None:
                raise reel_quality.ReelQualityError(
                    f"المشهد {k} بعد توحيد التوقيت أقصر من المتوقع: {short:.1f} ث بدل {expected:.1f} ث")
            entries.append(f"file '{segment.name}'\n")
        manifest = root / "scenes.txt"
        manifest.write_text("".join(entries), encoding="utf-8")
        deps.run(_base("-f", "concat", "-i", str(manifest), "-map", "0:v:0", "-map", "0:a:0",
                       "-c", "copy", str(joined)))


def _require_join_duration(joined: Path, info: dict, cfg, deps: Deps) -> None:
    expected = info["expected"]
    if (short := _joined_short(joined, expected, cfg, deps)) is not None:
        detail = _short_detail(joined, info, deps)
        raise reel_quality.ReelQualityError(f"الضمّ أقصر من المتوقع: {short:.1f} ث بدل {expected:.1f} ث — {detail}")


def _overlap(kinds, cfg):
    """Limit overlap of two independently speaking guests to one video frame."""
    normal = max(0., transition_seconds(cfg))
    if not cfg.path("reel.render.cinematic.enabled"):
        return normal * max(0, len(kinds) - 1)
    frame = 1 / float(cfg.path("reel.render.fps"))
    return sum(min(normal, frame) if a == b == "panel" else normal
               for a, b in zip(kinds, kinds[1:]))


def _join(scene_files: list[Path], kinds: list[str], durs: list[float], cfg, deps: Deps, tmp: Path,
          info: dict | None = None) -> Path:
    """يضمّ ملفات المشاهد: بانتقالات xfade/acrossfade بأمر واحد، أو concat -c copy حين لا انتقال (seconds=0 أو مشهد واحد).
    الانتقال رقم k يبدأ عند مجموع مدد أول k مشهدًا ناقص k×seconds لأن كل انتقال يأكل مدته من الطول الكلي.
    المدد من _unify_scenes لا من الحاوية؛ info["expected"] يعيد المدة المتوقعة للضمّ لحارس المدة النهائي."""
    rcfg = cfg.path("reel.render")
    joined = tmp / "joined.mp4"
    secs = transition_seconds(cfg)
    if info is None:
        info = {}
    report: list = []
    scene_files, real = _unify_scenes(scene_files, durs, cfg, deps, tmp, report)
    info["scenes"] = report
    info["expected"] = sum(real) - _overlap(kinds, cfg)
    info["starts"] = [sum(real[:k]) - _overlap(kinds[:k+1], cfg) for k in range(len(real))]
    if secs <= 0 or len(scene_files) < 2:
        lst = tmp / "scenes.txt"
        lst.write_text("".join(f"file '{f}'\n" for f in scene_files), encoding="utf-8")
        deps.run(_base("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)))
        if _joined_short(joined, info["expected"], cfg, deps) is not None:
            _join_normalized(scene_files, real, cfg, deps, tmp, joined)
            _require_join_duration(joined, info, cfg, deps)
        return joined
    vparts, aparts = [], []
    curves = ":c1=qsin:c2=qsin" if cfg.path("reel.render.cinematic.enabled") else ""
    vprev, aprev = "0:v", "0:a"
    for k in range(1, len(scene_files)):
        overlap = _overlap(kinds[k-1:k+1], cfg)
        kind = _transition_kind(cfg, kinds[k])
        vparts.append(f"[{vprev}][{k}:v]xfade=transition={kind}:duration={_fmt(overlap)}:offset={_fmt(info['starts'][k])}[v{k}]")
        aparts.append(f"[{aprev}][{k}:a]acrossfade=d={_fmt(overlap)}{curves}[a{k}]")
        vprev, aprev = f"v{k}", f"a{k}"
    last = len(scene_files) - 1
    inputs = [x for f in scene_files for x in ("-i", str(f))]
    deps.run(_base(*inputs, "-filter_complex", ";".join(vparts + aparts), "-map", f"[v{last}]", "-map", f"[a{last}]",
                   *_enc(rcfg), str(joined)))
    expected = info["expected"]
    short = _joined_short(joined, expected, cfg, deps)
    if short is None:
        return joined
    # في تشغيلة 179 قصر concat بمرشح واحد أيضًا. نفصل إعادة الترميز لكل مشهد عن عملية الجمع.
    where = scene_at(short, info["starts"])
    kind = kinds[where] if where is not None and where < len(kinds) else ""
    log.warning("الضمّ بالانتقالات خرج %.1f ث بدل %.1f (وقف عند المشهد %s %s) — توحيد المشاهد ثم ضمّ بلا انتقالات",
                short, expected, where, kind)
    info.update(expected=sum(real), starts=[sum(real[:k]) for k in range(len(real))],
                join_fallback={"short": round(short, 2), "expected": round(expected, 2), "scene": where, "kind": kind})
    _join_normalized(scene_files, real, cfg, deps, tmp, joined)
    _require_join_duration(joined, info, cfg, deps)
    return joined


def _short_detail(joined: Path, join_info: dict, deps: Deps) -> str:
    """سطر تشخيص لحارس المدة: مسارا الملف المضموم (وإطاراته) ومشاهد ضُبطت أو اختلفت صورتها عن بياناتها."""
    parts = []
    try:
        v, a = deps.stream_durations(joined)
        real = deps.video_seconds(joined) if deps.video_seconds is not None else None
        parts.append(f"الضمّ: صورة {v} صوت {a}" + (f" إطارات {round(real, 1)}" if real is not None else ""))
    except Exception:  # noqa: BLE001
        pass
    odd = [r for r in join_info.get("scenes") or [] if r.get("fixed") or abs(r["video"] - r["audio"]) > 0.5]
    if odd:
        parts.append("مشاهد: " + "، ".join(f"{r['scene']} (صورة {r['video']}/صوت {r['audio']}"
                                           + (f"/إطارات {r['frames_seconds']}" if "frames_seconds" in r else "") + ")" for r in odd[:6]))
    if join_info.get("join_fallback"):
        parts.append(f"أُعيد الضمّ بلا انتقالات: {join_info['join_fallback']}")
    return " · ".join(parts) or "لا قياس"


def scene_at(t: float, starts: list[float]) -> int | None:
    """(دالة خالصة) فهرس المشهد الذي تقع فيه الثانية t من الريل المضموم."""
    k = None
    for i, s0 in enumerate(starts):
        if t + 1e-6 >= s0:
            k = i
    return k


def _joined_short(joined: Path, expected: float, cfg, deps: Deps) -> float | None:
    """أقصر مسارَي الملف المضموم بإطاراته إن نقص عن المتوقع بأكثر من duration_tolerance، وإلا None. القياس متاح للحقيقي وحده
    (reel.render.unify.check_join) فلا يتغير شيء للمزيَّفات."""
    rcfg = cfg.path("reel.render")
    if not (rcfg.get("unify") or {}).get("check_join") or deps.video_seconds is None:
        return None
    try:
        v, a = deps.stream_durations(joined)
        real = deps.video_seconds(joined)
    except Exception:  # noqa: BLE001 -- القياس تشخيص
        return None
    got = [float(x) for x in (v, a, real) if x is not None]
    if not got:
        return None
    m = min(got)
    return m if expected - m > float(rcfg.get("duration_tolerance", 1.5)) else None


def _resolve_background(path: Path, draft: dict, cfg, deps: Deps, notes: list) -> tuple[dict | None, dict]:
    """خلفية الراوي للتركيب: (الطبقة المحضَّرة أو None، reel_bg المحفوظ). manual_image يغلب reel_bg ولا يُرفض أبدًا؛
    مسودة بلا reel_bg (سيناريو قديم) تختار الآن وتُحفظ فورًا. reel_bg محفوظ يُعاد فحصه بقاعدتَي الوجه والتاريخ
    (Issue #1423): فإن سقط يُختار غيره ويُحفظ. فشل التنزيل ← None (الخلفية الكحلية) وسطر في التعليق، لا فشل تركيب."""
    stored = draft.get("reel_bg") if isinstance(draft.get("reel_bg"), dict) and draft["reel_bg"].get("kind") else None
    manual = (draft.get("manual_image") or "").strip()
    draft_date = path.parent.name
    if draft.get("chat_edition") and manual:
        stored = dict(kind="manual", url=manual, publisher="")
    if draft.get("chat_edition") and not manual:
        from . import reel_cartoon
        info = dict(kind="chat", url="", publisher="")
        if not draft.get("chat_background"):
            return None, info
        with Image.open(reel_cartoon.local_path(draft["chat_background"])) as img:
            return prepare_background(cfg, img.convert("RGB")), info
    if stored is not None and not manual and stored.get("url"):
        reason = stale_url_reason(stored["url"], draft_date)
        if not reason:
            try:
                img0 = deps.bg_image(stored["url"])
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر تنزيل صورة خلفية الراوي: %s", str(exc)[:100])
                img0 = None
            reason = face_reason(cfg, img0) if img0 is not None else None
            # Q7: خلفية محفوظة قبل حكم النموذج (بلا judged) تُحكم مرة واحدة؛ لا تصلح ← إعادة اختيار. اليدوية والمعطّل لا يُحكم عليهما
            judge = (deps.bg_providers or {}).get("judge") or _default_providers().get("judge")
            subject = reel_hook_search.subject_text(draft.get("script") or {}, draft)
            # R14: المحفوظة قبل فحص النص المركَّب (بلا text_checked) تُحكم مرة أخرى كذلك: نص عليها ← قصّ أو إعادة اختيار
            if (not reason and img0 is not None and judge and subject and stored.get("kind") != "manual"
                    and (not stored.get("judged") or not stored.get("text_checked"))):
                try:
                    v = judge(img0, subject, cfg) or {}
                    if v.get("fits") is False:
                        reason = "لا تصلح لموضوع الريل: " + str(v.get("shows") or "")
                    else:
                        crop, why = bg_text_crop(img0, v, cfg)
                        reason = why
                        if not why:
                            stored = {**stored, "judged": True, **({"text_checked": True} if "overlaid_text" in v else {})}
                            stored.pop("crop", None)
                            if crop:
                                stored["crop"] = crop
                            store.update_draft(path, reel_bg=stored)
                except Exception as exc:  # noqa: BLE001 -- عطل الحكم لا يُسقط المحفوظة
                    log.warning("تعذّر حكم النموذج على الخلفية المحفوظة: %s", str(exc)[:100])
        if reason:
            log.info("سقطت خلفية الراوي المحفوظة %s: %s", stored["url"][:80], reason)
            stored = None
    if stored is None:
        providers = {**(deps.bg_providers or {}), "download": deps.bg_image}
        stored = pick_background(draft, cfg, providers, draft_date)
        store.update_draft(path, reel_bg=stored)
    used = {"url": manual, "kind": "manual", "publisher": ""} if manual else stored
    if not used.get("url"):
        return None, stored
    try:
        img = deps.bg_image(used["url"])
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر تنزيل صورة خلفية الراوي: %s", str(exc)[:100])
        img = None
    if img is None:
        notes.append(cfg.path("reel.render.texts.comment_bg_failed"))
        return None, stored
    if not manual and used.get("crop"):
        img = apply_bg_crop(img, used["crop"])
    prepared = prepare_background(cfg, img)
    prepared["used"] = used
    return prepared, stored


def _hook_note(cfg, hv: dict) -> str:
    return cfg.path("reel.render.texts.comment_hook_found").format(
        channel=hv.get("channel", ""), title=hv.get("title", ""), id=hv["video_id"], start=hv["start"], end=hv["end"],
        views=f"{int(hv.get('views') or 0):,}")


def _hook_searched(draft: dict) -> bool:
    """هل جرى بحث مرحلة السيناريو (R5c3) لهذه المسودة؟ مسودة R5c2 تحمل hook_search بلا attempts ولا skipped ولا error، فتُعدّ قديمة."""
    hs = draft.get("hook_search")
    return isinstance(hs, dict) and any(k in hs for k in ("attempts", "skipped", "error"))


def _ensure_broll_plan(path: Path, draft: dict, cfg) -> None:
    """مسودة سيناريوها جاهز بلا المفتاح broll_plan أصلًا (قديمة، أو ضاعت خطتها قبل #1458) تُكتب خطتها مرة واحدة وتُحفظ فلا
    تتكرر في التركيب التالي. مفتاح موجود، ولو فارغًا بعد عطل، لا يُعاد: الفشل المسجَّل لا يُكرَّر نداؤه في كل تركيب."""
    if not cfg.path("reel.broll.enabled", False) or not (draft.get("script") or {}).get("scenes"):
        return
    if "broll_plan" in draft:
        plan = draft["broll_plan"]
        if plan and (updated := reel_broll.sync_plan(draft["script"], plan, cfg)) != plan:
            draft["broll_plan"] = updated
            store.update_draft(path, broll_plan=updated)
        return
    reel_broll.write_plan(draft, cfg)
    store.update_draft(path, broll_plan=draft.get("broll_plan", []), **(
        {"broll_plan_error": draft["broll_plan_error"]} if "broll_plan_error" in draft else {}))


def _ensure_hook_candidates(path: Path, draft: dict, script: dict, cfg, deps: Deps, notes: list) -> None:
    """البحث الاحتياطي لمسودة قديمة بلا hook_search (R5c3): يُستدعى pick_hook_candidates مرة وتُحفظ نتيجته فلا يتكرر. يسبق حساب
    want_broll لأن _broll_wanted يشترط hook_candidates، وإلا ركّبت المسودة القديمة بلا لقطات حتى بخطة مكتوبة (#1458)."""
    hv = draft.get("hook_video")
    if isinstance(hv, dict) and hv.get("video_id"):
        return
    if not cfg.path("reel.hook_search.enabled", False) or deps.scan_download is None or deps.classify_sheet is None:
        return
    if not any(s.get("kind") == "title_card" for s in script.get("scenes", [])) or _hook_searched(draft):
        return
    if (deps.yt_search is None or deps.make_queries is None or deps.yt_details is None or deps.judge_titles is None
            or not os.environ.get("YOUTUBE_API_KEY", "").strip()):
        log.info("بحث لقطة الهوك: لا حقن أو YOUTUBE_API_KEY غائب — تخطٍّ")
        return
    draft.setdefault("topic_date", path.parent.name)
    reel_hook_search.pick_hook_candidates(draft, cfg, reel_hook_search.HookDeps(
        yt_search=deps.yt_search, yt_details=deps.yt_details, make_queries=deps.make_queries,
        judge_titles=deps.judge_titles))
    store.update_draft(path, hook_candidates=draft.get("hook_candidates", []), hook_search=draft.get("hook_search"))
    if (draft.get("hook_search") or {}).get("error"):
        notes.append(cfg.path("reel.render.texts")["comment_hook_failed"])


def _auto_hook(path: Path, draft: dict, script: dict, cfg, deps: Deps, tmp: Path, notes: list,
               state: "reel_hook_search.ScanState | None" = None, want_broll: bool = False) -> None:
    """الفحص البصري لمرشّحي لقطة الهوك (Issue #1445، R5c3) قبل مشهده. hook_video الموجود (اليدوي أولًا) يغلب؛ وإلا يُفحص
    draft.hook_candidates بترتيبهم ويُعتمد أول مرشّح فيه سلسلة صالحة. لا بحث هنا: البحث الاحتياطي في _ensure_hook_candidates قبله. أي عطل يُبقي الهوك بصورة الخبر وسطرًا في التعليق، ولا يُفشل التركيب."""
    t = cfg.path("reel.render.texts")
    hv = draft.get("hook_video")
    if isinstance(hv, dict) and hv.get("video_id"):
        if hv.get("source") == "auto":
            notes.append(_hook_note(cfg, hv))
        return
    if not cfg.path("reel.hook_search.enabled", False) or deps.scan_download is None or deps.classify_sheet is None:
        return
    if not any(s.get("kind") == "title_card" for s in script.get("scenes", [])):
        return
    if not _hook_searched(draft):
        return
    if (draft.get("hook_search") or {}).get("error") and t["comment_hook_failed"] in notes:
        return  # عطل بحث هذا التركيب سُجّل سطره في _ensure_hook_candidates
    cands = draft.get("hook_candidates") or []
    if not cands:
        if not (draft.get("hook_search") or {}).get("skipped"):
            notes.append(t["comment_hook_none"])
        return
    gem = reel_hook_search.gemini_hook(cands, cfg, draft=draft, script=script)
    if gem is not None:
        # قضية 2027: المرشّح المعلَّم بنافذة رآها Gemini فيه (وإلا أول مرشّح قبله Gemini)، بلا فحص أول scan_seconds ثانية وحدها
        draft["hook_video"] = gem
        search = dict(draft.get("hook_search") or {})
        search["picked"] = [gem["video_id"]]
        store.update_draft(path, hook_video=gem, hook_search=search)
        notes.append(_hook_note(cfg, gem))
        return
    if budget_over(cfg, "hook_scan", notes):
        return   # #1922: الفحص البصري ينزّل من كل مرشّح نافذة ويصنّفها؛ الهوك يبقى بصورة الخبر والريل يُركَّب
    try:
        res = reel_hook_search.scan_candidates(draft, script, cands, cfg, deps, tmp, state=state, want_broll=want_broll)
    except Exception as exc:  # noqa: BLE001 -- لقطة الهوك تحسين: الهوك يبقى بصورة الخبر
        log.warning("تعذّر فحص مرشّحي لقطة الهوك: %s", reel_clips.scrub_text(str(exc))[:150])
        notes.append(t["comment_hook_failed"])
        return
    if res.get("hook_video"):
        draft["hook_video"] = res["hook_video"]
        search = dict(draft.get("hook_search") or {})
        search["picked"] = [res["hook_video"]["video_id"]]
        search["compared"] = res.get("compared", [])    # ما قورن بين المرشّحين: يفسّر لماذا هذا الفيديو (Q3)
        store.update_draft(path, hook_video=res["hook_video"], hook_search=search)
        notes.append(_hook_note(cfg, res["hook_video"]))
    else:
        notes.append(t["comment_hook_failed"] if res.get("errors") and res["errors"] >= len(cands)
                     else t["comment_hook_no_valid"])


def _broll_wanted(draft: dict, cfg, deps: Deps, bg: dict | None) -> bool:
    """هل تُطلب لقطات الحدث في هذا التركيب؟ تحتاج خطة غير فارغة وخلفية متحركة ومرشّحين وأدوات المسح والإسناد."""
    return bool(cfg.path("reel.broll.enabled", False) and draft.get("broll_plan") and draft.get("hook_candidates")
                and bg is not None and deps.scan_download is not None and deps.classify_sheet is not None
                and deps.scan_frames is not None and deps.assign_broll is not None)


def _scan_broll(draft: dict, script: dict, cfg, deps: Deps, tmp: Path, state: "reel_hook_search.ScanState",
                notes: list | None = None) -> dict:
    """مسح اللقطات بعد اختيار الهوك (يستبعد نافذته). يعيد دائمًا {chains, hook, scan}: العطل أو انعدام السلاسل لا يفشل التركيب
    بل تبقى الجمل بالصورة ويُكتب سببها وتقرير الفحص (Issue #1460: الصمت كان يخفي سبب الصفر)."""
    hook = draft.get("hook_video") if isinstance(draft.get("hook_video"), dict) else None
    if budget_over(cfg, "broll", notes):
        # #1922: أغلى مرحلة (نوافذ 600 ث من كل مرشّح)، وفيها وقع التنزيل المعلّق؛ الجمل تبقى بالصورة المتحركة
        return {"chains": [], "hook": hook, "scan": {"videos": {}, "sheets_used": state.sheets_used, "skipped": "budget"}}
    try:
        res = reel_hook_search.scan_broll(draft, script, draft.get("hook_candidates") or [], cfg, deps, tmp, state, hook=hook)
    except Exception as exc:  # noqa: BLE001 -- لقطات الحدث تحسين لا شرط
        log.warning("تعذّر مسح لقطات الحدث: %s", reel_clips.scrub_text(str(exc))[:150])
        return {"chains": [], "hook": hook, "scan": {"videos": {}, "sheets_used": state.sheets_used, "error": True}}
    return {"chains": res["chains"], "hook": hook, "scan": res.get("scan") or {}}


def _topic_hook(path: Path, draft: dict, script: dict, broll: dict, cfg, notes: list, deps: Deps) -> None:
    """هوك احتياطي من لقطات الموضوع (Issue #1462، R5d5): بلا hook_video بعد مسح الهوك ولا سلسلة relevant، تُعتمد أطول سلسلة ميدانية
    من سلاسل الجمل وتُزال نافذتها منها قبل الإسناد. وجود hook_video (يدوي أو آلي) يُبقي السلوك القديم حرفيًا."""
    hv = draft.get("hook_video")
    if (isinstance(hv, dict) and hv.get("video_id")) or not any(s.get("kind") == "title_card" for s in script.get("scenes", [])):
        return
    hook, rest, raw = reel_hook_search.topic_hook(broll.get("chains") or [], draft.get("hook_candidates") or [], cfg,
                                                  deps, script, draft)
    broll["hook_assign"] = raw   # الردّ الخام يُحفظ للمراجعة حتى حين لا يُسند شيء (Issue #1465)
    if hook is None:
        return
    broll["chains"], broll["hook"] = rest, hook
    draft["hook_video"] = hook
    search = dict(draft.get("hook_search") or {})
    search["picked"] = [hook["video_id"]]
    store.update_draft(path, hook_video=hook, hook_search=search)
    notes.append(cfg.path("reel.render.texts.comment_hook_topic").format(
        channel=hook["channel"], title=hook["title"], start=hook["start"], end=hook["end"]))


def _drop_stale_auto_hook(path: Path, draft: dict) -> None:
    """يحذف من المسودة (الذاكرة والقرص) هوكًا ليس اختيارًا ثابتًا فيُعاد اختياره في هذا التركيب:
    auto_topic (كان بالطول ثم بالمعنى، R5d5/R5d6) وauto بلا مفتاح impact (اختير بقاعدة أطول سلسلة قبل P1b، Issue #1606)
    بدل أن يبقيه خروج _auto_hook المبكر لوجود hook_video. اليدوي (بلا source) وauto ذو impact يبقيان."""
    hv = draft.get("hook_video")
    if not isinstance(hv, dict):
        return
    # Q3: auto بإصدار تركيب أقدم يُعاد اختياره أيضًا لأنه اختير قبل التصنيف الصارم للأستوديو والمقارنة بين المرشّحين
    cur = int(load_config().path("reel.render.version", 0) or 0)
    if reel_hook_search.stale_visual(draft, hv) or hv.get("source") == "auto_topic" or (hv.get("source") == "auto" and (
            "impact" not in hv or int(hv.get("render_version") or 0) < cur)):
        draft.pop("hook_video", None)
        store.update_draft(path, remove=["hook_video"])


# Issue #1691 (Q15): القائمة الوحيدة بحقول `render_*` التي يكتبها التركيب على المسودة؛ المحفوظ والمحذوف عند الإعادة يُبنيان منها وحدها، فمفتاح
# جديد يُكتب ولا يُضاف هنا يفشل g629 بدل أن يضيع بصمت (خطأ SCRIPT_KEYS في R5d3 نفسه). أزواج (المفتاح على المسودة، مفتاح speaker_meta)
# تملؤها حلقة التحقق من المتكلمين، وما بعدها يُكتب على draft مباشرة أثناء التركيب.
RENDER_META_KEYS = (("render_roster", "roster"), ("render_roster_source", "roster_source"),
                    ("render_roster_errors", "roster_errors"), ("render_attribution", "attribution"),
                    ("render_relabel", "relabel"), ("render_face_check", "face_check"),
                    ("render_speaker_map", "speaker_map"), ("render_map_assign", "map_assign"),
                    ("render_map_errors", "map_errors"), ("render_maps", "maps"), ("render_figures", "figures"),
                    ("render_gemini_speakers", "gemini_speakers"), ("render_gemini_errors", "gemini_errors"),
                    ("render_gemini_cost", "gemini_cost"), ("render_bg_track", "bg_track"),
                    ("render_context_rebuild", "context_rebuild"), ("render_library_trusted", "library_trusted"),
                    ("render_screen_check", "screen_check"), ("render_cinematic_inserts", "cinematic_inserts"),
                    ("render_timeline", "timeline"))
RENDER_KEYS = tuple(k for k, _ in RENDER_META_KEYS) + ("render_exact_selfcheck", "render_budget", "render_timing", "render_sfx",
                                                       "render_join", "render_answer_start")


def _record_analysis_time(draft, slot, join_info, cfg, notes):
    """زمن بداية لوحة الإجابة بعد قياس ملفات المشاهد والتداخل، دون تخمين بداية أول كلمة."""
    index, intro = slot
    starts = join_info.get("starts") or []
    if not 0 <= index < len(starts):
        return
    seconds = round(starts[index] + intro, 2)
    draft["render_answer_start"] = seconds
    pace = cfg.path("reel.script.pacing") or {}
    if pace.get("enabled") and seconds > float(pace.get("latest_answer_seconds", 20)):
        notes.append(f"⏱️ يبدأ مقطع التحليل الأول في الفيديو عند {seconds:.1f} ث.")


def _saved_render_fields(draft: dict, speaker_meta: dict) -> dict:
    """ما يُحفظ من حقول RENDER_KEYS بعد تركيب ناجح: من speaker_meta ثم مما كُتب على draft في الذاكرة؛ الفارغ لا يُحفظ."""
    out = {key: speaker_meta[k] for key, k in RENDER_META_KEYS if speaker_meta.get(k)}
    out.update({k: draft[k] for k in RENDER_KEYS if k not in out and draft.get(k)})
    return out


def _place_file(src: Path, dest: Path) -> None:
    """ينقل الملف النهائي إلى مكانه باستبدال ذري (S8): os.replace وحده يفشل بـ«Invalid cross-device link» حين يقع المجلد المؤقت على قرص غير
    قرص المستودع (حادثة الريل 02b4436a2b66: تركيب كامل ضاع في آخر خطوة). يُنسخ أولًا إلى ملف بجوار dest ثم يُستبدل به dest، فلا يبقى ملف نصف
    مكتوب في مكان الريل السابق إن انقطع النسخ."""
    import shutil
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    shutil.copyfile(src, part)
    os.replace(part, dest)


def _render(path: Path, draft: dict, cfg, deps: Deps, reels_dir: Path, tmp: Path, dropped: list,
            approx: list, notes: list | None = None) -> dict:
    if draft.get("editorial_date"):
        from . import reel_quote_integrity
        if errors := reel_quote_integrity.findings(draft.get("script") or {}):
            raise reel_quality.ReelQualityError(errors[0]["message"])
    # Both assembly and the final logo pass must see the same closing clock.
    if cfg.path("reel.render.cinematic.enabled") and not pick_music(draft, cfg):
        cfg = reel_cinematic_audio.quiet_closing(cfg)
    rcfg, scfg = cfg.path("reel.render"), cfg.path("reel.script")
    budget_start(cfg)   # ساعة الميزانية تبدأ مع التركيب نفسه (#1922)
    sfx_reset()
    prior_roster, rebuild_roster = _roster_prior(draft)   # قبل المسح: القائمة المحفوظة تُعاد (Q16)
    # S4: الخريطة المحفوظة تُعاد كالقائمة (بلا تنزيل الحلقة)؛ render_roster_rebuild يعيد بناءهما معًا
    prior_map = {} if rebuild_roster else {k: v for k, v in (draft.get("render_speaker_map") or {}).items() if isinstance(v, dict)}
    for k in RENDER_KEYS:
        draft.pop(k, None)     # قيمة قديمة من القرص لا تُحفظ من جديد إن لم يكتبها هذا التركيب
    script = draft.get("script") or {}
    if not script.get("scenes"):
        raise RuntimeError("لا سيناريو معتمد")
    notes = notes if notes is not None else []
    if draft.get("speaker_identities"):
        from . import reel_identity
        reel_identity.restore(draft, cfg)
        if problems := list(reel_identity.concerns(draft)):
            raise RuntimeError("، ".join(problems))
    deps.speaker_names = tuple(s["speaker_name"] for s in script["scenes"] if s.get("speaker_name"))
    deps.speaker_names += tuple(draft.get("narration_people") or ())
    stage_mark("clips")
    clips, drops, approx_found = _fetch_clips(script, draft, cfg, deps, tmp, notes)
    if draft.get("chat_edition") and (drops or any(
            not library_trusted(script["scenes"][i], clip, cfg) for i, clip in clips.items())):
        raise RuntimeError("تعذرت مطابقة المقاطع مع الشواهد الصوتية المعتمدة.")
    dropped.extend(drops)
    approx.extend(approx_found)
    wanted = sum(1 for s in script["scenes"] if s.get("kind") in reel_script.CLIP_KINDS)
    need = int(scfg.get("min_clips", 2))
    if len(clips) < need:
        raise RuntimeError(f"بقي {len(clips)} مقطعًا من {wanted} بعد الحذف والأدنى المطلوب {need}")
    from . import reel_cartoon
    if not draft.get("chat_edition"):
        reel_cartoon.approved_thinker(path, draft, cfg)
    voice = cfg.path(f"reel.tts.narrator_voices.{script.get('narrator', 'female')}")
    # صوت أُخرج من narrator_pairs (قضية 2007) لا يُقرأ به ريل لم يُركَّب بعد: الزوج الحالي بدله
    vscript = reel_script.current_voices(script, cfg)
    if deps.voice_session is not None and (ids := reel_script._script_voice_ids(vscript)):
        # صوتا راوي الريل بالتناوب على مشاهده (21/11)؛ أولهما الافتراضي لما لا يحمل رقم مشهد
        deps.voice_session.voice_id = ids[0]
        deps.voice_session.scene_voice = {i: v["id"] for i, v in reel_script.scene_voices(vscript).items()}
    stage_mark("background")
    bg, bg_saved = _resolve_background(path, draft, cfg, deps, notes)
    if bg is None and cfg.path("reel.render.background.navy_canvas", False):
        bg = navy_canvas(cfg)
        notes.append(cfg.path("reel.render.texts.comment_bg_canvas"))
    _ensure_broll_plan(path, draft, cfg)
    _ensure_hook_candidates(path, draft, script, cfg, deps, notes)
    want_broll = _broll_wanted(draft, cfg, deps, bg)
    scan_state = reel_hook_search.ScanState()
    _drop_stale_auto_hook(path, draft)
    stage_mark("hook_scan")
    _auto_hook(path, draft, script, cfg, deps, tmp, notes, state=scan_state, want_broll=want_broll)
    stage_mark("broll")
    broll = _scan_broll(draft, script, cfg, deps, tmp, scan_state, notes) if want_broll else None
    if broll is not None:
        _topic_hook(path, draft, script, broll, cfg, notes, deps)
    pre_entries = _pre_hook_entries(draft, scan_state)
    speakers: dict = {}
    speaker_meta: dict = {"prior_roster": prior_roster, "rebuild": rebuild_roster, "prior_map": prior_map, "work": str(tmp)}   # Q12/Q16: render_roster وrender_attribution وrender_relabel
    hook_crops: dict = {}
    sources_out: list = []
    stage_mark("assemble")
    scene_files, kinds, durs = _assemble(script, clips, cfg, deps, tmp, voice, bg,
                                         outro_credit(cfg, bg["used"]) if bg else "", speakers, notes, draft, hook_crops,
                                         broll=broll, sources_out=sources_out, dropped=dropped, pre_entries=pre_entries,
                                         meta=speaker_meta)
    if budget_report():
        draft["render_budget"] = budget_report()   # #1922: ما تُخطّي من المراحل ودقائقه يُحفظ فيُعرف سبب نقص اللقطات
    join_info: dict = {}
    stage_mark("join")
    joined = _join(scene_files, kinds, durs, cfg, deps, tmp, join_info)
    pace = cfg.path("reel.script.pacing") or {}
    limit = float(pace.get("max_total_seconds") or 0) if pace.get("enabled") and reel_script.is_v2(script) else 0
    measured = float(deps.probe(joined) or join_info["expected"]) if limit else 0
    speed = reel_quality.delivery_speed(measured, limit, float(rcfg["fps"]))
    if speed > 1:
        join_info["expected"] /= speed
        notes.append(f"⏱️ ضُبط إيقاع الصورة والصوت معًا بنسبة {(speed-1)*100:.1f}٪ دون حذف كلام.")
    if cfg.path("reel.render.cinematic.enabled"):
        speaker_meta["timeline"] = reel_sequence.timeline(
            kinds, join_info.get("starts") or [], speed, clips, script, speaker_meta)
    if draft.get("editorial_date") and speaker_meta.get("analysis_slot"):
        index, intro = speaker_meta["analysis_slot"]
        starts = [t / speed for t in join_info.get("starts", [])]
        _record_analysis_time(draft, (index, intro / speed), {"starts": starts}, cfg, notes)
    if join_info.get("join_fallback"):
        # تشغيلة 178: الضمّ بالانتقالات قصر فأُعيد بلا انتقالات؛ يُحفظ ويُكتب فيُعرف لماذا خلا الريل من التلاشي
        draft["render_join"] = {**join_info["join_fallback"],
                                "scenes": [r for r in join_info.get("scenes") or [] if r.get("fixed")]}
        notes.append(rcfg["texts"]["comment_join_fallback"].format(**join_info["join_fallback"]))
    elif any(r.get("fixed") for r in join_info.get("scenes") or []):
        draft["render_join"] = {"scenes": [r for r in join_info["scenes"] if r.get("fixed")]}
    if rcfg.get("cleanup_after_join"):
        sfx_events_pre = sfx_timeline(scene_files, join_info.get("starts") or [])
        freed = cleanup_after_join(tmp, [joined])
        log.info("🧹 حُذفت ملفات المشاهد المؤقتة بعد الضمّ: %s ملفًا (%s MB)", freed["files"], freed["mb"])
    else:
        sfx_events_pre = None

    rel_dir = f"{path.parent.name}"
    dest = reels_dir / rel_dir / f"{path.stem}-v4.mp4"
    gif = reels_dir / rel_dir / f"{path.stem}-v4.gif"
    # التمريرة الأخيرة تكتب إلى ملف مؤقت لا إلى dest: dest هو ملف الريل السابق نفسه، وفشل حارس المدة يجب ألا يُتلفه
    final = tmp / "final.mp4"
    stage_mark("final")
    sfx_events = sfx_events_pre if sfx_events_pre is not None else sfx_timeline(scene_files, join_info.get("starts") or [])
    adjustments = {"speed": speed} if speed > 1 else {}
    if cfg.path("reel.render.cinematic.enabled"):
        sfx_events = reel_cinematic_audio.story_cues(sfx_events, kinds, _outro_start(kinds, durs, cfg, join_info.get("starts")), cfg)
        if join_info.get("starts"):
            adjustments["music_starts"] = join_info["starts"]
    level = deps.speech_level(joined) if deps.speech_level else None
    if level is not None and level <= -69:
        raise reel_quality.ReelQualityError("مسار الكلام صامت قبل إضافة الموسيقى")
    if level is not None and cfg.path("reel.music.enabled"):
        # Preserve the configured difference between dialogue and music even on quiet material.
        deficit = float(rcfg["loudness"]["target_lufs"]) - level
        if deficit > 1:
            adjustments["bed_lufs"] = max(-70, round(float(cfg.path("reel.music.bed_lufs")) - deficit, 1))
    music = _final_pass(joined, final, kinds, durs, cfg, deps, tmp, draft, sfx=sfx_events, **adjustments)
    if music and "bed_lufs" in adjustments:
        notes.append(f"🎚️ خُفضت الموسيقى إلى {adjustments['bed_lufs']} LUFS وفق قياس الكلام.")
    if sfx_events:
        draft["render_sfx"] = [{"t": round(t / speed, 3), "effect": e} for t, e in sfx_events]
    # للتمريرتين في _final_pass مسار صوت إلزامي، سواء خُلطت الموسيقى أم لا.
    stage_mark("quality")
    try:
        info = deps.inspect_final(final)
        total = reel_quality.validate_mp4(
            info, expect_audio=True, expected=join_info.get("expected"),
            tolerance=float(rcfg.get("duration_tolerance", 1.5)), error_short=rcfg["texts"]["error_short"],
        )
        if cfg.path("reel.render.cinematic.enabled"):
            notes.extend(reel_quality.delivery_checks(info, cfg, kinds, join_info.get("starts") or [], speed, clips))
    except reel_quality.ReelQualityError as exc:
        # تشغيلة 178: الخطأ وحده لم يقل أين قصر الريل؛ قياس الملف المضموم يفرّق بين الضمّ والتمريرة الأخيرة، والمشاهد بأرقامها
        raise reel_quality.ReelQualityError(f"{exc} — {_short_detail(joined, join_info, deps)}") from exc
    if limit and total > limit:
        raise reel_quality.ReelQualityError(f"مدة الملف النهائي {total:.2f} ث تتجاوز الحد {limit:g} ث")
    for end, length in info.get("signals", {}).get("silences", []):
        notes.append(f"🔈 وقفة في الصوت النهائي عند {max(0, end-length):.1f} ث مدتها {length:.1f} ث.")
    _place_file(final, dest)
    sub = rcfg.get("repo_subdir", "reels")
    preview = {}
    try:
        stage_mark("gif")
        g = rcfg["gif"]
        with tempfile.TemporaryDirectory(prefix=".reel_gif_", dir=gif.parent) as staging:
            candidate = Path(staging) / gif.name
            deps.run(_base("-t", str(g["seconds"]), "-i", str(dest), "-vf",
                           f"fps={g['fps']},scale={g['width']}:{g['height']}:flags=lanczos,split[x][y];[x]palettegen[p];"
                           f"[y][p]paletteuse", "-loop", "0", str(candidate)))
            if not candidate.stat().st_size:
                raise RuntimeError("ملف المعاينة فارغ")
            candidate.replace(gif)
        preview["reel_gif"] = f"{sub}/{rel_dir}/{gif.name}"
    except (Exception, RenderTimeout) as exc:
        log.warning("حُفظ MP4 للريل %s وتعذّرت معاينة GIF: %s", path.stem, exc)
    return {"reel_file": f"{sub}/{rel_dir}/{dest.name}", **preview,
            "duration_seconds": round(total, 1), "render_version": int(rcfg.get("version", 1)),
            "render_attempts": 0, **({"reel_music": music} if music else {}),
            "render_sources": sources_out[0] if sources_out else "",
            # الشكل المستعمل في هذا التركيب يُحفظ مع reel_bg؛ بلا صورة منزَّلة لا شكل
            "reel_bg": {**{k: v for k, v in bg_saved.items() if k != "layout"}, **({"layout": bg["layout"]} if bg else {})},
            "render_crops": {**{str(i): c["crop"] for i, c in clips.items() if "crop" in c}, **hook_crops},
            **({"render_speakers": speakers} if speakers else {}),
            **_saved_render_fields(draft, speaker_meta),
            **({"render_spans": [c["span"] for _, c in sorted(clips.items()) if c.get("span")]}
               if any(c.get("span") for c in clips.values()) else {}),
            **({"render_broll": broll["result"]} if broll and broll.get("result") else {}),
            **({"broll_scan": {**broll["scan"], "chains": broll.get("chains") or [], "assign": broll.get("assign") or [],
                           **({"hook_assign": broll["hook_assign"]} if "hook_assign" in broll else {})}}
               if broll and broll.get("result") and broll.get("scan") else {})}


def _outro_start(kinds: list[str], durs: list[float], cfg, starts=None) -> float | None:
    """زمن انتهاء انتقال الختام في الريل المجمَّع (Issue #1592، R5h): الانتقال الأخير يبدأ عند مجموع مدد ما قبل الختام ناقص
    (n−1)×seconds وينتهي بعد seconds؛ ومنه تبدأ حركة الشعار. None إن لم يكن آخر المشاهد ختامًا أو غاب الشعار الكبير."""
    if len(kinds) < 2 or kinds[-1] not in ("outro", "closing") or _logo_ratio(cfg) is None:
        return None
    if starts and len(starts) == len(kinds) and kinds[-1] == "closing":
        return starts[-1] + closing_logo_offset(durs[-1], cfg)
    if kinds[-1] == "closing":
        # الشعار ينزل عند plan[logo] من بداية مشهد الختام لا عند انتهاء انتقاله (Issue #1602)؛ بدايته في المجمَّع = مجموع ما قبله
        # ناقص الانتقالات كلها
        return sum(durs[:-1]) - _overlap(kinds, cfg) + closing_logo_offset(durs[-1], cfg)
    return sum(durs[:-1]) - _overlap(kinds[:-1], cfg)


def shine_frames(cfg, logo: Path, tmp: Path) -> list[tuple[Path, float]]:
    """إطارات لمعة الشعار (P1a، Issue #1600): شريط قطري أبيض شفاف (shine.alpha) عرضه shine.band يعبر الشعار بعرض outro.logo_width من
    اليمين إلى اليسار خلال shine.seconds، محصور في حبر الشعار بضرب ألفاه فلا تظهر اللمعة على الشفاف. [(png، مدة)] بمقاس الشعار الكبير."""
    from PIL import ImageChops
    sc, rcfg = cfg.path("reel.render.shine"), cfg.path("reel.render")
    lw = int(cfg.path("reel.render.outro.logo_width"))
    src = Image.open(logo).convert("RGBA")
    lh = max(round(lw * src.size[1] / src.size[0]), 1)
    mask = src.resize((lw, lh), Image.LANCZOS).getchannel("A")
    fps = float(rcfg["fps"])
    n = max(int(round(float(sc["seconds"]) * fps)), 1)
    band, slant = int(sc["band"]), lh * 0.35
    alpha = round(float(sc["alpha"]) * 255)
    frames: list[tuple[Path, float]] = []
    for f in range(n):
        # مركز الشريط يقطع من خارج اليمين إلى خارج اليسار بحيث يغطي الشعار كله مرة واحدة
        c = (lw + band + slant) - (f + 0.5) / n * (lw + 2 * band + slant)
        band_mask = Image.new("L", (lw, lh), 0)
        ImageDraw.Draw(band_mask).polygon([(c + slant, 0), (c + slant + band, 0), (c + band, lh), (c, lh)], fill=alpha)
        layer = Image.new("RGBA", (lw, lh), (255, 255, 255, 0))
        layer.putalpha(ImageChops.multiply(band_mask, mask))
        frames.append((_save(layer, tmp / f"shine_{f:02d}.png"), 1 / fps))
    return frames



# ───────────────────── مؤثرات الحركة الصوتية (خطة «المجلس»، المرحلة 3؛ اختيار صاحب المشروع 9/12) ─────────────────────

def sfx_mix_cfg(cfg) -> dict:
    """إعداد مزج المؤثرات أو {} إن كان مطفأ."""
    mc = cfg.path("reel.sfx.mix") or {}
    return mc if mc.get("enabled") else {}


def _sfx_key(path) -> str:
    stem = Path(str(path)).stem
    m = re.match(r"(scene_\d+)", stem)
    return m.group(1) if m else stem


def sfx_note(out, t: float, effect: str, cfg) -> None:
    """يسجّل مؤثرًا عند الثانية t من المشهد الذي يُكتب إلى out (لا شيء والمزج مطفأ أو المؤثر بلا صيغة مختارة)."""
    mc = sfx_mix_cfg(cfg)
    if not mc or not (mc.get("pick") or {}).get(effect):
        return
    _SFX_EVENTS.setdefault(_sfx_key(out), []).append((float(t), effect))


def sfx_reset() -> None:
    _SFX_EVENTS.clear()


def sfx_timeline(scene_files: list, starts: list[float]) -> list[tuple[float, str]]:
    """(دالة خالصة على حالة التسجيل) لحظات المؤثرات بثواني الريل المضموم: لحظة المشهد + بدايته فيه، مرتبة. اللوحة المعادة
    تكتب أحداثها مرة ثانية بالأزمنة نفسها، فيُحذف المكرر."""
    out: set = set()
    for f, s0 in zip(scene_files, starts):
        for t, effect in _SFX_EVENTS.get(_sfx_key(f), []):
            out.add((round(max(s0 + t, 0.0), 3), effect))
    return sorted(out)


def sfx_file(effect: str, cfg) -> Path | None:
    """ملف الصيغة التي اختارها صاحب المشروع للمؤثر، أو None إن غاب. mix.source: designed ← الصوت المصمَّم بالكود (reel_sfx_synth،
    9/12: الأصوات المولَّدة لم تعجبه)، elevenlabs ← reels/_sfx في المستودع الخاص بمجموعة mix.set."""
    from . import reel_sfx
    mc = sfx_mix_cfg(cfg)
    if cfg.path("reel.render.cinematic.enabled") and mc.get("source") == "designed":
        return reel_cinematic_audio.cue_file(effect, cfg)
    k = (mc.get("pick") or {}).get(effect)
    if not k:
        return None
    if mc.get("source", "elevenlabs") == "designed":
        from . import reel_sfx_synth
        return reel_sfx_synth.ensure_file(effect, int(k), cfg)
    f = reel_sfx.sfx_dir() / reel_sfx.file_name(effect, int(k), cfg, set_no=int(mc.get("set", 1) or 1))
    return f if f.exists() and f.stat().st_size else None


def sfx_audio(events: list[tuple[float, str]], first_index: int, cfg, src: str = "[0:a]",
              label: str = "sfxmix") -> tuple[list[str], str]:
    """(مدخلات، مرشح) يمزج المؤثرات فوق صوت الريل src: مدخل واحد لكل مؤثر مستعمل، ونسخة (asplit) لكل لحظة تُؤخَّر بـadelay
    وتُضبط بمستواه (volume_db)، ثم amix بلا تطبيع (normalize=0) بطول الصوت الأصلي فلا ينخفض الكلام. مؤثر بلا ملف يُترك.
    بلا لحظات صالحة ← ([]، "") فيبقى الصوت كما كان حرفًا."""
    mc = sfx_mix_cfg(cfg)
    vols = mc.get("volume_db") or {}
    rate = cfg.path("reel.render.audio_rate", 48000)
    files: dict[str, Path] = {}
    for _, effect in events:
        if effect not in files:
            f = sfx_file(effect, cfg)
            if f is not None:
                files[effect] = f
            else:
                files[effect] = None
    used = [(t, e) for t, e in events if files.get(e)]
    if not used:
        return [], ""
    inputs, parts, legs = [], [], []
    idx = first_index
    for effect in dict.fromkeys(e for _, e in used):
        times = [t for t, e in used if e == effect]
        inputs += ["-i", str(files[effect])]
        base = f"[{idx}:a]aresample={rate},aformat=channel_layouts=stereo,volume={_fmt(float(vols.get(effect, -12)))}dB"
        if cfg.path("reel.render.cinematic.enabled"):
            # Roll off the bright sweep and lower the configured movement level.
            base += ",lowpass=f=900:p=2,volume=-7dB"
        names = [f"x{idx}_{j}" for j in range(len(times))]
        parts.append(base + (f",asplit={len(times)}" + "".join(f"[{n}]" for n in names) if len(times) > 1 else f"[{names[0]}]"))
        for n, t in zip(names, times):
            ms = int(round(t * 1000))
            parts.append(f"[{n}]adelay={ms}|{ms}[{n}d]")
            legs.append(f"[{n}d]")
        idx += 1
    parts.append(f"{src}" + "".join(legs) + f"amix=inputs={len(legs) + 1}:normalize=0:duration=first[{label}]")
    return inputs, ";".join(parts)


def _final_pass(joined: Path, final: Path, kinds: list[str], durs: list[float], cfg, deps: Deps, tmp: Path,
                draft: dict, sfx: list | None = None, speed: float = 1.0,
                bed_lufs: float | None = None, music_starts: list[float] | None = None) -> str | None:
    """التمريرة الأخيرة (الشعار والموسيقى) مستخرجة من _render لتُختبر وحدها (Issue #1592، R5h). تمرّر outro_start إلى
    logo_state/_logo_exprs: عند الختام ينتقل الشعار من الزاوية إلى موضع عبارة «تابعوا الموجز» المحذوفة بتيار مدخل ثانٍ
    للشعار مزاح زمنيًا (setpts) ومكرَّر آخر إطاره (eof_action=repeat) فيثبت إلى النهاية."""
    rcfg = cfg.path("reel.render")
    lg = rcfg["logo"]
    logo = _trimmed_logo(cfg, tmp)
    # الشعار مرة واحدة فوق الفيديو المجمَّع كله: مكانه وحجمه ثابتان في كل لحظة بلا استثناء
    logo_in: list[str] = []
    logo_static: list[str] = []
    music = pick_music(draft, cfg)
    ostart = _outro_start(kinds, durs, cfg, music_starts)
    outro_in: list[str] = []
    outro_f = ""
    tail = "vs" if ostart is not None else "v"      # مع الخاتمة يتبع خرج الشعار الصغير overlay الشعار الكبير فيصير v
    # هوك المواجهة (8/11): الريل يُعاد تلقائيًا وآخر إطار فيه الشعار الكبير في الوسط، فيبدأ أول إطار به ويتحرك فورًا إلى الزاوية
    # (قرار صاحب المشروع: بالمدة نفسها hook.logo_move) كي لا يقفز الشعار عند الإعادة
    clash_logo = bool(kinds and kinds[0] == "clash" and cfg.path("reel.render.clash.logo_from_center", False))
    animated = bool(kinds and (kinds[0] == "hook" or clash_logo))
    if animated:
        # شعار الهوك الكبير ينتقل إلى الزاوية (Issue #1429): مدخل متحرك مكرَّر بالإطارات ومحدود بـ-t فلا تعمل تعابير t وscale/overlay
        # بـeval=frame إلا على ثواني الهوك والانتقال، والشفافية بمرشح fade لا geq؛ بعدها overlay ثابت بالطريقة القديمة من مدخل
        # منفصل. آخر حالة متحركة تساوي الثابت تمامًا فلا قفزة عند التبديل؛ ما زال الشعار يُركَّب في هذه التمريرة الأخيرة وحدها
        hk = cfg.path("reel.render.hook")
        hook_end = 0.0 if clash_logo else durs[0] - transition_seconds(cfg)
        ex = _logo_exprs(cfg, hook_end)
        logo_in = ["-loop", "1", "-framerate", str(rcfg["fps"]), "-t", _fmt(hook_end + float(hk["logo_move"]) + 0.1)]
        # مدخل الموسيقى مثبَّت على الفهرس 2 في _music_mix فيأتي الشعار الثابت بعده
        logo_static = ["-i", str(logo)]
        static_idx = 3 if music else 2
        # مع الخاتمة يختفي الصغير الثابت عند outro_start ويتولى المدخل الأخير الحركة والثبات (Issue #1592)
        moved = _fmt(hook_end + float(hk["logo_move"]))
        enable = f"between(t,{moved},{_fmt(ostart)})" if ostart is not None else f"gte(t,{moved})"
        video_f = (f"[1:v]scale={int(cfg.path('reel.render.outro.logo_width'))}:-1,format=rgba[lg0];"
                   f"[lg0]scale=w='{ex['w']}':h=-1:eval=frame[lg];"
                   f"[0:v][lg]overlay=x='{ex['x']}':y='{ex['y']}':eval=frame:eof_action=pass[v1];"
                   f"[{static_idx}:v]scale={lg['width']}:-1[lgs];"
                   f"[v1][lgs]overlay=W-w-{lg['right']}:{lg['top']}:"
                   f"enable='{enable}'[{tail}]")
        o_idx = static_idx + 1
        hook_arg = hook_end
    else:
        enable = f":enable='lt(t,{_fmt(ostart)})'" if ostart is not None else ""
        video_f = f"[1:v]scale={lg['width']}:-1[lg];[0:v][lg]overlay=W-w-{lg['right']}:{lg['top']}{enable}[{tail}]"
        o_idx = 3 if music else 2
        hook_arg = -1000.0      # بلا هوك الشعار في الزاوية من البداية: مرحلة الهوك مكتملة دائمًا
    if ostart is not None:
        oc = cfg.path("reel.render.outro")
        ex = _logo_exprs(cfg, hook_arg, ostart)
        outro_in = ["-loop", "1", "-framerate", str(rcfg["fps"]), "-t", _fmt(float(oc["logo_move"]) + 0.1), "-i", str(logo)]
        outro_f = (f";[{o_idx}:v]format=rgba,setpts=PTS-STARTPTS+{_fmt(ostart)}/TB,scale={int(oc['logo_width'])}:-1,"
                   f"scale=w='{ex['w']}':h=-1:eval=frame[lgo];"
                   f"[vs][lgo]overlay=x='{ex['x']}':y='{ex['y']}':eval=frame:eof_action=repeat:"
                   f"enable='gte(t,{_fmt(ostart)})'[v]")
    video_f += outro_f
    # اللمعة (P1a): مرة في الافتتاح عند shine.start ومرة في الختام بعد استقرار الشعار (outro_start + outro.logo_move)؛ بلا شعار لا لمعة
    shine_in: list[str] = []
    starts: list[float] = []
    if kinds and kinds[0] == "hook":
        starts.append(float(cfg.path("reel.render.shine.start")))
    if ostart is not None:
        starts.append(ostart + float(cfg.path("reel.render.outro.logo_move")))
    if starts and _logo_ratio(cfg) is not None:
        sdur = float(cfg.path("reel.render.shine.seconds"))
        sframes = shine_frames(cfg, logo, tmp)
        slst = tmp / "shine_list.txt"
        slst.write_text("".join(f"file '{f}'\nduration {_fmt(d)}\n" for f, d in sframes) + f"file '{sframes[-1][0]}'\n", encoding="utf-8")
        shine_in = ["-f", "concat", "-safe", "0", "-i", str(slst)]
        si = 2 + (1 if music else 0) + (1 if animated else 0) + (1 if ostart is not None else 0)
        oc = cfg.path("reel.render.outro")
        sx, sy = (int(rcfg["width"]) - int(oc["logo_width"])) // 2, int(oc["logo_top"])
        assert video_f.endswith("[v]")
        video_f = video_f[:-3] + "[vp]"
        labels = "".join(f"[s{k}]" for k in range(len(starts)))
        video_f += f";[{si}:v]format=rgba," + (f"split={len(starts)}{labels}" if len(starts) > 1 else "null[s0]")
        prev = "vp"
        for k, a in enumerate(starts):
            nxt = "v" if k == len(starts) - 1 else f"vq{k}"
            video_f += (f";[s{k}]setpts=PTS-STARTPTS+{_fmt(a)}/TB[t{k}];[{prev}][t{k}]overlay=x={sx}:y={sy}:eof_action=pass:"
                        f"enable='between(t,{_fmt(a)},{_fmt(a + sdur)})'[{nxt}]")
            prev = nxt
    # Retiming happens after overlays and mixing, preserving every cue and the original pitch.
    if speed > 1:
        video_f += f";[v]setpts=(PTS-STARTPTS)/{speed:.8f},fps={rcfg['fps']}[paced]"
    vmap = "[paced]" if speed > 1 else "[v]"
    tempo = f",atempo={speed:.8f}" if speed > 1 else ""
    if music:
        # المدة المقيسة للمجمَّع تحدد بداية الاختفاء التدريجي؛ فشل القياس ← مجموع المدد ناقص الانتقالات
        seconds = deps.probe(joined) or (sum(durs) - _overlap(kinds, cfg))
        envelope = reel_cinematic_audio.music_envelope(kinds, music_starts or [], logo_at=ostart) if cfg.path("reel.render.cinematic.enabled") else ""
        music_in, audio_f = _music_mix(cfg, Path(MUSIC_DIR) / music, float(seconds), bed_lufs, envelope=envelope)
        pre = ["-i", str(joined), *logo_in, "-i", str(logo), *music_in, *logo_static, *outro_in, *shine_in]
        # المؤثرات تُمزج في صوت الريل قبل الموسيقى، فيخفض الضغط الجانبي الموسيقى تحتها كما تحت الكلام
        sfx_in, sfx_f = sfx_audio(sfx or [], pre.count("-i"), cfg)
        if sfx_f:
            audio_f = sfx_f + ";" + audio_f.replace("[0:a]", "[sfxmix]", 1)
        if tempo:
            audio_f += f";[a]anull{tempo}[paced_audio]"
        deps.run(_base(*pre, *sfx_in,
                       "-filter_complex", video_f + ";" + audio_f,
                       "-map", vmap, "-map", "[paced_audio]" if tempo else "[a]", "-c:v", "libx264", "-preset", "veryfast",
                       "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                       "-ar", str(rcfg.get("audio_rate", 48000)), "-ac", "2", "-movflags", "+faststart", str(final)))
    else:
        pre = ["-i", str(joined), *logo_in, "-i", str(logo), *logo_static, *outro_in, *shine_in]
        sfx_in, sfx_f = sfx_audio(sfx or [], pre.count("-i"), cfg)
        # بلا مؤثرات الأمر كما كان حرفًا (-map 0:a و-af)؛ معها يُمزج الصوت في filter_complex ثم loudnorm نفسه
        amap, aflt = (["-map", "[a]"], []) if sfx_f else (["-map", "0:a"], ["-af", _loudnorm(cfg) + tempo])
        if sfx_f:
            video_f += ";" + sfx_f + f";[sfxmix]{_loudnorm(cfg)}{tempo}[a]"
        deps.run(_base(*pre, *sfx_in, "-filter_complex", video_f,
                       "-map", vmap, *amap, "-c:v", "libx264", "-preset", "veryfast",
                       "-crf", str(rcfg.get("crf", 22)), "-pix_fmt", "yuv420p", *aflt, "-c:a", "aac",
                       "-b:a", "128k", "-ar", str(rcfg.get("audio_rate", 48000)), "-ac", "2", "-movflags", "+faststart",
                       str(final)))
    return music


def _mmss(sec) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def _comment_text(cfg, draft: dict, result: dict, dropped: list, approx: list | None = None,
                  notes: list | None = None) -> str:
    t = cfg.path("reel.render.texts")
    base = cfg.path("reel.render.data_link_base")
    if result.get("render_status") == "failed":
        text = t["comment_failed"].format(reason=result.get("render_error", "?"))
    else:
        comment = t["comment"]
        gif = result.get("reel_gif")
        if not gif:
            comment = re.sub(r"(?:[ \t]*·[ \t]*)?\[[^\]\n]*\]\(\{gif\}\)", "", comment)
        text = comment.format(seconds=result["duration_seconds"], video=base + result["reel_file"],
                              gif=base + gif if gif else "")
        from . import reel_preview
        if mobile := reel_preview.watch_url(result["reel_file"]):
            text += f"\n- ▶️ [شاهد الفيديو على الهاتف]({mobile})"
    if dropped:
        entries = []
        for item in dropped:
            label = item.get("channel") or item["kind"]
            if item.get("source"):
                label = f"[{label}]({item['source']})"
            entries.append(f"{label} ({item['reason']})")
        details = "؛ ".join(entries)
        text += "\n" + t["comment_dropped"].format(n=len(dropped), details=details)
    for a in approx or []:
        if a.get("aligned"):
            continue       # Q13: نافذة طوبقت كلمة بكلمة لم تعد تقديرية
        text += "\n" + t["comment_approx"].format(
            channel=a.get("channel", ""), window=f"{_mmss(a['start'])}–{_mmss(a['end'])}", reason=a["reason"])
    from . import gemini
    if gemini.exhausted() and t.get("comment_gemini_quota"):
        # قضيتا 2035 و2037: رصيد Gemini نفد في هذه التشغيلة، فكل ما يسأله (القائلون، فحص الهوك، الكاريكاتير) تُخطّي بلا طلب
        notes = [*(notes or []), t["comment_gemini_quota"]]
    for n in notes or []:
        # بعض نصوص reel.render.texts تبدأ بـ«- » وبعضها لا: يوحَّد الشكل هنا لا في الإعداد (Issue #1670، Q9)
        text += "\n" + (n if n.startswith("- ") else "- " + n)
    return text


def _on_timeout(path: Path, draft: dict, cfg, deps: Deps, stage: str, renders: list,
                signal_name: str | None = None) -> dict:
    """بلغ التركيب موعد التوقف (19/11): يُسجَّل كمحاولة فاشلة بمرحلته ودقائقه ويُعلَّق، ويُعاد في التشغيلة التالية حتى
    max_attempts. قبله كانت Actions تقتل الوظيفة فلا يُكتب شيء، ويعود الريل queued بلا محاولة محسوبة فيُقتل كل مرة بلا نهاية.
    مقاطعه المنزَّلة باقية في المخبأ فتبدأ التشغيلة التالية من بعدها."""
    t = cfg.path("reel.render.texts")
    label = (cfg.path("reel.render.budget.labels") or {}).get(stage.split(" ")[0], stage) or "?"
    timing = timing_report()
    minutes = round(float(timing.get("minutes", 0) or 0))
    # أوقفته إشارة من خارجه (10/12): السبب الإشارة وآخر قراءة للذاكرة والقرص، لا «موعد التوقف»
    last = (_RESOURCES.get("last") or {}) if signal_name else {}
    if signal_name:
        snap = _note_resources(cfg, label) or last
        res = resource_text(snap) if snap else ""
        reason = t["render_terminated"].format(signal=signal_name, stage=label, minutes=minutes,
                                               resources=res or t.get("resources_unknown", "?"))
        # سطر في ملخص التشغيلة: إن ماتت الآلة قبل الإيداع يبقى أثره في Actions نفسها
        print(f"::error::{reason}", flush=True)
    else:
        reason = t["render_timeout"].format(stage=label, minutes=minutes)
    limit = int(cfg.path("reel.render.max_attempts", 3))
    attempts = int(draft.get("render_attempts") or 0) + 1
    status = "queued" if attempts < limit else "failed"
    changes = {"render_status": status, "render_attempts": attempts, "render_error": reason,
               **({"render_timing": timing} if timing else {}), **({"cost_renders": renders} if renders else {})}
    if status == "failed":
        changes["render_failed_version"] = int(cfg.path("reel.render.version", 1))
    log.warning("توقّف تركيب الريل %s في مرحلة %s: %s", path.stem, label, reason)
    try:
        store.update_draft(path, **changes)
    except Exception as exc:  # noqa: BLE001
        log.warning("تعذّر حفظ مسودة الريل بعد التوقف: %s", str(exc)[:150])
    text = t["comment_render_terminated" if signal_name else "comment_render_timeout"].format(
        stage=label, minutes=minutes, n=attempts, max=limit, cached=len(set(_CLIP_CACHE.get("used") or [])),
        signal=signal_name or "", reason=reason)
    if status == "failed":
        text += "\n" + t["comment_render_timeout_final"]
    if timing.get("stages"):
        labels = cfg.path("reel.render.budget.labels") or {}

        def _named(name: str) -> str:
            head, _, rest = name.partition(" ")
            return " ".join(x for x in (labels.get(head, head), rest) if x)
        text += "\n" + t["comment_render_timing"].format(
            stages=" · ".join(f"{_named(name)} {m}" for name, m in timing["stages"][-12:]))
    issue = _render_comment_issue(draft)
    if issue:
        try:
            deps.comment(int(issue), text)
        except Exception as cexc:  # noqa: BLE001
            log.warning("تعذّر التعليق على القضية %s: %s", issue, str(cexc)[:150])
    return changes


def render_draft(path: Path, draft: dict, cfg, deps: Deps | None = None, *, reels_dir: Path | None = None,
                 workdir: Path | None = None) -> dict:
    """يركّب مسودة ريل واحدة ويحدّث حقولها. لا يرفع أبدًا: أي عطل ← render_status="failed" وrender_error بسببه.
    المجلد المؤقت للمقاطع الخام يُحذف نجح التركيب أو فشل."""
    if draft.get("chat_edition"):
        from . import reel_chat
        cfg = reel_chat.render_config(cfg)
        deps = reel_chat.render_deps(deps or Deps(), cfg)
    else:
        deps = (deps or Deps()).resolved(cfg)
    reels_dir = Path(reels_dir) if reels_dir else REELS_DIR
    tmp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="reel_render_"))
    tmp.mkdir(parents=True, exist_ok=True)
    dropped: list = []
    approx: list = []
    notes: list = []
    keep_files = False
    from . import costs
    cost_before = costs.snapshot()

    def _cost_renders() -> list:
        # كل محاولة تركيب مدفوعة نجحت أو فشلت (costs)، فتُضاف إلى ما سبقها لا تحلّ محله؛ المجموع في سطر الكلفة
        d = costs.delta(cost_before)
        prior = [r for r in draft.get("cost_renders") or [] if isinstance(r, dict)]
        return prior + ([dict(d, at=datetime.now(timezone.utc).isoformat())] if d else [])

    deadline = job_deadline(cfg) if cfg.path("reel.render.budget.enabled", False) else None
    _cache_open(cfg, reels_dir)
    disarm_alarm = _arm_watchdog(deadline)
    disarm_term = _arm_terminate()
    resources_start(cfg, [tmp, reels_dir])
    _RESOURCES.update(diag_dir=str(Path(reels_dir) / "_diag") if reels_dir else None, draft=path.stem)

    def disarm():
        disarm_alarm()
        disarm_term()
        resources_stop()
    try:
        from . import reel_window
        if reason := reel_window.draft_error(draft):
            raise ValueError(reason)
        result = {"render_status": "rendered", **_render(path, draft, cfg, deps, reels_dir, tmp, dropped, approx, notes)}
        if timing := timing_report():
            result["render_timing"] = timing
        _cache_clear_used()     # نجح التركيب: مقاطعه في المخبأ لم تعد لازمة فلا تُرفع إلى المستودع الخاص
    except RenderTimeout as exc:
        disarm()
        return _on_timeout(path, draft, cfg, deps, exc.stage, _cost_renders(), signal_name=getattr(exc, "signal_name", None))
    except ClipDownloadFailed as exc:
        # لا ريل ناقص: لا ملف جديد ولا مساس بـreel_file السابق؛ يُعاد في التشغيلة التالية حتى max_attempts
        shutil.rmtree(tmp, ignore_errors=True)
        t = cfg.path("reel.render.texts")
        limit = int(cfg.path("reel.render.max_attempts", 3))
        attempts = int(draft.get("render_attempts") or 0) + 1
        if exc.proxy:
            # قرار صاحب المشروع 6/11: لا إعادة تلقائية ولا محاولة تُحسب؛ ينتظر حتى يعيد وسم approved بعد تجديد الرصيد
            # (publish.resume_proxy_waits)، والذكر في التعليق يصله بريدًا
            changes = {"render_status": "waiting_proxy", "render_error": exc.reason}
            mention = str(cfg.path("reel.render.proxy_wait.notify", "") or "").strip()
            text = t["comment_proxy_exhausted"].format(notify=f"{mention} " if mention else "", channel=exc.channel)
            # الإشعار في الصندوق لا في القضية: ذكرٌ فيها يُشرك صاحب المشروع فيصله بريد كل تعليق بعده (16/11)
            notify.say("render_proxy", cfg, _render_comment_issue(draft), title=_notify_title(draft))
        elif attempts < limit:
            changes = {"render_status": "queued", "render_attempts": attempts}
            text = t["comment_download_retry"].format(channel=exc.channel, n=attempts, max=limit)
        else:
            changes = {"render_status": "failed", "render_attempts": attempts, "render_error": exc.reason,
                       "render_failed_version": int(cfg.path("reel.render.version", 1))}
            text = t["comment_download_failed"].format(channel=exc.channel, max=limit, reason=exc.reason)
        log.warning("تأجيل تركيب الريل %s: %s", path.stem, exc.reason)
        if renders := _cost_renders():
            changes["cost_renders"] = renders
            if line := costs.reel_line({**draft, "cost_renders": renders}, cfg):
                text += "\n" + line
        if not exc.proxy:
            if changes["render_status"] == "queued" and exc.confirmation:
                text += "\nطلب يوتيوب تأكيد تسجيل الدخول."
            changes["render_missing"] = exc.missing
            text += f"\nالمقاطع المحفوظة في المخبأ · {len(set(_CLIP_CACHE['used']))}"
        store.update_draft(path, **changes)
        issue = _render_comment_issue(draft)
        if issue and changes["render_status"] == "failed" and draft.get("editorial_date"):
            from . import reel_media
            disarm()
            text += "\n" + reel_media.reselect(path, {**draft, **changes}, exc.missing, cfg)
        if issue:
            try:
                deps.comment(int(issue), text)
            except Exception as cexc:  # noqa: BLE001
                log.warning("تعذّر التعليق على القضية %s: %s", issue, str(cexc)[:150])
        return changes
    except Exception as exc:  # noqa: BLE001 -- failed يجب أن يحمل سببه ويُحيى بـ--retry
        reason = reel_clips.scrub_text(str(exc))
        reason = " ".join(reason.split())[:300] or exc.__class__.__name__
        # الحارس قتل ffmpeg متضخمًا: السبب هو الذاكرة لا رسالة ffmpeg المبتورة (-9)
        reason = ffmpeg_killed_reason(cfg) or reason
        log.error("فشل تركيب الريل %s: %s", path.stem, reason)
        keep_files = isinstance(exc, reel_quality.ReelQualityError)
        result = {"render_status": "failed", "render_error": reason,
                  "render_failed_version": int(cfg.path("reel.render.version", 1))}
        if timing := timing_report():
            result["render_timing"] = timing
    finally:
        disarm()
        shutil.rmtree(tmp, ignore_errors=True)
    if deps.voice_session is not None and (vline := deps.voice_session.note()):
        notes.append(vline)
    if getattr(deps, "spoken_names", None):
        notes.append(cfg.path("reel.render.texts.comment_latin_names").format(
            names="، ".join(f"{ar} ← {lat}" for ar, lat in deps.spoken_names[:6])))
    # القناة حقل عرض للتعليق وحده؛ المحفوظ على المسودة {point_id, kind, start, end, reason}
    approx_saved = [{k: v for k, v in a.items() if k != "channel"} for a in approx]
    changes = {**result, "render_dropped": dropped, "render_approx": approx_saved,
               "rendered_at": datetime.now(timezone.utc).isoformat()}
    remove = ((["render_error", "render_failed_version", "render_missing"] + ([] if "render_broll" in result else ["render_broll", "broll_scan"])
               + ([] if "render_spans" in result else ["render_spans"])
               + [k for k in (*RENDER_KEYS, "reel_gif") if k not in result] + ["render_roster_rebuild"])
              if result["render_status"] == "rendered"
              else [] if keep_files else ["reel_file", "reel_gif", "duration_seconds"])
    if renders := _cost_renders():
        changes["cost_renders"] = renders
    cost_line = costs.reel_line({**draft, "cost_renders": renders}, cfg)
    text = _comment_text(cfg, draft, result, dropped, approx, notes + ([cost_line] if cost_line else []))
    ok = result["render_status"] == "rendered"
    if ok:
        changes["render_notes"] = text.split("\n")
        # The review body already provides its own copy block. Keep it out of bulleted notes.
        from . import reel_preview
        text += "\n\n" + reel_preview.browser_link(result["reel_file"], cfg)
    updated = store.update_draft(path, remove=remove, **changes)
    issue = _render_comment_issue(updated or draft)
    if not ok:
        issue, extra = None, ""
        if extra:
            text += "\n\n" + extra
    # «انشر فورًا» من المرحلة 2 (Issue #1538، W4): تركيب ناجح لمسودة publish_on_render ينشر في الحال بلا قضية مراجعة
    # الفيديو، ويُعلَّق بالنتيجة على قضية المرحلة 2. فشل النشر يفتح قضية المراجعة بسطر الفشل (إعادة approved عليها تعيد
    # المحاولة). فشل التركيب لا يصل هنا: publish_on_render يبقى فيُنشر إن نجح تركيب لاحق.
    if ok and updated.get("publish_on_render") and "editorial_date" not in updated:
        published = _publish_on_render(path, updated, cfg, deps, text)
        if published:
            return result
        updated = store.load_draft(path.stem)[1] if store.load_draft(path.stem) else updated
    # تركيب ناجح ← قضية مراجعة الريل (Issue #1469، R4a): تُفتح أو يُعاد كتابة جسمها ويُعلَّق عليها بدل قضية المرحلة 2؛
    # فشل فتحها لا يُفشل التركيب والتعليق يبقى على قضية المرحلة 2 احتياطًا
    if ok and cfg.path("reel.review.enabled", True):
        try:
            from . import reel_review
            issue = reel_review.open_or_update(path, updated, cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر فتح قضية مراجعة الريل %s: %s", path.stem, str(exc)[:150])
    if issue:
        try:
            deps.comment(int(issue), text)
        except Exception as exc:  # noqa: BLE001 -- التعليق إخبار لا شرط للتركيب
            log.warning("تعذّر التعليق على القضية %s: %s", issue, str(exc)[:150])
    return result


def _after_failure(path: Path, draft: dict, dropped: list, cfg, issue):
    """تركيب فشل: أين يُعلَّق، وما يُضاف إلى التعليق. قضية 1881: فشل ريل موضوع العناوين لأن مقاطعه حُذفت، وعُلّق السبب على
    قضية سيناريو مغلقة لم يرها أحد. ريل موضوع عناوين سقطت مقاطعه ← تُعاد فتح قضية اختيار الأسئلة نفسها بلا المقاطع الساقطة
    (meta_script.reopen_after_render) ويُعلَّق عليها؛ وغيره ← قضيته تُعاد فتحها إن كانت مغلقة. لا يرفع أبدًا."""
    from . import review
    t = cfg.path("reel.render.texts") or {}
    if draft.get("meta_topic_id") and dropped:
        try:
            from . import meta_script
            res = meta_script.reopen_after_render(path, draft, dropped, cfg)
        except Exception as exc:  # noqa: BLE001 -- إعادة الفتح إخبار لا شرط
            log.warning("تعذّرت إعادة فتح قضية الأسئلة للريل %s: %s", path.stem, str(exc)[:150])
            res = None
        if res:
            return res["issue"], t.get("comment_reselect", "").format(n=res["excluded"])
    if issue and cfg.path("reel.render.reopen_failed_issue", True):
        try:
            if review.issue_state(int(issue)) == "closed":
                review.reopen_issue(int(issue))
                review.remove_label(int(issue), "approved")
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّرت إعادة فتح القضية %s: %s", issue, str(exc)[:150])
    return issue, ""


def _publish_on_render(path: Path, draft: dict, cfg, deps: Deps, notes_text: str) -> bool:
    """ينشر ريلًا اعتُمد بـ«انشر فورًا» بعد تركيبه (Issue #1538، W4). يعيد True إن نُشر (وانتهى الأمر)، وFalse إن فشل
    النشر فتُفتح قضية المراجعة بالمسار القائم. publish_on_render يُزال في الحالتين: التركيب نجح والمحاولة جرت."""
    from . import publish
    t = cfg.path("reel.review", {}) or {}
    title = (draft.get("script") or {}).get("title") or draft.get("title", draft["id"])
    d = store.update_draft(path, status="approved_reel")
    ok, info = False, ""
    try:
        ok, info = publish.publish_reel_draft(path, d, cfg)
    except Exception as exc:  # noqa: BLE001 -- عطل غير متوقع يُعامَل فشل نشر قابلًا لإعادة المحاولة
        info = " ".join(str(exc).split())[:300] or exc.__class__.__name__
        store.update_draft(path, status="failed", error=info, failed_stage="facebook_reel",
                           failed_at=datetime.now(timezone.utc).isoformat())
    store.update_draft(path, remove=["publish_on_render"])
    if not ok:
        log.warning("فشل نشر الريل %s بعد تركيبه: %s", path.stem, info[:150])
        return False
    issue = draft.get("stage2_issue") or draft.get("review_issue")
    if issue:
        line = t.get("published", "").format(title=title, url=info)
        if path_line := publish.reel_path_line(draft["id"], cfg):
            line += "\n" + path_line
        try:
            deps.comment(int(issue), line + "\n\n" + notes_text)
        except Exception as exc:  # noqa: BLE001 -- التعليق إخبار لا شرط للنشر
            log.warning("تعذّر التعليق على القضية %s: %s", issue, str(exc)[:150])
    return True


# ───────────────────────────── الطابور ─────────────────────────────


def _newest_first(stamp) -> tuple:
    """مفتاح فرز تنازلي لنص زمني: الأحدث أولًا، وبلا ختم آخرًا."""
    return (0, tuple(-ord(c) for c in stamp)) if stamp else (1, ())


def queued_reels(cfg=None) -> list[tuple[Path, dict]]:
    """مسودات الريل المنتظرة التركيب، الأقدم اعتمادًا أولًا. مع cfg تُضاف المعتمدة المُركَّبة بنسخة أقدم من
    reel.render.version (أو بلا نسخة) فتُعاد كأنها queued؛ المنشور والمرفوض وغير المعتمد لا يُمسّ."""
    import json
    version = int(cfg.path("reel.render.version", 1)) if cfg is not None else None
    out = []
    for p in sorted(store.DRAFTS_DIR.glob("*/*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        # superseded (Issue #1532) ليس منتظرًا للتركيب ولو بقي render_status="queued"
        if d.get("format") != "reel" or d.get("status") == "superseded":
            continue
        # S11: رفع النسخة لا يعيد تركيب ريل مُركَّب إلا إن طُلب (rerender_stale)، بقرار صاحب المشروع «الإصلاح للقادم فقط»:
        # كل إعادة تكلّف دقائق Actions ونداءات نموذج لريلات قد لا تُنشر أبدًا، والفاشل وحده يُحيا لأن سببه قد يكون ما أُصلح
        stale = (version is not None and bool(cfg.path("reel.render.rerender_stale", False))
                 and d.get("status") == "approved_script" and d.get("render_status") == "rendered"
                 and int(d.get("render_version") or 0) < version)
        # failed بنسخة أقدم يُحيا تلقائيًا (Issue #1406): سببه قد يكون عطلًا أُصلح في النسخة الجديدة
        revive = (version is not None and d.get("status") == "approved_script" and d.get("render_status") == "failed"
                  and max(int(d.get("render_version") or 0), int(d.get("render_failed_version") or 0)) < version)
        if d.get("render_status") == "queued" or stale or revive:
            out.append((p, d))
    # مجموعتان (Issue #1423): المنتظر أولًا ثم المعاد تركيبه (stale وrevive)، وداخل كل مجموعة الأحدث اعتمادًا أولًا
    # retried_last (19/11): المؤجَّل لعطل تنزيل بعد ما لم يُجرَّب، كي لا يحجب تكرارُ عطله الريلات خلفه
    late = bool(cfg.path("reel.render.retried_last", False)) if cfg is not None else False
    out.sort(key=lambda pd: (pd[1].get("render_status") != "queued",
                             late and int(pd[1].get("render_attempts") or 0) > 0,
                             _newest_first(pd[1].get("approved_script_at")), pd[0].name))
    return out


def pending_batch(cfg) -> list[tuple[Path, dict]]:
    """ما تركّبه تشغيلة --pending: المنتظر ثم المعتمد بنسخة أقدم، حتى reel.render.max_per_run."""
    out = []
    for path, d in queued_reels(cfg)[: int(cfg.path("reel.render.max_per_run", 1))]:
        if d.get("render_status") == "failed":
            d = store.update_draft(path, remove=["render_error"], render_status="queued", render_attempts=0)
        out.append((path, d))
    return out


def open_missing_reviews(cfg) -> int:
    """يفتح قضية المراجعة لكل ريل مركَّب قبل R4a ولا قضية له (Issue #1472، R4b). فتح قضية لا تركيب فيه ولا ffmpeg ولا
    يوتيوب، فلا يُحسب في reel.render.max_per_run؛ وعطل واحد لا يوقف الباقي. يعيد عدد ما فُتح."""
    import json
    if not cfg.path("reel.review.enabled", True):
        return 0
    from . import reel_review
    opened = 0
    for p in sorted(store.DRAFTS_DIR.glob("*/*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if (d.get("format") != "reel" or d.get("status") != "approved_script" or d.get("render_status") != "rendered"
                or d.get("reel_review_issue") or not d.get("reel_file")):
            continue
        try:
            reel_review.open_or_update(p, d, cfg)
            opened += 1
        except Exception as exc:  # noqa: BLE001 -- قضية لا تُفتح تُعاد في التشغيلة التالية
            log.warning("تعذّر فتح قضية مراجعة الريل %s: %s", p.stem, str(exc)[:150])
    return opened


def retry(draft_id: str, cfg) -> bool:
    """يعيد ريلًا failed إلى queued (failed يجب أن يُحيا بإصلاح سببه)."""
    found = store.load_draft(draft_id)
    if not found or found[1].get("render_status") != "failed":
        return False
    store.update_draft(found[0], remove=["render_error", "render_dropped", "render_approx", "render_spans", *RENDER_KEYS],
                       render_status="queued", render_attempts=0)
    return True


def continue_pending(cfg, dispatch=None) -> list[str]:
    """تشغيلة تالية لما أوقفه موعد التوقف (قضية 1954، 20/11): التعليق يقول «يُعاد في التشغيلة التالية» ولا تشغيلة تالية،
    لأن «تركيب الريل» لا يجري إلا بإطلاق، فبقي الريل queued بلا أحد يركّبه. بعد الإيداع (خطوة مستقلة) يُطلق التركيب مرة إن بقي
    ريل منتظر جُرّب قبلُ (render_attempts > 0) ولم يبلغ max_attempts؛ فالسلسلة محدودة بعدد المحاولات وريل لم يُجرَّب بعد له
    إطلاقه من الاعتماد. يعيد معرّفات ما أُطلق له، ولا يرفع. `deadline.auto_continue: false` ← لا شيء."""
    if not cfg.path("reel.render.deadline.auto_continue", False):
        return []
    limit = int(cfg.path("reel.render.max_attempts", 3))
    ids = [p.stem for p, d in queued_reels(cfg)
           if d.get("render_status") == "queued" and d.get("status") == "approved_script"
           and (0 < int(d.get("render_attempts") or 0) < limit
                or (not d.get("render_attempts") and 0 < int(d.get("render_deferrals") or 0) < limit))]
    if os.getenv("TRENDNEWS_MORE_EDITORIAL") == "1":
        ids.append("بقية المواضيع المختارة")
    if not ids:
        return []
    try:
        if dispatch is None:
            from . import review
            ref = os.environ.get("GITHUB_REF_NAME") or "main"
            review.dispatch_workflow(str(cfg.path("reel.render.workflow_file", "reel-render.yml")), ref)
        else:
            dispatch()
    except Exception as exc:  # noqa: BLE001 -- الإطلاق تحسين؛ الريل يبقى queued ويُشغَّل يدويًا
        log.warning("تعذّر إطلاق تشغيلة تركيب تالية: %s", str(exc)[:150])
        return []
    log.info("أُطلقت تشغيلة تركيب تالية لـ: %s", ", ".join(ids))
    return ids


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="تركيب الريل mp4 من السيناريو المعتمد (بلا نشر)")
    ap.add_argument("--pending", action="store_true", help="ركّب المنتظر (حتى reel.render.max_per_run)")
    ap.add_argument("--retry", metavar="ID", help="أعد ريلًا failed إلى queued")
    # الأسئلة في خطوة مستقلة قبل التركيب يتبعها رفعها (قضية 1847): وإلا بقيت في ذاكرة التشغيلة حتى ينتهي تركيب الريلات
    ap.add_argument("--skip-qa", action="store_true", help="لا تستخرج أسئلة المواضيع (خطوة مستقلة قبلها)")
    # بعد إيداع المسودات (قضية 1954): الإطلاق قبل الإيداع يسحب main بلا حالة الريل (درس W5)
    ap.add_argument("--continue", dest="cont", action="store_true", help="أطلق تشغيلة تالية لريل أوقفه موعد التوقف")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    if not args.pending:
        return 0
    path = Path("drafts/2026-12-27/c0586ac1091f.json").resolve()
    draft = json.loads(path.read_text())
    assert draft["chat_edition"] and not draft.get("publish_on_render")
    assert not (REELS_DIR / "2026-12-27/c0586ac1091f-v4.mp4").exists()
    cfg["reel"]["review"]["enabled"] = False
    cfg["reel"]["texts"]["closing_label"] = ""
    for k in ("review_issue", "reel_review_issue", "stage2_issue"):
        draft.pop(k, None)
    import subprocess
    root = REELS_DIR.parent
    rev = "cde4b494a5b12a152d412b45a2b4a01657c79d7e"
    git = ["git","-C",str(root)]
    try:
        subprocess.run(git + ["fetch","-q","--depth=1","origin",rev],check=True)
        for name in ("JQzuQ-w53Kg_1637_1660_720.mp4","rqYDoYIRnOY_314_345_720.mp4"):
            dest = REELS_DIR / "_cache" / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(subprocess.check_output(git+["show",rev+":reels/_cache/"+name]))
    except subprocess.CalledProcessError:
        log.warning("Original cache unavailable, using normal downloader")
    result = render_draft(path, draft, cfg, Deps(comment=lambda *a: None))
    print(result.get("render_status"), result.get("duration_seconds"))
    return 0 if result.get("render_status") == "rendered" else 1
    if args.cont:
        ids = continue_pending(cfg)
        print(f"أُطلقت تشغيلة تالية لـ: {', '.join(ids)}" if ids else "لا ريل ينتظر تشغيلة تالية")
        return 0
    if args.retry:
        ok = retry(args.retry, cfg)
        print(f"{'أُعيد إلى queued' if ok else 'لا ريل failed بهذا المعرّف'}: {args.retry}")
    if args.pending:
        # أسئلة مواضيع العناوين أولًا (meta_qa): التشغيلة الوحيدة التي فيها البروكسي والمستودع الخاص وصلاحية القضايا معًا؛
        # لا تُسقط التركيب أبدًا
        if not args.skip_qa:
            from . import meta_qa
            meta_qa.process_safe(cfg)
        try:
            from . import reel_recovery
            reel_recovery.process(cfg)
        except Exception:
            log.exception("تعذّرت معالجة طلبات إعادة المراجعة")
        try:
            from . import reel_editorial
            reel_editorial.process_pending(cfg)
        except Exception:
            log.exception("تعذّرت معالجة السيناريوهات الموحّدة")
        # مؤثرات الريل تُولَّد مرة واحدة هنا (المرحلة 3): التشغيلة الوحيدة التي فيها مفتاح ElevenLabs وتودِع مجلد الريلات؛ لا ترفع
        from . import reel_sfx
        sfx = reel_sfx.ensure_safe(cfg)
        if sfx.get("generated"):
            print(f"🔊 وُلّد {len(sfx['generated'])} مؤثرًا صوتيًا في reels/_sfx")
        pruned = prune_old_reels(cfg)
        if pruned["deleted"]:
            print(f"🗑️ حُذف {pruned['deleted']} ملف ريل أقدم من شهر ({pruned['bytes'] / 1e6:.0f} MB)"
                  + (f"، وبقي {pruned['kept']} لريلات تنتظر المراجعة أو النشر" if pruned["kept"] else ""))
        opened = open_missing_reviews(cfg)
        if opened:
            print(f"فُتحت {opened} قضية مراجعة لريلات مركَّبة سابقًا")
        batch = pending_batch(cfg)
        failed = False
        for path, draft in batch:
            # ريل لا يبدأ بلا وقت كافٍ لإتمامه (19/11): البدء ثم القتل يضيّع المحاولة والدقائق معًا
            deadline = job_deadline(cfg)
            need = float(cfg.path("reel.render.deadline.min_start_minutes", 0) or 0) * 60.0
            if deadline is not None and deadline - time.time() < need:
                print(f"{path.stem}: لم يبدأ التركيب — بقي {max(deadline - time.time(), 0) / 60:.0f} دقيقة فقط من التشغيلة")
                # تشغيلة 177 (11/12): ريل لم يبدأ لا محاولة محسوبة له، فلم يُطلق `--continue` تشغيلة تالية وبقي queued بلا أحد
                # يركّبه. يُعدّ التأجيل فتلتقطه التشغيلة التالية حتى max_attempts تأجيلًا (لا حلقة بلا نهاية إن كان الموعد كاذبًا)
                try:
                    store.update_draft(path, render_deferrals=int(draft.get("render_deferrals") or 0) + 1,
                                       render_deferred_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                except Exception as exc:  # noqa: BLE001 -- العدّ تحسين؛ لا يُسقط التشغيلة
                    log.warning("تعذّر تسجيل تأجيل %s: %s", path.stem, str(exc)[:120])
                break
            res = render_draft(path, draft, cfg)
            failed |= res["render_status"] == "failed"
            print(f"{path.stem}: {res['render_status']} {res.get('render_error', '')}")
            if _TERMINATED["signal"]:
                # أُوقفت العملية من خارجها: لا يبدأ ريل آخر، والخروج بفشل كي تظهر الخطوة فاشلة
                print(f"أُوقف التركيب بإشارة {_TERMINATED['signal']} فلم يُبدأ ريل آخر")
                return 143
        if not batch:
            print("لا ريل منتظر التركيب")
        return int(failed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
