"""واجهة المراجعة: إنشاء Issue على GitHub يعرض المسودات وصورها لاعتمادها."""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

from . import store
from .config import env

log = logging.getLogger(__name__)

API = "https://api.github.com"
ID_MARKER = re.compile(r"<!--\s*draft:([0-9a-f]+)\s*-->")
# علامة مربع «انشره كريل» القديم (أُزيل في Issue #1336): تبقى لتتخطى parse_approved سطره في
# قضية فُتحت قبل ذلك، لا لقراءة اختياره
REEL_MARKER = re.compile(r"<!--\s*reel:([0-9a-f]+)\s*-->")
# مربع «أعد المحاولة» في Issue إحياء الفشل (Issue #959) — صيغة منفصلة
# (revive:) لا draft: كي لا يلتقطه parse_approved/all_draft_ids المعدَّان
# لـIssue المراجعة/النهائي فقط، فيعالج publish.main الإحياء عبر cmd_revival
# وحده بصرف النظر عن أي Issue آخر يحمل معرّف المسودة نفسه.
REVIVE_MARKER = re.compile(r"<!--\s*revive:([0-9a-f]+)\s*-->")
# مربع «اعرض البطاقة قبل النشر» في المراجعة الأولية، ومربع «أعده للمراجعة
# الأولية» في المراجعة النهائية (Issue #858، الجزء الثاني من اثنين).
CARD_MARKER = re.compile(r"<!--\s*card:([0-9a-f]+)\s*-->")
BACK_MARKER = re.compile(r"<!--\s*back:([0-9a-f]+)\s*-->")
CHECKED_LINE = re.compile(r"^\s*[-*]\s*\[([ xX])\]", re.MULTILINE)
# كتلة النص القابلة للتحرير: <!-- cap:المعرّف --> ... <!-- /cap:المعرّف -->
# (Issue #752) — DOTALL كي تمتد المطابقة عبر أسطر الكتلة كاملة، وbackreference
# \1 كي لا تلتقط كتلة معرّف آخر بالخطأ حين يتجاور منشوران في نفس نصّ الـ Issue.
CAP_MARKER = re.compile(
    r"<!--\s*cap:([0-9a-f]+)\s*-->(.*?)<!--\s*/cap:\1\s*-->", re.DOTALL)


def _repo() -> str:
    return env("GITHUB_REPOSITORY", required=True)  # type: ignore[return-value]


def _headers() -> dict:
    token = env("GITHUB_TOKEN", required=True)
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def sort_by_score(rows: list, key=lambda item: item) -> list:
    """يرتّب صفوف عرض (مسودات أو مرشحين) تنازليًا بحقل ``score`` — نفس
    الحقل المعروض للمراجع في نصّ الـIssue (Issue #874)، لا بترتيب القراءة
    من القرص (بصمة زمنية عشوائية فعليًا في اسم الملف). عنصر بلا ``score``
    رقمي يُعامَل كأدنى قيمة فيُوضع في الذيل بلا انهيار؛ ``sorted`` مستقرّ
    في بايثون فالتعادل يحافظ على ترتيب القراءة الأصلي بين تشغيلتين."""
    def score_of(item) -> float:
        value = key(item).get("score")
        try:
            return float(value)
        except (TypeError, ValueError):
            return float("-inf")
    return sorted(rows, key=score_of, reverse=True)


def raw_url(repo: str, branch: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"


def blob_url(repo: str, branch: str, path: str) -> str:
    return f"https://github.com/{repo}/blob/{branch}/{path}"


# ──────────────────────────── بناء نص المراجعة ────────────────────────────


def has_stage1(draft: dict) -> bool:
    """هل يُعرض على المسودة خيار go1 (العودة إلى الترشيح)؟ الأخبار دائمًا
    (Issue #1184)؛ التحليل حين تحمل المسودة topic_id (Issue #1187) — موضوعها
    محفوظ في ملف مواضيع فيمكن إعادته. مسودة تحليل قديمة بلا topic_id لا موضوع
    لها تعود إليه، والبقية بلا مرحلة ترشيح أصلًا. نقطة واحدة تقرؤها قضيتا
    المرحلتين لكل المسارات كي لا تفترق القاعدتان."""
    origin = store.origin_of(draft)
    if origin == "analysis":
        return bool(draft.get("topic_id"))
    # «هام» (Issue #1221): نقطته محفوظة في state/important فيمكن إعادتها إلى قضية ترشيح جديدة
    return origin in ("news", "important")


def caption_details(d: dict, summary: str) -> list[str]:
    """كتلة <details> لنص المنشور القابل للتحرير (علامات cap:) — مشتركة بين
    قضيتي الأخبار وقضية التحليل كي لا تُنسخ."""
    return [
        f"  <details><summary>{summary}</summary>",
        "",
        f"  <!-- cap:{d['id']} -->",
        "  ```",
        *[f"  {line}" for line in d["caption"].splitlines()],
        "  ```",
        f"  <!-- /cap:{d['id']} -->",
        "",
        "  </details>",
        "",
    ]


def headline_boxes(d: dict, intro: str, note: str | None = None) -> list[str]:
    """مربعات اختيار العنوان (hl:) — الأول معلَّم افتراضيًا. تعيد قائمة فارغة
    لمسودة بلا عناوين. ``intro`` سطر التقديم و``note`` سطر اختياري بعد المربعات."""
    headlines = d.get("headlines") or []
    if not headlines:
        return []
    selected = d.get("headline_selected", 0)
    lines = [f"  {intro}", ""]
    for h_idx, headline in enumerate(headlines):
        mark = "x" if h_idx == selected else " "
        lines.append(f"  - [{mark}] {h_idx + 1}. {headline}  <!-- hl:{d['id']}:{h_idx} -->")
    lines.append("")
    if note:
        lines += [f"  <sub>{note}</sub>", ""]
    return lines


def warnings_block(d: dict) -> list[str]:
    """قسم «⚠️ تنبيهات للمراجعة» (Issue #1233 لمسودة «هام»، ثم لكل المسارات في Issue #1252): تنبيهات
    الكود في المسودة (جمل بلا سند، أسماء لم تُحسم) بنصها، وتحتها سطر «✏️ صُحّح اسم» لكل اسم صُحّح
    آليًا. للمراجع وحده — لا يدخل النص المنشور ولا يمنع النشر. بلا تنبيهات ولا تصحيحات: لا شيء."""
    from .names_audit import corrections_lines
    from .editor import render_lines
    fixes = corrections_lines(d)
    out: list[str] = render_lines(d)     # «🧑⚖️ مراجعة المحرر» قبل التنبيهات (Issue #1326)
    if d.get("warnings"):
        out += ["  ⚠️ تنبيهات للمراجعة:", "", *[f"  - {w}" for w in d["warnings"]], ""]
    if fixes:
        out += [*[f"  {line}" for line in fixes], ""]
    return out


def build_issue_body(drafts: list[dict], repo: str, branch: str = "main",
                     cfg=None) -> str:
    """نص قضية المرحلة 2 (Issue #1182): لا مربع فوق بيانات الخبر؛ الانتقال
    كله في كتلة stages.options_block أسفل الخبر، والصورة بحقل رابط بلا مربع.
    خيار العودة إلى الترشيح (go1) لمسودات الأخبار (Issue #1184) ولمسودة
    التحليل التي تحمل topic_id (Issue #1187)؛ غيرها بلا مرحلة ترشيح."""
    # استيراد مؤجَّل: stages تستورد review على مستوى الوحدة فالعكس يدور.
    from . import stages
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    run_id = os.environ.get("GITHUB_RUN_ID")
    parts = [
        stages.stage_header(2, cfg),
        "",
        cfg.path("stages.explainer", ""),
        "",
        "✏️ لتعديل نصّ منشور: حرّر هذا الـIssue واكتب داخل كتلة النص مباشرة. "
        "النصّ الذي أراه لحظة الاعتماد هو ما يُنشر. ملاحظة: تعديل النص لا "
        "يغيّر البطاقة — البطاقة تحمل العنوان فقط. لو عدّلت النص وعلّمت "
        "عنوانًا معًا، فالعنوان المعلَّم يستبدل السطر الأول.",
        "",
        "---",
        "",
    ]

    id_to_idx = {dd["id"]: i for i, dd in enumerate(drafts, start=1)}

    for idx, d in enumerate(drafts, start=1):
        img_path = d.get("image")
        ar = d["arabic"]
        badge = "🔴 عاجل" if ar.get("urgent") else f"🏷️ {ar.get('category', '')}"
        if d.get("trend_score", 0) >= 0.5:
            badge += " · 🔥 رائج"
        if d.get("velocity", 0) >= 0.5:
            badge += " · 🚀 ينتشر بسرعة"
        if ar.get("angle") == "تفسير":
            badge += " · 🧭 تفسيري"
        if d.get("is_followup"):
            badge += " · ↩️ متابعة"
        if d.get("bucket") == "light":
            badge += " · 🎭 خفيف"
        if d.get("bucket") == "useful":
            badge += " · 💡 نافع"
        if ar.get("category") == "صحة":
            badge += " · 🏥 راجع الادعاءات الطبية"
        if d.get("analysed_sources"):
            badge += f" · 🔬 محلَّل من {len(d['analysed_sources'])} مصادر"
        # عوامل الجذب التحريرية الثلاثة (Issue #876) — تظهر دومًا، حتى
        # عند صفر، فالمراجع يحتاج رؤية غيابها كما يحتاج رؤية حضورها ليضبط
        # الأوزان في config.yaml: selection.appeal بثقة.
        badge += (f" · 💰 أثر {d.get('impact', 0)} · 🫱 قرب {d.get('proximity', 0)}"
                  f" · ✨ تشويق {d.get('intrigue', 0)}")

        # العنوان بلا مربع؛ علامة draft: تبقى عليه وحدها كي يجد
        # review.all_draft_ids معرّفات القضية (الاعتماد كله بعلامات go:).
        parts += [
            f"**{idx}. {ar['post_title']}**  <!-- draft:{d['id']} -->",
            "",
        ]
        if d.get("sibling_id"):
            # Issue #765، بند 3: مقال ومنشور تحقيق من نفس المدخل يظهران
            # كمسودتين منفصلتين تحملان sibling_id متبادلًا — لا واجهة جديدة،
            # خيارات الانتقال القائمة تكفي (اعتمد أحدهما أو كليهما أو لا شيء).
            # تصحيح Issue #769: المسودتان قد لا تتجاوران بين مسودات الأخبار،
            # فالسطر يذكر رقم المنشور المقابل صراحة متى وُجد في نفس الـIssue
            # — لا يكفي القول «بديل لنفس المدخل» بلا تحديد أيّهما.
            sib_idx = id_to_idx.get(d["sibling_id"])
            if sib_idx is not None:
                parts += [f"  🔀 بديل للمنشور رقم {sib_idx} — اعتمد أحدهما أو كليهما أو لا شيء.", ""]
            else:
                parts += ["  🔀 بديل لنفس المدخل — اعتمد أحدهما أو كليهما أو لا شيء.", ""]
        parts += [
            f"  {badge} · مؤشر الترند `{d['score']:.1f}` · المصادر: "
            f"{'، '.join(d['source']['publishers'][:3])}",
            "",
            *([f"  <sub>{d['appeal_note']}</sub>", ""] if d.get("appeal_note") else []),
            *(["  > ⚠️ **مصدره إعلام رسمي/حكومي فقط** — تحقّق من الرواية قبل النشر.",
               ""] if d.get("state_media") else []),
            # تنبيه «قد يكون متجاوَزًا» لمسودة «هام» (Issue #1225): سطر بارز لا يضيع بين الشارات
            *([f"  > {d['superseded_note']}", ""] if d.get("superseded_note") else []),
            *warnings_block(d),
            f"  {image_source_line(d)}",
            "",
        ]
        # البطاقة (image) لم تُبنَ بعد قبل الاعتماد هو الحال العام الآن
        # (Issue #852) -- تُعرَض بدلًا منها أول مرشَّح صورة خام من
        # source.image_candidates عبر رابط الناشر الخارجي مباشرة، لا
        # raw_url/blob_url (لا شيء رُفع للمستودع بعد).
        if img_path:
            parts += [
                f"  <img src=\"{raw_url(repo, branch, img_path)}\" width=\"520\" />",
                "",
                f"  ↳ [الصورة في المستودع]({blob_url(repo, branch, img_path)}) · "
                f"[الخبر الأصلي]({d['source']['link']})",
                "",
                *([f"  🖼️ **بلا صورة للخبر** — البطاقة على خلفية مصممة."]
                  if d.get("has_photo") is False else []),
            ]
        else:
            candidates = (d.get("source") or {}).get("image_candidates") or []
            if candidates:
                parts += [
                    f"  <img src=\"{candidates[0]}\" width=\"520\" />",
                    "",
                    "  <sub>هذه صورة المصدر الخام — البطاقة تُبنى عند الاعتماد.</sub>",
                    "",
                    f"  ↳ [الخبر الأصلي]({d['source']['link']})",
                    "",
                ]
            else:
                parts += [
                    "  🖼️ **المصدر:** بلا صورة من الناشر — ستُستعمل صورة "
                    "تعبيرية حرة عند الاعتماد.",
                    "",
                    f"  ↳ [الخبر الأصلي]({d['source']['link']})",
                    "",
                ]
        parts += caption_details(d, "📝 نص المنشور الكامل")
        # عناوين مقترحة (Issue #756) -- نفس صيغة مسار التحليل
        # (<!-- hl:id:idx -->، الأول معلَّم افتراضيًا)؛ مسودة بقائمة فارغة
        # (فشل النداء، انظر توثيق src/headlines.py) لا تُعرَض لها مربعات.
        # البطاقة هنا مبنية مسبقًا (خلافًا لمسار التحليل) فتحمل عنوانها
        # القصير الخاص بلا صلة بهذا الاختيار.
        parts += headline_boxes(
            d, "📰 **العنوان:** علّم واحدًا — يستبدل السطر الأول من النص.",
            "البطاقة تحمل عنوانها القصير الخاص ولا تتغير باختيارك هنا.")
        parts += [
            stages.image_field(d["id"], cfg),
            "",
            *stages.options_block(2, d["id"], cfg,
                                  has_stage1=has_stage1(d),
                                  urgent=bool(ar.get("urgent"))),
            "",
            "---",
            "",
        ]

    if run_id:
        parts += [
            f"> إن لم تظهر الصور أعلاه (مستودع خاص)، نزّلها من "
            f"[مخرجات التشغيل](https://github.com/{repo}/actions/runs/{run_id}).",
            "",
        ]
    parts.append("<sub>وسم `approved` = نشر المحدد · إغلاق الـ Issue = تجاهل الكل</sub>")
    return "\n".join(parts)


def build_final_review_body(drafts: list[dict], repo: str, branch: str = "main",
                            cfg=None) -> str:
    """نص قضية المرحلة 3 (Issue #858، أُعيد تشكيله في Issue #1182) — يُفتح
    لمن بُنيت بطاقته فعلًا (publish.main يبني البطاقة قبل هذا التفرّع). بلا
    مربعات عناوين (العنوان حُفر على البطاقة)؛ الانتقال كله بكتلة
    stages.options_block (انشر / عد إلى المرحلة 2) والصورة تُستبدل بحقل
    الرابط وحده. العودة تغلب النشر إن اجتمعا لأن الأبكر في stages.ACTIONS
    يغلب."""
    from . import stages
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    parts = [
        stages.stage_header(3, cfg),
        "",
        cfg.path("stages.explainer", ""),
        "",
        "---",
        "",
    ]

    for idx, d in enumerate(drafts, start=1):
        ar = d["arabic"]
        parts += [
            f"**{idx}. {ar['post_title']}**  <!-- draft:{d['id']} -->",
            "",
            *warnings_block(d),
            f"  {image_source_line(d)}",
            "",
        ]
        img_path = d.get("image")
        if img_path:
            parts += [
                f"  <img src=\"{raw_url(repo, branch, img_path)}\" width=\"520\" />",
                "",
                f"  ↳ [الصورة في المستودع]({blob_url(repo, branch, img_path)}) · "
                f"[الخبر الأصلي]({d['source']['link']})",
                "",
            ]
        parts += caption_details(d, "📝 نص المنشور الكامل")
        parts += [
            stages.image_field(d["id"], cfg),
            "",
            *stages.options_block(3, d["id"], cfg,
                                  has_stage1=has_stage1(d),
                                  urgent=bool(ar.get("urgent"))),
            "",
            "---",
            "",
        ]

    parts.append("<sub>وسم `approved` = تنفيذ المعلَّم كما هو بلا تعديل · "
                 "إغلاق الـ Issue = تجاهل الكل</sub>")
    return "\n".join(parts)


ORIGIN_LABELS = {
    "news": "أخبار", "breaking": "عاجل", "request": "طلب",
    "verify": "تحقق", "article": "مقال", "analysis": "تحليل", "important": "هام",
}


def build_revival_body(drafts: list[dict], repo: str, branch: str = "main") -> str:
    """نص Issue إحياء المنشورات التي فشل نشرها على فيسبوك (Issue #959) —
    Issue مستقل عن المراجعة/الاختيار/النهائية، يعرض فشل نشر فيسبوك تحديدًا
    (``failed_stage == "facebook"``، انظر ``open_review._revivable_drafts``)
    بمربع «أعد المحاولة» واحد لكل مسودة (``<!-- revive:id -->``، لا
    ``draft:id`` -- انظر توثيق ``REVIVE_MARKER`` أعلاه). ما لا يُعلَّم عند
    الاعتماد يموت نهائيًا (``revival_declined``، ``publish.cmd_revival``) --
    لا مربع استبعاد هنا كذلك، بنفس مبدأ بقية بوابات المراجعة."""
    parts = [
        "### ♻️ منشورات فشل نشرها",
        "",
        "علّم ما تريد إعادة محاولته ثم ضع وسم `approved`. ما لا تعلّمه يموت "
        "نهائيًا. إغلاق الـIssue بلا وسم = موت الدفعة كلها. إن كان سبب "
        "الفشل التوكن فأصلحه قبل وضع الوسم.",
        "",
        "---",
        "",
    ]

    now = datetime.now(timezone.utc)
    for idx, d in enumerate(drafts, start=1):
        ar = d.get("arabic") or {}
        title = ar.get("post_title") or d.get("id", "?")
        origin_label = ORIGIN_LABELS.get(store.origin_of(d), "؟")

        age_hours = "؟"
        failed_at = d.get("failed_at")
        if failed_at:
            try:
                when = datetime.fromisoformat(failed_at)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                age_hours = f"{(now - when).total_seconds() / 3600:.1f}"
            except ValueError:
                pass

        error_text = (d.get("error") or "")[:120]

        parts += [
            f"- [ ] **{idx}. ♻️ أعد المحاولة — {title}**  <!-- revive:{d['id']} -->",
            "",
            f"  🏷️ {origin_label} · ⏱️ فشل قبل {age_hours} ساعة",
            "",
            f"  ⚠️ {error_text}",
            "",
        ]
        img_path = d.get("image")
        if img_path:
            parts += [
                f"  <img src=\"{raw_url(repo, branch, img_path)}\" width=\"520\" />",
                "",
                f"  ↳ [البطاقة في المستودع]({blob_url(repo, branch, img_path)})",
                "",
            ]
        parts += ["---", ""]

    parts.append("<sub>وسم `approved` = إعادة محاولة المعلَّم · "
                 "إغلاق الـ Issue = موت الدفعة كلها</sub>")
    return "\n".join(parts)


def parse_card_requests(body: str) -> set[str]:
    """معرفات المسودات التي طلب المراجع عرض بطاقتها قبل النشر (Issue #858،
    الجزء الثاني) -- نفس أسلوب parse_back_requests حرفيًا."""
    chosen: set[str] = set()
    for line in body.splitlines():
        marker = CARD_MARKER.search(line)
        if not marker:
            continue
        checkbox = re.search(r"\[([ xX])\]", line)
        if checkbox and checkbox.group(1).lower() == "x":
            chosen.add(marker.group(1))
    return chosen


def parse_back_requests(body: str) -> set[str]:
    """معرفات المسودات التي علّم المراجع «أعده للمراجعة الأولية» عليها في
    Issue المراجعة النهائية (Issue #858) -- نفس أسلوب parse_back_requests حرفيًا."""
    chosen: set[str] = set()
    for line in body.splitlines():
        marker = BACK_MARKER.search(line)
        if not marker:
            continue
        checkbox = re.search(r"\[([ xX])\]", line)
        if checkbox and checkbox.group(1).lower() == "x":
            chosen.add(marker.group(1))
    return chosen


def parse_revival_ids(body: str) -> list[str]:
    """معرفات المسودات التي علّم المراجع «♻️ أعد المحاولة» عليها في Issue
    الإحياء (Issue #959) -- نفس أسلوب parse_back_requests حرفيًا."""
    chosen: list[str] = []
    for line in body.splitlines():
        marker = REVIVE_MARKER.search(line)
        if not marker:
            continue
        checkbox = re.match(r"\s*[-*]\s*\[([ xX])\]", line)
        if checkbox and checkbox.group(1).lower() == "x":
            chosen.append(marker.group(1))
    return chosen


def all_revival_ids(body: str) -> list[str]:
    return REVIVE_MARKER.findall(body)


def parse_approved(body: str) -> list[str]:
    """يستخرج معرفات المسودات التي عُلّم عليها ✔️."""
    approved: list[str] = []
    for line in body.splitlines():
        if REEL_MARKER.search(line):
            continue                      # اختيار الريل لا الاعتماد
        marker = ID_MARKER.search(line)
        if not marker:
            continue
        checkbox = re.match(r"\s*[-*]\s*\[([ xX])\]", line)
        if checkbox and checkbox.group(1).lower() == "x":
            approved.append(marker.group(1))
    return approved


def all_draft_ids(body: str) -> list[str]:
    return ID_MARKER.findall(body)


def parse_captions(body: str) -> dict[str, str]:
    """يقرأ نصوص المنشورات المحرَّرة يدويًا داخل كتل ``<!-- cap:id -->``
    (Issue #752). تسامحها إلزامي — المحرِّر بشر على هاتف، فقد تختفي
    المسافتان البادئتان أو تزيدان أو يتغيّر سطر فارغ: يُقشر حتى مسافتين
    بادئتين من كل سطر فقط (لا أكثر — إزاحة أعمق قد تكون مقصودة في النص
    نفسه)، وتُتجاهل سطور ```‎ فتح/إغلاق الكتلة، ويُعاد الباقي كما هو."""
    out: dict[str, str] = {}
    for draft_id, block in CAP_MARKER.findall(body or ""):
        lines = []
        for raw_line in block.splitlines():
            line = re.sub(r"^ {1,2}", "", raw_line)
            if line.strip() == "```":
                continue
            lines.append(line)
        out[draft_id] = "\n".join(lines).strip("\n")
    return out


def image_source_line(draft: dict) -> str:
    """سطر «المصدر:» مع تنبيه توقف بحث الويب إن بلغ السقف الشهري (يُلحَق بالسطر
    نفسه أيًّا كانت الصورة المستعملة، فالسلسلة تكمل إلى الحرة بعد التخطي)."""
    line = _image_source_line(draft)
    if (draft.get("image_info") or {}).get("web_search_skipped") == "cap":
        line += " (بحث الويب متوقف: بلغ السقف الشهري)"
    return line


def _image_source_line(draft: dict) -> str:
    """سطر «المصدر:» في نص Issue المراجعة (Issue #752، تصحيح Issue #756) —
    يصف من أين جاءت صورة البطاقة (لا الناشر نفسه، ذاك سطر منفصل) قبل
    الاعتماد. يقرأ حقل ``image_info`` الذي تكتبه مواضع بناء البطاقة
    الخمسة/setimage.apply_image؛ غيابه وحده لا يكفي للحكم بـ«مسودة سابقة»:
    مسودة التحليل (youtube_publish.build_draft) تُعرَض في Issue مراجعتها
    **قبل** بناء بطاقتها (Issue #680 — البطاقة تُبنى عند الاعتماد فقط) فلا
    تحمل ``image_info`` ولا ``image`` معًا رغم كونها جديدة تمامًا؛ مسودة
    قديمة فعليًا (من قبل حقل image_info) تحمل ``image`` بلا ``image_info``.
    التمييز إذن بحقل ``image``: غيابه مع غياب image_info = بطاقة لم تُبنَ
    بعد، لا مسودة سابقة."""
    info = draft.get("image_info")
    if info is None:
        if not draft.get("image"):
            if draft.get("manual_image"):
                # رابط حُفظ في المرحلة 2 قبل بناء البطاقة (Issue #1187): يغلب
                # كل درجات سلّم الصورة عند البناء، فيُرى هنا أنه سيُستعمل.
                return ("🖼️ **المصدر:** رابط وضعتَه يدويًا — يُستعمل عند بناء "
                        "البطاقة، والمسؤولية عليك")
            return "🖼️ **المصدر:** البطاقة لم تُبنَ بعد — تُبنى عند الاعتماد"
        return "🖼️ **المصدر:** غير مسجَّل (مسودة سابقة)"
    # صورة خبر عن الموضوع (Issue #1095، مسار التحليل وحده، يخلف خلفية
    # الفيديو الملغاة #1092) -- تُفحَص قبل manual/illustrative/used_original:
    # used_original=False لها دومًا (ليست صورة الناشر الأصلية بنيويًا، انظر
    # imaging.build_post_image) فلا يجوز أن تسقط في فرع "بلا صورة" أدناه
    # فتبدو كخلفية مصممة، ولا في فرع "صورة الناشر — أصلية" فتبدو منسوبة زورًا
    # لناشر المقال (لا ناشر أصلي بنيويًا في مسار التحليل).
    if info.get("kind") == "news_photo":
        publisher = info.get("news_photo_publisher")
        if publisher:
            return (f"🖼️ **المصدر:** صورة من خبر عن الموضوع نفسه (الناشر: {publisher}) "
                    "— ليست صورة مصدر هذا المقال")
        return ("🖼️ **المصدر:** صورة من خبر عن الموضوع نفسه — ليست صورة مصدر هذا المقال")
    if info.get("kind") == "web_search":
        return (f"🖼️ **المصدر:** صورة من بحث الويب (النطاق: {info.get('web_search_domain') or 'غير معروف'}) "
                "— راجعها قبل الاعتماد")
    if info.get("manual"):
        return "🖼️ **المصدر:** رابط وضعتَه يدويًا — المسؤولية عليك"
    if info.get("illustrative"):
        return ("🖼️ **المصدر:** صورة تعبيرية حرة (ويكيميديا/Openverse) — "
                "ليست من مكان الحدث")
    if info.get("used_original"):
        line = "🖼️ **المصدر:** صورة الناشر — أصلية"
        if info.get("composite"):
            line += " · مدمجة من صورتين"
        return line
    return "🖼️ **المصدر:** بلا صورة — البطاقة على خلفية مصممة"


# مربعات اختيار العنوان: <!-- hl:المعرّف:الفهرس --> (نُقلت من
# youtube_publish.py -- Issue #756: مسار الأخبار يحتاج نفس آلية اختيار
# العنوان التي بناها مسار التحليل، فهذه الوحدة -- لا youtube_publish --
# الموضع المشترك الصحيح. youtube_publish.py يستورد الاسمين هنا على مستوى
# الوحدة كي يبقى ``youtube_publish.parse_headline_choice`` قابلًا للنداء
# كما هو من publish.py بلا تغيير في ذلك النداء.
HEADLINE_BOX_RE = re.compile(
    r"^\s*-\s*\[([ xX])\]\s*.*?<!--\s*hl:([0-9a-f]+):(\d+)\s*-->", re.MULTILINE)


def parse_headline_choice(body: str) -> dict[str, int]:
    """يقرأ اختيار المراجع بين العناوين الثلاثة (Issue #680، عُمِّم لمسارات
    الأخبار/الطلب/التحقق/المقال في Issue #756) من نص Issue المراجعة --
    معرّف المسودة ← فهرس العنوان المعلَّم. مسودة لم تُعلَّم على أيّ عنوان
    فيها (لم تظهر في القاموس المُعاد) تبقى على الافتراضي (٠، الأول) عند
    التطبيق. أكثر من عنوان معلَّم لنفس المسودة (خطأ مراجعة أو تعليم يدوي
    غير دقيق) -- آخر مربع معلَّم في ترتيب ظهور النص يفوز، بلا رفض أو
    تحذير: نفس تسامح parse_approved مع أخطاء التنسيق البسيطة."""
    chosen: dict[str, int] = {}
    for mark, draft_id, idx in HEADLINE_BOX_RE.findall(body or ""):
        if mark.lower() == "x":
            chosen[draft_id] = int(idx)
    return chosen


# ──────────────────────────── عمليات GitHub ────────────────────────────


def list_open_issues(label: str, limit: int = 10) -> list[dict]:
    """القضايا المفتوحة بوسم، الأحدث أولًا (صندوق الإشعارات، src/notify.py). ترفع عند العطل."""
    resp = requests.get(f"{API}/repos/{_repo()}/issues", headers=_headers(), timeout=45,
                        params={"labels": label, "state": "open", "sort": "created", "direction": "desc", "per_page": limit})
    resp.raise_for_status()
    return [i for i in resp.json() if not i.get("pull_request")]


def create_issue(title: str, body: str, labels: list[str] | None = None) -> dict:
    repo = _repo()
    resp = requests.post(
        f"{API}/repos/{repo}/issues",
        headers=_headers(),
        json={"title": title, "body": body, "labels": labels or []},
        timeout=45,
    )
    resp.raise_for_status()
    data = resp.json()
    log.info("تم إنشاء Issue #%s للمراجعة", data["number"])
    return data


def comment(issue_number: int, text: str) -> None:
    repo = _repo()
    requests.post(
        f"{API}/repos/{repo}/issues/{issue_number}/comments",
        headers=_headers(),
        json={"body": text},
        timeout=45,
    ).raise_for_status()


def list_comments(issue_number: int) -> list[str]:
    """نصوص تعليقات القضية بترتيبها (الأقدم أولًا). ترفع عند العطل."""
    resp = requests.get(f"{API}/repos/{_repo()}/issues/{issue_number}/comments", headers=_headers(), timeout=45,
                        params={"per_page": 100})
    resp.raise_for_status()
    return [c.get("body") or "" for c in resp.json()]


IMG_BOX_RE = re.compile(r"^(\s*)-\s*\[([ xX])\]\s*(.*?)<!--\s*img:([0-9a-f]+)\s*-->",
                        re.MULTILINE)
IMG_URL_RE = re.compile(r"<!--\s*imgurl:([0-9a-f]+)\s*-->")
URL_RE = re.compile(r"https?://\S+")


def _valid_url(text: str) -> str | None:
    found = URL_RE.search(text)
    if not found:
        return None
    url = found.group(0).rstrip(").,>،")
    parsed = urlparse(url)
    return url if parsed.scheme in ("http", "https") and parsed.netloc else None


def parse_image_requests(body: str) -> list[tuple[str, str]]:
    """
    يقرأ طلبات استبدال الصورة (Issue #1182): رابط http(s) صالح في حقل imgurl
    يكفي وحده بلا مربع. الصيغة القديمة تبقى لقضايا مفتوحة قبل التحديث: خبر
    له مربع img: لا يُطبَّق رابطه إلا إن عُلِّم المربع — وإلا عاد رابط بقي
    بعد فشل (keep_url) يُطبَّق من جديد في كل تعديل.

    الرابط يُلتقط من أي موضع في سطر الحقل، لأن اللصق على الهاتف قد يقع
    قبل العلامة أو بعدها. نص الحقل الفارغ أو أي نص غير رابط لا يُعدّ طلبًا.
    """
    urls: dict[str, str] = {}
    for line in (body or "").splitlines():
        match = IMG_URL_RE.search(line)
        if not match:
            continue
        url = _valid_url(IMG_URL_RE.sub(" ", line))
        if url:
            urls[match.group(1)] = url

    boxes = {draft_id: mark.lower() == "x"
             for _, mark, _, draft_id in IMG_BOX_RE.findall(body or "")}
    # بلا مربع img: لهذا الخبر = الصيغة الجديدة، فيكفي الرابط.
    return [(draft_id, url) for draft_id, url in urls.items()
            if boxes.get(draft_id, True)]


def clear_image_request(body: str, draft_id: str, keep_url: bool = False) -> str:
    """يُفرغ الحقل بعد تنفيذه: وإلا أعاد كل تحرير لاحق تنفيذ الطلب نفسه.
    الحقل الجديد يعود إلى نصّه من stages.image_field؛ القديم (له مربع img:)
    إلى «الرابط:» كما كان."""
    field = None
    if f"<!-- img:{draft_id} -->" not in body:
        from . import stages
        from .config import load_config
        field = stages.image_field(draft_id, load_config())
    lines = []
    for line in body.splitlines():
        if f"<!-- img:{draft_id} -->" in line:
            line = re.sub(r"-\s*\[[xX]\]", "- [ ]", line, count=1)
        elif f"<!-- imgurl:{draft_id} -->" in line and not keep_url:
            indent = line[:len(line) - len(line.lstrip())]
            line = (f"{indent}{field}" if field
                    else f"{indent}الرابط:   <!-- imgurl:{draft_id} -->")
        lines.append(line)
    return "\n".join(lines)


def update_issue_body(issue_number: int, body: str) -> None:
    repo = _repo()
    requests.patch(
        f"{API}/repos/{repo}/issues/{issue_number}",
        headers=_headers(),
        json={"body": body},
        timeout=45,
    ).raise_for_status()


def fetch_issue_body(issue_number: int) -> str:
    repo = _repo()
    resp = requests.get(f"{API}/repos/{repo}/issues/{issue_number}",
                        headers=_headers(), timeout=45)
    resp.raise_for_status()
    return resp.json().get("body") or ""


def close_issue(issue_number: int) -> None:
    repo = _repo()
    requests.patch(
        f"{API}/repos/{repo}/issues/{issue_number}",
        headers=_headers(),
        json={"state": "closed", "state_reason": "completed"},
        timeout=45,
    ).raise_for_status()


def reopen_issue(issue_number: int) -> None:
    """يعيد فتح قضية مغلقة (Issue #1534، W2a). ترفع عند العطل ليقرر المستدعي احتياطه."""
    repo = _repo()
    requests.patch(
        f"{API}/repos/{repo}/issues/{issue_number}",
        headers=_headers(),
        json={"state": "open"},
        timeout=45,
    ).raise_for_status()


def dispatch_workflow(file_name: str, ref: str) -> None:
    """يطلق workflow بـworkflow_dispatch (Issue #1538، W4). ترفع عند العطل ليقرر المستدعي احتياطه."""
    repo = _repo()
    requests.post(
        f"{API}/repos/{repo}/actions/workflows/{file_name}/dispatches",
        headers=_headers(),
        json={"ref": ref},
        timeout=45,
    ).raise_for_status()


def issue_state(issue_number: int) -> str:
    """حالة القضية الآن ("open"/"closed") بطلب GET (Issue #1536، W2b). ترفع عند العطل."""
    repo = _repo()
    resp = requests.get(f"{API}/repos/{repo}/issues/{issue_number}", headers=_headers(), timeout=45)
    resp.raise_for_status()
    return resp.json().get("state") or "open"


def remove_label(issue_number: int, label: str) -> None:
    repo = _repo()
    requests.delete(
        f"{API}/repos/{repo}/issues/{issue_number}/labels/{label}",
        headers=_headers(),
        timeout=45,
    )


def ensure_labels() -> None:
    """ينشئ الوسوم المطلوبة إن لم تكن موجودة."""
    repo = _repo()
    wanted = [
        ("pending-review", "fbca04", "مسودات بانتظار المراجعة"),
        ("pending-selection", "c5def5", "مرشحون بانتظار الاختيار قبل الصياغة"),
        ("youtube-selection", "c5def5", "مواضيع تحليل بانتظار الاختيار قبل الكتابة"),
        ("important-selection", "c5def5", "ترشيح نقاط «هام» بعد الحكم عليها قبل الكتابة"),
        ("final-review", "1d76db", "مراجعة نهائية للبطاقة قبل النشر"),
        ("failed-review", "b60205", "منشورات فشل نشرها بانتظار إعادة المحاولة"),
        ("reel-review", "1d76db", "مراجعة نهائية للريل المركَّب قبل النشر"),
        ("meta-selection", "c5def5", "مواضيع اليوم من عناوين الفيديوهات بانتظار الاختيار"),
        ("meta-topic", "c5def5", "موضوع مختار: أسئلته وإجاباته للريل"),
        ("approved", "0e8a16", "معتمد للنشر"),
        ("rejected", "d73a4a", "مرفوض — سجّل الأسباب"),
        ("published", "5319e7", "تم النشر على فيسبوك"),
    ]
    for name, color, desc in wanted:
        requests.post(
            f"{API}/repos/{repo}/labels",
            headers=_headers(),
            json={"name": name, "color": color, "description": desc},
            timeout=30,
        )
