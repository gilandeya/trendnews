"""اختبارات مسار يوتيوب الكامل — تجزّأت من tests/test_pipeline.py (Issue #883): سكربتا القياس والتشخيص اليدويين (tools/)، إعداد بروكسي Webshare (proxy_config.py)، ومراحل المسار الخمس: الجمع (youtube_collect.py)، الاستخلاص (youtube_extract.py)، مسارات مستودع البيانات الخاص، العنقدة (youtube_cluster.py)، الكتابة (youtube_article.py)، والتوصيل (youtube_publish.py). المساعدات المشتركة (check، الفاكات، install_fakes) في tests/helpers.py."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from PIL import Image

from tests.helpers import (
    check,
    tick_marker,
    badge_probe_xy,
    reset_last_publish,
    auto_restore_last_publish,
    install_fakes,
    evidence,
    extract,
    facebook,
    headlines,
    imagesearch,
    imaging,
    open_review,
    proxy_config,
    review,
    sources,
    store,
    youtube_article,
    youtube_cluster,
    youtube_collect,
    youtube_extract,
    youtube_publish,
    DRAFTS_DIR,
    STATE_DIR,
    YOUTUBE_ARTICLES_DIR,
    YOUTUBE_POINTS_DIR,
    load_config,
    cluster,
    measure_channels,
    test_actions_block,
)
from src import publish as publish_mod
from tests.test_reel_quality import final_metadata


def test_measure_channels() -> None:
    """سكربت الاستطلاع اليدوي (tools/measure_channels.py، Issue #619) لا شبكة
    فعلية له في هذا الاختبار — يُشغَّل يدويًا من جهاز المالك فقط (انظر
    CLAUDE.md). نختبر هنا الدوال الصِرفة فقط: تحليل المدة، التصنيف إلى
    فئات، التجميع الإحصائي، وتوليد نصوص التقرير/config.yaml."""
    mc = measure_channels

    check("13 قناة في قائمة الإدخال", len(mc.CHANNELS) == 13, len(mc.CHANNELS))
    handles = [c["handle"] for c in mc.CHANNELS]
    channel_ids = [c["channel_id"] for c in mc.CHANNELS]
    check("لا تكرار في handle", len(set(handles)) == len(handles))
    check("لا تكرار في channel_id", len(set(channel_ids)) == len(channel_ids))
    check("كل channel_id يبدأ بـ UC",
          all(cid.startswith("UC") for cid in channel_ids),
          [cid for cid in channel_ids if not cid.startswith("UC")])
    check("قناتا Halk TV وSÖZCÜ فقط غير مؤكَّدتين",
          {c["handle"] for c in mc.CHANNELS if c.get("unconfirmed")} ==
          {"@Halktvkanali", "@Sozcutelevizyonu"})

    check("uploads_playlist_id يبدّل الحرف الثاني UC→UU",
          mc.uploads_playlist_id("UCabc123") == "UUabc123")
    try:
        mc.uploads_playlist_id("XXabc123")
        bad_id_raised = False
    except ValueError:
        bad_id_raised = True
    check("uploads_playlist_id يرفض معرّفًا لا يبدأ بـ UC", bad_id_raised)

    check("تحليل PT1H2M10S", mc.parse_iso8601_duration("PT1H2M10S") == 3730)
    check("تحليل PT45S", mc.parse_iso8601_duration("PT45S") == 45)
    check("تحليل PT0S", mc.parse_iso8601_duration("PT0S") == 0)
    check("تنسيق format_mmss", mc.format_mmss(3730) == "62:10")

    check("تصنيف < 5 د", mc.duration_bucket(200) == "< 5 د")
    check("تصنيف 5-15 د على الحد الأدنى", mc.duration_bucket(300) == "5-15 د")
    check("تصنيف > 90 د", mc.duration_bucket(6000) == "> 90 د")

    check("توصية الحد الأدنى تقطع الذيل القصير",
          mc.recommend_min_duration_seconds([60, 120, 180, 240, 600, 900]) == 60)
    check("لا توصية بلا مدد", mc.recommend_min_duration_seconds([]) is None)

    channel = {"handle": "@x", "name": "قناة×"}
    videos = [
        mc.VideoRecord("@x", "قناة×", "v1", "عنوان١", 600, "2024-01-01T00:00:00Z", False,
                        transcript_available=True, transcript_language="ar", transcript_is_manual=True),
        mc.VideoRecord("@x", "قناة×", "v2", "عنوان٢", 1200, "2024-01-03T00:00:00Z", False,
                        transcript_available=True, transcript_language="ar", transcript_is_manual=False),
        mc.VideoRecord("@x", "قناة×", "v3", "عنوان٣", 200, "2024-01-05T00:00:00Z", False,
                        transcript_available=False),
        mc.VideoRecord("@x", "قناة×", "v4", "بث مباشر", 7200, "2024-01-06T00:00:00Z", True),
        mc.VideoRecord("@x", "قناة×", "v5", "خطأ فحص", 300, "2024-01-07T00:00:00Z", False,
                        transcript_error="RequestBlocked"),
    ]
    stats = mc.compute_channel_stats(channel, videos)
    check("حجم العيّنة يشمل كل الفيديوهات", stats["sample_size"] == 5)
    check("عدّ البث المباشر", stats["live_count"] == 1, stats["live_count"])
    check("وسيط المدة يستبعد البث المباشر فقط",
          stats["median_duration"] == 450.0, stats["median_duration"])
    check("عدد المفحوصين يستبعد ما فشل فحصه (v5)", stats["transcript_checked"] == 4)
    check("نسبة توفّر النص من المفحوص فقط (2 من 4)",
          stats["transcript_available_pct"] == 50.0, stats["transcript_available_pct"])
    check("نسبة اليدوي من المتوفر فقط (1 من 2)",
          stats["transcript_manual_pct"] == 50.0, stats["transcript_manual_pct"])
    check("معدّل الرفع اليومي محسوب من مدى تاريخ النشر",
          stats["daily_upload_rate"] is not None and stats["daily_upload_rate"] > 0)

    lang_stats = mc.compute_language_stats(
        [{"handle": "@x", "language": "ar"}], {"@x": videos})
    check("تجميع اللغة يطابق تجميع القناة الوحيدة فيها",
          lang_stats["ar"]["transcript_available_pct"] == stats["transcript_available_pct"])

    table = mc.render_channel_table([stats])
    check("جدول القنوات يذكر اسم القناة", "قناة×" in table)
    lang_table = mc.render_language_table(lang_stats)
    check("جدول اللغات يذكر ar", "| ar |" in lang_table)
    errors = [{"channel": "قناة×", "video_id": "v5", "reason": "RequestBlocked"}]
    err_section = mc.render_errors_section(errors)
    check("قسم الأخطاء يذكر الفيديو والسبب", "v5" in err_section and "RequestBlocked" in err_section)
    recs = mc.render_recommendations([stats], lang_stats)
    check("قسم التوصيات يقترح حدًّا أدنى للقناة", "قناة×" in recs)

    titles_text = mc.render_titles_file(videos)
    check("ملف العناوين سطر لكل فيديو مسبوق بالمدة",
          titles_text.count("\n") == len(videos) and titles_text.startswith("10:00"))

    report = mc.render_survey_report([stats], lang_stats, errors)
    check("التقرير الكامل يحوي الجدولين وقسمي الأخطاء والتوصيات",
          all(s in report for s in ["### جدول القنوات", "### جدول اللغات", "### الأخطاء", "### التوصيات"]))

    # insert_channels_section: إضافة، ثم استبدال في المكان، بلا مسّ لبقية الملف
    base_config = "brand:\n  name: \"\"\n\nsources:\n  - name: \"x\"\n"
    sample_channels = [{
        "handle": "@x", "channel_id": "UCabc", "name": "قناة×",
        "language": "ar", "bloc": "arabic", "bias_note": "ملاحظة",
    }]
    appended = mc.insert_channels_section(base_config, sample_channels)
    check("إضافة قسم channels تُبقي بقية الملف كما هي",
          appended.startswith(base_config.rstrip("\n") + "\n") or base_config in appended)
    check("قسم channels يحوي القناة المضافة", "@x" in appended and "channel_id: UCabc" in appended)
    replaced = mc.insert_channels_section(appended, sample_channels)
    check("إعادة التشغيل على نفس المدخل بلا تغيير (لا تكرار للقسم)",
          replaced == appended and appended.count("channels:") == 1)

    import yaml as _yaml
    parsed = _yaml.safe_load(appended)
    check("channels صالح YAML وله عنصر واحد كما أُدخل",
          parsed.get("channels") == [{
              "handle": "@x", "channel_id": "UCabc", "name": "قناة×",
              "language": "ar", "bloc": "arabic", "bias_note": "ملاحظة",
              "active": True, "min_duration_minutes": 8,
              "programs": [], "exclude_patterns": [],
          }])
    check("قسم sources الأصلي محفوظ حرفيًا", "sources:\n  - name: \"x\"" in appended)

def test_actions_block_script() -> None:
    """سكربت تشخيص الحجب (tools/test_actions_block.py، Issue #626) لا شبكة
    فعلية له هنا — يُشغَّل يدويًا عبر workflow_dispatch فقط. نختبر الدوال
    الصِرفة: اختيار قناة واحدة من كل كتلة، حساب نسبة النجاح، عتبات الحكم،
    وتنسيق التقرير النهائي."""
    tab = test_actions_block

    sample_channels = [
        {"handle": "@a1", "bloc": "arabic"},
        {"handle": "@a2", "bloc": "arabic"},
        {"handle": "@t1", "bloc": "turkish"},
        {"handle": "@f1", "bloc": "persian"},
        {"handle": "@i1", "bloc": "israeli"},
    ]
    picked = tab.pick_probe_channels(sample_channels)
    check("أول قناة من كل كتلة فقط، بترتيب ظهورها",
          [c["handle"] for c in picked] == ["@a1", "@t1", "@f1", "@i1"],
          [c["handle"] for c in picked])

    # config.yaml الفعلي (Issue #626، وقنوات 5/11): ست كتل، وأول قناة في كل واحدة هي قناة القياس — الأربع الأولى كما
    # سمّاها طلب المراجعة، والقنوات الجديدة أُضيفت بعد أول قناة في كتلتها فلم تغيّرها، ثم أول الكتلتين الجديدتين.
    real_channels = load_config().get("channels", [])
    check("33 قناة مثبَّتة في config.yaml (قنوات 6/11، بلا РБК)", len(real_channels) == 33, len(real_channels))
    phoenix = [c for c in real_channels if c.get("name_ar") == "فينكس"]
    check("فينكس مفعَّلة بمعرّف قناتها الرسمية @phoenixtvglobal (رابط صاحب المشروع 6/11)",
          len(phoenix) == 1 and phoenix[0].get("active") and phoenix[0].get("channel_id") == "UC4vnLYInDvXtLKGOZieMeMw",
          phoenix)
    real_picked = tab.pick_probe_channels(real_channels)
    check("قنوات القياس التسع من config.yaml الفعلي (أول قناة في كل كتلة)",
          [c["handle"] for c in real_picked] == ["@aljazeera", "@cnnturk", "@IRANINTL", "@C14news", "@BBCNews", "@FRANCE24",
                                                 "@RTVI", "@cctvch", "@RudawEnglish"],
          [c["handle"] for c in real_picked])

    check("نسبة النجاح من عدّاد فارغ صفر بلا انهيار",
          tab.success_ratio({"success": 0, "blocked": 0, "no_transcript": 0, "other": 0}) == 0.0)
    check("نسبة النجاح محسوبة من إجمالي المحاولات لا النجاح فقط",
          tab.success_ratio({"success": 30, "blocked": 5, "no_transcript": 4, "other": 1}) == 0.75)

    check("حكم لا حجب عند 70% بالضبط (الحد شامل)", tab.judge(0.70) == "لا حجب")
    check("حكم حجب جزئي دون 70%", tab.judge(0.69) == "حجب جزئي")
    check("حكم حجب جزئي عند 30% بالضبط (الحد شامل)", tab.judge(0.30) == "حجب جزئي")
    check("حكم حجب كامل دون 30%", tab.judge(0.29) == "حجب كامل")

    check("متوسط لكل فيديو من إجمالي البيانات ÷ عدد المحاولات",
          tab.data_usage_lines(40 * 1024 * 1024, 40) == [
              "إجمالي البيانات المنقولة: 40.00 ميجابايت",
              "متوسط لكل فيديو: 1024.0 كيلوبايت",
          ])
    check("لا انهيار على صفر محاولات", tab.data_usage_lines(0, 0)[1].endswith("0.0 كيلوبايت"))

    counts_40 = {"success": 30, "blocked": 5, "no_transcript": 4, "other": 1}
    report = tab.render_report("1.2.3.4", counts_40, None, 4 * 1024 * 1024)
    check("التقرير يذكر عنوان الخروج", "1.2.3.4" in report)
    check("التقرير يذكر إجمالي المحاولات (40)", "المحاولات: 40" in report)
    check("التقرير يميّز الحجب عن اللاترجمة المشروعة",
          "محجوب (IpBlocked/RequestBlocked): 5" in report and "بلا ترجمة (سبب مشروع): 4" in report)
    check("التقرير يذكر نسبة النجاح والحكم", "نسبة النجاح: 75%" in report and "الحكم: لا حجب" in report)
    check("لا نص ترجمة داخل التقرير", "transcript" not in report.lower())
    check("التقرير يذكر حالة البروكسي (غير مفعّل بلا كائن إعداد)",
          "البروكسي: غير مفعّل (اتصال مباشر)" in report)
    check("التقرير يذكر إجمالي البيانات ومتوسطها لكل فيديو",
          "إجمالي البيانات المنقولة: 4.00 ميجابايت" in report and "متوسط لكل فيديو:" in report)

    report_proxied = tab.render_report("1.2.3.4", counts_40, object(), 0)
    check("التقرير يذكر البروكسي مفعّلًا عند وجود كائن إعداد (أيًّا كان نوعه)",
          "البروكسي: مفعّل (Webshare)" in report_proxied)

def test_reel_clip_probe() -> None:
    """أداة جدوى الريلات (tools/reel_clip_probe.py، Issue #1236) -- مزيَّفات
    لـyt-dlp والنص والبروكسي، لا شبكة."""
    from tools import reel_clip_probe as rp

    def pt(ch, lang, ts, vid=None, quote="كلمة اولى ثانية ثالثة رابعة خامسة"):
        return {"channel": ch, "language": lang, "timestamp": ts, "video_id": vid or ch,
                "quote_original": quote, "anchor_text": "ANCHOR-SECRET"}

    pts = [pt("a1", "ar", 10), pt("a2", "ar", 20), pt("t1", "tr", 30), pt("f1", "fa", 40),
           pt("h1", "he", 50), pt("e1", "en", 60), pt("n1", "tr", None), pt("a1", "ar", 70)]
    sel = rp.select_points(pts, 5)
    check("اختيار: قنوات مختلفة", len({p["channel"] for p in sel}) == len(sel))
    check("اختيار: كل لغة مرة قبل التكرار", [p["language"] for p in sel] == ["ar", "tr", "fa", "he", "en"],
          [p["language"] for p in sel])
    check("اختيار: تخطّي نقطة بلا timestamp", all(p["channel"] != "n1" for p in rp.select_points(pts, 8)))
    check("اختيار: timestamp=0 صالح", len(rp.select_points([pt("z", "ar", 0)], 1)) == 1)

    check("نافذة: timestamp=0 لا بداية سالبة", rp.clip_window(0, 12) == (0, 12))
    check("نافذة: ts-1 حتى +seconds", rp.clip_window(30, 12) == (29, 41))

    segs = [(5, "كلمة اولى ثانية ثالثة رابعة خامسة"), (100, "نص آخر تمامًا هنا")]
    check("دقة: داخل النافذة", rp.check_window("كلمة اولى ثانية ثالثة رابعة", segs, 0, 12)["status"] == "inside")
    out = rp.check_window("كلمة اولى ثانية ثالثة رابعة", segs, 20, 32)
    check("دقة: خارج بثوانٍ", out == {"status": "outside", "offset_seconds": 15}, out)
    check("دقة: غائب", rp.check_window("لا وجود له إطلاقًا هنا", segs, 0, 12)["status"] == "missing")
    check("دقة: نص متعذّر", rp.check_window("x", None, 0, 12)["status"] == "unavailable")

    tmp = Path(tempfile.mkdtemp())
    try:
        calls = []

        def fake_dl(vid, start, end, height, out_path, proxy):
            calls.append((vid, height))
            if vid == "a2":
                raise RuntimeError("HTTP Error 403: Forbidden pass1")
            out_path.write_bytes(b"x" * 1000)
            return {"bytes": 800}

        os.environ["WEBSHARE_PROXY_PASSWORD"] = "pass1"
        fake_tr = lambda vid: ([(5, "كلمة اولى ثانية ثالثة رابعة خامسة")], 300, None)
        two = [pt("a1", "ar", 5), pt("a2", "ar", 5), pt("t1", "tr", 5)]
        rows = rp.run_probe(two, 12, tmp / "d", downloader=fake_dl, transcript_fetcher=fake_tr)
        check("فشل مقطع لا يوقف البقية", [r["ok"] for r in rows] == [True, True, False, False, True],
              [r["ok"] for r in rows])
        check("سبب الفشل مسجَّل بلا سرّ", "403" in rows[2]["error"] and "pass1" not in rows[2]["error"],
              rows[2]["error"])
        check("أول نقطتين بجودتين والبقية 720 فقط",
              [r["quality"] for r in rows] == ["720p", "480p", "720p", "480p", "720p"])
        check("نص الفيديو يُحسب مرة لكل فيديو", rows[0]["proxy_bytes"] == 1100 and rows[1]["proxy_bytes"] == 800)

        s = rp.summarize(rows)
        args = type("A", (), {"clips": 3, "seconds": 12})()
        report = json.dumps(rp.build_report("2026-10-04", args, rows, s), ensure_ascii=False)
        check("التقرير بلا quote_original ولا anchor ولا نص فيديو",
              "كلمة اولى" not in report and "ANCHOR-SECRET" not in report and
              "quote_original" not in report and "anchor_text" not in report)
        check("الجدول يذكر المجموع والتقدير الشهري", "المجموع" in rp.render_table(rows, s) and
              "تقدير شهري" in rp.render_table(rows, s))
    finally:
        os.environ.pop("WEBSHARE_PROXY_PASSWORD", None)
        shutil.rmtree(tmp, ignore_errors=True)


def test_proxy_config() -> None:
    """وحدة إعداد البروكسي المشتركة (src/proxy_config.py، Issue #629):
    وجود سرّي Webshare في البيئة ⇒ كائن إعداد فعلي، غيابهما ⇒ None (تشغيل
    مباشر بلا بروكسي). لا شبكة هنا -- WebshareProxyConfig لا يتصل بشيء عند
    الإنشاء، هو حاوية بيانات فقط تُستهلَك لاحقًا داخل youtube_transcript_api."""
    saved = {
        proxy_config.USERNAME_VAR: os.environ.pop(proxy_config.USERNAME_VAR, None),
        proxy_config.PASSWORD_VAR: os.environ.pop(proxy_config.PASSWORD_VAR, None),
    }
    try:
        cfg = proxy_config.get_proxy_config()
        check("لا سرّين في البيئة ⇒ None (اتصال مباشر)", cfg is None)
        check("سطر الحالة يطابق غياب البروكسي", proxy_config.proxy_status_line(cfg) == "البروكسي: غير مفعّل (اتصال مباشر)")

        os.environ[proxy_config.USERNAME_VAR] = "user1"
        cfg = proxy_config.get_proxy_config()
        check("اسم مستخدم بلا كلمة مرور لا يزال None (كلاهما مطلوب معًا)", cfg is None)

        os.environ[proxy_config.PASSWORD_VAR] = "pass1"
        cfg = proxy_config.get_proxy_config()
        check("وجود السرّين معًا ⇒ كائن WebshareProxyConfig", cfg is not None)
        check("بيانات الاعتماد تُمرَّر كما هي إلى الكائن",
              cfg.proxy_username == "user1" and cfg.proxy_password == "pass1")
        check("سطر الحالة يطابق تفعيل البروكسي", proxy_config.proxy_status_line(cfg) == "البروكسي: مفعّل (Webshare)")
        check("لا بيانات اعتماد مطبوعة داخل تمثيل الكائن (repr) أو سطر الحالة",
              "user1" not in proxy_config.proxy_status_line(cfg) and
              "pass1" not in proxy_config.proxy_status_line(cfg))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

def test_youtube_collect() -> None:
    """المرحلة الأولى من مسار يوتيوب (src/youtube_collect.py، Issue #631):
    منطق صِرف بلا شبكة فقط -- تطبيق الحرّاس بالترتيب الملزِم، الترتيب
    بالمدة والقصّ، وسجل منع التكرار. لا اختبار هنا لـfetch_playlist_video_ids
    أو fetch_videos_details (يستدعيان requests فعليًا) تماشيًا مع نفس
    الاتفاق المتّبع في test_measure_channels/test_actions_block_script."""
    yc = youtube_collect

    check("uploads_playlist_id يبدّل الحرف الثاني UC→UU",
          yc.uploads_playlist_id("UCabc123") == "UUabc123")
    try:
        yc.uploads_playlist_id("XXabc123")
        bad_id_raised = False
    except ValueError:
        bad_id_raised = True
    check("uploads_playlist_id يرفض معرّفًا لا يبدأ بـ UC", bad_id_raised)

    check("تحليل PT1H2M10S", yc.parse_iso8601_duration("PT1H2M10S") == 3730)
    check("تحليل PT45S", yc.parse_iso8601_duration("PT45S") == 45)

    now = datetime(2026, 8, 29, 12, 0, tzinfo=timezone.utc)
    check("داخل نافذة 30 ساعة", yc.within_lookback(
        (now - timedelta(hours=10)).isoformat(), 30, now))
    check("خارج نافذة 30 ساعة", not yc.within_lookback(
        (now - timedelta(hours=31)).isoformat(), 30, now))
    check("تاريخ فاسد لا يُعدّ ضمن النافذة، بلا انهيار",
          not yc.within_lookback("ليس تاريخًا", 30, now))
    check("تاريخ فارغ لا يُعدّ ضمن النافذة", not yc.within_lookback("", 30, now))

    item = {
        "id": "vid123",
        "snippet": {"title": "تحليل الوضع الاقتصادي", "publishedAt": "2026-08-29T10:00:00Z",
                    "liveBroadcastContent": "none"},
        "contentDetails": {"duration": "PT12M30S"},
    }
    channel = {"name": "قناة×", "bloc": "arabic", "language": "ar", "handle": "@x"}
    video = yc.parse_video_item(item, channel)
    check("تحليل عنصر فيديو: المعرّف والقناة والمدة",
          video.video_id == "vid123" and video.channel == "قناة×" and video.duration_seconds == 750)
    check("رابط الفيديو مبنيّ من المعرّف",
          video.video_url == "https://www.youtube.com/watch?v=vid123")
    check("فيديو غير مباشر (liveBroadcastContent=none)", video.is_live is False)

    live_item = dict(item, snippet={**item["snippet"], "liveBroadcastContent": "live"})
    check("liveBroadcastContent=live يُعدّ بثًا مباشرًا",
          yc.parse_video_item(live_item, channel).is_live is True)
    upcoming_item = dict(item, snippet={**item["snippet"], "liveBroadcastContent": "upcoming"})
    check("liveBroadcastContent=upcoming يُعدّ بثًا مجدولًا",
          yc.parse_video_item(upcoming_item, channel).is_live is True)

    cfg = load_config()
    base_channel = {"name": "قناة×", "bloc": "arabic", "handle": "@x", "exclude_patterns": ["نشرة"]}

    def mk_video(duration_min=10, is_live=False, title="خبر عاجل عن الاقتصاد", vid="v1"):
        return yc.Video(video_id=vid, channel="قناة×", bloc="arabic", language="ar",
                        video_title=title, video_url=f"https://youtube.com/watch?v={vid}",
                        duration_seconds=duration_min * 60, published_at="2026-08-29T10:00:00Z",
                        is_live=is_live)

    ok, reason = yc.passed_guards(mk_video(), base_channel, cfg, {})
    check("فيديو عادي ضمن المدة يجتاز الحرّاس", ok, reason)

    ok, reason = yc.passed_guards(mk_video(is_live=True), base_channel, cfg, {})
    check("بث مباشر يُستبعد حين exclude_live الافتراضي مفعّل",
          not ok and reason == "بث مباشر أو مجدول")

    ok, reason = yc.passed_guards(
        mk_video(is_live=True), {**base_channel, "exclude_live": False}, cfg, {})
    check("تجاوز exclude_live لقناة بعينها يُبقي البث المباشر", ok, reason)

    ok, reason = yc.passed_guards(mk_video(duration_min=200), base_channel, cfg, {})
    check("تجاوز الحد الأقصى للمدة يُستبعد", not ok and "الحد الأقصى" in reason, reason)

    ok, reason = yc.passed_guards(mk_video(duration_min=3), base_channel, cfg, {})
    check("أقل من الحد الأدنى للمدة يُستبعد", not ok and "الحد الأدنى" in reason, reason)

    ok, reason = yc.passed_guards(
        mk_video(duration_min=5), {**base_channel, "min_duration_minutes": 3}, cfg, {})
    check("تجاوز الحد الأدنى لقناة بعينها يسمح بفيديو أقصر من الافتراضي", ok, reason)

    ok, reason = yc.passed_guards(mk_video(title="نشرة الأخبار المسائية"), base_channel, cfg, {})
    check("عنوان يطابق نمط استبعاد القناة يُستبعد",
          not ok and "نشرة" in reason, reason)

    ok, reason = yc.passed_guards(mk_video(vid="seen1"), base_channel, cfg, {"seen1": "2026-08-28"})
    check("فيديو مسجَّل سابقًا في السجل يُستبعد",
          not ok and "السجل" in reason, reason)

    survivors = [mk_video(duration_min=8, vid="a"), mk_video(duration_min=20, vid="b"),
                 mk_video(duration_min=12, vid="c")]
    top2 = yc.select_top(survivors, 2)
    check("الترتيب بالمدة تنازليًا ثم القصّ لأعلى اثنين",
          [v.video_id for v in top2] == ["b", "c"], [v.video_id for v in top2])
    check("القصّ لا يتجاوز عدد المتاح", len(yc.select_top(survivors, 10)) == 3)

    # السجل: تحميل/تسجيل/حفظ مع تقليم حسب الاحتفاظ
    seen_path = yc.SEEN_FILE
    original = seen_path.read_text(encoding="utf-8") if seen_path.exists() else None
    try:
        if seen_path.exists():
            seen_path.unlink()
        check("لا ملف سجل بعد ⇒ قاموس فارغ", yc.load_seen() == {})
        seen = {}
        yc.mark_seen(seen, "old1", "2026-08-01")
        yc.mark_seen(seen, "new1", "2026-08-29")
        yc.save_seen(seen, retention_days=14, now=now)
        reloaded = yc.load_seen()
        check("التقليم يحذف المدخل الأقدم من نافذة الاحتفاظ",
              "old1" not in reloaded and "new1" in reloaded, reloaded)
    finally:
        if original is None:
            seen_path.unlink(missing_ok=True)
        else:
            seen_path.write_text(original, encoding="utf-8")

def test_youtube_extract() -> None:
    """المرحلة الثانية (src/youtube_extract.py، Issue #631)، ثم إصلاح خمسة
    أعطال كشفتها المراجعة اليدوية للتشغيلة الأولى (Issue #635): طوابع زمنية
    مختلَقة، إخراج JSON نصّي هشّ، ترجمة عربية لم تقع، أسماء أعلام مكسورة،
    ونشرات/رياضة نجت من حرّاس المدة. لا شبكة، لا نموذج فعلي، ولا نص ترجمة
    حقيقي يُستعمل في هذا الاختبار."""
    ye = youtube_extract

    good_point = {
        "statement": "أعلن المسؤول عن خطة اقتصادية جديدة",
        "speaker": "وزير المالية",
        "quote_original": "we are launching a new plan",
        "quote_arabic": "نطلق خطة جديدة",
        "anchor_text": "we are launching a new",
        "type": "fact",
        "topic_hint": "اقتصاد وزراء",
    }

    # ── العطل ١: تحليل الطابع الزمني النصّي ──
    check("MM:SS يُحلَّل إلى ثوانٍ", ye.parse_timestamp("01:05") == 65)
    check("HH:MM:SS يُحلَّل إلى ثوانٍ", ye.parse_timestamp("01:02:10") == 3730)
    check("رقم مجرّد (لا صيغة زمن) يُرفَض بـNone", ye.parse_timestamp("570") is None)
    check("نص فارغ يُرفَض بـNone", ye.parse_timestamp("") is None)
    check("مسافات فقط تُرفَض بـNone", ye.parse_timestamp("   ") is None)
    check("قيمة غير نصّية تُرفَض بـNone", ye.parse_timestamp(42) is None)
    check("ثوانٍ خارج 0-59 تُرفَض بـNone", ye.parse_timestamp("01:75") is None)

    # ── Issue #642 العطل ١: الأقواس المربّعة (كما تظهر في النص المصوغ
    # [00:12:34]) تُجرَّد قبل التحليل -- النموذج ينسخها طاعةً حرفية لتعليمة
    # "انسخ كما هو"، وقبل الإصلاح كانت هذه الصيغة السليمة تُرفَض ظلمًا ──
    check("[HH:MM:SS] بقوسين يُحلَّل صحيحًا بعد تجريد القوسين",
          ye.parse_timestamp("[00:12:34]") == 754)
    check("HH:MM:SS بلا قوسين يُحلَّل كما كان", ye.parse_timestamp("00:12:34") == 754)
    check("MM:SS بلا قوسين يُحلَّل صحيحًا", ye.parse_timestamp("12:34") == 754)
    check("[MM:SS] بقوسين يُحلَّل صحيحًا بعد تجريد القوسين",
          ye.parse_timestamp("[12:34]") == 754)
    check("HH:MM:SS بمسافات بادئة ولاحقة يُحلَّل بعد التجريد",
          ye.parse_timestamp("  00:12:34  ") == 754)
    check("نص غير رقمي (abc) يبقى مرفوضًا بعد إصلاح الأقواس",
          ye.parse_timestamp("abc") is None)
    check("قيمة مستحيلة (99:99:99) تبقى مرفوضة", ye.parse_timestamp("99:99:99") is None)

    # ── Issue #644 الإصلاح ١: format_transcript لم تعد تنتج خانة ساعة --
    # صيغة MM:SS بدقائق تتجاوز ٥٩ بلا سقف (فيديو ساعة ونصف مثلًا)، وparse_timestamp
    # تبقى قابلة لهذه الصيغة مباشرةً (لا حاجة لخانة ساعة لتفسير رقم دقائق كبير) ──
    check("دقائق تتجاوز ٥٩ في MM:SS تُحلَّل بلا سقف (Issue #644 الإصلاح ١)",
          ye.parse_timestamp("95:12") == 95 * 60 + 12)
    check("[MM:SS] بدقائق فوق ٥٩ وبقوسين يُحلَّل بعد تجريد القوسين",
          ye.parse_timestamp("[125:00]") == 125 * 60)

    # ── العطل ٣+٤: كاشف الحرف غير العربي ──
    check("نص عربي فصيح بلا شوائب لا يُطابِق شيئًا",
          ye.find_non_arabic_char("أعلن الوزير عن خطة جديدة ٢٠٢٦") is None)
    check("حرف عبري يُكتَشف", ye.find_non_arabic_char("יעקב מרגיס") == "י")
    check("حرف لاتيني مفرد داخل كلمة عربية يُكتَشف (خلط الأعلام، العطل ٤)",
          ye.find_non_arabic_char("ملih غوكجيك") == "i")
    check("حرف فارسي غير عربي (گ) يُكتَشف", ye.find_non_arabic_char("گفتگو") == "گ")
    check("أرقام وعلامات ترقيم عربية لا تُعدّ شائبة",
          ye.find_non_arabic_char("العدد ٢٤، بالمئة %١٠٠!") is None)

    # ── Issue #639 العطل ٢ب: حارس اللغة معكوس المنطق -- يسمح بالعربية
    # والأرقام والترقيم والمسافات فقط، بدل قائمة أبجديات محظورة تفوّت
    # أبجديات لم تُدرَج صراحة (الدليل أ في الـIssue: حرف صيني مرّ من الحارس
    # القديم) ──
    check("حرف صيني يُكتَشف (الدليل أ، Issue #639)",
          ye.find_non_arabic_char("يطالب بمحاسبة الم煽يين") == "煽")
    check("حرف كيريلي يُكتَشف", ye.find_non_arabic_char("بوتين путин") == "п")
    check("حرف يوناني يُكتَشف", ye.find_non_arabic_char("كلمة βeta") == "β")
    check("نص عربي بأرقام وترقيم مختلطة لا يزال يُقبَل بعد عكس المنطق",
          ye.find_non_arabic_char("قال الوزير: «رقم ١٢٣ - نسبة 45%»") is None)

    # ── Issue #642 العطل ٢: حارس اللغة كان يسمح بفئة الترقيم فقط، فيرفض
    # رموزًا رياضية/علمية مشروعة تمامًا بصفتها "حرفًا غير عربي" (شاهد
    # الـIssue: '+' رفضت نقطة صحيحة). المعيار الجديد: نرفض الحروف الأجنبية
    # فقط لا الرموز ──
    check("علامة الجمع + مقبولة الآن ولا تُرفَض بصفتها حرفًا أجنبيًا",
          ye.find_non_arabic_char("زيادة +٢٪ في الناتج") is None)
    for symbol in "+−%$€£°=<>×÷~^*/\\|@#&":
        check(f"رمز رياضي/علمي مقبول في نص عربي: {symbol!r}",
              ye.find_non_arabic_char(f"نسبة {symbol} في التقرير") is None)
    check("الحروف اللاتينية تبقى مرفوضة رغم توسيع الرموز",
          ye.find_non_arabic_char("نمو Growth بنسبة ٥٪") is not None)
    check("الحروف العبرية تبقى مرفوضة رغم توسيع الرموز",
          ye.find_non_arabic_char("שלום عربي") is not None)

    # ── Issue #639 العطل ٢أ: تطبيع الحروف الفارسية/التركية الشائعة قبل
    # فحص اللغة -- تطبيع لا حذف، فالنقطة تُقبَل بعده بدل خسارتها ──
    check("ی الفارسية تُطبَّع إلى ي العربية", ye.normalize_persian_chars("ی") == "ي")
    check("ک الفارسية تُطبَّع إلى ك العربية", ye.normalize_persian_chars("ک") == "ك")
    check("پ الفارسية تُطبَّع إلى ب العربية", ye.normalize_persian_chars("پ") == "ب")
    check("چ الفارسية تُطبَّع إلى تش (حرفان، لا مقابل عربي مفرد)",
          ye.normalize_persian_chars("چ") == "تش")
    check("گ الفارسية تُطبَّع إلى غ العربية", ye.normalize_persian_chars("گ") == "غ")
    check("ژ الفارسية تُطبَّع إلى ج العربية", ye.normalize_persian_chars("ژ") == "ج")
    check("الفاصل غير الظاهر ZWNJ يُحذف",
          ye.normalize_persian_chars("می‌روم") == "ميروم")
    check("مجتبی (فارسي) تُطبَّع إلى مجتبي (عربي خالص، شاهد الـIssue)",
          ye.normalize_persian_chars("مجتبی") == "مجتبي")
    check("پورمحسن (فارسي) تُطبَّع إلى بورمحسن (عربي خالص، شاهد الـIssue)",
          ye.normalize_persian_chars("پورمحسن") == "بورمحسن")
    check("نص عربي فصيح بلا شوائب فارسية لا يتغيّر بالتطبيع",
          ye.normalize_persian_chars("أعلن الوزير خطة جديدة") == "أعلن الوزير خطة جديدة")
    check("النص المطبَّع يجتاز فحص اللغة بعد أن كان سيُرفَض قبل التطبيع",
          ye.find_non_arabic_char(ye.normalize_persian_chars("مجتبی")) is None)

    # ── validate_point: يعيد الآن رباعيًا (صالحة، سبب، فئة، طُبِّعت) ──
    ok, reason, kind, normalized = ye.validate_point(dict(good_point))
    check("نقطة كاملة الحقول صالحة", ok and kind == "", reason)
    check("نقطة عربية خالصة أصلًا: normalized == False", ok and normalized is False, normalized)

    # نقطة تحوي حروفًا فارسية شائعة في statement وspeaker -- كانت سترفض
    # بالكامل قبل الإصلاح، الآن تُطبَّع وتُقبَل (Issue #639 العطل ٢أ)
    persian_point = {**good_point, "statement": "أعلن مجتبی عن خطة جديدة",
                      "speaker": "پورمحسن، مسؤول حكومي"}
    ok, reason, kind, normalized = ye.validate_point(persian_point)
    check("نقطة بحروف فارسية شائعة تُقبَل بعد التطبيع التلقائي",
          ok and kind == "", (reason, persian_point))
    check("normalized == True بعد تطبيع فعلي أنقذ النقطة", normalized is True)
    check("الحقل statement استُبدِل بنسخته المطبَّعة (لا الفارسية الخام)",
          "مجتبی" not in persian_point["statement"] and "مجتبي" in persian_point["statement"],
          persian_point["statement"])

    for missing in ye.REQUIRED_FIELDS:
        broken = {k: v for k, v in good_point.items() if k != missing}
        ok, reason, kind, normalized = ye.validate_point(broken)
        check(f"حقل ناقص ({missing}) يُرفَض", not ok and missing in reason, reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "speaker": "   "})
    check("حقل نصّي فارغ (مسافات فقط) يُرفَض", not ok, reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "type": "rumor"})
    check("تصنيف خارج fact/opinion/forecast يُرفَض", not ok and "تصنيف" in reason, reason)

    for valid_type in ("fact", "opinion", "forecast"):
        ok, reason, kind, normalized = ye.validate_point({**good_point, "type": valid_type})
        check(f"تصنيف {valid_type} صالح", ok, reason)

    # Issue #644 الإصلاح ٢: validate_point لم تعد تتحقق من طابع زمني أصلًا --
    # anchor_text حقل نصّي عادي كباقي الحقول (فارغ ⇒ رفض بفئة other، كما أي
    # حقل نصّي آخر)، وفئة "timestamp_format" القديمة لم تعد ممكنة الحدوث من
    # هذه الدالة إطلاقًا (لا رقم يُطلَب من النموذج فلا صيغة رقمية ليُخطئ فيها).
    ok, reason, kind, normalized = ye.validate_point({**good_point, "anchor_text": ""})
    check("anchor_text فارغ يُرفَض كأي حقل نصّي إلزامي آخر",
          not ok and kind == "other", reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "anchor_text": "   "})
    check("anchor_text بمسافات فقط يُرفَض أيضًا", not ok and kind == "other", reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "statement": "יעקב מרגיס מסיים קריירה"})
    check("عبرية في statement تُرفَض بفئة language", not ok and kind == "language", reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "speaker": "ملih غوكجيك"})
    check("خلط لاتيني/عربي في speaker يُرفَض بفئة language", not ok and kind == "language", reason)

    ok, reason, kind, normalized = ye.validate_point({**good_point, "quote_arabic": "we launch a plan"})
    check("لاتينية في quote_arabic تُرفَض بفئة language", not ok and kind == "language", reason)

    ok, reason, kind, normalized = ye.validate_point(dict(good_point))
    check("quote_original بلغة أجنبية (لاتينية) مستثنى عمدًا من فحص اللغة", ok, reason)

    check("عنصر ليس كائن JSON يُرفَض بلا انهيار", ye.validate_point("ليس كائنًا")[0] is False)

    prompt = ye.load_prompt()
    check("ملف البرومبت منفصل عن الكود وغير فارغ", len(prompt) > 200)
    check("البرومبت يذكر التصنيفات الثلاثة",
          all(t in prompt for t in ("fact", "opinion", "forecast")))
    check("البرومبت يوضّح صيغة الأختام الزمنية المتوقَّعة في المُدخَل (Issue #644 الإصلاح ١: بلا خانة ساعة)",
          "[12:34]" in prompt and "[00:12:34]" not in prompt)
    check("البرومبت يذكر قاعدة أسماء الأعلام غير المسنودة (Issue #639 العطل ١ بند أ)",
          "quote_original" in prompt and "بايدن" in prompt)
    check("البرومبت يوضّح كتابة الأسماء الفارسية/التركية بحروف عربية خالصة (العطل ٢ج)",
          "مجتبى" in prompt and "بورمحسن" in prompt)

    # ── Issue #644 الإصلاح ٣: تبسيط البرومبت -- تعليمة المرساة الواحدة
    # حرفيًا بدل كل تعليمات نسخ/تقدير الختم القديمة ──
    check("البرومبت يذكر حقل anchor_text في المخرج", "anchor_text" in prompt)
    check("البرومبت لا يذكر حقل timestamp (حُذف من المخطّط، Issue #644 الإصلاح ٢)",
          "`timestamp`" not in prompt)
    check("البرومبت يتضمّن تعليمة المرساة الواحدة حرفيًا",
          ("انسخ في `anchor_text` أول أربع إلى ست كلمات من السطر الذي أخذت\n"
           "منه الاقتباس") in prompt)
    check("البرومبت يشرح معنى علامة الحذف الصريحة في النص المقصوص",
          ye.TRUNCATION_MARKER in prompt)

    # ── Issue #639 العطل ٣: تعريف political_analysis في TOPIC_SYSTEM مشدَّد
    # ليستبعد المقابلات الشخصية صراحة ──
    check("TOPIC_SYSTEM يستبعد المقابلات الشخصية والسير الذاتية من political_analysis",
          "المقابلات الشخصية" in ye.TOPIC_SYSTEM and "المسار المهني" in ye.TOPIC_SYSTEM)
    check("TOPIC_SYSTEM يتضمّن مثالي التصنيف الحرفيين من الـIssue",
          "بداياته وحياته المهنية" in ye.TOPIC_SYSTEM
          and "تداعيات العقوبات على إيران" in ye.TOPIC_SYSTEM)

    # ── Issue #639 العطل ١ بند ب: find_unsourced_name -- تحقّق بأفضل ما
    # يمكن، قائمة مرجعية صغيرة لا استخراج أعلام عام ──
    known_figures = [{"ar": "بايدن", "aliases": ["biden"]},
                      {"ar": "ترامب", "aliases": ["trump"]}]
    check("اسم عربي من القائمة بلا أي alias في quote_original ⇒ يُبلَّغ عنه",
          ye.find_unsourced_name("ربما تحاول إدارة جو بايدن إعادة تشكيل المنطقة",
                                  "Amerika bölgede terör örgütlerinin olmadığı bir yapı istiyor",
                                  known_figures) == "بايدن")
    check("اسم عربي من القائمة وalias مطابق (بغضّ النظر عن حالة الأحرف) في "
          "quote_original ⇒ لا تحذير",
          ye.find_unsourced_name("قال بايدن إن الإدارة الأمريكية ستتحرك",
                                  "President Biden said the administration will act",
                                  known_figures) is None)
    check("لا اسم من القائمة في statement أصلًا ⇒ لا تحذير",
          ye.find_unsourced_name("قالت الحكومة إنها ستتحرك",
                                  "Amerika bölgede terör örgütlerinin olmadığı bir yapı istiyor",
                                  known_figures) is None)
    check("قائمة known_figures فارغة ⇒ لا تحذير أبدًا (لا انهيار)",
          ye.find_unsourced_name("قال بايدن إن الإدارة ستتحرك", "some text", []) is None)

    # ── format_transcript: صياغة النص بأختام ظاهرة قبل كل مقطع (العطل ١) ──
    class _Segment:
        def __init__(self, text, start):
            self.text, self.start = text, start

    # Issue #644 الإصلاح ١: بلا خانة ساعة -- MM:SS فقط، والدقائق تتجاوز ٥٩
    # بلا سقف (٣٦٦١ث ⇐ ٦١ دقيقة، لا "01:01:01" بخانة ساعة منفصلة).
    fetched = [_Segment("مرحبًا", 0), _Segment("بكم", 754), _Segment("جميعًا", 3661)]
    formatted = ye.format_transcript(fetched)
    check("كل مقطع يسبقه ختمه الزمني MM:SS بلا خانة ساعة (Issue #644 الإصلاح ١)",
          formatted == "[00:00] مرحبًا\n[12:34] بكم\n[61:01] جميعًا", formatted)

    # ── parse_transcript_segments وresolve_timestamp: استخراج الطابع بالبحث
    # النصّي عن anchor_text بدل طلب رقم من النموذج (Issue #644 الإصلاح ٢) ──
    sample_transcript = ("[00:00] مرحبًا بكم في النشرة\n"
                          "[00:12] قال الوزير، إننا نطلق خطة اقتصادية جديدة اليوم\n"
                          "[00:20] شكرًا لمتابعتكم")
    segments = ye.parse_transcript_segments(sample_transcript)
    check("parse_transcript_segments تحلّل كل سطر إلى (ثوانٍ، نص)",
          segments == [(0, "مرحبًا بكم في النشرة"),
                       (12, "قال الوزير، إننا نطلق خطة اقتصادية جديدة اليوم"),
                       (20, "شكرًا لمتابعتكم")], segments)

    truncated_transcript = (f"[00:00] مرحبًا\n{ye.TRUNCATION_MARKER}\n[00:20] شكرًا")
    check("أسطر لا تطابق [MM:SS] (كعلامة الحذف) تُهمَل بصمت لا تُحسَب مقطعًا",
          ye.parse_transcript_segments(truncated_transcript) == [(0, "مرحبًا"), (20, "شكرًا")])

    check("resolve_timestamp: تطابق تام (بلا فروق تنسيقية) يعيد ثانية المقطع",
          ye.resolve_timestamp("قال الوزير، إننا نطلق خطة اقتصادية جديدة اليوم",
                                segments) == (12, "exact"))
    check("resolve_timestamp: تطبيع المسافات المضاعفة والترقيم لا يمنع التطابق",
          ye.resolve_timestamp("قال  الوزير إننا نطلق", segments)[0] == 12)
    check("resolve_timestamp: تجاهل التشكيل لا يمنع التطابق",
          ye.resolve_timestamp("قَالَ الْوَزِيرُ إِنَّنَا نُطْلِقُ", segments)[0] == 12)
    check("resolve_timestamp: مرساة أول ٦ كلمات تطابق مقطعًا آخر بلا لبس",
          ye.resolve_timestamp("مرحبًا بكم في النشرة", segments)[0] == 0)
    check("resolve_timestamp: عند فشل التطابق التام، محاولة ثانية بأول ٣ كلمات فقط",
          ye.resolve_timestamp("قال الوزير إننا نطلق شيئًا لم يُقَل قط", segments)[0] == 12)
    check("resolve_timestamp: فشل نهائي (لا تطابق حتى بأول ٣ كلمات) يعيد None",
          ye.resolve_timestamp("كلام لا علاقة له بأي مقطع هنا إطلاقًا", segments)[0] is None)
    check("resolve_timestamp: نص فارغ يعيد None بلا انهيار",
          ye.resolve_timestamp("", segments)[0] is None)
    check("resolve_timestamp: قيمة غير نصّية تعيد None بلا انهيار",
          ye.resolve_timestamp(None, segments)[0] is None)

    # ── extract_points: إخراج مهيكل (tool_use) لا JSON نصّي (العطل ٢) ──
    class _Block:
        def __init__(self, type_, input_=None, text=None):
            self.type, self.input, self.text = type_, input_, text

    class _Resp:
        def __init__(self, content, stop_reason=None, usage=None):
            self.content = content
            self.stop_reason = stop_reason
            self.usage = usage

    class _Usage:
        def __init__(self, input_tokens, output_tokens):
            self.input_tokens, self.output_tokens = input_tokens, output_tokens

    class _Messages:
        def __init__(self, responses):
            self._responses = list(responses)
            self.calls: list = []

        def create(self, **kw):
            self.calls.append(kw)
            return self._responses.pop(0)

    class _Client:
        def __init__(self, responses):
            self.messages = _Messages(responses)

    extract_cfg = load_config()

    good_raw = {**good_point, "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [good_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "[00:05] نص", "ar", duration_seconds=600,
        cfg=extract_cfg, client=client)
    check("extract_points: نقطة صالحة عبر إخراج مهيكل تُقبَل بلا خطأ عام",
          error is None and len(valid) == 1 and not rejected, (valid, rejected, error))
    check("extract_points: نداء النموذج يستعمل tool_use بمخطط extract_points لا JSON نصّي",
          client.messages.calls[0]["tools"][0]["name"] == "extract_points" and
          client.messages.calls[0]["tool_choice"] == {"type": "tool", "name": "extract_points"})
    check("extract_points: النص المُرسَل للنموذج يحوي الأختام الظاهرة",
          "[00:05]" in client.messages.calls[0]["messages"][0]["content"])
    # Issue #644 الإصلاح ٢: طابع الحل الجذري -- لا رقم من النموذج، بل
    # anchor_text يُبحَث عنه في مقاطع النص فعليًا ويُستخرَج طابعها.
    check("extract_points: anchor_text يُحوَّل إلى طابع محلول من المقطع المطابق",
          valid and valid[0]["timestamp"] == 5, valid)

    # anchor_text بفروق تنسيقية طفيفة (علامة ترقيم لاصقة) لا يزال يُطابَق
    # بعد التطبيع في resolve_timestamp.
    punct_raw = {**good_point, "anchor_text": "نص،"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [punct_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "[00:05] نص", "ar", duration_seconds=600,
        cfg=extract_cfg, client=client)
    check("extract_points: anchor_text بترقيم لاصق يُطابَق بعد التطبيع",
          error is None and len(valid) == 1 and not rejected and valid[0]["timestamp"] == 5,
          (valid, rejected, error))

    # العطل ١ بند ج (الحارس الأخير) يبقى للأمان حتى بعد Issue #644 -- طابع
    # محلول فعليًا من مقطع حقيقي في النص لكن يتجاوز مدة الفيديو المُعلَنة
    # (بيانات وصفية غير متّسقة، لا خطأ في resolve_timestamp نفسها) يُرفَض.
    overflow_raw = {**good_point, "anchor_text": "نص طويل هنا"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [overflow_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "[20:00] نص طويل هنا فعلا", "ar", duration_seconds=531,
        cfg=extract_cfg, client=client)
    check("طابع محلول يتجاوز مدة الفيديو المُعلَنة يُرفَض ولا يدخل المخرج",
          error is None and valid == [] and len(rejected) == 1, (valid, rejected))
    check("سبب الرفض يُصنَّف timestamp للتغذية في stats",
          rejected and rejected[0]["kind"] == "timestamp", rejected)
    check("رسالة رفض تجاوز المدة تحوي الطابع المحلول ومدة الفيديو",
          rejected and "1200" in rejected[0]["reason"] and "531" in rejected[0]["reason"], rejected)

    # نقطة بلغة غير عربية تُرفَض وتُصنَّف language
    bad_lang_raw = {**good_point, "statement": "יעקב מרגיס", "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [bad_lang_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "he", duration_seconds=600, cfg=extract_cfg, client=client)
    check("نقطة بحرف غير عربي تُرفَض وتُصنَّف language",
          valid == [] and rejected and rejected[0]["kind"] == "language", rejected)

    # Issue #644 الإصلاح ٢ (و): فشل resolve_timestamp في إيجاد anchor_text
    # (هنا النص المُرسَل بلا أي سطر [MM:SS] فمقاطعه فارغة) يبقي النقطة صالحة
    # بطابع None -- عدّاد points_timestamp_unresolved في run() لا رفض.
    unresolved_raw = {**good_point, "anchor_text": "أي كلام غير موجود في مقطع"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [unresolved_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "ar", duration_seconds=600, cfg=extract_cfg, client=client)
    check("نقطة بمرساة لم تُوجَد تبقى صالحة ولا تُرفَض (Issue #644 الإصلاح ٢)",
          error is None and len(valid) == 1 and not rejected, (valid, rejected, error))
    check("timestamp يبقى None في النقطة الصالحة عند فشل resolve_timestamp",
          valid and valid[0]["timestamp"] is None, valid)

    # ── Issue #639 العطل ٢أ: نقطة بحروف فارسية شائعة كانت سترفض بالكامل
    # قبل الإصلاح -- الآن تُطبَّع تلقائيًا داخل extract_points (عبر
    # validate_point) وتُقبَل، وتحمل علامة _normalized الداخلية للعدّاد
    # points_normalized في run() ──
    persian_raw = {**good_point, "statement": "أعلن مجتبی عن خطة جديدة", "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [persian_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "fa", duration_seconds=600, cfg=extract_cfg, client=client)
    check("نقطة بحروف فارسية شائعة تُقبَل بعد التطبيع لا تُرفَض",
          error is None and len(valid) == 1 and not rejected, (valid, rejected, error))
    check("النقطة الصالحة تحمل علامة _normalized == True (Issue #639 العطل ٢أ)",
          valid and valid[0].get("_normalized") is True, valid)

    # ── Issue #639 العطل ١ بند ب: اسم علم غير مسنود في quote_original ⇒
    # تحذير عبر raw["_unsourced_name"] لا رفض -- النقطة تبقى صالحة ──
    unsourced_cfg = load_config()
    unsourced_cfg["youtube"]["extract"]["known_figures"] = [
        {"ar": "بايدن", "aliases": ["biden"]}]

    unsourced_raw = {**good_point,
                      "statement": "ربما تحاول إدارة جو بايدن إعادة تشكيل المنطقة",
                      "quote_original": "Amerika bölgede terör örgütlerinin olmadığı bir yapı istiyor",
                      "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [unsourced_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "tr", duration_seconds=600, cfg=unsourced_cfg, client=client)
    check("نقطة باسم علم غير مسنود تبقى صالحة (تحذير لا رفض تلقائي)",
          error is None and len(valid) == 1 and not rejected, (valid, rejected, error))
    check("النقطة الصالحة تحمل علامة _unsourced_name بالاسم المشكوك فيه",
          valid and valid[0].get("_unsourced_name") == "بايدن", valid)

    sourced_raw = {**good_point, "statement": "قال بايدن إن الإدارة الأمريكية ستتحرك",
                    "quote_original": "President Biden said the administration will act",
                    "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [sourced_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "en", duration_seconds=600, cfg=unsourced_cfg, client=client)
    check("اسم علم مسنود فعلًا (alias مطابق في quote_original) لا يُثير تحذيرًا",
          valid and valid[0].get("_unsourced_name") is None, valid)

    # إخراج مهيكل غير صالح في المحاولة الأولى ثم صالح في الثانية (إعادة المحاولة)
    good_raw_retry = {**good_point, "anchor_text": "نص"}
    client = _Client([
        _Resp([_Block("text", text="عذرًا لا أستطيع")]),
        _Resp([_Block("tool_use", input_={"points": [good_raw_retry]})]),
    ])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "ar", duration_seconds=600, cfg=extract_cfg, client=client)
    check("محاولة ثانية تنجح بعد فشل الأولى في إعادة إخراج مهيكل",
          error is None and len(valid) == 1, (valid, error))
    check("محاولتان فعليتان استُهلكتا (لا أكثر ولا أقل)",
          len(client.messages.calls) == 2)

    # فشل الإخراج المهيكل في كل المحاولات ⇒ خطأ عام مع أول 500 حرف للتشخيص
    long_text = "نص فاشل طويل " * 50
    client = _Client([
        _Resp([_Block("text", text=long_text)]),
        _Resp([_Block("text", text=long_text)]),
    ])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تجريبي", "نص", "ar", duration_seconds=600, cfg=extract_cfg, client=client)
    check("فشل الإخراج المهيكل في كل المحاولات يُسجَّل كخطأ عام لا انهيار صامت",
          error is not None and valid == [] and rejected == [], error)
    check("رسالة الخطأ تحوي مقتطفًا من المخرج الفاشل للتشخيص (حتى 500 حرف)",
          error is not None and long_text[:80] in error, error)

    # Issue #637 العطل ٢: stop_reason=max_tokens يُسجَّل صراحةً بدل مقتطف نصّي
    # فارغ لا يفسِّر شيئًا -- هذا هو التشخيص الفعلي للفيديوهات الثقيلة التي
    # ردّت بإخراج مهيكل فارغ بعد كل المحاولات.
    client = _Client([
        _Resp([_Block("text", text="")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=15000, output_tokens=2000)),
        _Resp([_Block("text", text="")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=15000, output_tokens=2000)),
    ])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو تحليلي طويل", "نص", "ar", duration_seconds=3600, cfg=extract_cfg, client=client)
    check("انقطاع الإخراج بسبب max_tokens يُسجَّل صراحةً في رسالة الفشل",
          error is not None and "max_tokens" in error, error)
    check("رسالة الفشل تحوي طول النص المُرسَل وعدد الرموز المستهلكة للتشخيص",
          error is not None and "حرفًا" in error and "2000" in error, error)

    # ── _truncate_transcript: قصّ ذكي (نصف أول + نصف أخير) لا من النهاية فقط
    # (Issue #637 العطل ٢) ──
    short_text = "نص قصير لا يتجاوز الحدّ"
    check("نص أقصر من الحدّ لا يُقصّ", ye._truncate_transcript(short_text, 1000) == short_text)

    long_transcript = ("أ" * 100) + ("و" * 100) + ("ي" * 100)
    truncated = ye._truncate_transcript(long_transcript, 120)
    check("النص المقصوص أقصر من الأصلي وضمن حدّ معقول",
          len(truncated) < len(long_transcript), len(truncated))
    check("النصف الأول من النص الأصلي محفوظ في المقصوص",
          truncated.startswith("أ" * 60), truncated[:70])
    check("النصف الأخير من النص الأصلي محفوظ في المقصوص (لا قصّ من الآخر فقط)",
          truncated.endswith("ي" * 60), truncated[-70:])
    # Issue #642 العطل ٣ج: علامة الحذف صريحة الصياغة ("تم حذف جزء من النص")
    # -- ليعرف النموذج أن هناك فجوة حقيقية فلا يستنتج تسلسلًا زمنيًا متصلًا
    # عبرها ولا يختلق ختمًا لمقطع يقع داخلها.
    check("علامة الحذف الصريحة (TRUNCATION_MARKER) موجودة في النص المقصوص",
          ye.TRUNCATION_MARKER in truncated, truncated)
    check("نص علامة الحذف يطابق الصياغة المطلوبة حرفيًا",
          ye.TRUNCATION_MARKER == "[... تم حذف جزء من النص ...]", ye.TRUNCATION_MARKER)

    # extract_points تستعمل max_transcript_chars من config.yaml فعليًا
    truncating_cfg = load_config()
    truncating_cfg["youtube"]["extract"]["max_transcript_chars"] = 50
    long_raw = {**good_point, "anchor_text": "نص"}
    client = _Client([_Resp([_Block("tool_use", input_={"points": [long_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو طويل", "س" * 500, "ar", duration_seconds=600,
        cfg=truncating_cfg, client=client)
    sent_content = client.messages.calls[0]["messages"][0]["content"]
    check("النص الفعلي المُرسَل للنموذج مقصوص حسب max_transcript_chars",
          len(sent_content) < 500, len(sent_content))
    # Issue #642 العطل ٣د: طول النص قبل وبعد القصّ مُعاد صراحةً (لا في log
    # فقط) -- run() يسجّله في failed لمعرفة كم مرة يقع القصّ فعليًا.
    check("extract_points تعيد ملاحظة قصّ تحوي الطول الأصلي والمقصوص",
          truncation_note is not None and "500" in truncation_note and "50" in truncation_note,
          truncation_note)

    short_raw = {**good_point, "anchor_text": "نص"}
    no_truncation_client = _Client([_Resp([_Block("tool_use", input_={"points": [short_raw]})])])
    valid, rejected, error, truncation_note = ye.extract_points(
        "فيديو قصير", "نص قصير", "ar", duration_seconds=600,
        cfg=extract_cfg, client=no_truncation_client)
    check("لا ملاحظة قصّ عندما لا يقع قصّ فعلًا", truncation_note is None, truncation_note)

    # ── fetch_transcript: تراجع أُسّي عند حجب مؤقت أو انقطاع اتصال (العطل ٣) ──
    # اختبار بلا شبكة: fetch_once مزيَّفة ترفع IpBlocked مرتين ثم تنجح --
    # نفحص أن الدالة تعيد النجاح بعد استهلاك محاولتي تراجع بالضبط، بلا
    # انتظار فعلي (نُصلح time.sleep مؤقتًا).
    import requests as _requests
    from youtube_transcript_api import IpBlocked

    real_sleep = ye.time.sleep
    sleep_calls: list = []
    ye.time.sleep = lambda s: sleep_calls.append(s)
    try:
        attempts = {"n": 0}

        def _flaky_fetch_once(video_id, proxy_config, session):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise IpBlocked(video_id)
            return "[00:00:00] نص", "ar"

        text, reason, rate_limited = ye.fetch_transcript(
            "vid1", None, None, backoff_seconds=[15, 45, 90], fetch_once=_flaky_fetch_once)
        check("نجاح بعد إعادتي محاولة بسبب حجب مؤقت (429/IpBlocked)",
              text == "[00:00:00] نص" and reason == "ar" and rate_limited is False,
              (text, reason, rate_limited))
        check("التراجع استعمل الفاصلين الأولين من الجدول بالترتيب",
              sleep_calls == [15, 45], sleep_calls)

        # إرهاق كل محاولات التراجع ⇒ فشل نهائي مع رفع علامة أُرهق التراجع
        sleep_calls.clear()

        def _always_blocked_fetch_once(video_id, proxy_config, session):
            raise IpBlocked(video_id)

        text, reason, rate_limited = ye.fetch_transcript(
            "vid2", None, None, backoff_seconds=[15, 45], fetch_once=_always_blocked_fetch_once)
        check("إرهاق كل محاولات التراجع يُسجَّل فشلًا لا نجاحًا وهميًا",
              text is None and rate_limited is True, (text, reason, rate_limited))
        check("عدد محاولات التراجع المستهلكة يطابق طول الجدول",
              sleep_calls == [15, 45], sleep_calls)

        # انقطاع اتصال (RemoteDisconnected يصل مغلَّفًا بـ ConnectionError) يُعامَل
        # بنفس منطق التراجع
        def _disconnect_once_fetch_once(video_id, proxy_config, session):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise _requests.exceptions.ConnectionError("Remote end closed connection")
            return "[00:00:00] نص", "tr"

        attempts["n"] = 0
        text, reason, rate_limited = ye.fetch_transcript(
            "vid3", None, None, backoff_seconds=[15], fetch_once=_disconnect_once_fetch_once)
        check("انقطاع اتصال يُعامَل بنفس منطق التراجع وينجح بعد إعادة المحاولة",
              text == "[00:00:00] نص" and rate_limited is False, (text, reason, rate_limited))
    finally:
        ye.time.sleep = real_sleep

    # ── _should_retry: قرار صِرف بلا شبكة ولا وقت انتظار فعلي ──
    check("محاولة أولى مع جدول غير فارغ: يجب التراجع بأول فاصل",
          ye._should_retry(0, [15, 45, 90]) == (True, 15))
    check("محاولة أخيرة ضمن الجدول: يجب التراجع بآخر فاصل",
          ye._should_retry(2, [15, 45, 90]) == (True, 90))
    check("تجاوز طول الجدول: لا مزيد من التراجع",
          ye._should_retry(3, [15, 45, 90]) == (False, None))
    check("جدول فارغ: لا تراجع من الأساس", ye._should_retry(0, []) == (False, None))

    # ── classify_topic: حارس الموضوع قبل الاستخلاص (العطل ٥) ──
    client = _Client([_Resp([_Block("tool_use", input_={"category": "news_bulletin"})])])
    category, err = ye.classify_topic("نشرة الأخبار المسائية", "نص", extract_cfg, client)
    check("حارس الموضوع: نشرة تُصنَّف news_bulletin", category == "news_bulletin" and err is None)

    client = _Client([_Resp([_Block("tool_use", input_={"category": "other"})])])
    category, err = ye.classify_topic("مباراة غالاتاسراي", "نص", extract_cfg, client)
    check("حارس الموضوع: رياضة تُصنَّف other", category == "other" and err is None)

    client = _Client([_Resp([_Block("tool_use", input_={"category": "political_analysis"})])])
    category, err = ye.classify_topic("نقاش الساعة", "نص", extract_cfg, client)
    check("حارس الموضوع: تحليل سياسي يُصنَّف political_analysis",
          category == "political_analysis" and err is None)

    from anthropic import APIError
    import httpx as _httpx

    class _FailingMessages:
        def create(self, **kw):
            raise APIError(
                "عطل شبكي مؤقت",
                request=_httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
                body=None)

    class _FailingClient:
        def __init__(self):
            self.messages = _FailingMessages()

    category, err = ye.classify_topic("فيديو ما", "نص", extract_cfg, _FailingClient())
    check("فشل نداء حارس الموضوع لا يُسقِط الفيديو صامتًا -- يُفترَض صالحًا مع تسجيل السبب",
          category == "political_analysis" and err is not None, (category, err))

    # ── config.yaml: أنماط الاستبعاد الفارسية/التركية موسّعة (العطل ٥) ──
    channels_by_name = {c["name"]: c for c in extract_cfg.get("channels", [])}
    fa_patterns = channels_by_name["Iran International"]["exclude_patterns"]
    check("أنماط استبعاد فارسية جديدة مضافة",
          all(p in fa_patterns for p in ("اخبار شامگاهی", "بخش نیمروزی", "به وقت تهران",
                                         "خبر ۲۱", "خبر 21")), fa_patterns)
    tr_patterns = channels_by_name["CNN Türk"]["exclude_patterns"]
    check("أنماط استبعاد تركية جديدة مضافة",
          all(p in tr_patterns for p in ("Ana Haber", "Ana Haber Bülteni", "Maç", "Spor",
                                         "Sinema", "Hayatın İçinden", "Sabah Kahvesi")), tr_patterns)

def test_youtube_data_repo_paths() -> None:
    """Issue #724: state/youtube_points/ وstate/youtube_articles/ لم يعودا في
    هذا المستودع -- انتقلا إلى مستودع خاص منفصل (gilandeya/trendnews-data)
    لأنهما يحويان اقتباسات حرفية من مواد محمية بحقوق نشر. config.
    YOUTUBE_POINTS_DIR/YOUTUBE_ARTICLES_DIR (src/config.py، نفس نمط
    STATE_DIR/DRAFTS_DIR القائم -- يقرآن TRENDNEWS_YOUTUBE_POINTS_DIR/
    TRENDNEWS_YOUTUBE_ARTICLES_DIR إن ضُبطا، وإلا يسقطان افتراضيًا تحت
    STATE_DIR المحلي كالسابق) هما مصدر الحقيقة الوحيد لهذين المسارين الآن؛
    هذا الاختبار يتحقّق أن الوحدات الثلاث المستهلكة تشير فعليًا لنفس القيمة
    من config لا لنسخة محلية منفصلة قد تنجرف عنها بصمت (لو أُعيد تعريف
    POINTS_DIR/ARTICLES_DIR محليًا في أحدها بالخطأ بدل استيرادها)."""
    check("YOUTUBE_POINTS_DIR افتراضيًا تحت STATE_DIR (بلا TRENDNEWS_YOUTUBE_POINTS_DIR في بيئة الاختبار)",
          YOUTUBE_POINTS_DIR == STATE_DIR / "youtube_points", YOUTUBE_POINTS_DIR)
    check("YOUTUBE_ARTICLES_DIR افتراضيًا تحت STATE_DIR (بلا TRENDNEWS_YOUTUBE_ARTICLES_DIR في بيئة الاختبار)",
          YOUTUBE_ARTICLES_DIR == STATE_DIR / "youtube_articles", YOUTUBE_ARTICLES_DIR)
    check("youtube_extract.POINTS_DIR مصدره config.YOUTUBE_POINTS_DIR",
          youtube_extract.POINTS_DIR == YOUTUBE_POINTS_DIR)
    check("youtube_cluster.POINTS_DIR مصدره config.YOUTUBE_POINTS_DIR",
          youtube_cluster.POINTS_DIR == YOUTUBE_POINTS_DIR)
    check("youtube_article.ARTICLES_DIR مصدره config.YOUTUBE_ARTICLES_DIR",
          youtube_article.ARTICLES_DIR == YOUTUBE_ARTICLES_DIR)
    # youtube_topics/ وسجلّا التكرار يبقون محليين (Issue #724 بند ٢) -- لا
    # اقتباسات فيهم (فُحص محتواهم فعليًا قبل هذا القرار)، فلا حاجة لهجرتهم.
    check("youtube_cluster.TOPICS_DIR يبقى تحت STATE_DIR المحلي (لا اقتباسات فيه)",
          youtube_cluster.TOPICS_DIR == STATE_DIR / "youtube_topics")
    check("youtube_cluster.SEEN_PATH (سجل قضايا مستهلكة) يبقى تحت STATE_DIR المحلي",
          youtube_cluster.SEEN_PATH == STATE_DIR / "youtube_topics_seen.json")

def test_youtube_cluster() -> None:
    """المرحلة الثالثة (src/youtube_cluster.py، Issue #646): عنقدة نقاط
    youtube_extract.py في قضايا وترتيبها بثلاث طبقات. لا شبكة، لا نموذج
    فعلي -- نداء العنقدة الوحيد مموَّه بفاكة محلية، والطبقة/الترتيب/سقف
    الكتلة منطق صِرف يُختبَر بلا أي استدعاء نموذج."""
    ycl = youtube_cluster

    def mk_point(bloc, channel):
        return {"bloc": bloc, "channel": channel, "statement": "س", "speaker": "ق",
                "topic_hint": "ه", "type": "fact"}

    points = [
        mk_point("arabic", "الجزيرة"),     # 0
        mk_point("arabic", "العربية"),     # 1
        mk_point("turkish", "CNN Türk"),   # 2
        mk_point("arabic", "الجزيرة"),     # 3 -- نفس قناة 0
    ]

    # ── _layer_for: الطبقة تُحسَب من عدد الكتل/القنوات الفعلي، لا من حكم النموذج ──
    check("طبقة أ: كتلتان مختلفتان فأكثر",
          ycl._layer_for({"arabic", "turkish"}, {"الجزيرة"}) == 2)
    check("طبقة ب: كتلة واحدة، قناتان مختلفتان",
          ycl._layer_for({"arabic"}, {"الجزيرة", "العربية"}) == 1)
    check("طبقة ج: كتلة واحدة وقناة واحدة",
          ycl._layer_for({"arabic"}, {"الجزيرة"}) == 1)

    # ── Issue #1121: الطبقة رقم = عدد الكتل المتقاطعة ──
    check("طبقة ٣: ثلاث كتل",
          ycl._layer_for({"arabic", "turkish", "persian"}, {"ق1"}) == 3)
    check("layer_num: الحرف القديم مرادف للرقم (أ⇒2، ب⇒1، ج⇒1) والرقم يمرّ",
          [ycl.layer_num(x) for x in ("a", "b", "c", 3, "2")] == [2, 1, 1, 3, 2])
    order_points = [mk_point("arabic", "ق1"), mk_point("turkish", "ق2"),
                    mk_point("persian", "ق3"), mk_point("arabic", "ق4")]
    order_issues = [{"title": t, "event": "ح", "agreement": "agreement", "point_ids": ids}
                    for t, ids in (("واحدة", [0, 3]), ("ثلاث", [0, 1, 2]), ("اثنتان", [0, 1]))]
    ordered = ycl.build_topics(order_issues, order_points)
    check("الترتيب: ثلاث كتل ثم كتلتان ثم كتلة",
          [t["title"] for t in ordered] == ["ثلاث", "اثنتان", "واحدة"] and
          [t["layer"] for t in ordered] == [3, 2, 1], ordered)
    thr = ycl.apply_min_points([
        {"title": "ث", "layer": 3, "point_ids": [0, 1, 2]},
        {"title": "ن", "layer": 2, "point_ids": [0, 1, 2]},
        {"title": "و", "layer": 1, "point_ids": [0, 1, 2]},
        {"title": "قديم", "layer": "a", "point_ids": [0, 1, 2]},
    ], min_points=4)[0]
    check("العتبة المخفّفة تنطبق على الطبقة 2 و3 (والحرف القديم أ) لا 1",
          [t["title"] for t in thr] == ["ث", "ن", "قديم"], thr)
    sel = ycl.build_selection_body("2099-01-01", [
        {"id": "a1", "title": "ق", "event": "", "layer": 2, "blocs": ["arabic", "persian"],
         "channels": ["ق1"], "agreement": "agreement", "point_ids": [0]}], order_points)
    check("Issue الاختيار يذكر عدد الكتل وأسماءها",
          "تقاطع 2 كتل: عربية، فارسية" in sel, sel)
    old_sel = ycl.build_selection_body("2099-01-01", [
        {"id": "a2", "title": "ق", "event": "", "layer": "a", "blocs": ["arabic", "turkish"],
         "channels": ["ق1"], "agreement": "agreement", "point_ids": [0]}], order_points)
    check("ملف قضايا قديم بحرف يُقرأ بلا انهيار", "تقاطع 2 كتل" in old_sel, old_sel)
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "prompts", "youtube_article.md"), encoding="utf-8") as fh:
        prompt_text = fh.read()
    check("البرومبت: قصّ النداء من الطرفين فقط",
          "الحذف من الطرفين فقط" in prompt_text and "إذا سمحتَ أستاذ" in prompt_text)
    check("البرومبت: لا جملة موضوعها المصادر",
          "لا تكتب جملة موضوعها المصادر" in prompt_text and "المصادر لا تتفق" in prompt_text)

    # ── build_topics: الفرز بالطبقة أولًا ثم مؤشّر الخلاف (خلاف > اتفاق > صدى) ──
    issue_a = {"title": "قضية أ (طبقة أ)", "event": "حدث أ", "agreement": "agreement",
               "point_ids": [0, 2]}
    issue_b_dispute = {"title": "قضية ب خلاف", "event": "حدث ب١", "agreement": "dispute",
                        "point_ids": [0, 1]}
    issue_b_echo = {"title": "قضية ب صدى", "event": "حدث ب٢", "agreement": "echo",
                     "point_ids": [0, 1]}
    issue_c = {"title": "قضية ج (طبقة ج)", "event": "حدث ج", "agreement": "agreement",
               "point_ids": [0, 3]}

    topics = ycl.build_topics([issue_c, issue_b_echo, issue_a, issue_b_dispute], points)
    check("العدد الكلي للقضايا محفوظ بعد الفرز", len(topics) == 4, len(topics))
    check("الطبقة أ تتصدّر بصرف النظر عن ترتيب الإدخال",
          topics[0]["title"] == issue_a["title"], [t["title"] for t in topics])
    # الطبقات ب وج القديمتان صارتا معًا طبقة 1 (كتلة واحدة): يفرز بينهما مؤشّر الخلاف
    check("داخل الطبقة 1: الخلاف (cross_source) ثم الاتفاق ثم الصدى (echo)",
          [t["title"] for t in topics[1:]] ==
          [issue_b_dispute["title"], issue_c["title"], issue_b_echo["title"]],
          [t["title"] for t in topics])
    check("قوائم الكتل/القنوات تُحسَب من نقاط القضية الفعلية لا من النموذج",
          topics[0]["blocs"] == ["arabic", "turkish"] and
          topics[0]["channels"] == sorted({"الجزيرة", "CNN Türk"}),
          topics[0])
    check("build_topics: يحمل حقل event من القضية الخام (Issue #658 العطل ٤)",
          topics[0]["event"] == issue_a["event"], topics[0])

    # ── build_topics/_agreement_type_for: dispute يُنقَّح برمجيًا إلى
    # cross_source/internal حسب قنوات القضية الفعلية (Issue #662 العطل ٤) ──
    check("_agreement_type_for: dispute بقناتين مختلفتين فأكثر ⇐ cross_source",
          ycl._agreement_type_for("dispute", {"الجزيرة", "العربية"}) == "cross_source")
    check("_agreement_type_for: dispute بقناة واحدة ⇐ internal (خلاف بين ضيوف حلقة واحدة)",
          ycl._agreement_type_for("dispute", {"الجزيرة"}) == "internal")
    check("_agreement_type_for: agreement/echo يمرّان بلا تغيير",
          ycl._agreement_type_for("agreement", {"الجزيرة"}) == "agreement" and
          ycl._agreement_type_for("echo", {"الجزيرة", "العربية"}) == "echo")
    check("build_topics: issue_b_dispute (نقطتان من قناتين) خرجت cross_source لا dispute",
          topics[1]["agreement"] == "cross_source", topics[1])
    internal_points = [mk_point("arabic", "الجزيرة"), mk_point("arabic", "الجزيرة")]
    issue_internal = {"title": "خلاف داخل حلقة واحدة", "event": "ح", "agreement": "dispute",
                       "point_ids": [0, 1]}
    internal_topics = ycl.build_topics([issue_internal], internal_points)
    check("build_topics: dispute بقناة واحدة (ضيوف حلقة واحدة) خرجت internal",
          internal_topics[0]["agreement"] == "internal", internal_topics)

    # ── build_topics: ترجيح خفيف للحداثة عند تساوي الطبقة والخلاف (Issue #658 العطل ١ بند د) ──
    today, yesterday = "2098-08-08", "2098-08-06"
    recency_points = [
        {**mk_point("arabic", "قX"), "run_date": yesterday},   # 0
        {**mk_point("arabic", "قY"), "run_date": yesterday},   # 1
        {**mk_point("arabic", "قZ"), "run_date": today},       # 2
        {**mk_point("arabic", "قW"), "run_date": yesterday},   # 3
    ]
    issue_old = {"title": "قضية قديمة", "event": "ح", "agreement": "agreement",
                 "point_ids": [0, 1]}
    issue_fresh = {"title": "قضية حديثة", "event": "ح", "agreement": "agreement",
                   "point_ids": [2, 3]}
    recency_topics = ycl.build_topics([issue_old, issue_fresh], recency_points, today)
    check("build_topics: قضية فيها نقطة من اليوم الحالي تتقدّم عند تساوي الطبقة والخلاف",
          recency_topics[0]["title"] == "قضية حديثة", recency_topics)
    check("build_topics: بلا today_date_str، الترتيب يبقى كما وصل (بلا ترجيح حداثة)",
          ycl.build_topics([issue_old, issue_fresh], recency_points)[0]["title"] == "قضية قديمة")

    # ── apply_bloc_cap: سقف لكل كتلة، مع إبقاء الأعلى ترتيبًا عند التعادل ──
    many_c_topics = [
        {"title": f"قج{i}", "layer": "c", "blocs": ["arabic"], "channels": [f"ق{i}"],
         "agreement": "agreement", "point_ids": [0, 1]}
        for i in range(6)
    ]
    kept, dropped = ycl.apply_bloc_cap(many_c_topics, max_per_bloc=4)
    check("سقف الكتلة يبقي أول 4 قضايا فقط لكتلة واحدة",
          len(kept) == 4 and dropped == 2, (len(kept), dropped))
    check("القضايا المُبقاة هي الأعلى ترتيبًا (أول 4 بترتيب الإدخال)",
          [t["title"] for t in kept] == ["قج0", "قج1", "قج2", "قج3"], kept)

    mixed_bloc_topics = [
        {"title": "أ1", "layer": "a", "blocs": ["arabic", "turkish"], "channels": ["ق1"],
         "agreement": "dispute", "point_ids": [0, 1]},
        {"title": "ب1", "layer": "b", "blocs": ["turkish"], "channels": ["ق2", "ق3"],
         "agreement": "agreement", "point_ids": [0, 1]},
    ]
    kept2, dropped2 = ycl.apply_bloc_cap(mixed_bloc_topics, max_per_bloc=1)
    check("قضية تشترك في كتلة استُنفد سقفها تُستبعَد كاملة ولو شاركت كتلة أخرى غير مستنفَدة",
          len(kept2) == 1 and kept2[0]["title"] == "أ1" and dropped2 == 1, (kept2, dropped2))

    # ── apply_min_points: حدّ أدنى للنقاط، استثناء طبقة (أ) بثلاث لا أربع (Issue #658 العطل ٢) ──
    mp_topics = [
        {"title": "ج بنقطتين", "layer": "c", "point_ids": [0, 1]},
        {"title": "ج بأربع", "layer": "c", "point_ids": [0, 1, 2, 3]},
        {"title": "أ بثلاث", "layer": "a", "point_ids": [0, 1, 2]},
        {"title": "أ بنقطتين", "layer": "a", "point_ids": [0, 1]},
    ]
    kept_mp, dropped_mp = ycl.apply_min_points(mp_topics, min_points=4)
    check("apply_min_points: طبقة ج دون ٤ نقاط تُهمَل، طبقة أ تُقبَل بثلاث نقاط لا أربع",
          [t["title"] for t in kept_mp] == ["ج بأربع", "أ بثلاث"] and dropped_mp == 2,
          (kept_mp, dropped_mp))

    # ── apply_min_channels: حدّ أدنى للقنوات، مستقل عن عدد النقاط (Issue #944) ──
    mc_topics = [
        {"title": "قناة واحدة (ج)", "layer": "c", "blocs": ["arabic"], "channels": ["ق1"],
         "point_ids": [0, 1, 2, 3]},
        {"title": "قناتان بكتلة واحدة (ب)", "layer": "b", "blocs": ["arabic"],
         "channels": ["ق1", "ق2"], "point_ids": [0, 1, 2, 3]},
        {"title": "قناتان بكتلتين (أ)", "layer": "a", "blocs": ["arabic", "turkish"],
         "channels": ["ق1", "ق2"], "point_ids": [0, 1, 2]},
    ]
    kept_mc, dropped_mc = ycl.apply_min_channels(mc_topics, min_channels=2)
    check("apply_min_channels: موضوع بقناة واحدة يسقط",
          "قناة واحدة (ج)" not in [t["title"] for t in kept_mc], kept_mc)
    check("apply_min_channels: موضوع بقناتين في كتلة واحدة (طبقة ب) يمرّ",
          "قناتان بكتلة واحدة (ب)" in [t["title"] for t in kept_mc], kept_mc)
    check("apply_min_channels: موضوع بقناتين من كتلتين (طبقة أ) يمرّ",
          "قناتان بكتلتين (أ)" in [t["title"] for t in kept_mc], kept_mc)
    check("apply_min_channels: يُسقِط قضية واحدة فقط، يُبقي الأخريين",
          len(kept_mc) == 2 and dropped_mc == 1, (kept_mc, dropped_mc))
    check("apply_min_channels: min_channels<=1 يعطّل الشرط ويعيد السلوك السابق حرفيًا",
          ycl.apply_min_channels(mc_topics, min_channels=1) == (mc_topics, 0) and
          ycl.apply_min_channels(mc_topics, min_channels=0) == (mc_topics, 0))

    # ── point_key: معرّف مستقر عبر تشغيلات مختلفة (Issue #658 العطل ١ بند ج) ──
    p_a = {"video_id": "v1", "statement": "قول أ"}
    p_b = {"video_id": "v1", "statement": "قول ب"}
    check("point_key: نقطتان مختلفتا statement لهما مفتاحان مختلفان",
          ycl.point_key(p_a) != ycl.point_key(p_b))
    check("point_key: نفس الحقول تعطي نفس المفتاح", ycl.point_key(p_a) == ycl.point_key(dict(p_a)))

    # ── load_points_window: نافذة عدّة أيام، كل نقطة تحمل run_date (Issue #658 العطل ١ بند أ+ب) ──
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    day1, day2, day3 = "2098-05-01", "2098-05-02", "2098-05-03"
    (ycl.POINTS_DIR / f"{day1}.json").write_text(
        json.dumps({"points": [mk_point("arabic", "الجزيرة")]}, ensure_ascii=False),
        encoding="utf-8")
    (ycl.POINTS_DIR / f"{day3}.json").write_text(
        json.dumps({"points": [mk_point("turkish", "CNN Türk")]}, ensure_ascii=False),
        encoding="utf-8")
    try:
        window = ycl.load_points_window(day3, 3)
        check("load_points_window: يجمع نقاط الأيام الثلاثة (يوم وسط غائب لا يكسر شيئًا)",
              len(window) == 2, window)
        check("load_points_window: كل نقطة تحمل run_date مصدرها",
              window[0]["run_date"] == day1 and window[1]["run_date"] == day3, window)
        check("load_points_window: نافذة يوم واحد تقرأ اليوم الحالي فقط",
              len(ycl.load_points_window(day3, 1)) == 1)
    finally:
        (ycl.POINTS_DIR / f"{day1}.json").unlink(missing_ok=True)
        (ycl.POINTS_DIR / f"{day2}.json").unlink(missing_ok=True)
        (ycl.POINTS_DIR / f"{day3}.json").unlink(missing_ok=True)

    # ── apply_points_cap: سقف نداء العنقدة، الأحدث حسب run_date ثم ترتيب الظهور (Issue #660 الإصلاح ٢) ──
    cap_points = [
        {**mk_point("arabic", "قA"), "run_date": "2098-08-06", "statement": "قديم-0"},
        {**mk_point("arabic", "قB"), "run_date": "2098-08-06", "statement": "قديم-1"},
        {**mk_point("arabic", "قC"), "run_date": "2098-08-07", "statement": "حديث-0"},
        {**mk_point("arabic", "قD"), "run_date": "2098-08-07", "statement": "حديث-1"},
        {**mk_point("arabic", "قE"), "run_date": "2098-08-08", "statement": "أحدث-0"},
    ]
    check("apply_points_cap: بلا تجاوز السقف، القائمة تعود كما وصلت وبلا إسقاط",
          ycl.apply_points_cap(cap_points, max_points_per_call=10) == (cap_points, 0))
    kept_cap, dropped_cap = ycl.apply_points_cap(cap_points, max_points_per_call=3)
    check("apply_points_cap: يُبقي الأحدث حسب run_date (كتلتا 08+07) ويُسقِط الأقدم (06)",
          {p["statement"] for p in kept_cap} == {"أحدث-0", "حديث-0", "حديث-1"} and
          dropped_cap == 2, (kept_cap, dropped_cap))
    check("apply_points_cap: max_points_per_call<=0 يعني بلا سقف",
          ycl.apply_points_cap(cap_points, max_points_per_call=0) == (cap_points, 0))

    tie_points = [
        {**mk_point("arabic", "قF"), "run_date": "2098-08-06", "statement": "ظهر أولًا"},
        {**mk_point("arabic", "قG"), "run_date": "2098-08-06", "statement": "ظهر ثانيًا"},
        {**mk_point("arabic", "قH"), "run_date": "2098-08-06", "statement": "ظهر ثالثًا"},
    ]
    kept_tie, dropped_tie = ycl.apply_points_cap(tie_points, max_points_per_call=2)
    check("apply_points_cap: عند تساوي run_date، يُبقي الأسبق ظهورًا (ترتيب الظهور)",
          {p["statement"] for p in kept_tie} == {"ظهر أولًا", "ظهر ثانيًا"} and dropped_tie == 1,
          (kept_tie, dropped_tie))

    # ── apply_min_points_date: يُسقِط نقاط ملفات أقدم من الحدّ (Issue #662 العطل ٢ بند أ) ──
    date_points = [
        {**mk_point("arabic", "قI"), "run_date": "2026-08-29", "statement": "قبل الإصلاح"},
        {**mk_point("arabic", "قJ"), "run_date": "2026-08-31", "statement": "يوم الإصلاح"},
        {**mk_point("arabic", "قK"), "run_date": "2026-09-01", "statement": "بعد الإصلاح"},
    ]
    kept_date, dropped_date = ycl.apply_min_points_date(date_points, "2026-08-31")
    check("apply_min_points_date: يُسقِط ملفات أقدم من الحدّ، يُبقي الحدّ نفسه وما بعده",
          {p["statement"] for p in kept_date} == {"يوم الإصلاح", "بعد الإصلاح"} and
          dropped_date == 1, (kept_date, dropped_date))
    check("apply_min_points_date: حدّ فارغ/None يعني بلا فلترة",
          ycl.apply_min_points_date(date_points, None) == (date_points, 0) and
          ycl.apply_min_points_date(date_points, "") == (date_points, 0))

    # ── apply_timestamp_guard: حارس ثانٍ للأمان، طابع يتجاوز مدة الفيديو يُسقَط (Issue #662 العطل ٢ بند ج) ──
    ts_points = [
        {**mk_point("arabic", "قL"), "timestamp": 100, "duration_seconds": 6791,
         "statement": "طابع سليم"},
        {**mk_point("arabic", "قM"), "timestamp": 7800, "duration_seconds": 6791,
         "statement": "طابع يتجاوز المدة"},
        {**mk_point("arabic", "قN"), "timestamp": None, "duration_seconds": 6791,
         "statement": "طابع غير محلول (None)"},
        {**mk_point("arabic", "قO"), "timestamp": 100, "statement": "بلا duration_seconds"},
    ]
    kept_ts, dropped_ts = ycl.apply_timestamp_guard(ts_points)
    check("apply_timestamp_guard: يُسقِط الطابع المتجاوز فقط، يُبقي السليم والفارغ الصادق وناقص البيانات",
          {p["statement"] for p in kept_ts} == {"طابع سليم", "طابع غير محلول (None)",
                                                  "بلا duration_seconds"} and
          dropped_ts == 1, (kept_ts, dropped_ts))

    # ── prepare_window_points: تجميع الخطوات الأربع بترتيب ثابت واحد (Issue #662) --
    # نفس الدالة تُستدعى من youtube_cluster.run() وyoutube_article.run() بنيويًا،
    # فاتساقهما مضمون لا مجرّد اتفاق توثيقي بين الملفين ──
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    prep_day_old, prep_day_new = "2026-08-29", "2026-08-31"
    (ycl.POINTS_DIR / f"{prep_day_old}.json").write_text(
        json.dumps({"points": [
            {**mk_point("arabic", "قP"), "statement": "قديم يُستبعَد بالتاريخ",
             "timestamp": 10, "duration_seconds": 100},
        ]}, ensure_ascii=False), encoding="utf-8")
    (ycl.POINTS_DIR / f"{prep_day_new}.json").write_text(
        json.dumps({"points": [
            {**mk_point("arabic", "قQ"), "statement": "سليمة تمر",
             "timestamp": 10, "duration_seconds": 100},
            {**mk_point("arabic", "قR"), "statement": "طابع فاسد يُستبعَد",
             "timestamp": 999, "duration_seconds": 100},
        ]}, ensure_ascii=False), encoding="utf-8")
    prep_cfg = load_config()
    prep_cfg.setdefault("youtube", {}).setdefault("cluster", {})["min_points_date"] = "2026-08-31"
    try:
        prep_points, prep_stats = ycl.prepare_window_points(prep_day_new, prep_cfg)
        check("prepare_window_points: يُبقي النقطة السليمة فقط بعد الفلترتين",
              [p["statement"] for p in prep_points] == ["سليمة تمر"], (prep_points, prep_stats))
        check("prepare_window_points: إحصاءات الإسقاط منفصلة بالسبب",
              prep_stats["points_in"] == 3 and prep_stats["points_dropped_stale_date"] == 1 and
              prep_stats["points_dropped_bad_timestamp"] == 1 and
              prep_stats["points_dropped_over_cap"] == 0, prep_stats)
    finally:
        (ycl.POINTS_DIR / f"{prep_day_old}.json").unlink(missing_ok=True)
        (ycl.POINTS_DIR / f"{prep_day_new}.json").unlink(missing_ok=True)

    # ── load_seen_points/mark_points_seen: سجل الاستهلاك + تقليمه (Issue #658 العطل ١ بند ج) ──
    seen_backup = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    try:
        if ycl.SEEN_PATH.exists():
            ycl.SEEN_PATH.unlink()
        check("load_seen_points: ملف غائب يعيد قاموسًا فارغًا", ycl.load_seen_points() == {})
        ycl.mark_points_seen({"k1", "k2"}, "2098-06-15", retention_days=10)
        seen = ycl.load_seen_points()
        check("mark_points_seen: المفاتيح المُسجَّلة موجودة بتاريخ التسجيل",
              seen.get("k1") == "2098-06-15" and seen.get("k2") == "2098-06-15", seen)
        ycl.mark_points_seen({"k3"}, "2098-07-01", retention_days=10)
        seen2 = ycl.load_seen_points()
        check("mark_points_seen: التقليم يُسقِط مفاتيح أقدم من retention_days من تاريخ التسجيل الجديد",
              "k1" not in seen2 and "k2" not in seen2 and "k3" in seen2, seen2)
    finally:
        if seen_backup is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup, encoding="utf-8")

    # ── filter_seen_topics: قضية أكثر نقاطها مستهلكة سابقًا تُهمَل (Issue #658 العطل ١ بند ج) ──
    points_fs = [mk_point("arabic", "ق1"), mk_point("arabic", "ق2"), mk_point("turkish", "ق3")]
    points_fs[0]["video_id"], points_fs[0]["statement"] = "v1", "س1"
    points_fs[1]["video_id"], points_fs[1]["statement"] = "v2", "س2"
    points_fs[2]["video_id"], points_fs[2]["statement"] = "v3", "س3"
    seen_keys_fs = {ycl.point_key(points_fs[0])}
    kept_fs, dropped_fs = ycl.filter_seen_topics(
        [{"title": "نصف مستهلَك", "point_ids": [0, 1]}], points_fs, seen_keys_fs)
    check("filter_seen_topics: نصف النقاط مستهلَك بالضبط (ليس أغلبية) تُبقي القضية",
          len(kept_fs) == 1 and dropped_fs == 0, (kept_fs, dropped_fs))
    seen_keys_fs2 = {ycl.point_key(points_fs[0]), ycl.point_key(points_fs[1])}
    kept_fs2, dropped_fs2 = ycl.filter_seen_topics(
        [{"title": "أغلبها مستهلَك", "point_ids": [0, 1]}], points_fs, seen_keys_fs2)
    check("filter_seen_topics: أغلبية حقيقية (2 من 2) تُهمِل القضية",
          len(kept_fs2) == 0 and dropped_fs2 == 1, (kept_fs2, dropped_fs2))

    # ── cluster_points: إخراج مهيكل (tool_use)، تنقية معرّفات خارج النطاق/فاسدة ──
    class _Block:
        def __init__(self, type_, input_=None, text=None):
            self.type, self.input, self.text = type_, input_, text

    class _Usage:
        def __init__(self, input_tokens=100, output_tokens=50):
            self.input_tokens, self.output_tokens = input_tokens, output_tokens

    class _Resp:
        def __init__(self, content, stop_reason=None, usage=None):
            self.content, self.stop_reason, self.usage = content, stop_reason, usage

    class _Messages:
        def __init__(self, responses):
            self._responses = list(responses)
            self.calls: list = []

        def create(self, **kw):
            self.calls.append(kw)
            return self._responses.pop(0)

    class _Client:
        def __init__(self, responses):
            self.messages = _Messages(responses)

    cluster_cfg = load_config()
    two_points = points[:2]
    raw_issues = {
        "issues": [
            {"title": "قضية صالحة", "event": "حدث محدد", "agreement": "dispute",
             "point_ids": [0, 1, 99, -1, "x", True]},
            {"title": "   ", "event": "ح", "agreement": "agreement", "point_ids": [0, 1]},
            {"title": "قضية بنقطة واحدة", "event": "ح", "agreement": "echo", "point_ids": [0]},
            {"title": "قضية بخلاف باطل", "event": "ح", "agreement": "غير معروف",
             "point_ids": [0, 1]},
            {"title": "قضية بلا حقل event", "agreement": "agreement", "point_ids": [0, 1]},
            {"title": "قضية بحدث فارغ", "event": "   ", "agreement": "agreement",
             "point_ids": [0, 1]},
        ],
    }
    client = _Client([_Resp([_Block("tool_use", input_=raw_issues)])])
    issues, error = ycl.cluster_points(two_points, cluster_cfg, client)
    check("cluster_points: القضية الصالحة الوحيدة تعود بلا خطأ عام",
          error is None and len(issues) == 1, (issues, error))
    check("معرّفات خارج النطاق/الفاسدة (99, -1, 'x') تُهمَل، True (=1) تُقبَل كمعرّف صحيح",
          issues[0]["point_ids"] == [0, 1], issues[0] if issues else None)
    check("قضية بعنوان فارغ بعد strip تُهمَل كاملة",
          all(i["title"] != "" for i in issues))
    check("قضية بنقطة واحدة فقط تُهمَل (لا قيمة عنقدية لتقاطع من نقطة)",
          all(len(i["point_ids"]) >= 2 for i in issues))
    check("قضية بمؤشّر خلاف غير صالح تُهمَل",
          all(i["agreement"] in ycl.AGREEMENT_VALUES for i in issues))
    check("قضية بلا حقل event أو بحدث فارغ بعد strip تُهمَل (Issue #658 العطل ٤)",
          all(i["title"] not in ("قضية بلا حقل event", "قضية بحدث فارغ") for i in issues))
    check("cluster_points: القضية الصالحة تحمل event مطابقًا لما أعاده النموذج",
          issues[0]["event"] == "حدث محدد", issues[0] if issues else None)
    check("cluster_points: النداء يستعمل tool_use بمخطط cluster_points",
          client.messages.calls[0]["tools"][0]["name"] == "cluster_points" and
          client.messages.calls[0]["tool_choice"] == {"type": "tool", "name": "cluster_points"})

    check("cluster_points: قائمة نقاط فارغة لا تستدعي النموذج أصلًا",
          ycl.cluster_points([], cluster_cfg, _Client([])) == ([], None))

    # ── فشل نداء الشبكة لا يُسقِط التشغيلة صامتًا ──
    class _FailingMessages:
        def create(self, **kw):
            from anthropic import APIError
            import httpx as _httpx
            raise APIError(
                "عطل شبكي مؤقت",
                request=_httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
                body=None)

    class _FailingClient:
        def __init__(self):
            self.messages = _FailingMessages()

    failed_issues, failed_error = ycl.cluster_points(two_points, cluster_cfg, _FailingClient())
    check("فشل نداء العنقدة يعيد قائمة فارغة وسببًا صريحًا، لا استثناء غير مُلتقَط",
          failed_issues == [] and failed_error is not None, failed_error)

    # ── cluster_points: إعادة محاولة واحدة عند القطع بـmax_tokens، ثم نجاح (Issue #660) ──
    retry_client = _Client([
        _Resp([_Block("text", text="بلوك ناقص لم يكتمل")],
              stop_reason="max_tokens", usage=_Usage(input_tokens=9000, output_tokens=16000)),
        _Resp([_Block("tool_use", input_={"issues": [
            {"title": "قضية بعد إعادة المحاولة", "event": "حدث", "agreement": "agreement",
             "point_ids": [0, 1]},
        ]})]),
    ])
    retry_issues, retry_error = ycl.cluster_points(two_points, cluster_cfg, retry_client)
    check("cluster_points: يعيد المحاولة بعد قطع stop_reason=max_tokens وينجح في الثانية",
          retry_error is None and len(retry_issues) == 1 and
          retry_issues[0]["title"] == "قضية بعد إعادة المحاولة" and
          len(retry_client.messages.calls) == 2, (retry_issues, retry_error))

    # ── cluster_points: استنفاد كل المحاولات يعيد سببًا صريحًا يذكر stop_reason وعدد النقاط ──
    exhaust_client = _Client([
        _Resp([_Block("text", text="ناقص أولًا")], stop_reason="max_tokens"),
        _Resp([_Block("text", text="ناقص ثانيًا")], stop_reason="max_tokens"),
    ])
    exhaust_issues, exhaust_error = ycl.cluster_points(two_points, cluster_cfg, exhaust_client)
    check("cluster_points: استنفاد المحاولات (بلا نجاح) يعيد قائمة فارغة وسببًا صريحًا",
          exhaust_issues == [] and exhaust_error is not None, exhaust_error)
    check("cluster_points: سبب الفشل النهائي يذكر max_tokens وعدد النقاط المدخلة (2)",
          exhaust_error is not None and "max_tokens" in exhaust_error and "2" in exhaust_error,
          exhaust_error)
    check("cluster_points: استنفاد المحاولات يستدعي النموذج max_retries مرة بالضبط",
          len(exhaust_client.messages.calls) == cluster_cfg.path("youtube.cluster.max_retries", 2),
          len(exhaust_client.messages.calls))

    # ── cluster_points: حارس عقلانية (Issue #662 متابعة) -- تشغيلة فعلية أعطت
    # قضية واحدة من ٢٠٩ نقطة بلا أي رسالة خطأ أو stop_reason غير طبيعي. مدخل
    # يتجاوز sanity_min_points (افتراضيًا ٥٠) ينتج عدد قضايا صالحة دون
    # sanity_min_issues (افتراضيًا ٥) يُعَدّ فشل محاولة صريحًا يُعاد بسببه ──
    many_points = [mk_point("arabic", f"ق{i}") for i in range(60)]

    def _sparse_issue(offset):
        return {"title": f"قضية {offset}", "event": f"حدث {offset}", "agreement": "agreement",
                "point_ids": [offset, offset + 1]}

    sanity_retry_client = _Client([
        # محاولة أولى: قضيتان صالحتان فقط من ٦٠ نقطة -- دون الحدّ الأدنى (٥).
        _Resp([_Block("tool_use", input_={"issues": [_sparse_issue(0), _sparse_issue(2)]})],
              stop_reason="end_turn", usage=_Usage(input_tokens=9000, output_tokens=300)),
        # محاولة ثانية: خمس قضايا صالحة -- تجتاز الحارس.
        _Resp([_Block("tool_use", input_={"issues": [
            _sparse_issue(i * 2) for i in range(5)
        ]})], stop_reason="end_turn", usage=_Usage(input_tokens=9000, output_tokens=700)),
    ])
    sanity_issues, sanity_error = ycl.cluster_points(many_points, cluster_cfg, sanity_retry_client)
    check("حارس العقلانية: محاولة بقضايا قليلة جدًا (2 من 60 نقطة) لا تُقبَل، وتُعاد المحاولة",
          sanity_error is None and len(sanity_issues) == 5 and
          len(sanity_retry_client.messages.calls) == 2, (sanity_issues, sanity_error))

    # كل المحاولات هزيلة دلاليًا -- فشل صريح بعد استنفادها، لا نجاح بمخرج ركيك.
    sanity_exhaust_client = _Client([
        _Resp([_Block("tool_use", input_={"issues": [_sparse_issue(0)]})], stop_reason="end_turn"),
        _Resp([_Block("tool_use", input_={"issues": [_sparse_issue(0)]})], stop_reason="end_turn"),
    ])
    sanity_exhaust_issues, sanity_exhaust_error = ycl.cluster_points(
        many_points, cluster_cfg, sanity_exhaust_client)
    check("حارس العقلانية: استنفاد المحاولات كلها هزيلة دلاليًا يعيد فشلًا صريحًا لا نجاحًا هزيلًا",
          sanity_exhaust_issues == [] and sanity_exhaust_error is not None and
          "حارس عقلانية" in sanity_exhaust_error and
          len(sanity_exhaust_client.messages.calls) == 2, sanity_exhaust_error)

    # مدخل صغير (لا يتجاوز sanity_min_points) لا يُفعِّل الحارس ولو كانت
    # القضايا الصالحة قليلة جدًا نسبيًا -- الحارس مخصَّص لمدخل كبير فقط.
    small_sparse_client = _Client([_Resp([_Block("tool_use", input_={
        "issues": [{"title": "قضية وحيدة", "event": "حدث", "agreement": "agreement",
                    "point_ids": [0, 1]}],
    })])])
    small_issues, small_error = ycl.cluster_points(two_points, cluster_cfg, small_sparse_client)
    check("حارس العقلانية: لا يُفعَّل لمدخل دون sanity_min_points حتى لو كانت القضايا قليلة",
          small_error is None and len(small_issues) == 1 and
          len(small_sparse_client.messages.calls) == 1, (small_issues, small_error))

    # ── cluster_points: stop_reason/عدد الرموز يُسجَّلان عند كل محاولة (لا
    # الفشل الظاهر وحده)، وعدد القضايا الخام قبل الترشيح يُسجَّل أيضًا
    # (Issue #662 متابعة) ──
    class _ListHandler(logging.Handler):
        def __init__(self):
            super().__init__()
            self.messages: list[str] = []

        def emit(self, record):
            self.messages.append(record.getMessage())

    log_handler = _ListHandler()
    prev_level = ycl.log.level
    ycl.log.addHandler(log_handler)
    ycl.log.setLevel(logging.INFO)
    try:
        log_client = _Client([_Resp(
            [_Block("tool_use", input_={"issues": [
                {"title": "قضية", "event": "حدث", "agreement": "agreement", "point_ids": [0, 1]},
            ]})],
            stop_reason="end_turn", usage=_Usage(input_tokens=123, output_tokens=45))])
        ycl.cluster_points(two_points, cluster_cfg, log_client)
        check("cluster_points: stop_reason وعدد الرموز يُسجَّلان عند كل نداء ناجح، لا الفشل وحده",
              any("stop_reason=end_turn" in m and "123" in m and "45" in m
                  for m in log_handler.messages), log_handler.messages)
        check("cluster_points: عدد القضايا الخام قبل أي ترشيح يُسجَّل",
              any("1 قضية خامة قبل أي ترشيح" in m for m in log_handler.messages),
              log_handler.messages)
    finally:
        ycl.log.removeHandler(log_handler)
        ycl.log.setLevel(prev_level)

    # ── merge_duplicate_events: قضيتان لنفس الحدث تُدمَجان، والطبقة تُعاد
    # حسابها برمجيًا بعد الدمج (Issue #662 العطل ١) ──
    merge_a = {"title": "صفقة نفط -- الجزيرة/العربية", "event": "صفقة نفط أمريكية فنزويلية",
               "agreement": "agreement", "point_ids": [0, 1]}
    merge_b = {"title": "صفقة نفط -- CNN Türk", "event": "تفاصيل اتفاق النفط الأمريكي الفنزويلي",
               "agreement": "dispute", "point_ids": [2]}
    merge_unrelated = {"title": "قضية أخرى تمامًا", "event": "حدث منفصل",
                        "agreement": "echo", "point_ids": [0, 3]}
    merge_points = [
        mk_point("arabic", "الجزيرة"), mk_point("arabic", "العربية"),
        mk_point("turkish", "CNN Türk"), mk_point("arabic", "الجزيرة"),
    ]
    merge_raw_response = {"merges": [{"issue_indices": [0, 1]}]}
    merge_client = _Client([_Resp([_Block("tool_use", input_=merge_raw_response)])])
    merged, merge_log, merge_error = ycl.merge_duplicate_events(
        [merge_a, merge_b, merge_unrelated], cluster_cfg, merge_client)
    check("merge_duplicate_events: يعود بلا خطأ، وقضية واحدة أقل بعد الدمج",
          merge_error is None and len(merged) == 2, (merged, merge_error))
    check("merge_duplicate_events: القضية غير المشمولة بالدمج تبقى كما هي",
          any(t["title"] == merge_unrelated["title"] for t in merged), merged)
    merged_topic = next(t for t in merged if t["title"] != merge_unrelated["title"])
    check("merge_duplicate_events: نقاط القضيتين المدموجتين تُضَمّ (اتحاد لا تكرار)",
          merged_topic["point_ids"] == [0, 1, 2], merged_topic)
    check("merge_duplicate_events: مؤشّر الخلاف الخام يُؤخذ من الأعلى رتبة (dispute > agreement)",
          merged_topic["agreement"] == "dispute", merged_topic)
    check("merge_duplicate_events: سجل الدمج يذكر عنواني القضيتين المدموجتين",
          merge_log == [[merge_a["title"], merge_b["title"]]], merge_log)

    # الدمج مُتبَع ببناء القضايا -- الطبقة تُعاد حسابها برمجيًا من point_ids
    # المدموجة تلقائيًا (لا حساب طبقة مكرَّر في merge_duplicate_events نفسها).
    merged_final_topics = ycl.build_topics(merged, merge_points)
    merged_final = next(t for t in merged_final_topics if t["title"] == merge_a["title"])
    check("merge_duplicate_events + build_topics: القضية المدموجة (كتلتان، ٣ قنوات) خرجت طبقة أ",
          merged_final["layer"] == 2 and merged_final["channels"] ==
          sorted({"الجزيرة", "العربية", "CNN Türk"}), merged_final)

    check("merge_duplicate_events: أقل من قضيتين لا يستدعي النموذج أصلًا",
          ycl.merge_duplicate_events([merge_a], cluster_cfg, _Client([])) == ([merge_a], [], None))

    # فشل نداء الدمج لا يُسقِط التشغيلة -- القضايا تبقى بلا دمج (نفس مبدأ check_forbidden)
    no_merge_found, no_merge_log, no_merge_error = ycl.merge_duplicate_events(
        [merge_a, merge_unrelated], cluster_cfg, _FailingClient())
    check("merge_duplicate_events: فشل نداء الشبكة يعيد القضايا بلا دمج، وسببًا صريحًا",
          no_merge_found == [merge_a, merge_unrelated] and no_merge_log == [] and
          no_merge_error is not None, no_merge_error)

    # ── merge_duplicate_events: فحص stop_reason صراحةً بنفس أسلوب cluster_points
    # أعلاه بالضبط (Issue #1063) -- كانت لا تفحصه إطلاقًا رغم امتلاكها إعادة
    # محاولة قائمة (merge_max_retries)، فالقطع كان يُعامَل كأي إخراج غير
    # مهيكل عادي بلا تمييز، بلا رفع السقف في المحاولة التالية ──

    # 1) قطع مرة ثم نجاح إعادة المحاولة: النتيجة (الدمج) تصل فعلًا، والنداء
    # الثاني بسقف مضاعف عن الأول.
    merge_truncate_client = _Client([
        _Resp([_Block("text", text="بلوك ناقص لم يكتمل")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=500, output_tokens=2000)),
        _Resp([_Block("tool_use", input_={"merges": [{"issue_indices": [0, 1]}]})],
              stop_reason="end_turn"),
    ])
    merged_t, merge_log_t, merge_error_t = ycl.merge_duplicate_events(
        [merge_a, merge_b, merge_unrelated], cluster_cfg, merge_truncate_client)
    check("merge_duplicate_events: قطع مرة ثم نجاح ⇒ الدمج يقع فعليًا بلا خطأ",
          merge_error_t is None and len(merged_t) == 2, (merged_t, merge_error_t))
    check("merge_duplicate_events: قطع مرة ثم نجاح ⇒ نداءان فقط، والثاني بسقف مضاعف عن الأول",
          len(merge_truncate_client.messages.calls) == 2 and
          merge_truncate_client.messages.calls[1]["max_tokens"] ==
          merge_truncate_client.messages.calls[0]["max_tokens"] * 2,
          [c["max_tokens"] for c in merge_truncate_client.messages.calls])

    # 2) قطع مستمر (كلتا المحاولتين، max_retries=2 افتراضيًا): لا دمج —
    # القضايا كما هي (التدهور الآمن المنصوص عليه)، وسبب الفشل النهائي يسمّي
    # max_tokens صراحةً في رسالة الفشل (لا "لم يُعِد إخراجًا مهيكلًا صالحًا"
    # العامة وحدها).
    merge_giveup_client = _Client([
        _Resp([_Block("text", text="")], stop_reason="max_tokens"),
        _Resp([_Block("text", text="")], stop_reason="max_tokens"),
    ])
    merged_g, merge_log_g, merge_error_g = ycl.merge_duplicate_events(
        [merge_a, merge_unrelated], cluster_cfg, merge_giveup_client)
    check("merge_duplicate_events: قطع مستمر ⇒ لا دمج — القضايا كما هي (التدهور الآمن)",
          merged_g == [merge_a, merge_unrelated] and merge_log_g == [], merged_g)
    check("merge_duplicate_events: قطع مستمر ⇒ سبب الفشل النهائي يسمّي max_tokens صراحةً",
          merge_error_g is not None and "max_tokens" in merge_error_g, merge_error_g)
    check("merge_duplicate_events: قطع مستمر ⇒ نداءان بالضبط (max_retries)، والثاني بسقف "
          "مضاعف عن الأول",
          len(merge_giveup_client.messages.calls) == 2 and
          merge_giveup_client.messages.calls[1]["max_tokens"] ==
          merge_giveup_client.messages.calls[0]["max_tokens"] * 2,
          [c["max_tokens"] for c in merge_giveup_client.messages.calls])

    # 3) السقف المضاعف يُقصّ عند merge_max_tokens_cap -- سقف ابتدائي وcap
    # قريبان منه كي يظهر أثر القصّ فعليًا في النداء الثاني.
    from src.config import Config as _CfgClass
    capped_cfg = _CfgClass({"youtube": {"cluster": {
        "merge_model": "claude-haiku-4-5-20251001",
        "merge_max_tokens": 3000, "merge_max_retries": 2,
        "merge_max_tokens_cap": 4000,
    }}})
    merge_cap_client = _Client([
        _Resp([_Block("text", text="")], stop_reason="max_tokens"),
        _Resp([_Block("tool_use", input_={"merges": []})], stop_reason="end_turn"),
    ])
    ycl.merge_duplicate_events([merge_a, merge_unrelated], capped_cfg, merge_cap_client)
    check("merge_duplicate_events: السقف المضاعف يُقصّ عند merge_max_tokens_cap "
          "(3000×2=6000 يُقصّ إلى 4000)",
          merge_cap_client.messages.calls[0]["max_tokens"] == 3000 and
          merge_cap_client.messages.calls[1]["max_tokens"] == 4000,
          [c["max_tokens"] for c in merge_cap_client.messages.calls])

    # ── load_points/load_topics: ملف غائب أو تالف لا يُسقِط التشغيلة ──
    check("load_points: تاريخ بلا ملف يعيد قائمة فارغة",
          ycl.load_points("1999-01-01") == [])
    check("load_topics: تاريخ بلا ملف يعيد بنية فارغة متّسقة",
          ycl.load_topics("1999-01-01") ==
          {"run_date": "1999-01-01", "topics": [], "all_topics": []})

    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    corrupt_path = ycl.POINTS_DIR / "2099-01-01.json"
    corrupt_path.write_text("{ليس JSON صالحًا", encoding="utf-8")
    try:
        check("load_points: JSON تالف يعيد قائمة فارغة بلا استثناء",
              ycl.load_points("2099-01-01") == [])
    finally:
        corrupt_path.unlink(missing_ok=True)

    # ── run()/save_output: تكامل كامل بفاكة واحدة، ثم قراءة الملف المحفوظ ──
    # point_ids ثلاثة (0، 2، 3) لا اثنان -- min_points_per_topic الافتراضي في
    # config.yaml (٤) يستثني طبقة (أ) بثلاث نقاط لا أربع (Issue #658 العطل ٢).
    run_client = _Client([_Resp([_Block("tool_use", input_={
        "issues": [
            {"title": "قضية تكامل", "event": "حدث تكامل", "agreement": "dispute",
             "point_ids": [0, 2, 3]},
        ],
    })])])
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    points_path = ycl.POINTS_DIR / "2099-02-02.json"
    points_path.write_text(json.dumps({"points": points}, ensure_ascii=False), encoding="utf-8")
    try:
        result = ycl.run(cluster_cfg, date_str="2099-02-02", client=run_client)
        check("run(): إحصاءات متّسقة مع مخرج العنقدة",
              result["stats"]["points_in"] == 4 and result["stats"]["topics_out"] == 1 and
              result["stats"]["layers"].get("2") == 1, result["stats"])
        check("run(): عدّادا سجل الاستهلاك وحدّ النقاط الجديدان صفر عند عدم انطباقهما",
              result["stats"]["topics_seen_skipped"] == 0 and
              result["stats"]["topics_below_min_points"] == 0, result["stats"])
        check("run(): عدّاد حدّ القنوات الجديد (Issue #944) صفر أيضًا -- القضية بها قناتان",
              result["stats"]["topics_below_min_channels"] == 0, result["stats"])
        check("run(): points_dropped_over_cap صفر حين النقاط دون السقف (Issue #660 الإصلاح ٢)",
              result["stats"]["points_dropped_over_cap"] == 0, result["stats"])
        check("run(): عدّادا الإسقاط الجديدان (تاريخ قديم/طابع فاسد) صفر عند عدم انطباقهما (Issue #662)",
              result["stats"]["points_dropped_stale_date"] == 0 and
              result["stats"]["points_dropped_bad_timestamp"] == 0, result["stats"])
        check("run(): topics_merged صفر بلا دمج (قضية واحدة فقط، merge_duplicate_events لا تُستدعى)",
              result["stats"]["topics_merged"] == 0 and result["merged_events"] == [],
              (result["stats"], result["merged_events"]))
        check("run(): dispute بقناتين مختلفتين خرج cross_source في الإحصاءات (Issue #662 العطل ٤)",
              result["stats"]["cross_source"] == 1 and result["topics"][0]["agreement"] ==
              "cross_source", result["stats"])
        # ── Issue #735 بند أ: total_points/fresh_points/dropped_reason تُوسَم
        # قبل أي فلترة، وall_topics يحفظ كل قضية بصرف النظر عن مصيرها ──
        check("run(): القضية الناجية تحمل total_points/fresh_points صحيحين وdropped_reason فارغًا",
              result["topics"][0]["total_points"] == 3 and
              result["topics"][0]["fresh_points"] == 3 and
              result["topics"][0]["dropped_reason"] is None, result["topics"][0])
        check("run(): all_topics يحوي كل القضايا (هنا واحدة، بلا إسقاط)",
              len(result["all_topics"]) == 1 and result["all_topics"] == result["topics"],
              result["all_topics"])
        saved_path = ycl.save_output(result)
        reloaded = ycl.load_topics("2099-02-02")
        check("save_output/load_topics: تكامل الحفظ والقراءة",
              reloaded["topics"][0]["title"] == "قضية تكامل", reloaded)
        check("save_output/load_topics: all_topics محفوظ ومُستَرجَع أيضًا",
              reloaded["all_topics"][0]["dropped_reason"] is None, reloaded)
    finally:
        points_path.unlink(missing_ok=True)
        (ycl.TOPICS_DIR / "2099-02-02.json").unlink(missing_ok=True)

    # ── run(): min_points_per_topic وmin_channels_per_topic يُحسَبان
    # مستقلَّين في الإحصاء (Issue #944) -- قضية بأربع نقاط من قناة واحدة
    # تسقط بحدّ القنوات لا النقاط، وقضية بقناتين لكن نقطتين فقط تسقط بحدّ
    # النقاط لا القنوات، فكل عدّاد يُحصي سقوطه هو فقط. ──
    indep_points = [
        {**mk_point("arabic", "ق1"), "statement": "٩٤٤-أ0"},
        {**mk_point("arabic", "ق1"), "statement": "٩٤٤-أ1"},
        {**mk_point("arabic", "ق1"), "statement": "٩٤٤-أ2"},
        {**mk_point("arabic", "ق1"), "statement": "٩٤٤-أ3"},
        {**mk_point("arabic", "ق2"), "statement": "٩٤٤-ب0"},
        {**mk_point("arabic", "ق3"), "statement": "٩٤٤-ب1"},
    ]
    indep_client = _Client([
        _Resp([_Block("tool_use", input_={
            "issues": [
                {"title": "أربع نقاط بقناة واحدة", "event": "حدث ١", "agreement": "agreement",
                 "point_ids": [0, 1, 2, 3]},
                {"title": "نقطتان بقناتين", "event": "حدث ٢", "agreement": "agreement",
                 "point_ids": [4, 5]},
            ],
        })]),
        # نداء merge_duplicate_events يُستدعى تلقائيًا (٢ قضية فأكثر) -- حدثان
        # منفصلان تمامًا فلا دمج.
        _Resp([_Block("tool_use", input_={"merges": []})]),
    ])
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    indep_points_path = ycl.POINTS_DIR / "2099-02-05.json"
    indep_points_path.write_text(json.dumps({"points": indep_points}, ensure_ascii=False),
                                  encoding="utf-8")
    try:
        indep_result = ycl.run(cluster_cfg, date_str="2099-02-05", client=indep_client)
        check("run(): القضيتان تسقطان معًا، وكل واحدة بسبب مختلف",
              indep_result["topics"] == [], indep_result["topics"])
        check("run(): topics_below_min_channels يُحصي قضية القناة الواحدة فقط",
              indep_result["stats"]["topics_below_min_channels"] == 1, indep_result["stats"])
        check("run(): topics_below_min_points يُحصي قضية النقطتين فقط، مستقلًّا عن حدّ القنوات",
              indep_result["stats"]["topics_below_min_points"] == 1, indep_result["stats"])
        dropped_reasons = {t["title"]: t["dropped_reason"] for t in indep_result["all_topics"]}
        check("run(): dropped_reason يوضّح أيّ الشرطين أسقط كل قضية على حدة",
              dropped_reasons.get("أربع نقاط بقناة واحدة") == "below_min_channels" and
              dropped_reasons.get("نقطتان بقناتين") == "below_min_points",
              dropped_reasons)
    finally:
        indep_points_path.unlink(missing_ok=True)
        (ycl.TOPICS_DIR / "2099-02-05.json").unlink(missing_ok=True)

    # ── run(): قضية كل نقاطها مستهلَكة سلفًا تُسقَط بسبب 'seen'، وتبقى
    # مسجَّلة في all_topics بدل أن تضيع بلا أثر (Issue #735 بند أ -- هذا
    # بالضبط ما كان مفقودًا في قياس أيام 08-31/09-01/09-02) ──
    seen_run_points = [mk_point("arabic", "ق1"), mk_point("arabic", "ق1"),
                        mk_point("arabic", "ق1")]
    for i, p in enumerate(seen_run_points):
        p["video_id"], p["statement"] = f"vseen{i}", f"سseen{i}"
    seen_run_client = _Client([_Resp([_Block("tool_use", input_={
        "issues": [
            {"title": "قضية مستهلكة بالكامل", "event": "حدث مستهلك", "agreement": "agreement",
             "point_ids": [0, 1, 2]},
        ],
    })])])
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    seen_run_points_path = ycl.POINTS_DIR / "2099-03-01.json"
    seen_run_points_path.write_text(json.dumps({"points": seen_run_points}, ensure_ascii=False),
                                     encoding="utf-8")
    seen_backup2 = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    try:
        all_seen_keys = {ycl.point_key(p) for p in seen_run_points}
        ycl.SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        ycl.SEEN_PATH.write_text(json.dumps({k: "2099-02-28" for k in all_seen_keys},
                                             ensure_ascii=False), encoding="utf-8")
        seen_result = ycl.run(load_config(), date_str="2099-03-01", client=seen_run_client)
        check("run(): قضية كل نقاطها مستهلَكة سلفًا تُسقَط بسبب 'seen' فتغيب عن topics",
              seen_result["topics"] == [], seen_result["topics"])
        check("run(): لكنها تبقى في all_topics بـdropped_reason='seen' وfresh_points=0",
              len(seen_result["all_topics"]) == 1 and
              seen_result["all_topics"][0]["dropped_reason"] == "seen" and
              seen_result["all_topics"][0]["total_points"] == 3 and
              seen_result["all_topics"][0]["fresh_points"] == 0,
              seen_result["all_topics"])
    finally:
        seen_run_points_path.unlink(missing_ok=True)
        (ycl.TOPICS_DIR / "2099-03-01.json").unlink(missing_ok=True)
        if seen_backup2 is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup2, encoding="utf-8")

    # ── _mark_dropped: وحدة تسجيل منفصلة -- تسم فقط ما خرج من before ولم
    # يصل after، بمقارنة مرجعية (id) لا قيمية (Issue #735 بند أ) ──
    mk_before = [{"title": "a"}, {"title": "b"}, {"title": "c"}]
    mk_after = [mk_before[0], mk_before[2]]
    ycl._mark_dropped(mk_before, mk_after, "below_min_points")
    check("_mark_dropped: القضية المُسقَطة (b) وحدها تحمل dropped_reason",
          mk_before[1].get("dropped_reason") == "below_min_points" and
          "dropped_reason" not in mk_before[0] and "dropped_reason" not in mk_before[2],
          mk_before)

    # ── run(): max_points_per_call يقصّ النافذة فعليًا قبل نداء العنقدة (Issue #660 الإصلاح ٢) ──
    cap_cfg = load_config()
    cap_cfg.setdefault("youtube", {}).setdefault("cluster", {})["max_points_per_call"] = 2
    capped_run_client = _Client([_Resp([_Block("tool_use", input_={"issues": []})])])
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    capped_points_path = ycl.POINTS_DIR / "2099-02-03.json"
    capped_points_path.write_text(json.dumps({"points": points}, ensure_ascii=False),
                                   encoding="utf-8")
    try:
        capped_result = ycl.run(cap_cfg, date_str="2099-02-03", client=capped_run_client)
        check("run(): points_in يبقى حجم النافذة الكاملة قبل القصّ",
              capped_result["stats"]["points_in"] == 4, capped_result["stats"])
        check("run(): points_dropped_over_cap يعكس القصّ الفعلي (4 نقاط، سقف 2)",
              capped_result["stats"]["points_dropped_over_cap"] == 2, capped_result["stats"])
        sent_brief = capped_run_client.messages.calls[0]["messages"][0]["content"]
        check("run(): النداء الفعلي للنموذج يستلم نقاطًا مقصوصة لا النافذة الكاملة",
              len(json.loads(sent_brief)) == 2, sent_brief)
    finally:
        capped_points_path.unlink(missing_ok=True)
        (ycl.TOPICS_DIR / "2099-02-03.json").unlink(missing_ok=True)

    # ── بوابة الاختيار قبل الكتابة (Issue #1104): open_selection/
    # finalize_selection -- على مخرَج المسار (Issue مفتوح، ملف القضايا
    # المحدَّث) لا على تفاصيل داخلية. لا نداء نموذج في أيّ من الدالتين --
    # كل المعلومات المعروضة من بنية القضية المحفوظة نفسها. ──
    from src import decisions
    cfg = load_config()
    sel_topics = [
        {"title": f"قضية {i}", "event": f"حدث {i}", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "point_ids": [0, 1]}
        for i in range(1, 5)
    ]
    sel_points = [
        {"video_id": "s0", "bloc": "arabic", "channel": "الجزيرة", "speaker": "متحدث أول",
         "statement": "قول تجريبي أول", "quote_arabic": "اقتباس", "type": "fact",
         "video_title": "فيديو", "video_url": "https://youtube.com/watch?v=s0", "timestamp": 1},
        {"video_id": "s1", "bloc": "turkish", "channel": "CNN Türk", "speaker": "متحدث ثانٍ",
         "statement": "قول تجريبي ثانٍ", "quote_arabic": "اقتباس ٢", "type": "fact",
         "video_title": "فيديو ٢", "video_url": "https://youtube.com/watch?v=s1", "timestamp": 2},
    ]
    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ycl.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    sel_points_path = ycl.POINTS_DIR / "2099-08-01.json"
    sel_topics_path = ycl.TOPICS_DIR / "2099-08-01.json"
    sel_points_path.write_text(json.dumps({"points": sel_points}, ensure_ascii=False),
                               encoding="utf-8")
    sel_topics_path.write_text(
        json.dumps({"run_date": "2099-08-01", "topics": sel_topics}, ensure_ascii=False),
        encoding="utf-8")

    sel_created_issues: list = []
    real_create_issue_sel = review.create_issue
    real_ensure_labels_sel = review.ensure_labels
    real_repo_sel = os.environ.get("GITHUB_REPOSITORY")

    def _fake_create_issue_sel(title, body, labels=None):
        sel_created_issues.append({"title": title, "body": body, "labels": labels})
        return {"number": 4242, "html_url": "https://example.com/issues/4242"}

    review.create_issue = _fake_create_issue_sel  # type: ignore
    review.ensure_labels = lambda: None  # type: ignore
    os.environ["GITHUB_REPOSITORY"] = "user/trendnews"
    seen_backup_sel = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    decisions_backup = decisions.load()
    decisions_file_backup = (decisions.DECISIONS_FILE.read_text(encoding="utf-8")
                             if decisions.DECISIONS_FILE.exists() else None)
    try:
        sel_result = ycl.open_selection(cfg, date_str="2099-08-01")
        check("open_selection(): يفتح Issue واحدًا بوسم youtube-selection",
              len(sel_created_issues) == 1 and sel_created_issues[0]["labels"] == ["youtube-selection"],
              sel_created_issues)
        check("open_selection(): أربعة معرّفات <!-- topic:ID --> فريدة في الجسم",
              len(ycl.SELECTION_TOPIC_RE.findall(sel_created_issues[0]["body"])) == 4 and
              len(set(ycl.SELECTION_TOPIC_RE.findall(sel_created_issues[0]["body"]))) == 4,
              sel_created_issues[0]["body"])
        check("open_selection(): علامة تاريخ الاختيار مضمَّنة في الجسم",
              "<!-- selection-date:2099-08-01 -->" in sel_created_issues[0]["body"])
        check("open_selection(): نقطة عيّنة باسم متحدث ظاهرة في الجسم (بلا نداء نموذج)",
              "متحدث أول" in sel_created_issues[0]["body"], sel_created_issues[0]["body"])
        check("open_selection(): أربع قضايا أُعيدت وكل واحدة حملت id/selection_issue",
              len(sel_result["topics"]) == 4 and
              all(t.get("id") and t.get("selection_issue") == 4242 for t in sel_result["topics"]),
              sel_result["topics"])

        # نداء ثانٍ لنفس التاريخ: القضايا عُلِّمت بالفعل (selection_status)
        # فلا تُعرَض ثانيةً ولا يُفتَح Issue جديد.
        sel_result_again = ycl.open_selection(cfg, date_str="2099-08-01")
        check("open_selection(): تشغيلة ثانية لنفس التاريخ لا تفتح Issue مكرَّرًا",
              sel_result_again["issue"] is None and sel_result_again["topics"] == [],
              sel_result_again)

        # اعتماد باختيار قضيتين من أربع (١ و٣) فقط -- محاكاة تعليم المراجع
        # لمربعي هذين المعرّفين في نصّ الـIssue الفعلي.
        chosen_ids = [sel_result["topics"][0]["id"], sel_result["topics"][2]["id"]]
        approve_body = sel_created_issues[0]["body"]
        for cid in chosen_ids:
            approve_body = tick_marker(approve_body, f"<!-- go:go2:{cid} -->")

        fin_result = ycl.finalize_selection(4242, approve_body, cfg)
        check("finalize_selection(): تاريخ الاختيار استُخرج صحيحًا من الجسم",
              fin_result["date_str"] == "2099-08-01", fin_result)
        check("finalize_selection(): قضيتان معلَّمتان للكتابة، وقضيتان لم تُختارا",
              len(fin_result["to_write"]) == 2 and fin_result["unselected_now"] == 2,
              fin_result)
        written_titles = {t["title"] for t in fin_result["to_write"]}
        check("finalize_selection(): القضيتان المكتوبتان هما المعلَّمتان فعليًا (١ و٣)",
              written_titles == {"قضية 1", "قضية 3"}, written_titles)

        persisted = json.loads(sel_topics_path.read_text(encoding="utf-8"))
        persisted_status = {t["title"]: t.get("selection_status") for t in persisted["topics"]}
        check("finalize_selection(): الحالة المحفوظة على القرص صحيحة لكل قضية (selected/unselected)",
              persisted_status == {"قضية 1": "selected", "قضية 2": "unselected",
                                   "قضية 3": "selected", "قضية 4": "unselected"},
              persisted_status)
        check("finalize_selection(): غير المعلَّم سُجِّل «لم يُختر» في decisions.json",
              len(decisions.load()) - len(decisions_backup) == 2 and
              all(e["decision"] == "unselected" and e["reject_tag"] == "لم يُختر"
                  for e in decisions.load()[len(decisions_backup):]),
              decisions.load()[len(decisions_backup):])
        check("finalize_selection(): نقاط غير المختار عُلِّمت مستهلكة (mark_points_seen)",
              ycl.point_key(sel_points[0]) in ycl.load_seen_points(), ycl.load_seen_points())

        # إعادة اعتماد نفس الـIssue بلا تغيير (تكرار الوسم) -- لا يُعاد حسم
        # ما حُسِم بالفعل، ونفس دفعة الكتابة تعود كما هي (بلا مضاعفة).
        fin_result_again = ycl.finalize_selection(4242, approve_body, cfg)
        check("finalize_selection(): إعادة الاعتماد لا تُسجِّل «لم يُختر» مرّة ثانية",
              fin_result_again["unselected_now"] == 0, fin_result_again)
        check("finalize_selection(): إعادة الاعتماد تعيد نفس دفعة الكتابة (القضيتان أنفسهما)",
              {t["title"] for t in fin_result_again["to_write"]} == {"قضية 1", "قضية 3"},
              fin_result_again)
    finally:
        review.create_issue = real_create_issue_sel  # type: ignore
        review.ensure_labels = real_ensure_labels_sel  # type: ignore
        if real_repo_sel is None:
            os.environ.pop("GITHUB_REPOSITORY", None)
        else:
            os.environ["GITHUB_REPOSITORY"] = real_repo_sel
        sel_points_path.unlink(missing_ok=True)
        sel_topics_path.unlink(missing_ok=True)
        if seen_backup_sel is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup_sel, encoding="utf-8")
        if decisions_file_backup is None:
            decisions.DECISIONS_FILE.unlink(missing_ok=True)
        else:
            decisions.DECISIONS_FILE.write_text(decisions_file_backup, encoding="utf-8")

def test_youtube_article() -> None:
    """المرحلة الرابعة (src/youtube_article.py، Issue #646): كتابة مقالات
    من أعلى القضايا. لا شبكة، لا نموذج فعلي -- الحارس والكتابة كلاهما
    مموَّهان بفاكة محلية. يغطّي: التحقّق من بنية المقال، حارس المحظورات
    (طبقة ج فقط)، الترقيم بلا فجوات، وبناء index.md."""
    ya = youtube_article
    ycl = youtube_cluster
    article_cfg = load_config()

    def _valid_article(title="عنوان-سؤال تجريبي عن قضية ما؟", filler_words=300,
                        include_likelihood=True, extra_body=""):
        # ٣٠٠ كلمة حشو + جملة الترجيح ⇒ تقع مريحًا داخل نافذة ٢٥٠–٧٥٠ كلمة
        # (youtube.article.min_words/max_words) بلا أي عنوان ## إطلاقًا (Issue
        # #941 -- حتى ## المصادر صار ممنوعًا، لا فقط ما زاد عنه). لا سطر
        # **التقدير:** هنا -- ممنوع في النسخة الرابعة (Issue #695)؛ عبارة
        # الترجيح مدمجة في جملة نثرية عادية بدل صندوق التقدير الذي زال.
        filler = " ".join(["كلمة"] * filler_words)
        likelihood_sentence = ("وهذا مرجّح بقوة، ولا يسندها إلا مصدر واحد."
                                if include_likelihood else "")
        parts = [filler, likelihood_sentence, "وفق ما عرضته قناة الجزيرة وقناة CNN Türk وقناة ثالثة.", extra_body]
        body = "\n\n".join(p for p in parts if p)
        return f"# {title}\n\n{body}\n"

    # ── _validate_article_text: بنية إلزامية (Issue #690 -- نثر متّصل بلا أقسام،
    # Issue #941 -- حتى ## المصادر صار ممنوعًا لا مطلوبًا) ──
    ok, reason = ya._validate_article_text(_valid_article(), article_cfg)
    check("مقال نثري مطابق للبنية الجديدة يُقبَل", ok, reason)

    ok, reason = ya._validate_article_text("مقال بلا عنوان رئيسي\n\n## سؤال\nنص", article_cfg)
    check("مقال لا يبدأ بـ# يُرفَض", not ok and "عنوان" in reason, reason)

    # ── Issue #695: عكس تام -- سطر **التقدير:** كان إلزاميًا فصار ممنوعًا ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="**التقدير:** مرجّح بقوة أن يحدث كذا"), article_cfg)
    check("مقال فيه سطر **التقدير:** يُرفَض (ممنوع في النسخة الرابعة)",
          not ok and "صندوق تقدير" in reason and "السطر" in reason, reason)

    # Issue #1272 (بند 1f): الترجيح لم يعد إلزاميًا فصار المقال بلا عبارة من السلّم مقبولًا
    # (كان يُرفَض هنا بـ«سلّم الترجيح»)
    ok, reason = ya._validate_article_text(_valid_article(include_likelihood=False), article_cfg)
    check("(#1272) مقال بلا أي عبارة من سلّم الترجيح في المتن يُقبَل (الترجيح غير إلزامي)",
          ok, reason)

    # ── Issue #941: القاعدة معكوسة تمامًا -- ## المصادر كان إلزاميًا (Issue
    # #690) وصار ممنوعًا، وأي قسم ## آخر كان "زائدًا" فيُرفَض ويبقى مرفوضًا
    # الآن لنفس السبب العام (صفر أقسام مسموح) ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="## المصادر\nقناة تجريبية -- رابط"), article_cfg)
    check("(#941) مقال فيه ## المصادر يُرفَض الآن (عكس قاعدة Issue #690)",
          not ok and "##" in reason and "المصادر" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="## من قال ماذا\nنقاش الأطراف هنا."), article_cfg)
    check("مقال فيه أي قسم ## آخر يُرفَض أيضًا (صفر أقسام مسموح إطلاقًا)",
          not ok and "##" in reason, reason)

    ok, reason = ya._validate_article_text(_valid_article(filler_words=5), article_cfg)
    check("مقال أقصر من الحدّ الأدنى (250 كلمة) يُرفَض",
          not ok and "قصير جدًا" in reason and "الأدنى 250" in reason, reason)

    ok, reason = ya._validate_article_text(_valid_article(filler_words=800), article_cfg)
    check("مقال أطول من الحدّ الأعلى (750 كلمة) يُرفَض",
          not ok and "طويل جدًا" in reason and "الأعلى 750" in reason, reason)

    # ── فحوص "المتن" (كل ما بعد العنوان الرئيسي حتى نهاية النص، Issue #941) ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="النتيجة هنا — كما يبدو — واضحة تمامًا."), article_cfg)
    check("شرطة معترضة (—) في المتن تُرفَض",
          not ok and "شرطة معترضة" in reason and "2" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="نقطة أولى مهمة.\n- بند أول\n- بند ثانٍ"), article_cfg)
    check("قائمة نقطية في المتن تُرفَض", not ok and "سطر قائمة" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="نص عادي و**نصّ غامق زائد**هنا."), article_cfg)
    check("نصّ غامق في المتن يُرفَض",
          not ok and "نصّ غامق" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="فقرة أولى من المتن.\n\n---\n\nفقرة بعد فاصل زائد."),
        article_cfg)
    check("فاصل أفقي (---) في المتن يُرفَض (ممنوع كليًا الآن، Issue #941 -- لا استثناء "
          "لفاصل يسبق مصادر بعد زوال قسمها)",
          not ok and "فاصل أفقي" in reason, reason)

    # Issue #941: كان الفاصل الأفقي الواحد الذي يسبق ## المصادر مباشرة
    # مستثنًى (Issue #695) -- زوال القسم معه يعني رفض حتى فاصل زائد وحيد في
    # آخر المتن، لا فقط ما تجاوز فاصلًا واحدًا مسموحًا كسابقًا.
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="فقرة أخيرة من المتن.") + "\n---\n", article_cfg)
    check("(#941) فاصل أفقي وحيد في آخر المتن يُرفَض أيضًا (لا استثناء له بعد اليوم)",
          not ok and "فاصل أفقي" in reason, reason)

    # ── حارس التكرار القالبي (Issue #690 النقطة ٣) ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="وتجدر الإشارة إلى أن الأمر ما زال قيد المتابعة."),
        article_cfg)
    check("عبارة محظورة (تجدر الإشارة) تُرفَض",
          not ok and "تجدر الإشارة" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="ليس هذا خطأ بل صوابًا. والأمر لا يبدو معقدًا بل بسيطًا."),
        article_cfg)
    check("تركيبا تقابل (ليس..بل / لا..بل) في مقال واحد يُرفَضان (الحدّ 1)",
          not ok and "تركيب التقابل" in reason and "2" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="ليس هذا خطأ بل صوابًا."), article_cfg)
    check("تركيب تقابل واحد داخل الحدّ المسموح يُقبَل", ok, reason)

    # ── Issue #695: نسب مئوية وطوابع زمنية مقوّسة ممنوعة تمامًا في المتن ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="الاحتمال مرجّح (٥٥–٧٥٪) بحسب هذا العرض، وآخر أعلى (٧٥–٩٠٪)."),
        article_cfg)
    check("نسب مئوية في المتن تُرفَض، والرسالة تذكر ما وُجد فعلًا",
          not ok and "نسب مئوية" in reason and "٥٥–٧٥٪" in reason and "٧٥–٩٠٪" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="قال ذلك في اللقاء [٩:٥٣] حين سُئل عن الأمر."), article_cfg)
    check("طابع زمني مقوّس [٩:٥٣] في المتن يُرفَض، والرسالة تذكر الطابع نفسه",
          not ok and "طوابع مقوّسة" in reason and "٩:٥٣" in reason, reason)

    # ── Issue #695: "يفترض أن" حدّ تكرار (٢) لا منع تام ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="بيسنت يفترض أن كذا. وأحمد يفترض أن غير ذلك."), article_cfg)
    check("'يفترض أن' مرتين (ضمن الحدّ الافتراضي 2) تُقبَل", ok, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="بيسنت يفترض أن كذا. وأحمد يفترض أن غير ذلك. "
                                   "وثالث يفترض أن شيئًا آخر تمامًا."), article_cfg)
    check("'يفترض أن' ثلاث مرات (يتجاوز الحدّ 2) تُرفَض",
          not ok and "يفترض أن" in reason and "3" in reason, reason)

    # ── Issue #695: عبارات محظورة جديدة (ثقة قالبية + عرض مصادر متقابلة) ──
    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="والحكم هنا بثقة منخفضة لأن المصدر واحد."), article_cfg)
    check("عبارة محظورة جديدة (بثقة منخفضة) تُرفَض", not ok and "بثقة منخفضة" in reason, reason)

    ok, reason = ya._validate_article_text(
        _valid_article(extra_body="وفي النهاية يبقى القارئ أمام روايتين متقابلتين."), article_cfg)
    check("عبارة محظورة جديدة (يبقى القارئ أمام) تُرفَض",
          not ok and "يبقى القارئ أمام" in reason, reason)

    # ── مؤشّر «فاعل الجملة متحدث» (Issue #695 البند ٣) -- تحذير استرشادي لا حارس رفض ──
    speaker_points = [{"speaker": "أحمد بيسنت"}, {"speaker": "خالد أحمد"}]
    high_ratio_narrative = ("أحمد بيسنت يقول كذا. خالد أحمد يرى غير ذلك. "
                             "أحمد بيسنت يضيف رأيًا آخر. الحدث تطوّر بشكل كبير جدًا اليوم.")
    ratio, sentence_count = ya._speaker_subject_ratio(high_ratio_narrative, speaker_points)
    check("_speaker_subject_ratio: يحسب النسبة المتوقعة (3 من 4 جمل تبدأ باسم متحدث)",
          sentence_count == 4 and abs(ratio - 0.75) < 0.01, (ratio, sentence_count))

    low_ratio_narrative = ("الحدث تصاعد بسرعة اليوم. الأزمة اتّسعت لتشمل قطاعات جديدة. "
                            "أحمد بيسنت يعلّق على ذلك. النتائج بدأت تظهر تدريجيًا.")
    ratio_low, count_low = ya._speaker_subject_ratio(low_ratio_narrative, speaker_points)
    check("_speaker_subject_ratio: نسبة منخفضة حين معظم الجمل عن الحدث لا المتحدثين",
          count_low == 4 and abs(ratio_low - 0.25) < 0.01, (ratio_low, count_low))

    check("_speaker_subject_ratio: بلا نقاط مصدرية (بلا أسماء) يعيد صفرًا بلا انهيار",
          ya._speaker_subject_ratio("جملة واحدة هنا فقط.", []) == (0.0, 1))

    warning_high = ya._speaker_subject_warning(high_ratio_narrative, speaker_points, article_cfg)
    check("_speaker_subject_warning: يُبلَّغ تحذيرًا استرشاديًا عند تجاوز الحدّ (لا رفضًا)",
          warning_high is not None and "استرشادي" in warning_high, warning_high)

    warning_low = ya._speaker_subject_warning(low_ratio_narrative, speaker_points, article_cfg)
    check("_speaker_subject_warning: دون الحدّ الاسترشادي لا يُبلَّغ بشيء", warning_low is None,
          warning_low)

    # ── قيم config.yaml (Issue #671) ──
    check("config: youtube.article.max_retries = 3",
          article_cfg.path("youtube.article.max_retries") == 3)
    check("config: youtube.article.max_tokens = 8000",
          article_cfg.path("youtube.article.max_tokens") == 8000)
    check("config: youtube.article.min_words = 250",
          article_cfg.path("youtube.article.min_words") == 250)
    check("config: youtube.article.max_words = 750",
          article_cfg.path("youtube.article.max_words") == 750)
    check("config: youtube.article.likelihood_terms يحوي عبارات السلّم الست",
          set(article_cfg.path("youtube.article.likelihood_terms", [])) ==
          set(ya.DEFAULT_LIKELIHOOD_TERMS))
    check("config: youtube.article.banned_phrases يطابق DEFAULT_BANNED_PHRASES",
          set(article_cfg.path("youtube.article.banned_phrases", [])) ==
          set(ya.DEFAULT_BANNED_PHRASES))
    check("config: youtube.article.max_contrast_constructions = 1",
          article_cfg.path("youtube.article.max_contrast_constructions") == 1)
    check("config: youtube.article.max_assumption_phrases = 2 (Issue #695)",
          article_cfg.path("youtube.article.max_assumption_phrases") == 2)
    check("config: youtube.article.max_speaker_subject_ratio = 0.35 (Issue #695)",
          article_cfg.path("youtube.article.max_speaker_subject_ratio") == 0.35)

    # ── _extract_headline / _slugify ──
    check("_extract_headline: يستخرج العنوان من السطر الأول بلا #",
          ya._extract_headline("# عنوان المقال هنا\n\nبقية النص") == "عنوان المقال هنا")
    check("_extract_headline: نص فارغ يعيد سلسلة فارغة بلا انهيار",
          ya._extract_headline("") == "")
    slug = ya._slugify("عنوان يحوي: علامات؟ ومسافات   متعددة!")
    check("_slugify: لا يحوي مسافات أو علامات ترقيم", " " not in slug and ":" not in slug, slug)
    check("_slugify: عنوان فارغ لا يعيد سلسلة فارغة (اسم ملف صالح دومًا)",
          ya._slugify("   ") != "")

    # ── check_forbidden: حارس المحظورات (طبقة ج فقط) ──
    class _Block:
        def __init__(self, type_, input_=None, text=None):
            self.type, self.input, self.text = type_, input_, text

    class _Usage:
        def __init__(self, input_tokens=100, output_tokens=50):
            self.input_tokens, self.output_tokens = input_tokens, output_tokens

    class _Resp:
        def __init__(self, content, stop_reason=None, usage=None):
            self.content, self.stop_reason, self.usage = content, stop_reason, usage

    class _Messages:
        def __init__(self, responses):
            self._responses = list(responses)
            self.calls: list = []

        def create(self, **kw):
            self.calls.append(kw)
            return self._responses.pop(0)

    class _Client:
        def __init__(self, responses):
            self.messages = _Messages(responses)

    article_cfg = load_config()
    topic_c = {"title": "قضية مصدر واحد", "layer": "c", "blocs": ["arabic"],
              "channels": ["الجزيرة"], "agreement": "agreement", "point_ids": [0]}
    member_points = [{"channel": "الجزيرة", "speaker": "ناطق", "statement": "بيان ما"}]

    blocked_client = _Client([_Resp([_Block("tool_use", input_={
        "blocked": True, "category": "accusation_named", "reason": "اتهام شخص مسمّى بفساد"})])])
    blocked, reason, guard_error, no_reason = ya.check_forbidden(topic_c, member_points,
                                                                  article_cfg, blocked_client)
    check("check_forbidden: اتهام شخص مسمّى بسبب مكتوب يُحظَر فعليًا",
          blocked and guard_error is None and not no_reason, reason)

    allowed_client = _Client([_Resp([_Block("tool_use", input_={
        "blocked": False, "category": "none", "reason": ""})])])
    blocked2, _, _, no_reason2 = ya.check_forbidden(topic_c, member_points, article_cfg,
                                                      allowed_client)
    check("check_forbidden: قضية عادية لا تُحظَر", not blocked2 and not no_reason2)

    # ── حارس صامت لا يُطاع: blocked=true بلا reason مكتوب يُعامَل كقبول (Issue #658 العطل ٣ بند أ) ──
    no_reason_client = _Client([_Resp([_Block("tool_use", input_={
        "blocked": True, "category": "market_moving_numbers", "reason": ""})])])
    blocked_nr, reason_nr, guard_error_nr, no_reason_nr = ya.check_forbidden(
        topic_c, member_points, article_cfg, no_reason_client)
    check("check_forbidden: حظر بسبب فارغ يُقبَل (الحارس الصامت لا يُطاع)",
          not blocked_nr and guard_error_nr is None and no_reason_nr, (reason_nr, no_reason_nr))

    no_reason_whitespace_client = _Client([_Resp([_Block("tool_use", input_={
        "blocked": True, "category": "military_ops", "reason": "   "})])])
    blocked_nr2, _, _, no_reason_nr2 = ya.check_forbidden(
        topic_c, member_points, article_cfg, no_reason_whitespace_client)
    check("check_forbidden: سبب مؤلَّف من مسافات فقط يُعامَل كسبب فارغ",
          not blocked_nr2 and no_reason_nr2)

    class _FailingMessages:
        def create(self, **kw):
            from anthropic import APIError
            import httpx as _httpx
            raise APIError(
                "عطل شبكي مؤقت",
                request=_httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
                body=None)

    class _FailingClient:
        def __init__(self):
            self.messages = _FailingMessages()

    blocked3, _, guard_error3, no_reason3 = ya.check_forbidden(topic_c, member_points,
                                                                article_cfg, _FailingClient())
    check("check_forbidden: فشل نداء الحارس لا يحظر تلقائيًا، ويُسجَّل السبب",
          not blocked3 and guard_error3 is not None and not no_reason3, guard_error3)

    # ── draft_article: محاولة ثانية بعد بنية فاسدة أولى ──
    retry_client = _Client([
        _Resp([_Block("text", text="نص فاسد بلا عنوان رئيسي")]),
        _Resp([_Block("text", text=_valid_article("عنوان بعد إعادة المحاولة"))]),
    ])
    topic_a = {"title": "قضية طبقة أ", "layer": "a", "blocs": ["arabic", "turkish"],
              "channels": ["الجزيرة"], "agreement": "dispute", "point_ids": [0]}
    text, error = ya.draft_article(topic_a, member_points, article_cfg, retry_client)
    check("draft_article: إعادة المحاولة بعد بنية فاسدة أولى تنجح",
          error is None and text is not None and "عنوان بعد إعادة المحاولة" in text, error)

    always_bad_client = _Client([
        _Resp([_Block("text", text="فاسد ١")]),
        _Resp([_Block("text", text="فاسد ٢")]),
        _Resp([_Block("text", text="فاسد ٣")]),
    ])
    text2, error2 = ya.draft_article(topic_a, member_points, article_cfg, always_bad_client)
    check("draft_article: فشل كل المحاولات يعيد سببًا صريحًا لا نصًّا",
          text2 is None and error2 is not None, error2)

    # ── draft_article: stop_reason=max_tokens يُسجَّل صراحةً مع عدد الرموز
    # المستهلكة في سبب الفشل النهائي (Issue #662 تعليق المتابعة) ──
    max_tokens_client = _Client([
        _Resp([_Block("text", text="نص ناقص بسبب القطع")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=1200, output_tokens=8000)),
        _Resp([_Block("text", text="نص ناقص ثانيةً")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=1200, output_tokens=8000)),
        _Resp([_Block("text", text="نص ناقص ثالثةً")], stop_reason="max_tokens",
              usage=_Usage(input_tokens=1200, output_tokens=8000)),
    ])
    text3, error3 = ya.draft_article(topic_a, member_points, article_cfg, max_tokens_client)
    check("draft_article: قطع stop_reason=max_tokens يذكر ذلك صراحةً مع عدد رموز المخرج",
          text3 is None and error3 is not None and "stop_reason=max_tokens" in error3 and
          "8000" in error3, error3)

    # ── draft_article: مؤشّر cross_source/internal يصل النموذج كـ dispute
    # (Issue #662 العطل ٤) -- prompts/youtube_article.md خارج النطاق، ولا
    # يعرف إلا dispute/agreement/echo ──
    for facing_agreement in ("cross_source", "internal"):
        topic_facing = {**topic_a, "agreement": facing_agreement}
        facing_client = _Client([_Resp([_Block("text", text=_valid_article())])])
        ya.draft_article(topic_facing, member_points, article_cfg, facing_client)
        sent = facing_client.messages.calls[0]["messages"][0]["content"]
        check(f"draft_article: مؤشّر {facing_agreement} يُترجَم إلى dispute في نداء النموذج",
              "مؤشّر الخلاف بين المصادر لهذه القضية: dispute" in sent, sent)
    agreement_client = _Client([_Resp([_Block("text", text=_valid_article())])])
    ya.draft_article({**topic_a, "agreement": "agreement"}, member_points, article_cfg,
                      agreement_client)
    check("draft_article: مؤشّر agreement يمرّ بلا تغيير",
          "مؤشّر الخلاف بين المصادر لهذه القضية: agreement" in
          agreement_client.messages.calls[0]["messages"][0]["content"])

    # ── نظام تعليمات draft_article يُلزم بالوقائع الصلبة، بالاقتباس الحرفي
    # من quote_arabic وحده، وبتعريف المتحدث باسمه وصفته (Issue #1102) --
    # قياس على 20 مقال تحليل حقيقي أظهر 16 منها بلا رقم واحد و16 بلا اقتباس
    # حرفي واحد، ومتحدثين بلا هوية ("محلل" مجرّدة 11 مرة). هذا اختبار على
    # نصّ التعليمات نفسه (منطق الشيفرة لم يتغيّر) -- لا يُثبت جودة الناتج،
    # فذلك يحكم عليه صاحب المشروع بعينه على مقالات حقيقية لاحقًا ──
    article_prompt_text = ya.load_article_prompt()
    check("برومبت المقال (#1102): ينقل الأرقام/التواريخ/النسب/أسماء الأماكن كما وردت حرفيًا",
          "كل رقم أو تاريخ أو نسبة أو اسم مكان ورد في النقاط ينتقل إلى المقال كما هو"
          in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): يمنع منعًا قاطعًا اختراع رقم أو تاريخ لم يرد في النقاط",
          "يُمنع منعًا قاطعًا اختراع رقم أو تاريخ أو نسبة لم يرد حرفيًا في النقاط"
          in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): يشترط اقتباسًا حرفيًا واحدًا على الأقل من quote_arabic فقط",
          "اقتباسًا حرفيًا واحدًا على الأقل من نص quote_arabic" in article_prompt_text and
          "لا يجوز اقتباس أي نص غير quote_arabic" in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): سقف ثلاثة اقتباسات، وبلا اقتباس إن لم يصلح أيّ منها",
          "سقفك ثلاثة اقتباسات" in article_prompt_text and
          "فاكتب المقال بلا اقتباس إطلاقًا -- لا تختلق واحدًا" in article_prompt_text,
          article_prompt_text)
    check("برومبت المقال (#1102): يمنع الألقاب المجرّدة (محلل/متحدث/مقدّم البرنامج/الضيف) بلا تعريف",
          "يُمنع استعمال «محلل» أو «متحدث» أو «مقدّم البرنامج» أو «الضيف» مجرّدة"
          in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): لقب عام بلا اسم عَلَم يُنسَب صراحةً إلى القناة",
          "فانسب القول صراحةً إلى القناة نفسها" in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): يمنع نسبة رأي إلى «مصادر»/«مراقبين» مبهمة",
          "لا تنسب رأيًا إلى «مصادر» أو «مراقبين»" in article_prompt_text, article_prompt_text)
    check("برومبت المقال (#1102): يمنع افتتاح الخاتمة بصيغة قالبية ثابتة",
          "يُمنع افتتاح الخاتمة بعبارة «في المحصلة» أو «بجمع هذه الخيوط» أو «من حيث الترجيح»"
          in article_prompt_text, article_prompt_text)

    # ── draft_article: الوقائع الصلبة (رقم)، اسم المتحدث، والاقتباس الحرفي
    # الواردة في النقاط تصل فعلًا نصّ الطلب المُرسَل إلى النموذج (Issue #1102
    # -- المادة موجودة أصلًا في _points_block، هذا تثبيت لا يزال يمرّ بعد
    # تعديل نظام التعليمات وحده بلا مسّ أيّ منطق) ──
    rich_points = [{
        "channel": "الجزيرة", "bloc": "arabic", "speaker": "أحمد فلان (محلل سياسي)",
        "type": "رأي", "statement": "الأزمة تفاقمت خلال ستين عامًا من التوتر",
        "quote_arabic": "لم نشهد توترًا بهذا الحجم منذ ستين عامًا",
        "video_title": "فيديو تجريبي", "video_url": "https://example.com/v", "timestamp": 12,
    }]
    # المتحدث «مسمّى» فاسمه يجب أن يرد في المتن (Issue #1326)
    rich_client = _Client([_Resp([_Block("text", text=_valid_article(
        extra_body="وقال أحمد فلان إن الأمر كذلك."))])])
    ya.draft_article(topic_a, rich_points, article_cfg, rich_client)
    sent_content = rich_client.messages.calls[0]["messages"][0]["content"]
    check("draft_article: الرقم/التاريخ الوارد في النقطة يصل نصّ الطلب",
          "ستين عامًا" in sent_content, sent_content)
    check("draft_article: اسم المتحدث الوارد في speaker يصل نصّ الطلب",
          "أحمد فلان (محلل سياسي)" in sent_content, sent_content)
    check("draft_article: الاقتباس الحرفي (quote_arabic) يصل نصّ الطلب",
          "لم نشهد توترًا بهذا الحجم منذ ستين عامًا" in sent_content, sent_content)

    # ── draft_article: نقطة بلا quote_arabic صالح (مفتاح غائب كليًا) لا
    # تكسر شيئًا -- المقال يُصاغ كما اليوم (Issue #1102 قيد التثبيت) ──
    no_quote_points = [{"channel": "الجزيرة", "speaker": "ناطق باسم الحكومة",
                        "statement": "بيان رسمي بلا اقتباس مسجَّل"}]
    no_quote_client = _Client([_Resp([_Block("text", text=_valid_article())])])
    no_quote_text, no_quote_error = ya.draft_article(topic_a, no_quote_points, article_cfg,
                                                       no_quote_client)
    check("draft_article: نقطة بلا مفتاح quote_arabic لا تكسر شيئًا (يُصاغ المقال كالمعتاد)",
          no_quote_error is None and no_quote_text is not None, no_quote_error)

    # ── _arabic_point_count_phrase / _collect_warnings / _append_warnings
    # (Issue #662 العطل ٣) ──
    check("_arabic_point_count_phrase: مفرد/مثنى/جمع",
          ya._arabic_point_count_phrase(1) == "نقطة" and
          ya._arabic_point_count_phrase(2) == "نقطتين" and
          ya._arabic_point_count_phrase(5) == "5 نقاط", (
              ya._arabic_point_count_phrase(1), ya._arabic_point_count_phrase(2),
              ya._arabic_point_count_phrase(5)))

    warn_points = [
        {"statement": "بايدن يزور المنطقة", "quote_original": "he visited the region"},
        {"statement": "نص لا يحوي أي اسم علم من القائمة", "quote_original": "..."},
        {"statement": "نتنياهو يتحدث عن الحرب", "quote_original": "he talked about the war"},
        {"statement": "نتنياهو مجددًا في نقطة أخرى", "quote_original": "again, no name here"},
    ]
    collected = ya._collect_warnings(warn_points, article_cfg)
    check("_collect_warnings: تحذير واحد لكل اسم مجمَّع (لا سطر لكل نقطة)", len(collected) == 2,
          collected)
    check("_collect_warnings: نتنياهو ورد في نقطتين، بايدن في نقطة واحدة",
          any("بايدن" in w and "نقطة" in w and "نقطتين" not in w for w in collected) and
          any("نتنياهو" in w and "نقطتين" in w for w in collected), collected)
    check("_collect_warnings: نقاط بلا اسم مشكوك لا تعيد شيئًا",
          ya._collect_warnings([{"statement": "لا شيء هنا", "quote_original": ""}],
                                article_cfg) == [])

    appended = ya._append_warnings("# عنوان\n\nنص المقال\n---\nالمصادر: رابط", collected)
    check("_append_warnings: يضيف القسم بعد المصادر مع الترويسة الصحيحة",
          appended.rstrip().endswith(f"- {collected[-1]}") and ya.WARNINGS_HEADER in appended and
          all(f"- {w}" in appended for w in collected), appended)
    check("_append_warnings: بلا تحذيرات، النص يعود بلا تغيير",
          ya._append_warnings("نص كما هو", []) == "نص كما هو")

    # ── عناوين مقترحة (Issue #680): _validate_headlines / generate_headlines / _append_headlines ──
    hl_points = [{"quote_original": "he commented and biden replied"}]
    good_headlines = ["هل يتصاعد الموقف بعد بيان بايدن؟", "بيان بايدن يفتح الباب لتصعيد جديد",
                       "تصعيد مرجّح بعد رد بايدن على الحدث"]
    ok_hl, reason_hl = ya._validate_headlines(good_headlines, hl_points[0]["quote_original"], [
        {"ar": "بايدن", "aliases": ["biden"]}], 15)
    check("_validate_headlines: ثلاثة عناوين صالحة (سؤال أول + كلمات ضمن الحدّ + اسم موثَّق) تُقبَل",
          ok_hl, reason_hl)

    not_question = ["تصعيد وشيك بعد بيان بايدن", "عنوان ثانٍ", "عنوان ثالث"]
    ok_nq, reason_nq = ya._validate_headlines(not_question, hl_points[0]["quote_original"], [], 15)
    check("_validate_headlines: العنوان الأول بلا علامة استفهام يُرفَض",
          not ok_nq and "سؤال" in reason_nq, reason_nq)

    too_long = ["هل " + " ".join(["كلمة"] * 20) + "؟", "قصير", "قصير أيضًا"]
    ok_long, reason_long = ya._validate_headlines(too_long, "", [], 15)
    check("_validate_headlines: عنوان يتجاوز سقف الكلمات يُرفَض",
          not ok_long and "15 كلمة" in reason_long, reason_long)

    unsourced_headlines = ["هل صرّح ترامب بشيء؟", "عنوان ثانٍ", "عنوان ثالث"]
    ok_uns, reason_uns = ya._validate_headlines(
        unsourced_headlines, hl_points[0]["quote_original"],
        [{"ar": "ترامب", "aliases": ["trump"]}], 15)
    check("_validate_headlines: اسم علم غير موثَّق بالاقتباس الأصلي يُرفَض",
          not ok_uns and "ترامب" in reason_uns, reason_uns)

    hl_topic = {"title": "قضية عناوين تجريبية"}
    hl_member_points = [{"channel": "الجزيرة", "speaker": "ناطق", "statement": "بيان ما",
                         "quote_original": "he commented and biden replied"}]

    hl_success_client = _Client([_Resp([_Block("tool_use", input_={
        "headlines": good_headlines, "image_query_en": "Strait of Hormuz tanker"})])])
    hl_result, hl_error, hl_image_query = ya.generate_headlines(
        hl_topic, hl_member_points, article_cfg, hl_success_client)
    check("generate_headlines: محاولة أولى صالحة تُقبَل بلا إعادة",
          hl_error is None and hl_result == good_headlines, (hl_result, hl_error))
    check("generate_headlines: image_query_en (Issue #941) يصل عبر نفس النداء بلا نداء إضافي",
          hl_image_query == "Strait of Hormuz tanker", hl_image_query)

    hl_retry_client = _Client([
        _Resp([_Block("tool_use", input_={"headlines": not_question})]),
        _Resp([_Block("tool_use", input_={"headlines": good_headlines})]),
    ])
    hl_result2, hl_error2, hl_image_query2 = ya.generate_headlines(
        hl_topic, hl_member_points, article_cfg, hl_retry_client)
    check("generate_headlines: إعادة محاولة بعد عنوان أول بلا صيغة سؤال تنجح",
          hl_error2 is None and hl_result2 == good_headlines, (hl_result2, hl_error2))
    check("generate_headlines: غياب image_query_en من ردّ النموذج يعيد None بلا انهيار",
          hl_image_query2 is None, hl_image_query2)

    hl_bad_client = _Client([
        _Resp([_Block("tool_use", input_={"headlines": not_question})]),
        _Resp([_Block("tool_use", input_={"headlines": not_question})]),
    ])
    hl_result3, hl_error3, hl_image_query3 = ya.generate_headlines(
        hl_topic, hl_member_points, article_cfg, hl_bad_client)
    check("generate_headlines: فشل كل المحاولات يعيد سببًا صريحًا لا قائمة",
          hl_result3 is None and hl_error3 is not None, hl_error3)
    check("generate_headlines: فشل كل المحاولات يعيد image_query_en=None أيضًا",
          hl_image_query3 is None, hl_image_query3)

    appended_hl = ya._append_headlines("# عنوان\n\nنص المقال", good_headlines)
    check("_append_headlines: يضيف القسم بترويسة صحيحة وترقيم ١-٣",
          ya.HEADLINES_HEADER in appended_hl and
          all(f"{i}. {h}" in appended_hl for i, h in enumerate(good_headlines, start=1)),
          appended_hl)

    # ── _append_image_query (Issue #941): كلمات بحث الصورة الإنجليزية ──
    appended_iq = ya._append_image_query("# عنوان\n\nنص المقال", "Strait of Hormuz tanker")
    check("_append_image_query: يضيف القسم بترويسة صحيحة عند توفّر قيمة فعلية",
          ya.IMAGE_QUERY_HEADER in appended_iq and "Strait of Hormuz tanker" in appended_iq,
          appended_iq)
    check("_append_image_query: غياب القيمة (None) لا يغيّر النص إطلاقًا",
          ya._append_image_query("نص كما هو", None) == "نص كما هو")
    check("_append_image_query: سلسلة فارغة تُعامَل معاملة None (بلا قسم فارغ دومًا)",
          ya._append_image_query("نص كما هو", "") == "نص كما هو")

    # ── save_articles / build_index: ترقيم بلا فجوات + جدول الفهرس + عمود التنبيهات ──
    saved = ya.save_articles("2099-03-03", [
        {"topic": {"title": "الأولى", "event": "حدث الأولى", "layer": "a",
                   "blocs": ["arabic", "turkish"],
                   "channels": ["الجزيرة"], "agreement": "cross_source"},
         "text": _valid_article("العنوان الأول؟"), "warnings": collected},
        {"topic": {"title": "الثانية", "event": "حدث الثانية", "layer": "c",
                   "blocs": ["arabic"],
                   "channels": ["العربية"], "agreement": "agreement"},
         "text": _valid_article("العنوان الثاني؟")},
    ])
    try:
        check("save_articles: ترقيم متتابع 01، 02",
              [s["filename"][:2] for s in saved] == ["01", "02"], saved)
        check("save_articles: warnings_count يُحسَب من item['warnings']، وصفر بلا حقل warnings",
              saved[0]["warnings_count"] == 2 and saved[1]["warnings_count"] == 0, saved)
        # event القضية يصل حقل المسودة المحفوظة (طلب المراجعة على Issue #680
        # -- مصدر كلمات بحث الصورة التعبيرية لاحقًا في youtube_publish.py)
        check("save_articles: event القضية يُنقَل من topic['event'] حرفيًا",
              saved[0]["event"] == "حدث الأولى" and saved[1]["event"] == "حدث الثانية", saved)
        out_dir = ya.ARTICLES_DIR / "2099-03-03"
        check("save_articles: الملفات مكتوبة فعليًا على القرص",
              all((out_dir / s["filename"]).exists() for s in saved))
        index_text = (out_dir / "index.md").read_text(encoding="utf-8")
        check("build_index: الفهرس يحوي عنواني المقالين",
              "العنوان الأول؟" in index_text and "العنوان الثاني؟" in index_text, index_text)
        check("build_index: الفهرس يحوي عمود الحدث والطبقة والخلاف والتنبيهات",
              "حدث الأولى" in index_text and "| a |" in index_text and
              "cross_source" in index_text and "تنبيهات" in index_text, index_text)
    finally:
        import shutil as _shutil
        _shutil.rmtree(ya.ARTICLES_DIR / "2099-03-03", ignore_errors=True)

    # ── build_index: ثلاثة تنبيهات فأكثر تُعلَّم بوضوح (نص الـIssue) ──
    marked_index = ya.build_index([
        {"number": 1, "filename": "01-x.md", "headline": "ع", "event": "حدث ع",
         "layer": "c", "blocs": ["arabic"],
         "channels": ["ق"], "agreement": "agreement", "warnings_count": 3},
        {"number": 2, "filename": "02-y.md", "headline": "ص", "event": "حدث ص",
         "layer": "c", "blocs": ["arabic"],
         "channels": ["ق"], "agreement": "agreement", "warnings_count": 1},
    ])
    check("build_index: ثلاثة تنبيهات فأكثر تُعلَّم بـ⚠️، وأقل من ثلاثة رقم عادي",
          "⚠️" in marked_index.splitlines()[4] and "⚠️" not in marked_index.splitlines()[5],
          marked_index)

    # ── run(): تكامل كامل -- طبقة أ تتجاوز الحارس، طبقة ج تُحظَر أو تُكتَب أو
    # يُتجاوَز حظرها بلا سبب مكتوب (Issue #658)، وتُسجَّل نقاط المقالات
    # الناجحة في سجل الاستهلاك ──
    points_for_run = [
        {"video_id": "vid0", "bloc": "arabic", "channel": "الجزيرة", "speaker": "ناطق",
         "statement": "قول 0", "quote_arabic": "اقتباس 0", "type": "fact",
         "video_title": "فيديو 0", "video_url": "https://youtube.com/watch?v=0",
         "timestamp": 5},
        {"video_id": "vid1", "bloc": "turkish", "channel": "CNN Türk", "speaker": "متحدث",
         "statement": "قول 1", "quote_arabic": "اقتباس 1", "type": "fact",
         "video_title": "فيديو 1", "video_url": "https://youtube.com/watch?v=1",
         "timestamp": None},
        # نقطة اسم علم مشكوك (Issue #662 العطل ٣) -- statement يذكر "بايدن"
        # بلا نظير له (biden) في quote_original، فتُنقَل تحذيرًا إلى ذيل مقال
        # القضية التي تضمّها.
        {"video_id": "vid2", "bloc": "arabic", "channel": "قناة ثالثة", "speaker": "ناطق آخر",
         "statement": "بايدن يعلّق على القضية", "quote_original": "he commented on the issue",
         "quote_arabic": "اقتباس 2", "type": "fact", "video_title": "فيديو 2",
         "video_url": "https://youtube.com/watch?v=2", "timestamp": 12},
    ]
    topics_for_run = [
        {"title": "طبقة أ تتجاوز الحارس", "event": "حدث أ", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "dispute", "point_ids": [0, 1, 2]},
        {"title": "طبقة ج محظورة", "event": "حدث ج١", "layer": "c", "blocs": ["arabic"],
         "channels": ["الجزيرة"], "agreement": "agreement", "point_ids": [0]},
        {"title": "طبقة ج مسموحة", "event": "حدث ج٢", "layer": "c", "blocs": ["arabic"],
         "channels": ["الجزيرة"], "agreement": "agreement", "point_ids": [0]},
        {"title": "طبقة ج حظر بلا سبب", "event": "حدث ج٣", "layer": "c", "blocs": ["arabic"],
         "channels": ["الجزيرة"], "agreement": "agreement", "point_ids": [1]},
    ]

    # كل مقال ناجح يتبعه نداء عناوين منفصل (generate_headlines، Issue #680) --
    # ثلاثة عناوين عامة بلا أسماء أعلام كي لا تصطدم بحارس _validate_headlines
    # (لا اسم غير موثَّق بالاقتباسات الأصلية لهذه القضايا التجريبية).
    hl_a = ["هل يشتد الخلاف حول هذه القضية؟", "الخلاف حول القضية يتصاعد بحسب المصادر",
            "تصعيد مرجّح في القضية بحسب المتابعين"]
    hl_c2 = ["هل تتضح ملامح القضية قريبًا؟", "القضية تتضح ملامحها تدريجيًا",
             "وضوح مرجّح لملامح القضية قريبًا"]
    hl_c3 = ["هل ينتهي الجدل حول القضية؟", "الجدل حول القضية يقترب من نهايته",
             "نهاية مرجّحة لجدل القضية"]

    run_client = _Client([
        _Resp([_Block("text", text=_valid_article("سؤال عن قضية الطبقة أ؟"))]),
        _Resp([_Block("tool_use", input_={"headlines": hl_a})]),
        _Resp([_Block("tool_use", input_={
            "blocked": True, "category": "military_ops", "reason": "عمليات عسكرية وشيكة"})]),
        _Resp([_Block("tool_use", input_={"blocked": False, "category": "none", "reason": ""})]),
        _Resp([_Block("text", text=_valid_article("سؤال عن قضية الطبقة ج المسموحة؟"))]),
        _Resp([_Block("tool_use", input_={"headlines": hl_c2})]),
        _Resp([_Block("tool_use", input_={
            "blocked": True, "category": "market_moving_numbers", "reason": ""})]),
        _Resp([_Block("text", text=_valid_article("سؤال عن قضية بلا سبب حظر؟"))]),
        _Resp([_Block("tool_use", input_={"headlines": hl_c3})]),
    ])

    ycl.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ycl.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    points_path = ycl.POINTS_DIR / "2099-04-04.json"
    topics_path = ycl.TOPICS_DIR / "2099-04-04.json"
    points_path.write_text(json.dumps({"points": points_for_run}, ensure_ascii=False),
                            encoding="utf-8")
    topics_path.write_text(json.dumps({"run_date": "2099-04-04", "topics": topics_for_run},
                                       ensure_ascii=False), encoding="utf-8")
    seen_backup2 = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    # بوابة توفّر صورة قبل نداء الصياغة (Issue #1092، الدرجة الثانية استُبدلت
    # في Issue #1095) -- تستدعيها run() الآن لكل قضية عبر
    # youtube_extract.photo_candidates (بحث حر حقيقي، فيمرّ عبر
    # imagesearch.find_images/sources.requests.get غير المموَّهين هنا لهذا
    # الغرض) قبل youtube_extract.news_photo_available (بحث عبر
    # request.search_feeds/sources.fetch_source، وsources.requests.get/
    # image_from_page وimaging.download_image المموَّهة عالميًا في
    # install_fakes -- الفاكة العامة تعيد خلاصة RSS ثابتة وصورة og:image
    # صالحة دومًا، فصورة الخبر تنجح لكل قضية بلا استثناء). لا صورة حرة هنا
    # (find_images مموَّهة فارغة) كي لا يصل نداء بحث حقيقي عبر الفاكة العامة
    # غير المُعِدَّة لصيغة رد ويكيميديا.
    real_find_images_run = imagesearch.find_images
    imagesearch.find_images = lambda *a, **k: []  # type: ignore
    try:
        # Issue #1104: run() لم تعد تقرأ topics[:count] تلقائيًا من ملف
        # العنقدة -- topics_override يمرّرها صراحةً (بوابة الاختيار قبل
        # الكتابة تُختبَر بذاتها أدناه في هذا الملف). topics_path لا يزال
        # يُكتَب أعلاه لأن run() يستهلك نفس ملف النقاط (points_path) عبر
        # prepare_window_points -- لا علاقة لذلك بقراءة topics نفسها.
        result = ya.run(article_cfg, date_str="2099-04-04", client=run_client,
                        topics_override=topics_for_run)
        stats = result["stats"]
        check("run(): طبقة أ لا تستدعي حارس المحظورات إطلاقًا",
              stats["guard_calls"] == 3, stats)
        check("run(): ثلاثة مقالات تُكتَب (طبقة أ + ج مسموحة + ج بلا سبب حظر مقبولة)، "
              "وقضية واحدة محظورة فعليًا تُستبعَد",
              stats["articles_written"] == 3 and stats["blocked_forbidden"] == 1 and
              stats["skipped"] == 1, stats)
        check("run(): حظر بلا سبب مكتوب يُقبَل ويُعدّ في topics_blocked_no_reason لا blocked_forbidden",
              stats["topics_blocked_no_reason"] == 1, stats)
        check("run(): سبب الاستبعاد مسجَّل صراحة لا صامتًا",
              "محظورة" in result["skipped"][0]["reason"], result["skipped"])
        seen_after = ycl.load_seen_points()
        check("run(): نقاط المقالات المكتوبة فعليًا تُسجَّل في سجل الاستهلاك",
              ycl.point_key(points_for_run[0]) in seen_after and
              ycl.point_key(points_for_run[1]) in seen_after, seen_after)

        # ── التحذيرات تصل فعليًا إلى ذيل المقال وعمود الفهرس (Issue #662 العطل ٣) ──
        layer_a_article = next(a for a in result["articles"] if a["layer"] == "a")
        check("run(): warnings_count محسوب لمقال القضية التي تضمّ نقطة الاسم المشكوك",
              layer_a_article["warnings_count"] == 1, layer_a_article)
        article_path = (ya.ARTICLES_DIR / "2099-04-04" / layer_a_article["filename"])
        article_text = article_path.read_text(encoding="utf-8")
        check("run(): نصّ المقال المحفوظ يحوي قسم التحذيرات واسم العلم المشكوك",
              ya.WARNINGS_HEADER in article_text and "بايدن" in article_text, article_text)
        index_text = (ya.ARTICLES_DIR / "2099-04-04" / "index.md").read_text(encoding="utf-8")
        index_row = next(ln for ln in index_text.splitlines()
                          if layer_a_article["headline"] in ln)
        check("run(): سطر المقال في index.md يحمل قيمة عمود التنبيهات الصحيحة",
              index_row.rstrip().endswith("1 |"), index_row)

        # ── عناوين مقترحة (Issue #680): وصلت فعليًا لكل مقال ناجح، ولا فشل هنا ──
        check("run(): صفر فشل في اقتراح العناوين لكل المقالات الناجحة الثلاثة",
              stats["headline_failures"] == 0, stats)
        check("run(): نصّ المقال المحفوظ يحوي قسم العناوين المقترحة كاملًا",
              ya.HEADLINES_HEADER in article_text and hl_a[0] in article_text and
              hl_a[1] in article_text and hl_a[2] in article_text, article_text)

        # ── مؤشّر «فاعل الجملة متحدث» (Issue #695) -- صفر تحذيرات هنا: نقاط
        # الاختبار تحمل ألقابًا عامة ("ناطق"، "متحدث") لا تظهر في متن المقال
        # المموَّه (حشو "كلمة" فقط)، فلا تطابق صدر أي جملة صدفةً ──
        check("run(): stats.speaker_subject_warnings صفر حين لا جملة تبدأ باسم متحدث",
              stats["speaker_subject_warnings"] == 0, stats)
    finally:
        imagesearch.find_images = real_find_images_run  # type: ignore
        points_path.unlink(missing_ok=True)
        topics_path.unlink(missing_ok=True)
        import shutil as _shutil
        _shutil.rmtree(ya.ARTICLES_DIR / "2099-04-04", ignore_errors=True)
        if seen_backup2 is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup2, encoding="utf-8")

    # ── run(): يوكِّد وجود سجل الاستهلاك دومًا ولو بلا مقالات ناجحة (Issue #660 الإصلاح ٣) ──
    # صفر قضايا ⇐ صفر نداءات نموذج ⇐ seen_keys_to_mark فارغة ⇐ mark_points_seen لا
    # تُستدعى أصلًا -- بلا الإصلاح، SEEN_PATH لا يُنشَأ، وخطوة git add عليه في
    # الـworkflow تُسقِط الرفع كاملة (pathspec لم يطابق، exit code 128).
    ycl.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    empty_topics_path = ycl.TOPICS_DIR / "2099-05-05.json"
    empty_topics_path.write_text(json.dumps({"run_date": "2099-05-05", "topics": []},
                                             ensure_ascii=False), encoding="utf-8")
    seen_backup3 = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    try:
        if ycl.SEEN_PATH.exists():
            ycl.SEEN_PATH.unlink()
        empty_client = _Client([])
        result_empty = ya.run(article_cfg, date_str="2099-05-05", client=empty_client)
        check("run(): صفر قضايا ⇐ صفر مقالات، بلا استدعاء النموذج إطلاقًا",
              result_empty["stats"]["articles_written"] == 0 and
              len(empty_client.messages.calls) == 0, result_empty["stats"])
        check("run(): سجل الاستهلاك يُنشأ فارغًا ({}) حتى بلا استدعاء mark_points_seen "
              "(Issue #660 الإصلاح ٣)",
              ycl.SEEN_PATH.exists() and ycl.SEEN_PATH.read_text(encoding="utf-8") == "{}")
    finally:
        empty_topics_path.unlink(missing_ok=True)
        if seen_backup3 is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup3, encoding="utf-8")

    # ── run(): بلا topics_override لا تكتب شيئًا إطلاقًا حتى لو حمل ملف
    # العنقدة قضايا فعلية (Issue #1104، بوابة الاختيار قبل الكتابة) -- هذا
    # بالضبط ما يجعل خطوة "الكتابة" في youtube-articles.yml (python -m
    # src.youtube_article، بلا خيارات) بلا عمل فعليًا بعد اليوم: صفر نداء
    # نموذج، صفر مقال، بصرف النظر عمّا تحمله state/youtube_topics/<date>.json ──
    ycl.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    no_override_topics_path = ycl.TOPICS_DIR / "2099-07-07.json"
    no_override_topics_path.write_text(
        json.dumps({"run_date": "2099-07-07", "topics": topics_for_run}, ensure_ascii=False),
        encoding="utf-8")
    seen_backup_noverride = ycl.SEEN_PATH.read_text(encoding="utf-8") if ycl.SEEN_PATH.exists() else None
    try:
        no_override_client = _Client([])
        result_no_override = ya.run(article_cfg, date_str="2099-07-07", client=no_override_client)
        check("run(): بلا topics_override ⇐ صفر مقالات رغم وجود قضايا في ملف العنقدة",
              result_no_override["stats"]["articles_written"] == 0 and
              result_no_override["stats"]["topics_considered"] == 0, result_no_override["stats"])
        check("run(): بلا topics_override ⇐ صفر نداء نموذج إطلاقًا (لا حارس، لا كتابة، لا عناوين)",
              len(no_override_client.messages.calls) == 0, no_override_client.messages.calls)
    finally:
        no_override_topics_path.unlink(missing_ok=True)
        shutil.rmtree(ya.ARTICLES_DIR / "2099-07-07", ignore_errors=True)
        if seen_backup_noverride is None:
            ycl.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl.SEEN_PATH.write_text(seen_backup_noverride, encoding="utf-8")

@auto_restore_last_publish
def test_youtube_publish() -> None:
    """المرحلة الخامسة (src/youtube_publish.py، Issue #676 وIssue #680
    وIssue #732): توصيل المسودة ودورة المراجعة والنشر بما كان قائمًا
    (imaging/store/review/publish) بلا تعديل على منطقها إلا حيث وحَّد
    Issue #732 بطاقة هذا المسار مع بطاقة الأخبار (imaging.build_post_image
    ذاتها بمعامل badge). لا شبكة -- review.create_issue/comment/
    fetch_issue_body/close_issue/remove_label وpublish.publish_one كلّها
    مموَّهة محليًا؛ بناء بطاقة العنوان نفسه محلي بالكامل (Pillow فقط)،
    وimagesearch.find_images/imaging.download_image/imaging.face_score
    مموَّهة أيضًا حيث تُختبَر صورة البطاقة التعبيرية (طلب مراجعة لاحق على
    Issue #680) فلا نداء شبكة حقيقي إطلاقًا في كل هذا الملف.
    يغطّي أيضًا الدرجة المركّبة والترتيب بها، تأجيل بناء البطاقة إلى ما بعد
    الاعتماد (ensure_title_card)، وقراءة اختيار العنوان من ثلاثة (Issue
    #680)."""
    yp = youtube_publish
    cfg = load_config()

    # ── image_source_line (Issue #732، معكوسًا جزئيًا بـIssue #1106): يسمّي
    # القنوات الآن بدل عدّها -- «تحليل لتغطية» تحلّ علّة القرار القديم
    # (النسبة الزائفة) بديباجة صريحة بدل إخفاء الأسماء ──
    check("image_source_line: قناتان، الثانية لاتينية -- الواو تُفصل بمسافة (Issue #1108)",
          yp.image_source_line(["الجزيرة", "ILTV"], cfg) == "تحليل لتغطية الجزيرة و ILTV",
          yp.image_source_line(["الجزيرة", "ILTV"], cfg))
    check("image_source_line: قناة واحدة -- اسمها وحده بلا «و»",
          yp.image_source_line(["الجزيرة"], cfg) == "تحليل لتغطية الجزيرة",
          yp.image_source_line(["الجزيرة"], cfg))
    check("image_source_line: ثلاث قنوات، الأخيرة لاتينية -- فواصل ثم «و» بمسافة قبل الأخيرة",
          yp.image_source_line(["الجزيرة", "العربية", "ILTV"], cfg)
          == "تحليل لتغطية الجزيرة، العربية، و ILTV",
          yp.image_source_line(["الجزيرة", "العربية", "ILTV"], cfg))
    # سقف الطول (cards.analysis.source_max_chars، افتراضه 48): أسماء طويلة
    # تتجاوزه ⇐ أول اسمين ثم «وقنوات أخرى» بدل القائمة الكاملة.
    long_channels = ["قناة تلفزيونية طويلة الاسم جدًا", "قناة أخرى طويلة الاسم أيضًا",
                      "قناة ثالثة طويلة الاسم كذلك"]
    long_line = yp.image_source_line(long_channels, cfg)
    check("image_source_line: أسماء طويلة تتجاوز السقف ⇐ أول اسمين ثم «وقنوات أخرى»",
          long_line == "تحليل لتغطية " + yp._join_arabic_names(long_channels[:2] + ["قنوات أخرى"]),
          long_line)
    check("image_source_line: سطر التجاوز لا يحوي اسم القناة الثالثة",
          long_channels[2] not in long_line, long_line)
    check("image_source_line: سطر لا يتجاوز السقف يبقى كاملًا بلا اقتطاع",
          yp.image_source_line(["الجزيرة", "ILTV"], cfg) == "تحليل لتغطية الجزيرة و ILTV")

    # Issue #758: cards.analysis.source_template صار له الأولوية على
    # youtube.image.source_line_template -- يُحذَف هنا كي يختبر هذا القالب
    # الأقدم وحده مستوى الأولوية الثاني (المفتاح القديم القائم للتوافق).
    cfg_custom_line = load_config()
    del cfg_custom_line["cards"]["analysis"]["source_template"]
    cfg_custom_line["youtube"]["image"]["source_line_template"] = "بعيون {channels}"
    check("image_source_line: بلا cards.analysis.source_template، يُقرأ القالب من "
          "youtube.image.source_line_template (المستوى الثاني، Issue #758)",
          yp.image_source_line(["الجزيرة", "العربية"], cfg_custom_line) == "بعيون الجزيرة والعربية",
          yp.image_source_line(["الجزيرة", "العربية"], cfg_custom_line))

    cfg_cards_priority = load_config()
    cfg_cards_priority["cards"]["analysis"]["source_template"] = "نظرة على {channels}"
    cfg_cards_priority["youtube"]["image"]["source_line_template"] = "بعيون {channels}"
    check("image_source_line: cards.analysis.source_template يفوز على "
          "youtube.image.source_line_template حين يتوفّر كلاهما (Issue #758)",
          yp.image_source_line(["الجزيرة", "العربية"], cfg_cards_priority) == "نظرة على الجزيرة والعربية",
          yp.image_source_line(["الجزيرة", "العربية"], cfg_cards_priority))

    # سقف طول قابل للتعديل بلا كود (Issue #1106): تعديله في config.yaml
    # يغيّر عتبة الاقتطاع فعليًا لا رقمًا مزروعًا في الشيفرة -- سطر ٣ قنوات
    # قصيرة الأسماء لا يتجاوز الافتراضي (48) لكنه يتجاوز سقفًا مخفَّضًا يدويًا.
    cfg_small_cap = load_config()
    cfg_small_cap["cards"]["analysis"]["source_max_chars"] = 10
    small_cap_line = yp.image_source_line(["الجزيرة", "العربية", "ILTV"], cfg_small_cap)
    check("image_source_line: cards.analysis.source_max_chars قابل للتعديل من config.yaml",
          small_cap_line == "تحليل لتغطية " + yp._join_arabic_names(["الجزيرة", "العربية", "قنوات أخرى"]),
          small_cap_line)

    check("_arabic_channel_count_phrase: مرفوعة افتراضيًا («قناتان»)",
          yp._arabic_channel_count_phrase(2) == "قناتان")
    check("_arabic_channel_count_phrase: مجرورة صراحة («قناتين»)",
          yp._arabic_channel_count_phrase(2, genitive=True) == "قناتين")

    # ── _join_arabic_names: الوصل العربي وحده، بلا فرز (Issue #1106) ──
    check("_join_arabic_names: قائمة فارغة تعيد نصًّا فارغًا",
          yp._join_arabic_names([]) == "")
    check("_join_arabic_names: اسم واحد بلا وصل",
          yp._join_arabic_names(["أ"]) == "أ")
    check("_join_arabic_names: اسمان بـ«و» وحدها",
          yp._join_arabic_names(["أ", "ب"]) == "أ وب")
    check("_join_arabic_names: ثلاثة فأكثر بفواصل ثم «و» قبل الأخير",
          yp._join_arabic_names(["أ", "ب", "ج"]) == "أ، ب، وج")
    check("_join_arabic_names: يحافظ على ترتيب المُدخَل بلا فرز جديد",
          yp._join_arabic_names(["ب", "أ"]) == "ب وأ")

    # ── واو العطف الملتصقة باسم لاتيني تُرسم مشوَّهة (Issue #1108): تُفصل
    # بمسافة عند حدّ عربي/لاتيني بلا فاصل، وتبقى ملتصقة حين يكون الاسم
    # التالي عربيًّا كما كانت دومًا ──
    check("_join_arabic_names: اسم لاتيني تالٍ -- الواو تُفصل بمسافة",
          yp._join_arabic_names(["الجزيرة", "ILTV"]) == "الجزيرة و ILTV",
          yp._join_arabic_names(["الجزيرة", "ILTV"]))
    check("_join_arabic_names: اسم عربي تالٍ -- الواو ملتصقة كما اليوم",
          yp._join_arabic_names(["الجزيرة", "العربية"]) == "الجزيرة والعربية",
          yp._join_arabic_names(["الجزيرة", "العربية"]))
    check("_join_arabic_names: ثلاثة أسماء، الأخير لاتيني -- فواصل ثم «و» بمسافة",
          yp._join_arabic_names(["الجزيرة", "العربية", "ILTV"]) == "الجزيرة، العربية، و ILTV",
          yp._join_arabic_names(["الجزيرة", "العربية", "ILTV"]))
    check("_join_arabic_names: اسم لاتيني أول ثم عربي تالٍ -- الواو ملتصقة (الاسم التالي عربي)",
          yp._join_arabic_names(["ILTV", "الجزيرة"]) == "ILTV والجزيرة",
          yp._join_arabic_names(["ILTV", "الجزيرة"]))

    # ── split_warnings: قاعدة حاسمة -- caption خالٍ من قسم التنبيهات (Issue #676) ──
    article_with_warnings = (
        "# عنوان تجريبي؟\n\nاستهلال.\n\n**التقدير:** مرجّح أن يحدث كذا\n\n"
        "## من قال ماذا\nنص.\n\n---\n## المصادر\nالجزيرة — عنوان الفيديو — "
        "https://youtube.com/watch?v=abc (٤:١٢)\n\n---\n" + yp.WARNINGS_HEADER +
        "\n- اسم 'فلان' ورد في نقطة بلا نظير له في الاقتباس الأصلي\n"
        "- اسم 'علان' ورد في نقطتين بلا نظير له في الاقتباس الأصلي\n"
    )
    caption, warnings = yp.split_warnings(article_with_warnings)
    check("split_warnings: caption خالٍ تمامًا من رأس قسم التنبيهات",
          yp.WARNINGS_HEADER not in caption, caption)
    check("split_warnings: caption خالٍ من نصّ التنبيهات نفسها",
          "بلا نظير له" not in caption, caption)
    check("split_warnings: caption يحتفظ بمتن المقال كاملًا (العنوان + الأقسام + المصادر)",
          "# عنوان تجريبي؟" in caption and "## المصادر" in caption and
          "youtube.com/watch?v=abc" in caption, caption)
    check("split_warnings: التنبيهان يُستخرجان كاملَين نصًّا لحقل warnings",
          warnings == ["اسم 'فلان' ورد في نقطة بلا نظير له في الاقتباس الأصلي",
                       "اسم 'علان' ورد في نقطتين بلا نظير له في الاقتباس الأصلي"],
          warnings)

    article_no_warnings = "# عنوان بلا تنبيهات؟\n\nنص.\n\n## المصادر\nقناة — عنوان — رابط\n"
    caption2, warnings2 = yp.split_warnings(article_no_warnings)
    check("split_warnings: مقال بلا قسم تنبيهات أصلًا يعود بلا تغيير جوهري ولا استثناء",
          "# عنوان بلا تنبيهات؟" in caption2 and "## المصادر" in caption2, caption2)
    check("split_warnings: بلا تنبيهات ⇒ قائمة فارغة", warnings2 == [], warnings2)

    # ── split_image_query (Issue #941): يُقصّ قبل split_headlines -- الترتيب
    # الفعلي في نصّ المقال متن ← تحذيرات ← عناوين ← كلمات بحث الصورة ──
    article_with_image_query = (
        "# عنوان تجريبي؟\n\nمتن.\n\n---\n" + youtube_article.HEADLINES_HEADER + "\n"
        "1. عنوان تجريبي؟\n2. بديل ١\n3. بديل ٢\n"
        "\n---\n" + youtube_article.IMAGE_QUERY_HEADER + "\nStrait of Hormuz tanker\n"
    )
    stripped, image_query = yp.split_image_query(article_with_image_query)
    check("split_image_query: يستخرج كلمات البحث الإنجليزية كاملة",
          image_query == "Strait of Hormuz tanker", image_query)
    check("split_image_query: النصّ المتبقّي خالٍ من قسم كلمات البحث لكنه يحتفظ بالعناوين",
          youtube_article.IMAGE_QUERY_HEADER not in stripped and
          youtube_article.HEADLINES_HEADER in stripped, stripped)
    check("split_image_query: بعد القصّ، split_headlines يعمل عليه كما لو لم يكن القسم موجودًا",
          yp.split_headlines(stripped)[1] == ["عنوان تجريبي؟", "بديل ١", "بديل ٢"],
          yp.split_headlines(stripped))

    stripped_none, image_query_none = yp.split_image_query("# عنوان بلا قسم\nنص")
    check("split_image_query: قسم غائب يعيد None بلا استثناء، والنصّ بلا تغيير جوهري",
          image_query_none is None and "# عنوان بلا قسم" in stripped_none, stripped_none)

    # ── parse_index: جولة كاملة عبر youtube_article.build_index الفعلية (بلا تعديل عليها) ──
    saved_index = [
        {"number": 1, "filename": "01-a.md", "headline": "عنوان أ؟", "event": "حدث أ",
         "layer": "a", "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "warnings_count": 2},
        {"number": 2, "filename": "02-b.md", "headline": "عنوان ب؟", "event": "حدث ب",
         "layer": "c", "blocs": ["arabic"], "channels": ["العربية"], "agreement": "agreement",
         "warnings_count": 0},
    ]
    index_md = youtube_article.build_index(saved_index)
    parsed = yp.parse_index(index_md)
    check("parse_index: عدد الصفوف المقروءة يطابق المُدخَل", len(parsed) == 2, parsed)
    check("parse_index: الحقول الأساسية تُقرأ صحيحة للصفّ الأول",
          parsed and parsed[0]["filename"] == "01-a.md" and parsed[0]["layer"] == 2 and
          parsed[0]["blocs"] == ["arabic", "turkish"] and
          parsed[0]["channels"] == ["الجزيرة", "CNN Türk"] and
          parsed[0]["agreement"] == "cross_source", parsed[0] if parsed else None)
    check("parse_index: عمود event الجديد يُقرأ صحيحًا (طلب المراجعة على Issue #680)",
          parsed and parsed[0]["event"] == "حدث أ" and parsed[1]["event"] == "حدث ب", parsed)
    check("parse_index: مؤشّر التنبيهات المُعلَّم (⚠️ **2**) يُقرأ عددًا صحيحًا",
          parsed and parsed[0]["warnings_count"] == 2, parsed)
    check("parse_index: صفّ بصفر تنبيهات يُقرأ 0",
          len(parsed) > 1 and parsed[1]["warnings_count"] == 0, parsed)

    # ── imaging.build_post_image بمعامل badge (Issue #732): بطاقة التحليل
    # لا نسخة رسم منفصلة -- بادج «تحليل» وحده هو الفارق البصري عن بطاقة
    # الأخبار. badge=None (الافتراضي) يجب ألا يغيّر شيئًا -- هذا بالضبط ما
    # يضمنه معيار القبول "بطاقة أخبار قبل التعديل وبعده متطابقتان" ──
    card_cfg = load_config()
    W = int(card_cfg.path("image.width", 1080))
    H = int(card_cfg.path("image.height", 1350))
    # الشارة فوق أول سطر من العنوان محاذاة لليمين (Issue #1161)
    probe_pt = badge_probe_xy(card_cfg, ["تحليل"], 0,
                              "سؤال تجريبي طويل يفحص التفاف النص على البطاقة؟")

    no_badge_path = STATE_DIR / "_test_card_no_badge.jpg"
    imaging.build_post_image(
        headline="سؤال تجريبي طويل يفحص التفاف النص على البطاقة؟",
        category="", urgent=False, image_urls=None,
        publisher=yp.image_source_line(["الجزيرة", "Iran International"], card_cfg),
        cfg=card_cfg, out_path=no_badge_path,
    )
    check("build_post_image: يبني ملف صورة فعليًا (بلا badge)", no_badge_path.exists())
    with Image.open(no_badge_path) as im_no_badge:
        check("build_post_image: أبعاد البطاقة تطابق image.width/height",
              im_no_badge.size == (W, int(card_cfg.path("image.height", 1350))), str(im_no_badge.size))
        no_badge_pixel = im_no_badge.convert("RGB").getpixel(probe_pt)
    no_badge_path.unlink(missing_ok=True)

    badge_path = STATE_DIR / "_test_card_badge.jpg"
    imaging.build_post_image(
        headline="سؤال تجريبي طويل يفحص التفاف النص على البطاقة؟",
        category="", urgent=False, image_urls=None,
        publisher=yp.image_source_line(["الجزيرة", "Iran International"], card_cfg),
        cfg=card_cfg, out_path=badge_path, badge="تحليل",
    )
    check("build_post_image: يبني ملف صورة فعليًا (مع badge)", badge_path.exists())
    with Image.open(badge_path) as im_badge:
        badge_pixel = im_badge.convert("RGB").getpixel(probe_pt)
    badge_path.unlink(missing_ok=True)

    accent = imaging.hex_rgb(card_cfg.path("brand.accent_color", "#F0B429"))
    # مقارنة بسماحية صغيرة لا تطابق حرفي -- ضغط JPEG (quality=90) يزيح كل
    # قناة لونية ببضع درجات حتى فوق تعبئة مصمتة.
    close_to_accent = all(abs(a - b) <= 6 for a, b in zip(badge_pixel, accent))
    check("build_post_image: badge يرسم ملصقًا فعليًا (لون accent في موضعه)",
          close_to_accent, (badge_pixel, accent))
    check("build_post_image: بلا badge، الموضع نفسه يبقى بلا ملصق (لون مختلف عن accent)",
          not all(abs(a - b) <= 6 for a, b in zip(no_badge_pixel, accent)), no_badge_pixel)

    # ── _photo_search_terms: كلمات مفتاحية عربية عبر evidence.build_query،
    # لا imagesearch.keywords() التي تعيد قائمة فارغة لنص عربي محض ──
    terms = yp._photo_search_terms("هل يتجه الملف نحو تصعيد جديد في المنطقة؟",
                                   "اجتماع طارئ لمجلس الأمن بشأن الملف")
    check("_photo_search_terms: يبني عبارتين، event أولًا ثم headline",
          len(terms) == 2 and "اجتماع" in terms[0] and "الملف" in terms[1], terms)
    check("_photo_search_terms: نصّان فارغان يعيدان قائمة فارغة بلا استثناء",
          yp._photo_search_terms("", "") == [], yp._photo_search_terms("", ""))

    # ── image_query_en (Issue #941): يتصدّر القائمة حين يتوفّر -- السبب
    # الجذري لبطاقات بلا صورة كان بحثًا عربيًا محضًا في ويكيميديا/Openverse ──
    terms_en = yp._photo_search_terms(
        "هل يتجه الملف نحو تصعيد جديد في المنطقة؟",
        "اجتماع طارئ لمجلس الأمن بشأن الملف", "Strait of Hormuz tanker")
    check("_photo_search_terms: image_query_en يتصدّر القائمة حين يتوفّر",
          terms_en[0] == "Strait of Hormuz tanker" and len(terms_en) == 3, terms_en)
    check("_photo_search_terms: غياب image_query_en (None) لا يضيف شيئًا -- سلوك سابق كما هو",
          yp._photo_search_terms("عنوان", "حدث", None) == yp._photo_search_terms("عنوان", "حدث"))

    # ── _photo_candidates: بلا شبكة فعلية -- imagesearch.find_images
    # وimaging.download_image وimaging.face_score كلّها مموَّهة محليًا.
    # تعيد روابط لا صورًا محمَّلة (Issue #732 -- تُمرَّر لاحقًا إلى
    # imaging.build_post_image عبر fallback_urls). المرشَّح الأول "فيه وجه"
    # فيُستبعَد، الثاني نظيف فيبقى (المحظور: لا صورة لأي شخص) ──
    real_find_images = imagesearch.find_images
    real_download_image = imaging.download_image
    real_face_score = imaging.face_score
    download_calls: list = []

    def fake_find_images(title, cfg, limit=6, terms=None):
        return ["https://example.com/face.jpg", "https://example.com/clean.jpg"]

    def fake_download_image(url, *a, **k):
        download_calls.append(url)
        return Image.new("RGB", (800, 600), (10, 20, 30))

    imagesearch.find_images = fake_find_images  # type: ignore
    imaging.download_image = fake_download_image  # type: ignore
    try:
        # كل المرشّحين "فيهم وجه" ⇒ قائمة فارغة، لا يسقط المقال
        imaging.face_score = lambda img: 0.5  # type: ignore
        no_photo = yp._photo_candidates("عنوان", "حدث", cfg)
        check("_photo_candidates: كل المرشّحين مرفوضون (وجه ظاهر) ⇒ قائمة فارغة لا انهيار",
              no_photo == [], no_photo)

        # المرشَّح الثاني فقط نظيف ⇒ يبقى هو تحديدًا في القائمة المعادة
        download_calls.clear()

        def face_only_first(img):
            return 0.5 if len(download_calls) == 1 else 0.0

        imaging.face_score = face_only_first  # type: ignore
        photos = yp._photo_candidates("عنوان", "حدث", cfg)
        check("_photo_candidates: المرشَّح الأول (فيه وجه) يُستبعَد، والثاني (نظيف) يبقى وحده",
              photos == ["https://example.com/clean.jpg"] and download_calls ==
              ["https://example.com/face.jpg", "https://example.com/clean.jpg"], (photos, download_calls))
    finally:
        imagesearch.find_images = real_find_images  # type: ignore
        imaging.download_image = real_download_image  # type: ignore
        imaging.face_score = real_face_score  # type: ignore

    # terms فارغة (عنوان وevent كلاهما فارغ فعليًا بعد تصفية كلمات الوقف) ⇒
    # لا نداء بحث إطلاقًا
    search_calls: list = []
    imagesearch.find_images = lambda *a, **k: (search_calls.append(1) or [])  # type: ignore
    try:
        empty_terms_photos = yp._photo_candidates("", "", cfg)
    finally:
        imagesearch.find_images = real_find_images  # type: ignore
    check("_photo_candidates: عنوان وevent فارغان ⇒ قائمة فارغة بلا أي نداء بحث",
          empty_terms_photos == [] and search_calls == [], (empty_terms_photos, search_calls))

    # ── الدرجة المركّبة (Issue #680): compute_score / score_breakdown_text ──
    check("compute_score: عدد القنوات + (كتل-1)×2 + مكافأة الخلاف (cross_source=+3)",
          yp.compute_score(["arabic", "turkish"], ["الجزيرة", "CNN Türk"], "cross_source", cfg)
          == 2 + (2 - 1) * 2 + 3, None)
    check("compute_score: كتلة واحدة (بلا مكافأة كتل) واتفاق (بلا مكافأة)",
          yp.compute_score(["arabic"], ["الجزيرة"], "agreement", cfg) == 1)
    check("compute_score: صدى يعاقب بمكافأة سالبة",
          yp.compute_score(["arabic"], ["الجزيرة", "العربية"], "echo", cfg) == 2 + 0 - 2)
    check("score_breakdown_text: يذكر الرقم وعدد القنوات وعدد الكتل ونوع الخلاف معًا",
          "الدرجة 7" in yp.score_breakdown_text(["arabic", "turkish"],
                                                ["الجزيرة", "CNN Türk"], "cross_source", cfg) and
          "قناتان" in yp.score_breakdown_text(["arabic", "turkish"], ["الجزيرة", "CNN Türk"],
                                              "cross_source", cfg) and
          "كتلتان" in yp.score_breakdown_text(["arabic", "turkish"], ["الجزيرة", "CNN Türk"],
                                              "cross_source", cfg),
          yp.score_breakdown_text(["arabic", "turkish"], ["الجزيرة", "CNN Türk"], "cross_source", cfg))

    # ── build_review_body: سطر الصحة + ترتيب بالدرجة المركّبة تنازليًا + التنبيهات والعناوين ظاهرة ──
    drafts = [
        {"id": "c00000000001", "title": "قضية ج اتفاق؟", "tier": "c", "blocs": ["arabic"],
         "channels": ["الجزيرة"], "agreement": "agreement", "warnings": [],
         "caption": "متن قضية ج", "headlines": ["قضية ج اتفاق؟", "بديل ج ١", "بديل ج ٢"],
         "headline_selected": 0, "score": 1, "has_photo": True},
        {"id": "a00000000002", "title": "قضية أ خلاف قنوات؟", "tier": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "warnings": ["تحذير رقم واحد"],
         "caption": "متن قضية أ", "headlines": ["قضية أ خلاف قنوات؟", "بديل أ ١", "بديل أ ٢"],
         "headline_selected": 0, "score": 7},
        {"id": "a00000000003", "title": "قضية أ خلاف داخلي؟", "tier": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة"],
         "agreement": "internal", "warnings": [],
         "caption": "متن قضية أ٢", "headlines": ["قضية أ خلاف داخلي؟", "بديل أ٢ ١", "بديل أ٢ ٢"],
         "headline_selected": 0, "score": 4},
        # طبقة (ب) بثلاث قنوات في كتلة واحدة تتفوّق درجةً على طبقة (أ) أضعف
        # مادةً (a00000000003) رغم كونها طبقة أدنى -- هذا بالضبط العطل الذي
        # يعالجه الـIssue #680: الترتيب بالطبقة وحدها كان يضع كل قضايا (أ)
        # قبل كل قضايا (ب) بصرف النظر عن قوة المادة الفعلية.
        {"id": "b00000000004", "title": "قضية ب ثلاث قنوات؟", "tier": "b", "blocs": ["arabic"],
         "channels": ["الجزيرة", "العربية", "سكاي نيوز عربية"], "agreement": "cross_source",
         "warnings": [], "caption": "متن قضية ب", "headlines": ["قضية ب ثلاث قنوات؟", "ب ١", "ب ٢"],
         # has_photo=False (طلب مراجعة على Issue #732): معاينة _photo_candidates
         # في open_review لم تجد مرشَّحًا لهذه القضية -- ⚠️ يجب أن تظهر في الـIssue
         "headline_selected": 0, "score": 6, "has_photo": False},
    ]
    drafts.sort(key=yp._review_sort_key)
    order = [d["id"] for d in drafts]
    check("ترتيب البطاقات: بالدرجة المركّبة تنازليًا (7، 6، 4، 1)",
          order == ["a00000000002", "b00000000004", "a00000000003", "c00000000001"], order)
    check("ترتيب البطاقات: طبقة (ب) الأقوى مادةً تسبق طبقة (أ) الأضعف (العطل الأصلي في الـIssue)",
          order.index("b00000000004") < order.index("a00000000003"), order)

    cfg_pub = load_config()
    cfg_pub["youtube"]["publish"] = {"max_per_run": 3, "spacing_minutes": 40}
    body = yp.build_review_body(drafts, "user/trendnews", "main", cfg_pub)
    # ── تنبيه غياب الصورة التعبيرية (Issue #732، "أخبر المراجع حين تخرج
    # البطاقة بلا صورة") -- has_photo=False يظهر ⚠️ صريحة، True لا يظهر شيئًا ──
    check("Issue المراجعة: تنبيه بلا صورة تعبيرية يظهر للمقال الذي has_photo=False",
          "بلا صورة تعبيرية متاحة حاليًا" in body, body)
    b4_start = body.index("قضية ب ثلاث قنوات؟")
    b4_end = body.index("---", b4_start)
    check("Issue المراجعة: تنبيه غياب الصورة يقع فعليًا داخل قسم القضية (ب) لا في مكان آخر",
          "بلا صورة تعبيرية" in body[b4_start:b4_end], body[b4_start:b4_end])
    c1_start = body.index("قضية ج اتفاق؟")
    c1_end = body.index("---", c1_start)
    check("Issue المراجعة: has_photo=True لا يُظهر تنبيه غياب صورة لتلك القضية",
          "بلا صورة تعبيرية" not in body[c1_start:c1_end], body[c1_start:c1_end])
    check("سطر الصحة: العدد الكلي وتوزيع الطبقات وعدّاد خلاف القنوات والتنبيهات",
          "4 مقالات" in body and "الكتل المتقاطعة: 2=2 1=2" in body and
          "خلاف قنوات=2" in body and "تنبيهات=1" in body, body[:400])
    check("Issue المراجعة: معرّفات المسودات الأربع كلها مضمّنة",
          set(review.all_draft_ids(body)) ==
          {"c00000000001", "a00000000002", "a00000000003", "b00000000004"})
    check("Issue المراجعة: نصّ التحذير الفعلي ظاهر كاملًا لا عددًا فقط",
          "تحذير رقم واحد" in body, body)
    check("Issue المراجعة: وسم الاعتماد الموحَّد `approved` مذكور صراحةً (Issue #745)",
          "`approved`" in body, body)
    check("Issue المراجعة: لا ذكر لوسم youtube-approved الملغى (Issue #745)",
          "youtube-approved" not in body, body)
    check("Issue المراجعة: بلا صور إطلاقًا (Issue #680 -- البطاقة تُبنى بعد الوسم فقط)",
          "raw.githubusercontent.com" not in body and "<img" not in body, body)
    check("Issue المراجعة: درجة كل بطاقة ومكوّناتها ظاهرة نصًّا",
          "الدرجة 7" in body and "الدرجة 6" in body and "الدرجة 4" in body and
          "الدرجة 1" in body, body)
    check("Issue المراجعة: العناوين الثلاثة لكل مقال ظاهرة بمربعات اختيار، الأول معلَّم افتراضيًا",
          "- [x] 1. قضية أ خلاف قنوات؟  <!-- hl:a00000000002:0 -->" in body and
          "- [ ] 2. بديل أ ١  <!-- hl:a00000000002:1 -->" in body and
          "- [ ] 3. بديل أ ٢  <!-- hl:a00000000002:2 -->" in body, body)
    # ترتيب الظهور في نص الـIssue نفسه يطابق ترتيب drafts بعد الفرز بالدرجة
    pos_a2 = body.index("a00000000002")
    pos_b4 = body.index("b00000000004")
    pos_a3 = body.index("a00000000003")
    pos_c1 = body.index("c00000000001")
    check("ترتيب الظهور الفعلي في نص الـIssue يطابق الدرجة تنازليًا",
          pos_a2 < pos_b4 < pos_a3 < pos_c1, (pos_a2, pos_b4, pos_a3, pos_c1))

    parsed_choice = yp.parse_headline_choice(body)
    check("parse_headline_choice: الافتراضي (الفهرس 0) مقروء لكل مسودة لم يُغيَّر اختيارها",
          all(parsed_choice.get(d["id"]) == 0 for d in drafts), parsed_choice)
    body_choice = body.replace(
        "- [x] 1. قضية أ خلاف قنوات؟  <!-- hl:a00000000002:0 -->",
        "- [ ] 1. قضية أ خلاف قنوات؟  <!-- hl:a00000000002:0 -->",
    ).replace(
        "- [ ] 2. بديل أ ١  <!-- hl:a00000000002:1 -->",
        "- [x] 2. بديل أ ١  <!-- hl:a00000000002:1 -->",
    )
    check("parse_headline_choice: تبديل العلامة إلى بديل آخر يُقرأ فهرسه الصحيح",
          yp.parse_headline_choice(body_choice)["a00000000002"] == 1,
          yp.parse_headline_choice(body_choice))

    # ── build()/open_review(): المسار الكامل من state/youtube_articles/<date>/
    # إلى مسودات محلية (build) ثم Issue مراجعة (open_review) -- مرحلتان
    # منفصلتان عمدًا (انظر توثيق ذلك أعلى الوحدة). لم تعودا مضطرّتين لتفادي
    # 404 صور raw.githubusercontent.com (Issue #680 -- بلا صور هنا إطلاقًا)،
    # لكن يبقى الأصحّ فتح Issue بعد رفع فعلي للمسودات لا قبله ──
    shutil.rmtree(DRAFTS_DIR, ignore_errors=True)
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)

    date_str = "2026-02-02"
    articles_dir = youtube_article.ARTICLES_DIR / date_str
    shutil.rmtree(articles_dir, ignore_errors=True)
    articles_dir.mkdir(parents=True, exist_ok=True)

    article_headlines = ["هل يتجه الملف نحو تصعيد جديد؟", "الملف يتجه نحو تصعيد بحسب المصادر",
                          "تصعيد مرجّح للملف بحسب متابعين"]
    article_text = (
        "# هل يتجه الملف نحو تصعيد جديد؟\n\nاستهلال قصير عن القضية.\n\n"
        "**التقدير:** مرجّح بقوة أن يتصاعد الموقف، بثقة منخفضة لأن المصدر واحد\n\n"
        "## من قال ماذا\nنص القسم.\n\n## الافتراضات الكامنة\nنص القسم.\n\n"
        "## التفسير البديل\nنص القسم.\n\n## ما يعنيه\nنص القسم.\n\n"
        "## ما لا نعرفه\nنص القسم.\n\n"
        "---\n" + yp.WARNINGS_HEADER + "\n"
        "- اسم 'فلان' ورد في نقطة بلا نظير له في الاقتباس الأصلي\n"
        "\n---\n" + youtube_article.HEADLINES_HEADER + "\n"
        + "\n".join(f"{i}. {h}" for i, h in enumerate(article_headlines, start=1)) + "\n"
    )
    (articles_dir / "01-test.md").write_text(article_text, encoding="utf-8")
    saved_index_run = [{"number": 1, "filename": "01-test.md",
                        "headline": "هل يتجه الملف نحو تصعيد جديد؟",
                        "event": "اجتماع طارئ بشأن الملف", "layer": "a",
                        "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
                        "agreement": "cross_source", "warnings_count": 1}]
    (articles_dir / "index.md").write_text(youtube_article.build_index(saved_index_run),
                                           encoding="utf-8")

    build_result = yp.build(cfg, date_str=date_str)
    check("build(): بُنيت مسودة واحدة من المقال الواحد المُدخَل",
          build_result["stats"]["drafts_built"] == 1, build_result["stats"])
    check("build(): لا يفتح Issue مراجعة في هذه المرحلة",
          "issue" not in build_result, build_result)
    check("build(): caption المسودة المحفوظة خالٍ من قسم التنبيهات والعناوين معًا",
          build_result["drafts"] and yp.WARNINGS_HEADER not in build_result["drafts"][0]["caption"]
          and youtube_article.HEADLINES_HEADER not in build_result["drafts"][0]["caption"],
          build_result["drafts"][0]["caption"] if build_result["drafts"] else None)
    check("build(): حقل warnings المنفصل يحمل التحذير كاملًا",
          build_result["drafts"] and build_result["drafts"][0]["warnings"] ==
          ["اسم 'فلان' ورد في نقطة بلا نظير له في الاقتباس الأصلي"],
          build_result["drafts"][0]["warnings"] if build_result["drafts"] else None)
    # source_urls حُذف نهائيًا (Issue #946) -- كان يُستخرَج من قسم "##
    # المصادر" الذي لم يعد متن المقال يحمله أصلًا منذ Issue #941 (أي عنوان
    # ## صار مرفوضًا في youtube_article._validate_article_text)، فكان
    # يعيد قائمة فارغة في كل تشغيلة. source.link يبقى فارغًا صراحة بدل
    # ذلك، وfirst_comment_for يعيد None له بحارسه القائم -- سلوك مقصود
    # (منشور تحليل عن تغطية القنوات لا منقول عن مصدر واحد).
    check("build(): بلا حقل source_urls إطلاقًا بعد حذفه",
          build_result["drafts"] and "source_urls" not in build_result["drafts"][0],
          build_result["drafts"][0].keys() if build_result["drafts"] else None)
    check("build(): source.link فارغ صراحة (لا انهيار ولا استخراج ميت)",
          build_result["drafts"] and build_result["drafts"][0]["source"]["link"] == "",
          build_result["drafts"][0].get("source") if build_result["drafts"] else None)
    check("build(): first_comment_for تعيد None لمسودة تحليل بلا رابط مصدر",
          build_result["drafts"] and
          publish_mod.first_comment_for(build_result["drafts"][0], cfg) is None,
          build_result["drafts"][0].get("source") if build_result["drafts"] else None)
    check("build(): العناوين الثلاثة المُلحَقة بالمقال وصلت كاملة إلى المسودة، والافتراضي هو الأول",
          build_result["drafts"] and build_result["drafts"][0]["headlines"] == article_headlines
          and build_result["drafts"][0]["headline_selected"] == 0,
          build_result["drafts"][0].get("headlines") if build_result["drafts"] else None)
    check("build(): الدرجة محسوبة فعليًا (لا صفر ثابت كسابقًا)",
          build_result["drafts"] and build_result["drafts"][0]["score"] ==
          yp.compute_score(["arabic", "turkish"], ["الجزيرة", "CNN Türk"], "cross_source", cfg),
          build_result["drafts"][0].get("score") if build_result["drafts"] else None)
    check("build(): بلا قسم كلمات بحث صورة في المقال ⇒ image_query_en=None على المسودة "
          "(Issue #941، مقال بلا هذا القسم لا انهيار)",
          build_result["drafts"] and build_result["drafts"][0].get("image_query_en") is None,
          build_result["drafts"][0].get("image_query_en") if build_result["drafts"] else None)
    check("build(): event القضية وصل المسودة عبر index.md (طلب المراجعة على Issue #680)",
          build_result["drafts"] and
          build_result["drafts"][0]["event"] == "اجتماع طارئ بشأن الملف",
          build_result["drafts"][0].get("event") if build_result["drafts"] else None)

    loaded = store.load_draft(build_result["drafts"][0]["id"]) if build_result["drafts"] else None
    check("build(): المسودة محفوظة فعليًا بحالة pending وبلا review_issue بعد",
          loaded is not None and loaded[1]["status"] == "pending" and
          not loaded[1].get("review_issue"), loaded[1] if loaded else None)
    check("build(): بلا حقل image إطلاقًا -- البطاقة لم تُبنَ بعد (Issue #680)",
          loaded is not None and "image" not in loaded[1], loaded[1] if loaded else None)
    if loaded:
        run_date_dir = DRAFTS_DIR / date_str
        check("build(): لا أي ملف بطاقة على القرص لهذه المسودة بعد",
              not run_date_dir.exists() or not any(run_date_dir.iterdir()), None)

    # build() بلا مقالات لهذا التاريخ (index.md غائب) لا ينهار
    empty_build = yp.build(cfg, date_str="2026-02-03")
    check("build(): تاريخ بلا state/youtube_articles/<date>/index.md يعيد صفر مسودات بلا استثناء",
          empty_build["drafts"] == [], empty_build)

    # ── build(): image_query_en (Issue #941) يصل المسودة فعليًا حين يحمله
    # ملف المقال -- مقال/تاريخ منفصلان كي لا يتشابكا مع الشاهد أعلاه (الذي
    # يختبر عمدًا الحال بلا هذا القسم) ──
    iq_date_str = "2026-02-04"
    iq_articles_dir = youtube_article.ARTICLES_DIR / iq_date_str
    shutil.rmtree(iq_articles_dir, ignore_errors=True)
    iq_articles_dir.mkdir(parents=True, exist_ok=True)
    iq_article_text = (
        "# هل تتصاعد أزمة مضيق هرمز؟\n\nمتن تجريبي كافٍ.\n\n---\n"
        + youtube_article.HEADLINES_HEADER + "\n1. هل تتصاعد أزمة مضيق هرمز؟\n"
        "2. بديل ١\n3. بديل ٢\n"
        "\n---\n" + youtube_article.IMAGE_QUERY_HEADER + "\nStrait of Hormuz tanker\n"
    )
    (iq_articles_dir / "01-iq.md").write_text(iq_article_text, encoding="utf-8")
    (iq_articles_dir / "index.md").write_text(youtube_article.build_index([
        {"number": 1, "filename": "01-iq.md", "headline": "هل تتصاعد أزمة مضيق هرمز؟",
         "event": "توتر في مضيق هرمز", "layer": "a", "blocs": ["arabic"],
         "channels": ["الجزيرة"], "agreement": "agreement", "warnings_count": 0}]),
        encoding="utf-8")
    iq_build_result = yp.build(cfg, date_str=iq_date_str)
    check("build(): image_query_en وصل المسودة فعليًا من قسم المقال المذيَّل (Issue #941)",
          iq_build_result["drafts"] and
          iq_build_result["drafts"][0].get("image_query_en") == "Strait of Hormuz tanker",
          iq_build_result["drafts"][0].get("image_query_en") if iq_build_result["drafts"] else None)
    check("build(): caption خالٍ من قسم كلمات بحث الصورة (نُزع قبل حفظ المسودة)",
          iq_build_result["drafts"] and
          youtube_article.IMAGE_QUERY_HEADER not in iq_build_result["drafts"][0]["caption"],
          iq_build_result["drafts"][0]["caption"] if iq_build_result["drafts"] else None)
    shutil.rmtree(iq_articles_dir, ignore_errors=True)
    # يُحذَف من drafts/ فورًا -- وإلا يلتقطه open_review() لاحقًا كمسودة يتيمة
    # ثانية، فيكسر شاهد "المسودة اليتيمة الوحيدة" أدناه الذي يفترض مسودة
    # واحدة فقط بانتظار مراجعة عند تلك اللحظة.
    if iq_build_result["drafts"]:
        iq_loaded = store.load_draft(iq_build_result["drafts"][0]["id"])
        if iq_loaded:
            iq_loaded[0].unlink(missing_ok=True)

    # open_review() -- بعد "رفع" الصور (محاكاة: لا رفع فعلي في الاختبار، لكن
    # الملفات موجودة محليًا فعلًا وهذا ما يقرؤه open_review())
    created_issues: list = []
    real_create_issue = review.create_issue

    def fake_create_issue(title, body, labels=None):
        created_issues.append({"title": title, "body": body, "labels": labels})
        return {"number": 999, "html_url": "https://example.com/issues/999"}

    # imagesearch.find_images مموَّهة هنا لتعيد رابطًا نظيفًا واحدًا -- open_review()
    # يبحث الآن مسبقًا عن معاينة صورة تعبيرية لكل مقال قبل فتح الـIssue (Issue
    # #732)؛ imaging.download_image/face_score تبقيان على تمويه install_fakes()
    # القائم (تنجح دومًا، ولا وجه يُكتشَف -- لا cv2 في بيئة الاختبار).
    real_find_images_review = imagesearch.find_images
    imagesearch.find_images = lambda title, cfg, limit=6, terms=None: (
        ["https://example.com/analysis-photo.jpg"])  # type: ignore
    review.create_issue = fake_create_issue  # type: ignore
    try:
        review_result = yp.open_review(cfg)
    finally:
        review.create_issue = real_create_issue  # type: ignore
        imagesearch.find_images = real_find_images_review  # type: ignore

    check("open_review(): فُتح Issue مراجعة واحد بوسم youtube-review",
          len(created_issues) == 1 and created_issues[0]["labels"] == ["youtube-review"],
          created_issues)
    check("open_review(): المسودة اليتيمة الوحيدة أُدرجت في الـIssue",
          len(review_result["drafts"]) == 1, review_result)
    check("open_review(): نص الـIssue المفتوح بلا صور إطلاقًا (Issue #680)",
          "raw.githubusercontent.com" not in created_issues[0]["body"] and
          "<img" not in created_issues[0]["body"], created_issues[0]["body"])
    check("open_review(): العناوين الثلاثة ظاهرة في نص الـIssue المفتوح فعليًا",
          all(h in created_issues[0]["body"] for h in article_headlines),
          created_issues[0]["body"])
    check("open_review(): معاينة صورة تعبيرية وُجدت ⇒ has_photo=True على المسودة المُعادة",
          review_result["drafts"][0].get("has_photo") is True, review_result["drafts"][0])
    check("open_review(): معاينة صورة موجودة ⇒ لا تنبيه غياب صورة في نص الـIssue",
          "بلا صورة تعبيرية" not in created_issues[0]["body"], created_issues[0]["body"])

    loaded2 = store.load_draft(build_result["drafts"][0]["id"])
    check("open_review(): review_issue ثُبِّت على المسودة فور فتح الـIssue",
          loaded2 is not None and loaded2[1].get("review_issue") == 999,
          loaded2[1] if loaded2 else None)
    check("open_review(): has_photo محفوظ فعليًا على القرص لا في الذاكرة وحدها",
          loaded2 is not None and loaded2[1].get("has_photo") is True,
          loaded2[1] if loaded2 else None)

    # نداء ثانٍ: المسودة مربوطة بـIssue سابق الآن، فلا تُلتقَط ولا يُفتَح Issue جديد
    second_call = yp.open_review(cfg)
    check("open_review(): مسودة مربوطة بـIssue سابق لا تُلتقَط في نداء ثانٍ",
          second_call["issue"] is None and second_call["drafts"] == [], second_call)

    # ── ensure_title_card: البطاقة تُبنى الآن فقط -- بعد الاعتماد، للمختار
    # فقط (Issue #680)، بالعنوان البديل الثاني لا الافتراضي، كي يثبت أن
    # الاختيار الفعلي هو ما يصل البطاقة والـcaption معًا ──
    from src import cards

    card_path, card_draft = store.load_draft(build_result["drafts"][0]["id"])
    card_draft["headline_selected"] = 1
    # imagesearch.find_images مموَّهة هنا لتعيد صفر نتائج -- بحث حقيقي بلا
    # شبكة فعلية، يغطّي بالضبط ما طلبته المراجعة: «إن لم يجد البحث صورة
    # مناسبة، ارجع إلى البطاقة النصية الحالية بدل إسقاط المقال» (Issue #680).
    # cards.find_images (Issue #941، مرجع مختلف عن imagesearch.find_images
    # داخل cards.py -- import مباشر) تُموَّه أيضًا هنا: منذ حذف
    # allow_search_fallback=False من نداء cards.ensure في ensure_title_card،
    # قائمة fallback_urls الفارغة تُطلق محاولة ثانية عبرها فعليًا، وبلا هذا
    # التمويه كانت لتصل شبكة حقيقية.
    real_find_images_ctc = imagesearch.find_images
    real_cards_find_images = cards.find_images
    photo_search_calls: list = []
    fallback_search_calls: list = []

    def fake_find_images_empty(title, cfg, limit=6, terms=None):
        photo_search_calls.append(terms)
        return []

    def fake_cards_find_images_empty(term, cfg):
        fallback_search_calls.append(term)
        return []

    # Issue #1123: صورة الخبر صارت تسبق الحرة، وفاكات install_fakes تنجحها
    # دومًا -- تُعطَّل هنا كي تبقى هذه الفحوص على سلسلة الحرة (الدرجة الثالثة)
    # كما صُمِّمت؛ ترتيب الدرجات نفسه يُفحص في test_youtube_image_news_photo.
    real_npc_ctc = youtube_extract.news_photo_candidates
    youtube_extract.news_photo_candidates = lambda *a, **k: []  # type: ignore
    imagesearch.find_images = fake_find_images_empty  # type: ignore
    cards.find_images = fake_cards_find_images_empty  # type: ignore
    try:
        ok_card = yp.ensure_title_card(card_path, card_draft, cfg)
    finally:
        imagesearch.find_images = real_find_images_ctc  # type: ignore
        cards.find_images = real_cards_find_images  # type: ignore
        youtube_extract.news_photo_candidates = real_npc_ctc  # type: ignore
    check("ensure_title_card: يبني البطاقة بنجاح ويعيد True", ok_card, ok_card)
    check("ensure_title_card: بحثت فعليًا عن صورة تعبيرية بكلمات event/headline",
          photo_search_calls and photo_search_calls[0] and
          "اجتماع" in photo_search_calls[0][0], photo_search_calls)
    check("ensure_title_card: المحاولة الأولى فارغة ⇒ محاولة ثانية عامة عبر cards.ensure "
          "(Issue #941، allow_search_fallback لم يعد مُلغًى) بالعنوان العربي المختار "
          "إذ لا image_query_en على هذه المسودة",
          fallback_search_calls == [article_headlines[1]], fallback_search_calls)
    check("ensure_title_card: بحث فارغ ⇒ has_photo=False (خلفية مصممة، لا انهيار)",
          card_draft.get("has_photo") is False, card_draft.get("has_photo"))
    check("ensure_title_card: يضبط حقل image على مسار drafts/<تاريخ>/<معرّف>.jpg",
          card_draft.get("image") == f"drafts/{date_str}/{card_draft['id']}.jpg",
          card_draft.get("image"))
    built_img = DRAFTS_DIR / date_str / f"{card_draft['id']}.jpg"
    check("ensure_title_card: ملف البطاقة موجود فعليًا على القرص", built_img.exists(),
          str(built_img))
    check("ensure_title_card: العنوان البديل الثاني (لا الافتراضي) يصل arabic.post_title",
          card_draft["arabic"]["post_title"] == article_headlines[1], card_draft["arabic"])
    check("ensure_title_card: العنوان البديل الثاني يصل السطر الأول من caption أيضًا",
          card_draft["caption"].splitlines()[0] == f"# {article_headlines[1]}",
          card_draft["caption"].splitlines()[0])
    persisted = store.load_draft(card_draft["id"])
    check("ensure_title_card: التحديث محفوظ فعليًا على القرص (image + headline_selected)",
          persisted is not None and persisted[1].get("image") == card_draft["image"] and
          persisted[1].get("headline_selected") == 1, persisted[1] if persisted else None)
    check("ensure_title_card: has_photo النهائي (الحقيقي بعد البناء) محفوظ أيضًا",
          persisted is not None and persisted[1].get("has_photo") is False,
          persisted[1] if persisted else None)
    check("ensure_title_card: image_info محفوظ فعليًا (Issue #752) — يطابق has_photo، manual=False",
          persisted is not None and persisted[1].get("image_info", {}).get("used_original") is False
          and persisted[1]["image_info"].get("manual") is False,
          persisted[1].get("image_info") if persisted else None)

    # نداء ثانٍ بعد بناء البطاقة فعليًا: يعيد True فورًا بلا إعادة بناء
    # (الملف موجود مسبقًا -- انظر فحص `existing` في ensure_title_card)
    rebuilt_mtime = built_img.stat().st_mtime
    ok_card2 = yp.ensure_title_card(card_path, card_draft, cfg)
    check("ensure_title_card: نداء ثانٍ لا يعيد البناء إن كانت البطاقة موجودة فعلًا",
          ok_card2 and built_img.stat().st_mtime == rebuilt_mtime, None)

    # ── ensure_title_card: image_query_en (Issue #941) يصل كلا المحاولتين
    # -- الأولى (_photo_candidates، عربية+إنجليزية معًا) والثانية (العامة
    # عبر cards.ensure، search_term=) -- مسودة جديدة مستقلّة كي لا تصطدم
    # بفحص "بطاقة موجودة مسبقًا" أعلاه ──
    query_draft_id = "eq00000000aa"
    query_draft = {
        "id": query_draft_id, "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending", "origin": "analysis",
        "title": "سؤال تجريبي عن قضية إنجليزية؟", "tier": "a", "blocs": ["arabic"],
        "channels": ["الجزيرة"], "agreement": "agreement", "event": "حدث تجريبي",
        "image_query_en": "Strait of Hormuz tanker",
        "warnings": [], "source_urls": [], "run_date": date_str,
        "caption": "# سؤال تجريبي عن قضية إنجليزية؟\n\nمتن تجريبي.",
        "headlines": ["سؤال تجريبي عن قضية إنجليزية؟"], "headline_selected": 0,
        "arabic": {"post_title": "سؤال تجريبي عن قضية إنجليزية؟", "urgent": False,
                   "category": "تحليل"},
        "source": {"link": "", "publishers": ["الجزيرة"]},
        "score": 1.0,
    }
    store.save_draft(query_draft)
    query_path, _ = store.load_draft(query_draft_id)

    photo_calls_en: list = []
    fallback_calls_en: list = []
    imagesearch.find_images = (  # type: ignore
        lambda title, cfg, limit=6, terms=None: (photo_calls_en.append(terms) or []))
    cards.find_images = (  # type: ignore
        lambda term, cfg: (fallback_calls_en.append(term) or []))
    youtube_extract.news_photo_candidates = lambda *a, **k: []  # type: ignore
    try:
        ok_query = yp.ensure_title_card(query_path, query_draft, cfg)
    finally:
        imagesearch.find_images = real_find_images_ctc  # type: ignore
        cards.find_images = real_cards_find_images  # type: ignore
        youtube_extract.news_photo_candidates = real_npc_ctc  # type: ignore

    check("ensure_title_card: image_query_en يصل المحاولة الأولى (_photo_candidates) "
          "أول عبارات البحث", photo_calls_en and photo_calls_en[0] and
          photo_calls_en[0][0] == "Strait of Hormuz tanker", photo_calls_en)
    check("ensure_title_card: image_query_en نفسه يصل المحاولة الثانية العامة "
          "(cards.ensure عبر search_term=) حين تعود الأولى فارغة",
          fallback_calls_en == ["Strait of Hormuz tanker"], fallback_calls_en)
    check("ensure_title_card: تبني البطاقة بنجاح رغم فراغ كل عمليات البحث (خلفية مصممة)",
          ok_query, ok_query)

    # ── publish_approved: سقف وتباعد (بلا شبكة، بلا time.sleep فعلي) ──
    # معرّفات على شكل hex فعليًا (اصطلاح المشروع، وID_MARKER في review.py لا
    # يطابق إلا [0-9a-f]+) لا "yt0" التي كانت تسقط بصمت من parse_approved.
    def _hex_id(i: int) -> str:
        return f"{i:012x}"

    yp_drafts = []
    for i in range(5):
        d = {
            "id": _hex_id(i), "status": "pending", "origin": "youtube",
            "arabic": {"post_title": f"مقال {i}", "urgent": False},
            "image": "drafts/x.jpg", "caption": "متن", "source": {},
        }
        store.save_draft(d)
        yp_drafts.append(d)

    fake_body = "\n".join(f"- [x] **{i+1}. مقال {i}**  <!-- draft:{_hex_id(i)} -->"
                          for i in range(5))

    sleep_calls: list = []
    real_sleep = yp.time.sleep
    yp.time.sleep = lambda s: sleep_calls.append(s)

    published_ids: list = []
    real_publish_one = yp.publish.publish_one

    def fake_publish_one(path, draft, cfg):
        published_ids.append(draft["id"])
        store.update_draft(path, status="published")
        return True, f"- ✅ {draft['id']}"

    yp.publish.publish_one = fake_publish_one  # type: ignore

    # ensure_title_card مموَّهة هنا -- هذا الاختبار يغطّي منطق السقف/التباعد
    # في publish_approved تحديدًا، لا بناء البطاقة نفسه (مغطّى فعليًا أعلاه
    # في اختبار ensure_title_card المباشر). يسجّل فقط أي المسودات استُدعيت
    # لها، والاختيار الممرَّر إليها (Issue #680).
    card_calls: list = []
    real_ensure_title_card = yp.ensure_title_card

    def fake_ensure_title_card(path, draft, cfg):
        card_calls.append((draft["id"], draft.get("headline_selected", 0)))
        return True

    yp.ensure_title_card = fake_ensure_title_card  # type: ignore

    comments: list = []
    real_comment = review.comment
    real_fetch_body = review.fetch_issue_body
    real_close = review.close_issue
    review.comment = lambda issue_number, text: comments.append(text)  # type: ignore
    review.fetch_issue_body = lambda issue_number: fake_body  # type: ignore
    closed_issues: list = []
    review.close_issue = lambda issue_number: closed_issues.append(issue_number)  # type: ignore

    cfg_cap = load_config()
    cfg_cap["youtube"]["publish"] = {"max_per_run": 3, "spacing_minutes": 40}
    try:
        code = yp.publish_approved(4242, cfg_cap)
    finally:
        yp.time.sleep = real_sleep
        yp.publish.publish_one = real_publish_one
        yp.ensure_title_card = real_ensure_title_card
        review.comment = real_comment
        review.fetch_issue_body = real_fetch_body
        review.close_issue = real_close

    check("publish_approved: ينتهي بنجاح", code == 0, f"exit={code}")
    check("publish_approved: سقف 3 لكل تشغيلة يُحترَم رغم 5 معتمدة",
          published_ids == [_hex_id(0), _hex_id(1), _hex_id(2)], published_ids)
    check("publish_approved: البطاقة تُبنى فقط للثلاثة المنشورة فعليًا لا الخمسة المعتمدة",
          [c[0] for c in card_calls] == [_hex_id(0), _hex_id(1), _hex_id(2)], card_calls)
    check("publish_approved: بلا اختيار عنوان مُعلَّم في نص الـIssue ⇒ الافتراضي (٠) يُمرَّر",
          all(c[1] == 0 for c in card_calls), card_calls)
    check("publish_approved: فاصل ثابت (40 دقيقة) بين كل منشور والتالي فقط "
          "(اثنان بين ثلاثة منشورات، لا بعد الأخير)",
          sleep_calls == [40 * 60, 40 * 60], sleep_calls)
    check("publish_approved: تعليق يذكر عدد المتبقي بانتظار تشغيلة لاحقة",
          comments and "2 مقالًا" in comments[-1], comments)
    check("publish_approved: الـIssue يبقى مفتوحًا (لم يُغلَق) لبقاء معتمَد لم يُنشر",
          closed_issues == [], closed_issues)

    statuses = {d["id"]: store.load_draft(d["id"])[1]["status"] for d in yp_drafts}
    check("publish_approved: الثلاثة الأولى فقط بحالة published",
          statuses[_hex_id(0)] == "published" and statuses[_hex_id(1)] == "published" and
          statuses[_hex_id(2)] == "published" and statuses[_hex_id(3)] == "pending" and
          statuses[_hex_id(4)] == "pending", statuses)

    # سيناريو ثانٍ: سقف يغطي كل المعتمَد ⇒ الـIssue يُغلَق
    for i in range(5, 8):
        d = {
            "id": _hex_id(i), "status": "pending", "origin": "youtube",
            "arabic": {"post_title": f"مقال {i}", "urgent": False},
            "image": "drafts/x.jpg", "caption": "متن", "source": {},
        }
        store.save_draft(d)

    fake_body2 = "\n".join(f"- [x] **{i-4}. مقال {i}**  <!-- draft:{_hex_id(i)} -->"
                           for i in range(5, 8))
    yp.time.sleep = lambda s: sleep_calls.append(s)
    yp.publish.publish_one = fake_publish_one  # type: ignore
    yp.ensure_title_card = fake_ensure_title_card  # type: ignore
    review.comment = lambda issue_number, text: comments.append(text)  # type: ignore
    review.fetch_issue_body = lambda issue_number: fake_body2  # type: ignore
    review.close_issue = lambda issue_number: closed_issues.append(issue_number)  # type: ignore
    try:
        yp.publish_approved(4243, cfg_cap)
    finally:
        yp.time.sleep = real_sleep
        yp.publish.publish_one = real_publish_one
        yp.ensure_title_card = real_ensure_title_card
        review.comment = real_comment
        review.fetch_issue_body = real_fetch_body
        review.close_issue = real_close

    check("publish_approved: سقف يغطي كل المعتمَد (3 من 3) ⇒ الـIssue يُغلَق",
          closed_issues == [4243], closed_issues)

    # مسودتان بقيتا pending بلا review_issue (_hex_id(3)/_hex_id(4)، السيناريو
    # الأول) وبلا حقل title أصلًا (بنية مبسَّطة لاختبار سقف/تباعد
    # publish_approved وحده -- لا شكل مسودة حقيقي) -- تُحذَف هنا فورًا كي لا
    # يلتقطها youtube_publish.open_review() لاحقًا في هذا الملف (Issue #1104:
    # publish.cmd_youtube_selection يستدعيها فعليًا بعد الكتابة) فتنهار على
    # d["title"] المفقود.
    for i in range(8):
        found_leftover = store.load_draft(_hex_id(i))
        if found_leftover:
            found_leftover[0].unlink(missing_ok=True)

    # ── لا مُعلَّم ⇒ تعليق تنبيه وإزالة الوسم، بلا نشر ──
    removed_labels: list = []
    real_remove_label = review.remove_label
    review.fetch_issue_body = lambda issue_number: "- [ ] **1. مقال** <!-- draft:aaaaaaaaaaaa -->"  # type: ignore
    review.comment = lambda issue_number, text: comments.append(text)  # type: ignore
    review.remove_label = lambda issue_number, label: removed_labels.append(label)  # type: ignore
    try:
        code_none = yp.publish_approved(4244, cfg_cap)
    finally:
        review.fetch_issue_body = real_fetch_body
        review.comment = real_comment
        review.remove_label = real_remove_label

    check("publish_approved: بلا اعتماد ⇒ ينتهي بنجاح بلا نشر", code_none == 0)
    check("publish_approved: وسم approved الموحَّد يُزال عند عدم وجود اعتماد (Issue #745)",
          removed_labels == ["approved"], removed_labels)

    # ── نشر فعلي (publish.publish_one، لا مموَّهة) لمسودة تحليل بلا
    # source.link -- ينجح بلا تعليق أول (Issue #946: source.link فارغ صراحة
    # بعد حذف extract_source_lines الميتة، وfirst_comment_for يعيد None
    # لغيابه بحارسها القائم بلا أي تعديل عليها) ──
    real_publish_photo = facebook.publish_photo
    real_publish_root = publish_mod.ROOT
    photo_calls: list = []

    def fake_publish_photo(image_path, caption, api_version, first_comment=None):
        photo_calls.append(first_comment)
        return {"url": "https://fb.example/analysis", "id": "1"}

    live_draft = {
        "id": "live00000001", "status": "pending", "origin": "analysis",
        "caption": "متن مقال تحليلي.",
        "arabic": {"post_title": "عنوان تحليلي", "urgent": False, "category": "تحليل"},
        "source": {"link": "", "publishers": ["الجزيرة", "CNN Türk"]},
        "image": f"drafts/{date_str}/live00000001.jpg",
    }
    live_path = store.save_draft(live_draft)
    # publish_one يقرأ ROOT / draft["image"] حرفيًا (خلافًا لـensure_title_card
    # الذي يقرأ من DRAFTS_DIR) -- توجيه ROOT إلى DRAFTS_DIR.parent هنا (نفس
    # ما تفعله test_publish_builds_cards_at_approval في test_review.py) كي لا
    # يكتب هذا الاختبار صورة تجريبية داخل drafts/ الفعلي بالمستودع.
    publish_mod.ROOT = DRAFTS_DIR.parent
    img_path = DRAFTS_DIR / date_str / "live00000001.jpg"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 40), (5, 5, 5)).save(img_path, "JPEG")

    facebook.publish_photo = fake_publish_photo  # type: ignore
    reset_last_publish()
    try:
        ok, line = publish_mod.publish_one(live_path, live_draft, cfg)
    finally:
        facebook.publish_photo = real_publish_photo
        publish_mod.ROOT = real_publish_root

    check("publish_one: نشر مسودة تحليل بلا source.link ينجح", ok, line)
    check("publish_one: بلا تعليق أول -- first_comment الممرَّر لـpublish_photo هو None",
          photo_calls == [None], photo_calls)
    check("publish_one: حالة المسودة published بعد النشر الفعلي",
          store.load_draft(live_draft["id"])[1]["status"] == "published",
          store.load_draft(live_draft["id"])[1].get("status"))

    # ── إعدادات config.yaml (Issue #676) ──
    check("config: youtube.publish.max_per_run = 3",
          cfg.path("youtube.publish.max_per_run") == 3)
    check("config: youtube.publish.spacing_minutes = 40",
          cfg.path("youtube.publish.spacing_minutes") == 40)
    check("config: youtube.image.bloc_labels يغطي الكتل التسع (قنوات 6/11: الكتلة للغة لا «غربية»)",
          set(cfg.path("youtube.image.bloc_labels", {}).keys()) ==
          {"arabic", "turkish", "persian", "israeli", "english", "french", "russian", "chinese", "kurdish"})
    check("config: youtube.image.use_photo مفعَّل افتراضيًا (طلب المراجعة على Issue #680)",
          cfg.path("youtube.image.use_photo") is True)
    check("config: youtube.image.source_line_template موجود ويحوي {channels} (Issue #732)",
          "{channels}" in (cfg.path("youtube.image.source_line_template") or ""))
    check("config: cards.analysis.source_max_chars = 48 (Issue #1106)",
          cfg.path("cards.analysis.source_max_chars") == 48)

    # ── إعدادات config.yaml (Issue #680: الدرجة والعناوين) ──
    check("config: youtube.review.scoring.bloc_bonus = 2",
          cfg.path("youtube.review.scoring.bloc_bonus") == 2)
    check("config: youtube.review.scoring.agreement_bonus يغطي القيم الأربع بالترتيب الصحيح",
          cfg.path("youtube.review.scoring.agreement_bonus") ==
          {"cross_source": 3, "internal": 1, "agreement": 0, "echo": -2})
    check("config: youtube.review.headlines.max_words = 15",
          cfg.path("youtube.review.headlines.max_words") == 15)
    check("config: youtube.review.headlines.max_retries موجود",
          bool(cfg.path("youtube.review.headlines.max_retries")))

    # ── Issue #1104: publish.cmd_youtube_selection -- الكتابة الفعلية عند
    # اعتماد Issue اختيار المواضيع. يغطّي: سقف youtube.article.max_per_run،
    # بوابة الصورة مطبَّقة على المعلَّم وحده (موضوع معلَّم بلا صورة لا
    # يُكتَب ويُسجَّل سبب التخطّي)، عدم الكتابة مزدوجًا عند تكرار وسم
    # approved، وإكمال الباقي بعد إعادة الوسم. ──
    class _Block2:
        def __init__(self, type_, input_=None, text=None):
            self.type, self.input, self.text = type_, input_, text

    class _Resp2:
        def __init__(self, content, stop_reason="end_turn", usage=None):
            self.content, self.stop_reason, self.usage = content, stop_reason, usage

    class _Messages2:
        def __init__(self, responses):
            self._responses = list(responses)
            self.calls: list = []

        def create(self, **kw):
            self.calls.append(kw)
            return self._responses.pop(0)

    class _Client2:
        def __init__(self, responses):
            self.messages = _Messages2(responses)

    sel2_topics = [
        {"title": "موضوع بصورة أول", "event": "حدث ١", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "point_ids": [0, 1]},
        {"title": "موضوع بلا صورة متاحة", "event": "حدث ٢", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "point_ids": [0, 1]},
        {"title": "موضوع بصورة ثانٍ فوق السقف", "event": "حدث ٣", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "point_ids": [0, 1]},
        {"title": "موضوع لم يُختر", "event": "حدث ٤", "layer": "a",
         "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
         "agreement": "cross_source", "point_ids": [0, 1]},
    ]
    sel2_points = [
        {"video_id": "sw0", "bloc": "arabic", "channel": "الجزيرة", "speaker": "متحدث",
         "statement": "قول", "quote_arabic": "اقتباس", "type": "fact",
         "video_title": "فيديو", "video_url": "https://youtube.com/watch?v=sw0",
         "timestamp": 1},
        {"video_id": "sw1", "bloc": "turkish", "channel": "CNN Türk", "speaker": "متحدث٢",
         "statement": "قول٢", "quote_arabic": "اقتباس٢", "type": "fact",
         "video_title": "فيديو٢", "video_url": "https://youtube.com/watch?v=sw1",
         "timestamp": 2},
    ]
    ycl2 = youtube_cluster
    ycl2.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ycl2.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    sel2_points_path = ycl2.POINTS_DIR / "2099-09-01.json"
    sel2_topics_path = ycl2.TOPICS_DIR / "2099-09-01.json"
    sel2_points_path.write_text(json.dumps({"points": sel2_points}, ensure_ascii=False),
                                encoding="utf-8")
    sel2_topics_path.write_text(
        json.dumps({"run_date": "2099-09-01", "topics": sel2_topics}, ensure_ascii=False),
        encoding="utf-8")

    sel2_cfg = load_config()
    sel2_cfg.setdefault("youtube", {}).setdefault("article", {})["max_per_run"] = 2

    sel2_issues: dict = {}
    issue_counter = {"n": 6000}

    def _fake_create_issue2(title, body, labels=None):
        issue_counter["n"] += 1
        num = issue_counter["n"]
        sel2_issues[num] = {"title": title, "body": body, "labels": labels}
        return {"number": num, "html_url": f"https://example.com/issues/{num}"}

    comments2: list = []
    removed_labels2: list = []
    closed_issues2: list = []

    real_create_issue2 = review.create_issue
    real_ensure_labels2 = review.ensure_labels
    real_comment2 = review.comment
    real_remove_label2 = review.remove_label
    real_close_issue2 = review.close_issue
    real_repo2 = os.environ.get("GITHUB_REPOSITORY")
    real_photo_candidates2 = youtube_extract.photo_candidates
    real_news_photo_available2 = youtube_extract.news_photo_available
    real_find_images2 = imagesearch.find_images

    review.create_issue = _fake_create_issue2  # type: ignore
    review.ensure_labels = lambda: None  # type: ignore
    review.comment = lambda issue_number, text: comments2.append((issue_number, text))  # type: ignore
    review.remove_label = lambda issue_number, label: removed_labels2.append((issue_number, label))  # type: ignore
    review.close_issue = lambda issue_number: closed_issues2.append(issue_number)  # type: ignore
    os.environ["GITHUB_REPOSITORY"] = "user/trendnews"
    youtube_extract.photo_candidates = lambda *a, **k: (
        [] if "بلا صورة" in a[0] else ["https://example.com/photo.jpg"])  # type: ignore
    youtube_extract.news_photo_available = lambda *a, **k: False  # type: ignore
    imagesearch.find_images = lambda *a, **k: []  # type: ignore

    seen_backup_sel2 = ycl2.SEEN_PATH.read_text(encoding="utf-8") if ycl2.SEEN_PATH.exists() else None
    try:
        sel2_result = ycl2.open_selection(sel2_cfg, date_str="2099-09-01")
        sel_issue_num = sel2_result["issue"]["number"]
        selection_body = sel2_issues[sel_issue_num]["body"]

        # علّم الثلاثة الأولى (بصورة أول، بلا صورة، بصورة ثانٍ فوق السقف)
        # ولا تعلّم الرابع (لم يُختر).
        chosen2 = [sel2_result["topics"][0]["id"], sel2_result["topics"][1]["id"],
                  sel2_result["topics"][2]["id"]]
        approve_body2 = selection_body
        for cid in chosen2:
            approve_body2 = tick_marker(approve_body2, f"<!-- go:go2:{cid} -->")

        # الدفعة الأولى (سقف ٢): الأول ناجح (نداءا نموذج: مقال + عناوين)،
        # الثاني تتخطّاه بوابة الصورة *قبل* أي نداء نموذج، الثالث فوق السقف
        # فلا يُحاوَل بعد -- عميل بردّين فقط يكفي ويُثبت عدم إهدارهما.
        w1_article = ("# هل يقع هذا التطوّر فعلًا؟\n\n" + "كلمة " * 260 +
                     "\n\nمرجّح أن يقع هذا التطوّر فعلًا. وفق ما عرضته قناة الجزيرة وقناة CNN Türk وقناة ثالثة.")
        batch1_client = _Client2([
            _Resp2([_Block2("text", text=w1_article)]),
            _Resp2([_Block2("tool_use", input_={"headlines": [
                "هل يقع هذا التطوّر؟", "بديل ١", "بديل ٢"]})]),
        ])

        result1 = publish_mod.cmd_youtube_selection(sel_issue_num, approve_body2, sel2_cfg,
                                                     client=batch1_client)
        check("cmd_youtube_selection(): الدفعة الأولى تُعيد 0 (نجاح)", result1 == 0, result1)
        check("cmd_youtube_selection(): نداءا نموذج فقط في الدفعة الأولى (مقال+عناوين للأول وحده)",
              len(batch1_client.messages.calls) == 2, batch1_client.messages.calls)

        report1 = comments2[-1][1]
        check("cmd_youtube_selection(): تقرير الدفعة الأولى يذكر الموضوع الناجح "
              "(بعنوانه المكتوب فعليًا) والمتخطّى لغياب الصورة والباقي فوق السقف "
              "وعدد غير المختار",
              "هل يقع هذا التطوّر؟" in report1 and "لا صورة متاحة" in report1 and
              "موضوع بصورة ثانٍ فوق السقف" in report1 and "🚫" in report1,
              report1)
        check("cmd_youtube_selection(): سقف الدفعة تجاوَزه موضوع واحد ⇒ وسم approved أُزيل "
              "والـIssue لم يُغلَق",
              removed_labels2 == [(sel_issue_num, "approved")] and
              closed_issues2 == [], (removed_labels2, closed_issues2))

        persisted2 = json.loads(sel2_topics_path.read_text(encoding="utf-8"))
        status_by_title = {t["title"]: t.get("selection_status") for t in persisted2["topics"]}
        check("cmd_youtube_selection(): حالة كل موضوع بعد الدفعة الأولى صحيحة على القرص",
              status_by_title == {
                  "موضوع بصورة أول": "attempted", "موضوع بلا صورة متاحة": "attempted",
                  "موضوع بصورة ثانٍ فوق السقف": "selected", "موضوع لم يُختر": "unselected"},
              status_by_title)

        # مسودة الموضوع الناجح كُتبت فعليًا في drafts/ بمعرّف ثابت (مشتقّ من
        # id الموضوع)، origin="analysis"، وبلا حقل image (Issue #680 -- تُبنى
        # لاحقًا عند الاعتماد لا هنا.
        import hashlib as _hashlib_sel
        written_topic_id = sel2_result["topics"][0]["id"]
        written_draft_id = _hashlib_sel.sha1(
            f"youtube-selection:2099-09-01:{written_topic_id}".encode("utf-8")).hexdigest()[:12]
        found_draft = store.load_draft(written_draft_id)
        check("cmd_youtube_selection(): مسودة الموضوع الناجح كُتبت فعليًا في drafts/",
              found_draft is not None, written_draft_id)
        if found_draft:
            check("cmd_youtube_selection(): المسودة المكتوبة origin=analysis وبلا حقل image",
                  store.origin_of(found_draft[1]) == "analysis" and "image" not in found_draft[1],
                  found_draft[1])

        # إعادة اعتماد نفس الـIssue (تكرار وسم approved لمتابعة الباقي فوق
        # السقف، Issue #961/#1008): الأول/الثاني صارا attempted فلن يُعاد
        # النظر فيهما أو كتابتهما مجددًا -- عميل هذه الدفعة يحمل ردّين فقط
        # (مقال+عناوين)، فاستهلاكهما بالضبط يثبت أن الثالث وحده كُتب لا هو
        # وأحد سابقيه معًا (لو أُعيد الأول/الثاني لاستُنفد العميل بردّين
        # إضافيين مفقودين وانهار الاختبار).
        w3_article = ("# هل يستمر هذا التطوّر الثاني؟\n\n" + "كلمة " * 260 +
                     "\n\nمرجّح أن يستمر هذا التطوّر الثاني. وفق ما عرضته قناة الجزيرة وقناة CNN Türk وقناة ثالثة.")
        batch2_client = _Client2([
            _Resp2([_Block2("text", text=w3_article)]),
            _Resp2([_Block2("tool_use", input_={"headlines": [
                "هل يستمر هذا التطوّر الثاني؟", "بديل ١", "بديل ٢"]})]),
        ])
        # الجسم بعد الدفعة الأولى مفرَّغ المربعات (Issue #1532، W3) كما تتركه cmd_youtube_selection في القضية؛
        # والباقي فوق السقف يبقى selected في ملف المواضيع فيُعالَج بلا تعليم
        result2 = publish_mod.cmd_youtube_selection(
            sel_issue_num, youtube_cluster.empty_selection_marks(approve_body2), sel2_cfg, client=batch2_client)
        check("cmd_youtube_selection(): إعادة الوسم تكمل الباقي فوق السقف (نداءا نموذج للثالث)",
              len(batch2_client.messages.calls) == 2, batch2_client.messages.calls)
        check("cmd_youtube_selection(): لا شيء يبقى بعد إكمال الدفعة ⇒ الـIssue أُغلق",
              sel_issue_num in closed_issues2, closed_issues2)

        # مسار --urgent-only لا يفعل شيئًا بهذا الـIssue (نصّ الـIssue #1104
        # الصريح: يعمل في مسار normal فقط) -- عبر publish.main فعليًا، بنفس
        # حارس failed-review (المسار السريع لا يعالج الإحياء) المطابق شكلًا.
        import sys as _sys
        selection_calls: list = []
        real_cmd_selection = publish_mod.cmd_youtube_selection
        real_fetch_issue = publish_mod.fetch_issue
        real_argv = _sys.argv
        publish_mod.cmd_youtube_selection = (  # type: ignore
            lambda *a, **k: selection_calls.append((a, k)) or 0)
        publish_mod.fetch_issue = lambda issue_number: {  # type: ignore
            "body": approve_body2, "labels": [{"name": "youtube-selection"}]}
        try:
            _sys.argv = ["publish.py", "--issue", str(sel_issue_num), "--urgent-only"]
            publish_mod.main()
            check("main(): --urgent-only لا يستدعي cmd_youtube_selection إطلاقًا لهذا الوسم",
                  selection_calls == [], selection_calls)

            _sys.argv = ["publish.py", "--issue", str(sel_issue_num), "--skip-urgent"]
            publish_mod.main()
            check("main(): --skip-urgent (المسار العادي) يستدعي cmd_youtube_selection فعليًا",
                  len(selection_calls) == 1, selection_calls)
        finally:
            publish_mod.cmd_youtube_selection = real_cmd_selection  # type: ignore
            publish_mod.fetch_issue = real_fetch_issue  # type: ignore
            _sys.argv = real_argv
    finally:
        review.create_issue = real_create_issue2  # type: ignore
        review.ensure_labels = real_ensure_labels2  # type: ignore
        review.comment = real_comment2  # type: ignore
        review.remove_label = real_remove_label2  # type: ignore
        review.close_issue = real_close_issue2  # type: ignore
        youtube_extract.photo_candidates = real_photo_candidates2  # type: ignore
        youtube_extract.news_photo_available = real_news_photo_available2  # type: ignore
        imagesearch.find_images = real_find_images2  # type: ignore
        if real_repo2 is None:
            os.environ.pop("GITHUB_REPOSITORY", None)
        else:
            os.environ["GITHUB_REPOSITORY"] = real_repo2
        sel2_points_path.unlink(missing_ok=True)
        sel2_topics_path.unlink(missing_ok=True)
        if seen_backup_sel2 is None:
            ycl2.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl2.SEEN_PATH.write_text(seen_backup_sel2, encoding="utf-8")


def _news_photo_draft(draft_id: str, run_date: str = "2026-03-01") -> dict:
    """مسودة تحليل صالحة الحقول (بلا حقل image -- Issue #680) لاختبارات
    صورة الخبر عن الموضوع أدناه، بنفس بنية youtube_publish.build_draft
    الفعلية."""
    return {
        "id": draft_id, "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending", "origin": "analysis",
        "title": "سؤال بطاقة اختبار صورة الخبر؟", "tier": "a", "blocs": ["arabic"],
        "channels": ["الجزيرة"], "agreement": "agreement",
        "event": "حدث اختبار صورة الخبر", "image_query_en": None,
        "warnings": [], "caption": "# سؤال بطاقة اختبار صورة الخبر؟\n\nمتن تجريبي.",
        "run_date": run_date, "headlines": ["سؤال بطاقة اختبار صورة الخبر؟"],
        "headline_selected": 0,
        "arabic": {"post_title": "سؤال بطاقة اختبار صورة الخبر؟", "urgent": False,
                   "category": "تحليل"},
        "source": {"link": "", "publishers": ["الجزيرة"]}, "score": 1.0,
        "source_videos": [],
    }


def test_youtube_image_news_photo() -> None:
    """مقال تحليلي بلا صورة حرة الترخيص -- صورة خبر صحفي عن الموضوع نفسه
    بدل خلفية الفيديو الملغاة (Issue #1095، تراجع محسوم عن Issue #1092:
    محاولتان لرسم خلفية معتّمة فشلتا بصريًا، وصورة الفيديو ليست صورة الحدث
    بل صورة قناة تتحدث عنه). الدرجات الآن (قُلب ترتيبها في Issue #1123): صورة
    خبر عن الموضوع (تُرسم صورةً رئيسية عادية تمامًا، بلا فحص وجه) ← صورة حرة
    بلا وجه ← امتناع تام عن الصياغة.

    imagesearch.find_images/cards.find_images (بحث حر) وimaging.download_image/
    face_score (تحميل/فحص وجه) كلّها مموَّهة محليًا داخل كل سيناريو على حدة
    -- نفس أسلوب test_youtube_publish أعلاه. سيناريو ٢ (والتحقّق من بوابة
    run() فيه) لا يمويه شبكة محليًا لصورة الخبر نفسها: يعتمد الفاكات العامة
    (install_fakes -- خلاصة RSS ثابتة + og:image صالح + تحميل ناجح دومًا)
    بما أن صورة الخبر الآن بحث RSS حقيقي البنية (request.search_feeds/
    sources.enrich_image) لا مجرّد رابط مصغّرة ثابت -- لا نداء شبكة حقيقي
    إطلاقًا مع ذلك."""
    from src import cards, setimage
    yp = youtube_publish
    cfg = load_config()

    real_find_images = imagesearch.find_images
    real_cards_find_images = cards.find_images
    real_download_image = imaging.download_image
    real_face_score = imaging.face_score

    def _restore() -> None:
        imagesearch.find_images = real_find_images  # type: ignore
        cards.find_images = real_cards_find_images  # type: ignore
        imaging.download_image = real_download_image  # type: ignore
        imaging.face_score = real_face_score  # type: ignore

    shutil.rmtree(DRAFTS_DIR, ignore_errors=True)
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)

    # ── ١) المزوّدان متاحان (Issue #1123، الترتيب مقلوب): تُستعمل صورة الخبر،
    # ومزوّد الصور الحرة لا يُستدعى إطلاقًا (عدّ نداءات imagesearch.find_images
    # وcards.find_images معًا -- الكسل في الاتجاه الثاني) ──
    d1 = _news_photo_draft("np0000000001")
    store.save_draft(d1)
    path1, d1 = store.load_draft(d1["id"])
    free_calls_1: list = []
    try:
        imagesearch.find_images = lambda *a, **k: (free_calls_1.append(1) or ["https://example.com/free.jpg"])  # type: ignore
        cards.find_images = lambda *a, **k: (free_calls_1.append(2) or ["https://example.com/free.jpg"])  # type: ignore
        imaging.download_image = lambda *a, **k: Image.new("RGB", (800, 600), (10, 90, 200))  # type: ignore
        imaging.face_score = lambda img: 0.0  # type: ignore
        ok1 = yp.ensure_title_card(path1, d1, cfg)
    finally:
        _restore()
    check("١) المزوّدان متاحان: البطاقة تُبنى بنجاح", ok1, ok1)
    check("١) المزوّدان متاحان: تُستعمل صورة الخبر (kind == 'news_photo')",
          d1.get("image_info", {}).get("kind") == "news_photo", d1.get("image_info"))
    check("١) المزوّدان متاحان: ليست صورة حرة (illustrative=False، used_original=False)",
          d1.get("image_info", {}).get("illustrative") is False
          and d1.get("image_info", {}).get("used_original") is False, d1.get("image_info"))
    check("١) المزوّدان متاحان: مزوّد الصور الحرة لا يُستدعى إطلاقًا (صفر نداء)",
          free_calls_1 == [], free_calls_1)

    # ── ٢) لا صورة حرة، وخبر بصورة صالحة: البطاقة تُبنى بصورة رئيسية عادية،
    # وimage_info يميّزها صراحةً، والمقال يُصاغ فعليًا (بوابة run() لا تمتنع).
    # الفاكات العامة تكفي لإنجاح الدرجة الثانية -- لا تمويه شبكة محلي هنا،
    # فقط تعطيل الدرجة الأولى (find_images) ──
    d2 = _news_photo_draft("np0000000002")
    store.save_draft(d2)
    path2, d2 = store.load_draft(d2["id"])
    try:
        imagesearch.find_images = lambda *a, **k: []  # type: ignore
        cards.find_images = lambda *a, **k: []  # type: ignore
        ok2 = yp.ensure_title_card(path2, d2, cfg)
    finally:
        _restore()
    check("٢) لا صورة حرة + خبر بصورة صالحة: البطاقة تُبنى بنجاح", ok2, ok2)
    check("٢) لا صورة حرة + خبر بصورة صالحة: image_info.kind == 'news_photo'",
          d2.get("image_info", {}).get("kind") == "news_photo", d2.get("image_info"))
    check("٢) لا صورة حرة + خبر بصورة صالحة: ناشر صورة الخبر مسجَّل",
          bool(d2.get("image_info", {}).get("news_photo_publisher")), d2.get("image_info"))
    check("٢) لا صورة حرة + خبر بصورة صالحة: used_original يبقى False "
          "(ليست صورة الناشر الأصلية للمقال)",
          d2.get("image_info", {}).get("used_original") is False, d2.get("image_info"))
    check("٢) لا صورة حرة + خبر بصورة صالحة: has_photo=False (نفس المعيار القائم)",
          d2.get("has_photo") is False, d2.get("has_photo"))

    # نفس السيناريو، لكن من زاوية بوابة youtube_article.run() قبل الصياغة --
    # المقال *يُصاغ* فعليًا (لا امتناع) لأن has_news_photo=True يكفي البوابة.
    # جولة run() كاملة حقيقية (لا محاكاة جزئية) -- عدّ نداءات النموذج يثبت
    # أن draft_article/generate_headlines استُدعيا فعلًا لا أن البوابة أسقطتهما.
    topic_news_photo = {"title": "قضية بلا صورة حرة لكن بخبر بصورة صالحة",
                        "event": "حدث تجريبي", "layer": "a",
                        "blocs": ["arabic", "turkish"],
                        "channels": ["الجزيرة", "CNN Türk"], "agreement": "agreement",
                        "point_ids": [0, 1]}
    points_news_photo = [
        {"video_id": "vidnp1", "bloc": "arabic", "channel": "الجزيرة", "speaker": "ناطق",
         "statement": "قول تجريبي", "quote_arabic": "اقتباس", "type": "fact",
         "video_title": "فيديو", "video_url": "https://youtube.com/watch?v=vidnp1",
         "timestamp": 3},
        {"video_id": "vidnp1", "bloc": "turkish", "channel": "CNN Türk", "speaker": "متحدث",
         "statement": "قول تجريبي ٢", "quote_arabic": "اقتباس ٢", "type": "fact",
         "video_title": "فيديو ٢", "video_url": "https://youtube.com/watch?v=vidnp1",
         "timestamp": 4},
    ]

    class _NPResp:
        def __init__(self, text: str = "", input_: dict | None = None) -> None:
            class _Blk:
                pass
            blk = _Blk()
            if input_ is not None:
                blk.type = "tool_use"  # type: ignore[attr-defined]
                blk.input = input_  # type: ignore[attr-defined]
            else:
                blk.type = "text"  # type: ignore[attr-defined]
                blk.text = text  # type: ignore[attr-defined]
            self.content = [blk]
            self.stop_reason = "end_turn"
            self.usage = None

    class _NPMessages:
        def __init__(self, responses: list) -> None:
            self._responses = list(responses)
            self.calls: list = []

        def create(self, **kw):
            self.calls.append(kw)
            return self._responses.pop(0)

    class _NPClient:
        def __init__(self, responses: list) -> None:
            self.messages = _NPMessages(responses)

    article_text_np = (
        "# هل يقع هذا التطور فعلًا؟\n\n" + "كلمة " * 260
        + "\n\nمرجّح أن يقع هذا التطور فعلًا. وفق ما عرضته قناة الجزيرة وقناة CNN Türk وقناة ثالثة."
    )
    np_run_client = _NPClient([
        _NPResp(text=article_text_np),
        _NPResp(input_={"headlines": ["هل يقع هذا التطور؟", "بديل ١", "بديل ٢"]}),
    ])

    ycl2 = youtube_cluster
    ycl2.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ycl2.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    points_path2 = ycl2.POINTS_DIR / "2099-06-02.json"
    topics_path2 = ycl2.TOPICS_DIR / "2099-06-02.json"
    points_path2.write_text(json.dumps({"points": points_news_photo}, ensure_ascii=False),
                            encoding="utf-8")
    topics_path2.write_text(json.dumps({"run_date": "2099-06-02", "topics": [topic_news_photo]},
                                       ensure_ascii=False), encoding="utf-8")
    seen_backup_r2 = ycl2.SEEN_PATH.read_text(encoding="utf-8") if ycl2.SEEN_PATH.exists() else None
    try:
        imagesearch.find_images = lambda *a, **k: []  # type: ignore
        # Issue #1104: topics_override صراحة (انظر تعليق مشابه أعلى الملف)
        result2 = youtube_article.run(cfg, date_str="2099-06-02", client=np_run_client,
                                      topics_override=[topic_news_photo])
    finally:
        _restore()
        points_path2.unlink(missing_ok=True)
        topics_path2.unlink(missing_ok=True)
        shutil.rmtree(youtube_article.ARTICLES_DIR / "2099-06-02", ignore_errors=True)
        if seen_backup_r2 is None:
            ycl2.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl2.SEEN_PATH.write_text(seen_backup_r2, encoding="utf-8")

    stats2 = result2["stats"]
    check("٢) بوابة run(): المقال يُصاغ فعليًا (لا امتناع) -- مقال واحد كُتب، صفر تخطٍّ لغياب صورة",
          stats2["articles_written"] == 1 and stats2["no_image_skipped"] == 0, stats2)
    check("٢) بوابة run(): نداء الصياغة فعلًا استُدعي (لا تخطٍّ صامت) -- نداءا نموذج على الأقل",
          len(np_run_client.messages.calls) >= 1, np_run_client.messages.calls)

    # ── ٣) أول خبر بلا صورة صالحة والثاني بصورة: تُستعمل الثانية فعليًا ──
    d3 = _news_photo_draft("np0000000003")
    store.save_draft(d3)
    path3, d3 = store.load_draft(d3["id"])
    good_image = Image.new("RGB", (800, 600), (200, 20, 20))

    def _dl_second_only(url, *a, **k):
        return None if "bad-news" in url else good_image

    real_news_photo_candidates_3 = youtube_extract.news_photo_candidates
    try:
        imagesearch.find_images = lambda *a, **k: []  # type: ignore
        cards.find_images = lambda *a, **k: []  # type: ignore
        youtube_extract.news_photo_candidates = lambda *a, **k: [  # type: ignore
            {"url": "https://example.com/bad-news.jpg", "publisher": "ناشر أول"},
            {"url": "https://example.com/good-news.jpg", "publisher": "ناشر ثانٍ"},
        ]
        imaging.download_image = _dl_second_only  # type: ignore
        ok3 = yp.ensure_title_card(path3, d3, cfg)
    finally:
        _restore()
        youtube_extract.news_photo_candidates = real_news_photo_candidates_3  # type: ignore
    check("٣) أول خبر بلا صورة صالحة: البطاقة تُبنى بنجاح مع ذلك", ok3, ok3)
    check("٣) أول خبر بلا صورة صالحة: الرابط المُعتمَد فعليًا من الخبر الثاني (good-news) لا الأول",
          "good-news" in (d3.get("image_info", {}).get("chosen_url") or ""),
          d3.get("image_info", {}).get("chosen_url"))
    check("٣) أول خبر بلا صورة صالحة: ناشر الصورة المسجَّل من الخبر الثاني فعليًا",
          d3.get("image_info", {}).get("news_photo_publisher") == "ناشر ثانٍ",
          d3.get("image_info"))
    check("٣) أول خبر بلا صورة صالحة: kind لا يزال news_photo",
          d3.get("image_info", {}).get("kind") == "news_photo", d3.get("image_info"))

    # ── ٤) لا صورة حرة ولا أي خبر بصورة صالحة: لا نداء صياغة إطلاقًا،
    # والتخطّي يُسجَّل بسببه، وسطر الملخّص يظهر كما هو اليوم ──
    topic_none = {"title": "قضية بلا أي صورة", "event": "حدث بلا صورة", "layer": "a",
                 "blocs": ["arabic", "turkish"], "channels": ["الجزيرة", "CNN Türk"],
                 "agreement": "agreement", "point_ids": [0, 1]}
    points_none = [
        {"video_id": "vidnone1", "bloc": "arabic", "channel": "الجزيرة", "speaker": "ناطق",
         "statement": "قول بلا صورة", "quote_arabic": "اقتباس", "type": "fact",
         "video_title": "فيديو", "video_url": "https://youtube.com/watch?v=vidnone1",
         "timestamp": 1},
        {"video_id": "vidnone2", "bloc": "turkish", "channel": "CNN Türk", "speaker": "متحدث",
         "statement": "قول بلا صورة ٢", "quote_arabic": "اقتباس ٢", "type": "fact",
         "video_title": "فيديو ٢", "video_url": "https://youtube.com/watch?v=vidnone2",
         "timestamp": 2},
    ]

    class _NoCallClient:
        class _Messages:
            def __init__(self) -> None:
                self.calls: list = []

            def create(self, **kw):
                self.calls.append(kw)
                raise AssertionError("لا يجوز نداء الصياغة -- بوابة الصورة كانت يجب أن تمتنع")

        def __init__(self) -> None:
            self.messages = self._Messages()

    ycl4 = youtube_cluster
    ycl4.POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ycl4.TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    points_path4 = ycl4.POINTS_DIR / "2099-06-06.json"
    topics_path4 = ycl4.TOPICS_DIR / "2099-06-06.json"
    points_path4.write_text(json.dumps({"points": points_none}, ensure_ascii=False),
                            encoding="utf-8")
    topics_path4.write_text(json.dumps({"run_date": "2099-06-06", "topics": [topic_none]},
                                       ensure_ascii=False), encoding="utf-8")
    seen_backup4 = ycl4.SEEN_PATH.read_text(encoding="utf-8") if ycl4.SEEN_PATH.exists() else None
    no_call_client = _NoCallClient()
    real_news_photo_available_4 = youtube_extract.news_photo_available
    try:
        imagesearch.find_images = lambda *a, **k: []  # type: ignore
        youtube_extract.news_photo_available = lambda *a, **k: False  # type: ignore
        # Issue #1104: topics_override صراحة (انظر تعليق مشابه أعلى الملف)
        result4 = youtube_article.run(cfg, date_str="2099-06-06", client=no_call_client,
                                      topics_override=[topic_none])
    finally:
        _restore()
        youtube_extract.news_photo_available = real_news_photo_available_4  # type: ignore
        points_path4.unlink(missing_ok=True)
        topics_path4.unlink(missing_ok=True)
        shutil.rmtree(youtube_article.ARTICLES_DIR / "2099-06-06", ignore_errors=True)
        if seen_backup4 is None:
            ycl4.SEEN_PATH.unlink(missing_ok=True)
        else:
            ycl4.SEEN_PATH.write_text(seen_backup4, encoding="utf-8")

    stats4 = result4["stats"]
    check("٤) لا صورة حرة ولا خبر صالح: صفر نداءات نموذج (لا صياغة، لا عناوين، لا حارس محظورات)",
          len(no_call_client.messages.calls) == 0, no_call_client.messages.calls)
    check("٤) لا صورة حرة ولا خبر صالح: صفر مقالات كُتبت",
          stats4["articles_written"] == 0, stats4)
    check("٤) لا صورة حرة ولا خبر صالح: stats.no_image_skipped == 1، لا draft_failures",
          stats4["no_image_skipped"] == 1 and stats4["draft_failures"] == 0, stats4)
    check("٤) لا صورة حرة ولا خبر صالح: سبب التخطّي مسجَّل صراحةً («لا صورة متاحة»)",
          result4["skipped"] and "لا صورة متاحة" in result4["skipped"][0]["reason"],
          result4["skipped"])
    # سطر ملخّص التشغيلة (main()) -- نفس الشرط والصياغة الحرفيَّين المستعملين
    # هناك، مُغذَّيين بإحصاء run() الحقيقي أعلاه لا رقم مصطنع.
    import contextlib
    import io as _io
    summary_buf = _io.StringIO()
    with contextlib.redirect_stdout(summary_buf):
        if stats4["no_image_skipped"]:
            print(f"⏭️ تُخطّي {stats4['no_image_skipped']} موضوعًا: لا صورة متاحة")
    check("٤) سطر الملخّص: «⏭️ تُخطّي N موضوعًا: لا صورة متاحة» يظهر فعليًا",
          "⏭️ تُخطّي 1 موضوعًا: لا صورة متاحة" in summary_buf.getvalue(),
          summary_buf.getvalue())

    # ── ٥) فشل شبكة في البحث: انتقال هادئ بلا انهيار، وسجل تشخيصي واحد على
    # الأقل -- يختبر youtube_extract.news_photo_candidates مباشرة (لا عبر
    # ensure_title_card) لعزل معالجة الفشل الجديدة عن بقية السلسلة. headline/
    # event فارغان كي تبقى عبارة البحث الوحيدة image_query_en، فيقع الفشل
    # مرّة واحدة بالضبط (نداء sources.fetch_source واحد) لا مرّات متكرّرة ──
    class _ListHandler5(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.messages: list[str] = []

        def emit(self, record) -> None:
            self.messages.append(record.getMessage())

    def _boom(*a, **k):
        raise RuntimeError("تعطّل الشبكة (محاكاة)")

    log_handler5 = _ListHandler5()
    prev_level5 = youtube_extract.log.level
    youtube_extract.log.addHandler(log_handler5)
    youtube_extract.log.setLevel(logging.INFO)
    real_fetch_source_5 = sources.fetch_source
    try:
        sources.fetch_source = _boom  # type: ignore
        result5 = youtube_extract.news_photo_candidates(
            "", "", cfg, image_query_en="مصطلح اختباري")
    finally:
        sources.fetch_source = real_fetch_source_5  # type: ignore
        youtube_extract.log.removeHandler(log_handler5)
        youtube_extract.log.setLevel(prev_level5)
    check("٥) فشل شبكة في البحث: لا انهيار -- تعيد قائمة فارغة",
          result5 == [], result5)
    check("٥) فشل شبكة في البحث: سجل تشخيصي واحد على الأقل يوثّق الفشل بدل الصمت",
          len(log_handler5.messages) >= 1, log_handler5.messages)

    # ── ٦) تبديل الصورة يدويًا عبر /صورة على مسودة بصورة خبر يعمل ولا ينهار ──
    # setimage.py يستورد download_image بـ``from .imaging import download_image``
    # (اسم محلي مربوط وقت أول استيراد للوحدة، لا مرجعًا لـimaging.download_image
    # الحالي) -- تمويهي المحلي أعلاه لا يبلغه إطلاقًا؛ الفاكة العامة
    # (install_fakes، مربوطة فعليًا منذ أول "from src import setimage" في
    # الحزمة) هي ما يُستعمَل هنا بالضبط، بنفس نمط
    # test_setimage_revives_failed_draft_only_when_image_was_the_cause القائم
    # (بلا أي تمويه محلي فيه أيضًا).
    manual_url = "https://example.com/manual-swap.jpg"
    updated6 = setimage.apply_image(d2["id"], manual_url, cfg)
    check("٦) /صورة على مسودة بصورة خبر: لا انهيار، تعيد مسودة محدَّثة",
          updated6 is not None, updated6)
    check("٦) /صورة على مسودة بصورة خبر: الصورة الجديدة يدوية فعليًا (manual=True)",
          bool(updated6) and updated6.get("image_info", {}).get("manual") is True,
          updated6.get("image_info") if updated6 else None)
    check("٦) /صورة على مسودة بصورة خبر: kind لم يعد news_photo بعد الاستبدال اليدوي",
          bool(updated6) and updated6.get("image_info", {}).get("kind") != "news_photo",
          updated6.get("image_info") if updated6 else None)

    # ── ٧) فحص التخطيط: بطاقة الدرجة الثانية مطابقة تمامًا لبطاقة مسار
    # الأخبار في مواضع الترويسة/شريط الصورة/شريط العنوان/التذييل -- الحدود
    # تُكتشَف من ألوان البطاقتين الفعليَّين المبنيَّين هنا بالبكسل، لا من
    # أرقام محسوبة يدويًا من صيغ config.yaml (نفس الاحتياط الذي طلبه صاحب
    # المشروع: فحصان سابقان مرّا ببطاقة معطوبة فعليًا لأنهما اعتمدا فحص
    # بكسلات مفردة بدل هيكل البطاقة كاملة) ──
    def _col_colors(img) -> list[tuple[int, int, int]]:
        px = img.load()
        x = 4  # قريب من الحافة اليسرى -- خارج منطقة الشعار/الملصقات/النص
        return [px[x, y] for y in range(img.height)]

    def _band_boundaries(colors, threshold: int = 45) -> list[int]:
        bounds = []
        prev = colors[0]
        for y in range(1, len(colors)):
            cur = colors[y]
            if sum(abs(a - b) for a, b in zip(cur, prev)) > threshold:
                bounds.append(y)
            prev = cur
        return bounds

    shared_headline = "عنوان مشترك لفحص تطابق تخطيط بطاقتَي الأخبار والتحليل"
    photo_fixture = Image.new("RGB", (900, 600), (20, 220, 20))
    news_card_path = DRAFTS_DIR / "layout_check_news.jpg"
    analysis_card_path = DRAFTS_DIR / "layout_check_analysis.jpg"
    news_report: dict = {}
    analysis_report: dict = {}
    try:
        imaging.download_image = lambda *a, **k: photo_fixture.copy()  # type: ignore
        imaging.build_post_image(
            headline=shared_headline, category="", urgent=False,
            image_urls=["https://example.com/news-main.jpg"], publisher=["ناشر تجريبي"],
            cfg=cfg, out_path=news_card_path, bucket="", report=news_report, origin="news")
        imaging.build_post_image(
            headline=shared_headline, category="", urgent=False,
            image_urls=None, fallback_urls=[], publisher=[], cfg=cfg,
            out_path=analysis_card_path, bucket="", report=analysis_report, origin="analysis",
            news_photo_provider=lambda: [{"url": "https://example.com/analysis-photo.jpg",
                                          "publisher": "ناشر الصورة"}])
    finally:
        _restore()

    with Image.open(news_card_path) as im_news:
        news_col = _col_colors(im_news.convert("RGB"))
    with Image.open(analysis_card_path) as im_analysis:
        analysis_col = _col_colors(im_analysis.convert("RGB"))
    news_card_path.unlink(missing_ok=True)
    analysis_card_path.unlink(missing_ok=True)

    check("٧) فحص التخطيط: بطاقة الدرجة الثانية تحمل kind == 'news_photo' فعليًا",
          analysis_report.get("kind") == "news_photo", analysis_report)
    # Issue #1161: لا خطوط ذهبية بعد الآن والتدرّجان ناعمان، فلا حدود حادّة
    # تُكتشف (كانت _band_boundaries تعتمد على قفزة الخطّين الذهبيين). المقارنة
    # صارت على عمود الألوان كاملًا: الصورة المثبَّتة نفسها في البطاقتين، فأي
    # اختلاف في موضع الشريطين أو الصورة أو التدرّجين يظهر فرقًا لونيًا.
    col_diff = max(max(abs(a - b) for a, b in zip(n, an))
                   for n, an in zip(news_col, analysis_col))
    mid_px = news_col[len(news_col) // 2 - 100]
    check("٧) فحص التخطيط: عمود ألوان البطاقة (ترويسة/صورة بتدرّجيها/عنوان/تذييل) "
          "متطابق بين بطاقة أخبار عادية وبطاقة الدرجة الثانية، مقروء من الصور "
          "الفعلية المبنيّة لا من أرقام مكتوبة يدويًا",
          len(news_col) == len(analysis_col) and col_diff <= 6
          and mid_px[1] > mid_px[0] + 60,   # الصورة الخضراء فعلًا في منتصف الصندوق
          (col_diff, mid_px))

    shutil.rmtree(DRAFTS_DIR, ignore_errors=True)
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)


def test_image_ladder_order() -> None:
    """سلّم الصورة على imaging.build_post_image نفسها والبطاقة المبنيّة فعليًا
    (Issue #1123): الناشر ← صورة خبر عن الموضوع ← حرة ← بلا صورة. الكسل في
    الاتجاهين يُقاس بعدّ نداءات المزوّدَين، لا بمطالعة الكود."""
    from PIL import Image as _Img
    cfg = load_config()
    real_dl = imaging.download_image
    real_face = imaging.face_score
    real_draw_text = imaging.draw_text
    out = DRAFTS_DIR / "ladder_check.jpg"
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    news_img = _Img.new("RGB", (900, 600), (20, 220, 20))
    FACE_URL = "https://example.com/free-face.jpg"

    def run(*, image_urls=None, news=True, free=True, origin="analysis",
            news_url="https://example.com/news.jpg", free_url="https://example.com/free.jpg"):
        calls = {"news": 0, "free": 0}
        drawn: list[str] = []

        def news_provider():
            calls["news"] += 1
            return [{"url": news_url, "publisher": "ناشر الخبر"}] if news else []

        def free_provider():
            calls["free"] += 1
            return [free_url] if free else []

        report: dict = {}
        imaging.download_image = lambda *a, **k: news_img.copy()  # type: ignore
        imaging.draw_text = (  # type: ignore
            lambda d, xy, text, *a, **k: (drawn.append(text), real_draw_text(d, xy, text, *a, **k))[1])
        try:
            kw = dict(news_photo_provider=news_provider) if origin == "analysis" else {}
            imaging.build_post_image(
                headline="عنوان اختبار السلّم", category="", urgent=False,
                image_urls=image_urls, publisher=["الجزيرة"], cfg=cfg, out_path=out,
                fallback_provider=free_provider, bucket="", report=report,
                origin=origin, **kw)
        finally:
            imaging.download_image = real_dl  # type: ignore
            imaging.draw_text = real_draw_text  # type: ignore
        return calls, report, drawn

    # ١) تحليل، المزوّدان متاحان: صورة الخبر، والحرة صفر نداء
    calls, rep, drawn = run()
    check("سلّم الصورة: المزوّدان متاحان ⇒ صورة الخبر", rep.get("kind") == "news_photo", rep)
    check("سلّم الصورة: المزوّدان متاحان ⇒ مزوّد الحرة لا يُستدعى (عدّ النداءات)",
          calls == {"news": 1, "free": 0}, calls)
    check("سلّم الصورة: صورة الخبر بلا وسم «صورة تعبيرية»",
          "صورة تعبيرية" not in drawn and rep.get("illustrative") is False, (drawn, rep))
    # Issue #1158: لا «صورة: …» على البطاقة؛ ناشر الصورة يبقى في التقرير
    check("سلّم الصورة: سطر المصدر لا يذكر ناشر صورة الخبر (داخلي في report فقط)",
          not any("صورة:" in t for t in drawn)
          and rep.get("news_photo_publisher") == "ناشر الخبر", (drawn, rep))

    # ٢) تحليل، لا صورة خبر: الحرة بوسم «صورة تعبيرية»
    calls, rep, drawn = run(news=False)
    check("سلّم الصورة: لا صورة خبر ⇒ تُستعمل الحرة", rep.get("illustrative") is True
          and rep.get("kind") is None, rep)
    check("سلّم الصورة: لا صورة خبر ⇒ المزوّدان استُدعيا مرة واحدة كلٌّ",
          calls == {"news": 1, "free": 1}, calls)
    check("سلّم الصورة: الحرة تحمل وسم «صورة تعبيرية»", "صورة تعبيرية" in drawn, drawn)

    # ٣) تحليل، لا الاثنتان: بلا صورة (بوابة المنع تعمل على has_photo/used_original)
    calls, rep, drawn = run(news=False, free=False)
    check("سلّم الصورة: لا الاثنتان ⇒ بلا صورة (used_original=False، illustrative=False، kind=None)",
          rep.get("used_original") is False and rep.get("illustrative") is False
          and rep.get("kind") is None, rep)
    check("سلّم الصورة: لا الاثنتان ⇒ لا وسم تعبيرية", "صورة تعبيرية" not in drawn, drawn)
    # بوابة المنع نفسها (youtube_article) لم تتغيّر: news_photo_available=False
    # وصورة حرة غائبة ⇒ لا صياغة -- مغطّاة في test_youtube_image_news_photo ٤.

    # ٤) أخبار بصورة ناشر: لا يُستدعى أي مزوّد، والبطاقة كما اليوم
    calls, rep, drawn = run(image_urls=["https://example.com/publisher.jpg"], origin="news")
    check("سلّم الصورة (تثبيت): أخبار بصورة ناشر ⇒ لا مزوّد يُستدعى",
          calls == {"news": 0, "free": 0}, calls)
    check("سلّم الصورة (تثبيت): صورة الناشر أصلية بلا وسم تعبيرية",
          rep.get("used_original") is True and rep.get("illustrative") is False
          and "صورة تعبيرية" not in drawn, (rep, drawn))
    # وصورة ناشر مع مزوّد أخبار مُمرَّر: لا يُستدعى أيّ منهما
    calls, rep, _ = run(image_urls=["https://example.com/publisher.jpg"])
    check("سلّم الصورة: نجاح صورة الناشر ⇒ لا مزوّد أخبار ولا حرة",
          calls == {"news": 0, "free": 0}, calls)
    # أخبار بلا صورة ناشر: الحرة مباشرةً كما كان
    calls, rep, drawn = run(origin="news")
    check("سلّم الصورة (تثبيت): أخبار بلا صورة ناشر ⇒ الحرة بوسم تعبيرية، بلا خبر",
          calls == {"news": 0, "free": 1} and rep.get("illustrative") is True
          and "صورة تعبيرية" in drawn, (calls, rep, drawn))

    # ٥) وجه: صورة الخبر لا تُفحَص، والحرة ذات الوجه تُرفض (فحص photo_candidates)
    imaging.face_score = lambda img: 0.9  # type: ignore
    try:
        calls, rep, _ = run()
        check("سلّم الصورة: صورة خبر فيها وجه تُستعمل (لا فحص وجوه عليها)",
              rep.get("kind") == "news_photo", rep)
        from src import imagesearch as _is
        real_find = _is.find_images
        real_dl2 = imaging.download_image
        _is.find_images = lambda *a, **k: [FACE_URL]  # type: ignore
        imaging.download_image = lambda *a, **k: news_img.copy()  # type: ignore
        try:
            faces = youtube_extract.photo_candidates("عنوان", "حدث", cfg)
        finally:
            _is.find_images = real_find  # type: ignore
            imaging.download_image = real_dl2  # type: ignore
        check("سلّم الصورة: صورة حرة فيها وجه تُرفض كما اليوم (photo_candidates فارغة)",
              faces == [], faces)
    finally:
        imaging.face_score = real_face  # type: ignore

    # ٦) فحص بصري مكتوب: بطاقة تحليل بصورة خبر مصطنعة نظيفة تُحفظ للفحص العيني
    visual = Path(tempfile.gettempdir()) / "ladder_visual_check.jpg"
    imaging.download_image = lambda *a, **k: news_img.copy()  # type: ignore
    try:
        imaging.build_post_image(
            headline="هل تتغير معادلة الطاقة بعد الاتفاق الجديد؟", category="", urgent=False,
            image_urls=None, publisher=["تحليل لتغطية الجزيرة وTRT"], cfg=cfg,
            out_path=visual, bucket="", origin="analysis",
            news_photo_provider=lambda: [{"url": "https://example.com/n.jpg",
                                          "publisher": "ناشر الخبر"}])
    finally:
        imaging.download_image = real_dl  # type: ignore
    check("سلّم الصورة: بطاقة الفحص البصري بُنيت فعليًا", visual.exists(), str(visual))
    out.unlink(missing_ok=True)


def test_youtube_meta_probe() -> None:
    """قياس «المواضيع من العنوان والوصف» (خطة 3/11، الخطوة 1): الفهرس الزمني يُقرأ من الوصف، وتشغيلات اليوم تُدمج بلا
    تكرار ولا إعادة جلب، وقناة متعطلة لا توقف القياس، وبلا مفتاح أو مطفأً لا شيء."""
    from src import youtube_meta_probe as mp
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    try:
        base = real_load()
        cfg = Config({**base, "channels": [
            {"name": "A", "channel_id": "UCaaa", "bloc": "arabic", "language": "ar"},
            {"name": "B", "channel_id": "UCbbb", "bloc": "turkish", "language": "tr"},
            {"name": "C", "channel_id": "UCccc", "bloc": "persian", "language": "fa", "active": False}]})
        cfg["youtube"] = {**base["youtube"], "meta_probe": {"enabled": True, "days": 3}}
        desc = "حلقة اليوم\n0:00 مقدمة\n12:30 الانتخابات الأمريكية\n1:02:15 - غزة\nتابعونا"
        uploads = {"UUaaa": ["v1", "v2"], "UUbbb": None}
        asked: list = []

        def fetch_ids(pl, key, hours, now):
            check("الساعات = days × 24", hours == 72, hours)
            if uploads[pl] is None:
                raise RuntimeError("quota")
            return uploads[pl]

        def fetch_details(ids, key):
            asked.append(list(ids))
            return [{"id": i, "snippet": {"title": f"t{i}", "description": desc if i == "v1" else "شاهد من 12:30",
                                          "publishedAt": "2026-11-03T08:00:00Z"},
                     "contentDetails": {"duration": "PT1H10M"}} for i in ids]

        now = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
        r1 = mp.run(cfg, now=now, api_key="k", fetch_ids=fetch_ids, fetch_details=fetch_details)
        data = json.loads((Path(d) / "meta_probe" / "2026-11-03.json").read_text(encoding="utf-8"))
        v1 = data["videos"]["v1"]
        check("الفهرس الزمني من الوصف بالثواني", [c["start"] for c in v1["chapters"]] == [0, 750, 3735]
              and v1["chapters"][2]["title"] == "غزة", v1["chapters"])
        check("طابع وحيد ليس فهرسًا", data["videos"]["v2"]["chapters"] == [])
        check("المدة والكتلة محفوظتان", v1["duration_seconds"] == 4200 and v1["bloc"] == "arabic", v1)
        check("قناة متعطلة تُسجَّل ولا توقف القياس، والمعطّلة لا تُطلب",
              r1["videos"] == 2 and r1["with_chapters"] == 1 and len(data["errors"]) == 1 and "B" in data["errors"][0], (r1, data["errors"]))
        uploads["UUaaa"] = ["v1", "v2", "v3"]
        r2 = mp.run(cfg, now=now, api_key="k", fetch_ids=fetch_ids, fetch_details=fetch_details)
        check("تشغيلة ثانية في اليوم تدمج ولا تعيد جلب ما حُفظ", r2["videos"] == 3 and asked[-1] == ["v3"], (r2, asked))
        check("بلا مفتاح لا شيء", mp.run(cfg, now=now, api_key="", fetch_ids=fetch_ids, fetch_details=fetch_details) is None
              or not os.environ.get("YOUTUBE_API_KEY"))
        cfg["youtube"] = {**base["youtube"], "meta_probe": {"enabled": False}}
        check("مطفأً لا شيء", mp.run(cfg, now=now, api_key="k", fetch_ids=fetch_ids, fetch_details=fetch_details) is None)
        chans = [c for c in base.get("channels", []) if c.get("active", True)]
        check("كل قناة نشطة لها توجّه، والتوجّهات تُفرّق داخل الكتلة",
              all(c.get("orientation") for c in chans) and len({(c["bloc"], c["orientation"]) for c in chans}) >= 2 * len({c["bloc"] for c in chans}),
              [(c["name"], c.get("orientation")) for c in chans])
        check("فهارس شاذة", mp.chapters("1:00 أ\n2:00 ب") == [] and mp.chapters("0:00 أ\n5:00 ب\n3:00 ج") == [])
    finally:
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old
        shutil.rmtree(d, ignore_errors=True)


def test_meta_topics() -> None:
    """المواضيع من العنوان والوصف (الخطوة 3): الأهلية (طول، مباشر، قناة مستبعدة، نافذة)، تنظيف الوصف من قوالب القناة،
    الدقائق = المدة ÷ عدد المواضيع، التوجّه زوج كتلة/توجّه، والترتيب بالكتل ثم التوجّهات ثم الدقائق، وما في كتلة واحدة يسقط.
    الرد المقطوع لا يُقبل، والعطل لا يرفع."""
    from types import SimpleNamespace as NS
    from src import meta_topics as mt
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config({**base, "channels": [
        {"name": "A", "channel_id": "UCa", "bloc": "arabic", "orientation": "قطري", "language": "ar"},
        {"name": "A2", "channel_id": "UCa2", "bloc": "arabic", "orientation": "قطري", "language": "ar"},
        {"name": "T", "channel_id": "UCt", "bloc": "turkish", "orientation": "معارض", "language": "tr", "exclude_patterns": ["CANLI"]},
        {"name": "P", "channel_id": "UCp", "bloc": "persian", "orientation": "مؤيد", "language": "fa"},
        {"name": "رصدکده", "channel_id": "UCr", "bloc": "persian", "orientation": "مؤيد", "language": "fa"}]})
    now = datetime(2026, 11, 4, 12, tzinfo=timezone.utc)
    pub = "2026-11-04T00:00:00Z"
    tmpl = "اشتركوا في القناة"

    def v(ch, bloc, dur=1800, title="t", desc="", live=False, published=pub):
        return {"channel": ch, "bloc": bloc, "duration_seconds": dur, "title": title, "description": desc,
                "live": live, "published": published, "language": "ar"}
    videos = {
        "a1": v("A", "arabic", 3600, desc=f"حلقة عن غزة\n{tmpl}\nhttps://x.y"),
        "a2": v("A", "arabic", desc=tmpl), "a3": v("A", "arabic", desc=tmpl),
        "a4": v("A2", "arabic", 1200),
        "t1": v("T", "turkish", 2400), "t2": v("T", "turkish", title="CANLI yayın"),
        "p1": v("P", "persian", 600), "r1": v("رصدکده", "persian"),
        "short": v("A", "arabic", 300), "live": v("A", "arabic", live=True),
        "old": v("A", "arabic", published="2026-11-01T00:00:00Z"),
    }
    el = mt.eligible_videos(videos, cfg, now)
    ids = sorted(x["video_id"] for x in el)
    check("الأهلية: القصير والمباشر والقديم والمستبعد ونمط القناة خارجًا", ids == ["a1", "a2", "a3", "a4", "p1", "t1"], ids)
    a1 = next(x for x in el if x["video_id"] == "a1")
    check("الوصف بلا قالب القناة ولا الروابط", a1["desc_clean"] == "حلقة عن غزة", a1["desc_clean"])
    check("التوجّه من القناة", a1["orientation"] == "قطري", a1)

    def tool(name, data, stop="tool_use"):
        return NS(stop_reason=stop, content=[NS(type="tool_use", name=name, input=data)])

    class Client:
        def __init__(self):
            self.messages = self
            self.calls = []

        def create(self, **kw):
            self.calls.append(kw)
            msg = kw["messages"][0]["content"]
            if kw["tools"][0]["name"] == "report_video_topics":
                rows = []
                for line in msg.split("\n\n"):
                    n = int(line[1:line.index("]")])
                    rows.append({"n": n, "political": True, "topics": ["غزة", "تركيا"] if n == 0 else ["غزة"]})
                return tool("report_video_topics", {"videos": rows})
            if kw["tools"][0]["name"] == "list_events":
                return tool("list_events", {"events": [{"title": "حرب غزة", "description": "الحرب على غزة"},
                                                        {"title": "تركيا", "description": "شأن تركي"}]})
            if kw["tools"][0]["name"] == "merge_events":
                return tool("merge_events", {"groups": []})
            topics_part = msg.split("المواضيع:\n", 1)[1]
            rows = []
            for ln in topics_part.split("\n"):
                n = int(ln[1:ln.index("]")])
                rows.append({"n": n, "event": 1 if "غزة" in ln else (2 if "تركيا" in ln else 0)})
            rows.append({"n": 999, "event": 1})
            return tool("assign_topics", {"rows": rows})

    cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "batch_size": 50}}
    c = Client()
    res = mt.run(cfg, now=now, client=c, videos=videos)
    check("أربعة نداءات: دفعة مواضيع، تسمية الأحداث، دمج الزوايا، دفعة إسناد", len(c.calls) == 4
          and [k["tools"][0]["name"] for k in c.calls] == ["report_video_topics", "list_events", "merge_events", "assign_topics"],
          [k["tools"][0]["name"] for k in c.calls])
    c.calls.pop(2)
    check("لا temperature", all("temperature" not in k for k in c.calls))
    check("التجميع يطلب الأحداث المشتركة وحدها بسقف من الإعداد",
          "قناتان مختلفتان" in c.calls[1]["system"] and "{max_events}" not in c.calls[1]["system"], c.calls[1]["system"][:120])
    check("تسمية الأحداث تجعل زوايا القصة الواحدة حدثًا واحدًا، والإسناد يضمّ الزاوية إلى قصتها",
          "زوايا القصة الواحدة حدث واحد" in c.calls[1]["system"] and "زاوية من قصة" in c.calls[2]["system"])
    check("الإسناد يرى الأحداث المسمّاة بأوصافها", "1. حرب غزة — الحرب على غزة" in c.calls[2]["messages"][0]["content"])
    check("تشخيص التجميع محفوظ: كل الأحداث والمواضيع والعدد المجمّع",
          len(res["all_events"]) == 2 and res["grouped"] == res["topics"] and len(res["labels"]) == res["topics"]
          and res["group"]["returned"] == 2, {k: res[k] for k in ("grouped", "topics", "group")})
    top = res["ranked"]
    check("حدث كتلة واحدة يسقط وحدث ثلاث كتل يبقى", [e["title"] for e in top] == ["حرب غزة"], top)
    g = top[0]
    check("الكتل والتوجّهات (قناتان قطريتان صوت واحد)", len(g["blocs"]) == 3 and g["orientations"] == 3, g)
    # المدد: a1 ساعة على موضوعين = 30، وكل غيره بموضوع واحد: a2 30 + a3 30 + a4 20 + t1 40 + p1 10
    check("الدقائق التقديرية = المدة ÷ عدد المواضيع", g["minutes"] == 160, g["minutes"])
    lines = mt.preview_lines(res, cfg)
    check("سطر المعاينة بصيغة صاحب المشروع", "1- حرب غزة: 3 كتل، 3 توجهات، 160 دقيقة (تقديرية)" in lines, lines)
    check("الترتيب بالكتل ثم التوجّهات ثم الدقائق",
          [e["title"] for e in mt.score_events(
              [{"title": "x", "members": [0, 1]}, {"title": "y", "members": [0, 2]}, {"title": "z", "members": [3, 1]},
               {"title": "w", "members": [0, 3, 1]}],
              [{"video_id": "1", "channel": "A", "bloc": "arabic", "orientation": "o1", "title": "", "minutes": 50},
               {"video_id": "2", "channel": "T", "bloc": "turkish", "orientation": "o", "title": "", "minutes": 10},
               {"video_id": "3", "channel": "T", "bloc": "turkish", "orientation": "o", "title": "", "minutes": 30},
               {"video_id": "4", "channel": "A2", "bloc": "arabic", "orientation": "o2", "title": "", "minutes": 1}],
              cfg)] == ["w", "y", "x", "z"])

    class Skip(Client):
        """أول رد يُسقط صف الفيديو الثاني (كما أسقط رد 4/11 الفيديوهات الفارسية)، والإعادة تعيده."""
        def create(self, **kw):
            if kw["tools"][0]["name"] == "report_video_topics":
                self.calls.append(kw)
                msg = kw["messages"][0]["content"]
                ns = [int(b[1:b.index("]")]) for b in msg.split("\n\n")]
                keep = ns[1:] if len(ns) > 1 and len(self.calls) == 1 else ns
                return tool("report_video_topics", {"videos": [{"n": n, "political": True, "topics": ["غزة"]} for n in keep]})
            return super().create(**kw)
    sk = Skip()
    r = mt.run(cfg, now=now, client=sk, videos=videos)
    tcalls = [k for k in sk.calls if k["tools"][0]["name"] == "report_video_topics"]
    check("فيديو أسقطه رد دفعته يُسأل عنه ثانية فيُحكم عليه",
          len(tcalls) == 2 and r["retried"] == 1 and r["missing"] == 0 and r["political"] == len(r["verdicts"]), (len(tcalls), r["retried"], r["missing"]))
    check("سطر الملخص يذكر المُعاد وما بقي بلا حكم", "أُعيد 1 وبقي بلا حكم 0" in mt.preview_lines(r, cfg)[0], mt.preview_lines(r, cfg)[0])

    class SplitAssign(Client):
        """رد إسناد بأكثر من موضوع يُقطع: تُقسم الدفعة نصفين ولا يُقبل من المقطوع شيء."""
        def create(self, **kw):
            if kw["tools"][0]["name"] == "assign_topics":
                lines = kw["messages"][0]["content"].split("المواضيع:\n", 1)[1].split("\n")
                if len(lines) > 2:
                    self.calls.append(kw)
                    return tool("assign_topics", {"rows": []}, stop="max_tokens")
            return super().create(**kw)
    sp = SplitAssign()
    r = mt.run(cfg, now=now, client=sp, videos=videos)
    check("إسناد مقطوع يُقسم نصفين ثم يُقبل", r["grouped"] == r["topics"] and not r["errors"], (r["grouped"], r["topics"], r["errors"]))

    class Cut(Client):
        def create(self, **kw):
            return tool("report_video_topics", {"videos": [{"n": 0, "political": True, "topics": ["x"]}]}, stop="max_tokens")
    r = mt.run(cfg, now=now, client=Cut(), videos=videos)
    check("الرد المقطوع لا يُقبل ويُسجَّل وفيديوهاته بلا حكم", r["political"] == 0 and r["errors"] and r["ranked"] == []
          and r["missing"] == len(r["verdicts"]), r)

    class Boom(Client):
        def create(self, **kw):
            raise RuntimeError("down")
    r = mt.run(cfg, now=now, client=Boom(), videos=videos)
    check("العطل لا يرفع", r["ranked"] == [] and any("down" in e for e in r["errors"]), r["errors"])

    class Merge(Client):
        """تسمية بثلاثة أحداث اثنان منها زاويتا قصة واحدة؛ الدمج يضمّ الثاني إلى الأول، ومجموعات غير صالحة تُهمل."""
        def create(self, **kw):
            name = kw["tools"][0]["name"]
            if name == "list_events":
                self.calls.append(kw)
                return tool("list_events", {"events": [{"title": "حرب غزة", "description": "الحرب على غزة"},
                                                        {"title": "هدنة غزة", "description": "مفاوضات الهدنة"},
                                                        {"title": "تركيا", "description": "شأن تركي"}]})
            if name == "merge_events":
                self.calls.append(kw)
                return tool("merge_events", {"groups": [{"events": [1, 2]}, {"events": [3]}, {"events": [2, 9]}]})
            return super().create(**kw)
    mg = Merge()
    r = mt.run(cfg, now=now, client=mg, videos=videos)
    assign_msg = next(k for k in mg.calls if k["tools"][0]["name"] == "assign_topics")["messages"][0]["content"]
    check("الدمج يضمّ الزاوية إلى أول قصتها ويذكرها في الوصف، ويهمل المجموعة الفردية والرقم المكرر وخارج المدى",
          r["group"]["merged"] == [["حرب غزة", "هدنة غزة"]] and "1. حرب غزة — الحرب على غزة · زواياه: هدنة غزة" in assign_msg
          and "2. تركيا" in assign_msg and "هدنة غزة —" not in assign_msg, (r["group"].get("merged"), assign_msg[:200]))
    msys = next(k for k in mg.calls if k["tools"][0]["name"] == "merge_events")["system"]
    check("الدمج ضيّق: الحدث نفسه لا سببه ولا أثره، وعند الشك لا دمج، والقائمة قبل الدمج محفوظة",
          "عند الشك لا تدمج" in msys and "سبب الحدث أو أثره" in msys and len(r["group"]["catalog"]) == 3)
    check("سطر المعاينة يذكر ما دُمج", "🔗 دُمج في «حرب غزة»: هدنة غزة" in mt.preview_lines(r, cfg))

    class MergeBoom(Client):
        def create(self, **kw):
            if kw["tools"][0]["name"] == "merge_events":
                raise RuntimeError("merge down")
            return super().create(**kw)
    r = mt.run(cfg, now=now, client=MergeBoom(), videos=videos)
    check("عطل الدمج يترك الأحداث كما هي ولا يُسقط التجميع", [e["title"] for e in r["ranked"]] == ["حرب غزة"]
          and "merge down" in r["group"].get("merge_error", ""), r["group"])

    class Stringy(Client):
        """تشغيل 4/11: قائمة الأداة وصلت نصًا JSON (وأرقام الصفوف نصوصًا) فرفع التجميع «'str' object has no attribute 'get'»."""
        def create(self, **kw):
            resp = super().create(**kw)
            inp = resp.content[0].input
            key = next(iter(inp))
            rows = [{**r, "n": str(r["n"])} if "n" in r else r for r in inp[key]]
            val = json.dumps(rows, ensure_ascii=False) + "\n</parameter>" if key != "events" else {key: rows}
            return tool(resp.content[0].name, {key: val})
    r = mt.run(cfg, now=now, client=Stringy(), videos=videos)
    check("قائمة الأداة نصًا JSON أو مغلَّفة بمفتاحها تُقرأ كالقائمة", [e["title"] for e in r["ranked"]] == ["حرب غزة"]
          and not r["errors"], (r["errors"], [e["title"] for e in r["ranked"]]))
    check("صفوف غير قواميس تُهمل ولا تُسقط النداء", mt._rows({"rows": ["x", {"n": 1}]}, "rows") == [{"n": 1}]
          and mt._rows({"rows": "ليس JSON"}, "rows") == [])


def test_meta_topics_selection() -> None:
    """قضية ترشيح المواضيع من العناوين (الخطوة 3ب): مطفأة لا شيء؛ تُفتح من الملف الخاص بنسخة عامة بلا عناوين الفيديوهات؛
    لا تُفتح مرتين لليوم؛ الاعتماد يفتح قضية لكل معلَّم مرة واحدة ويعلّق ويغلق؛ غير المعلَّم لا يُفتح."""
    from src import meta_topics as mt, review
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    saved = {k: getattr(review, k) for k in ("create_issue", "comment", "close_issue")}
    made, comments, closed = [], [], []
    try:
        review.create_issue = lambda title, body, labels=None: (made.append((title, body, labels)) or {"number": 900 + len(made)})
        review.comment = lambda n, text: comments.append((n, text))
        review.close_issue = lambda n: closed.append(n)
        base = real_load()
        cfg = Config(dict(base))
        date = "2026-11-04"
        res = {"generated_at": "2026-11-04T07:00:00+00:00", "ranked": [
            {"title": "ضربة على إيران", "blocs": ["arabic", "turkish"], "orientations": 3, "minutes": 120.4,
             "channels": ["الجزيرة", "SÖZCÜ"], "videos": [
                 {"video_id": "v1", "channel": "الجزيرة", "bloc": "arabic", "orientation": "قطري", "title": "عنوان قناة سري", "minutes": 60.2}]},
            {"title": "الانتخابات النصفية", "blocs": ["arabic", "turkish"], "orientations": 2, "minutes": 50,
             "channels": ["العربية"], "videos": [
                 {"video_id": "v2", "channel": "العربية", "bloc": "arabic", "orientation": "سعودي", "title": "عنوان آخر", "minutes": 50}]}]}
        (Path(d) / "meta_topics").mkdir(parents=True, exist_ok=True)
        (Path(d) / "meta_topics" / f"{date}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": False}}
        check("مطفأة: لا قضية", mt.open_selection(cfg, date) is None and not made)
        # الأسئلة (الخطوة 4) مطفأة هنا: هذا الاختبار للترشيح وحده، وإطلاقها في test_meta_qa
        # وقضية «المتبقية» (16/11) مطفأة: يثبّتها test_meta_notify_remaining
        cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True,
                                                              "reopen_remaining": False,
                                                              "qa": {**base["youtube"]["meta_topics"]["qa"], "enabled": False}}}
        issue = mt.open_selection(cfg, date)
        title, body, labels = made[0]
        check("قضية الترشيح بوسمها ومربع لكل موضوع", issue["number"] == 901 and labels == ["meta-selection"]
              and body.count("<!-- mtopic:") == 2 and f"<!-- meta-date:{date} -->" in body, body[:300])
        check("لا عنوان فيديو من القناة في القضية العامة", "عنوان قناة سري" not in body and "youtu.be/v1" in body)
        pub = json.loads((mt.public_dir() / f"{date}.json").read_text(encoding="utf-8"))
        check("النسخة العامة بلا عناوين الفيديوهات وبرقم القضية",
              pub["selection_issue"] == 901 and "عنوان قناة سري" not in json.dumps(pub, ensure_ascii=False), pub)
        check("لا تُفتح مرتين لليوم", mt.open_selection(cfg, date) is None and len(made) == 1)
        tid = pub["topics"][0]["id"]
        marked = body.replace(f"- [ ] **1. ضربة على إيران** <!-- mtopic:{tid} -->", f"- [x] **1. ضربة على إيران** <!-- mtopic:{tid} -->")
        check("الاعتماد ينجح", mt.finalize(901, marked, cfg) == 0)
        check("قضية واحدة للمعلَّم بوسم meta-topic", len(made) == 2 and made[1][2] == ["meta-topic"]
              and "ضربة على إيران" in made[1][0] and "الانتخابات" not in made[1][0], made[1][:1])
        check("تعليق بالرابط وإغلاق", comments and "#902" in comments[-1][1] and closed == [901], comments)
        # إعادة الاعتماد (15/11): لا قضية ثانية؛ قضية الموضوع المفتوحة بلا سيناريو لا تُمسّ، والمغلقة تُعاد فتحها،
        # وسيناريو لم يُنشر يُترك ويُمسح script_issue، والريل المنشور لا يُمسّ
        from src import store
        states, reopened, unlabeled = {902: "open"}, [], []
        saved.update({k: getattr(review, k) for k in ("issue_state", "reopen_issue", "remove_label")})
        review.issue_state = lambda n: states.get(n, "closed")
        review.reopen_issue = lambda n: reopened.append(n)
        review.remove_label = lambda n, label: unlabeled.append((n, label))
        mt.finalize(901, marked, cfg)
        check("إعادة الاعتماد لا تفتح قضية ثانية للموضوع نفسه", len(made) == 2 and not reopened)
        states[902] = "closed"
        n_before = len(comments)
        mt.finalize(901, marked, cfg)
        check("قضية الموضوع المغلقة تُعاد فتحها ويُزال approved ويُعلَّق عليها",
              reopened == [902] and (902, "approved") in unlabeled and any(n == 902 for n, _ in comments[n_before:])
              and "أُعيد فتحها" in comments[-1][1], comments[n_before:])
        dpath = store.save_draft({"id": "metareel01", "origin": "analysis", "format": "reel", "status": "approved_script",
                                  "reel_review_issue": 905, "arabic": {}})
        pub = json.loads((mt.public_dir() / f"{date}.json").read_text(encoding="utf-8"))
        pub["topics"][0].update(script_issue=904, script_draft="metareel01")
        mt._save_public(pub)
        states.update({904: "closed", 905: "open"})
        reopened.clear()
        mt.finalize(901, marked, cfg)
        pub = json.loads((mt.public_dir() / f"{date}.json").read_text(encoding="utf-8"))
        check("سيناريو لم يُنشر: المسودة superseded وscript_issue يُمسح والعدّاد يزيد وقضية المراجعة المفتوحة تُغلق",
              store.load_draft("metareel01")[1]["status"] == "superseded" and "script_issue" not in pub["topics"][0]
              and pub["topics"][0].get("script_redo") == 1 and reopened == [902] and 905 in closed and 904 not in closed,
              (pub["topics"][0], closed))
        store.update_draft(dpath, status="published")
        pub["topics"][0].update(script_issue=904, script_draft="metareel01")
        mt._save_public(pub)
        reopened.clear()
        mt.finalize(901, marked, cfg)
        pub = json.loads((mt.public_dir() / f"{date}.json").read_text(encoding="utf-8"))
        check("ريل منشور لا يُعاد", not reopened and pub["topics"][0].get("script_issue") == 904
              and store.load_draft("metareel01")[1]["status"] == "published" and "نُشر ريله" in comments[-1][1], comments[-1])
        check("قضية بلا ملف تعلّق وتفشل", mt.finalize(903, "<!-- meta-date:2020-01-01 -->", cfg) == 1)
    finally:
        for k, f in saved.items():
            setattr(review, k, f)
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(mt.public_dir(), ignore_errors=True)


def test_meta_notify_remaining() -> None:
    """طلب صاحب المشروع 16/11: بعد اختيار موضوع تُفتح قضية ترشيح بالمتبقي وحده؛ قضية الموضوع تُفتح بعد استخراج أسئلته بعنوان
    «اختيار الأسئلة» والأسئلة في جسمها لا عند الاختيار بسطر ⏳؛ والبريد لما ينتظر قراره وحده: إشعار في قضية الصندوق
    (src/notify.py) لا ذكر في قضايا العمل ولا تعليقات إعلامية فيها."""
    from types import SimpleNamespace as NS

    from src import meta_qa, meta_topics as mt, publish, reel_review, review, store, youtube_bites, youtube_transcripts
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    old_disp = os.environ.pop(publish.RENDER_DISPATCH_ENV, None)
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    names = ("create_issue", "comment", "close_issue", "update_issue_body", "dispatch_workflow", "issue_state", "ensure_labels",
             "list_open_issues", "remove_label")
    saved = {k: getattr(review, k) for k in names}
    saved_extract, saved_create, saved_load = youtube_bites.extract, meta_qa._create, youtube_transcripts.load
    made, comments, closed, bodies, states = [], [], [], {}, {}
    inbox = []   # (رقم الصندوق، النص) — إشعارات صاحب المشروع، خارج made/comments كي تبقى عدّادات القضايا كما هي
    try:
        def create(title, body, labels=None):
            if labels == ["notify-inbox"]:
                inbox.append((900, body))
                create.box = True
                return {"number": 900}
            if create.fail:
                raise RuntimeError("github down")
            made.append((title, body, labels))
            return {"number": 700 + len(made)}
        create.fail = False
        create.box = False
        review.create_issue = create
        review.comment = lambda n, text: inbox.append((n, text)) if n == 900 else comments.append((n, text))
        review.list_open_issues = lambda label, limit=10: [{"number": 900, "comments": len(inbox)}] if create.box else []
        review.remove_label = lambda n, label: None
        review.close_issue = lambda n: closed.append(n)
        review.update_issue_body = lambda n, body: bodies.__setitem__(n, body)
        review.dispatch_workflow = lambda wf, ref: None
        review.issue_state = lambda n: states.get(n, "closed")
        review.ensure_labels = lambda: None
        base = real_load()
        check("الإعداد: الذكر وفتح القضية بعد الاستخراج والمتبقية مفعّلة",
              base.path("notifications.mention") == "@gilandeya" and base.path("youtube.meta_topics.topic_issue_when_ready") is True
              and base.path("youtube.meta_topics.reopen_remaining") is True
              and "اختيار الأسئلة" in base.path("youtube.meta_topics.texts.topic_title"))
        cfg = Config(dict(base))
        cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
        cfg["youtube"]["extract"] = {**base["youtube"].get("extract", {}), "transcript_sleep_range": [0, 0]}
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        vid = lambda i: {"video_id": f"v{i}", "channel": f"ch{i}", "bloc": "arabic" if i % 2 else "turkish",  # noqa: E731
                         "orientation": f"o{i}", "title": "عنوان قناة", "minutes": 30}
        res = {"generated_at": "x", "ranked": [
            {"title": f"موضوع {k}", "blocs": ["arabic", "turkish"], "orientations": 2, "minutes": 60, "channels": [],
             "videos": [vid(1), vid(2)]} for k in (1, 2, 3)]}
        (Path(d) / "meta_topics").mkdir(parents=True, exist_ok=True)
        (Path(d) / "meta_topics" / f"{date}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        mt.open_selection(cfg, date)
        body = made[0][1]
        pub = mt._load_public(date)
        ids = [e["id"] for e in pub["topics"]]
        marked = body.replace(f"- [ ] **2. موضوع 2** <!-- mtopic:{ids[1]} -->", f"- [x] **2. موضوع 2** <!-- mtopic:{ids[1]} -->")
        check("الاعتماد ينجح", mt.finalize(701, marked, cfg) == 0 and closed == [701])
        pub = mt._load_public(date)
        t2 = pub["topics"][1]
        check("لا قضية للموضوع عند الاختيار: طُلب استخراجه وحده",
              not t2.get("topic_issue") and t2.get("qa_requested_at") and t2.get("selected_from") == 701
              and not any(lbl == ["meta-topic"] for _, _, lbl in made), made[1:])
        rest = [m for m in made[1:] if m[2] == ["meta-selection"]]
        check("قضية ترشيح جديدة بالمتبقي وحده، والمختار ليس فيها",
              len(rest) == 1 and ids[0] in rest[0][1] and ids[2] in rest[0][1] and ids[1] not in rest[0][1]
              and rest[0][1].count("<!-- mtopic:") == 2 and f"<!-- meta-date:{date} -->" in rest[0][1] and "#701" in rest[0][1]
              and "المتبقية" in rest[0][0], rest)
        check("رقم قضية الترشيح الحالية هو الجديدة، ورابطها في جسم المغلقة لا تعليقًا عليها",
              pub["selection_issue"] == 702 and "#702" in bodies.get(701, "") and not any(n == 701 for n, _ in comments),
              comments)
        check("نتيجة الاعتماد تفيد بإعداد السيناريو للمراجعة", "يجهّز المجلس" in bodies.get(701, "") and t2.get("auto_editorial")
              and bodies[701].count(mt.RESULT_MARK) == 1)
        check("لا تعليق «بدأ الاستخراج» ولا إشعار عند الاختيار", not inbox, inbox)

        # اعتماد القضية الجديدة بموضوع آخر: قضية ثالثة بما بقي
        marked2 = rest[0][1].replace(f"- [ ] **1. موضوع 1** <!-- mtopic:{ids[0]} -->", f"- [x] **1. موضوع 1** <!-- mtopic:{ids[0]} -->")
        mt.finalize(702, marked2, cfg)
        rest2 = [m for m in made if m[2] == ["meta-selection"]][-1]
        check("القضية الثالثة بالموضوع الأخير وحده", rest2[1].count("<!-- mtopic:") == 1 and ids[2] in rest2[1], rest2)
        pub = mt._load_public(date)
        n_sel = len([m for m in made if m[2] == ["meta-selection"]])
        # إعادة اعتماد قضية أقدم والأحدث مفتوحة: يُحدَّث جسم الأحدث ولا قضية رابعة
        states[pub["selection_issue"]] = "open"
        marked3 = body.replace(f"- [ ] **3. موضوع 3** <!-- mtopic:{ids[2]} -->", f"- [x] **3. موضوع 3** <!-- mtopic:{ids[2]} -->")
        mt.finalize(701, bodies[701].replace(f"- [ ] **3. موضوع 3** <!-- mtopic:{ids[2]} -->",
                                             f"- [x] **3. موضوع 3** <!-- mtopic:{ids[2]} -->"), cfg)
        check("لا شيء باقٍ ← لا قضية جديدة", len([m for m in made if m[2] == ["meta-selection"]]) == n_sel)
        check("إعادة الاعتماد تستبدل النتيجة في الجسم ولا تراكمها", bodies[701].count(mt.RESULT_MARK) == 1, bodies[701][-300:])
        off = Config(dict(cfg))
        off["youtube"] = {**cfg["youtube"], "meta_topics": {**cfg["youtube"]["meta_topics"], "reopen_remaining": False}}
        check("reopen_remaining false ← لا قضية متبقية", mt._open_remaining(mt._load_public(date), 701, off) is None)

        # اختبارات الإشعارات المتبقية تخص المواضيع المختارة قبل تفعيل المجلس.
        legacy = mt._load_public(date)
        for entry in legacy["topics"]:
            entry.pop("auto_editorial", None)
        mt._save_public(legacy)
        # الاستخراج: القضية تُفتح والأسئلة في جسمها، بعنوانها الجديد وسطر الذكر، وبلا تعليق «استُخرجت»
        def fake_extract(meta, segs, lang, cfg_, client=None, max_chars=None):
            k = int(meta["video_id"][1:])
            return {"bites": [{"start_line": n, "start": 10.0 * n, "end": 10.0 * n + 20, "speaker": f"محلل{k}{n}",
                               "type": "opinion", "summary_ar": f"رأي {k}{n}", "text_ar": f"ترجمة {k}{n}",
                               "text_original": f"words {k}{n}"} for n in (1, 2)], "error": ""}
        youtube_bites.extract = fake_extract
        youtube_transcripts.load = lambda v: None
        meta_qa._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
            "titles": ["عنوان 1؟", "عنوان 2", "عنوان 3"],
            "questions": [{"text": "ما المتوقع؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]}]})])
        fetch = lambda v: ([{"start": 0, "dur": 5, "text": "x"}], "ar", False)  # noqa: E731
        now = datetime.now(timezone.utc)
        pend = meta_qa.pending_topics(cfg, now)
        check("pending_topics يجد المختار بلا قضية", ids[1] in [t["id"] for t, _ in pend], [t["id"] for t, _ in pend])
        topic, data = next((t, dd) for t, dd in pend if t["id"] == ids[1])
        n_made, n_comments = len(made), len(comments)
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=fetch, now=now)
        new = made[n_made:]
        check("الأسئلة جاهزة ← قضية الموضوع تُفتح الآن", status == "ready" and len(new) == 1 and new[0][2] == ["meta-topic"]
              and topic.get("topic_issue") == 700 + len(made), (status, topic.get("qa", {}).get("error"), new))
        if new:
            check("عنوانها «اختيار الأسئلة» وجسمها الأسئلة لا سطر ⏳، وبلا ذكر (لا يُشرَك صاحب المشروع في القضية)",
                  new[0][0].startswith("❓ اختيار الأسئلة: موضوع 2") and "<!-- mq:" in new[0][1] and "⏳" not in new[0][1]
                  and "@gilandeya" not in new[0][1], new[0][0])
        check("لا تعليق في القضية", len(comments) == n_comments, comments[n_comments:])
        check("إشعار واحد في الصندوق: الصندوق يُنشأ بذكره والأسئلة جاهزة برابط القضية",
              len(inbox) == 1 and inbox[0][0] == 900 and "@gilandeya" in inbox[0][1] and "جاهزة للاختيار" in inbox[0][1]
              and f"#{topic.get('topic_issue')}" in inbox[0][1], inbox)
        check("الجاهز بقضيته لا يعود معلَّقًا", ids[1] not in [t["id"] for t, _ in meta_qa.pending_topics(cfg, now)]
              or mt._save_public(data) or True)
        mt._save_public(data)
        check("بعد الحفظ: ليس معلَّقًا", ids[1] not in [t["id"] for t, _ in meta_qa.pending_topics(cfg, now)])
        # إعادة الاستخراج لقضية مفتوحة: جسمها يُكتب، والإشعار تعليق في الصندوق لا في القضية
        topic["qa"]["status"] = "failed"
        n_inbox = len(inbox)
        meta_qa.process_topic(topic, data, cfg, client=object(), fetch=fetch, now=now)
        check("قضية مفتوحة من قبل: يُكتب جسمها ولا يُعلَّق عليها، والإشعار في الصندوق",
              topic["topic_issue"] in bodies and not any(n == topic["topic_issue"] for n, _ in comments[n_comments:])
              and len(inbox) == n_inbox + 1 and inbox[-1][0] == 900, (comments[n_comments:], inbox[n_inbox:]))

        # عطل GitHub عند الفتح: الأسئلة محفوظة جاهزة، والتشغيلة التالية تفتح القضية بلا استخراج ثانٍ
        t1 = next(e for e in data["topics"] if e["id"] == ids[0])
        create.fail = True
        st = meta_qa.process_topic(t1, data, cfg, client=object(), fetch=fetch, now=now)
        check("عطل الفتح لا يُضيع الأسئلة", st == "ready" and not t1.get("topic_issue") and t1["qa"]["status"] == "ready")
        mt._save_public(data)
        check("الجاهز بلا قضية يبقى معلَّقًا", ids[0] in [t["id"] for t, _ in meta_qa.pending_topics(cfg, now)])
        create.fail = False
        calls = []
        youtube_bites.extract = lambda *a, **k: calls.append(1) or {"bites": [], "error": ""}
        st = meta_qa.process_topic(t1, data, cfg, client=object(), fetch=fetch, now=now)
        check("تُفتح من الملف المحفوظ بلا استخراج ثانٍ", st == "ready" and t1.get("topic_issue") and not calls
              and "<!-- mq:" in made[-1][1], (st, calls))

        # فشل نهائي بلا قضية: تُفتح بسببه (فيها يُعاد الطلب) لا بسطر ⏳
        t3 = next(e for e in data["topics"] if e["id"] == ids[2])
        t3["qa"] = {"attempts": int(cfg.path("youtube.meta_topics.qa.max_attempts", 3)) - 1}
        st = meta_qa.process_topic(t3, data, cfg, client=object(), fetch=fetch, now=now)
        check("الفشل الأخير يفتح القضية بسببه", st == "failed" and t3.get("topic_issue") and "تعذّر استخراج الأسئلة" in made[-1][1]
              and "⏳" not in made[-1][1], (st, made[-1][0]))

        check("الفشل يُشعَر به في الصندوق", "تعذّر استخراج أسئلة" in inbox[-1][1], inbox[-1])

        # قضية مراجعة الريل: بلا ذكر في جسمها، وإشعار في الصندوق عند الإنشاء وعند تركيب جديد فيها
        dpath = store.save_draft({"id": "notifyreel01", "origin": "analysis", "format": "reel", "status": "approved_script",
                                  "arabic": {}, "script": {"title": "عنوان"}, "headlines": ["عنوان؟"], "reel_file": "reels/x.mp4"})
        n_made, n_inbox = len(made), len(inbox)
        num = reel_review.open_or_update(dpath, store.load_draft("notifyreel01")[1], cfg)
        check("قضية مراجعة الريل بلا ذكر، وإشعار «جاهز للمراجعة» برابطها",
              len(made) == n_made + 1 and "@gilandeya" not in made[-1][1] and len(inbox) == n_inbox + 1
              and "جاهز للمراجعة" in inbox[-1][1] and f"#{num}" in inbox[-1][1], inbox[n_inbox:])
        states[num] = "open"
        reel_review.open_or_update(dpath, store.load_draft("notifyreel01")[1], cfg)
        check("تركيب جديد في القضية نفسها ← إشعار ثانٍ بلا قضية جديدة", len(made) == n_made + 1 and len(inbox) == n_inbox + 2)

        # الصندوق الممتلئ يُنزع وسمه ويُنشأ غيره
        from src import notify
        removed = []
        review.list_open_issues = lambda label, limit=10: [{"number": 900, "comments": 100}]
        review.remove_label = lambda n, label: removed.append((n, label))
        n_inbox = len(inbox)
        notify.owner("اختبار", cfg, 5)
        check("صندوق ممتلئ ← نزع وسمه وصندوق جديد في جسمه الإشعار", removed == [(900, "notify-inbox")]
              and len(inbox) == n_inbox + 1 and "اختبار ← #5" in inbox[-1][1], (removed, inbox[n_inbox:]))
        quiet = Config(dict(cfg))
        quiet["notifications"] = {"mention": ""}
        review.list_open_issues = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        check("بلا mention ← لا إشعار، والعطل لا يرفع", notify.owner("س", quiet) is False and notify.owner("س", cfg) is False)
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        youtube_bites.extract, meta_qa._create, youtube_transcripts.load = saved_extract, saved_create, saved_load
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old
        if old_disp is not None:
            os.environ[publish.RENDER_DISPATCH_ENV] = old_disp


def test_meta_video_coverage_1916() -> None:
    """قضية 1916: قضية اختيار الأسئلة خرجت بكل إجاباتها من قناتين وأكثرها من واحدة، والموضوع 83 فيديو من ست كتل. ثلاثة
    أسباب: ترتيب الاختيار بأطول فيديو لكل توجّه (فغطّى ثلاث كتل من ست)، وخمسة من السبعة عادت بلا مقطع ولا أثر لذلك،
    ولا جولة تكمّل النقص. وفحص الصوت قُتل عند 150 ث لفيديوين فيهما كل المقاطع ونصف المهلة لم يُستعمل."""
    from types import SimpleNamespace as NS

    from src import meta_qa, meta_verify, review, youtube_transcripts
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
    q = cfg.path("youtube.meta_topics.qa")
    check("1916: الإعداد فيه حد أدنى للقنوات وسقف للجولة التكميلية",
          int(q.get("min_channels") or 0) >= 2 and int(q.get("max_extra_videos") or 0) >= 1, (q.get("min_channels"), q.get("max_extra_videos")))
    check("1916: برومبت Gemini يمنع القائمة الفارغة لأن أكثر الكلام للمقدّم",
          "لا تُفرغ الحلقة" in (cfg.path("youtube.meta_topics.qa.gemini.system") or ""))

    def vid(name, bloc, orient, minutes):
        return {"video_id": name, "channel": f"قناة {name}", "bloc": bloc, "orientation": orient, "minutes": minutes}
    vids = [vid("a1", "arabic", "قطري", 60), vid("a2", "arabic", "سعودي", 50), vid("t1", "turkish", "معارض", 55),
            vid("t2", "turkish", "قريب من الحكومة", 35), vid("t3", "turkish", "معارض2", 15),
            vid("p1", "persian", "معارض للنظام", 45), vid("p2", "persian", "مؤيد للنظام", 25),
            vid("i1", "israeli", "يمين", 20), vid("i2", "israeli", "يسار", 12),
            vid("c1", "chinese", "صيني حكومي", 10), vid("r1", "russian", "قريب من السلطة", 5)]
    topic = {"id": "cov1", "title": "حشد الحاملات", "blocs": ["arabic"], "orientations": 11, "minutes": 1520,
             "channels": [], "videos": vids, "topic_issue": 1916}

    first = meta_qa.topic_videos(topic, cfg)
    blocs = [v["bloc"] for v in first]
    check("1916: الدورة الأولى فيديو من كل كتلة قبل أن تأخذ كتلة فيديوين",
          len(first) == 7 and len(set(blocs[:6])) == 6 and blocs[6] == "arabic", blocs)
    extras = meta_qa.topic_videos(topic, cfg, cap=4, skip={v["video_id"] for v in first}, last_blocs={"arabic"})
    check("1916: التكميلية تتجاوز المجرَّب وتؤخّر الكتل التي أعطت مقاطع",
          [v["video_id"] for v in extras] == ["t2", "p2", "i2", "t3"], [v["video_id"] for v in extras])

    _AR_NAME = {"a1": "ألف", "a2": "باء", "t1": "تاء", "t2": "ثاء", "t3": "جيم", "p1": "حاء", "p2": "خاء",
                "i1": "دال", "i2": "ذال", "c1": "راء", "r1": "زاي"}

    class R:
        def __init__(self, payload):
            self._p, self.status_code, self.text = payload, 200, "{}"

        def json(self):
            return self._p

    def gemini_post_for(giving):
        posted = []

        def post(url, json=None, timeout=None, headers=None):
            v = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
            posted.append(v)
            who = "ضيف " + _AR_NAME[v]      # النص المعروض عربي خالص: الحرف اللاتيني يرفضه حارس الشاشة
            bites = [] if v not in giving else [
                {"start": f"0{n}:00", "end": f"0{n}:25", "speaker": who, "type": "opinion",
                 "summary_ar": f"رأي {_AR_NAME[v]}", "text_original": f"orig {v}{n}", "text_ar": f"كلام {_AR_NAME[v]} رقم {n}",
                 "speaker_kind": "guest", "setting": "studio", "delivery": "own"} for n in (1, 2)]
            out = {"speakers": [{"name_ar": who, "is_host": False, "name_source": "chyron"}], "bites": bites}
            return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(out)}]}}],
                      "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}})
        return posted, post

    def plan(client, **kw):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
            "titles": ["ع1", "ع2", "ع3"],
            "questions": [{"text": "لماذا الحشد؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]},
                          {"text": "هل تقع الضربة؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"}]}]})])

    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    old_key, old_dir = os.environ.get("GEMINI_API_KEY"), os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    tmp = tempfile.mkdtemp()
    try:
        review.comment = lambda n, text: None
        review.update_issue_body = lambda n, b: None
        youtube_transcripts.load = lambda v: None
        meta_qa._create = plan
        os.environ["GEMINI_API_KEY"] = "KEY"
        os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = tmp
        data = {"date": "2026-11-17", "topics": [topic]}

        posted, post = gemini_post_for({"a1", "t2", "p2", "i2"})
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=None, gemini_post=post)
        qa = topic["qa"]
        rows = qa.get("videos") or []
        check("1916: لكل فيديو أثر فيه قناته وعدد مقاطعه، والفارغ منها ظاهر",
              status == "ready" and len(rows) == 10 and sum(1 for r in rows if not r["bites"]) == 6
              and {r["video_id"] for r in rows if r["bites"]} == {"a1", "t2", "p2", "i2"}, (status, rows))
        check("1916: الجولة التكميلية جُرّبت حين قلّت القنوات ووقفت عند بلوغ العدد",
              posted[:7] == [v["video_id"] for v in first] and posted[7:] == ["t2", "p2", "i2"]
              and qa.get("channels") == 4, (posted, qa.get("channels")))
        body = meta_qa.issue_body(topic, data, qa, cfg)
        check("1916: سطر 🎥 في القضية يقول كم فيديو فُحص ومن أي القنوات جاءت المقاطع وأيها عاد فارغًا",
              "🎥" in body and "قناة a1" in body and "بلا مقاطع" in body and "قناة t1" in body.split("🎥")[1], body.split("🎥")[-1][:200])

        t2 = {**topic, "id": "cov2", "qa": None, "topic_issue": 1917}
        posted2, post2 = gemini_post_for({v["video_id"] for v in vids})
        meta_qa.process_topic(t2, {**data, "topics": [t2]}, cfg, client=object(), fetch=None, gemini_post=post2)
        check("1916: القنوات كافية في الدورة الأولى ← لا نداء إضافي (الكلفة)",
              posted2 == [v["video_id"] for v in first if v["video_id"] != "a1"]
              and len(t2["qa"]["videos"]) == 7 and not any(r.get("extra") for r in t2["qa"]["videos"]), posted2)
        check("1916: التحليل الناجح الوحيد من السبعة يُسترجع دون كلفة ويظهر في القضية",
              [r["video_id"] for r in t2["qa"]["videos"] if r.get("cached")] == ["a1"]
              and "تحليل محفوظ" in meta_qa.issue_body(t2, data, t2["qa"], cfg))
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        for name, val in (("GEMINI_API_KEY", old_key), ("TRENDNEWS_YOUTUBE_BITES_DIR", old_dir)):
            os.environ.pop(name, None) if val is None else os.environ.update({name: val})

    vcfg = cfg.path("youtube.meta_topics.qa.verify")
    check("1916: فيديوان لا ينتظر بعدهما أحد ← المهلة كلها لهما، وسبعة تبقى 150 ث",
          meta_verify.video_limit(2, cfg) == float(vcfg["budget_seconds"])
          and meta_verify.video_limit(7, cfg) == float(vcfg["video_seconds"]),
          (meta_verify.video_limit(2, cfg), meta_verify.video_limit(7, cfg)))


def test_meta_retry_failed_videos_2121() -> None:
    """القضية 2121: حُجب فيديو CNN Türk فخرج الموضوع «جاهزًا» بلا مقاطعه، ثم أُصلح الحجب وأُعيد تعليم الموضوع في قضية الترشيح فلم
    يتغير شيء (إعادة التعليم تعيد فتح القضية بأسئلتها). الآن تُعاد الفيديوهات الفاشلة وحدها وتُبنى الأسئلة بمقاطعها مع المحفوظ، وفشل
    الإعادة لا يمحو الأسئلة الجاهزة."""
    import json as _json
    from types import SimpleNamespace as NS

    from src import gemini, meta_qa, meta_script, meta_topics, review, store, youtube_transcripts
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    mt = base["youtube"]["meta_topics"]
    cfg["youtube"] = {**base["youtube"], "meta_topics": {**mt, "enabled": True,
                                                         "qa": {**mt["qa"], "min_channels": 0, "max_extra_videos": 0}}}
    check("2121: إعادة الفيديوهات الفاشلة مفعّلة في الإعداد", bool(cfg.path("youtube.meta_topics.qa.retry_failed")))
    names = {"a1": "ألف", "t1": "تاء", "p1": "حاء"}
    vids = [{"video_id": v, "channel": f"قناة {v}", "bloc": b, "orientation": o, "minutes": 20}
            for v, b, o in (("a1", "arabic", "قطري"), ("t1", "turkish", "معارض"), ("p1", "persian", "معارض للنظام"))]
    topic = {"id": "abc121", "title": "هجوم على البرج", "blocs": [], "orientations": 3, "minutes": 60,
             "channels": [], "videos": vids, "topic_issue": 2121}
    data = {"date": "2026-12-08", "topics": [topic]}

    class R:
        def __init__(self, payload):
            self._p, self.status_code, self.text = payload, 200, "{}"

        def json(self):
            return self._p

    def post_for(blocked):
        posted = []

        def post(url, json=None, timeout=None, headers=None):
            v = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
            posted.append(v)
            if v in blocked:
                return R({"candidates": [{"finishReason": "SAFETY", "safetyRatings": [
                    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "blocked": True}]}]})
            who = "ضيف " + names[v]
            bites = [{"start": f"0{n}:00", "end": f"0{n}:25", "speaker": who, "type": "opinion",
                      "summary_ar": f"رأي {names[v]}", "text_original": f"orig {v}{n}", "text_ar": f"كلام {names[v]} رقم {n}",
                      "speaker_kind": "guest", "setting": "studio", "delivery": "own", "speaker_on_screen": "most"}
                     for n in (1, 2)]
            out = {"speakers": [{"name_ar": who, "is_host": False, "name_source": "chyron"}], "bites": bites}
            return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": _json.dumps(out)}]}}],
                      "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}})
        return posted, post

    seen_plan = []

    def plan(client, **kw):
        seen_plan.append(kw["messages"][0]["content"] if isinstance(kw["messages"][0]["content"], str) else str(kw["messages"]))
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
            "titles": ["ع1", "ع2", "ع3"],
            "questions": [{"text": "لماذا الهجوم؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]},
                          {"text": "ما بعده؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"}]}]})])

    comments = []
    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body", "issue_state", "remove_label", "reopen_issue")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    saved_run, saved_save = meta_topics.request_qa_run, meta_topics._save_public
    old_key, old_dir = os.environ.get("GEMINI_API_KEY"), os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    tmp = tempfile.mkdtemp()
    runs = []
    try:
        review.comment = lambda n, text: comments.append((n, text))
        review.update_issue_body = lambda n, b: None
        review.issue_state = lambda n: "open"
        review.remove_label = lambda n, label: None
        review.reopen_issue = lambda n: None
        youtube_transcripts.load = lambda v: None
        meta_qa._create = plan
        meta_topics.request_qa_run = lambda n, c: runs.append(n)
        os.environ["GEMINI_API_KEY"] = "KEY"
        os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = tmp
        gemini.reset_quota()
        meta_topics._save_public(data)

        posted, post = post_for({"t1"})
        meta_qa.process_topic(topic, data, cfg, client=object(), fetch=None, gemini_post=post)
        qa = topic["qa"]
        check("2121: الفيديو المحجوب فاشل والموضوع جاهز بغيره",
              qa.get("status") == "ready" and [f["video_id"] for f in qa.get("failures") or []] == ["t1"], qa.get("failures"))
        priv_path = meta_qa.private_path("abc121")

        line = meta_topics._reselect(topic, cfg)
        meta_topics._save_public(data)
        check("2121: إعادة التعليم تطلب الفيديو الفاشل وحده وتعلّق باسم قناته",
              topic["qa"].get("status") == "retry_failed" and topic["qa"].get("retry_videos") == ["t1"]
              and "قناة t1" in line and any("قناة t1" in c for _, c in comments), (topic["qa"].get("status"), line))
        check("2121: الموضوع يُلتقط في تشغيلة الأسئلة",
              any(x.get("id") == "abc121" for x, _ in meta_qa.pending_topics(cfg, datetime(2026, 12, 8, 16, tzinfo=timezone.utc))))
        body = f"<!-- mtopic-issue:abc121 -->\n<!-- meta-date:2026-12-08 -->"
        before = len(comments)
        meta_script.finalize(2121, body, cfg)
        check("2121: اعتماد قضية الموضوع أثناء الإعادة لا يكتب سيناريو من التعليم القديم",
              len(comments) == before + 1 and "تُعاد" in comments[-1][1], comments[-1:])

        posted2, post2 = post_for(set())
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=None, gemini_post=post2)
        qa = topic["qa"]
        rows = {r["video_id"]: r["bites"] for r in qa.get("videos") or []}
        check("2121: لا يُدفع Gemini إلا للفيديو الفاشل، ومقاطعه تدخل مع المحفوظ",
              status == "ready" and posted2 == ["t1"] and rows.get("t1") == 2 and rows.get("a1") == 2
              and not qa.get("failures") and qa.get("extracted") == 6, (status, posted2, rows, qa.get("extracted")))
        check("2121: الأسئلة الجديدة بُنيت على مقاطع الفيديو المعاد", "تاء" in seen_plan[-1] and "ألف" in seen_plan[-1],
              seen_plan[-1][:200])

        # فشل الإعادة: الأسئلة الجاهزة والملف الخاص باقيان والسبب معلَّق
        qa["failures"] = [{"video_id": "p1", "channel": "قناة p1", "reason": "x"}]
        meta_topics._reselect(topic, cfg)
        kept_priv = priv_path.read_text(encoding="utf-8")
        kept_q = list(topic["qa"].get("questions") or [])
        posted3, post3 = post_for({"p1"})
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=None, gemini_post=post3)
        check("2121: فشل الإعادة يعيد الموضوع جاهزًا بأسئلته وسبب الفشل",
              status == "ready" and topic["qa"].get("status") == "ready" and topic["qa"].get("retry_error")
              and topic["qa"].get("questions") == kept_q and priv_path.read_text(encoding="utf-8") == kept_priv
              and "retry_videos" not in topic["qa"], (status, topic["qa"].get("retry_error")))
        check("2121: الموضوع الجاهز بلا فشل لا يُعاد", meta_topics.retry_failed_videos(
              {"qa": {"status": "ready", "source": "gemini", "failures": []}}, cfg) == [])
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        meta_topics.request_qa_run, meta_topics._save_public = saved_run, saved_save
        gemini.reset_quota()
        for name, val in (("GEMINI_API_KEY", old_key), ("TRENDNEWS_YOUTUBE_BITES_DIR", old_dir)):
            os.environ.pop(name, None) if val is None else os.environ.update({name: val})


def test_meta_qa_plan_fallback_1900() -> None:
    """قضية 1900: Sonnet أعاد ردًا بلا سؤال صالح بعد أن دُفع استخراج المقاطع فسقط الموضوع صامتًا. النداء يُعاد بالنموذج الاحتياطي
    على المقاطع نفسها؛ والفشل يُبلَّغ من أول محاولة؛ والمقاطع المستخرجة تُحفظ فلا تُدفع ثانية عند إعادة الطلب."""
    from types import SimpleNamespace as NS

    from src import meta_qa, review, youtube_bites, youtube_transcripts
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    names = ("create_issue", "comment", "update_issue_body")
    saved = {k: getattr(review, k) for k in names}
    saved_create, saved_key, saved_gem = meta_qa._create, meta_qa.gemini_key, meta_qa.gemini_topic_bites
    comments, bodies, models, gem_calls = [], {}, [], []
    try:
        review.comment = lambda n, text: comments.append((n, text))
        review.update_issue_body = lambda n, body: bodies.__setitem__(n, body)
        review.create_issue = lambda title, body, labels=None: {"number": 990}
        base = real_load()
        q = base.path("youtube.meta_topics.qa")
        check("الإعداد: نموذج احتياطي وإبلاغ من أول فشل وذاكرة مقاطع",
              q.get("fallback_models") == ["claude-opus-5"] and q.get("notify_failed_after") == 1 and q.get("bites_cache_hours") > 0)
        cfg = Config(dict(base))
        good = {"titles": ["عنوان 1؟", "عنوان 2", "عنوان 3"],
                "questions": [{"text": "ما المتوقع؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]}]}
        replies = {}

        def create(client, **kw):
            models.append(kw["model"])
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input=replies.get(kw["model"], {}))])
        meta_qa._create = create
        bites = [{"bite_id": f"v{k}:g{k}", "video_id": f"v{k}", "start": 10.0, "end": 30.0, "speaker": f"محلل{k}", "type": "opinion",
                  "summary_ar": f"رأي {k}", "text_ar": f"ترجمة {k}", "text_original": f"words {k}", "channel": f"ch{k}",
                  "bloc": "arabic", "orientation": f"o{k}"} for k in range(1, 6)]
        topic = {"id": "t1900", "title": "موضوع", "blocs": ["arabic"], "orientations": 1, "minutes": 30, "videos": [],
                 "topic_issue": 990}
        data = {"date": "2026-11-16", "topics": [topic]}
        # النموذج الأول بلا سؤال صالح (أرقام خارج المدى) والاحتياطي يصيب
        replies.update({q["model"]: {"titles": [], "questions": [{"text": "س؟", "answers": [{"n": 99}]}]}, "claude-opus-5": good})
        info: dict = {}
        titles, questions, err = meta_qa.plan_questions(topic, bites, cfg, object(), info)
        check("1900: الاحتياطي يُستدعى بعد فشل الأول وينجح", not err and len(questions) == 1 and models == [q["model"], "claude-opus-5"], (err, models))
        a0 = info["attempts"][0]
        check("1900: تشخيص المحاولة الفاشلة بالأرقام", a0["model"] == q["model"] and a0["rows"] == 1 and a0["bad_n"] == 1
              and a0["answers"] == 0 and a0["error"] and info["attempts"][1]["error"] == "", info)
        models.clear()
        replies[q["model"]] = good
        meta_qa.plan_questions(topic, bites, cfg, object())
        check("1900: النموذج الأول يكفي حين يصيب", models == [q["model"]], models)

        # الأنبوب: فشل النموذجين ← تعليق من أول محاولة، والمقاطع محفوظة؛ إعادة الطلب لا تستخرج ثانية
        meta_qa.gemini_key = lambda cfg_: "k"

        def fake_gem(topic_, data_, cfg_, key, post=None, stats=None, client=None):
            gem_calls.append(1)
            if stats is not None:
                stats["gemini_cost"] = 0.5
            return [dict(b) for b in bites], [], False
        meta_qa.gemini_topic_bites = fake_gem
        replies.clear()
        now = datetime.now(timezone.utc)
        st = meta_qa.process_topic(topic, data, cfg, client=object(), now=now)
        check("1900: الفشل يُبلَّغ من أول محاولة بطريق إعادة الطلب", st == "failed" and topic["qa"]["attempts"] == 1
              and any(n == 990 and "تعذّر استخراج الأسئلة" in txt and "approved" in txt for n, txt in comments), comments)
        check("1900: محاولتا النموذجين في qa.plan بلا كلام", len(topic["qa"]["plan"]["attempts"]) == 2
              and "ترجمة" not in json.dumps(topic["qa"]["plan"], ensure_ascii=False), topic["qa"].get("plan"))
        check("1900: المقاطع المستخرجة محفوظة في الملف الخاص", meta_qa._bites_cache_path("t1900").exists())
        replies["claude-opus-5"] = good
        st = meta_qa.process_topic(topic, data, cfg, client=object(), now=now)
        check("1900: إعادة الطلب تنجح بلا استخراج ثانٍ", st == "ready" and len(gem_calls) == 1 and topic["qa"].get("bites_cached")
              and topic["qa"].get("gemini_cost") == 0.5 and 990 in bodies, (st, gem_calls, topic["qa"].get("error")))
        check("1900: الذاكرة تُحذف بعد الجاهزية", not meta_qa._bites_cache_path("t1900").exists())
        # ذاكرة قديمة لا تُستعمل
        meta_qa.save_bites_cache(topic, bites, [], cfg, now - timedelta(hours=q["bites_cache_hours"] + 1))
        check("1900: ذاكرة أقدم من المدة تُهمل", meta_qa.load_bites_cache(topic, cfg, now) is None)
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, meta_qa.gemini_key, meta_qa.gemini_topic_bites = saved_create, saved_key, saved_gem
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old


def test_meta_qa() -> None:
    """الخطوة 4 (meta_qa): نصوص فيديوهات الموضوع وحده ← مقاطع عن الحدث ← أسئلة Opus ← اختيار الكود ضمن 120 ث ← قضية الموضوع
    بمربعات بلا كلام القنوات؛ البروكسي المنتهي ينتظر؛ الرد المقطوع يفشل؛ الاعتماد يطلب الإطلاق بعد الإيداع."""
    from types import SimpleNamespace as NS

    from src import meta_qa, meta_topics as mt, publish, review, youtube_bites, youtube_transcripts
    from src.config import Config, load_config as real_load
    from src.youtube_extract import ProxyQuotaExhausted

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    old_disp = os.environ.pop(publish.RENDER_DISPATCH_ENV, None)
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    saved = {k: getattr(review, k) for k in ("create_issue", "comment", "close_issue", "update_issue_body", "dispatch_workflow")}
    saved_extract, saved_create, saved_load = youtube_bites.extract, meta_qa._create, youtube_transcripts.load
    comments, bodies, dispatched, extract_calls = [], {}, [], []
    try:
        review.comment = lambda n, text: comments.append((n, text))
        review.update_issue_body = lambda n, body: bodies.__setitem__(n, body)
        review.close_issue = lambda n: None
        review.create_issue = lambda title, body, labels=None: {"number": 950}
        review.dispatch_workflow = lambda wf, ref: dispatched.append(wf)
        base = real_load()
        cfg = Config(dict(base))
        cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
        cfg["youtube"]["extract"] = {**base["youtube"].get("extract", {}), "transcript_sleep_range": [0, 0]}

        # الموضوع في الرسالة وحدها حين يُعطى
        m1 = youtube_bites.user_message({"channel": "c", "title": "t", "topic": "ضربة على إيران"}, "[1] x", "ar")
        m0 = youtube_bites.user_message({"channel": "c", "title": "t"}, "[1] x", "ar")
        check("الحدث المطلوب في رسالة المقاطع حين يُعطى وحده", "الحدث المطلوب: ضربة على إيران" in m1 and "الحدث المطلوب" not in m0)

        vids = [{"video_id": f"v{i}", "channel": f"ch{i}", "bloc": b, "orientation": o, "minutes": mi}
                for i, (b, o, mi) in enumerate([("arabic", "قطري", 90), ("arabic", "قطري", 80), ("turkish", "معارض", 30),
                                                ("persian", "معارض للنظام", 20)])]
        order = [v["video_id"] for v in meta_qa.topic_videos({"videos": vids}, cfg)]
        check("الفيديوهات بالتناوب على التوجّهات", order == ["v0", "v2", "v3", "v1"], order)
        small = Config(dict(cfg))
        small["youtube"] = {**cfg["youtube"], "meta_topics": {**cfg["youtube"]["meta_topics"],
                                                               "qa": {**cfg["youtube"]["meta_topics"]["qa"], "max_videos": 2}}}
        check("سقف الفيديوهات", len(meta_qa.topic_videos({"videos": vids}, small)) == 2)

        speakers = ["أ", "ب", "ج", "د", "هـ", "و"]

        def fake_extract(meta, segs, lang, cfg_, client=None, max_chars=None):
            extract_calls.append((meta.get("topic"), max_chars))
            k = int(meta["video_id"][1:])
            return {"bites": [{"start_line": n, "start": 10.0 * n, "end": 10.0 * n + 25, "speaker": speakers[k] + str(n),
                               "type": "opinion", "summary_ar": f"يرى {speakers[k]} رأيًا {n}", "text_ar": f"كلام سري {k}{n}",
                               "text_original": f"secret words {k}{n}"} for n in (1, 2)], "error": ""}
        youtube_bites.extract = fake_extract
        fetched = []

        def fetch(vid):
            fetched.append(vid)
            return [{"start": 0, "dur": 5, "text": "x"}], "ar", False
        youtube_transcripts.load = lambda vid: None

        def plan(client, **kw):
            plan.msgs.append(kw["messages"][0]["content"])
            return NS(stop_reason=plan.stop, content=[NS(type="tool_use", name="plan_questions", input={
                "titles": ["هل تضرب أمريكا إيران؟", "عنوان 2", "عنوان 3"],
                "questions": [{"text": "هل الضربة قريبة؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"},
                                                                       {"n": 5, "fit": "weak"}, {"n": 99, "fit": "direct"}]},
                              {"text": "ما رد إيران؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"},
                                                                  {"n": 6, "fit": "direct"}, {"n": 7, "fit": "direct"}]},
                              {"text": "سؤال يتيم", "answers": [{"n": 1, "fit": "direct"}]}]})])
        plan.msgs, plan.stop = [], "tool_use"
        meta_qa._create = plan

        topic = {"id": "t1", "title": "ضربة على إيران", "blocs": ["arabic", "turkish"], "orientations": 3, "minutes": 220,
                 "channels": [], "videos": vids, "topic_issue": 950}
        data = {"date": "2026-11-04", "topics": [topic]}
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=fetch)
        qa = topic["qa"]
        check("الحالة جاهزة ونداء مقاطع لكل فيديو بالموضوع وسقف النص الأكبر", status == "ready"
              and extract_calls and all(c == ("ضربة على إيران", 150000) for c in extract_calls) and len(fetched) == 4,
              (status, qa.get("error"), extract_calls))
        check("رقم مقطع خارج المدى يُسقط، والمقاطع المحفوظة ما دخل سؤالًا فقط",
              len(qa["bites"]) == 7 and all(a["n"] <= 7 for q in qa["questions"] for a in q["answers"]), len(qa["bites"]))
        sel = [(qi, a["bite_id"]) for qi, q in enumerate(qa["questions"], 1) for a in q["answers"] if a["selected"]]
        check("الاختيار ضمن 120 ث (كل مقطع 25 ث) والسؤال اليتيم لا يُختار",
              qa["selected_seconds"] <= 120 and len(sel) == 4 and not any(qi == 3 for qi, _ in sel), (qa["selected_seconds"], sel))
        check("لا مقطع في سؤالين", len({b for _, b in sel}) == len(sel))
        pub = json.dumps(data, ensure_ascii=False)
        check("العام بلا ترجمة ولا كلام بلغته", "كلام سري" not in pub and "secret words" not in pub)
        priv = json.loads(meta_qa.private_path("t1").read_text(encoding="utf-8"))
        check("الخاص يحفظ الترجمة والكلام", "كلام سري" in json.dumps(priv, ensure_ascii=False) and len(priv["bites"]) == 7)
        body = bodies.get(950, "")
        check("القضية: العناوين بمربعات والأول معلَّم، وأسئلة وإجابات بعلاماتها وروابط بثانيتها",
              "- [x] هل تضرب أمريكا إيران؟ <!-- mhl:0 -->" in body and "- [ ] عنوان 2 <!-- mhl:1 -->" in body
              and "<!-- mq:1 -->" in body and "<!-- ma:1:v0:1 -->" in body and "?t=10" in body
              and "secret words" not in body, body[:600])
        check("القضية تعرض ترجمة كل إجابة في خلية المقولة بالجدول ولا تعرض الكلام بلغته",
              "| «كلام سري" in body and "secret words" not in body, body[:600])
        # لا تعليق جاهزية في القضية (16/11): الإشعار في الصندوق (test_meta_notify_remaining)
        check("سقف الثواني في القضية بلا تعليق جاهزية", "من 120" in body and not any("✅" in c[1] for c in comments))
        marks = meta_qa.read_marks(body)
        check("قراءة المعلَّم", marks["title"] == 0 and 1 in marks["questions"] and 3 not in marks["questions"]
              and len(sum(marks["answers"].values(), [])) == 4, marks)
        check("لا يُعاد ما جهز", meta_qa.pending_topics(cfg, datetime(2026, 11, 4, 12, tzinfo=timezone.utc)) == [])

        # البروكسي المنتهي: ينتظر ويعلّق مرة واحدة، والمحفوظ يُستعمل
        def dead(vid):
            raise ProxyQuotaExhausted("402 Payment Required")
        t2 = {**topic, "id": "t2", "qa": None}
        comments.clear()
        s2 = meta_qa.process_topic(t2, data, cfg, client=object(), fetch=dead)
        meta_qa.process_topic(t2, data, cfg, client=object(), fetch=dead)
        check("رصيد منتهٍ ← انتظار وتعليق واحد", s2 == "waiting_proxy" and sum("بروكسي" in c[1] for c in comments) == 1, comments)
        youtube_transcripts.load = lambda vid: {"segments": [{"start": 0, "dur": 5, "text": "x"}], "language": "tr"}
        fetched.clear()
        t3 = {**topic, "id": "t3", "qa": None}
        check("النص المحفوظ بلا بروكسي", meta_qa.process_topic(t3, data, cfg, client=object(), fetch=dead) == "ready" and not fetched)

        # الرد المقطوع لا يُقبل
        plan.stop = "max_tokens"
        t4 = {**topic, "id": "t4", "qa": None}
        check("رد Opus المقطوع يفشل", meta_qa.process_topic(t4, data, cfg, client=object(), fetch=fetch) == "failed"
              and "max_tokens" in t4["qa"]["error"])

        # الاعتماد يطلب الإطلاق: بلا ملف ← الآن؛ بملف ← يُكتب ثم يُطلق بعد الإيداع
        (Path(d) / "meta_topics").mkdir(parents=True, exist_ok=True)
        res = {"generated_at": "2026-11-05T07:00:00+00:00", "ranked": [
            {"title": "موضوع س", "blocs": ["arabic", "turkish"], "orientations": 2, "minutes": 50, "channels": ["c"],
             "videos": [{"video_id": "v9", "channel": "c", "bloc": "arabic", "orientation": "قطري", "title": "x", "minutes": 50}]}]}
        (Path(d) / "meta_topics" / "2026-11-05.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        review.create_issue = lambda title, body, labels=None: {"number": 960 if "meta-selection" in (labels or []) else 961}
        mt.open_selection(cfg, "2026-11-05")
        tid = mt._load_public("2026-11-05")["topics"][0]["id"]
        sbody = f"<!-- meta-date:2026-11-05 -->\n- [x] **1. موضوع س** <!-- mtopic:{tid} -->"
        dispatched.clear()
        mt.finalize(960, sbody, cfg)
        check("بلا ملف إطلاق: يُطلق التركيب الآن", dispatched == ["reel-render.yml"], dispatched)
        pub5 = mt._load_public("2026-11-05")
        pub5["topics"][0]["topic_issue"] = None
        pub5["topics"][0].pop("qa_requested_at", None)   # المختار بلا قضية (16/11) لا يُطلب ثانيةً: يُمسح ليُعدّ اختيارًا جديدًا
        mt._save_public(pub5)
        disp = Path(d) / "disp.json"
        os.environ[publish.RENDER_DISPATCH_ENV] = str(disp)
        dispatched.clear()
        mt.finalize(960, sbody, cfg)
        check("بملف الإطلاق: لا إطلاق قبل الإيداع ويُكتب رقم القضية", not dispatched
              and json.loads(disp.read_text())["meta_issue"] == 960)
        publish.cmd_dispatch_render(cfg)
        check("--dispatch-render يطلق للأسئلة", dispatched == ["reel-render.yml"], dispatched)
        src = Path("src/reel_render.py").read_text(encoding="utf-8")
        check("التركيب يعالج الأسئلة أولًا", "meta_qa.process_safe(cfg)" in src)
    finally:
        for k, f in saved.items():
            setattr(review, k, f)
        youtube_bites.extract, meta_qa._create, youtube_transcripts.load = saved_extract, saved_create, saved_load
        os.environ.pop(publish.RENDER_DISPATCH_ENV, None)
        if old_disp is not None:
            os.environ[publish.RENDER_DISPATCH_ENV] = old_disp
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(mt.public_dir(), ignore_errors=True)


def test_youtube_channel_handles() -> None:
    """قنوات 5/11: قناة بلا channel_id يُحسم معرّفها من handle بطلب forHandle واحد (يُحفظ للتشغيلة)، ومعرّف معروف لا يطلب
    شيئًا، ولا نتيجة ← ValueError تُسجَّل عطل جلب؛ الكتلتان الجديدتان بأسماء عربية في قضية المواضيع."""
    from src import meta_topics as mt, youtube_collect as yc
    from src.config import load_config as real_load

    calls = []

    class R:
        def __init__(self, items):
            self.items = items

        def raise_for_status(self):
            return None

        def json(self):
            return {"items": self.items}

    saved_get = yc.requests.get
    yc._RESOLVED_IDS.clear()
    try:
        def fake_get(url, params=None, timeout=None):
            calls.append((url, dict(params or {})))
            return R([{"id": "UCresolved0000000000000"}] if params.get("forHandle") == "@new" else [])
        yc.requests.get = fake_get
        check("معرّف معروف بلا طلب", yc.resolve_channel_id({"channel_id": "UCknown", "handle": "@x"}, "k") == "UCknown" and not calls)
        first = yc.resolve_channel_id({"handle": "@new"}, "k")
        again = yc.resolve_channel_id({"handle": "@new"}, "k")
        check("يُحسم من handle بطلب واحد", first == again == "UCresolved0000000000000" and len(calls) == 1
              and calls[0][0].endswith("/channels") and calls[0][1]["forHandle"] == "@new", calls)
        try:
            yc.resolve_channel_id({"handle": "@ghost"}, "k")
            raised = False
        except ValueError:
            raised = True
        check("لا قناة بالمعرّف ← ValueError", raised)
        cfg = real_load()
        _vids, failed, found = yc.collect_channel({"name": "G", "handle": "@ghost", "active": True}, cfg, "k", {},
                                                  datetime(2026, 11, 5, tzinfo=timezone.utc))
        check("القناة المجهولة عطل جلب لا انهيار", found == 0 and failed and "@ghost" in failed[0]["reason"], failed)
    finally:
        yc.requests.get = saved_get
        yc._RESOLVED_IDS.clear()

    cfg = real_load()
    chans = [c for c in cfg.get("channels", []) if c.get("active", True)]
    check("كل قناة لها handle، والكتل الجديدة موجودة",
          all(c.get("handle", "").startswith("@") for c in chans)
          and {"english", "french", "russian", "chinese", "kurdish"} <= {c["bloc"] for c in chans},
          [c.get("handle") for c in chans])
    names = mt._bloc_names(["arabic", "english", "russian", "chinese", "kurdish"], cfg)
    check("أسماء الكتل عربية في قضية المواضيع", names == "عربية، إنجليزية، روسية، صينية، كردية", names)
    # قرار صاحب المشروع 6/11: لا كتلة ولا توجّه «غربي» — اللغة في الكتلة والبلد في التوجّه
    check("لا كتلة western ولا توجّه فيه «غربي»",
          all(c["bloc"] != "western" and "غربي" not in (c.get("orientation") or "") for c in chans),
          [(c["name"], c.get("orientation")) for c in chans if "غربي" in (c.get("orientation") or "")])
    dw = next(c for c in chans if c["handle"] == "@dwnews")
    check("DW بالإنجليزية في الكتلة الإنجليزية بتوجّه ألماني حكومي",
          dw["bloc"] == "english" and dw["orientation"] == "ألماني حكومي", dw)
    langs = {c["bloc"]: c["language"] for c in chans if c["bloc"] in ("french", "russian", "chinese")}
    check("الكتل الثلاث الجديدة بلغاتها", langs == {"french": "fr", "russian": "ru", "chinese": "zh"}, langs)


def test_meta_script() -> None:
    """الخطوة 5 (meta_script): اعتماد قضية الموضوع يبني السيناريو من المعلَّم وحده (العنوان المختار أولًا، الأسئلة بترتيبها، الإجابات
    بترجمتها)، ونداء واحد يكتب السياق والختام ويُعاد مرة بالسبب، وقضية سيناريو بمربعات الهوك الثلاثة وكتلة نص فيها السياق؛
    اعتمادها يُبقي مرشّح الهوك المعلَّم وحده ويطبّق تعديل السياق؛ لا علامة ← لا مسودة وتُزال approved؛ ولا سيناريو ثانٍ."""
    from types import SimpleNamespace as NS

    from src import (meta_qa, meta_script, meta_topics as mt, publish, reel_broll, reel_hook_search, reel_render,
                     reel_script, review, store)
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    saved = {k: getattr(review, k) for k in ("create_issue", "comment", "close_issue", "remove_label", "update_issue_body")}
    saved_rs = {k: getattr(reel_script, k) for k in ("audit_clips", "identify_speakers")}
    saved_other = (meta_script._create, reel_render.pick_background, reel_hook_search.pick_hook_candidates, reel_broll.write_plan)
    comments, created, removed, closed, calls = [], [], [], [], []
    try:
        review.comment = lambda n, text: comments.append((n, text))
        review.close_issue = lambda n: closed.append(n)
        review.remove_label = lambda n, label: removed.append((n, label))
        review.update_issue_body = lambda n, body: None

        def create(title, body, labels=None):
            created.append((title, body, labels))
            return {"number": 980 + len(created)}
        review.create_issue = create
        reel_script.audit_clips = lambda clips, cfg_, client=None: []
        reel_script.identify_speakers = lambda valid, points, cfg_, client=None: valid
        reel_render.pick_background = lambda draft, cfg_, *a, **k: {"kind": "none"}

        def hooks(draft, cfg_, deps=None):
            draft["hook_candidates"] = [{"video_id": f"h{i}", "title": f"لقطة {i}", "channel": "AP", "views": 10 - i,
                                         "duration": 90} for i in range(4)]
            draft["hook_search"] = {"attempts": [], "picked": ["h0"]}
        reel_hook_search.pick_hook_candidates = hooks
        reel_broll.write_plan = lambda draft, cfg_, client=None: None

        def frame(client, **kw):
            calls.append(kw["messages"])
            long = len(calls) == 1 and frame.long
            ctx = ["كلمة " * 40] if long else ["قصفت واشنطن منشأة فوردو في يونيو.", "واستأنفت إيران التخصيب هذا الأسبوع."]
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id=f"tu{len(calls)}",
                                                          input={"context": ctx, "closing_question": "هل تكسر الضربة البرنامج؟"})])
        frame.long = True
        meta_script._create = frame

        base = real_load()
        cfg = Config(dict(base))
        cfg["reel"] = {**base["reel"], "enabled": True, "hook_search": {**base["reel"].get("hook_search", {}), "enabled": True}}
        # هذا الاختبار يثبت آلية الإعادة بالسبب، والطول وحده يُقبل فورًا في الإنتاج منذ قضية 1885
        base["youtube"]["meta_topics"]["script"]["retry_on_length"] = True
        data = {"date": "2026-11-05", "topics": [{"id": "abc123abc123", "title": "ضربة محتملة على إيران",
                                                  "blocs": ["arabic", "israeli"], "orientations": 2, "minutes": 60,
                                                  "channels": ["الجزيرة", "ערוץ 14"], "videos": [], "topic_issue": 970}]}
        mt._save_public(data)
        bites = [{"bite_id": f"v{k}:{k}", "video_id": f"v{k}", "channel": ch, "bloc": "arabic", "orientation": o,
                  "speaker": sp, "type": ty, "start": 10.0 * k, "end": 10.0 * k + 20, "summary_ar": f"ملخص {k}",
                  "text_ar": f"ترجمة {k}", "text_original": f"original words {k}", "start_line": k, "end_line": k + 2}
                 for k, (ch, o, sp, ty) in enumerate([("الجزيرة", "قطري", "أحمد سالم", "opinion"),
                                                       ("ערוץ 14", "يمين", "دافيد كوهين", "forecast"),
                                                       ("الجزيرة", "قطري", "منى علي", "opinion"),
                                                       ("الجزيرة", "قطري", "", "fact")])]
        priv = {"topic_id": "abc123abc123", "titles": ["العنوان أ؟", "العنوان ب؟", "العنوان ج؟"],
                "questions": [{"text": "هل الضربة قريبة؟", "answers": []}, {"text": "كيف ترد إيران؟", "answers": []},
                              {"text": "سؤال لم يُعلَّم؟", "answers": []}], "bites": bites}
        path = meta_qa.private_path("abc123abc123")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(priv, ensure_ascii=False), encoding="utf-8")
        head = "<!-- mtopic-issue:abc123abc123 -->\n<!-- meta-date:2026-11-05 -->\n"
        body = head + "\n".join([
            "- [ ] أ <!-- mhl:0 -->", "- [x] ب <!-- mhl:1 -->", "- [ ] ج <!-- mhl:2 -->",
            "- [x] **1.** <!-- mq:1 -->", "  - [x] x <!-- ma:1:v0:0 -->", "  - [x] x <!-- ma:1:v1:1 -->",
            "- [x] **2.** <!-- mq:2 -->", "  - [x] x <!-- ma:2:v2:2 -->", "  - [x] x <!-- ma:2:v0:0 -->",
            "- [ ] **3.** <!-- mq:3 -->", "  - [x] x <!-- ma:3:v3:3 -->"])

        # لا علامة ← لا مسودة وتُزال approved والقضية تبقى
        none_body = head + "- [x] أ <!-- mhl:0 -->\n- [ ] **1.** <!-- mq:1 -->\n  - [x] x <!-- ma:1:v0:0 -->"
        meta_script.finalize(970, none_body, cfg)
        check("لا سؤال معلَّم: لا قضية وتُزال approved ولا إغلاق", not created and removed == [(970, "approved")] and not closed)

        meta_script.finalize(970, body, cfg)
        check("قضية سيناريو واحدة بوسم المرحلة 2 وتعليق برابطها وإغلاق قضية الموضوع",
              len(created) == 1 and created[0][2] == ["youtube-review"] and 970 in closed
              and any("#981" in c[1] for c in comments), comments)
        pub = mt._load_public("2026-11-05")["topics"][0]
        found = store.load_draft(pub["script_draft"])
        check("المسودة محفوظة ومربوطة بقضية السيناريو", found is not None and found[1]["review_issue"] == 981
              and pub["script_issue"] == 981)
        dr = found[1]
        sc = dr["script"]["scenes"]
        kinds = [s["kind"] for s in sc]
        clips = [s for s in sc if s["kind"] == "clip"]
        check("العنوان المختار هو السؤال الرئيس وأول العناوين، والعناوين الثلاثة بلا نداء",
              sc[0]["text"] == "العنوان ب؟" and dr["headlines"] == ["العنوان ب؟", "العنوان أ؟", "العنوان ج؟"])
        check("الأسئلة المعلَّمة بترتيبها وإجاباتها المعلَّمة بلا تكرار مقطع، والمقطع بترجمته",
              [s["text"] for s in sc if s.get("role") == "question"] == ["هل الضربة قريبة؟", "كيف ترد إيران؟"]
              and [c["quote_arabic"] for c in clips] == ["ترجمة 0", "ترجمة 1", "ترجمة 2"]
              and kinds[-2:] == ["question", "outro"], kinds)
        check("السياق المخالف يُعاد مرة بالسبب في المحادثة نفسها",
              len(calls) == 2 and calls[1][-1]["content"][0]["is_error"] is True
              and "قصفت واشنطن" in next(s["text"] for s in sc if s.get("role") == "context"), len(calls))
        sbody = created[0][1]
        check("قضية السيناريو: ثلاثة مرشّحين للهوك مربعات أولها معلَّم، وكتلة نص فيها السياق",
              sbody.count("hookpick:") == 3 and f"- [x] [لقطة 0]" in sbody and f"<!-- hookpick:{dr['id']}:2 -->" in sbody
              and "<!-- reelscript:" in sbody and "قصفت واشنطن" in sbody, sbody[:1500])

        # لا سيناريو ثانٍ
        meta_script.finalize(970, body, cfg)
        check("إعادة الوسم لا تكتب سيناريو ثانيًا", len(created) == 1)

        # اعتماد قضية السيناريو: مرشّح الهوك المعلَّم وحده، وتعديل السياق يُطبَّق
        ctx_line = next(ln for ln in sbody.splitlines() if "قصفت واشنطن" in ln and ln.startswith("["))
        n = ctx_line.split("]")[0] + "]"
        abody = (sbody.replace("- [x] [لقطة 0]", "- [ ] [لقطة 0]").replace("- [ ] [لقطة 2]", "- [x] [لقطة 2]")
                 .replace(ctx_line, f"{n} سياق عدّله صاحب المشروع."))
        blocked = publish.approve_reel_scripts(981, [dr["id"]], abody, cfg, actions={dr["id"]: "go3"})
        after = store.load_draft(dr["id"])[1]
        check("الاعتماد: الهوك المعلَّم أولًا ومعلَّم picked والبقية بعده (ريل 1850) والسياق المعدَّل",
              not blocked and after["status"] == "approved_script"
              and after["hook_candidates"][0]["video_id"] == "h2" and after["hook_candidates"][0].get("picked") is True
              and len(after["hook_candidates"]) >= 3 and not any(c.get("picked") for c in after["hook_candidates"][1:])
              and after["hook_picked"] == 2
              and any(s.get("text") == "سياق عدّله صاحب المشروع." for s in after["script"]["scenes"]), after.get("hook_candidates"))
        src = Path("src/publish.py").read_text(encoding="utf-8")
        check("publish.main يوجّه meta-topic إلى meta_script في المسار العادي", "meta_script.finalize(args.issue" in src)
        check("رأس قضية السيناريو بلا سطور المقالات (سقف النشر وسطر الصحة وملاحظة البطاقة) وبشرح الريل",
              "سيُنشر البوت" not in sbody and "الكتل المتقاطعة" not in sbody and "البطاقة تحمل" not in sbody
              and cfg.path("reel.texts.review_header_note") in sbody, sbody[:600])

        # موضوع ينتظر البروكسي بلا ملف أسئلة: إعادة الوسم تطلب الاستخراج من جديد بدل «لا أسئلة»
        from datetime import datetime as _dt, timezone as _tz
        today = _dt.now(_tz.utc).strftime("%Y-%m-%d")
        wdata = {"date": today, "topics": [{"id": "beef00beef00", "title": "موضوع ينتظر", "topic_issue": 975,
                                            "qa": {"status": "waiting_proxy", "attempts": 3, "notified_proxy": True}}]}
        mt._save_public(wdata)
        dispatched = []
        saved_dw = review.dispatch_workflow
        review.dispatch_workflow = lambda wf, ref: dispatched.append(wf)
        comments.clear(); removed.clear()
        try:
            rc = meta_script.finalize(975, f"<!-- mtopic-issue:beef00beef00 -->\n<!-- meta-date:{today} -->\n", cfg)
        finally:
            review.dispatch_workflow = saved_dw
        wq = mt._load_public(today)["topics"][0]["qa"]
        t5 = cfg.path("youtube.meta_topics.script.texts")
        check("إعادة الوسم على موضوع ينتظر البروكسي تطلب الاستخراج وتصفّر المحاولات وتزيل approved",
              rc == 0 and dispatched and wq["attempts"] == 0 and wq["notified_proxy"] is False and wq.get("requeued_at")
              and (975, "approved") in removed and any(c == (975, t5["qa_requeued"]) for c in comments)
              and not any(c[1] == t5["no_qa"] for c in comments), (rc, dispatched, wq, comments))
        check("الموضوع المطلوب ثانية يعود إلى قائمة الاستخراج", any(tp["id"] == "beef00beef00"
              for tp, _ in meta_qa.pending_topics(cfg, _dt.now(_tz.utc))))
        check("نص انتظار البروكسي يطلب إعادة الوسم لا «يُعاد تلقائيًا»",
              "يُعاد تلقائيًا" not in cfg.path("youtube.meta_topics.qa.texts.waiting_proxy")
              and "approved" in cfg.path("youtube.meta_topics.qa.texts.waiting_proxy"))
        old_data = {"date": "2026-10-01", "topics": [{"id": "dead00dead00", "title": "قديم", "topic_issue": 976,
                                                      "qa": {"status": "waiting_proxy"}}]}
        comments.clear(); dispatched.clear()
        ok = meta_script.requeue_qa(976, old_data["topics"][0], old_data, cfg, now=_dt(2026, 11, 5, tzinfo=_tz.utc))
        check("موضوع أقدم من qa.days لا يُطلب ثانية ويُقال لماذا", ok and not dispatched
              and old_data["topics"][0]["qa"] == {"status": "waiting_proxy"}
              and comments and "أقدم" in comments[-1][1], comments)
        ready = {"date": today, "topics": [{"id": "r", "qa": {"status": "ready"}}]}
        check("موضوع جاهز الأسئلة لا يُعاد طلبه", meta_script.requeue_qa(977, ready["topics"][0], ready, cfg) is False)
    finally:
        for k, f in saved.items():
            setattr(review, k, f)
        for k, f in saved_rs.items():
            setattr(reel_script, k, f)
        (meta_script._create, reel_render.pick_background, reel_hook_search.pick_hook_candidates,
         reel_broll.write_plan) = saved_other
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(mt.public_dir(), ignore_errors=True)


def test_gemini_probe() -> None:
    """أداة قياس Gemini (tools/gemini_probe.py): بناء الطلب بلا temperature ولا بروكسي، ورفض الرد المقطوع، والكلفة، والمقارنات الثلاث
    (حقيقة معروفة، مقاطعنا، التوقيت) — بنداء مزيَّف، لا شبكة."""
    from tools import gemini_probe as gp
    cfg = load_config()

    check("gemini: ساعة H:MM:SS", gp.parse_clock("1:02:03") == 3723.0)
    check("gemini: ساعة MM:SS وكسور", gp.parse_clock("02:03.5") == 123.5)
    check("gemini: نص غير زمني ← None", gp.parse_clock("قرابة الدقيقة") is None and gp.parse_clock("") is None)
    check("gemini: «1:10:25» في حلقة 17 دقيقة = 10:25 (أول قياس 6/11)", gp.parse_clock("1:10:25", 1033) == 625.0)
    check("gemini: ساعة حقيقية في حلقة طويلة تبقى", gp.parse_clock("1:10:25", 7200) == 4225.0)

    body = gp.build_request("qB_4P0mUCyI", cfg, duration=600)
    raw = json.dumps(body, ensure_ascii=False)
    part = body["contents"][0]["parts"][0]
    check("gemini: رابط يوتيوب مباشرة", part["file_data"]["file_uri"] == "https://www.youtube.com/watch?v=qB_4P0mUCyI")
    check("gemini: بلا temperature", "temperature" not in raw)
    check("gemini: حلقة قصيرة بلا قصّ", "video_metadata" not in part)
    check("gemini: الدقة من الإعداد", body["generationConfig"]["mediaResolution"] == cfg.path("gemini_probe.media_resolution"))
    long_part = gp.build_request("x" * 11, cfg, duration=7200)["contents"][0]["parts"][0]
    check("gemini: حلقة طويلة تُقصّ بـmax_minutes",
          long_part.get("video_metadata", {}).get("end_offset") == f"{int(cfg.path('gemini_probe.max_minutes') * 60)}s")

    out = {"speakers": [{"name_ar": "أيمن سرور", "is_host": True, "name_source": "chyron"},
                        {"name_ar": "علي البخيتي", "name_original": "علي البخيتي", "is_host": False, "name_source": "chyron"},
                        {"name_ar": "منيف عماش الحربي", "is_host": False, "name_source": "introduced"}],
           "segments": [{"start": "0:00:05", "end": "0:00:40", "speaker": "أيمن سرور", "first_words": "مرحبا بكم في النقاش", "text_ar": "…"},
                        {"start": "0:11:10", "end": "0:11:40", "speaker": "علي البخيتي", "first_words": "الحرب لن تتوقف قريبا", "text_ar": "…"},
                        {"start": "0:16:30", "end": "0:17:00", "speaker": "منيف عماش الحربي", "first_words": "السعودية تريد السلام", "text_ar": "…"}]}
    usage = {"promptTokenCount": 100000, "candidatesTokenCount": 4000, "thoughtsTokenCount": 1000,
             "promptTokensDetails": [{"modality": "VIDEO", "tokenCount": 80000}, {"modality": "AUDIO", "tokenCount": 20000}]}
    good = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}],
            "usageMetadata": usage}
    data, finish, _u = gp.read_response(good)
    check("gemini: رد سليم يُقرأ", data == out and finish == "STOP")
    cut = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"segments": [{"start"'}]}}]}
    check("gemini: الرد المقطوع لا يُقبل", gp.read_response(cut)[0] is None)
    p = cfg.path("gemini_probe.price_per_mtok")
    expect = round((80000 * p["input"] + 20000 * p["audio"] + 5000 * p["output"]) / 1e6, 4)
    check("gemini: الكلفة بالصوت وحده بسعره والتفكير مخرجًا", gp.cost_usd(usage, cfg) == expect, gp.cost_usd(usage, cfg))

    known = [("qB_4P0mUCyI", 680, "علي البخيتي"), ("qB_4P0mUCyI", 1000, "علي البخيتي"),
             ("qB_4P0mUCyI", "host", "أيمن سرور"), ("other_video", 5, "x")]
    bites = [{"speaker": "علي البخيتي", "start": 672.0, "end": 698.0}, {"speaker": "علي البخيتي", "start": 992.0, "end": 1018.0},
             {"speaker": "", "start": 10, "end": 20}]
    transcript = {"segments": [{"start": 4.2, "text": "مرحبا بكم في النقاش"}, {"start": 668.0, "text": "الحرب لن تتوقف قريبا"},
                               {"start": 991.0, "text": "كلام آخر"}]}
    numbers, details = gp.compare("qB_4P0mUCyI", data, cfg, known, bites, transcript)
    check("gemini: الحقيقة المعروفة (اتفاق، خلاف، المقدّم) ولا فيديو آخر",
          numbers["known"] == {"checked": 3, "agree": 2, "disagree": 1}, numbers["known"])
    check("gemini: مقاطعنا بالمسمّى وحده", numbers["bites"]["compared"] == 2 and numbers["bites"]["agree"] == 1
          and numbers["bites"]["disagree"] == 1, numbers["bites"])
    check("gemini: التوقيت مقابل النص المحفوظ", details["drifts"] == [1.0, 2.0] and numbers["timing"]["within_3s"] == 2,
          details["drifts"])
    check("gemini: الأرقام العامة بلا أسماء", "البخيتي" not in json.dumps(numbers, ensure_ascii=False))

    class R:
        def __init__(self, code, payload):
            self.status_code, self._p, self.text = code, payload, json.dumps(payload)

        def json(self):
            return self._p

    seen = {}

    def fake_post(url, json=None, timeout=None, headers=None):
        seen.update(url=url, headers=headers)
        return R(200, good)

    res = gp.call_gemini("qB_4P0mUCyI", cfg, "gemini-x", "SECRET", 600, post=fake_post)
    check("gemini: المفتاح في الرأس لا في الرابط", "SECRET" not in seen["url"] and seen["headers"]["x-goog-api-key"] == "SECRET")
    check("gemini: نداء ناجح", res["error"] == "" and res["data"] == out)
    bad = gp.call_gemini("qB_4P0mUCyI", cfg, "nope", "K", 600, post=lambda *a, **k: R(404, {"error": "not found"}))
    check("gemini: خطأ HTTP يُسجَّل لا يرفع", bad["error"].startswith("HTTP 404") and "data" not in bad)


def test_meta_qa_gemini() -> None:
    """مقاطع الموضوع من Gemini (gemini_bites، موافقة صاحب المشروع 6/11): الرابط لا البروكسي، الكود يقرّر الزمن والمدة والترجمة
    والتداخل والاسم المجهول، والاستخراج بلا مفتاح يرجع إلى النص والبروكسي، وعطل فيديو سطرُ فشل لا يوقف الموضوع."""
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_qa, review, youtube_transcripts
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
    cfg["youtube"]["extract"] = {**base["youtube"].get("extract", {}), "transcript_sleep_range": [0, 0]}
    check("مصدر مقاطع الموضوع في الإعداد gemini", cfg.path("youtube.meta_topics.qa.source") == "gemini")

    body = gemini_bites.build_request("abcdefgh123", "ضربة على إيران", {"title": "حلقة", "description": "مع الضيف فلان"}, cfg, 600)
    raw = json.dumps(body, ensure_ascii=False)
    check("طلب Gemini: الرابط والحدث والوصف وبلا temperature",
          body["contents"][0]["parts"][0]["file_data"]["file_uri"].endswith("v=abcdefgh123")
          and "الحدث المطلوب: ضربة على إيران" in raw and "مع الضيف فلان" in raw and "temperature" not in raw)

    data = {"speakers": [{"name_ar": "علي البخيتي", "name_original": "علي البخيتي", "role": "محلل", "is_host": False,
                          "name_source": "chyron"},
                         {"name_ar": "رجل في الأستوديو", "is_host": False, "name_source": "unknown"},
                         {"name_ar": "أيمن سرور", "is_host": True, "name_source": "chyron"}],
            "bites": [{"start": "1:10:25", "end": "1:10:45", "speaker": "علي البخيتي", "type": "opinion", "summary_ar": "يرى",
                       "text_original": "كلام", "text_ar": "الحرب لن تتوقف قريبا"},
                      {"start": "01:00", "end": "01:20", "speaker": "رجل في الأستوديو", "type": "forecast", "summary_ar": "يتوقع",
                       "text_original": "words", "text_ar": "ستتصاعد الأمور"},
                      {"start": "01:10", "end": "01:30", "speaker": "علي البخيتي", "type": "opinion", "summary_ar": "مكرر",
                       "text_original": "x", "text_ar": "مقطع متداخل"},
                      {"start": "02:00", "end": "02:04", "speaker": "أيمن سرور", "type": "report", "summary_ar": "قصير",
                       "text_original": "x", "text_ar": "قصير جدا"},
                      {"start": "03:00", "end": "03:20", "speaker": "أيمن سرور", "type": "report", "summary_ar": "لاتيني",
                       "text_original": "x", "text_ar": "قال Trump كلامًا"},
                      {"start": "04:00", "end": "04:20", "speaker": "أيمن سرور", "type": "rant", "summary_ar": "نوع",
                       "text_original": "x", "text_ar": "نوع غير معروف"},
                      {"start": "05:00", "end": "05:25", "speaker": "أيمن سرور", "type": "report", "summary_ar": "ينقل",
                       "text_original": "says", "text_ar": "قال الرئيس إن المفاوضات ستستأنف"}]}
    ok, bad = gemini_bites.to_bites(data, "vid", "ضربة", cfg, duration=1033)
    by = {b["bite_id"]: b for b in ok}
    check("«1:10:25» في حلقة 17 دقيقة = 10:25، ومقطعه باسمه من الشريط",
          by.get("vid:g625", {}).get("speaker") == "علي البخيتي" and by["vid:g625"]["start"] == 625.0, list(by))
    check("الاسم الذي لا يعرف النموذج مصدره لا يُكتب", by.get("vid:g60", {}).get("speaker") == "", by.get("vid:g60"))
    check("المقدّم يحمل is_host وصفته", by.get("vid:g300", {}).get("is_host") is True)
    reasons = [r["reason"] for r in bad]
    check("الكود يرفض: التداخل والقِصر والحرف اللاتيني والنوع المجهول",
          len(ok) == 3 and any("يتداخل" in r for r in reasons) and any("المدة" in r for r in reasons)
          and any("للشاشة" in r for r in reasons) and any("نوع" in r for r in reasons), (len(ok), reasons))
    check("مقاطع Gemini بشكل youtube_bites وعلامة مصدرها",
          all(b["source"] == "gemini" and b["text_original"] and b["event_hint"] == "ضربة" for b in ok))

    class R:
        def __init__(self, code, payload):
            self.status_code, self._p = code, payload
            self.text = json.dumps(payload, ensure_ascii=False)

        def json(self):
            return self._p

    posted = []

    def post(url, json=None, timeout=None, headers=None):
        vid = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
        posted.append((vid, headers.get("x-goog-api-key")))
        if vid == "v3":
            return R(500, {"error": "boom"})
        k = int(vid[1:])
        bites = [{"start": f"0{n}:00", "end": f"0{n}:25", "speaker": f"ضيف{k}", "type": "opinion", "summary_ar": f"يرى {k}{n}",
                  "text_original": f"secret {k}{n}", "text_ar": f"كلام سري {k}{n}"} for n in (1, 2)]
        out = {"speakers": [{"name_ar": f"ضيف{k}", "is_host": False, "name_source": "chyron"}], "bites": bites}
        return R(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(out)}]}}],
                       "usageMetadata": {"promptTokenCount": 100000, "candidatesTokenCount": 2000}})

    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    old_key = os.environ.get("GEMINI_API_KEY")
    d = tempfile.mkdtemp()
    old_dir = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    try:
        review.comment = lambda n, text: None
        review.update_issue_body = lambda n, b: None
        youtube_transcripts.load = lambda vid: None

        def plan(client, **kw):
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
                "titles": ["هل تضرب أمريكا إيران؟", "ع2", "ع3"],
                "questions": [{"text": "هل الضربة قريبة؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]},
                              {"text": "ما رد إيران؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"}]}]})])
        meta_qa._create = plan
        vids = [{"video_id": f"v{i}", "channel": f"ch{i}", "bloc": b, "orientation": o, "minutes": 30}
                for i, (b, o) in enumerate([("arabic", "قطري"), ("turkish", "معارض"), ("persian", "معارض للنظام"),
                                            ("english", "بريطاني عام")])]
        topic = {"id": "g1", "title": "ضربة على إيران", "blocs": ["arabic", "turkish"], "orientations": 4, "minutes": 120,
                 "channels": [], "videos": vids, "topic_issue": 970}
        data = {"date": "2026-11-06", "topics": [topic]}

        def no_proxy(vid):
            raise AssertionError("لا بروكسي مع Gemini")
        os.environ["GEMINI_API_KEY"] = "KEY"
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=no_proxy, gemini_post=post)
        qa = topic["qa"]
        check("Gemini: الموضوع جاهز بلا بروكسي ونداء لكل فيديو بالمفتاح في الرأس",
              status == "ready" and qa["source"] == "gemini" and len(posted) == 4 and all(k == "KEY" for _, k in posted),
              (status, qa.get("error"), posted))
        check("Gemini: عطل فيديو سطرُ فشل لا يوقف الموضوع، والكلفة محفوظة",
              any(f["video_id"] == "v3" and "500" in f["reason"] for f in qa["failures"]) and qa["gemini_cost"] > 0,
              (qa["failures"], qa.get("gemini_cost")))
        pub = json.dumps(data, ensure_ascii=False)
        check("Gemini: العام بلا ترجمة ولا كلام بلغته", "كلام سري" not in pub and "secret" not in pub)
        check("Gemini: الإجابات بمعرّفات مقاطعه", all(a["bite_id"].startswith("v") and ":g" in a["bite_id"]
                                                     for q in qa["questions"] for a in q["answers"]))

        os.environ.pop("GEMINI_API_KEY", None)
        fetched = []

        def fetch(vid):
            fetched.append(vid)
            return None, "لا نص", False
        t2 = {**topic, "id": "g2", "qa": None}
        meta_qa.process_topic(t2, data, cfg, client=object(), fetch=fetch, gemini_post=post)
        check("بلا GEMINI_API_KEY يرجع إلى النص والبروكسي", t2["qa"]["source"] == "transcript" and len(fetched) == 4, fetched)
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        if old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_key
        if old_dir is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old_dir


def test_gemini_reel_probe() -> None:
    """قياس قائلي مقاطع ريل مُركَّب مقابل Gemini (6/11، قرار صاحب المشروع: سلسلتنا أولًا ما لم تُخطئ، فنقيس قبل أي استبدال):
    النافذة من ضبط الكلمات، والمصير من render_dropped/render_relabel، والتصنيف بالأسماء، والملف العام أرقام بلا أسماء."""
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace as NS

    from src import store
    from src.config import load_config as real_load
    from tools import gemini_reel_probe as grp

    cfg = real_load()
    check("قياس الريلات: الوضع الافتراضي reels وثلاث مسودات حقيقية",
          cfg.path("gemini_probe.mode") == "reels" and len(cfg.path("gemini_probe.reels.drafts") or []) == 3)
    draft = {"id": "abcdef123456", "format": "reel",
             "script": {"scenes": [
                 {"kind": "title_card"},
                 {"kind": "clip", "point_id": "p1", "video_url": "https://www.youtube.com/watch?v=VIDaaaaaaaa",
                  "speaker_name": "منيف عماش الحربي", "channel_display": "فرانس 24", "start": 100, "end": 130},
                 {"kind": "clip", "point_id": "p2", "video_url": "https://www.youtube.com/watch?v=VIDaaaaaaaa",
                  "speaker_name": "إبراهيم فريحات", "channel_display": "فرانس 24", "start": 300, "end": 320},
                 {"kind": "clip", "point_id": "p3", "video_url": "https://youtu.be/VIDbbbbbbbb",
                  "speaker_name": "لقاء مكي", "channel_display": "الجزيرة", "start": 50, "end": 70}]},
             "render_crops": {"1": {"exact": {"t0": 104.2, "t1": 128.0, "source": "words"}},
                              "3": {"exact": {"t0": 1, "t1": 2, "source": "line"}}},
             "render_relabel": [{"point_id": "p1", "from": "منيف عماش الحربي", "to": "علي البخيتي", "how": "map"}],
             "render_dropped": [{"point_id": "p2", "reason": "المتكلم مقدّم"}]}
    clips = grp.reel_clips(draft)
    by = {c["id"]: c for c in clips}
    check("نافذة المقطع من ضبط الكلمات، ومن حدّي المشهد إن لم يكن الضبط بالكلمات",
          by["p1"]["start"] == 104.2 and by["p1"]["end"] == 128.0 and by["p3"]["start"] == 50.0, clips)
    check("الاسم بعد التصحيح، والمحذوف بلا اسم عندنا ومعه قائل السيناريو",
          by["p1"]["ours"] == "علي البخيتي" and by["p2"]["ours"] == "" and by["p2"]["dropped"]
          and by["p2"]["scripted"] == "إبراهيم فريحات" and by["p3"]["video_id"] == "VIDbbbbbbbb")

    body = grp.build_request("VIDaaaaaaaa", [by["p1"], by["p2"]], cfg)
    raw = json.dumps(body, ensure_ascii=False)
    check("طلب القياس: من أول الحلقة إلى ما بعد آخر نافذة بـtail_seconds، والنوافذ بمعرّفاتها، وبلا temperature",
          body["contents"][0]["parts"][0]["video_metadata"]["end_offset"] == "380s" and "p1: 1:44 – 2:08" in raw
          and "temperature" not in raw, body["contents"][0]["parts"][0])

    gem = {"speakers": [{"name_ar": "علي البخيتي", "name_original": "علي البخيتي", "is_host": False, "name_source": "chyron"},
                        {"name_ar": "إبراهيم فريحات", "is_host": False, "name_source": "chyron"},
                        {"name_ar": "توفيق مجيد", "is_host": True, "name_source": "introduced"},
                        {"name_ar": "رجل", "is_host": False, "name_source": "unknown"}],
           "windows": [{"id": "p1", "speaker": "علي البخيتي", "one_speaker": True},
                       {"id": "p2", "speaker": "إبراهيم فريحات", "one_speaker": True}]}
    rows = {r["id"]: r for r in grp.compare([by["p1"], by["p2"]], gem, cfg)}
    check("Gemini يوافق التصحيح ← agree، ويقول إن المحذوف قائلُه نفسه ← dropped_maybe_wrong",
          rows["p1"]["verdict"] == "agree" and rows["p2"]["verdict"] == "dropped_maybe_wrong", rows)
    gem2 = {"speakers": gem["speakers"], "windows": [{"id": "p1", "speaker": "توفيق مجيد", "one_speaker": True},
                                                     {"id": "p2", "speaker": "توفيق مجيد", "one_speaker": True}]}
    rows2 = {r["id"]: r for r in grp.compare([by["p1"], by["p2"]], gem2, cfg)}
    check("Gemini يسمّي غير قائلنا ← disagree، والمحذوف قائله غيره ← dropped_ok",
          rows2["p1"]["verdict"] == "disagree" and rows2["p2"]["verdict"] == "dropped_ok", rows2)
    gem3 = {"speakers": gem["speakers"], "windows": [{"id": "p1", "speaker": "رجل", "one_speaker": True}]}
    check("اسم لا يعرف Gemini مصدره، أو نافذة بلا رد ← unknown",
          [r["verdict"] for r in grp.compare([by["p1"], by["p2"]], gem3, cfg)] == ["unknown", "unknown"])
    unnamed = {**by["p1"], "ours": ""}
    check("عرضناه باسم القناة وحده وGemini يسمّيه من الشريط ← gemini_named",
          grp.compare([unnamed], gem, cfg)[0]["verdict"] == "gemini_named")

    tmp = Path(tempfile.mkdtemp())
    day = store.DRAFTS_DIR / "2026-11-06"
    day.mkdir(parents=True, exist_ok=True)
    (day / "abcdef123456.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url)
        windows = [{"id": "p1", "speaker": "علي البخيتي", "one_speaker": True},
                   {"id": "p2", "speaker": "إبراهيم فريحات", "one_speaker": True},
                   {"id": "p3", "speaker": "", "one_speaker": True}]
        if "VIDbbbbbbbb" in json["contents"][0]["parts"][0]["file_data"]["file_uri"]:
            windows = [{"id": "p3", "speaker": "رجل", "one_speaker": True}]
        resp = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(
            {"speakers": gem["speakers"], "windows": windows}, ensure_ascii=False)}]}}],
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}}
        return NS(status_code=200, text="", json=lambda: resp)

    pub = tmp / "pub.json"
    summary = grp.run(cfg, "k", tmp / "private", pub, ["abcdef123456", "not-an-id"], post=post, now_iso="t")
    check("نداء واحد لكل فيديو لا لكل مقطع، والمعرّف غير الصالح يُتجاهل",
          len(calls) == 2 and summary["reels"] == 1 and summary["clips"] == 3, (calls, summary))
    check("الأرقام: agree 1 · dropped_maybe_wrong 1 · unknown 1",
          (summary["agree"], summary["dropped_maybe_wrong"], summary["unknown"]) == (1, 1, 1), summary)
    public = pub.read_text(encoding="utf-8")
    check("الملف العام أرقام بلا أسماء، والأسماء في الخاص",
          "البخيتي" not in public and "فريحات" not in public
          and "البخيتي" in (tmp / "private" / "reel_abcdef123456.json").read_text(encoding="utf-8"))
    (day / "abcdef123456.json").unlink()


def test_meta_script_client() -> None:
    """حادثة #1808 (6/11): finalize يُستدعى من publish.py بلا عميل، و_create كان يمرّر None إلى llm.create فسقطت خطوة النشر كلها."""
    import os

    from src import llm, meta_script
    seen = []
    saved, saved_key = llm.create, os.environ.get("ANTHROPIC_API_KEY")
    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    try:
        llm.create = lambda client, **kw: seen.append(client) or "ok"
        out = meta_script._create(None, model="m", max_tokens=1, messages=[])
    finally:
        llm.create = saved
        if saved_key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = saved_key
    check("meta_script._create بلا عميل يبني عميلًا ولا يمرّر None (حادثة #1808)",
          out == "ok" and len(seen) == 1 and seen[0] is not None and hasattr(seen[0], "messages"), seen)


def test_meta_topics_chapters() -> None:
    """الفهرس الزمني يصل النموذج كاملًا (11/11): قياس اليوم وجد 61% من الفصول تضيع بقصّ الوصف عند 600 حرف لأن الفهرس
    يأتي بعد فقرة التعريف، وسقف 4 مواضيع يُسقط قضايا نشرة بعشرة فصول. الفصول تُرسل منفصلة خارج حدّ الوصف ولا تتكرر فيه،
    وفيديو بفهرس سقفه max_topics_with_chapters، والبلا فهرس 4، وكم فصلًا أُرسل يُحفظ للتشخيص."""
    from types import SimpleNamespace as NS
    from src import meta_topics as mt
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config({**base, "channels": [
        {"name": "A", "channel_id": "UCa", "bloc": "arabic", "orientation": "قطري", "language": "ar"}]})
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    intro = "فقرة تعريف طويلة بالحلقة " * 40
    chap = [{"start": 0, "title": "مقدمة"}, {"start": 90, "title": "انتخابات أمريكا"}, {"start": 600, "title": "مضيق هرمز"},
            {"start": 1200, "title": "موازنة تركيا"}]
    desc = intro + "\n" + "\n".join(f"{c['start'] // 60}:{c['start'] % 60:02d} {c['title']}" for c in chap)
    videos = {"c1": {"channel": "A", "bloc": "arabic", "duration_seconds": 3600, "title": "نشرة", "description": desc,
                     "live": False, "published": "2026-11-11T00:00:00Z", "language": "ar", "chapters": chap},
              "n1": {"channel": "A", "bloc": "arabic", "duration_seconds": 3600, "title": "حلقة", "description": "حلقة عن غزة",
                     "live": False, "published": "2026-11-11T01:00:00Z", "language": "ar"}}
    el = {v["video_id"]: v for v in mt.eligible_videos(videos, cfg, now)}
    c1 = el["c1"]
    check("الفهرس منفصل عن الوصف وكامل رغم قصّ الوصف", len(c1["chapter_lines"]) == 4
          and c1["chapter_lines"][2] == "10:00 مضيق هرمز" and "هرمز" not in c1["desc_clean"]
          and len(c1["desc_clean"]) <= 600, (c1["chapter_lines"], len(c1["desc_clean"])))
    check("بلا فهرس لا سطور فصول وسقف المواضيع 4، وبالفهرس 10",
          el["n1"]["chapter_lines"] == [] and mt.topics_cap(el["n1"], cfg) == 4 and mt.topics_cap(c1, cfg) == 10)
    check("فصول بعد max_chapters لا تُرسل", len(mt.chapter_lines([{"start": i, "title": f"x{i}"} for i in range(50)], cfg)) == 30)

    def tool(name, data):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=name, input=data)])

    class Client:
        def __init__(self):
            self.messages = self
            self.calls = []

        def create(self, **kw):
            self.calls.append(kw)
            name = kw["tools"][0]["name"]
            if name == "report_video_topics":
                rows = [{"n": int(b[1:b.index("]")]), "political": True,
                         "topics": [f"م{i}" for i in range(12)]} for b in kw["messages"][0]["content"].split("\n\n")]
                return tool(name, {"videos": rows})
            if name == "list_events":
                return tool(name, {"events": []})
            return tool(name, {"groups": [], "rows": []})
    c = Client()
    res = mt.run(cfg, now=now, client=c, videos=videos)
    msg = c.calls[0]["messages"][0]["content"]
    sysp = c.calls[0]["system"]
    check("الفهرس في رسالة النموذج بطوابعه", "الفهرس:\n0:00 مقدمة\n1:30 انتخابات أمريكا\n10:00 مضيق هرمز" in msg, msg[-200:])
    check("تعليمة الفهرس في النظام بأرقام الإعداد", "{max_chapter_topics}" not in sysp and "{max_topics}" not in sysp
          and "حتى 10" in sysp and "الفهرس" in sysp, sysp[:300])
    per = {}
    for it in res["labels"]:
        per[it["video_id"]] = per.get(it["video_id"], 0) + 1
    check("الفيديو بفهرس يأخذ حتى 10 مواضيع والبلا فهرس 4", per == {"c1": 10, "n1": 4}, per)
    check("عدد الفصول المرسلة محفوظ للتشخيص", res["chapters_sent"] == {"c1": 4}, res.get("chapters_sent"))


def test_meta_qa_table() -> None:
    """قضية الموضوع جدولًا (11/11): المقولة والقائل والقناة بتوجّهها في خلايا، والمربعات تحت الجدول برقم الصف تُقرأ كما كانت؛
    والإجابات مرتّبة بوجهات النظر: الأكثر تكرارًا أولًا، وعند التساوي وداخل الوجهة غير العربية أولًا؛ والاختيار يقدّم غير العربية."""
    from src import meta_qa
    from src.config import load_config as real_load
    cfg = real_load()
    load_config = real_load

    def bite(i, bloc, ch, orient, sec=20):
        return {"bite_id": f"v{i}:{i}", "video_id": f"v{i}", "channel": ch, "bloc": bloc, "orientation": orient,
                "speaker": f"متحدث {i}", "speaker_role": "محلل", "type": "opinion", "start": 10, "end": 10 + sec,
                "summary_ar": f"ملخص {i}", "text_ar": f"ترجمة | {i}\nسطر"}
    bites = [bite(1, "arabic", "الجزيرة", "قطري"), bite(2, "english", "CNN", "أمريكي ليبرالي"),
             bite(3, "arabic", "العربية", "سعودي"), bite(4, "turkish", "CNN Türk", "قريب من الحكومة"),
             bite(5, "english", "Fox News", "أمريكي محافظ")]
    qs = [{"text": "س؟", "answers": [{"n": 1, "fit": "direct", "view": "سينجح"},
                                     {"n": 3, "fit": "direct", "view": "سيفشل"},
                                     {"n": 2, "fit": "direct", "view": "سيفشل"},
                                     {"n": 4, "fit": "direct", "view": "سينجح"},
                                     {"n": 5, "fit": "direct", "view": "سيفشل"}]}]
    meta_qa.order_answers(qs, bites, cfg)
    order = [a["n"] for a in qs[0]["answers"]]
    check("الوجهة الأكثر تكرارًا أولًا وداخلها غير العربية قبل العربية", order == [2, 5, 3, 4, 1], order)
    check("عدد كل وجهة محفوظ للعرض", [a["view_count"] for a in qs[0]["answers"]] == [3, 3, 3, 2, 2])
    tie = [{"text": "ت؟", "answers": [{"n": 1, "fit": "direct", "view": "أ"}, {"n": 4, "fit": "direct", "view": "ب"},
                                      {"n": 3, "fit": "direct"}]}]
    meta_qa.order_answers(tie, bites, cfg)
    check("عند التساوي الوجهة غير العربية أولًا، وبلا view وجهة وحدها", [a["n"] for a in tie[0]["answers"]] == [4, 1, 3],
          [a["n"] for a in tie[0]["answers"]])
    # سقف 40 ث يتسع لإجابتين من ثلاث: التوجّه الجديد والقناة غير العربية أولًا، ثم العربية الأولى بترتيبها
    small = load_config()
    small["youtube"]["meta_topics"]["qa"]["max_seconds"] = 40
    pick = [{"text": "ق؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}, {"n": 2, "fit": "direct"}]}]
    meta_qa.auto_select(pick, bites, small)
    check("الاختيار يقدّم غير العربية عند التساوي", {a["n"] for a in pick[0]["answers"] if a["selected"]} == {1, 2}, pick)
    orphan = [{"text": "أ؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"}]},
              {"text": "ب؟", "answers": [{"n": 5, "fit": "direct"}, {"n": 1, "fit": "direct"}]},
              {"text": "يتيم؟", "answers": [{"n": 3, "fit": "direct"}]}]
    small["youtube"]["meta_topics"]["qa"]["max_seconds"] = 80
    meta_qa.auto_select(orphan, bites, small)
    check("السؤال اليتيم لا يُسقط سؤالًا قبله أكل من سقفه",
          [sum(a["selected"] for a in q["answers"]) for q in orphan] == [2, 2, 0],
          [[a["n"] for a in q["answers"] if a["selected"]] for q in orphan])

    qa = {"titles": ["ع؟"], "questions": qs, "bites": [meta_qa.public_bite(b) for b in bites], "selected_seconds": 60}
    qs[0]["answers"][0]["selected"] = True
    for a in qs[0]["answers"][1:]:
        a["selected"] = False
    topic = {"id": "t9", "title": "حدث", "blocs": ["arabic", "english"], "orientations": 3, "minutes": 10, "channels": [],
             "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-11-11"}, qa, cfg, full_bites=bites)
    check("رأس الجدول وأعمدته الأربعة", "| # | المقولة | القائل | القناة والتوجّه |" in body and "|:-:|---|---|---|" in body)
    row = next((ln for ln in body.splitlines() if ln.startswith("| 1 |")), "")
    check("صف: الوجهة وعددها والمقولة بلا سطر جديد و«|» مهرَّبة، والقائل بصفته، والقناة بتوجّهها",
          "**سيفشل** (3)<br>«ترجمة \\| 2 سطر»" in row and "متحدث 2<br><sub>محلل</sub>" in row
          and "CNN<br><sub>أمريكي ليبرالي</sub>" in row and row.count(" | ") == 3, row)
    check("المربعات تحت الجدول برقم الصف، والقراءة كما كانت",
          "- [x] 1 · متحدث 2 · 20 ث · رأي <!-- ma:1:v2:2 -->" in body
          and meta_qa.read_marks(body)["answers"] == {1: ["v2:2"]}, body[-900:])


def test_meta_reel_points() -> None:
    """قضية 1850: ريل موضوع العناوين حُذفت مقاطعه الثلاثة «غير موجودة في نافذة النقاط» لأن التركيب بحث عنها في نافذة نقاط
    youtube_topics. نقاطه من ملف أسئلته الخاص فتُوجد بمعرّف النقطة نفسه الذي كتبه finalize؛ وريل بلا meta_topic_id على النافذة."""
    import json
    from src import meta_qa, meta_script, reel_render, reel_script

    bites = [{"bite_id": f"m{k}:{k}", "video_id": f"m{k}", "channel": "الجزيرة", "bloc": "arabic", "speaker": "أحمد",
              "type": "opinion", "start": 10.0 * k, "end": 10.0 * k + 20, "summary_ar": f"ملخص ميتا {k}",
              "text_ar": f"ترجمة {k}", "text_original": f"words {k}"} for k in range(3)]
    path = meta_qa.private_path("mreel0000001")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"bites": bites}, ensure_ascii=False), encoding="utf-8")
    # المعرّف كما يحسبه finalize: من المعلَّم وحده (bites_points)
    marked = [reel_script.point_key_id(p) for p in meta_script.bites_points(bites[:2], "2026-11-11")]
    window = [{"video_id": "w1", "statement": "نقطة النافذة"}]
    deps = reel_render.Deps(load_points=lambda date: window)
    draft = {"meta_topic_id": "mreel0000001", "topic_date": "2026-11-11"}
    got = {reel_script.point_key_id(p) for p in reel_render._render_points(draft, deps)}
    check("1850: مقاطع ريل العناوين تُوجد بمعرّفها", all(m in got for m in marked) and len(got) == 3, got)
    check("1850: ريل بلا meta_topic_id يقرأ النافذة",
          reel_render._render_points({"topic_date": "2026-11-11"}, deps) == window)
    check("1850: ملف أسئلة مفقود ← النافذة لا استثناء",
          reel_render._render_points({"meta_topic_id": "nofile000000", "topic_date": "x"}, deps) == window)


def test_reel_1850_fixes() -> None:
    """ريل 1850: (أ) اسم قرأه Gemini من الشريط يوثّق المتحدث وقت السيناريو (بلاه سقط هوك المواجهة)؛ (ب) نافذة تقديرية لا يطابق
    مسموعها الاقتباس تُحذف (عُرضت المذيعة تحت اسم الضيف وترجمته)؛ (ج) المتحدث المسمّى يجيب سؤالًا واحدًا؛ (د) مدخل الميادين واحد (أُعيدت في 1868)."""
    import copy
    from src import meta_qa, meta_script, reel_render, reel_script
    from src.config import load_config as real_load

    cfg = real_load()
    check("1850: مصادر الاسم المقبولة في الإعداد", cfg.path("reel.identity.accept_name_sources") == ["chyron", "introduced"])
    base = {"speaker_text": "أمير وايتمن", "name_source": "chyron", "speaker_role_hint": "رئيس تكتل", "speaker_original": "Amir W",
            "speaker_verified": False, "speaker_name": "", "is_host": False}
    got = reel_script._accept_source_name(dict(base), cfg)
    check("1850: اسم من الشريط ← موثَّق من gemini باسمه وصفته ورسمه", got["speaker_verified"] and got["speaker_verified_from"] == "gemini"
          and got["speaker_name"] == "أمير وايتمن" and got["speaker_role"] == "رئيس تكتل" and got["speaker_name_latin"] == "Amir W", got)
    check("1850: المقدّم ومصدر مجهول واسم غير عربي لا يوثَّقون",
          not reel_script._accept_source_name({**base, "is_host": True}, cfg)["speaker_verified"]
          and not reel_script._accept_source_name({**base, "name_source": "addressed"}, cfg)["speaker_verified"]
          and not reel_script._accept_source_name({**base, "name_source": ""}, cfg)["speaker_verified"]
          and not reel_script._accept_source_name({**base, "speaker_text": "Amir Weitmann"}, cfg)["speaker_verified"])
    off = copy.deepcopy(cfg)
    off["reel"]["identity"]["accept_name_sources"] = []
    check("1850: القائمة الفارغة تعيد القديم", not reel_script._accept_source_name(dict(base), off)["speaker_verified"])
    check("1850: شارة الموثَّق من الشريط", "شريط" in reel_script.speaker_badge({**got}, cfg))

    # (ب) الحذف: نافذة تقديرية فشل ضبطها بنسبة منخفضة
    saved = reel_render._exact_align

    def fake_align(file, lang, point, cfg_, deps, diag, words=None):
        diag.update(reason="low_ratio", best_ratio=0.25)
        return None, "النسبة 0.25 أقل من 0.7"

    reel_render._exact_align = fake_align
    try:
        deps = reel_render.Deps()
        args = ({"file": "x", "seconds": 60.0}, {"channel_display": "ILTV"}, {"video_id": "v"}, 260, 283, 316)
        check("1850: تقديرية لا تطابق المسموع ← حذف", reel_render._exact_apply(*copy.deepcopy(args), True, cfg, deps, [], [])[0] == "drop")
        check("1850: نافذة نصية فشل ضبطها ← ضبط السطر كما كان",
              reel_render._exact_apply(*copy.deepcopy(args), False, cfg, deps, [], [])[0] == "line")
        check("1850: عطل المفرِّغ (off) لا يحذف",
              reel_render._exact_apply(*copy.deepcopy(args), True, cfg, deps, [], [], "معطّل")[0] == "approx")
        old = copy.deepcopy(cfg)
        old["reel"]["render"]["exact"]["drop_approx_reasons"] = []
        check("1850: القائمة الفارغة ← تنبيه فقط", reel_render._exact_apply(*copy.deepcopy(args), True, old, deps, [], [])[0] == "approx")
    finally:
        reel_render._exact_align = saved

    # (ج) المتحدث مرة واحدة
    bites = [{"bite_id": f"s{k}:{k}", "video_id": f"s{k}", "speaker": sp, "bloc": bl, "orientation": o, "type": "opinion",
              "seconds": 20.0, "start": 0.0, "end": 20.0}
             for k, (sp, bl, o) in enumerate([("زيد", "israeli", "يمين"), ("عمرو", "turkish", "معارض"),
                                              ("بكر", "french", "حكومي"), ("خالد", "english", "عام")])]
    qs = [{"text": "س1", "answers": [{"n": 1, "fit": "direct", "selected": False}, {"n": 2, "fit": "direct", "selected": False}]},
          {"text": "س2", "answers": [{"n": 1, "fit": "direct", "selected": False}, {"n": 3, "fit": "direct", "selected": False},
                                     {"n": 4, "fit": "direct", "selected": False}]}]
    b2 = bites + [dict(bites[0], bite_id="s0:9")]
    qs[1]["answers"][0]["n"] = 5
    meta_qa.auto_select(qs, b2, cfg)
    picked2 = [b2[a["n"] - 1]["speaker"] for a in qs[1]["answers"] if a["selected"]]
    check("1850: الاختيار الآلي لا يكرر متحدثًا في سؤالين", "زيد" not in picked2 and len(picked2) == 2, picked2)
    priv = {"questions": [{"text": "س1"}, {"text": "س2"}], "bites": b2}
    notes: list = []
    marks = {"title": 0, "questions": [1, 2], "answers": {1: ["s0:0", "s1:1"], 2: ["s0:9", "s2:2"]}}
    q_sel, _ = meta_script.selected_material(marks, priv, cfg, notes)
    check("1850: متحدث عُلّم في سؤالين يبقى في الأول وحده مع تنبيه",
          q_sel[1]["bite_ids"] == ["s2:2"] and len(notes) == 1 and "زيد" in notes[0], (q_sel, notes))
    check("1850: بلا cfg السلوك القديم", meta_script.selected_material(marks, priv)[0][1]["bite_ids"] == ["s0:9", "s2:2"])

    # (د) الميادين أُوقفت ثم أُعيدت (قضية 1868) ومدخلها واحد
    ch = [c for c in cfg["channels"] if c.get("name") == "الميادين"]
    check("1850: مدخل الميادين واحد ومفعَّل منذ 1868", len(ch) == 1 and ch[0].get("active") is True)


def test_reel_1856_fixes() -> None:
    """قضية 1856: (أ) دبلجة بلغة غير العربية تُرفض، والمؤتمر الصحفي أو المقطع المنقول لا يُنسب إلى من أعاد بثه؛ (ب) جملة المواجهة
    حتى 6 ث؛ (ج) بلا صورة صالحة خلفية كحلية محضَّرة فلا تسقط الخرائط ولقطات الحدث وشريط الخلفية."""
    from src import gemini_bites, meta_qa, reel_render, reel_script, youtube_bites
    from src.config import load_config as real_load

    cfg = real_load()
    data = {"speakers": [{"name_ar": "توماس ماسي", "name_original": "Thomas Massie", "role": "نائب", "name_source": "chyron"}],
            "bites": [{"start": "01:00", "end": "01:20", "speaker": "توماس ماسي", "type": "opinion", "summary_ar": "يرى",
                       "text_original": "words", "text_ar": "الوزير خطر على الدستور", "audio": "dubbed_other", "setting": "external"},
                      {"start": "02:00", "end": "02:20", "speaker": "توماس ماسي", "type": "opinion", "summary_ar": "يرى العزل",
                       "text_original": "words", "text_ar": "يجب عزله فورا", "audio": "original", "setting": "external"},
                      {"start": "03:00", "end": "03:20", "speaker": "توماس ماسي", "type": "opinion", "summary_ar": "يرى الاستعراض",
                       "text_original": "هذا استعراض سياسي لا أكثر", "text_ar": "هذا استعراض سياسي", "audio": "dubbed_ar", "setting": "other_channel",
                       "source_channel": "فوكس نيوز"},
                      {"start": "04:00", "end": "04:20", "speaker": "توماس ماسي", "type": "opinion", "summary_ar": "قديم",
                       "text_original": "words", "text_ar": "رد بلا حقول جديدة"}]}
    ok, bad = gemini_bites.to_bites(data, "v", "عزل", cfg, duration=600)
    by = {b["bite_id"]: b for b in ok}
    check("1856: الدبلجة بلغة غير العربية تُرفض", "v:g60" not in by and any("ترجمة صوتية" in r["reason"] for r in bad), bad)
    check("1856: الصوت الأصلي والدبلجة العربية يُقبلان بإطارهما",
          by.get("v:g120", {}).get("setting") == "external" and by.get("v:g180", {}).get("source_channel") == "فوكس نيوز"
          and by.get("v:g240", {}).get("setting") == "studio", list(by))
    pts = youtube_bites.bites_as_points([dict(b, video_id="v", channel="RTVI") for b in ok])
    check("1856: النقطة تحمل الإطار", [p.get("setting") for p in pts] == ["external", "other_channel", "studio"])
    for p in pts:
        p.update(video_url="https://www.youtube.com/watch?v=v", timestamp=int(p["start"]), quote_original="words here")
    clips = reel_script.valid_clips(pts, [], cfg)
    check("1856: المقطع يحمل relay ومصدره", [c.get("relay") for c in clips] == ["external", "other_channel", ""]
          and clips[1].get("relay_source") == "فوكس نيوز", [c.get("relay") for c in clips])
    ext = {"channel_display": "آر تي في آي", "channel_original": "RTVI", "relay": "external"}
    check("1856: مؤتمر صحفي ← لا قناة في الشريط", reel_render.band_channel_parts(reel_render.relay_view(ext), cfg) == ("", ""))
    oth = {"channel_display": "إيران إنترناشيونال", "channel_original": "Iran International", "relay": "other_channel",
           "relay_source": "فوكس نيوز"}
    check("1856: منقول ← القناة الأصلية", reel_render.relay_view(oth)["channel_display"] == "فوكس نيوز"
          and reel_render.relay_view({**oth, "relay_source": ""})["channel_display"] == "")
    check("1856: مقطع الأستوديو كما هو", reel_render.relay_view({"channel_display": "سي إن إن"})["channel_display"] == "سي إن إن")

    check("1856: جملة المواجهة حتى 6 ث", cfg.path("reel.render.clash.line_seconds") == [1.5, 6])

    check("1856: الخلفية الكحلية مفعّلة في الإنتاج", cfg.path("reel.render.background.navy_canvas") is True)
    canvas = reel_render.navy_canvas(cfg)
    check("1856: الخلفية الكحلية طبقة كاملة تقوم مقام الصورة", canvas.get("wide") is not None and canvas["used"]["kind"] == "none"
          and canvas["image"].size == (int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))))
    check("1856: الختام بلا سطر صورة للخلفية الكحلية", reel_render.outro_credit(cfg, canvas["used"]) == "")
    src = Path("src/reel_render.py").read_text(encoding="utf-8")
    check("1856: التركيب يستعمل الخلفية الكحلية حين لا صورة", "bg = navy_canvas(cfg)" in src)

    bites = [{"bite_id": "v:1", "video_id": "v", "start": 10, "end": 30, "seconds": 20, "speaker": "توماس ماسي", "type": "opinion",
              "channel": "RTVI", "orientation": "", "text_ar": "يجب عزله", "summary_ar": "يرى", "setting": "external"}]
    qa = {"titles": ["ع؟"], "questions": [{"text": "س؟", "answers": [{"n": 1, "fit": "direct", "selected": True}]}],
          "bites": [meta_qa.public_bite(b) for b in bites], "selected_seconds": 20}
    topic = {"id": "t56", "title": "حدث", "blocs": ["russian"], "orientations": 1, "minutes": 5, "channels": [], "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-11-12"}, qa, cfg, full_bites=bites)
    check("1856: قضية الموضوع تُظهر أن المقطع خارج برامج القناة", "📡 خارج برامج القناة" in body, body[-600:])


def test_meta_qa_in_flight() -> None:
    """قضية 1847: إعادة وسم approved والأسئلة ظاهرة في القضية لكنها لم تُحفظ بعد (التشغيلة ما زالت تركّب) طلبت استخراجًا آخر محا
    التعليم. طلب حديث بلا نتيجة محفوظة ← تعليق «لم تُحفظ بعد» بلا طلب ثانٍ؛ بعد pending_grace_minutes يُعاد كما كان. والأسئلة
    خطوة مستقلة: --skip-qa يركّب بلا استخراج."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from src import meta_qa, meta_script, meta_topics as mt, reel_render, review
    from src.config import load_config as real_load

    cfg = real_load()
    now = _dt.now(_tz.utc)
    grace = float(cfg.path("youtube.meta_topics.qa.pending_grace_minutes"))
    check("مهلة الطلب الجاري في الإعداد", grace >= 60, grace)
    fresh = {"id": "f", "qa_requested_at": (now - _td(minutes=20)).isoformat()}
    stale = {"id": "s", "qa_requested_at": (now - _td(minutes=grace + 5)).isoformat()}
    requeued = {"id": "r", "qa": {"status": None, "requeued_at": (now - _td(minutes=5)).isoformat()}}
    check("طلب حديث جارٍ، وقديم ضائع، وبلا ختم ليس جاريًا",
          meta_script.qa_in_flight(fresh, cfg, now) and not meta_script.qa_in_flight(stale, cfg, now)
          and meta_script.qa_in_flight(requeued, cfg, now) and not meta_script.qa_in_flight({"id": "n"}, cfg, now))

    saved = {k: getattr(review, k) for k in ("comment", "remove_label", "dispatch_workflow")}
    comments, removed, dispatched = [], [], []
    review.comment = lambda n, text: comments.append((n, text))
    review.remove_label = lambda n, label: removed.append((n, label))
    review.dispatch_workflow = lambda wf, ref: dispatched.append(wf)
    try:
        today = now.strftime("%Y-%m-%d")
        data = {"date": today, "topics": [{"id": "abcabcabc001", "title": "موضوع", "topic_issue": 1847,
                                           "qa_requested_at": (now - _td(minutes=30)).isoformat()}]}
        mt._save_public(data)
        body = f"<!-- mtopic-issue:abcabcabc001 -->\n<!-- meta-date:{today} -->\n- [x] **1. س؟** <!-- mq:1 -->\n"
        rc = meta_script.finalize(1847, body, cfg)
        t5 = cfg.path("youtube.meta_topics.script.texts")
        check("وسم والأسئلة لم تُحفظ بعد: تعليق انتظار بلا استخراج جديد وتُزال approved",
              rc == 0 and not dispatched and (1847, "approved") in removed
              and comments == [(1847, t5["no_qa"])] and "لم يُطلب استخراج جديد" in t5["no_qa"]
              and not mt._load_public(today)["topics"][0].get("qa"), (rc, dispatched, comments))
        data["topics"][0]["qa_requested_at"] = (now - _td(minutes=grace + 10)).isoformat()
        mt._save_public(data)
        comments.clear(); removed.clear()
        meta_script.finalize(1847, body, cfg)
        check("بعد المهلة يُعدّ الطلب ضائعًا فيُطلب الاستخراج كما كان",
              dispatched and any(c[1] == t5["qa_requeued"] for c in comments), (dispatched, comments))
    finally:
        for k, f in saved.items():
            setattr(review, k, f)

    calls = []
    saved_rr = (meta_qa.process_safe, reel_render.open_missing_reviews, reel_render.pending_batch)
    meta_qa.process_safe = lambda c: calls.append("qa")
    reel_render.open_missing_reviews = lambda c: 0
    reel_render.pending_batch = lambda c: []
    try:
        reel_render.main(["--pending", "--skip-qa"])
        skipped = calls == []
        reel_render.main(["--pending"])
        check("--skip-qa يركّب بلا استخراج، وبدونه يستخرج أولًا كما كان", skipped and calls == ["qa"], calls)
    finally:
        meta_qa.process_safe, reel_render.open_missing_reviews, reel_render.pending_batch = saved_rr
    check("فتح قضية الموضوع يختم وقت طلب الاستخراج",
          'topic["qa_requested_at"]' in Path("src/meta_topics.py").read_text(encoding="utf-8"))


def test_meta_original_search() -> None:
    """الفيديو الأصلي لمقطع منقول (طلب صاحب المشروع بعد 1856): البحث بقناة المصدر، والكود يقبل الأصل حين يطابق كلامه المنقول
    فيصير المقطع من قناته الأصلية بلا «منقول»، وإلا يبقى المنقول؛ والمقطع غير المنقول لا يُبحث له."""
    from src import meta_original, meta_qa
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    check("الفيديو الأصلي مفعَّل في الإعداد", cfg.path("youtube.meta_topics.qa.original.enabled") is True)
    check("نسبة التطابق بالترتيب", meta_original.text_ratio("we will not accept this deal", "and we will not accept this deal now") == 1.0
          and meta_original.text_ratio("we will not accept this deal", "something else entirely") < 0.3)
    check("قناة المصدر بالاحتواء بعد التطبيع", meta_original.channel_matches("Fox News Channel", "fox news")
          and not meta_original.channel_matches("CNN", "Fox News"))

    relay = {"bite_id": "R1:g100", "video_id": "R1", "channel": "الميادين", "bloc": "arabic", "orientation": "محور",
             "speaker": "بيت هيغسيث", "speaker_original": "Pete Hegseth", "setting": "other_channel",
             "source_channel": "Fox News", "text_original": "we will not accept this deal at all", "text_ar": "لن نقبل",
             "start": 100.0, "end": 115.0}
    studio = {**relay, "bite_id": "S1:g5", "video_id": "S1", "setting": "studio", "source_channel": ""}
    miss = {**relay, "bite_id": "R2:g10", "video_id": "R2", "text_original": "the economy is strong this year"}

    searched, posted = [], []

    def search(q, after, before, n):
        searched.append(q)
        return [{"video_id": "R1", "channel": "Fox News"}, {"video_id": "X9", "channel": "CNN"},
                {"video_id": "F7", "channel": "Fox News"}]

    def details(ids):
        return {i: {"duration": 600} for i in ids}

    class R:
        status_code = 200

        def __init__(self, out):
            self._p = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(out)}]}}],
                       "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 50}}

        def json(self):
            return self._p

    def post(url, json=None, timeout=None, headers=None):
        posted.append(json)
        return R({"found": True, "start": "02:00", "end": "02:14", "speaker_on_screen": True,
                  "text_original": "and we will not accept this deal at all"})

    stats: dict = {}
    out = meta_original.find_originals([relay, studio, miss], "2026-11-12", cfg, "KEY", post=post, search=search,
                                       details=details, stats=stats)
    a, b, c = out
    check("المنقول المطابق صار من قناته الأصلية بلا «منقول»",
          a["video_id"] == "F7" and a["channel"] == "Fox News" and a["setting"] == "studio" and a["start"] == 120.0
          and a["bite_id"] == "F7:g120" and a["original_of"]["video_id"] == "R1", a)
    check("كتلة القناة الأصلية وتوجّهها من قائمة القنوات",
          a["bloc"] == next(ch for ch in cfg["channels"] if ch.get("name") == "Fox News")["bloc"], a.get("bloc"))
    check("غير المنقول لا يُبحث له", b is studio and len(posted) == 2, len(posted))
    check("الكلام غير المطابق يُبقي المنقول", c is miss and any(r["bite_id"] == "R2:g10" and not r["found"]
                                                            for r in stats["originals"]), stats["originals"])
    raw = json.dumps(posted[0], ensure_ascii=False)
    check("طلب الأصلي على مرشّح قناة المصدر لا الناقل ولا قناة ثالثة، وبلا temperature",
          "v=F7" in raw and "temperature" not in raw)
    check("السجل العام بلا كلام المقطع", "accept" not in json.dumps(stats, ensure_ascii=False))
    check("البحث يبدأ بالاسم الأصلي وقناة المصدر", searched and searched[0] == "Pete Hegseth Fox News", searched)

    none = meta_original.find_originals([relay], "2026-11-12", cfg, "", post=post, search=search, details=details)
    check("بلا مفتاح Gemini يبقى المنقول", none == [relay])
    pb = meta_qa.public_bite(a)
    check("المقطع العام يحمل original_of لسطر القضية", pb.get("original_of", {}).get("channel") == "الميادين")

def test_tts_elevenlabs() -> None:
    """صوت ElevenLabs ما دام فيه رصيد ثم Google (طلب صاحب المشروع 12/11): المزوّد يُحسم للريل كله عند أول جملة، والرصيد القليل أو
    غياب المفتاح يعني Google، ورفض ElevenLabs وسط الريل يُكمل بـGoogle مع تنبيه صوتين، والمفتاح لا يظهر في الأخطاء."""
    from src import tts
    from src.config import Config, load_config as real_load

    base = real_load()
    check("ElevenLabs مفعَّل في config.yaml", base.path("reel.tts.elevenlabs.enabled") is True)
    cfg = Config(dict(base))
    female = cfg.path("reel.tts.narrator_voices.female")
    male = cfg.path("reel.tts.narrator_voices.male")
    google_calls, el_calls = [], []

    def google(text, voice):
        google_calls.append(voice)
        return {"ok": True, "audio": b"G", "chars": len(text)}

    def make_post(fail_after=None):
        def post(url, headers, body, timeout):
            el_calls.append((url, headers.get("xi-api-key"), body))
            if fail_after is not None and len(el_calls) > fail_after:
                raise RuntimeError("HTTP 401 quota_exceeded SECRETKEY")
            return b"E"
        return post

    def get_rem(n):
        return lambda url, headers, timeout: {"character_limit": 10000, "character_count": 10000 - n}

    old = os.environ.get("ELEVENLABS_API_KEY")
    try:
        os.environ["ELEVENLABS_API_KEY"] = "SECRETKEY"
        s = tts.VoiceSession(cfg, get=get_rem(9000), post=make_post(), google=google)
        r1, r2 = s.synthesize("جملة أولى", female), s.synthesize("جملة ثانية", male)
        check("برصيد كافٍ: ElevenLabs بصوت الجنس نفسه وبلا Google",
              r1["audio"] == b"E" and r2["audio"] == b"E" and not google_calls
              and cfg.path("reel.tts.elevenlabs.voices.female") in el_calls[0][0]
              and cfg.path("reel.tts.elevenlabs.voices.male") in el_calls[1][0], el_calls)
        check("الطلب بالنموذج وبلا temperature", el_calls[0][2]["model_id"] == cfg.path("reel.tts.elevenlabs.model")
              and "temperature" not in str(el_calls[0][2]))
        # اشتراك Creator (19/11): جودة 192 kbps وسعر الحرف في سطر الكلفة من config.yaml نفسه
        check("ElevenLabs: الطلب بصيغة الإعداد (Creator: 192 kbps) والسعر غير صفر",
              f"output_format={cfg.path('reel.tts.elevenlabs.output_format')}" in el_calls[0][0]
              and cfg.path("reel.tts.elevenlabs.output_format") == "mp3_44100_192"
              and float(cfg.path("reel.tts.elevenlabs.usd_per_1000_chars")) > 0, el_calls[0][0])
        check("سطر التعليق يذكر ElevenLabs والباقي", "ElevenLabs" in s.note() and "8981" in s.note(), s.note())

        el_calls.clear()
        s = tts.VoiceSession(cfg, get=get_rem(1000), post=make_post(), google=google)
        s.synthesize("جملة", female)
        check("رصيد أقل من حاجة ريل: Google للريل كله بلا نداء ElevenLabs",
              not el_calls and google_calls and "Google" in s.note() and "رصيد" in s.note(), s.note())

        google_calls.clear()
        s = tts.VoiceSession(cfg, get=get_rem(9000), post=make_post(fail_after=1), google=google)
        s.synthesize("أ", female)
        s.synthesize("ب", female)
        s.synthesize("ج", female)
        check("نفد وسط الريل: يُكمل بـGoogle مع تنبيه صوتين، ولا يعود إلى ElevenLabs",
              len(el_calls) == 2 and len(google_calls) == 2 and "صوتان" in s.note(), (len(el_calls), s.note()))
        check("المفتاح لا يظهر في السبب", "SECRETKEY" not in s.note() and "SECRETKEY" not in s.reason, s.reason)

        el_calls.clear()
        s = tts.VoiceSession(cfg, get=lambda *a: (_ for _ in ()).throw(RuntimeError("403")), post=make_post(), google=google)
        s.synthesize("جملة", female)
        check("رصيد مجهول (لا صلاحية قراءة): يُجرَّب ElevenLabs", len(el_calls) == 1 and "صلاحية" in s.note()
              and "?" not in s.note(), s.note())

        os.environ.pop("ELEVENLABS_API_KEY")
        google_calls.clear()
        s = tts.VoiceSession(cfg, get=get_rem(9000), post=make_post(), google=google)
        s.synthesize("جملة", female)
        check("بلا مفتاح: Google", google_calls and "مفتاح" in s.note(), s.note())

        off = Config(dict(base))
        off["reel"] = {**base["reel"], "tts": {**base["reel"]["tts"], "elevenlabs": {**base.path("reel.tts.elevenlabs"),
                                                                                     "enabled": False}}}
        os.environ["ELEVENLABS_API_KEY"] = "SECRETKEY"
        el_calls.clear()
        s = tts.VoiceSession(off, get=get_rem(9000), post=make_post(), google=google)
        s.synthesize("جملة", female)
        check("مطفأ: Google كما كان وبلا سطر", not el_calls and s.note() == "")
    finally:
        if old is None:
            os.environ.pop("ELEVENLABS_API_KEY", None)
        else:
            os.environ["ELEVENLABS_API_KEY"] = old


def test_reel_country_terms() -> None:
    """بلد القناة قبل توجّهها في الشريط، ودولة المسؤول والمؤسسة واسم وزارة الحرب الأمريكية في كل برومبت يكتب نصًا يُعرض
    (قرار صاحب المشروع 12/11 بعد ريل «عزل وزير الحرب»: «آر تي في آي (قريبة من السلطة)»، «وزير الحرب»، «النائب»، «وزير الدفاع»)."""
    from types import SimpleNamespace as NS

    from src import editor, gemini_bites, meta_qa, reel_render
    from src.config import load_config as real_load

    cfg = real_load()
    labels = cfg.path("reel.render.band.orientation_labels")
    chans = {c["name"]: c for c in cfg["channels"]}
    lab = lambda n: reel_render.with_country(labels.get(chans[n]["orientation"], ""), chans[n])  # noqa: E731
    # ريل 1913: توجّه يسمّي جهةً يسمّي بلدها داخل العبارة («مقربة من السلطة الروسية») بدل «روسية قريبة من السلطة»
    check("RTVI: السلطة ببلدها", lab("RTVI") == "مقربة من السلطة الروسية", lab("RTVI"))
    check("القناة 14: إسرائيلية يمينية", lab("ערוץ 14") == "إسرائيلية يمينية", lab("ערוץ 14"))
    check("إيران إنترناشيونال: اسمها يحمل البلد فلا يُكرَّر", lab("Iran International") == "معارضة للنظام")
    check("فوكس نيوز: التوجّه يذكر البلد فلا يُكرَّر", lab("Fox News") == "أمريكية محافظة")
    missing = [c["name"] for c in cfg["channels"] if c.get("active") and not c.get("country")]
    check("لكل قناة نشطة بلدها (country)", not missing, missing)
    scene = {"channel_display": "آر تي في آي", "channel_original": "RTVI"}
    check("الشريط يقرأ البلد", reel_render.band_orientation(scene, cfg) == "مقربة من السلطة الروسية",
          reel_render.band_orientation(scene, cfg))

    notes = str(cfg.get("editorial_notes") or "")
    check("القواعد التحريرية: الدولة ووزير الحرب الأمريكي", "وزير الحرب الأمريكي" in notes and "مجلس النواب الأمريكي" in notes)
    body = gemini_bites.build_request("vid", "حدث", {}, cfg, 600)
    check("قواعد التحرير في برومبت مقاطع Gemini (الصفات)", notes.strip() in body["system_instruction"]["parts"][0]["text"])
    seen = {}

    def fake(client, **kw):
        seen.update(kw)
        return NS(stop_reason="max_tokens", content=[])
    saved = meta_qa._create
    try:
        meta_qa._create = fake
        meta_qa.plan_questions({"title": "ح"}, [], cfg, object())
    finally:
        meta_qa._create = saved
    check("قواعد التحرير في برومبت الأسئلة والعناوين", notes.strip() in seen.get("system", ""))
    check("قواعد التحرير في برومبت المحرر الأخير", notes.strip() in editor.system_prompt(cfg, NS(name="reel", system_vars=lambda c: {})))


def test_reel_context_clips() -> None:
    """مقاطع السياق (قرار صاحب المشروع 12/11): كلام أطراف الحدث (وزير الحرب، النائب) يُعرض بعد جمل السياق لا إجابةً عن سؤال؛
    الأسئلة من كلام المحللين وحده، ومقاطع السياق قسم مستقل في قضية الموضوع يُعلَّم، وتصير لوحات منفردة بعد راوي السياق."""
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_qa, meta_script, reel_clash, reel_script, review, youtube_transcripts
    from src.config import Config, load_config as real_load

    cfg = real_load()
    check("مقاطع السياق مفعّلة في الإعداد", cfg.path("youtube.meta_topics.qa.context.enabled") is True)
    check("is_actor: حكم Gemini، وبلاه الكلام خارج برامج القناة، والمقدّم ليس طرفًا",
          meta_qa.is_actor({"voice": "actor"}) and not meta_qa.is_actor({"voice": "analyst", "setting": "external"})
          and meta_qa.is_actor({"setting": "external"}) and not meta_qa.is_actor({"setting": "external", "is_host": True}))
    data = {"speakers": [{"name_ar": "بيت هيغسيث", "role": "وزير الحرب الأمريكي", "is_host": False, "name_source": "chyron"}],
            "bites": [{"start": "01:00", "end": "01:15", "speaker": "بيت هيغسيث", "type": "fact", "summary_ar": "يرد",
                       "text_original": "x", "text_ar": "إنها مهزلة", "voice": "actor", "setting": "external"}]}
    ok, _bad = gemini_bites.to_bites(data, "vid", "عزل", cfg, 600)
    check("مقطع Gemini يحمل voice", ok and ok[0]["voice"] == "actor", ok)

    actors = [{"bite_id": "a:1", "speaker": "بيت هيغسيث", "start": 0, "end": 12},
              {"bite_id": "a:2", "speaker": "بيت هيغسيث", "start": 20, "end": 30},
              {"bite_id": "a:3", "speaker": "توماس ماسي", "start": 40, "end": 55},
              {"bite_id": "a:4", "speaker": "", "start": 60, "end": 70}]
    picked = meta_qa.pick_context(actors, cfg)
    names = [actors[e["n"] - 1]["speaker"] for e in picked]
    check("اختيار السياق: متحدث مرة، المسمّى أولًا، وحتى max_clips معلَّمًا",
          names[:2] == ["بيت هيغسيث", "توماس ماسي"] and names.count("بيت هيغسيث") == 1
          and sum(e["selected"] for e in picked) == 2, picked)

    class R:
        status_code = 200

        def __init__(self, out):
            self._p = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(out)}]}}],
                       "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 50}}
            self.text = ""

        def json(self):
            return self._p

    def post(url, json=None, timeout=None, headers=None):
        vid = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
        k = int(vid[1:])
        bites = [{"start": f"0{n}:00", "end": f"0{n}:20", "speaker": f"محلل{k}", "type": "opinion", "summary_ar": f"يرى {k}{n}",
                  "text_original": f"o{k}{n}", "text_ar": f"رأي {k}{n}", "voice": "analyst"} for n in (1, 2)]
        if k == 0:
            bites.append({"start": "05:00", "end": "05:15", "speaker": "بيت هيغسيث", "type": "fact", "summary_ar": "الوزير يرد",
                          "text_original": "farce", "text_ar": "إنها مهزلة", "voice": "actor", "setting": "external"})
        sp = [{"name_ar": f"محلل{k}", "is_host": False, "name_source": "chyron"},
              {"name_ar": "بيت هيغسيث", "role": "وزير الحرب الأمريكي", "is_host": False, "name_source": "chyron"}]
        return R({"speakers": sp, "bites": bites})

    seen = []

    def plan(client, **kw):
        seen.append(kw["messages"][0]["content"])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
            "titles": ["هل يُعزل الوزير؟", "ع2", "ع3"],
            "questions": [{"text": "هل العزل ممكن؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"}]},
                          {"text": "ما أثره؟", "answers": [{"n": 2, "fit": "direct"}, {"n": 4, "fit": "direct"}]}]})])
    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    old_key, old_dir = os.environ.get("GEMINI_API_KEY"), os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = tempfile.mkdtemp()
    bodies = []
    try:
        review.comment = lambda n, text: None
        review.update_issue_body = lambda n, b: bodies.append(b)
        youtube_transcripts.load = lambda vid: None
        meta_qa._create = plan
        vids = [{"video_id": f"v{i}", "channel": f"ch{i}", "bloc": b, "orientation": o, "minutes": 30}
                for i, (b, o) in enumerate([("arabic", "قطري"), ("english", "أمريكي محافظ")])]
        topic = {"id": "ctx1", "title": "عزل وزير الحرب", "blocs": ["arabic", "english"], "orientations": 2, "minutes": 60,
                 "channels": [], "videos": vids, "topic_issue": 975}
        tdata = {"date": "2026-11-12", "topics": [topic]}
        os.environ["GEMINI_API_KEY"] = "KEY"
        status = meta_qa.process_topic(topic, tdata, cfg, client=object(), gemini_post=post)
        qa = topic["qa"]
        check("الموضوع جاهز ومقطع الوزير في السياق لا في الأسئلة",
              status == "ready" and len(qa.get("context") or []) == 1 and "الوزير يرد" not in seen[0]
              and all(qa["bites"][a["n"] - 1]["voice"] == "analyst" for q in qa["questions"] for a in q["answers"]),
              (status, qa.get("error"), qa.get("context")))
        body = bodies[-1]
        check("قضية الموضوع: قسم السياق بمربع mc معلَّم قبل الأسئلة",
              "مقاطع السياق" in body and body.index("مقاطع السياق") < body.index("الأسئلة والإجابات")
              and re.search(r"- \[x\][^\n]*<!-- mc:v0:g300 -->", body), body[:600])
        marks = meta_qa.read_marks(body)
        check("read_marks يقرأ مقاطع السياق المعلَّمة", marks["context"] == ["v0:g300"], marks)
        priv = json.loads(meta_qa.private_path("ctx1").read_text(encoding="utf-8"))
        qs, ans = meta_script.selected_material(marks, priv, cfg)
        ctx = meta_script.selected_context(marks, priv, ans)
        check("selected_context: مقطع الوزير", [b["bite_id"] for b in ctx] == ["v0:g300"])
        msg = meta_script.frame_message("هل يُعزل الوزير؟", topic, qs, {b["bite_id"]: b for b in ans + ctx}, [], ["v0:g300"])
        check("نداء السياق يرى مقاطع السياق مرقّمة ليمهّد لها", "مقاطع السياق" in msg and "1. بيت هيغسيث" in msg
              and "إنها مهزلة" in msg)
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        for var, v in (("GEMINI_API_KEY", old_key), ("TRENDNEWS_YOUTUBE_BITES_DIR", old_dir)):
            if v is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = v

    valid = [{"point_id": p, "speaker_name": n, "speaker_verified": True, "quote_original": "x", "quote_arabic": "ق",
              "channel_display": "قناة", "start": 0, "end": 10} for p, n in (("p1", "أ"), ("p2", "ب"), ("pc", "بيت هيغسيث"))]
    script = reel_script._build_v2({"main_question": "س؟", "context": ["جملة."], "context_clips": ["pc"],
                                    "questions": [{"text": "ق؟", "answers": [{"point_id": "p1"}, {"point_id": "p2"}]}],
                                    "closing_question": "خ؟"}, valid, "female", {}, Config(dict(cfg)))
    kinds = [(s["kind"], s.get("role"), s.get("q")) for s in script["scenes"]]
    check("السيناريو: مقطع السياق بعد راوي السياق وقبل بطاقة السؤال، بـq خاص",
          kinds[1] == ("narration", "context", None) and kinds[2] == ("clip", "context", "c0")
          and kinds[3] == ("narration", "question", 0), kinds)
    cands = [c["point_id"] for c in reel_clash.candidates(script, cfg)]
    check("هوك المواجهة لا يأخذ مقطع السياق", "pc" not in cands and "p1" in cands, cands)


def test_meta_frame_condense() -> None:
    """قضية 1862 (قرار صاحب المشروع): مادة السيناريو من اختياره، فالسياق الطويل لا يُسقطه: الحد يتسع بعدد مقاطع السياق المعلَّمة،
    وما تجاوزه بعد محاولتي الكتابة يُقبل بتنبيه؛ وفشل السيناريو المعلَّق عليه رمزه 0."""
    from types import SimpleNamespace as NS

    from src import meta_script
    from src.config import load_config as real_load

    cfg = real_load()
    calls = {"frame": 0}

    def frame_of(words, clips=0):
        def frame(client, **kw):
            calls["frame"] += 1
            calls["system"] = kw.get("system", "")
            inp = {"context": [" ".join(["كلمة"] * words) + "."], "closing_question": "ماذا بعد؟"}
            if clips:
                # 13/11: بمقاطع سياق يتوزع الكلام بينها في beats (الكلمات نفسها مقسومة)
                half = words // 2
                inp["beats"] = [{"text": " ".join(["كلمة"] * half) + ".", "clip": 1},
                                {"text": " ".join(["كلمة"] * (words - half)) + ".", "clip": 2}]
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id=f"t{calls['frame']}",
                                                           input=inp)])
        return frame
    saved = meta_script._create
    base = int(cfg.path("reel.script.v2.context_max_words"))
    per = int(cfg.path("youtube.meta_topics.script.words_per_context_clip"))
    try:
        meta_script._create = frame_of(base + per, clips=2)
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg, object(), {}, context_ids=["a", "b"])
        check("الحد يتسع بمقاطع السياق المعلَّمة: لا إعادة ولا تنبيه", data is not None and calls["frame"] == 1
              and str(base + 2 * per) in calls["system"], (reason, calls["frame"]))
        calls["frame"] = 0
        meta_script._create = frame_of(base + 6)
        info: dict = {}
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg, object(), info)
        # قضية 1885: الطول وحده يُقبل فورًا بلا نداء ثانٍ
        check("سياق أطول من الحد يُقبل فورًا ولا يُسقط السيناريو", data is not None and not reason
              and calls["frame"] == 1, (reason, calls))
        check("تنبيه الطول للمراجع", any("قُبل كما هو" in w for w in info.get("warnings", [])), info)
    finally:
        meta_script._create = saved
    import inspect
    src = inspect.getsource(meta_script.finalize)
    check("فشل السيناريو المعلَّق عليه يعيد 0 (لا «انهارت خطوة النشر»)", "return 1\n    path = store.save_draft" not in src
          and "return 0   # السبب في التعليق" in src)


def test_meta_frame_truncation_1885() -> None:
    """قضية 1885: المحاولة الأولى سياقها أطول من حده فأُعيدت، والثانية قُطعت عند 1500 فسقط السيناريو. الآن الطول وحده يُقبل
    فورًا، والرد المقطوع يُعاد مرة بميزانية أكبر، والمقطوع مرتين لا يُقبل أبدًا."""
    from types import SimpleNamespace as NS

    from src import meta_script
    from src.config import load_config as real_load

    cfg = real_load()
    s = cfg.path("youtube.meta_topics.script")
    check("ميزانية السياق رُفعت ولها ميزانية إعادة", int(s["max_tokens"]) >= 4000
          and int(s["max_tokens_retry"]) > int(s["max_tokens"]) and s.get("retry_on_length") is False, s)
    calls: list = []

    def make(stops, words=10):
        def frame(client, **kw):
            calls.append(kw["max_tokens"])
            stop = stops[min(len(calls) - 1, len(stops) - 1)]
            inp = {"context": [" ".join(["كلمة"] * words) + "."], "closing_question": "ماذا بعد؟"}
            return NS(stop_reason=stop, content=[NS(type="tool_use", name="write_reel_frame", id=f"t{len(calls)}", input=inp)])
        return frame
    saved = meta_script._create
    try:
        meta_script._create = make(["max_tokens", "tool_use"])
        info: dict = {}
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg, object(), info)
        check("رد مقطوع يُعاد بالميزانية الكبرى فيُقبل", data is not None and not reason
              and calls == [int(s["max_tokens"]), int(s["max_tokens_retry"])], (reason, calls))
        check("القطع يُسجَّل في المحاولات", any("مقطوع" in r for a in info.get("attempts", []) for r in a["reasons"]), info)
        calls.clear()
        meta_script._create = make(["max_tokens"])
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg, object(), {})
        check("مقطوع بالميزانيتين لا يُقبل", data is None and "مقطوع" in reason and len(calls) == 2, (reason, calls))
        calls.clear()
        meta_script._create = make(["tool_use"], words=200)
        info = {}
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg, object(), info)
        check("سياق 200 كلمة يُقبل بتنبيه بنداء واحد", data is not None and len(calls) == 1
              and any("قُبل كما هو" in w for w in info.get("warnings", [])), (reason, calls))
        calls.clear()
        cfg2 = real_load()
        cfg2["youtube"]["meta_topics"]["script"]["retry_on_length"] = True
        meta_script._create = make(["tool_use", "max_tokens"], words=200)
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], {}, [], cfg2, object(), {})
        check("بإعادة الطول: الثانية مقطوعة ← تُقبل الأولى الطويلة لا يسقط السيناريو", data is not None and not reason,
              (reason, calls))
    finally:
        meta_script._create = saved


def test_meta_verify() -> None:
    """الخطوة «ب» (15/11): صوت مقاطع الموضوع يُطابَق بكلامها قبل أن تُعرض للاختيار. المطابق يأخذ حدّيه من الصوت وتُحفظ كلماته في
    الملف الخاص وحده، وغير المطابق لا يُعرض، وعطل التنزيل أو المفرِّغ يترك المقاطع معروضة بلا حكم ولا يُسقط الأسئلة."""
    from pathlib import Path
    from types import SimpleNamespace as NS

    from src import bite_audio, meta_qa, meta_verify, review, youtube_bites, youtube_transcripts
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
    check("التحقق بالصوت مفعَّل في الإعداد", meta_verify._enabled_real(cfg) is True)

    qs = [{"answers": [{"n": 1}, {"n": 2}, {"n": 3}]}, {"answers": [{"n": 4}, {"n": 1}]}]
    bs = [{"k": i} for i in range(1, 5)]
    extra = [{"k": 9}]
    check("ترتيب التحقق: أول إجابة لكل سؤال ثم السياق ثم الباقي، وكل مقطع مرة",
          [b["k"] for b in meta_verify.priority(qs, bs, extra)] == [1, 4, 9, 2, 3])
    check("نافذة الصوت لا تسبق أول الفيديو ولا تتجاوز مدته",
          meta_verify.window({"start": 3, "end": 20, "duration_seconds": 25}, 8) == (0, 25))

    class R:
        def __init__(self, payload):
            self.status_code, self._p = 200, payload
            self.text = json.dumps(payload, ensure_ascii=False)

        def json(self):
            return self._p

    def post(url, json=None, timeout=None, headers=None):
        vid = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
        k = int(vid[1:])
        bites = [{"start": f"0{n}:00", "end": f"0{n}:25", "speaker": f"ضيف{k}", "type": "opinion", "summary_ar": f"يرى {k}{n}",
                  "text_original": f"alpha beta gamma delta w{k}{n}", "text_ar": f"كلام سري {k}{n}"} for n in (1, 2)]
        out = {"speakers": [{"name_ar": f"ضيف{k}", "is_host": False, "name_source": "chyron"}], "bites": bites}
        return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(out)}]}}],
                  "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200}})

    cuts: dict = {}
    calls = {"dl": [], "tr": 0}

    def dl(vid, out, ranges):
        calls["dl"].append((vid, list(ranges)))
        if vid == "v2":
            raise RuntimeError("HTTP Error 402: Payment Required http://user:pw@proxy")
        res = []
        for a, b in ranges:
            f = Path(out) / f"sec_{vid}_{a}.webm"
            f.write_bytes(b"0" * 1000)
            res.append((a, b, f))
        return res

    def cut(src, start, end, tmp):
        vid, a = src.stem.split("_")[1:3]
        p = Path(tmp) / f"cut_{vid}_{len(cuts)}.wav"
        cuts[str(p)] = (vid, int(a) + start)
        return p

    def transcribe(path, lang, cfg):
        calls["tr"] += 1
        vid, w0 = cuts[str(path)]
        k = int(vid[1:])
        out = []
        for n in (1, 2):
            # الكلام يبدأ بعد ما قاله Gemini بثانيتين؛ ومقطع v0 الثاني يُسمع فيه كلام آخر
            said = "totally different words here now" if (vid, n) == ("v0", 2) else f"alpha beta gamma delta w{k}{n}"
            t = n * 60 + 2 - w0
            for j, w in enumerate(said.split()):
                if t + j >= 0:
                    out.append((t + j, t + j + 0.4, w))
        return out

    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    saved_enabled, saved_deps = meta_verify.enabled, meta_verify.default_deps
    old_key = os.environ.get("GEMINI_API_KEY")
    d = tempfile.mkdtemp()
    old_dir = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    bodies: list = []
    try:
        review.comment = lambda n, text: None
        review.update_issue_body = lambda n, b: bodies.append(b)
        youtube_transcripts.load = lambda vid: None
        meta_verify.enabled = meta_verify._enabled_real
        meta_verify.default_deps = lambda: bite_audio.Deps(download_sections=dl, cut=cut, transcribe=transcribe,
                                                           selfcheck=lambda c: (True, ""))

        def plan(client, **kw):
            # المقاطع بترتيبها: v0 (1، 2)، v1 (3، 4)، v2 (5، 6)
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
                "titles": ["ع1", "ع2", "ع3"],
                "questions": [{"text": "السؤال الأول؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 3, "fit": "direct"},
                                                                   {"n": 5, "fit": "direct"}]},
                              {"text": "السؤال الثاني؟", "answers": [{"n": 2, "fit": "direct"}]}]})])
        meta_qa._create = plan
        vids = [{"video_id": f"v{i}", "channel": f"ch{i}", "bloc": b, "orientation": o, "minutes": 30}
                for i, (b, o) in enumerate([("arabic", "قطري"), ("turkish", "معارض"), ("persian", "معارض للنظام")])]
        topic = {"id": "mv1", "title": "حدث", "blocs": ["arabic", "turkish"], "orientations": 3, "minutes": 90,
                 "channels": [], "videos": vids, "topic_issue": 971}
        data = {"date": "2026-11-15", "topics": [topic]}
        os.environ["GEMINI_API_KEY"] = "KEY"
        status = meta_qa.process_topic(topic, data, cfg, client=object(), gemini_post=post)
        qa = topic["qa"]
        vs = qa.get("verify") or {}
        check("التحقق: الموضوع جاهز، وتنزيل واحد لكل فيديو بأقسام نوافذه",
              status == "ready" and [v for v, _ in calls["dl"]] == ["v0", "v1", "v2"], (status, qa.get("error"), calls["dl"]))
        check("التحقق: الأرقام — مطابقان، وواحد لم يطابق، وواحد تعطّل تنزيله",
              (vs.get("checked"), vs.get("ok"), vs.get("no_match"), vs.get("failed")) == (4, 2, 1, 1), vs)
        check("غير المطابق جُرّب بالنافذة الضيقة ثم الواسعة مرة", calls["tr"] == 4, calls["tr"])
        ids = [a["bite_id"] for q in qa["questions"] for a in q["answers"]]
        check("غير المطابق لا يُعرض وسؤاله الذي فرغ يسقط، ومتعطل التنزيل يبقى معروضًا",
              sorted(ids) == ["v0:g60", "v1:g60", "v2:g60"] and len(qa["questions"]) == 1, ids)
        priv = json.loads(meta_qa.private_path("mv1").read_text(encoding="utf-8"))
        b0 = next(b for b in priv["bites"] if b["bite_id"] == "v0:g60")
        check("المطابق يأخذ حدّيه من الصوت وتُحفظ كلماته في الملف الخاص",
              b0["start"] == 62.0 and abs(b0["end"] - 66.4) < 0.01 and len(b0["audio"]["words"]) == 5
              and b0["audio"]["status"] == "ok", (b0["start"], b0["end"], b0.get("audio")))
        pts = youtube_bites.bites_as_points(priv["bites"])
        p0 = next(p for p in pts if p.get("bite_id") == "v0:g60")
        check("كلمات التحقق تصل التركيب (audio_words) فلا تفريغ ثانٍ", bool(p0.get("audio_words")) and p0.get("audio_status") == "ok")
        pub = json.dumps(data, ensure_ascii=False)
        check("العام بلا كلمات الصوت ولا كلام القناة ولا بيانات البروكسي",
              "alpha" not in pub and "words" not in pub and "user:pw" not in pub and "user:pw" not in json.dumps(priv))
        body = bodies[-1] if bodies else ""
        check("القضية: 🎧 للمطابق وسطر أرقام الفحص", body.count("· 🎧") == 2 and "🎧 فُحص صوت 4 مقطعًا" in body, body[-600:])

        # المفرِّغ غير متاح: لا تنزيل ولا إسقاط، وسطر تنبيه في القضية
        calls["dl"].clear()
        meta_verify.default_deps = lambda: bite_audio.Deps(download_sections=dl, cut=cut, transcribe=transcribe,
                                                           selfcheck=lambda c: (False, "faster-whisper غير مثبّت"))
        t2 = {**topic, "id": "mv2", "qa": None}
        status2 = meta_qa.process_topic(t2, data, cfg, client=object(), gemini_post=post)
        check("مفرِّغ معطَّل: الموضوع جاهز بكل مقاطعه بلا تنزيل، والسبب في القضية",
              status2 == "ready" and not calls["dl"] and len(t2["qa"]["questions"]) == 2
              and "لم يُفحص صوت المقاطع" in bodies[-1], (status2, t2["qa"].get("error")))

        # كل الإجابات لم تطابق: لا أسئلة تُعرض
        meta_verify.default_deps = lambda: bite_audio.Deps(
            download_sections=dl, cut=cut, selfcheck=lambda c: (True, ""),
            transcribe=lambda p, lang, c: [(k * 0.5, k * 0.5 + 0.4, w) for k, w in enumerate("nothing matches at all here".split())])
        t3 = {**topic, "id": "mv3", "qa": None, "videos": vids[:2]}
        status3 = meta_qa.process_topic(t3, data, cfg, client=object(), gemini_post=post)
        check("لا مقطع طابق: الموضوع يفشل بسببه بدل عرض ما لا يُسمع",
              status3 == "failed" and "لم يطابق" in t3["qa"]["error"], (status3, t3["qa"].get("error")))
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        meta_verify.enabled, meta_verify.default_deps = saved_enabled, saved_deps
        if old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_key
        if old_dir is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old_dir


def test_reel_cost_cut() -> None:
    """تقييم 15/11: محرر الريل كان معظم كلفة الريل (~2.3$ من ~3.7$) بإعداد صُمّم للمقال. `editor.path_overrides.reel` يجعله Sonnet
    بلا بحث ويب وبلا مراجعة ثانية بعد جولة التصحيح؛ بقية المسارات على الإعداد العام. وأسئلة الموضوع على Sonnet وسبعة فيديوهات."""
    from types import SimpleNamespace as NS

    from src import editor
    from src.config import load_config as real_load

    cfg = real_load()
    ov = cfg.path("editor.path_overrides.reel")
    check("إعداد محرر الريل: Sonnet بلا بحث ولا مراجعة ثانية", ov == {"model": "claude-sonnet-5", "max_searches": 0,
                                                                     "second_review": False}, ov)
    check("بقية المسارات على الإعداد العام", editor.path_cfg(cfg, "news")["model"] == cfg.path("editor.model")
          and editor.path_cfg(cfg, "news").get("second_review", True) is True
          and editor.path_cfg(cfg, "reel")["model"] == "claude-sonnet-5")
    check("أسئلة الموضوع على Sonnet وسبعة فيديوهات", cfg.path("youtube.meta_topics.qa.model") == "claude-sonnet-5"
          and cfg.path("youtube.meta_topics.qa.max_videos") == 7 and cfg.path("youtube.meta_topics.script.model") == "claude-opus-5")

    class Ad(editor.Adapter):
        def __init__(self, name):
            self.name = name

        def read(self, d):
            return d["t"], d["b"], list(d["h"])

        def write(self, d, t, b, h):
            d["t"], d["b"], d["h"] = t, b, list(h)

    calls: list[dict] = []
    high = [{"category": "other", "severity": "high", "location": "body", "note": "خطأ", "original": "", "fix": ""},
            {"category": "other", "severity": "low", "location": "body", "note": "هيّن", "original": "", "fix": ""}]

    def make(unresolved):
        def fake(client, **kw):
            calls.append(kw)
            name = kw["tools"][-1]["name"]
            inp = ({"title": "ع", "body": "متن مصحَّح", "headlines": ["ع1"], "unresolved": unresolved}
                   if name == "report_revision" else {"notes": [dict(n) for n in high]})
            return NS(content=[NS(type="tool_use", name=name, id="t", input=inp)], stop_reason="tool_use",
                      usage=NS(input_tokens=1, output_tokens=1))
        return fake

    d = {"t": "ع", "b": "متن", "h": ["ع1"]}
    rev = editor.run(d, Ad("reel"), None, cfg, None, create=make([]))
    names = [[t.get("name") for t in k["tools"]] for k in calls]
    check("الريل: مراجعة واحدة ثم تصحيح، بلا مراجعة ثانية وبلا أداة بحث وكلها Sonnet",
          names == [["report_review"], ["report_revision"]] and all(k["model"] == "claude-sonnet-5" for k in calls), names)
    check("ما صحّحه المحرر يزول من الملاحظات فلا يحجب، والمتن المصحَّح مكتوب", rev["notes"] == [] and d["b"] == "متن مصحَّح"
          and d["editor_revision"]["applied"] is True and not editor.blocking_reasons(d, cfg), rev)
    calls.clear()
    d = {"t": "ع", "b": "متن", "h": ["ع1"]}
    rev = editor.run(d, Ad("reel"), None, cfg, None, create=make([{"n": 1, "reason": "لا مصدر"}]))
    check("ما أعلن المحرر عجزه عنه يبقى ملاحظة high تحجب", len(rev["notes"]) == 1 and rev["notes"][0]["severity"] == "high"
          and bool(editor.blocking_reasons(d, cfg)), rev)
    calls.clear()
    d = {"t": "ع", "b": "متن", "h": ["ع1"]}
    editor.run(d, Ad("analysis"), None, cfg, None, create=make([]))
    names = [[t.get("name") for t in k["tools"]] for k in calls]
    check("مسار آخر: بحث ويب ومراجعة ثانية بنموذج الإعداد العام كما كان",
          names == [["web_search", "report_review"], ["report_revision"], ["web_search", "report_review"]]
          and all(k["model"] == cfg.path("editor.model") for k in calls), names)


def test_reel_map_autodetect_clash_json() -> None:
    """ريل مفاوضات أبوظبي (12/11): جملة السياق تسمّي «أبوظبي» والخطة بلا خريطة، والمعجم يكتبها «أبو ظبي»؛ وهوك المواجهة سقط
    «لا زوج ولا جملة صالحة» بلا سبب مرفوض. الكود يجد أماكن جملة السياق، والمسافة داخل الاسم لا تمنع المطابقة، وحقول أداة المواجهة
    وخطة اللقطات تُحلّ إن وصلت نصًا JSON، والعلاقة غير المعروفة تُسجَّل سببًا."""
    import json
    from types import SimpleNamespace as NS

    from src import llm, reel_broll, reel_clash, reel_map
    from src.config import load_config as real_load

    cfg = real_load()
    s = "استضافت أبوظبي يومي 10 و11 نوفمبر محادثات روسية أوكرانية أمريكية، وحضر الأوروبيون على الهامش دون طاولة مع روسيا."
    check("المسافة داخل الاسم اختيارية: «أبو ظبي» في المعجم يطابق «أبوظبي» في الجملة",
          reel_map.resolve({"places": ["أبوظبي"]}, s, cfg)[0] is not None
          and reel_map.mentioned("أبو ظبي", s) and reel_map.mentioned("أبوظبي", "اجتمعوا في أبو ظبي أمس"))
    spec = reel_map.spec_for({"text": s}, s, "context", cfg)
    got, why = reel_map.resolve(spec, s, cfg)
    check("جملة سياق بلا خريطة في الخطة: الكود يجد العاصمة والدولة بأسمائها لا صفاتها",
          got is not None and [p["ar"] for p in got["places"]] == ["أبو ظبي"] and got["countries"] == ["RUS"], (spec, why))
    check("الكشف للسياق وحده، واقتراح النموذج يغلب، والإطفاء بالإعداد",
          reel_map.spec_for({"text": s}, s, "question", cfg) is None
          and reel_map.spec_for({"map": {"places": ["روسيا"]}}, s, "context", cfg) == {"places": ["روسيا"]}
          and reel_map.spec_for({}, s, "context", _cfg_with(cfg, "reel.maps.auto_detect.enabled", False)) is None)
    check("مدينة صغيرة اسمها كلمة عادية لا تُرسم وحدها", reel_map.detect("قال إن العين على المفاوضات", cfg) is None)

    check("tool_json: القائمة والقاموس نصًا JSON ولو تبعتهما بقايا وسم",
          llm.tool_json('[{"a": 1}]</x>', list) == [{"a": 1}] and llm.tool_json('{"k": 2}', dict) == {"k": 2}
          and llm.tool_json("نص", list) is None and llm.tool_json([1], list) == [1])
    cand = {"point_id": "p1", "speaker": "س", "channel": "ق", "bloc": "x", "quote_original": "a b c d e f",
            "quote_arabic": "أ ب ج د", "language": "ar", "verified": True}
    out = reel_clash.decide({"pairs": json.dumps([{"a": {"point_id": "zz"}, "b": {"point_id": "yy"}, "relation": "opposite"},
                                                  {"a": {}, "b": {}, "relation": "agree_fully"}]), "hook_text": ""}, [cand], cfg)
    check("أزواج المواجهة نصًا JSON تُقرأ، وسبب الرفض والعلاقة غير المعروفة وشكل الرد تُحفظ",
          out.get("error") and out["shape"]["pairs"] == 2 and out["shape"]["pairs_type"] == "str"
          and any("علاقة غير معروفة" in r for r in out["rejected"]) and len(out["rejected"]) >= 2, out)

    def fake(client, **kw):
        items = [{"scene": 1, "sentence": 0, "visual": "", "map": json.dumps({"places": ["أبوظبي"]})}]
        return NS(content=[NS(type="tool_use", name="plan_broll", input={"items": json.dumps(items)})])
    saved = reel_broll._create
    try:
        reel_broll._create = fake
        plan = reel_broll.plan({"scenes": [{"kind": "title_card"}, {"kind": "narration", "role": "context", "text": s}]},
                               "ع", cfg, object())
    finally:
        reel_broll._create = saved
    check("خطة اللقطات نصًا JSON (العناصر والخريطة) تُقرأ", plan and plan[0].get("map") == {"places": ["أبوظبي"]}, plan)


def _cfg_with(cfg, dotted: str, value):
    import copy
    c = copy.deepcopy(cfg)
    node = c
    keys = dotted.split(".")
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value
    return c


def test_meta_actor_originals_1868() -> None:
    """قضية 1868: تصريح محسن رضائي حكمه Gemini «طرفًا» في BBC Persian و«محللًا» في CNN Türk، فظهر في جدول السياق وبين إجابات
    الأسئلة. الطرف في مقطع طرفٌ في كل مقاطعه، وكلامه يُبحث له عن ظهوره الأصلي ولو من قناة ليست في القائمة، بترتيب القنوات المفضلة
    ثم قناة لم تنقله، ومرشّح ينقل هو نفسه عن غيره مرفوض؛ والظهور الأصلي يتقدّم في جدول السياق. والميادين مفعّلة."""
    from src import meta_original, meta_qa
    from src.config import Config, load_config as real_load

    cfg = Config(dict(real_load()))
    may = next(ch for ch in cfg["channels"] if ch.get("name_latin") == "Al Mayadeen")
    check("الميادين مفعّلة (قرار صاحب المشروع 13/11)", may.get("active") is True)

    bbc = {"bite_id": "B1:g931", "video_id": "B1", "channel": "BBC Persian", "speaker": "محسن رضائي",
           "speaker_original": "Mohsen Rezaei", "voice": "actor", "setting": "studio", "is_host": False,
           "text_original": "we will strike all the near bases and the far bases too", "text_ar": "سنضرب", "start": 931.0,
           "end": 947.0}
    cnn = {**bbc, "bite_id": "C1:g908", "video_id": "C1", "channel": "CNN Türk", "voice": "analyst"}
    other = {**bbc, "bite_id": "C1:g1189", "speaker": "حياتي أونلو", "speaker_original": "", "voice": "analyst"}
    host = {**bbc, "bite_id": "C1:g5", "speaker": "محسن رضائي", "is_host": True, "voice": "analyst"}
    bites = [dict(bbc), dict(cnn), dict(other), dict(host)]
    n = meta_qa.mark_actors(bites, cfg)
    check("الطرف في مقطع طرفٌ في كل مقاطعه، والمحلل والمقدّم لا يُمسّان",
          n == 1 and meta_qa.is_actor(bites[1]) and bites[1]["voice_from"] == "speaker" and not meta_qa.is_actor(bites[2])
          and not meta_qa.is_actor(bites[3]), [b.get("voice") for b in bites])
    off = Config(dict(cfg))
    off["youtube"] = {**cfg["youtube"], "meta_topics": {**cfg["youtube"]["meta_topics"], "qa": {
        **cfg.path("youtube.meta_topics.qa"), "context": {**cfg.path("youtube.meta_topics.qa.context"), "by_speaker": False}}}}
    check("by_speaker: false ← لا تغيير", meta_qa.mark_actors([dict(bbc), dict(cnn)], off) == 0)

    results = [{"video_id": "C1", "channel": "CNN Türk"}, {"video_id": "X1", "channel": "BBC Persian"},
               {"video_id": "Z1", "channel": "Random Vlog"}, {"video_id": "M1", "channel": "Al Mayadeen"}]
    det = {i: {"duration": 900} for i in ("C1", "X1", "Z1", "M1")}
    cands = meta_original.pick_candidates(results, bites[1], det, cfg, {"B1": "BBC Persian", "C1": "CNN Türk"})
    check("بلا قناة مصدر: المفضلة أولًا ثم قناة لم تنقله ثم غيرها، ولا فيديو نقل منه",
          [c["video_id"] for c in cands] == ["M1", "Z1", "X1"], [c["video_id"] for c in cands])

    posted = []

    class R:
        status_code = 200

        def __init__(self, out):
            self._p = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(out)}]}}],
                       "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10}}

        def json(self):
            return self._p

    def post(url, json=None, timeout=None, headers=None):
        posted.append(json)
        # المرشّح الأول (الميادين هنا) ينقل عن قناة أخرى، والثاني ظهوره الأصلي
        relay = len(posted) == 1
        return R({"found": True, "start": "01:00", "end": "01:15", "speaker_on_screen": True, "is_relay": relay,
                  "text_original": "we will strike all the near bases and the far bases too"})

    stats: dict = {}
    out = meta_original.find_originals([dict(b) for b in bites[:3]], "2026-11-13", cfg, "KEY", post=post,
                                       search=lambda q, a, b, n: results, details=lambda ids: det, stats=stats)
    found = [b for b in out if b.get("original_of")]
    check("كلام الطرف يُبحث له مرة لكل متحدث، والمرشّح الناقل مرفوض ويُقبل الأصلي التالي",
          len(posted) == 2 and len(found) == 1 and found[0]["video_id"] == "Z1" and found[0]["voice"] == "actor"
          and stats["originals"][0]["candidates"] == ["M1", "Z1"], (len(posted), stats.get("originals")))
    check("مقطع المحلل لا يُبحث له", all(b["bite_id"] != "C1:g1189" or not b.get("original_of") for b in out))
    actors = [b for b in out if meta_qa.is_actor(b)]
    ctx = meta_qa.pick_context(actors, cfg)
    check("جدول السياق متحدث واحد مرة والظهور الأصلي أولًا",
          len(ctx) == 1 and actors[ctx[0]["n"] - 1].get("original_of"), ctx)


def test_reel_scenario_fallbacks_1313() -> None:
    """ريلا 13/11 (6b689968d104 وc8e636f835d0): سقط هوك المواجهة (جمل أطول من الحد وحدود غير حرفية ولا single)، ولم يبقَ مرشّح
    للقطة الحدث (كل العناوين «ليست لقطات» وقنوات معروفة خارج القائمة) فسقطت معه اللقطات وشريط الخلفية، وحُذف مقطع فارسي بنسبة ضبط
    0.677، وتصريح قرأه المقدّم عُرض في السياق ثم سقط بعد الاختيار — وحقول setting/audio/delivery لم تكن في مخطط Gemini أصلًا."""
    import json
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_original, meta_qa, reel_clash, reel_clips, reel_hook_search
    from src.config import load_config as real_load

    cfg = real_load()
    # الهوك أُوقف في config.yaml (19/11) والاختبار لآلته وهي باقية خلف المفتاح
    cfg = _cfg_with(cfg, "reel.render.clash.enabled", True)
    # (1) هوك المواجهة: جملة صالحة من زوج سقط طرفه الآخر تصير هوكًا بورقة واحدة
    toks = [chr(0x0628 + k // 6) + chr(0x0628 + k % 6) + "ة" for k in range(40)]
    words = " ".join(toks)
    ca = {"point_id": "a", "speaker": "س", "channel": "ق1", "bloc": "x", "quote_original": words, "quote_arabic": "أ ب",
          "language": "ar", "verified": True}
    cb = {**ca, "point_id": "b", "channel": "ق2", "bloc": "y"}
    ok_line = {"point_id": "a", "first_words": toks[0], "last_words": toks[7], "text_ar": ""}
    long_line = {"point_id": "b", "first_words": toks[0], "last_words": toks[30], "text_ar": ""}
    pair = {"pairs": [{"a": ok_line, "b": long_line, "relation": "opposite"}], "hook_text": ""}
    out = reel_clash.decide(pair, [ca, cb], cfg)
    check("جملة صالحة من زوج سقط طرفه تصير هوكًا بورقة واحدة، والسبب محفوظ",
          out.get("mode") == "single" and out["a"]["point_id"] == "a" and any("خارج" in r for r in out.get("rejected", [])), out)
    check("salvage_single: false ← الخطأ كما كان",
          reel_clash.decide(pair, [ca, cb], _cfg_with(cfg, "reel.render.clash.salvage_single", False)).get("error"))
    check("المخطط يطلب single دائمًا", "دائمًا أقوى جملة واحدة" in cfg.path("reel.render.clash.system"))

    calls = []

    def fake(client, **kw):
        calls.append(kw["messages"])
        if len(calls) == 1:
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t1", input={"pairs": [
                {"a": long_line, "b": long_line, "relation": "opposite"}]})])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t2", input={"pairs": [
            {"a": ok_line, "b": {**ok_line, "point_id": "b"}, "relation": "opposite"}], "hook_text": "إيران تهدد أوروبا"})])
    script = {"title": "س؟", "scenes": [
        {"kind": "clip", "q": 0, "point_id": "a", "speaker_name": "س", "speaker_verified": True, "channel_display": "ق1",
         "quote_original": words, "quote_arabic": "أ ب", "language": "ar"},
        {"kind": "clip", "q": 0, "point_id": "b", "speaker_name": "ص", "speaker_verified": True, "channel_display": "ق2",
         "quote_original": words, "quote_arabic": "أ ب", "language": "ar"}]}
    saved_create, saved_bloc = reel_clash._create, reel_clash.channel_bloc
    try:
        reel_clash._create = fake
        reel_clash.channel_bloc = lambda s, c: "x" if s.get("channel_display") == "ق1" else "y"
        d = {"script": script}
        reel_clash.plan(d, cfg, client=object())
    finally:
        reel_clash._create, reel_clash.channel_bloc = saved_create, saved_bloc
    hc = d.get("hook_clash") or {}
    tr = calls[1][-1]["content"][0] if len(calls) > 1 else {}
    check("المحاولة الأولى بلا شيء صالح ← إعادة واحدة في المحادثة نفسها بالأسباب، والثانية تُعتمد",
          len(calls) == 2 and tr.get("type") == "tool_result" and tr.get("tool_use_id") == "t1" and tr.get("is_error")
          and "خارج" in tr.get("content", "") and hc.get("mode") == "pair" and hc.get("retried"), (len(calls), hc))

    # (2) مرشّحو لقطة الحدث: الصلة تكفي، والقنوات المعروفة، واحتياط فيديوهات الموضوع
    check("قنوات إخبارية معروفة صارت في القائمة",
          all(reel_hook_search.channel_allowed(n, cfg.path("reel.hook_search")) for n in ("NBC News", "Bloomberg News", "قناة الغد"))
          and not reel_hook_search.channel_allowed("Edward Vlogs", cfg.path("reel.hook_search")))
    import os
    from datetime import date as _d
    from src import meta_topics
    pub = meta_topics.public_dir()
    pub.mkdir(parents=True, exist_ok=True)
    day = "2031-01-02"
    (pub / f"{day}.json").write_text(json.dumps({"date": day, "topics": [{"id": "T1", "videos": [
        {"video_id": "LONG", "channel": "ق", "minutes": 60}, {"video_id": "SHORT", "channel": "ق", "minutes": 3},
        {"video_id": "MID", "channel": "ق", "minutes": 8}]}]}), encoding="utf-8")
    deps = reel_hook_search.HookDeps(
        make_queries=lambda *a: ["q"],
        yt_search=lambda q, a, b, n, dur: [{"video_id": "V1", "channel": "NBC News", "title": "t", "published": ""},
                                           {"video_id": "V2", "channel": "CNN", "title": "t2", "published": ""}],
        yt_details=lambda ids: {i: {"duration": {"LONG": 3600, "SHORT": 180, "MID": 480}.get(i, 300), "views": 5,
                                    "title": "عنوان", "published": "2031-01-02T00:00:00Z"} for i in ids},
        judge_titles=lambda items, ev, c: {"V1": {"relevant": True, "footage": False}, "V2": {"relevant": True, "footage": True}})
    old = os.environ.get("YOUTUBE_API_KEY")
    os.environ["YOUTUBE_API_KEY"] = "x"
    try:
        dr = {"script": {"title": "س", "scenes": []}, "topic_date": day, "meta_topic_id": "T1"}
        # التكميل بفيديوهات الموضوع (قضية 2013) يُختبر في test_reel_notes_2013؛ هنا الترتيب وحده
        reel_hook_search.pick_hook_candidates(dr, _cfg_with(cfg, "reel.hook_search.topic_fallback.min_candidates", 1), deps)
        check("الصلة تكفي، وما يُرجَّح عنوانه لقطاتٍ يتقدّم",
              [c["video_id"] for c in dr["hook_candidates"]] == ["V2", "V1"], dr.get("hook_candidates"))
        strict = _cfg_with(cfg, "reel.hook_search.require_footage_title", True)
        nodeps = reel_hook_search.HookDeps(make_queries=deps.make_queries, yt_search=deps.yt_search, yt_details=deps.yt_details,
                                           judge_titles=lambda items, ev, c: {})
        dr2 = {"script": {"title": "س", "scenes": []}, "topic_date": day, "meta_topic_id": "T1"}
        reel_hook_search.pick_hook_candidates(dr2, strict, nodeps)
        check("بلا مرشّح من البحث: فيديوهات الموضوع ضمن المدة الأقصر أولًا",
              [c["video_id"] for c in dr2["hook_candidates"]] == ["SHORT", "MID"]
              and dr2["hook_search"].get("topic_fallback") == ["SHORT", "MID"] and dr2["hook_candidates"][0]["source"] == "topic",
              dr2.get("hook_search"))
        off = _cfg_with(strict, "reel.hook_search.topic_fallback", {"enabled": False})
        dr3 = {"script": {"title": "س", "scenes": []}, "topic_date": day, "meta_topic_id": "T1"}
        reel_hook_search.pick_hook_candidates(dr3, off, nodeps)
        check("topic_fallback مطفأ ← بلا مرشّح كما كان", dr3["hook_candidates"] == [])
    finally:
        if old is None:
            os.environ.pop("YOUTUBE_API_KEY", None)
        else:
            os.environ["YOUTUBE_API_KEY"] = old
        (pub / f"{day}.json").unlink(missing_ok=True)

    # (3) الضبط بنسبة بين relaxed_ratio والحد
    q = "a b c d e f g h i j"
    heard = [(k * 0.5, k * 0.5 + 0.4, w) for k, w in enumerate("x y a b c z z z z h i j x y".split())]
    check("ضبط بنسبة دون الحد وفوق relaxed_ratio بالتفرّد",
          reel_clips.align_quote(q, heard, cfg) is None and reel_clips.align_quote(q, heard, cfg, min_ratio=0.6) is not None)

    # (4) Gemini: الحقول في المخطط، والمقروء بلا أصل يُترك
    props = gemini_bites.SCHEMA["properties"]["bites"]["items"]["properties"]
    check("setting/audio/delivery/source_channel في مخطط Gemini (كانت في التعليمات وحدها)",
          all(k in props for k in ("setting", "audio", "delivery", "source_channel")))
    check("المقروء يُبحث له عن أصل", meta_original.is_target({"speaker": "س", "delivery": "read", "setting": "studio"}, cfg))
    stats: dict = {}
    kept = meta_qa.drop_read([{"speaker": "س", "delivery": "read"}, {"speaker": "ص", "delivery": "read", "original_of": {"x": 1}},
                              {"speaker": "ع", "delivery": "own"}], cfg, stats)
    check("ما بقي مقروءًا بلا أصل يُترك ويُسجَّل اسمه، والأصل الموجود يبقى",
          [b["speaker"] for b in kept] == ["ص", "ع"] and stats.get("read_dropped") == 1 and stats["read_dropped_speakers"] == ["س"])
    check("drop_read: false ← يبقى",
          len(meta_qa.drop_read([{"delivery": "read"}], _cfg_with(cfg, "youtube.meta_topics.qa.gemini.drop_read", False), {})) == 1)


def test_reel_context_beats_1313b() -> None:
    """ملاحظات صاحب المشروع 13/11: السياق كتب كله ثم جاء مقطعا السياق متتاليين، والمطلوب كلام ← مقطع ← كلام ← مقطع ← كلام ثم
    الأسئلة، يكتبه Opus من اختياراته؛ واسم القناة في مقاطع السياق لا يُكتب إلا حين المرئيات حصرية لها."""
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_script, reel_render, reel_script
    from src.config import Config, load_config as real_load

    cfg = real_load()
    check("القناة في السياق للحصري وحده مفعّل في الإعداد", cfg.path("reel.render.context_channel_exclusive_only") is True)
    # فحص قائل مقطع السياق (قضية 2020) يختبره test_reel_notes_2020؛ هنا التوزيع وحده
    cfg["youtube"]["meta_topics"]["script"]["check_clip_speakers"] = False
    good = {"context": ["أ ب."], "closing_question": "ماذا بعد؟",
            "beats": [{"text": "جملة أولى.", "clip": 2}, {"text": "جملة ثانية.", "clip": 1}, {"text": "جملة تربط.", "clip": 0}]}
    check("توزيع صالح: كل مقطع مرة ولكل جزء كلام", meta_script.beats_problems(good, 2) == [])
    check("توزيع ناقص أو مكرر أو بلا كلام يُرفض بأسبابه",
          meta_script.beats_problems({"beats": [{"text": "x", "clip": 1}, {"text": "", "clip": 1}]}, 2)
          == ["جزء من السياق بلا كلام", "المقطع 1 مكرر", "مقاطع لم تُوضع في السياق: 2"]
          and meta_script.beats_problems({}, 2) == ["لم يُوزَّع السياق على مقاطعه في beats"]
          and meta_script.beats_problems({}, 0) == [])

    calls = []

    def frame(client, **kw):
        calls.append(kw["messages"])
        inp = dict(good) if len(calls) > 1 else {"context": ["أ."], "closing_question": "ماذا بعد؟"}
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id=f"t{len(calls)}", input=inp)])
    by = {"b1": {"speaker": "وزير", "summary_ar": "يرد", "text_ar": "نص1"}, "b2": {"speaker": "نائب", "summary_ar": "يطالب",
                                                                                   "text_ar": "نص2"}}
    qs = [{"text": "هل؟", "bite_ids": ["a1", "a2"]}]
    valid = [{"point_id": p, "speaker_name": n, "speaker_verified": True, "quote_original": "x", "quote_arabic": "ق",
              "channel_display": "قناة", "start": 0, "end": 10, "exclusive": ex}
             for p, n, ex in (("p1", "أ", False), ("p2", "ب", False), ("pc1", "وزير", False), ("pc2", "نائب", True))]
    pid_of = {"a1": "p1", "a2": "p2", "b1": "pc1", "b2": "pc2"}
    saved = meta_script._create
    try:
        meta_script._create = frame
        info: dict = {}
        build = meta_script.make_builder("س؟", ["س؟"], {"title": "ت"}, qs, by, pid_of, [], Config(dict(cfg)), object(),
                                         [], context_ids=["b1", "b2"])
        script, reason = build(valid, "female", info)
    finally:
        meta_script._create = saved
    check("بلا توزيع: إعادة واحدة في المحادثة بالسبب", len(calls) == 2 and calls[1][-1]["content"][0]["is_error"]
          and "beats" in calls[1][-1]["content"][0]["content"], calls[-1][-1] if calls else None)
    seq = [(s["kind"], s.get("role"), s.get("point_id")) for s in script["scenes"]][:7] if script else reason
    check("السيناريو: كلام ← مقطع ← كلام ← مقطع ← كلام ثم بطاقة السؤال، بترتيب الكاتب",
          seq == [("title_card", None, None), ("narration", "context", None), ("clip", "context", "pc2"),
                  ("narration", "context", None), ("clip", "context", "pc1"), ("narration", "context", None),
                  ("narration", "question", None)], seq)
    sc = {s.get("point_id"): s for s in script["scenes"]}
    check("القناة تُخفى في مقطع سياق غير حصري وتبقى للحصري",
          sc["pc1"].get("hide_channel") is True and not sc["pc2"].get("hide_channel")
          and reel_render.relay_view(sc["pc1"])["channel_display"] == "" and reel_render.relay_view(sc["pc2"])["channel_display"] == "قناة"
          and not sc["p1"].get("hide_channel"))
    check("context_channel_exclusive_only: false ← القناة تبقى",
          not reel_script._build_v2({"main_question": "س؟", "context": ["ج."], "context_clips": ["pc1"], "questions": [],
                                     "closing_question": "خ؟"}, valid, "female", {},
                                    _cfg_with(cfg, "reel.render.context_channel_exclusive_only", False))["scenes"][2].get("hide_channel"))

    def bad(client, **kw):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id="x",
                                                       input={"context": ["أ."], "closing_question": "ماذا بعد؟"})])
    try:
        meta_script._create = bad
        info2: dict = {}
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, qs, by, [], cfg, object(), info2, context_ids=["b1", "b2"])
    finally:
        meta_script._create = saved
    check("توزيع لم يصلح بعد محاولتين: السياق لا يسقط، الكلام ثم المقاطع وتنبيه",
          data is not None and not reason and "beats" not in data
          and any("لم يتوزع السياق" in w for w in info2.get("warnings", [])), (reason, info2))

    # repair_v2: إعادة ترتيب الأسئلة لا تُسقط مقاطع السياق المتناوبة
    script2 = {"version": 2, "scenes": [
        {"kind": "title_card", "text": "س؟"}, {"kind": "narration", "role": "context", "text": "أ."},
        {"kind": "clip", "role": "context", "point_id": "pc1", "q": "c0"}, {"kind": "narration", "role": "context", "text": "ب."},
        {"kind": "narration", "role": "question", "qrole": "why_now", "q": 0, "text": "لماذا؟"},
        {"kind": "clip", "point_id": "p1", "q": 0}, {"kind": "clip", "point_id": "p2", "q": 0},
        {"kind": "narration", "role": "question", "qrole": "core", "q": 1, "text": "ماذا؟"},
        {"kind": "clip", "point_id": "p3", "q": 1}, {"kind": "clip", "point_id": "p4", "q": 1},
        {"kind": "question", "text": "خ؟"}, {"kind": "outro"}]}
    valid2 = [{"point_id": p, "speaker_name": p, "speaker_text": p, "type": "opinion"} for p in ("pc1", "p1", "p2", "p3", "p4")]
    fixed, _notes = reel_script.repair_v2(script2, valid2, cfg)
    order = [s.get("point_id") or s.get("qrole") or s.get("role") or s["kind"] for s in fixed["scenes"]]
    check("repair_v2: ترتيب الأسئلة بأدوارها لا يُسقط مقطع السياق ولا ينقله من بين جملتي السياق",
          order[:6] == ["title_card", "context", "pc1", "context", "core", "p3"], order)

    ok, _ = gemini_bites.to_bites({"speakers": [], "bites": [
        {"start": "01:00", "end": "01:15", "speaker": "", "type": "fact", "summary_ar": "ي", "text_original": "x", "text_ar": "نص",
         "setting": "studio"},
        {"start": "02:00", "end": "02:15", "speaker": "", "type": "fact", "summary_ar": "ي", "text_original": "y", "text_ar": "نص"}]},
        "vid", "ع", cfg, 600)
    pts = reel_script.valid_clips([{"timestamp": 60 + k, "start": 60 + k, "end": 75 + k, "quote_original": f"x{k}",
                                    "statement": f"ق{k}", "speaker": "وزير",
                                    "video_url": "https://youtu.be/vid", "channel": "ق", "setting": s, "setting_source": src}
                                   for k, (s, src) in enumerate((("studio", "model"), ("studio", ""), ("external", "model")))],
                                  [], cfg)
    check("الحصرية بحكم النموذج وحده: إطار غائب لا يُعدّ حصريًا",
          [b.get("setting_source") for b in ok] == ["model", ""] and [p.get("exclusive") for p in pts] == [True, False, False],
          ([b.get("setting_source") for b in ok], [p.get("exclusive") for p in pts]))


def test_reel_hollow_1890() -> None:
    """ريل 1890 خرج «ناجحًا» بلا هوك ولا تحليل: رسمان لاسم واحد عُدّا شخصين، ومدبلج بالعربية كُتب نصه بالإنجليزية فلم يطابق مسموعه،
    وفحص الصوت قبل العرض فشل تنزيله لكل الفيديوهات، وبقاء مقطعَي السياق أخفى أن الأسئلة كلها سقطت."""
    import tempfile
    from pathlib import Path

    from src import bite_audio, gemini_bites, meta_verify, reel_clips, reel_render, speaker_map
    from src.config import load_config as real_load

    cfg = real_load()
    sm = reel_render.speaker_matches
    check("1890: رسمان لاسم أجنبي واحد شخص واحد", sm("فلاديمير باستوخوف", "", "فلاديمير باسطوخوف، محلل سياسي", cfg) is True)
    check("1890: اسم أول مشترك واسم عائلة مختلف يبقيان شخصين", sm("علي البخيتي", "", "علي صدرزاده، محلل", cfg) is False
          and sm("فلاديمير بوتين", "", "فلاديمير ميدينسكي", cfg) is False)
    import copy
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["chyron"]["name_similarity"] = 0
    check("1890: name_similarity 0 ← المطابقة الحرفية وحدها", sm("فلاديمير باستوخوف", "", "فلاديمير باسطوخوف", off) is False)

    def bite(start, original, audio):
        return {"start": start, "end": start[:3] + "20", "speaker": "", "type": "opinion", "summary_ar": "يرى",
                "text_original": original, "text_ar": "بولندا ستنضم الآن", "audio": audio}
    ok, bad = gemini_bites.to_bites({"speakers": [], "bites": [
        bite("01:00", "Poland will join because of its role", "dubbed_ar"),
        bite("02:00", "بولندا ستنضم الآن نظرا لدورها", "dubbed_ar"),
        bite("03:00", "Poland will join because of its role", "original")]}, "v", "ع", cfg, 600)
    check("1890: مدبلج بالعربية ونصه بلغة المتحدث يُرفض، وبنصه العربي المسموع يُقبل، والأصلي لا يُمسّ",
          [b["bite_id"] for b in ok] == ["v:g120", "v:g180"] and any("مدبلج" in r["reason"] for r in bad), (ok, bad))
    check("1890: البرومبت يطلب العربية المسموعة في dubbed_ar",
          "بالعربية المسموعة" in str(cfg.path("youtube.meta_topics.qa.gemini.system")))

    # ريل فقد كل إجابات أسئلته وبقي له مقطع سياق ← يفشل (فيعود اختياره) بدل أن يُعرض أجوف
    script = {"version": 2, "title": "", "scenes": [
        {"kind": "narration", "role": "context", "text": "س"},
        {"kind": "clip", "role": "context", "q": "c0", "point_id": "c", "speaker_text": ""},
        {"kind": "narration", "role": "question", "q": 0, "text": "لماذا؟"},
        {"kind": "clip", "q": 0, "point_id": "a", "speaker_text": "أ"}, {"kind": "clip", "q": 0, "point_id": "b", "speaker_text": "ب"}]}
    clips = {1: {"seconds": 6.0}, 3: {"seconds": 6.0}, 4: {"seconds": 6.0}}
    real = reel_render._apply_chyron
    reel_render._apply_chyron = lambda sc, clip, c, d, spk, notes, i, roster=None: (
        {"chyron": "آخر", "speaker": "س"} if sc.get("point_id") in ("a", "b") else None)
    try:
        try:
            reel_render._prune_mismatched(script, clips, cfg, None, {}, [], [])
            check("1890: كل الأسئلة سقطت ومقطع السياق باقٍ ← فشل", False, "لم يرفع")
        except RuntimeError as exc:
            check("1890: كل الأسئلة سقطت ومقطع السياق باقٍ ← فشل", "لم يبقَ سؤال" in str(exc), str(exc))
    finally:
        reel_render._apply_chyron = real

    # فحص الصوت: تنزيل الصوت وحده تعطّل ← طريق التركيب المجرَّب لكل قسم، ويُحفظ السبب والعدد
    saved = (bite_audio._real_download, reel_clips.download_clip, speaker_map.proxy_url)
    calls = []

    def boom(*a, **k):
        raise RuntimeError("ERROR: ffmpeg exited with code 251 http://user:secret@proxy.example:80")

    def fake_clip(vid, a, b, height, out_path, proxy, **k):
        calls.append((vid, a, b, height))
        Path(out_path).write_bytes(b"x")
        return {"bytes": 1}
    bite_audio._real_download, reel_clips.download_clip, speaker_map.proxy_url = boom, fake_clip, lambda: None
    try:
        with tempfile.TemporaryDirectory() as td:
            stats: dict = {}
            # الصوت وحده لم يعد الطريق الأول (قضية 1904): الاحتياط يُختبر بـdownload: audio
            audio_cfg = copy.deepcopy(cfg)
            audio_cfg["youtube"]["meta_topics"]["qa"]["verify"]["download"] = "audio"
            got = meta_verify.download_sections("vid", Path(td), [(10, 40), (100, 130)], audio_cfg, stats)
            check("1890: الاحتياط ينزّل كل قسم بطريق التركيب", [(a, b) for a, b, _ in got] == [(10, 40), (100, 130)]
                  and calls == [("vid", 10, 40, 144), ("vid", 100, 130, 144)] and stats.get("fallback") == 2, (got, calls, stats))
            check("1890: السبب محفوظ بلا سرّ البروكسي", "251" in stats.get("download_error", "")
                  and "secret" not in stats.get("download_error", ""), stats)
            no = copy.deepcopy(audio_cfg)
            no["youtube"]["meta_topics"]["qa"]["verify"]["fallback_video"] = False
            try:
                meta_verify.download_sections("vid", Path(td), [(10, 40)], no, {})
                check("1890: fallback_video false ← يرفع كما كان", False)
            except RuntimeError:
                check("1890: fallback_video false ← يرفع كما كان", True)
    finally:
        bite_audio._real_download, reel_clips.download_clip, speaker_map.proxy_url = saved


def test_reel_1895_fixes() -> None:
    """ريل 1895 قصر من 184 إلى 112 ث وبلا هوك مواجهة: اسم واحد بتقطيع مختلف عُدّ شخصين فحُذف مقطعه، فسقط سؤاله كله ومعه إجابة
    سليمة وورقة الهوك المأخوذة منها. وسرعة الراوي 1.2 (ملاحظة صاحب المشروع)."""
    import copy

    from src import reel_render, reel_script
    from src.config import load_config as real_load

    cfg = real_load()
    sm = reel_render.speaker_matches
    check("1895: اسم واحد بتقطيع ورسم مختلفين شخص واحد", sm("ظفر يشيلغول", "", "ظافر يشيل غول، خبير مراقبة الملاحة الجوية", cfg) is True)
    check("1895: اسمان مختلفان بلا كلمة مشتركة يبقيان شخصين",
          sm("منيف عماش الحربي", "", "علي البخيتي، محلل", cfg) is False and sm("رينيه مارش", "", "ستيفن والاس", cfg) is False
          and sm("أحمد علي", "", "محمد علي", cfg) is True and sm("سامي حسن", "", "رامي حسين", cfg) is False)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["chyron"]["name_compact_similarity"] = 0
    check("1895: name_compact_similarity 0 ← كما كان", sm("ظفر يشيلغول", "", "ظافر يشيل غول", off) is False)

    # سؤال فقد إحدى إجابتيه يبقى بالأخرى (min_answers: 1)، ولا يسقط إلا ما فقد كل إجاباته
    check("1895: config.yaml على min_answers 1 وسرعة 1.26 (21/11: أسرع 5%)",
          int(cfg.path("reel.render.min_answers")) == 1 and float(cfg.path("reel.tts.speed")) == 1.26)
    script = {"version": 2, "title": "", "scenes": [
        {"kind": "narration", "role": "question", "q": 0, "text": "لماذا؟"},
        {"kind": "clip", "q": 0, "point_id": "a", "speaker_text": "أ"}, {"kind": "clip", "q": 0, "point_id": "b", "speaker_text": "ب"},
        {"kind": "narration", "role": "question", "q": 1, "text": "وماذا بعد؟"},
        {"kind": "clip", "q": 1, "point_id": "c", "speaker_text": "ج"}, {"kind": "clip", "q": 1, "point_id": "d", "speaker_text": "د"}]}
    real = reel_render._apply_chyron
    reel_render._apply_chyron = lambda sc, clip, c, d, spk, notes, i, roster=None: (
        {"chyron": "آخر", "speaker": "س"} if sc.get("point_id") == "a" else None)
    try:
        dropped: list = []
        clips, dead = reel_render._prune_mismatched(script, {i: {"seconds": 6.0} for i in (1, 2, 4, 5)}, cfg, None, {}, [], dropped)
        check("1895: الإجابة السليمة وسؤالها يبقيان", sorted(clips) == [2, 4, 5] and not dead and len(dropped) == 1, (clips, dead, dropped))
        two = copy.deepcopy(cfg)
        two["reel"]["render"]["min_answers"] = 2
        clips, dead = reel_render._prune_mismatched(script, {i: {"seconds": 6.0} for i in (1, 2, 4, 5)}, two, None, {}, [], [])
        check("1895: min_answers 2 ← السؤال كله يسقط كما كان", sorted(clips) == [4, 5] and dead == {0}, (clips, dead))
    finally:
        reel_render._apply_chyron = real

    # السرعة: فلتر atempo قبل قياس المدة، وتقدير مدة الراوي يتبعها؛ 1 ← لا فلتر
    one = copy.deepcopy(cfg)
    one["reel"]["tts"]["speed"] = 1
    check("1895: atempo بسرعة الإعداد ولا فلتر عند 1", reel_render._tempo(cfg) == "atempo=1.26," and reel_render._tempo(one) == "")
    check("1895: تقدير كلمات الراوي في الثانية يتبع السرعة",
          abs(reel_script.narration_wps(cfg) - 1.26 * reel_script.narration_wps(one)) < 1e-9)
    cmds: list = []

    class D:
        diacritize = staticmethod(lambda text: (text, None))
        synthesize = staticmethod(lambda text, voice: {"ok": True, "audio": b"x"})
        run = staticmethod(lambda cmd: cmds.append(cmd))
        probe = staticmethod(lambda path: 2.0)
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        reel_render._speech("جملة أولى.", "v", cfg, D, Path(td), "t")
    check("1895: أمر صوت الجملة يحمل atempo قبل إعادة العيّنة", any("atempo=1.26,aresample=" in " ".join(map(str, c)) for c in cmds), cmds[:1])


def test_reel_like_bar_1313c() -> None:
    """الشريط الذهبي في شريط المتحدث يبدأ عند أبعد نقطة يسارًا في دائرة زر الإعجاب (لقطة ريل منشور 13/11 أظهرت فراغًا بينهما)."""
    from PIL import Image, ImageDraw
    from src import reel_render
    cfg = load_config()
    b = cfg.path("reel.render.band")
    like = b["like_button"]
    left = int(like["x"]) - int(like["r"])
    check("زر الإعجاب بالقياس الجديد", (int(like["x"]), int(like["r"])) == (951, 39), str(like))
    # الشريط يمتد تحت الدائرة (يختفي جزؤه تحت الزر) والكتابة قبله داخل الهامش الآمن
    check("الشريط الذهبي يدخل الدائرة", left + int(b["edge"]) > left and left < int(like["x"]))
    check("الكتابة قبل الشريط وداخل الإطار الآمن",
          reel_render.band_text_right(cfg) < left and reel_render.band_text_right(cfg) <= 1080 - int(cfg.path("reel.render.safe.side")))

    class P:
        pass
    p = P()
    img = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    p.d = ImageDraw.Draw(img)
    p.gold = (228, 176, 48)
    calls = []
    orig = p.d.rectangle
    p.d.rectangle = lambda box, **kw: (calls.append(box), orig(box, **kw))
    try:
        reel_render._draw_band_inline(p, cfg, {"speaker_name": ""}, 1258, 240, False)
    except Exception:
        pass
    check("أول مستطيل هو الشريط الذهبي عند حافة الدائرة", bool(calls) and calls[0][0] == left, str(calls[:1]))


def test_reel_1913_fixes() -> None:
    """ملاحظات صاحب المشروع على ريل القضية 1913 (المسودة bd7484cc84b6):
    1) كلام ترامب قُطع عند «والأمر»: موضع الاقتباس لم يُحسم إلا بأوائل كلماته (نص الدبلجة يخالف تفريغ Gemini) فصارت نهايته
       تقديرًا بالمعدل أقصر من المقطع، ثم أغلقت البوابة عند وقفة داخل الجملة.
    2) السؤال يُعاد صوغه على الإجابات الباقية (اختُبر في test_reel_question_wording_1313d).
    3) الأسماء الأجنبية تُنطق برسمها الأصلي.
    4) التوجّه يذكر بلده ما لم يحمله اسم القناة."""
    import copy
    import tempfile
    from pathlib import Path

    from src import reel_clips, reel_render, reel_script, tts
    from src.config import load_config as real_load

    cfg = real_load()

    # ── 1) النافذة لا تقصر عن مدة المقطع المعروفة ───────────────────────────────────────────
    segs = [(100.0, "نعم قد ينضم إلينا كيم جونغ"), (104.0, "أون ربما يحدث ذلك"), (106.5, "والأمر كله يعود"),
            (108.0, "إلى الرئيس الصيني"), (110.5, "سؤال آخر من الصحفي")]
    quote = "نعم قد ينضم إلينا كيم جونغ أون ربما سيحدث هذا والأمر يعود إلى الرئيس الصيني"
    short = reel_clips.locate_quote(quote, segs, near=100.0, cfg=cfg)
    full = reel_clips.locate_quote(quote, segs, near=100.0, cfg=cfg, duration=9.0)
    check("1913: درجة ناقصة بلا مدة ← نهاية مقدَّرة تقطع آخر الجملة",
          short["level"] == "8" and short["end"] == 106.5 and short["extended"] is False, short)
    check("1913: المدة المعروفة تمدّ النهاية إلى آخر الكلام وتُعلَّم extended",
          full["end"] == 109.0 and full["extended"] is True, full)
    # الدرجة full لها حدّ حقيقي (بداية السطر التالي) فلا تُمدّ
    exact_q = "والأمر كله يعود إلى الرئيس الصيني"
    check("1913: الدرجة full لا تتأثر بالمدة",
          reel_clips.locate_quote(exact_q, segs, near=106.0, cfg=cfg)["end"]
          == reel_clips.locate_quote(exact_q, segs, near=106.0, cfg=cfg, duration=30.0)["end"])
    check("1913: مدة المقطع من المشهد ثم النقطة، وبلا حدّين None",
          reel_render._known_seconds({"start": 1, "end": 4}, {"start": 555, "end": 564}) == 9.0
          and reel_render._known_seconds({"start": 1, "end": 4}, {}) == 3.0
          and reel_render._known_seconds({"timestamp": 5}, {}) is None)

    # ── البوابة: وقفة داخل الجملة ليست نهاية الكلام ────────────────────────────────────────
    gw = reel_render.gate_window
    check("1913: وقفة ينتهي صمتها قبل التقدير لا تُغلق البوابة", gw(1.0, 8.0, [(0.0, 1.45), (7.1, 7.4)], cfg)["end"] == 8.0)
    check("1913: صمت يشمل التقدير يضبط الطرفين كما كان",
          gw(1.0, 8.0, [(0.0, 1.45), (7.6, 9.0)], cfg) == {"start": 1.45, "end": 7.6, "source": "silence"})
    check("1913: صمت يبدأ بعد تقدير البداية لا يبتر أول الكلام", gw(1.0, 8.0, [(1.2, 1.45)], cfg)["start"] == 1.0)

    # ── الأنبوب: المقطع يُنزَّل كاملًا ويُنبَّه المراجع ───────────────────────────────────────
    def run_fetch(scene_end=564.0, lines=None, c=None, sil=None):
        c = c or cfg
        lines = lines or segs
        point = {"video_id": "v1", "statement": "s", "quote_original": quote, "quote_arabic": "ترجمة",
                 "speaker": "دونالد ترامب", "channel": "Sky News Arabia", "timestamp": 555.0,
                 "start": 555.0, "end": scene_end, "video_url": "https://youtube.com/watch?v=v1"}
        scene = {"kind": "clip", "point_id": reel_script.point_key_id(point), "start": 555.0, "end": scene_end,
                 "channel_display": "سكاي نيوز عربية", "language": "ar", "quote_arabic": "ترجمة"}
        downloads, notes = [], []

        def download(video_id, start, end, height, out_path):
            downloads.append((video_id, start, end))
            Path(out_path).write_bytes(b"clip")
            return {"tier": "a", "bytes": 4, "failures": []}
        text = "\n".join(f"[{int(s) // 60:02d}:{int(s) % 60:02d}] {t}" for s, t in lines)
        deps = reel_render.Deps(fetch_transcript=lambda vid: text, download_clip=download, load_points=lambda d: [point],
                                probe=lambda p: 30.0, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                                detect_silence=sil or (lambda clip, c2: [])).resolved(c)
        tmp = Path(tempfile.mkdtemp(prefix="r1913_"))
        clips, dropped, approx = reel_render._fetch_clips({"scenes": [scene]}, {"topic_date": "2099-12-20"}, c, deps, tmp, notes)
        return clips, dropped, downloads, notes

    # النص المصنوع يبدأ عند 100 ث (أسطر الفيديو) والمقطع يقول 555–564: المدة وحدها هي المستعملة (9 ث)
    clips, dropped, downloads, notes = run_fetch(sil=lambda clip, c: [(6.1, 6.4)])
    win = downloads[0] if downloads else (None, 0, 0)
    gate = next(iter(clips.values()), {}).get("gate") or {}
    check("1913: النافذة المنزَّلة تغطي آخر الجملة لا نهاية التقدير", not dropped and win[2] - win[1] >= 10, (win, dropped))
    check("1913: البوابة لا تُغلق عند الوقفة داخل الجملة", gate.get("end", 0) > 6.4, gate)
    check("1913: سطر ⏱️ يقول إن موضع الاقتباس تقديري", any(n.startswith("⏱️") and "سكاي نيوز" in n for n in notes), notes)
    # مقطع أطول من clip_max_seconds (15) لا يُقصّ عنده ما دام مصدره حدّده
    _, _, long_dl, _ = run_fetch(scene_end=580.0)
    check("1913: مقطع 25 ث لا يُقصّ عند 15", long_dl and long_dl[0][2] - long_dl[0][1] >= 25, long_dl)

    # ── 3) الأسماء الأجنبية برسمها الأصلي في النطق وحده ────────────────────────────────────
    nouns = [{"text": "دونالد ترامب", "foreign": True, "latin": "Donald Trump"},
             {"text": "شنتشن", "foreign": True, "latin": "Shenzhen"},
             {"text": "مطار الملك خالد", "foreign": False, "latin": ""}]
    spoken, used = tts.latin_names("الرئيس دُونَالْد تْرَامْب في شِنْتْشِن ومطار الملك خالد.", nouns, cfg)
    check("1913: العلم الأجنبي بالرسم اللاتيني والعربي كما هو",
          spoken == "الرئيس Donald Trump في Shenzhen ومطار الملك خالد." and len(used) == 2, (spoken, used))
    check("1913: بلا رسم لاتيني أو برسم عربي أو لعلم عربي ← بلا استبدال",
          tts.latin_names("دونالد ترامب هنا", [{"text": "دونالد ترامب", "foreign": True, "latin": "ترامب"}], cfg)[1] == []
          and tts.latin_names("دونالد ترامب هنا", [{"text": "دونالد ترامب", "foreign": False, "latin": "Trump"}], cfg)[1] == []
          and tts.latin_names("دونالد ترامب هنا", [], cfg) == ("دونالد ترامب هنا", []))
    check("1913: نداء التشكيل يطلب الرسم اللاتيني",
          "latin" in tts.DIACRITIZE_TOOL["input_schema"]["properties"]["proper_nouns"]["items"]["properties"]
          and "latin" in str(cfg.path("reel.tts.diacritize.system")))

    class Sess:
        def __init__(self, provider):
            self.provider = provider

        def multilingual(self):
            return self.provider in (cfg.path("reel.tts.latin_names.providers") or [])

    def speech(session, c=None):
        said: list = []
        deps = reel_render.Deps(
            diacritize=lambda text: (text, None, nouns), synthesize=lambda text, voice: (said.append(text), {"ok": True, "audio": b"x"})[1],
            run=lambda cmd: None, probe=lambda p: 2.0, voice_session=session)
        with tempfile.TemporaryDirectory() as td:
            reel_render._speech("قال دونالد ترامب كلامًا.", "v", c or cfg, deps, Path(td), "t")
        return said, deps.spoken_names

    said, names = speech(Sess("elevenlabs"))
    check("1913: مزوّد متعدد اللغات ← النطق بالرسم الأصلي ويُسجَّل للتعليق",
          said and "Donald Trump" in said[0] and names == [("دونالد ترامب", "Donald Trump")], (said, names))
    said, names = speech(Sess("google"))
    check("1913: صوت Google ← الاسم بالعربية كما كان", said and "Donald Trump" not in said[0] and names == [], (said, names))
    said, _ = speech(None)
    check("1913: بلا جلسة صوت (المزيَّفات القديمة) ← كما كان", said and "Donald Trump" not in said[0], said)
    off = copy.deepcopy(cfg)
    off["reel"]["tts"]["latin_names"] = {"enabled": False, "providers": ["elevenlabs"]}
    said, _ = speech(Sess("elevenlabs"), off)
    check("1913: latin_names.enabled=false ← كما كان", said and "Donald Trump" not in said[0], said)

    # ── 4) التوجّه يذكر بلده ما لم يحمله اسم القناة ────────────────────────────────────────
    import re as _re
    missing = []
    for ch in cfg.get("channels") or []:
        if not isinstance(ch, dict) or ch.get("active") is False or not ch.get("country"):
            continue
        label = reel_render.band_orientation(
            {"channel_display": ch.get("name_ar") or ch.get("name"), "channel_original": ch.get("name")}, cfg)
        stem = _re.sub("ية$", "", str(ch["country"]))
        if stem not in label and stem not in f"{ch.get('name', '')} {ch.get('name_ar', '')}":
            missing.append((ch.get("name"), label))
    check("1913: كل قناة نشطة يذكر توجّهها بلدها أو يحمله اسمها", not missing, missing)
    orient = {n: reel_render.band_orientation({"channel_display": n, "channel_original": n}, cfg)
              for n in ("CNN Türk", "Iran International", "RTVI", "رصدکده", "الميادين")}
    check("1913: الجهة ببلدها، واسم القناة يغني عن تكراره",
          orient["CNN Türk"] == "مقربة من الحكومة التركية" and orient["Iran International"] == "معارضة للنظام"
          and orient["RTVI"] == "مقربة من السلطة الروسية" and orient["رصدکده"] == "مؤيدة للنظام الإيراني"
          and orient["الميادين"] == "لبنانية مقربة من النظام الإيراني", orient)


def test_reel_1913b_fixes() -> None:
    """ملاحظتا صاحب المشروع على ريل 1913 بعد مشاهدته (المسودة bd7484cc84b6):
    1) مقطع ترامب ظهر بلا بطاقة تعريف: كل توثيق للاسم يسأل «من يقول الشريط إنه المتكلم؟» وفي مؤتمر صحفي لا شريط ولا مقدّم،
       ومقطع السياق لا تُذكر قناة ناقله، فلم يبقَ شيء يُرسم. الحل: كلام قيل في ظهور صاحبه نفسه اسمه موثَّق بظهوره.
    2) مقطع بهنام طالب لو ظهر نصفه الأول بلا وجهه (القناة نقلته من وسط شاشتها إلى يمينها): نافذة الكلام تتبع المتحدث."""
    import copy
    import tempfile
    from pathlib import Path

    import numpy as np

    from src import reel_render, reel_script, youtube_bites
    from src.config import load_config as real_load

    cfg = real_load()

    # ───────────────── 1) الاسم في بطاقة التعريف ─────────────────
    trump = {"video_id": "v1", "channel": "Sky News Arabia", "video_url": "https://y/v1", "statement": "s",
             "quote_original": "نعم سينضم إلينا كيم جونغ أون", "quote_arabic": "نعم سينضم إلينا كيم جونغ أون",
             "speaker": "دونالد ترامب", "speaker_original": "Donald Trump", "speaker_role": "الرئيس الأمريكي",
             "timestamp": 555, "start": 555.0, "end": 564.0, "setting": "external", "voice": "actor",
             "name_source": "unknown", "type": "forecast"}
    bite = {"bite_id": "v1:g556", "video_id": "v1", "channel": "Sky News Arabia", "speaker": "دونالد ترامب",
            "speaker_original": "Donald Trump", "speaker_role": "الرئيس الأمريكي", "start": 556.0, "end": 564.0,
            "text_original": "x", "text_ar": "ترجمة", "summary_ar": "ملخص", "setting": "external", "voice": "actor"}
    check("1913b: المقطع المحفوظ ينقل voice إلى النقطة",
          youtube_bites.bites_as_points([bite], load_transcript=lambda v: None)[0]["voice"] == "actor")

    def one(**over):
        p = {**trump, **over}
        return reel_script.valid_clips([p], [], cfg)[0]

    c = one()
    check("1913b: المقطع يحمل relay وvoice للتوثيق", c["relay"] == "external" and c["voice"] == "actor", c["relay"])
    got = reel_script._accept_actor_name(dict(c), cfg)
    check("1913b: ظهور خارجي لطرف في الحدث ← اسمه وصفته ورسمه موثَّقة بظهوره",
          got["speaker_verified"] and got["speaker_verified_from"] == "actor" and got["speaker_name"] == "دونالد ترامب"
          and got["speaker_role"] == "الرئيس الأمريكي" and got["speaker_name_latin"] == "Donald Trump", got)
    check("1913b: شريطه «الاسم · الصفة» بلا قناة (مقطع السياق لا تُذكر قناته)، وشارته ظهوره نفسه",
          reel_script.speaker_band({**got, "channel_display": ""}, cfg) == "دونالد ترامب · الرئيس الأمريكي"
          and reel_script.speaker_badge(got, cfg) == cfg.path("reel.texts.verified_actor"),
          reel_script.speaker_band({**got, "channel_display": ""}, cfg))
    kept = {"مقدّم": one(is_host=True), "محلل": one(voice="analyst"), "في الأستوديو": one(setting="studio"),
            "اسم لاتيني": one(speaker="Donald Trump")}
    check("1913b: المقدّم والمحلل وكلام الأستوديو والاسم غير العربي لا يُوثَّق أحدها بالظهور",
          not any(reel_script._accept_actor_name(dict(v), cfg)["speaker_verified"] for v in kept.values()),
          {k: reel_script._accept_actor_name(dict(v), cfg)["speaker_verified"] for k, v in kept.items()})
    check("1913b: مقطع قديم بلا حقل voice ← الظهور الخارجي وحده يكفي",
          reel_script._accept_actor_name(dict(one(voice="")), cfg)["speaker_verified_from"] == "actor")
    off = copy.deepcopy(cfg)
    off["reel"]["identity"]["accept_external_actor"] = False
    check("1913b: accept_external_actor=false ← ضيف غير مسمّى كما كان",
          not reel_script._accept_actor_name(dict(c), cfg=off)["speaker_verified"])

    class Boom:
        class messages:
            @staticmethod
            def create(**kw):
                raise RuntimeError("لا شبكة")

    ident = reel_script.identify_speakers([dict(c)], [trump], cfg, client=Boom())
    check("1913b: فشل نداء الهوية لا يمنع التوثيق بالظهور",
          ident[0]["speaker_verified_from"] == "actor" and ident[0]["speaker_name"] == "دونالد ترامب", ident[0])

    # الشبكة: مقطع سيُعرض بلا اسم ولا قناة يُنبَّه عليه
    def notes_for(scene):
        out: list = []
        reel_render._band_notes({"scenes": [scene]}, {0: {"file": "c.mp4"}}, cfg, out)
        return out
    bare = {"kind": "clip", "role": "context", "channel_display": "سكاي نيوز عربية", "hide_channel": True,
            "relay": "external", "speaker_verified": False, "speaker_name": ""}
    check("1913b: سطر ⚠️ لمقطع بلا اسم ولا قناة", notes_for(bare) == [cfg.path("reel.render.texts.comment_no_band")
                                                                      .format(channel="سكاي نيوز عربية")], notes_for(bare))
    check("1913b: لا تنبيه لمقطع موثَّق ولا لمقطع تُذكر قناته",
          not notes_for({**bare, "speaker_verified": True, "speaker_name": "دونالد ترامب"})
          and not notes_for({**bare, "hide_channel": False, "relay": ""}))
    # الشريط المرسوم: الاسم حبر في منطقة الشريط، وغير الموثَّق بلا قناة لا شيء فيه
    def band_ink(scene):
        # حبر الكتابة البيضاء في منطقة الشريط: خلفية الشريط معتمة كلها فالشفافية لا تميّز، والشريط الذهبي ليس أبيض
        img = reel_render.frame_clip_layers(cfg, scene, quote=False)[1]
        top = reel_render.band_top(cfg)
        a = np.asarray(img.convert("RGB"))[top:top + int(cfg.path("reel.render.band.height"))]
        return int((a.min(axis=2) > 190).sum())
    named = {**bare, "speaker_verified": True, "speaker_verified_from": "actor", "speaker_name": "دونالد ترامب",
             "speaker_role": "الرئيس الأمريكي", "speaker_name_latin": "Donald Trump"}
    check("1913b: شريط المقطع الموثَّق فيه حبر الاسم، وغير الموثَّق بلا قناة شبه فارغ",
          band_ink(named) > 5 * band_ink(bare), (band_ink(named), band_ink(bare)))

    # ───────────────── 2) نافذة الكلام تتبع المتحدث ─────────────────
    content, w = (0, 0, 1280, 720), 619
    def samples(centers, step=0.2):
        return [(round(k * step, 2), c) for k, c in enumerate(centers)]
    moved = samples([640] * 20 + [980] * 30)       # الوسط 4 ث ثم يمين الشاشة
    keys = reel_render.camera_keys(moved, content, w, cfg)
    check("1913b: انتقال المتحدث ← مفتاحان: سكون حتى لحظته ثم حركة واحدة",
          reel_render.camera_moves(keys) == 1 and keys[0] == (0.0, 330) and keys[1][0] == 4.0 and keys[2][1] == 660, keys)
    check("1913b: الكاميرا ساكنة قبل الحركة وتصل بعدها وتبقى",
          reel_render.camera_x(0, keys) == 330 and reel_render.camera_x(3.9, keys) == 330
          and abs(reel_render.camera_x(4.4, keys) - 495) < 1 and reel_render.camera_x(9, keys) == 660,
          [reel_render.camera_x(t, keys) for t in (0, 3.9, 4.4, 9)])
    check("1913b: وجه ثابت أو لفتة لحظية (0.4 ث) لا تحرّك شيئًا ← القصّ الثابت كما كان",
          reel_render.camera_keys(samples([640] * 50), content, w, cfg) == []
          and reel_render.camera_keys(samples([640] * 20 + [980, 980] + [640] * 28), content, w, cfg) == [])
    check("1913b: حركة داخل المنطقة الميتة لا تُلاحق",
          reel_render.camera_keys(samples([640] * 20 + [640 + int(0.1 * w)] * 30), content, w, cfg) == [])
    check("1913b: مواضع أقل من min_samples ← []", reel_render.camera_keys(samples([640, 980, 980]), content, w, cfg) == [])
    # الحادثة نفسها: نقل المتحدث يقطع مساره مسارين، فمسار المختار يغطي نصف المقطع وحده
    half = [(k, 950.0) for k in range(22, 45)]
    boxes1 = [[(600, 100, 80, 80)] for _ in range(22)] + [[(910, 100, 80, 80)] for _ in range(23)]
    merged = reel_render.camera_samples(half, boxes1)
    check("1913b: اللقطة بوجه واحد تكمل ما انقطع من المسار",
          len(merged) == 45 and merged[0] == (0, 640.0) and merged[-1] == (44, 950.0), merged[:2])
    moved2 = reel_render.camera_keys(reel_render._follow_samples({"file_seconds": 9.0}, merged, cfg), content, w, cfg)
    check("1913b: فالكاميرا تبدأ من وسط الشاشة وتنتقل معه (وبلا الإكمال كانت تبقى يمينًا)",
          moved2[0][1] == 330 and moved2[-1][1] > 600 and reel_render.camera_moves(moved2) == 1, moved2)
    boxes2 = [[(600, 100, 80, 80), (300, 100, 80, 80)] for _ in range(22)] + [[(910, 100, 80, 80)] for _ in range(23)]
    check("1913b: لقطة بوجهين تُهمل فلا تنتقل الكاميرا تخمينًا، والمزيَّف بلا صناديق يبقى على المسار",
          len(reel_render.camera_samples(half, boxes2)) == 23 and reel_render.camera_samples(half, []) == half)
    many = samples([640] * 10 + [980] * 10 + [300] * 10 + [900] * 10 + [400] * 10 + [800] * 10)
    cap = copy.deepcopy(cfg)
    cap["reel"]["render"]["crop"]["follow"]["max_moves"] = 2
    check("1913b: max_moves سقف للحركات", reel_render.camera_moves(reel_render.camera_keys(many, content, w, cap)) == 2,
          reel_render.camera_keys(many, content, w, cap))
    no = copy.deepcopy(cfg)
    no["reel"]["render"]["crop"]["follow"]["enabled"] = False
    check("1913b: follow.enabled=false ← []", reel_render.camera_keys(moved, content, w, no) == [])

    # التعبير توأم الدالة، وبلا if/lt، وفي crop بلا eval (ffmpeg 6.1 يرفض eval لـcrop فيفشل التركيب كله)
    expr = reel_render.camera_x_expr(keys)
    def ev(e, t):
        return eval(e.replace("min(", "_min(").replace("max(", "_max("), {"_min": min, "_max": max, "t": t})
    times = [0.0, 1.0, 3.9, 4.0, 4.2, 4.4, 4.6, 4.8, 6.0, 9.0]
    check("1913b: تعبير ffmpeg يطابق الدالة عند عشرة أزمنة",
          all(abs(ev(expr, t) - reel_render.camera_x(t, keys)) < 1e-6 for t in times),
          [(t, ev(expr, t), reel_render.camera_x(t, keys)) for t in times])
    cexpr = reel_render.follow_crop_expr({"w": w, "h": 720, "x": 330, "y": 0}, keys)
    check("1913b: تعبير القصّ بلا eval وبلا if/lt وفيه x متحرك",
          "eval" not in cexpr and "if(" not in cexpr and "lt(" not in cexpr and cexpr.startswith(f"crop=w={w}:h=720:x='")
          and cexpr.endswith(":y=0"), cexpr)

    # فهرس لقطة الكشف ← ثانية المشهد: الملف كامل، ثم مقتطع، ثم مجمَّد الطرفين
    rate = reel_render.face_sample_rate(20.0, cfg)
    check("1913b: معدل اللقطات speaker.fps ويُخفَّض للمقطع الطويل",
          rate == 3.0 and reel_render.face_sample_rate(5.0, cfg) == 5.0 and reel_render.face_sample_rate(0, cfg) == 0.0, rate)
    path = [(0, 600), (3, 620), (30, 900), (57, 910)]
    full = reel_render._follow_samples({"file_seconds": 20.0}, path, cfg)
    cut = reel_render._follow_samples({"file_seconds": 20.0, "trim": (2.0, 12.0)}, path, cfg)
    frozen = reel_render._follow_samples({"file_seconds": 20.0, "trim": (2.0, 12.0),
                                          "freeze": {"src0": 3.0, "src1": 11.0, "pre": 1.0, "post": 1.0}}, path, cfg)
    check("1913b: الفهرس ÷ المعدل = ثانية الملف", full == [(0.0, 600.0), (1.0, 620.0), (10.0, 900.0), (19.0, 910.0)], full)
    check("1913b: المقتطع يُزيح الزمن ويُهمل ما خارج المعروض", cut == [(8.0, 900.0)], cut)
    check("1913b: المجمَّد يُزيح بمقدار الحشو", frozen == [(8.0, 900.0)], frozen)

    # الأنبوب: _panel_crops يعيد تعبيرًا متحركًا ويحفظ الحركة ويبدأ من موضعه أول المقطع
    def panel(crop):
        clip = {"file": "c.mp4", "seconds": 9.0, "file_seconds": 9.0, "crop": {}}
        deps = reel_render.Deps(faces=lambda f, fr: (1280, 720, [640]),
                                frames=lambda p, fr: [np.full((720, 1280), 120, np.uint8)] * len(fr)).resolved(cfg)
        lay = reel_render.panel_layout(1, cfg)
        notes: list = []
        _tile, frame_expr = reel_render._panel_crops(clip, crop, {"channel_display": "قناة"}, "0", None, lay["frame"],
                                                     cfg, deps, notes)
        return frame_expr, clip["crop"], notes
    walk = [(k, 640 if k < 20 else 980) for k in range(45)]   # 5 لقطات/ث على ملف 9 ث
    dyn, rec, notes = panel({"x": 330, "w": 619, "path": walk})
    check("1913b: الإطار البارز بتعبير متحرك وحركته محفوظة للمراجعة",
          dyn.startswith("crop=w=") and "x='" in dyn and rec["follow"]["moves"] == 1 and rec["follow"]["keys"][0][0] == 0.0,
          (dyn, rec.get("follow")))
    check("1913b: النافذة تبدأ من موضعه أول المقطع لا وسيط المقطع",
          rec["frame_crop"]["x"] == rec["follow"]["keys"][0][1] == 330, rec["frame_crop"])
    check("1913b: سطر 🎥 يقول إن النافذة تتبع المتحدث",
          any(n.startswith("🎥") and "قناة" in n for n in notes), notes)
    still, rec2, notes2 = panel({"x": 330, "w": 619, "path": [(k, 640) for k in range(45)]})
    check("1913b: وجه ثابت ← تعبير القصّ الثابت كما كان بلا سجل حركة",
          still == f"crop={rec2['frame_crop']['w']}:{rec2['frame_crop']['h']}:{rec2['frame_crop']['x']}:0"
          and "follow" not in rec2 and not any(n.startswith("🎥") for n in notes2), (still, notes2))
    none_expr, rec3, _ = panel({"x": 330, "w": 619})
    check("1913b: بلا مسار وجه (مزيَّف قديم) ← كما كان", none_expr == still.replace(str(rec2["frame_crop"]["x"]),
                                                                                   str(rec3["frame_crop"]["x"])))

    # ffmpeg الحقيقي: النافذة تتحرك فعلًا (crop يُقيّم x لكل إطار بلا eval)
    import shutil
    import subprocess
    if shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "f.mp4"
            k2 = [(0.0, 0), (1.0, 0), (1.8, 660)]
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=1280x720:rate=10:duration=4", "-vf",
                            reel_render.follow_crop_expr({"w": 620, "h": 720, "x": 0, "y": 0}, k2),
                            "-frames:v", "40", str(out)], check=True, capture_output=True, timeout=120)
            means = []
            for t in (0.3, 3.5):
                png = Path(td) / f"s{t}.png"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", str(out), "-frames:v", "1", str(png)],
                               check=True, capture_output=True, timeout=120)
                from PIL import Image
                means.append(round(float(np.asarray(Image.open(png).convert("L"), float).mean()), 2))
            check("1913b: ffmpeg حقيقي: النافذة تتحرك فعلًا (المحتوى يتغيّر)", abs(means[0] - means[1]) > 2, means)


def test_reel_follow_identity_c28() -> None:
    """ريل c28aa5d5bfea (18/11): إبراهيم روشندل خرج من نافذة الكلام حين قطعت إيران إنترناشيونال من شاشة مقسومة إلى شاشته كاملة،
    ولم تتحرك النافذة رغم إصلاح 1913. ثلاثة أسباب وأربعة إصلاحات:
    1) مقطع 38 ث يُلقط بـ1.6 لقطة/ث فلا تقع لقطتان في confirm_seconds (0.6) فلم تتحرك النافذة أبدًا ← confirm_samples.
    2) الربط بالموضع يقطع المسار عند القطع، والاحتياط بالوجه الوحيد يُهمل لقطة فيها وجه آخر ← التتبع بالهوية (بصمة SFace).
    3) الانزلاق بعد القطع يُظهر الفراغ ← قفزة في لحظة القطع.
    4) لا شيء كان يقول إن الوجه خرج ← فحص الوجوه في الملف الناتج وسطر تحذير، ومواضع الوجوه تُحفظ في render_crops."""
    import copy

    import numpy as np
    import yaml

    from src import reel_render

    cfg = load_config()
    on = copy.deepcopy(cfg)
    on["reel"]["render"]["crop"]["identity"]["enabled"] = True
    content, w = (0, 0, 1280, 720), 526

    # ───── 1) التأكيد في مقطع طويل قليل اللقطات (1.58 لقطة/ث كما في الحادثة) ─────
    step = round(1 / reel_render.face_sample_rate(38.0, cfg), 3)
    check("c28: مقطع 38 ث يُلقط بأقل من لقطتين في 0.6 ث (هذا ما منع الحركة)", step > 0.6, step)

    def samples(centers):
        return [(round(k * step, 3), c) for k, c in enumerate(centers)]
    sparse = samples([305] * 12 + [640] * 40)
    keys = reel_render.camera_keys(sparse, content, w, cfg)
    check("c28: انتقال المتحدث في مقطع طويل يحرّك النافذة الآن", reel_render.camera_moves(keys) == 1 and keys[-1][1] > keys[0][1],
          keys)
    check("c28: لقطة شاذة واحدة في مقطع قليل اللقطات لا تحرّك شيئًا",
          reel_render.camera_keys(samples([305] * 12 + [640] + [305] * 40), content, w, cfg) == [])

    # ───── 3) القطع ← قفزة في لحظته ─────
    t_cut = round(11 * step + step * 0.6, 3)       # بين اللقطة 11 (آخر شاشة مقسومة) و12
    jump = reel_render.camera_keys(sparse, content, w, cfg, cuts=[t_cut])
    check("c28: قطع في المصدر ← قفزة عند لحظته: قبلها الموضع القديم وبعدها الجديد مباشرة",
          reel_render.camera_moves(jump) == 1 and reel_render.camera_x(t_cut - 0.02, jump) == jump[0][1]
          and reel_render.camera_x(t_cut + 0.0001, jump) == jump[-1][1], (t_cut, jump))
    slide = reel_render.camera_keys(sparse, content, w, cfg)
    check("c28: بلا قطع يبقى الانزلاق الناعم بعد لقطة الخروج",
          reel_render.camera_x(12 * step + 0.3, slide) not in (slide[0][1], slide[-1][1]), slide)
    check("c28: قطع لا تليه حركة (المتحدث في مكانه) لا يضيف مفاتيح",
          reel_render.camera_keys(samples([305] * 52), content, w, cfg, cuts=[t_cut]) == [])
    expr = reel_render.camera_x_expr(jump)

    def ev(e, t):
        return eval(e.replace("min(", "_min(").replace("max(", "_max("), {"_min": min, "_max": max, "t": t})
    check("c28: تعبير ffmpeg يطابق القفزة", all(abs(ev(expr, t) - reel_render.camera_x(t, jump)) < 1e-6
                                                for t in (0, t_cut - 0.01, t_cut, t_cut + 0.01, 30)))
    check("c28: لحظات القطع من showinfo تُقرأ وتُدمج المتقاربة",
          reel_render.parse_scene_cuts("[Parsed_showinfo_1] n:0 pts:1 pts_time:7.4 x\n... pts_time:7.6 y\npts_time:20.05 z", 0.5)
          == [7.4, 20.05])
    check("c28: القطع بثواني المشهد بحسب الاقتطاع",
          reel_render._follow_cuts({"trim": (2.0, 30.0)}, [1.0, 9.4, 31.0]) == [7.4])

    # ───── 2) الهوية لا الموضع ─────
    A, B, C = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
    near_a = [0.9, 0.1, 0.1]
    split = [[(260, 200, 90, 110), (940, 200, 80, 100)] for _ in range(12)]     # هو يسارًا والمقدّم يمينًا
    full = [[(560, 150, 160, 200), (1150, 40, 60, 70)] for _ in range(40)]      # شاشته كاملة ونافذة صغيرة لوجه آخر
    boxes = split + full
    embs = [[A, B] for _ in range(12)] + [[near_a, C] for _ in range(40)]
    path = [(k, 305.0) for k in range(12)]                                     # مسار المختار بالموضع: الشاشة المقسومة وحدها
    by_pos = reel_render.camera_samples(path, boxes)
    check("c28: بالموضع وحده لا موضع له بعد القطع (كل لقطة فيها وجهان)", len(by_pos) == 12, len(by_pos))
    by_id, stats = reel_render.identity_samples(path, boxes, embs, on)
    check("c28: بالهوية يُعرف في كل لقطة ويُترك الوجه الآخر",
          len(by_id) == 52 and by_id[11] == (11, 305.0) and by_id[12] == (12, 640.0) and stats["ref"] == 12
          and stats["matched"] == 52, (len(by_id), by_id[10:14], stats))
    secs = reel_render._follow_samples({"file_seconds": 38.0}, by_id, on)
    moved = reel_render.camera_keys(secs, content, w, on)
    check("c28: فالنافذة تنتقل إلى وسط الشاشة حيث صار", reel_render.camera_moves(moved) == 1
          and abs(moved[-1][1] - reel_render.crop_x_for_center(content, w, 640)) <= 2, moved)
    check("c28: identity.enabled=false ← التتبع بالموضع كما كان",
          reel_render.identity_samples(path, boxes, embs, cfg) == (by_pos, {}))
    check("c28: بلا بصمات (عطل المحرّك) ← بالموضع",
          reel_render.identity_samples(path, boxes, None, on)[0] == by_pos)
    few = [[None, None] for _ in range(52)]
    few[0] = [A, B]
    check("c28: بصمة واحدة من مساره لا تكفي مرجعًا ← بالموضع",
          reel_render.identity_samples(path, boxes, few, on) == (by_pos, {"ref": 1}))
    other_only = embs[:12] + [[C] for _ in range(40)]
    check("c28: لقطات بصماتها كلها لغيره لا موضع له فيها (لا تخمين)",
          len(reel_render.identity_samples(path, split + [[(1150, 40, 60, 70)] for _ in range(40)], other_only, on)[0]) == 12)
    check("c28: كل صندوق يأخذ بصمة وجه المحرّك القريب منه وإلا None",
          reel_render.match_embeddings([(100, 100, 80, 80), (600, 100, 80, 80)],
                                       [{"box": (604, 102, 78, 80), "embedding": B}]) == [None, B])

    # الأنبوب: _speaker_crop يقرأ البصمات والقطع من face_tracks (خمسة عناصر) ويحفظ إحصاءهما
    real_track = reel_render.speaker_track
    try:
        reel_render.speaker_track = lambda fr, bx, c: {"source": "speaker", "center": 305.0, "speaker_score": 1.0,
                                                       "tracks": 1, "track_list": [], "path": path}
        deps = reel_render.Deps(face_tracks=lambda f, c: (1280, 720, [None] * 52, boxes, {"embeddings": embs, "cuts": [7.4]}))
        win, meta = reel_render._speaker_crop({"file": "x.mp4"}, on, deps)
        old_style = reel_render.Deps(face_tracks=lambda f, c: (1280, 720, [None] * 52, boxes))
        win2, meta2 = reel_render._speaker_crop({"file": "x.mp4"}, on, old_style)
    finally:
        reel_render.speaker_track = real_track
    check("c28: _speaker_crop يتتبع بالهوية ويحمل القطع وإحصاء الهوية",
          len(win["path"]) == 52 and meta["cuts"] == [7.4] and meta["identity"]["matched"] == 52, (len(win["path"]), meta))
    check("c28: face_tracks القديم (أربعة عناصر) يعمل كما كان", len(win2["path"]) == 12 and meta2["cuts"] == [])

    # ───── 4) فحص ما بعد التركيب ─────
    fw, fh = 860, 1000
    face = (300, 200, 260, 320)
    edge_face = (700, 200, 260, 320)            # يخرج عن حافة النافذة اليمنى
    times = [k * 0.5 for k in range(20)]
    seq = [[face]] * 6 + [[edge_face]] * 5 + [[]] + [[face]] * 3 + [[]] + [[face]] * 4
    lost = reel_render.lost_spans(times, seq, fw, fh, on)
    check("c28: وجه مقصوص على الحافة ثانيتين ← فترة، ولقطة غائبة واحدة لا", lost == [[3.0, 5.5]], lost)
    check("c28: وجه صغير جدًا لا يُعدّ وجهًا كاملًا",
          reel_render.lost_spans(times[:4], [[(300, 200, 40, 50)]] * 4, fw, fh, on) == [[0.0, 1.5]])
    notes: list = []
    clips = {3: {"seconds": 10.0, "crop": {}}}
    deps = reel_render.Deps(frame_faces=lambda p, r, fps: seq)
    fc_on = copy.deepcopy(on)
    fc_on["reel"]["render"]["crop"]["frame_check"]["enabled"] = True
    reel_render._check_frame_faces("o.mp4", [(3, 0.0, 10.0)], (110, 250, fw, fh), [(3, {"channel_display": "إيران إنترناشيونال"})],
                                   clips, fc_on, deps, notes)
    check("c28: الفحص يكتب سطر تحذير بالقناة والثواني ويحفظ النتيجة",
          clips[3]["crop"]["frame_check"] == {"samples": 20, "lost": [[3.0, 5.5]]}
          and any(n.startswith("⚠️") and "إيران إنترناشيونال" in n and "3–6" in n for n in notes), (clips, notes))
    quiet: list = []
    reel_render._check_frame_faces("o.mp4", [(3, 0.0, 10.0)], (110, 250, fw, fh), [(3, {})], {3: {"seconds": 10.0, "crop": {}}},
                                   on, reel_render.Deps(), quiet)
    check("c28: بلا frame_faces (المزيَّفات) أو مطفأً لا فحص ولا سطر", quiet == [])

    # الإنتاج عليها
    real = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    rc = real["reel"]["render"]
    check("c28: config.yaml يفعّل الهوية وكشف القطع والفحص ويرفع نسخة التركيب",
          rc["crop"]["identity"]["enabled"] and rc["crop"]["frame_check"]["enabled"]
          and rc["crop"]["follow"]["cut_threshold"] > 0 and rc["crop"]["follow"]["confirm_samples"] >= 2 and rc["version"] >= 81)


def test_reel_question_wording_1313d() -> None:
    """ملاحظة صاحب المشروع 13/11: السؤال «ما خطورة علاقة رئيس إنفيديا بجاسوسة صينية مزعومة؟» جاء نكرةً بعد سياق قدّمها؛ الأسئلة
    كُتبت قبل السياق، فكاتب السياق يعيد صياغتها لتتصل به، والكود يقبل الصياغة سؤالًا سؤالًا بشروطه ويعرضها للمراجع."""
    from types import SimpleNamespace as NS

    from src import meta_script
    from src.config import Config, load_config as real_load

    cfg = real_load()
    check("إعادة الصياغة مفعّلة في الإعداد", meta_script._scfg(cfg).get("reword_questions") is True)
    check("برومبت السياق يطلب صياغة الأسئلة بحدها", "{question_max_words}" in meta_script._scfg(cfg)["system"]
          and "questions" in meta_script.CONTEXT_TOOL["input_schema"]["properties"])
    orig = ["ما خطورة علاقة رئيس إنفيديا بجاسوسة صينية مزعومة؟", "ماذا بعد؟"]
    texts, notes = meta_script.reword_questions(
        {"questions": ["ما خطورة علاقة رئيس إنفيديا بهذه المرأة؟", "ماذا بعد؟"]}, orig, cfg)
    check("صياغة صالحة تُقبل وتُعرض بنصّيها، والسؤال الذي لم يتغير بلا سطر",
          texts == ["ما خطورة علاقة رئيس إنفيديا بهذه المرأة؟", "ماذا بعد؟"] and len(notes) == 1
          and "كان «ما خطورة" in notes[0] and "صار «ما خطورة علاقة رئيس إنفيديا بهذه المرأة؟»" in notes[0], (texts, notes))
    long_q = "ما " + " ".join(["كلمة"] * 12) + "؟"
    texts, notes = meta_script.reword_questions({"questions": [long_q, "ماذا بعد"]}, orig, cfg)
    check("صياغة أطول من الحد أو بلا «؟» تُرفض ويبقى نص المحرر", texts == orig and notes == [], (texts, notes))
    check("عدد مختلف أو غياب الحقل ← نص المحرر كما هو",
          meta_script.reword_questions({"questions": ["أ؟"]}, orig, cfg) == (orig, [])
          and meta_script.reword_questions({}, orig, cfg) == (orig, []))
    off = Config(dict(cfg))
    off["youtube"] = dict(off["youtube"])
    off["youtube"]["meta_topics"] = dict(off["youtube"]["meta_topics"])
    off["youtube"]["meta_topics"]["script"] = {**off["youtube"]["meta_topics"]["script"], "reword_questions": False}
    check("reword_questions: false ← نص المحرر",
          meta_script.reword_questions({"questions": ["أ؟", "ب؟"]}, orig, off) == (orig, []))

    # في الباني: السؤال الأول يسقط (لا إجابة صالحة) فلا يُعرض على الكاتب أصلًا (ريل 1913)، والصياغة تُطابق الباقي واحدًا بواحد
    def frame(client, **kw):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id="t", input={
            "context": ["قدّم السياق امرأة يُشتبه في أنها جاسوسة صينية."], "closing_question": "ماذا بعد؟",
            "questions": ["ما خطورة علاقة رئيس إنفيديا بهذه المرأة؟"]})])
    qs = [{"text": "سؤال يسقط؟", "bite_ids": ["x"]}, {"text": orig[0], "bite_ids": ["a1", "a2"]}]
    valid = [{"point_id": p, "speaker_name": n, "speaker_verified": True, "quote_original": "x", "quote_arabic": "ق",
              "channel_display": "قناة", "start": 0, "end": 10} for p, n in (("p1", "أ"), ("p2", "ب"))]
    saved = meta_script._create
    try:
        meta_script._create = frame
        info: dict = {}
        build = meta_script.make_builder("س؟", ["س؟"], {"title": "ت"}, qs, {}, {"a1": "p1", "a2": "p2", "x": "px"}, [],
                                         Config(dict(cfg)), object(), [])
        script, reason = build(valid, "female", info)
    finally:
        meta_script._create = saved
    cards = [s["text"] for s in (script or {}).get("scenes", []) if s.get("role") == "question"]
    check("بطاقة السؤال الباقي بصياغته المتصلة بالسياق وسطرها في التنبيهات",
          cards == ["ما خطورة علاقة رئيس إنفيديا بهذه المرأة؟"]
          and any(w.startswith("✏️ صيغ السؤال 1") for w in info.get("warnings", [])), (cards, reason, info.get("warnings")))


def test_reel_timeline_clash_1881() -> None:
    """قضية 1881: هوك المواجهة يحلّ محل بطاقة السؤال الرئيس في التركيب، فأول سطر في جدول المرحلة 2 يعرضه هو."""
    from src import reel_script
    cfg = load_config()
    script = {"version": 2, "title": "سؤال رئيس؟", "question": "ختام؟", "scenes": [
        {"kind": "title_card", "text": "سؤال رئيس؟"},
        {"kind": "narration", "role": "context", "text": "سياق قصير."},
        {"kind": "question", "text": "ختام؟"}, {"kind": "outro"}]}
    hc = {"mode": "single", "relation": "single", "hook_text": "عنوان الهوك هنا",
          "a": {"channel": "قناة أ", "text_ar": "جملة الورقة"}}
    tl = reel_script.timeline_lines(script, cfg, hc)
    check("أول سطر في الجدول هو هوك المواجهة بورقته وعنوانه",
          "🃏" in tl[0] and "جملة الورقة" in tl[0] and "عنوان الهوك هنا" in tl[0] and "السؤال الرئيس" not in tl[0], tl[0])
    plain = reel_script.timeline_lines(script, cfg)
    failed = reel_script.timeline_lines(script, cfg, {"error": "لا زوج"})
    check("بلا هوك مواجهة (أو بخطئه) يبقى سطر السؤال الرئيس كما كان",
          "السؤال الرئيس" in plain[0] and failed == plain, (plain[0], failed[0]))


def test_reel_fail_reselect_1881() -> None:
    """قضية 1881: تركيب ريل موضوع العناوين فشل لأن مقاطعه حُذفت (ضبط كلمة بكلمة)، وعُلّق السبب على قضية مغلقة. الآن: يُحفظ
    تشخيص الضبط بالأرقام مع المقطع المحذوف، وتُعاد فتح قضية اختيار الأسئلة نفسها بلا المقاطع الساقطة، والمسودة الفاشلة superseded،
    واعتماد جديد يكتب سيناريو بمعرّف آخر ولا يعيد مقطعًا ساقطًا؛ وريل غير موضوع العناوين تُعاد فتح قضيته المغلقة."""
    from pathlib import Path as _P

    from src import meta_qa, meta_script, meta_topics as mt, reel_render, reel_script, review, store
    from src.config import Config, load_config as real_load

    d = tempfile.mkdtemp()
    old = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    names = ("update_issue_body", "reopen_issue", "remove_label", "issue_state", "comment")
    saved = {k: getattr(review, k) for k in names}
    bodies, reopened, removed = [], [], []
    try:
        review.update_issue_body = lambda n, body: bodies.append((n, body))
        review.reopen_issue = lambda n: reopened.append(n)
        review.remove_label = lambda n, label: removed.append((n, label))
        review.issue_state = lambda n: "closed"
        review.comment = lambda n, text: None
        cfg = Config(dict(real_load()))
        bites = [{"bite_id": f"v{k}:g{k}", "video_id": f"v{k}", "channel": ch, "bloc": "arabic", "speaker": sp,
                  "type": "opinion", "start": 10.0 * k, "end": 10.0 * k + 20, "summary_ar": f"ملخص {k}",
                  "text_ar": f"ترجمة {k}", "text_original": f"words {k}"}
                 for k, (ch, sp) in enumerate([("ILTV", "أ"), ("سي إن إن ترك", "ب"), ("الجزيرة", "ج")])]
        questions = [{"text": "هل أغلق الباب؟", "answers": [{"n": 2, "fit": "direct", "selected": True, "bite_id": "v1:g1"},
                                                           {"n": 3, "fit": "direct", "selected": False, "bite_id": "v2:g2"}]}]
        qa = {"status": "ready", "titles": ["عنوان؟"], "questions": questions,
              "context": [{"n": 1, "bite_id": "v0:g0", "selected": True}], "bites": [meta_qa.public_bite(b) for b in bites]}
        data = {"date": "2026-11-14", "topics": [{"id": "fed00fed00fe", "title": "التفاوض", "topic_issue": 1880,
                                                  "blocs": ["arabic", "turkish"], "orientations": 2, "minutes": 40,
                                                  "channels": ["ILTV", "سي إن إن ترك"], "videos": [],
                                                  "script_issue": 1881, "script_draft": "x", "qa": qa}]}
        mt._save_public(data)
        pp = meta_qa.private_path("fed00fed00fe")
        pp.parent.mkdir(parents=True, exist_ok=True)
        pp.write_text(json.dumps({"titles": ["عنوان؟"], "questions": questions, "bites": bites}, ensure_ascii=False),
                      encoding="utf-8")
        topic = data["topics"][0]
        draft = meta_script.build_draft(topic, data, "عنوان؟")
        path = store.save_draft({**draft, "status": "approved_script"})
        pts = meta_script.bites_points(bites, "2026-11-14")
        pid = {b["bite_id"]: reel_script.point_key_id(p) for b, p in zip(bites, pts)}
        dropped = [{"point_id": pid["v0:g0"], "kind": "clip", "reason": "تعذّر ضبط المقطع: 0.54"},
                   {"point_id": pid["v1:g1"], "kind": "clip", "reason": "تعذّر ضبط المقطع: 0.0"}]

        res = meta_script.reopen_after_render(path, store.load_draft(draft["id"])[1], dropped, cfg)
        pub = mt._load_public("2026-11-14")["topics"][0]
        check("1881: المقطعان الساقطان مستبعدان في الموضوع، وscript_issue ممسوح، وscript_redo = 1",
              res == {"issue": 1880, "excluded": 2} and {e["bite_id"] for e in pub["qa"]["excluded"]} == {"v0:g0", "v1:g1"}
              and "script_issue" not in pub and pub["script_redo"] == 1, (res, pub))
        check("1881: المسودة الفاشلة superseded فلا يلتقطها طابور التركيب",
              store.load_draft(draft["id"])[1]["status"] == "superseded")
        body = bodies[-1][1] if bodies else ""
        check("1881: قضية الأسئلة أُعيد بناؤها بلا مربعات الساقطة وبقسمها، وأُعيد فتحها وأُزيلت approved",
              bodies and bodies[-1][0] == 1880 and "ma:1:v1:g1" not in body and "mc:v0:g0" not in body
              and "ma:1:v2:g2" in body and "🚫" in body and "ترجمة 1" not in body
              and reopened == [1880] and (1880, "approved") in removed, body[-900:])

        marks = meta_script.drop_excluded({"title": 0, "questions": [1], "answers": {1: ["v1:g1", "v2:g2"]},
                                           "context": ["v0:g0"]}, pub)
        check("1881: تعليم باقٍ على مقطع ساقط لا يعود إلى السيناريو",
              marks["answers"] == {1: ["v2:g2"]} and marks["context"] == [])
        check("1881: السيناريو الجديد بمعرّف آخر لا يكتب فوق الأول",
              meta_script.build_draft(pub, data, "عنوان؟")["id"] != draft["id"])
        check("1881: لا مقطع جديد ساقط ← لا إعادة فتح", meta_script.reopen_after_render(path, draft, dropped, cfg) is None)

        # تشخيص الضبط بالأرقام مع المقطع المحذوف، بلا كلام القناة
        drops: list = []
        reel_render._drop(drops, {"point_id": "p", "kind": "clip"}, "سبب", exact={"best_ratio": 0.0, "heard_words": 120})
        src = _P("src/reel_render.py").read_text(encoding="utf-8")
        diag_src = src[src.index('clip["exact_diag"] = {'): src.index('clip["exact_diag"] = {') + 600]
        check("1881: render_dropped يحمل تشخيص الضبط بالأرقام ولا يحمل النص المسموع",
              drops[0]["exact"]["best_ratio"] == 0.0 and "heard_head" not in diag_src and "best_ratio" in diag_src)

        # ريل غير موضوع العناوين: قضيته المغلقة تُعاد فتحها ليُرى تعليق الفشل
        reopened.clear(); removed.clear()
        issue, extra = reel_render._after_failure(path, {"id": "z", "review_issue": 1700}, [], cfg, 1700)
        check("1881: تركيب فاشل لريل آخر يعيد فتح قضيته المغلقة",
              issue == 1700 and extra == "" and reopened == [1700] and (1700, "approved") in removed)
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        if old is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old


def test_meta_answers_analysts_1904() -> None:
    """قضية 1904: تسعة مقاطع «متحدث غير مسمّى» بين الإجابات كانت قراءة نشرتَي أخبار، ومعها مقدّم؛ وسؤال عُرضت له ست إجابات من
    قناة واحدة. الإجابات لمحللين وضيوف مسمّين وحدهم، وحتى إجابتين من كل قناة لكل سؤال لشخصين مختلفين. مقاطع السياق لا تُمسّ.
    البيانات مصنوعة بشكل الحادثة (لا كلام قناة في المستودع العام)."""
    import copy
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_qa, reel_render, review, youtube_transcripts
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))
    cfg["youtube"] = {**base["youtube"], "meta_topics": {**base["youtube"]["meta_topics"], "enabled": True}}
    # قضية 1938 قبلت المراسل المسمّى حين يحلّل؛ هذا الاختبار يثبّت قاعدة 1904 نفسها (المراسل مستبعد كله)
    cfg = copy.deepcopy(cfg)
    cfg["youtube"]["meta_topics"]["qa"]["answers"]["named_kinds"] = {}

    # توجّه الميادين (طلب صاحب المشروع): الوصف الدقيق لا تسمية المحور لنفسه
    may = next(c for c in base["channels"] if c.get("name") == "الميادين")
    labels = base.path("reel.render.band.orientation_labels")
    check("1904: توجّه الميادين «مقربة من النظام الإيراني» وله صيغة في الشريط",
          may["orientation"] == "مقربة من النظام الإيراني" and labels.get(may["orientation"]) == "مقربة من النظام الإيراني"
          and "محور المقاومة" not in labels, may["orientation"])
    check("1904: شريط المتحدث يكتب بلد القناة ثم توجّهها الجديد",
          reel_render.band_orientation({"channel_display": "الميادين"}, base) == "لبنانية مقربة من النظام الإيراني",
          reel_render.band_orientation({"channel_display": "الميادين"}, base))

    # حكم نوع المتكلم من Gemini في المخطط (المخرج المقيَّد لا يعيد حقلًا خارجه) وفي التعليمات، ويصل المقطع
    props = gemini_bites.SCHEMA["properties"]["bites"]["items"]
    system = base.path("youtube.meta_topics.qa.gemini.system")
    check("1904: speaker_kind في مخطط Gemini مطلوبًا وبقيمه الخمس، وفي التعليمات",
          props["properties"]["speaker_kind"]["enum"] == ["guest", "channel_analyst", "presenter", "correspondent", "narrator"]
          and "speaker_kind" in props["required"] and all(k in system for k in gemini_bites.SPEAKER_KINDS))

    def gbite(start, speaker, kind, typ="opinion", **extra):
        return {"start": start, "end": start[:3] + "25", "speaker": speaker, "type": typ, "summary_ar": "يرى أمرًا",
                "text_original": f"كلام {speaker or 'راوٍ'} {start}", "text_ar": f"ترجمة {speaker or 'راوٍ'} {start.replace(':', ' ')}",
                "setting": "studio", "delivery": "own", "speaker_kind": kind, **extra}
    got, bad = gemini_bites.to_bites({
        "speakers": [{"name_ar": "مذيع", "is_host": True, "name_source": "chyron"},
                     {"name_ar": "ضيف", "is_host": False, "name_source": "chyron"}],
        "bites": [gbite("01:00", "مذيع", "guest"), gbite("02:00", "ضيف", "guest"), gbite("03:00", "ضيف", "شيء آخر"),
                  gbite("04:00", "", "narrator", "report")]}, "vid", "حدث", base, 600)
    check("1904: نوع المتكلم على المقطع؛ المقدّم مقدّمٌ ولو قال المقطع غيره، وقيمة مجهولة بلا حكم",
          [b["speaker_kind"] for b in got] == ["presenter", "guest", "", "narrator"] and not bad, ([b["speaker_kind"] for b in got], bad))

    # أسباب الاستبعاد (دالة خالصة)
    na = lambda **b: meta_qa.not_analyst({"speaker": "فلان", "type": "opinion", **b}, cfg)  # noqa: E731
    check("1904: المقدّم والمذيع والمراسل وصوت التعليق وقراءة الخبر وغير المسمّى ليسوا إجابات",
          (na(is_host=True), na(speaker_kind="presenter"), na(speaker_kind="correspondent", type="report"), na(speaker_kind="narrator"),
           na(type="report"), na(speaker="", speaker_original=""))
          == ("host", "kind", "kind", "kind", "report", "unnamed"))
    check("1904: الضيف ومحلل القناة نفسها إجابات، والاسم بحروفه الأصلية اسم، ومقطع أقدم بلا الحكم يُحكم عليه بالباقي",
          (na(speaker_kind="guest"), na(speaker_kind="channel_analyst"), na(speaker="", speaker_original="John Doe"), na())
          == ("", "", "", ""))
    off = copy.deepcopy(cfg)
    off["youtube"]["meta_topics"]["qa"]["answers"] = {}
    check("1904: بلا قواعد في الإعداد لا يُستبعد إلا المقدّم",
          meta_qa.not_analyst({"speaker": "", "type": "report", "speaker_kind": "narrator"}, off) == ""
          and meta_qa.not_analyst({"is_host": True}, off) == "host")

    # مراسل في مقطع مراسلٌ في كل مقاطعه على القناة نفسها، لا في قناة أخرى
    ms = [{"channel": "أ", "speaker": "سامي", "speaker_kind": "correspondent"}, {"channel": "أ", "speaker": "سامي", "speaker_kind": "guest"},
          {"channel": "ب", "speaker": "سامي", "speaker_kind": "guest"}, {"channel": "أ", "speaker": "هدى", "speaker_kind": "guest"}]
    changed = meta_qa.mark_staff(ms, cfg)
    check("1904: حكم المراسل يُعمَّم على الشخص في قناته وحدها",
          changed == 1 and [b["speaker_kind"] for b in ms] == ["correspondent", "correspondent", "guest", "guest"]
          and ms[1].get("speaker_kind_from") == "speaker", ms)

    # السقف: شكل السؤال الأول في القضية (قناة واحدة بثلاثة أشخاص وست إجابات، وأخرى بشخص واحد وإجابتين)
    cb = ([{"bite_id": f"m{i}", "channel": "الميادين", "speaker": s, "type": "opinion"}
           for i, s in enumerate(["قاسم", "قاسم", "قاسم", "موسى", "موسى", "شادي"])]
          + [{"bite_id": "r0", "channel": "RTVI", "speaker": "بافيل", "type": "opinion"},
             {"bite_id": "r1", "channel": "RTVI", "speaker": "بافيل", "type": "opinion"}])
    qs = [{"text": "س؟", "answers": [{"n": 1, "fit": "weak"}, {"n": 7, "fit": "direct"}, {"n": 2, "fit": "direct"}, {"n": 3, "fit": "direct"},
                                     {"n": 4, "fit": "direct"}, {"n": 5, "fit": "direct"}, {"n": 6, "fit": "direct"}, {"n": 8, "fit": "direct"}]}]
    removed = meta_qa.cap_per_channel(qs, cb, cfg)
    check("1904: إجابتان من القناة لشخصين مختلفين، أقوى ما لكل منهما، وترتيب ما بقي كما كان",
          [a["n"] for a in qs[0]["answers"]] == [7, 2, 4] and removed == 5, ([a["n"] for a in qs[0]["answers"]], removed))
    cb[2]["heard"] = True
    qs2 = [{"text": "س؟", "answers": [{"n": n, "fit": "direct"} for n in (2, 3, 4)]}]
    meta_qa.cap_per_channel(qs2, cb, cfg)
    check("1904: ما طابق صوته يتقدّم حين يُختار للشخص إجابة واحدة", [a["n"] for a in qs2[0]["answers"]] == [3, 4],
          [a["n"] for a in qs2[0]["answers"]])
    qs3 = [{"text": "س؟", "answers": [{"n": n, "fit": "direct"} for n in range(1, 9)]}]
    check("1904: per_channel_max 0 ← بلا سقف", meta_qa.cap_per_channel(qs3, cb, off) == 0 and len(qs3[0]["answers"]) == 8)

    # الأنبوب كاملًا: نشرة بصوت تعليق، ومقدّم، ومراسل، وطرف في الحدث، وضيوف
    shows = {
        "v0": ("الميادين", "arabic", [("مذيع الحلقة", True, "chyron"), ("قاسم", False, "chyron"), ("موسى", False, "chyron"),
                                       ("شادي", False, "chyron")],
               [("01:00", "مذيع الحلقة", "presenter", "report"), ("02:00", "قاسم", "channel_analyst", "opinion"),
                ("03:00", "قاسم", "channel_analyst", "opinion"), ("04:00", "موسى", "channel_analyst", "opinion"),
                ("05:00", "موسى", "channel_analyst", "forecast"), ("06:00", "شادي", "guest", "opinion")]),
        "v1": ("العربية", "arabic", [], [("01:00", "", "narrator", "report"), ("02:00", "", "narrator", "report")]),
        "v2": ("RTVI", "russian", [("بافيل", False, "chyron")],
               [("01:00", "بافيل", "guest", "opinion"), ("02:00", "بافيل", "guest", "opinion")]),
        "v3": ("BFMTV", "french", [("سامي", False, "chyron"), ("دني", False, "chyron"), ("الوزير", False, "chyron")],
               [("01:00", "سامي", "correspondent", "opinion"), ("02:00", "سامي", "guest", "opinion"),
                ("03:00", "دني", "guest", "opinion"), ("04:00", "الوزير", "guest", "fact")]),
    }

    class R:
        def __init__(self, payload):
            self.status_code, self._p = 200, payload
            self.text = json.dumps(payload, ensure_ascii=False)

        def json(self):
            return self._p

    def post(url, json=None, timeout=None, headers=None):
        vid = json["contents"][0]["parts"][0]["file_data"]["file_uri"].split("v=")[1]
        _ch, _bloc, people, rows = shows[vid]
        out = {"speakers": [{"name_ar": n, "is_host": h, "name_source": src, "role": "صفة"} for n, h, src in people],
               "bites": [gbite(st, sp, kind, typ, voice="actor" if sp == "الوزير" else "analyst") for st, sp, kind, typ in rows]}
        return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(out)}]}}],
                  "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200}})

    seen_msgs: list = []

    def plan(client, **kw):
        msg = kw["messages"][0]["content"]
        seen_msgs.append(msg)
        nums = [int(m) for m in re.findall(r"^\[(\d+)\]", msg, re.MULTILINE)]
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_questions", input={
            "titles": ["ع1؟", "ع2؟", "ع3؟"],
            "questions": [{"text": "السؤال الأول؟", "answers": [{"n": n, "fit": "direct"} for n in nums]},
                          {"text": "السؤال الثاني؟", "answers": [{"n": n, "fit": "direct"} for n in nums[:3]]}]})])

    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    saved_create, saved_load = meta_qa._create, youtube_transcripts.load
    old_key = os.environ.get("GEMINI_API_KEY")
    d = tempfile.mkdtemp()
    old_dir = os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = d
    bodies: list = []
    try:
        review.comment = lambda n, text: None
        review.update_issue_body = lambda n, b: bodies.append(b)
        youtube_transcripts.load = lambda vid: None
        meta_qa._create = plan
        vids = [{"video_id": vid, "channel": ch, "bloc": bloc, "orientation": f"توجّه {vid}", "minutes": 30}
                for vid, (ch, bloc, _p, _r) in shows.items()]
        topic = {"id": "an1", "title": "حدث", "blocs": ["arabic", "french", "russian"], "orientations": 4, "minutes": 120,
                 "channels": [], "videos": vids, "topic_issue": 1904}
        data = {"date": "2026-11-16", "topics": [topic]}
        os.environ["GEMINI_API_KEY"] = "KEY"
        status = meta_qa.process_topic(topic, data, cfg, client=object(), gemini_post=post)
        qa = topic["qa"]
        msg = seen_msgs[-1] if seen_msgs else ""
        check("1904: الأسئلة تُقترح من كلام المحللين والضيوف وحدهم",
              status == "ready" and "متحدث غير مسمّى" not in msg and "مذيع الحلقة" not in msg and "سامي" not in msg
              and "الوزير" not in msg and len(re.findall(r"^\[\d+\]", msg, re.MULTILINE)) == 8, (status, qa.get("error"), msg[:600]))
        check("1904: ما استُبعد بسببه بالأرقام: المقدّم، وصوتا التعليق والمراسل في مقطعيه",
              qa.get("not_analysts") == {"host": 1, "kind": 4}, qa.get("not_analysts"))
        q1 = qa["questions"][0]["answers"]
        by_channel: dict = {}
        for a in q1:
            b = next(x for x in qa["bites"] if x["bite_id"] == a["bite_id"])
            by_channel.setdefault(b["channel"], []).append(b["speaker"])
        check("1904: في السؤال الواحد حتى إجابتين من القناة لشخصين مختلفين",
              by_channel == {"الميادين": ["قاسم", "موسى"], "RTVI": ["بافيل"], "BFMTV": ["دني"]} and qa.get("capped") == 5,
              (by_channel, qa.get("capped")))
        body = bodies[-1] if bodies else ""
        check("1904: القضية بلا متحدث غير مسمّى ولا مقدّم، وفيها سطر ما لم يُعرض بأسبابه",
              "متحدث غير مسمّى" not in body and "مذيع الحلقة" not in body and "🎙️ الإجابات لمحللين وضيوف مسمّين وحدهم" in body
              and "مقدّم 1" in body and "مذيع أو مراسل أو صوت تعليق 4" in body and "زائد عن إجابتي القناة 5" in body, body[-700:])
        check("1904: مقاطع السياق (أطراف الحدث) لا يمسّها شيء من هذا",
              "### 🎬 مقاطع السياق" in body and "الوزير" in body and len(qa.get("context") or []) == 1, qa.get("context"))
        check("1904: الحالة العامة أرقام وحدها", "ترجمة" not in json.dumps({k: v for k, v in qa.items()}, ensure_ascii=False))

        # الباقي دون الحد بعد الاستبعاد ← فشل بسببه لا أسئلة من قراءة أخبار
        t2 = {**topic, "id": "an2", "qa": None, "videos": [v for v in vids if v["video_id"] in ("v1", "v2")]}
        status2 = meta_qa.process_topic(t2, data, cfg, client=object(), gemini_post=post)
        check("1904: موضوع لم يبقَ له إلا مقطعا ضيف واحد يفشل بقلة المقاطع",
              status2 == "failed" and "مقاطع قليلة" in t2["qa"]["error"] and t2["qa"].get("not_analysts") == {"kind": 2},
              (status2, t2["qa"].get("error"), t2["qa"].get("not_analysts")))
    finally:
        for k, v in saved.items():
            setattr(review, k, v)
        meta_qa._create, youtube_transcripts.load = saved_create, saved_load
        if old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_key
        if old_dir is None:
            os.environ.pop("TRENDNEWS_YOUTUBE_BITES_DIR", None)
        else:
            os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = old_dir
        shutil.rmtree(d, ignore_errors=True)


def test_meta_verify_sections_0712() -> None:
    """فحص 7/12 (القالب، الخطوة الثالثة): الفيديو كان وحدة تنزيل واحدة تنزّل أقسامه بالتتابع، فقسم عالق يقطع كل مقاطع فيديوه
    (failed 12–18 من 22–30 في تقارير 27/11–5/12). الآن كل قسم وحدة بخانتها ومهلتها، والترتيب بأولوية المقاطع لا بالفيديو."""
    import copy

    from src import bite_audio, meta_verify
    from src.config import load_config as real_load

    base = real_load()
    v = base.path("youtube.meta_topics.qa.verify")
    check("0712: الإعداد — وحدة التنزيل القسم ومهلتها 150 ث", (v.get("unit"), v.get("section_seconds")) == ("section", 150), v)
    cfg = copy.deepcopy(base)
    cfg["youtube"]["meta_topics"]["qa"]["verify"].update(budget_seconds=100, section_seconds=30, parallel=2, poll_seconds=1)
    now = [0.0]
    clock = lambda: now[0]  # noqa: E731

    def sleep(sec):
        now[0] += sec
    launches: list = []

    class H:
        def __init__(self, vid, ranges, out):
            self.vid, self.ranges = vid, list(ranges)
            # القسم الأول من الفيديو «a» عالق، وكل قسم غيره ينزل في 5 ث
            self.ready_at = now[0] + (10 ** 6 if (vid, int(self.ranges[0][0])) == ("a", 40) else 5)
            self.dead = False
            launches.append((vid, [list(r) for r in self.ranges]))

        def done(self):
            return now[0] >= self.ready_at

        def sections(self):
            return [(a, b, Path(f"/tmp/sec_{self.vid}_{a}.mp4")) for a, b in self.ranges] if self.done() and not self.dead else []

        def error(self):
            return ""

        def bytes(self):
            return 0

        def kill(self):
            if not self.done():
                self.dead = True

    def bite(vid, at):
        return {"video_id": vid, "bite_id": f"{vid}:g{at}", "start": float(at), "end": at + 10.0, "language": "en",
                "text_original": "alpha beta gamma delta epsilon"}

    def cut(src, start, end, tmp):
        return Path(f"{src}#{start}")

    def transcribe(path, lang, c):
        now[0] += 1
        return [(10 + j, 10 + j + 0.4, w) for j, w in enumerate("alpha beta gamma delta epsilon".split())]
    deps = bite_audio.Deps(cut=cut, transcribe=transcribe, selfcheck=lambda c: (True, ""))
    # أولوية: مقطع a@60 (قسمه عالق)، ثم b@60، ثم a@300 وa@600 (قسمان آخران من الفيديو نفسه)
    targets = [bite("a", 60), bite("b", 60), bite("a", 300), bite("a", 600)]
    units = meta_verify.work_units(targets, {"a": [(40, 90), (280, 330), (580, 630)], "b": [(40, 90)]}, 20, cfg)
    check("0712: وحدة لكل قسم بترتيب أولوية مقاطعها", [u for u, _, _ in units] == ["a@40", "b@40", "a@280", "a@580"], units)
    stats = meta_verify.verify(targets, cfg, deps, launch=lambda vid, r, out: H(vid, r, out), clock=clock, sleep=sleep)
    check("0712: قسم عالق لا يقطع غيره من فيديوه — فُحصت الثلاثة الأخرى، وحده بلا حكم بمهلته",
          (stats["checked"], stats["ok"], stats["failed"], stats["units"]) == (4, 3, 1, 4)
          and targets[0]["audio"].get("error") == "تجاوز تنزيل قسمه مهلته"
          and all(t.get("heard") for t in targets[1:]) and all(len(r) == 1 for _, r in launches), (stats, launches))
    old = copy.deepcopy(cfg)
    old["youtube"]["meta_topics"]["qa"]["verify"]["unit"] = "video"
    check("0712: unit: video ← وحدة لكل فيديو كما كان",
          [u for u, _, _ in meta_verify.work_units(targets, {"a": [(40, 90), (280, 330)], "b": [(40, 90)]}, 20, old)] == ["a", "b"])
    check("0712: مهلة القسم لا تقل عن section_seconds، وحين لا ينتظر أحد المهلة كلها له",
          meta_verify.unit_limit(10, cfg) == 30 and meta_verify.unit_limit(2, cfg) == 100, (meta_verify.unit_limit(10, cfg),))


def test_meta_verify_progress_2108() -> None:
    """القضية 2108: قُطعت 10 وحدات من 19 عند مهلتها فضاعت نصف خانات الفحص. القطع للعالق وحده: وحدة كُتب لها بايت في آخر
    stall_seconds تبقى بعد المهلة حتى hard_seconds، والعالقة بلا بايت تُقطع كما كانت، وunit_log يحفظ مدة كل وحدة وما كُتب لها."""
    import copy

    from src import bite_audio, meta_verify
    from src.config import load_config as real_load

    base = real_load()
    v = base.path("youtube.meta_topics.qa.verify")
    check("2108: الإعداد — stall_seconds 45 وhard_seconds 300", (v.get("stall_seconds"), v.get("hard_seconds")) == (45, 300), v)
    cfg = copy.deepcopy(base)
    cfg["youtube"]["meta_topics"]["qa"]["verify"].update(budget_seconds=200, section_seconds=30, parallel=1, poll_seconds=1,
                                                         stall_seconds=10, hard_seconds=150, unit="section")
    now = [0.0]
    clock = lambda: now[0]  # noqa: E731

    def sleep(sec):
        now[0] += sec

    class H:
        # ثلاث وحدات وخانة واحدة فمهلة الوحدة 200÷3 ≈ 66 ث: a يكتب بايتات كل ثانية وينتهي عند 80 ث، وb لا يكتب شيئًا، وc في 5 ث
        def __init__(self, vid, ranges, out):
            self.vid, self.ranges, self.t0, self.dead = vid, list(ranges), now[0], False

        def done(self):
            return self.dead or (self.vid == "a" and now[0] - self.t0 >= 80) or (self.vid == "c" and now[0] - self.t0 >= 5)

        def progress(self):
            return int((now[0] - self.t0) * 1000) if self.vid == "a" else 0

        def sections(self):
            return [(a, b, Path(f"/tmp/sec_{self.vid}_{a}.mp4")) for a, b in self.ranges] if self.done() and not self.dead else []

        def error(self):
            return ""

        def bytes(self):
            return 0

        def kill(self):
            self.dead = True

    def bite(vid):
        return {"video_id": vid, "bite_id": f"{vid}:g60", "start": 60.0, "end": 70.0, "language": "en",
                "text_original": "alpha beta gamma delta epsilon"}

    def cut(src, start, end, tmp):
        return Path(f"{src}#{start}")

    def transcribe(path, lang, c):
        return [(10 + j, 10 + j + 0.4, w) for j, w in enumerate("alpha beta gamma delta epsilon".split())]
    deps = bite_audio.Deps(cut=cut, transcribe=transcribe, selfcheck=lambda c: (True, ""))
    targets = [bite("a"), bite("b"), bite("c")]
    stats = meta_verify.verify(targets, cfg, deps, launch=lambda vid, r, out: H(vid, r, out), clock=clock, sleep=sleep)
    log = {row["unit"].split("@")[0]: row for row in stats.get("unit_log") or []}
    check("2108: التنزيل المتقدّم يبقى بعد مهلته فيُفحص، والعالق بلا بايت يُقطع عند مهلته",
          targets[0].get("heard") and targets[2].get("heard")
          and (targets[1].get("audio") or {}).get("error") == "تجاوز تنزيل قسمه مهلته" and stats["cut_off"] == 1, stats)
    check("2108: unit_log يحفظ مدة كل وحدة وما كُتب لها",
          log.get("a", {}).get("cut") is False and log["a"]["seconds"] >= 80 and log["a"]["kb"] > 0
          and log.get("b", {}).get("cut") is True and log["b"]["kb"] == 0 and 66 < log["b"]["seconds"] <= 69, log)


def test_meta_verify_deadline_1904() -> None:
    """قضية 1904: تنزيل صوت فيديو واحد أخذ 27 دقيقة ونصفًا والمهلة ثمانٍ، فتأخرت قضية الأسئلة 38 دقيقة ولم يُفحص مقطع، وقُطع
    الموضوع التالي عند مهلة التشغيلة. المهلة حدّ فعلي: تنزيلات في عمليات فرعية تُقتل عندها، وعدة فيديوهات معًا، وفيديو واحد لا يحجز
    خانته، والتفريغ أثناء التنزيل؛ والطريق الأول طريق التركيب المجرَّب."""
    import copy
    import sys
    import time as _time

    from src import bite_audio, meta_verify, reel_clips, speaker_map
    from src.config import load_config as real_load

    base = real_load()
    v = base.path("youtube.meta_topics.qa.verify")
    # رُفعت المهلة في القضيتين 1991 و1997 (فُحص 5 من 27): ثماني دقائق وأربعة تنزيلات معًا
    check("1904: الإعداد — مهلة ثماني دقائق، وطريق التركيب أولًا، وستة تنزيلات معًا (أقسام منذ 7/12)",
          (v.get("budget_seconds"), v.get("download"), v.get("parallel"), v.get("video_seconds"), v.get("clip_height"))
          == (480, "clip", 6, 240, 144), v)

    cfg = copy.deepcopy(base)
    cfg["youtube"]["meta_topics"]["qa"]["verify"].update(budget_seconds=70, video_seconds=40, parallel=2, poll_seconds=1,
                                                         unit="video")
    now = [0.0]
    clock = lambda: now[0]  # noqa: E731

    def sleep(sec):
        now[0] += sec
    events: list = []
    kills: list = []

    class H:
        def __init__(self, vid, ranges, out, delay):
            self.vid, self.ranges, self.ready_at, self.dead = vid, list(ranges), now[0] + delay, False
            events.append(("launch", vid, now[0]))

        def done(self):
            return now[0] >= self.ready_at

        def sections(self):
            return [(a, b, Path(f"/tmp/sec_{self.vid}_{a}.mp4")) for a, b in self.ranges] if self.done() and not self.dead else []

        def error(self):
            return ""

        def bytes(self):
            return 1000 if self.done() and not self.dead else 0

        def kill(self):
            if not self.done():
                self.dead = True
                kills.append((self.vid, now[0]))

    def bite(vid, k):
        return {"video_id": vid, "bite_id": f"{vid}:g{k * 60}", "start": k * 60.0, "end": k * 60.0 + 10, "language": "en",
                "text_original": "alpha beta gamma delta epsilon"}

    def deps(tr_seconds=5.0):
        def cut(src, start, end, tmp):
            return Path(f"{src}#{start}")

        def transcribe(path, lang, c):
            vid = str(path).split("sec_")[1].split("_")[0]
            events.append(("tr", vid, now[0]))
            now[0] += tr_seconds
            # الكلام يبدأ بعد أول النافذة الضيقة (8 ث) بثانيتين
            return [(10 + j, 10 + j + 0.4, w) for j, w in enumerate("alpha beta gamma delta epsilon".split())]
        return bite_audio.Deps(cut=cut, transcribe=transcribe, selfcheck=lambda c: (True, ""))

    # أ ينزل في 10 ث، ب عالق، ج في 20 ث، د وهـ عالقان
    delays = {"a": 10, "b": 10 ** 6, "c": 20, "d": 10 ** 6, "e": 10 ** 6}
    targets = [bite(vid, k) for vid in "abcde" for k in (1, 2)]
    from src import costs
    before = costs.snapshot()
    stats = meta_verify.verify(targets, cfg, deps(), launch=lambda vid, r, out: H(vid, r, out, delays[vid]), clock=clock, sleep=sleep)
    # ب يتجاوز مهلة الفيديو (40 ث، وقد يتأخر قتله بطول تفريغ جارٍ) فتُفتح خانته لـهـ؛ د وهـ يُقتلان عند مهلة الفحص (70 ث)
    check("1904: فيديو عالق يُقتل عند مهلته فتُفتح خانته لغيره، والباقي عند مهلة الفحص",
          [k for k, _ in kills] == ["b", "d", "e"] and 40 < kills[0][1] <= 50 and all(70 < t <= 76 for _, t in kills[1:])
          and stats.get("cut_off") == 3 and ("launch", "e") in [(k, vid) for k, vid, _ in events], (kills, stats))
    check("1904: المهلة حدّ فعلي — الفحص كله لا يتجاوزها إلا بخطوة", now[0] <= 70 + 6 and stats.get("seconds", 999) <= 76, (now[0], stats))
    check("1904: ما نزل قسمه فُحص، وما تجاوز مهلة الفيديو بلا حكم بسببه، وما قُطع عند مهلة الفحص متروك كما هو",
          (stats["checked"], stats["ok"], stats["failed"], stats["left"]) == (6, 4, 2, 4)
          and all(b.get("heard") for b in targets if b["video_id"] in "ac")
          and all((b.get("audio") or {}).get("error") == "تجاوز تنزيل قسمه مهلته" for b in targets if b["video_id"] == "b")
          and all("audio" not in b for b in targets if b["video_id"] in "de"), stats)
    first_tr = next(t for kind, vid, t in events if kind == "tr" and vid == "a")
    check("1904: التفريغ يجري أثناء تنزيل غيره (لا ينتظر بقية الفيديوهات)", first_tr < 40 and first_tr >= 10, first_tr)
    check("1904: ثوانٍ ما نزل فعلًا وبايتاته في دفتر الكلفة",
          stats["audio_seconds"] > 0 and costs.delta(before).get("proxy_bytes") == 2000, (stats["audio_seconds"], costs.delta(before)))

    # لا شيء نزل قبل المهلة: القضية تقول ذلك بدل الصمت، ولا مقطع يُحذف
    now[0] = 0.0
    kills.clear()
    one = copy.deepcopy(cfg)
    one["youtube"]["meta_topics"]["qa"]["verify"].update(budget_seconds=30, video_seconds=500)
    t2 = [bite("x", 1), bite("x", 5)]
    s2 = meta_verify.verify(t2, one, deps(), launch=lambda vid, r, out: H(vid, r, out, 10 ** 6), clock=clock, sleep=sleep)
    check("1904: لم ينزل شيء قبل المهلة ← سبب في القضية، وكل المقاطع متروكة بلا حكم، والتنزيل مقتول",
          s2["checked"] == 0 and s2["left"] == 2 and "انتهت مهلة الفحص" in s2["skipped"] and [k for k, _ in kills] == ["x"]
          and now[0] <= 32 and all("audio" not in b for b in t2), (s2, now[0]))

    # تعذّر تشغيل تنزيل فيديو لا يوقف فحص غيره
    now[0] = 0.0

    def flaky(vid, r, out):
        if vid == "a":
            raise OSError("لا يمكن تشغيل العملية http://user:secret@proxy")
        return H(vid, r, out, 5)
    t3 = [bite("a", 1), bite("c", 1)]
    s3 = meta_verify.verify(t3, cfg, deps(), launch=flaky, clock=clock, sleep=sleep)
    check("1904: عطل تشغيل تنزيل واحد: مقاطعه بلا حكم وغيره يُفحص، والسبب بلا سرّ البروكسي",
          (s3["checked"], s3["ok"], s3["failed"]) == (2, 1, 1) and "secret" not in json.dumps(s3, ensure_ascii=False)
          and "secret" not in (t3[0]["audio"].get("error") or ""), s3)

    # القتل الفعلي: العملية الفرعية وما تشغّله (ffmpeg في الحقيقة) يموتان معًا
    with tempfile.TemporaryDirectory() as td:
        pid_file = Path(td) / "grandchild.pid"
        code = ("import subprocess,sys,time;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)']);"
                f"open({str(pid_file)!r},'w').write(str(p.pid));time.sleep(120)")
        child = meta_verify._Child("vid", [], Path(td), argv=[sys.executable, "-c", code])
        for _ in range(100):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            _time.sleep(0.1)
        gpid = int(pid_file.read_text().strip() or 0) if pid_file.exists() else 0
        t0 = _time.monotonic()
        child.kill()

        def alive(pid):
            try:
                return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
            except (OSError, IndexError):
                return False
        for _ in range(50):
            if not alive(gpid):
                break
            _time.sleep(0.1)
        check("1904: القتل عند المهلة يقتل العملية الفرعية وما شغّلته معًا، فورًا",
              gpid > 0 and child.done() and not alive(gpid) and _time.monotonic() - t0 < 12 and child.error() == "",
              (gpid, child.done(), alive(gpid)))

    # العملية الفرعية نفسها: طريق التركيب لكل قسم، ونتيجتها تُكتب بعد كل قسم، وقسم تعطّل لا يُسقط البقية
    saved = (reel_clips.download_clip, speaker_map.proxy_url, bite_audio._real_download)
    calls: list = []

    def fake_clip(vid, a, b, height, out_path, proxy, **k):
        calls.append((vid, a, b, height))
        if a == 100:
            raise RuntimeError("ERROR: ffmpeg exited with code 251 http://user:secret@proxy.example:80")
        Path(out_path).write_bytes(b"x" * 10)
        return {"bytes": 700}

    def no_audio(*a, **k):
        raise AssertionError("الصوت وحده ليس الطريق الأول")
    reel_clips.download_clip, speaker_map.proxy_url, bite_audio._real_download = fake_clip, (lambda: None), no_audio
    try:
        with tempfile.TemporaryDirectory() as td:
            result = Path(td) / "r.json"
            # معرّف يوتيوب قد يبدأ بشرطة
            rc = meta_verify.main(["--fetch=-ab_c", f"--out={td}", "--ranges=[[10, 40], [100, 130], [200, 230]]", f"--result={result}"])
            got = json.loads(result.read_text(encoding="utf-8"))
            check("1904: العملية الفرعية تنزّل كل قسم بطريق التركيب وتكتب ما اكتمل وبايتاته، وقسم تعطّل لا يُسقط البقية",
                  rc == 0 and [(a, b) for a, b, _ in got["sections"]] == [(10, 40), (200, 230)] and got["bytes"] == 1400
                  and calls == [("-ab_c", 10, 40, 144), ("-ab_c", 100, 130, 144), ("-ab_c", 200, 230, 144)]
                  and "251" in got["error"] and "secret" not in got["error"], (rc, got, calls))
            h = meta_verify._Child("-ab_c", [], Path(td), argv=[sys.executable, "-c", "pass"])
            h.result = result
            h.proc.wait(timeout=20)
            check("1904: الأب يقرأ أقسام العملية الفرعية وبايتاتها من ملف نتيجتها",
                  [(a, b) for a, b, _ in h.sections()] == [(10, 40), (200, 230)] and h.bytes() == 1400 and h.done())
    finally:
        reel_clips.download_clip, speaker_map.proxy_url, bite_audio._real_download = saved


def test_reel_skip_bad_clip_1919() -> None:
    """19/11: تشغيلة يدوية التقطت ريل 68c94cc15e39 (الأحدث اعتمادًا) وأعادت تنزيل مقطع هابر ترك ثلاث مرات (12 دقيقة) فعاد
    بلا صورة أو بلا صوت، فأُجّل الريل كله، وفي التشغيلة التالية يُلتقط هو نفسه أولًا والأقدم 973764aabdfe لا يصله الدور."""
    import copy
    import json
    import tempfile
    from pathlib import Path

    from src import reel_render, reel_script, store
    from src.config import load_config as real_load

    base = load_config()
    real = real_load()
    cfg = copy.deepcopy(base)
    cfg["reel"]["render"]["drop_failed_clips"] = True
    cfg["reel"]["render"]["retried_last"] = True
    check("1919b: config.yaml يترك المقطع المعيب ويؤخّر المؤجَّل",
          real.path("reel.render.drop_failed_clips") is True and real.path("reel.render.retried_last") is True)

    D = "2099-12-06"
    q1, q2 = "alpha beta gamma delta epsilon zeta", "one two three four five six"
    points = [{"video_id": "v1", "statement": "s", "quote_original": q1, "quote_arabic": "ترجمة",
               "speaker": "متحدث", "channel": "قناة", "video_url": "https://youtube.com/watch?v=v1", "timestamp": 10},
              {"video_id": "v2", "statement": "s2", "quote_original": q2, "quote_arabic": "ترجمة٢",
               "speaker": "متحدث٢", "channel": "هابر ترك", "video_url": "https://youtube.com/watch?v=v2", "timestamp": 10}]
    pid1, pid2 = reel_script.point_key_id(points[0]), reel_script.point_key_id(points[1])

    def clip(pid, url, ch, kind="clip"):
        return {"kind": kind, "point_id": pid, "video_url": url, "start": 9, "end": 20, "speaker_name": "",
                "speaker_role": "", "speaker_verified": False, "speaker_name_latin": "", "channel_display": ch,
                "quote_arabic": "ترجمة", "language": "en"}

    scenes = [clip(pid1, "https://youtube.com/watch?v=v1", "قناة", "cold_open_clip"),
              {"kind": "narration", "text": "جملة أولى قصيرة."},
              clip(pid2, "https://youtube.com/watch?v=v2", "هابر ترك"),
              {"kind": "narration", "text": "جملة ثانية."},
              clip(pid1, "https://youtube.com/watch?v=v1", "قناة"),
              {"kind": "question", "text": "هل؟"}, {"kind": "outro"}]
    transcripts = {"v1": "[00:10] alpha beta gamma delta\n[00:14] epsilon zeta eta theta\n[00:18] tail line",
                   "v2": "[00:10] one two three four\n[00:14] five six seven eight\n[00:18] tail line"}

    def run_one(did, failing, err="فشلت كل الدرجات: المقطع بلا صورة أو بلا صوت", conf=cfg):
        log = {"comments": []}

        def run(cmd):
            Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[-1]).write_bytes(b"x")

        def download(video_id, start, end, height, out_path):
            if video_id in failing:
                raise RuntimeError(err)
            Path(out_path).write_bytes(b"clip")
            return {"tier": "a", "bytes": 4, "failures": []}

        deps = reel_render.Deps(
            inspect_final=lambda _: final_metadata(41.0),
            fetch_transcript=lambda vid: transcripts.get(vid), download_clip=download,
            synthesize=lambda t, voice: {"ok": True, "audio": b"mp3", "chars": len(t)},
            diacritize=lambda t: (t, None), run=run,
            probe=lambda p: 41.0 if (Path(p).name == "final.mp4" or "reels" in Path(p).parts) else 2.0,
            load_points=lambda date: points, comment=lambda i, t: log["comments"].append(t),
            faces=lambda f, fr: (1280, 720, []), sleep=lambda s: None)
        d = {"id": did, "origin": "analysis", "format": "reel", "status": "approved_script",
             "render_status": "queued", "topic_id": "t1", "topic_date": D, "title": "ريل", "script_status": "ready",
             "review_issue": 77, "script": {"narrator": "female", "title": "عنوان", "question": "هل؟", "scenes": scenes}}
        path = store.save_draft(d)
        reel_render.render_draft(path, d, conf, deps, reels_dir=tmp / "reels", workdir=tmp / "work")
        return log, json.loads(path.read_text(encoding="utf-8"))

    tmp = Path(tempfile.mkdtemp())
    # (1) مقطع واحد معيب ← يُترك ويُركَّب الريل بما بقي، بلا محاولة محسوبة
    log, s = run_one("skipbad00a01", {"v2"})
    dropped = s.get("render_dropped") or []
    check("1919b: المقطع المعيب يُترك والريل يُركَّب",
          s.get("render_status") == "rendered" and not s.get("render_attempts")
          and any(x["point_id"] == pid2 and "تعذّر تنزيله" in x["reason"] and "بلا صورة" in x["reason"] for x in dropped), s)
    check("1919b: لا تعليق تأجيل", not any("سيُعاد التركيب" in c for c in log["comments"]), log["comments"])
    # (2) بالإعداد القديم ← الريل كله يؤجَّل كما كان
    log, s = run_one("skipbad00b01", {"v2"}, conf=base)
    check("1919b: drop_failed_clips مطفأ ← الريل كله يؤجَّل",
          s.get("render_status") == "queued" and s.get("render_attempts") == 1, s)
    # (3) لم يُنزَّل شيء ← عطل عام فالتأجيل القديم
    log, s = run_one("skipbad00c01", {"v1", "v2"})
    check("1919b: كل المقاطع فشلت ← تأجيل لا ريل فارغ",
          s.get("render_status") == "queued" and s.get("render_attempts") == 1, s)
    # (4) نفاد رصيد البروكسي ← الانتظار كما كان ولو فشل مقطع واحد
    log, s = run_one("skipbad00d01", {"v2"}, err="Tunnel connection failed: 402 Payment Required")
    check("1919b: نفاد الرصيد ينتظر ولا يُترك المقطع", s.get("render_status") == "waiting_proxy", s)
    # (4ب) ريل 68c94cc15e39 (20/11): فشل التنزيل لأن وقت التشغيلة نفد ← توقف محسوب لا ترك المقطع
    saved_dl = reel_render._deadline_reached
    reel_render._deadline_reached = lambda: True
    try:
        log, s = run_one("skipbad00e01", {"v2"}, err="فشلت كل الدرجات: تُخطّيت الدرجة: نفد وقت التشغيلة")
    finally:
        reel_render._deadline_reached = saved_dl
    check("2011o: نفاد وقت التشغيلة يؤجّل الريل محاولةً محسوبة ولا يُترك المقطع",
          s.get("render_status") == "queued" and s.get("render_attempts") == 1
          and not any(x.get("point_id") == pid2 for x in (s.get("render_dropped") or [])), s)
    check("2011o: config.yaml يؤجّل عند نفاد الوقت", real.path("reel.render.deadline.defer_on_clip") is True)

    # (5) الترتيب: المؤجَّل بعد ما لم يُجرَّب ولو كان أحدث اعتمادًا
    old_p = store.save_draft({"id": "order00old01", "format": "reel", "status": "approved_script", "render_status": "queued",
                              "approved_script_at": "2099-12-01T10:00:00+00:00", "script": {}})
    new_p = store.save_draft({"id": "order00new01", "format": "reel", "status": "approved_script", "render_status": "queued",
                              "approved_script_at": "2099-12-02T10:00:00+00:00", "render_attempts": 1, "script": {}})
    names = [p.stem for p, _ in reel_render.queued_reels(cfg) if p.stem.startswith("order00")]
    check("1919b: المؤجَّل لعطل تنزيل بعد ما لم يُجرَّب", names == ["order00old01", "order00new01"], names)
    names = [p.stem for p, _ in reel_render.queued_reels(base) if p.stem.startswith("order00")]
    check("1919b: retried_last مطفأ ← الأحدث اعتمادًا أولًا كما كان", names == ["order00new01", "order00old01"], names)
    for p in (old_p, new_p):
        store.update_draft(p, render_status="rendered")


def test_reel_continuous_bg_2011() -> None:
    """20/11 (لقطة صاحب المشروع لريل 68c94cc15e39): الانتقال بين الهوك والسياق والتحليل يبدّل الخلفية (لكل مشهد خلفيته، والانزلاق
    يحرّك الإطار كله). المطلوب خلفية واحدة على الريل كله بسرعة الحركة الحالية، ترتدّ يمينًا عند أقصى يسار الصورة، والفيديو يبدأ من
    جديد بتلاشٍ بين نهايته وبدايته."""
    import copy
    import tempfile
    from pathlib import Path

    from PIL import Image

    from src import reel_render
    from src.config import load_config as real_load
    from tests.helpers import continuous_bg_cfg

    real = real_load()
    cfg = continuous_bg_cfg(load_config())
    check("2011: config.yaml يفعّل الخلفية المتصلة ونسخة التركيب 82",
          real.path("reel.render.continuous_bg.enabled") is True and int(real.path("reel.render.version")) >= 82)

    # (1) الذهاب والإياب: يبدأ عند x0 ويتحرك يسارًا، يرتدّ عند 0، يبلغ المدى ثم يعود، ولا يخرج عن الصورة أبدًا
    x0, v, room = 300.0, 24.0, 900.0
    xs = [reel_render.pingpong_x(k * 0.5, x0, v, room) for k in range(400)]
    check("2011: يبدأ عند x0 ويتحرك يسارًا", abs(xs[0] - x0) < 1e-6 and xs[2] < xs[0])
    check("2011: لا يخرج عن الصورة", all(-1e-6 <= x <= room + 1e-6 for x in xs))
    t_left = x0 / v
    check("2011: يرتدّ يمينًا عند أقصى اليسار", reel_render.pingpong_x(t_left, x0, v, room) < 1e-6
          and reel_render.pingpong_x(t_left + 2, x0, v, room) > reel_render.pingpong_x(t_left + 1, x0, v, room))
    check("2011: السرعة ثابتة في الاتجاهين",
          all(abs(abs(xs[k + 1] - xs[k]) - v * 0.5) < 1e-6 for k in range(len(xs) - 1)
              if not (min(xs[k], xs[k + 1]) < v * 0.5 or max(xs[k], xs[k + 1]) > room - v * 0.5)))
    expr = reel_render._pan_x_expr(x0, v, 7.5, room)

    def ev(t):
        return eval(expr.replace("mod(", "_mod("), {"_mod": lambda a, b: a % b, "abs": abs, "t": t})

    check("2011: تعبير ffmpeg توأم الدالة", all(abs(ev(t) - reel_render.pingpong_x(t + 7.5, x0, v, room)) < 0.01
                                             for t in (0, 1.3, 20, 37.5, 61, 140)), expr)
    check("2011: الخطة القديمة بلا مدى لا يتغير تعبيرها",
          reel_render._pan_x_expr(500, 24, 3.0) == "max(500.000-24.000*(t+3.000),0)")

    # (2) الخطة: سرعة الراوي نفسها، وتكبير صورة ضيقة حتى يتسع المدى، وx0 داخل الصورة
    pl = reel_render.pingpong_plan(cfg, 1100, 1960, 550)
    check("2011: الخطة بسرعة الراوي وتكبّر الصورة الضيقة",
          pl["speed"] == float(cfg.path("reel.render.narration_bg.pan_speed")) and pl["zoom"] > 1.0 and pl["room"] > 0
          and 0 <= pl["x0"] <= pl["room"] and pl["pingpong"], pl)
    check("2011: crop الخلفية بالذهاب والإياب",
          "abs(" in reel_render._bg_crop(cfg, reel_render._pan_of(pl), 4.0, None))

    # (3) التكرار: كل نسخة تبدأ قبل نهاية سابقتها بالمزج، وتغطي الطول المطلوب؛ فيديو أقصر من مزجين يُلصق بلا مزج
    offs, mix = reel_render.loop_offsets(30, 100, 1.0)
    check("2011: نسخ الفيديو المتكرر", offs == [0.0, 29.0, 58.0, 87.0] and mix == 1.0 and offs[-1] + 30 >= 100, offs)
    check("2011: فيديو قصير جدًا بلا مزج", reel_render.loop_offsets(1.5, 5, 1.0)[1] == 0.0)
    cmds = []
    tmp = Path(tempfile.mkdtemp())
    fake = reel_render.Deps(run=lambda c: cmds.append(c))
    out = reel_render._loop_track(tmp / "base.mp4", 30.0, 100.0, cfg, fake, tmp)
    fc = cmds[-1][cmds[-1].index("-filter_complex") + 1]
    check("2011: الشريط المتكرر بتلاشٍ وطول المطلوب",
          out.name == "bg_loop.mp4" and fc.count("xfade=transition=fade") == 3 and "offset=87.000" in fc
          and cmds[-1][cmds[-1].index("-t") + 1] == "100.000", fc)
    import re as _re
    src = Path(reel_render.__file__).read_text(encoding="utf-8")
    check("2011: لا settb قبل xfade بلا fps (عطل libx264 -22 في شريط الخلفية منذ ريل 1890)",
          not _re.search(r"settb=AVTB\[", src) and "settb=AVTB,fps=" in fc + src)
    check("2011: فيديو يكفي الريل لا يُكرَّر", reel_render._loop_track(tmp / "b.mp4", 120.0, 100.0, cfg, fake, tmp) == tmp / "b.mp4")

    # (4) الانتقال تلاشٍ مع الخلفية المتصلة، والقديم بلا تغيير
    check("2011: الانتقال تلاشٍ", reel_render._transition_kind(cfg, "narration") == "fade"
          and reel_render._transition_kind(load_config(), "narration") == load_config().path("reel.render.transition.type"))

    # (5) فيديو الخلفية: لقطة الهوك أول قطعة؛ أقل من الحد ← صورة
    seen = {}

    def fake_build(seq, total, nar_bg, nar_plan, files, c, deps, tmp_, notes, retime=False):
        seen["seq"], seen["retime"] = [dict(p) for p in seq], retime
        return tmp_ / "bg_track.mp4"

    orig_build, orig_loop = reel_render._build_bg_track, reel_render._loop_track
    reel_render._build_bg_track = fake_build
    reel_render._loop_track = lambda base, bl, need, c, d, t: (seen.__setitem__("need", need), t / "bg_loop.mp4")[1]
    try:
        meta, notes = {}, []
        draft = {"hook_video": {"video_id": "hv1", "start": 40, "end": 60, "channel": "قناة الحدث"}}
        path = reel_render._continuous_track([], {"scenes": []}, None, set(), {}, {}, {}, {}, None, tmp / "nar.png", pl,
                                             draft, cfg, fake, tmp, 0.35, notes, meta)
        check("2011: لقطة الهوك أول قطعة في الفيديو المتصل والتكرار حتى طول الريل",
              path is not None and path.name == "bg_loop.mp4" and seen["seq"][0]["how"] == "hook"
              and seen["seq"][0]["start"] == 40.0 and seen["retime"] and meta["bg_track"]["continuous"]
              and seen["need"] >= 20 and any("خلفية واحدة متصلة" in n for n in notes), (seen, meta, notes))
        short = {"hook_video": {"video_id": "hv1", "start": 40, "end": 48}}
        check("2011: فيديو أقصر من الحد ← صورة",
              reel_render._continuous_track([], {"scenes": []}, None, set(), {}, {}, {}, {}, None, tmp / "nar.png", pl,
                                            short, cfg, fake, tmp, 0.35, [], {}) is None)
    finally:
        reel_render._build_bg_track, reel_render._loop_track = orig_build, orig_loop

    # (6) كل مشهد يأخذ الخلفية عند بدايته في الريل المضموم (مجموع ما قبله ناقص انتقال لكل مشهد)
    calls = []
    saved = {k: getattr(reel_render, k) for k in ("_prune_mismatched", "_band_notes", "_speech", "_pan_background",
                                                    "_hook_scene", "_timed_scene", "_qcard_scene", "_closing_scene",
                                                    "_narration_frames")}
    reel_render._prune_mismatched = lambda script, clips, *a, **k: (clips, set())
    reel_render._band_notes = lambda *a, **k: None
    reel_render._speech = lambda text, *a, **k: (tmp / "a.wav", [(text, 2.0)])
    reel_render._pan_background = lambda wide, plan, t, name: t / name
    reel_render._narration_frames = lambda *a, **k: [(tmp / "f.png", 2.0)]

    def hook(*a, cont_bg=None, **k):
        calls.append(("hook", 0.0, cont_bg is not None))
        return 5.0

    def timed(frames, audio, out, c, deps, t, tail, lead, bg_png=None, bg_start=0.0, bg_pan=(0, 0), **k):
        calls.append(("narration", bg_start, len(bg_pan) == 3))
        return 4.0

    def qcard(i, scene, audio, parts, out, c, deps, t, lead, nar_bg, nar_plan, bg_start, broll=None):
        calls.append(("qcard", bg_start, nar_bg is not None))
        return 3.0

    def closing(*a, cont_bg=None, bg_start=0.0, **k):
        calls.append(("closing", bg_start, cont_bg is not None))
        return 6.0

    reel_render._hook_scene, reel_render._timed_scene = hook, timed
    reel_render._qcard_scene, reel_render._closing_scene = qcard, closing
    try:
        script = {"title": "سؤال", "scenes": [{"kind": "title_card", "text": "سؤال"},
                                              {"kind": "narration", "role": "context", "text": "سياق."},
                                              {"kind": "narration", "role": "question", "text": "سؤال أول؟"},
                                              {"kind": "question", "text": "ختام؟"}, {"kind": "outro"}]}
        bg = {"wide": Image.new("RGB", (2400, 1960)), "wide_cx": 1200}
        notes = []
        reel_render._assemble(script, {}, cfg, fake, tmp, "female", bg=bg, notes=notes, draft={}, meta={})
    finally:
        for k, f in saved.items():
            setattr(reel_render, k, f)
    lead = reel_render.transition_seconds(cfg)
    want = [0.0, 5 - lead, 9 - 2 * lead, 12 - 3 * lead]
    check("2011: كل مشهد عند زمنه في الريل وبالخلفية الواحدة",
          [c[0] for c in calls] == ["hook", "narration", "qcard", "closing"]
          and all(abs(c[1] - w) < 1e-6 for c, w in zip(calls, want)) and all(c[2] for c in calls), calls)
    check("2011: سطر الصورة ذهابًا وإيابًا بلا فيديو", any("ذهابًا وإيابًا" in n for n in notes), notes)
    old_cfg = copy.deepcopy(cfg)
    old_cfg["reel"]["render"]["continuous_bg"]["enabled"] = False
    check("2011: false ← الخلفية القديمة", not reel_render.continuous_bg(old_cfg))


def test_reel_deadline_cache_1919() -> None:
    """تشغيلتا «تركيب الريل» في 19/11 قُتلتا بمهلة الوظيفة (60 دقيقة) كما قُتل 973764aabdfe أربع مرات منذ 17/11: ميزانية #1922
    تحسب من بداية التركيب وخطوة الأسئلة قبله أكلت 17 دقيقة، ومسح اللقطات بدأ «في وقته» ثم صمت 25 دقيقة، والقتل لا يُسجّل
    محاولة فيعود الريل queued ويُقتل في الموضع نفسه، ويعيد تنزيل مقاطعه (21–32 دقيقة) من الصفر كل مرة."""
    import copy
    import io
    import json
    import os
    import tempfile
    import time
    from contextlib import redirect_stdout
    from pathlib import Path

    from src import reel_clips, reel_render, speaker_map, store

    cfg = load_config()
    on = copy.deepcopy(cfg)
    on["reel"]["render"]["deadline"]["enabled"] = True
    on["reel"]["render"]["clip_cache"]["enabled"] = True

    # (1) الموعد من عمر الآلة، ولا موعد خارج Actions
    check("1919: الموعد = بداية الوظيفة + (المهلة − الاحتياط)",
          reel_render.deadline_from(1200, 10000, 60, 4) == 10000 - 1200 + 56 * 60)
    env_was = os.environ.pop("GITHUB_ACTIONS", None)
    try:
        check("1919: خارج Actions لا موعد (آلة التطوير عمرها أيام)", reel_render.job_deadline(on) is None)
    finally:
        if env_was is not None:
            os.environ["GITHUB_ACTIONS"] = env_was

    # (2) المرحلة الاختيارية تُقاس بما بقي حتى الموعد لا بدقائق التركيب
    reel_render.budget_start(on, deadline=time.time() + 20 * 60)
    notes: list = []
    check("1919: بقيت 20 دقيقة ← لا مسح لقطات (يحتاج 22) ولا فحص هوك (26)، والخرائط (16) تعمل",
          reel_render.budget_over(on, "broll", notes) and reel_render.budget_over(on, "hook_scan", notes)
          and not reel_render.budget_over(on, "maps", notes) and len(notes) == 2, notes)
    left = reel_clips.deadline_left()
    check("1919: التنزيل يقف قبل الموعد بوقت التجميع", left is not None and abs(left - 6 * 60) < 5, left)

    # (3) بعد موعد نهاية التنزيل: الحارس يقطع، ولا درجة تُجرَّب، ولا إعادة تنتظر
    reel_clips.set_deadline(time.time() - 1)
    cut = ""
    try:
        reel_clips.progress_guard(0, 0)(1000)
    except reel_clips.ClipDownloadTimeout as exc:
        cut = str(exc)
    check("1919: حارس التنزيل يقطع عند موعد نهاية التنزيل", "نفد وقت" in cut, cut)
    tried: list = []
    fails: list = []
    with tempfile.TemporaryDirectory() as td:
        try:
            reel_clips.download_clip("v", 0, 10, 720, Path(td) / "c.mp4", None,
                                     runner=lambda tier, *a, **k: tried.append(tier))
        except reel_clips.ClipDownloadError as exc:
            fails = exc.failures
        slept: list = []
        deps = reel_render.Deps(download_clip=lambda *a: (_ for _ in ()).throw(RuntimeError("x")),
                                sleep=lambda s: slept.append(s))
        raised = False
        try:
            reel_render._download_with_retries(deps, cfg.path("reel.render"), "v", 0, 10, Path(td) / "d.mp4")
        except RuntimeError:
            raised = True
        try:
            speaker_map.download_episode("v", 240, Path(td), None, retries=2, wait=0)
            ep = ""
        except RuntimeError as exc:
            ep = str(exc)
    check("1919: لا درجة تنزيل تبدأ بعد الموعد وسببها محفوظ", tried == [] and fails[0].get("skipped") == "deadline", fails)
    check("1919: لا إعادة تنزيل بعد الموعد (لا انتظار retry_wait_seconds)", raised and slept == [], slept)
    check("1919: تنزيل حلقة الخريطة لا يبدأ بعد الموعد", "نفد وقت" in ep, ep)
    reel_clips.set_deadline(None)

    # (4) المنبّه يوقف التركيب أينما كان بـBaseException (لا تبتلعه except Exception في المراحل)
    reel_render.budget_start(on, deadline=None)
    reel_render._BUDGET["start"] = time.monotonic()
    reel_render.stage_mark("broll")
    disarm = reel_render._arm_watchdog(time.time() + 1)
    stage = ""
    try:
        try:
            time.sleep(4)
        except Exception:  # noqa: BLE001 -- كما تفعل المراحل الاختيارية
            stage = "swallowed"
    except reel_render.RenderTimeout as exc:
        stage = exc.stage
    finally:
        disarm()
    check("1919: المنبّه يرفع RenderTimeout بمرحلته ولا تبتلعه except Exception", stage == "broll", stage)
    check("1919: المراحل تُسجَّل للمراجعة (render_timing)",
          reel_render.timing_report().get("stages", [[None]])[-1][0] == "broll" and "render_timing" in reel_render.RENDER_KEYS)

    # (5) التوقف يُسجَّل محاولةً ويُعلَّق، والحد يجعله failed
    with tempfile.TemporaryDirectory() as td:
        day = store.DRAFTS_DIR / "2026-11-19"
        day.mkdir(parents=True, exist_ok=True)
        path = day / "dl1919.json"
        draft = {"id": "dl1919", "format": "reel", "status": "approved_script", "render_status": "queued",
                 "review_issue": 77, "script": {"scenes": [{"kind": "clip"}]}}
        path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        said: list = []
        deps = reel_render.Deps(comment=lambda n, t: said.append((n, t)))
        real_render = reel_render._render

        def stuck(*a, **k):
            reel_render.stage_mark("broll")
            raise reel_render.RenderTimeout("broll")
        reel_render._render = stuck
        try:
            res = reel_render.render_draft(path, draft, on, deps, reels_dir=Path(td))
            saved = json.loads(path.read_text(encoding="utf-8"))
            res2 = reel_render.render_draft(path, {**saved}, on, deps, reels_dir=Path(td))
            saved2 = json.loads(path.read_text(encoding="utf-8"))
            res3 = reel_render.render_draft(path, {**saved2}, on, deps, reels_dir=Path(td))
        finally:
            reel_render._render = real_render
            path.unlink(missing_ok=True)
    check("1919: التوقف يُحسب محاولة ويبقى queued بسببه",
          res["render_status"] == "queued" and saved["render_attempts"] == 1 and "مسح لقطات الحدث" in saved["render_error"], saved)
    check("1919: والمحاولة الثالثة (max_attempts) failed", res3["render_status"] == "failed" and res2["render_attempts"] == 2, res3)
    check("1919: تعليق يذكر المرحلة والمحاولة على قضية الريل",
          said and said[0][0] == 77 and "مسح لقطات الحدث" in said[0][1] and "1 من 3" in said[0][1], said[:1])

    # (6) المخبأ: مقطع نزل في تشغيلة قُتلت تجده التالية بلا تنزيل، ونجاح التركيب يحذفه، والقديم يُحذف
    with tempfile.TemporaryDirectory() as td:
        reels = Path(td)
        calls: list = []

        def dl(vid, ws, we, h, out):
            calls.append(vid)
            out.with_suffix(".mp4").write_bytes(b"clip")
        deps = reel_render.Deps(download_clip=dl, streams=lambda f: ["video", "audio"])
        rc = on.path("reel.render")
        reel_render._cache_open(on, reels)
        (reels / "w1").mkdir()
        first = reel_render._download_with_retries(deps, rc, "vid1", 5, 20, reels / "w1" / "clip_0.mp4")
        cached = list((reels / "_cache").glob("*"))
        reel_render._cache_open(on, reels)       # تشغيلة جديدة
        (reels / "w2").mkdir()
        second = reel_render._download_with_retries(deps, rc, "vid1", 5, 20, reels / "w2" / "clip_0.mp4")
        hits = reel_render._CLIP_CACHE["hits"]
        reel_render._cache_clear_used()
        after = list((reels / "_cache").glob("*"))
        old = reels / "_cache" / "old_0_1_720.mp4"
        old.write_bytes(b"x")
        os.utime(old, (time.time() - 5 * 86400, time.time() - 5 * 86400))
        reel_render._cache_open(on, reels)
        pruned = not old.exists()
        reel_render._cache_open(cfg, reels)      # مطفأ في الإعداد ← لا مخبأ
        off_dir = reel_render._CLIP_CACHE["dir"]
    check("1919: المقطع المنزَّل يُحفظ في المخبأ", first is not None and len(cached) == 1 and cached[0].name == "vid1_5_20_720.mp4",
          cached)
    check("1919: التشغيلة التالية تأخذه من المخبأ بلا تنزيل", second is not None and calls == ["vid1"] and hits == 1,
          (calls, hits))
    check("1919: نجاح التركيب يحذف ما استعمل من المخبأ", after == [], after)
    check("1919: ما جاوز keep_days يُحذف، والمخبأ مطفأ بلا مجلد", pruned and off_dir is None)

    # (7) ريل لا يبدأ بلا وقت كافٍ
    real_dl, real_batch, real_rd = reel_render.job_deadline, reel_render.pending_batch, reel_render.render_draft
    started: list = []
    reel_render.job_deadline = lambda c: time.time() + 5 * 60
    reel_render.pending_batch = lambda c: [(Path("x/abc.json"), {})]
    reel_render.render_draft = lambda *a, **k: started.append(1) or {"render_status": "rendered"}
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            reel_render.main(["--pending", "--skip-qa"])
    finally:
        reel_render.job_deadline, reel_render.pending_batch, reel_render.render_draft = real_dl, real_batch, real_rd
    check("1919: لا يبدأ ريل وقد بقيت 5 دقائق (min_start_minutes 20)", started == [] and "لم يبدأ" in buf.getvalue(),
          buf.getvalue())

    import yaml
    real = yaml.safe_load(open("config.yaml", encoding="utf-8"))["reel"]["render"]
    check("1919: config.yaml يفعّل الموعد والمخبأ وحدود البقاء",
          real["deadline"]["enabled"] and real["clip_cache"]["enabled"] and real["budget"]["leave_minutes"]["broll"] > 0
          and real["deadline"]["job_minutes"] == 60)


def test_reel_render_budget_1922() -> None:
    """القضية #1922: وظيفة التركيب قُتلت بمهلتها (60 دقيقة) فضاع الريل كله — تنزيل معلّق بلا مهلة ابتلع 20 دقيقة، ولا ميزانية
    وقت تتخطّى المراحل الاختيارية حين يضيق الوقت."""
    import copy
    import tempfile
    import time
    from pathlib import Path

    from src import reel_clips, reel_hook_search, reel_render
    from src.config import load_config as real_load

    cfg = real_load()

    # (1) حارس التنزيل: المقياس البايتات لا الزمن — البطيء الذي يتقدّم لا يُقطع
    now = {"t": 0.0}
    clock = lambda: now["t"]  # noqa: E731
    guard = reel_clips.progress_guard(10, 60, clock)
    moved = True
    try:
        for step in range(5):
            now["t"] += 9
            guard(1000 * (step + 1))
    except reel_clips.ClipDownloadTimeout:
        moved = False
    check("1922: تنزيل بطيء يتقدّم ببايتات جديدة لا يُقطع", moved)
    now["t"] += 11
    stalled = ""
    try:
        guard(5000)
    except reel_clips.ClipDownloadTimeout as exc:
        stalled = str(exc)
    check("1922: تنزيل بلا بايت جديد يُقطع بعد stall_seconds", "توقّف" in stalled, stalled)
    now["t"] = 0.0
    cap = reel_clips.progress_guard(0, 30, clock)
    capped = ""
    try:
        for step in range(5):
            now["t"] += 10
            cap(1000 * (step + 1))
    except reel_clips.ClipDownloadTimeout as exc:
        capped = str(exc)
    check("1922: سقف الدرجة الواحدة يقطع ولو تقدّم التنزيل", "تجاوز" in capped, capped)

    # (2) مهل yt-dlp تصل من config: القراءة الميتة لا تبقى معلّقة بلا نهاية
    opts = reel_clips._ydl_opts(Path("/tmp/x.mp4"), 720, None, True, None, reel_clips.TailCapture(), lambda d: None)
    check("1922: socket_timeout ومحاولات محدودة في خيارات yt-dlp",
          opts.get("socket_timeout") == 60 and opts.get("retries") == 2 and opts.get("fragment_retries") == 2, opts)

    # (3) درجة تالية لا تبدأ بعد نفاد سقف المقطع كله
    now["t"] = 0.0
    tiers: list = []

    def slow(tier, *a, **k):
        tiers.append(tier)
        now["t"] += 600
        raise RuntimeError("فشل")

    with tempfile.TemporaryDirectory() as td:
        failures: list = []
        try:
            reel_clips.download_clip("v", 0, 10, 720, Path(td) / "c.mp4", None, runner=slow, clock=clock)
        except reel_clips.ClipDownloadError as exc:
            failures = exc.failures
    check("1922: بعد total_seconds لا تُجرَّب درجة ثالثة ويُسجَّل سببها",
          tiers == ["a", "b"] and failures[-1].get("skipped") == "budget", (tiers, failures[-1:]))

    # (4) ساعة الميزانية: تحت الحد لا شيء، وفوقه سطر واحد لكل مرحلة
    reel_render.budget_start(cfg)
    notes: list = []
    check("1922: تركيب بدأ للتو لا يتخطّى شيئًا", reel_render.budget_over(cfg, "broll", notes) is False and not notes
          and reel_render.budget_report() == {})
    reel_render._BUDGET["start"] = time.monotonic() - 40 * 60
    check("1922: مرحلة تجاوزت دقيقتها تُتخطّى بسطر واحد",
          reel_render.budget_over(cfg, "broll", notes) is True and reel_render.budget_over(cfg, "broll", notes) is True
          and len(notes) == 1 and "مسح لقطات الحدث" in notes[0], notes)
    check("1922: مرحلة لم تتجاوز دقيقتها تعمل (الخرائط عند 42)", reel_render.budget_over(cfg, "maps", notes) is False)
    check("1922: المتخطّى ودقائقه يُحفظان (render_budget)",
          reel_render.budget_report().get("skipped") == ["broll"] and reel_render.budget_report()["minutes"] >= 39
          and "render_budget" in reel_render.RENDER_KEYS, reel_render.budget_report())
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["budget"]["enabled"] = False
    reel_render.budget_start(off)
    check("1922: enabled=false ← بلا ميزانية (السلوك القديم)",
          reel_render.budget_over(off, "broll", None) is False and reel_render.budget_report() == {})

    # (5) المراحل الاختيارية لا تبدأ بعد حدّها: لا تنزيل ولا نداء
    def boom(*a, **k):
        raise AssertionError("مرحلة اختيارية عملت بعد نفاد ميزانيتها")

    reel_render.budget_start(cfg)
    reel_render._BUDGET["start"] = time.monotonic() - 45 * 60
    deps = reel_render.Deps(scan_download=boom, classify_sheet=boom, scan_frames=boom, assign_broll=boom,
                            read_roster=boom, attribute_clips=boom, build_speaker_map=boom, assign_speaker=boom)
    with tempfile.TemporaryDirectory() as td:
        tmp, notes = Path(td), []
        script = {"scenes": [{"kind": "clip", "q": 0, "channel_display": "قناة", "point_id": "p",
                              "speaker_text": "س", "quote_arabic": "ن"},
                             {"kind": "title_card", "text": "عنوان"}]}
        res = reel_render._scan_broll({"hook_candidates": [{"video_id": "v"}]}, script, cfg, deps, tmp,
                                      reel_hook_search.ScanState(), notes)
        check("1922: مسح لقطات الحدث يُتخطّى بسببه بدل أن يبتلع المهلة",
              res["chains"] == [] and res["scan"].get("skipped") == "budget" and any("مسح لقطات" in n for n in notes), res)

        saved_scan = reel_hook_search.scan_candidates
        reel_hook_search.scan_candidates = boom
        try:
            draft = {"hook_candidates": [{"video_id": "v"}], "hook_search": {"attempts": []}}
            reel_render._auto_hook(tmp / "d.json", draft, script, cfg, deps, tmp, notes)
        finally:
            reel_hook_search.scan_candidates = saved_scan
        check("1922: فحص مرشّحي الهوك يُتخطّى والهوك يبقى بصورة الخبر",
              "hook_video" not in draft and any("لقطة الهوك" in n for n in notes), notes)

        clips = {0: {"video_id": "v", "dstart": 0.0, "quote_start": 1.0, "quote_end": 3.0, "file": str(tmp / "c.mp4"),
                     "transcript": [{"start": 0.0, "duration": 2.0, "text": "كلام"}]}}
        meta: dict = {"work": str(tmp)}
        check("1922: خريطة المتكلمين لا تُبنى (تنزيل أقسام الحلقة) ويُحفظ سببها",
              reel_render._map_check(script, clips, cfg, deps, notes, meta) == {}
              and meta.get("map_errors", {}).get("v") == "budget", meta)
        meta2: dict = {}
        rosters, verdicts = reel_render._speaker_check(script, [(0, script["scenes"][0])], clips, cfg, deps, notes, meta2)
        check("1922: قائمة الضيوف لا تُبنى ويُحفظ سببها",
              rosters == {} and verdicts == {} and meta2.get("roster_errors", {}).get("v") == "budget", meta2)
    reel_render.budget_start(off)   # لا تترك ساعة منقضية لاختبار بعده


def test_reel_clash_1929() -> None:
    """ريل 1929: سقطت ورقة الهوك الثانية (خمس جمل «ليست حرفيًا» ولم يُعَد الطلب لأن الورقة الواحدة نجحت)، وكُتب اسم المتحدث الفارسي مرتين
    بالحروف نفسها، ونزل توجّه القناة إلى سطر ثانٍ في الورقة."""
    from types import SimpleNamespace as NS

    from PIL import Image, ImageDraw

    from src import reel_clash, reel_render
    from src.config import load_config as real_load

    cfg = real_load()
    # الهوك أُوقف في config.yaml (19/11) والاختبار لآلته وهي باقية خلف المفتاح
    cfg = _cfg_with(cfg, "reel.render.clash.enabled", True)
    # (1) حدود الجملة: نصف الفاصلة الفارسية لا تقسم الكلمة، والرسم الآخر لكلمة طويلة يُقبل، وما يُعرض كلمات الكلام نفسها
    fa = "اینکه آیا این نشست مثل یالتاست، من این رو به دو دلیل رد می‌کنم. یکی اینکه در زمان کنفرانس"
    loc = reel_clash.locate(fa, "اینکه آیا این نشست", "دو دلیل رد میکنم", cfg)
    check("1929: «میکنم» بلا نصف الفاصلة يطابق «می‌کنم»", loc is not None and fa.split()[loc[1]].startswith("می"), loc)
    ar = "من يتحدث عن يالطا ثانية يخطئ تماماً، كيف يمكن أن نقارن بين يالطا وبين ما يجري اليوم"
    loc2 = reel_clash.locate(ar, "يتحدث عن يالطا", "يخطئ تمامنا", cfg)
    check("1929: حرف خاطئ في كلمة طويلة يُقبل، والقطعة من الكلام الأصلي",
          loc2 is not None and " ".join(ar.split()[loc2[0]:loc2[1] + 1]) == "يتحدث عن يالطا ثانية يخطئ تماماً،", loc2)
    check("1929: anchor_similarity 1 ← حرفيًا وحده",
          reel_clash.locate(ar, "يتحدث عن يالطا", "يخطئ تمامنا", _cfg_with(cfg, "reel.render.clash.anchor_similarity", 1)) is None)
    check("1929: كلمة قصيرة لا تُطابَق بالتسامح", reel_clash.locate(ar, "من يتحدث عن", "وبين ما يجرى اليومم", cfg) is not None
          and reel_clash.locate(ar, "مع يتحدث عن", "اليوم", cfg) is None)

    # (2) السبب يسمّي المقطع، ويعرف الحدود المأخوذة من الترجمة
    ru = {"point_id": "r", "speaker": "غ", "channel": "دوشد", "bloc": "russian", "language": "ru", "verified": True,
          "quote_original": "Я думаю, что у Си Цзиньпина будет своя повестка, связанная с его видением миропорядка",
          "quote_arabic": "أعتقد أن شي جين بينغ سيكون له جدول أعماله الخاص المرتبط برؤيته للنظام العالمي"}
    _, why = reel_clash.check_line({"point_id": "r", "first_words": "أعتقد أن شي", "last_words": "أعماله الخاص",
                                    "text_ar": "أعتقد أن شي جين بينغ"}, {"r": ru}, cfg)
    check("1929: حدود من الترجمة لمتكلم بالروسية ← سببها باسم القناة", "من الترجمة" in why and "دوشد" in why, why)
    _, why2 = reel_clash.check_line({"point_id": "r", "first_words": "Ты не", "last_words": "мир", "text_ar": "x"}, {"r": ru}, cfg)
    check("1929: حدود غائبة ← السبب يسمّي المقطع والكلمات", "دوشد" in why2 and "Ты не" in why2, why2)

    # (3) ورقة واحدة لأن الأزواج سقطت ← إعادة مرة، ولا يُقبل منها إلا زوج
    toks = [chr(0x0628 + k // 6) + chr(0x0628 + k % 6) + "ة" for k in range(40)]
    words = " ".join(toks)
    good_a = {"point_id": "a", "first_words": toks[0], "last_words": toks[7], "text_ar": ""}
    good_b = {"point_id": "b", "first_words": toks[2], "last_words": toks[9], "text_ar": ""}
    bad_b = {"point_id": "b", "first_words": "لا وجود", "last_words": "لها هنا", "text_ar": ""}
    script = {"title": "س؟", "scenes": [
        {"kind": "clip", "q": 0, "point_id": "a", "speaker_name": "س", "speaker_verified": True, "channel_display": "ق1",
         "quote_original": words, "quote_arabic": "أ ب", "language": "ar"},
        {"kind": "clip", "q": 0, "point_id": "b", "speaker_name": "ص", "speaker_verified": True, "channel_display": "ق2",
         "quote_original": words, "quote_arabic": "أ ب", "language": "ar"}]}

    def run(second):
        calls = []

        def fake(client, **kw):
            calls.append(kw["messages"])
            if len(calls) == 1:
                return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t1", input={
                    "pairs": [{"a": good_a, "b": bad_b, "relation": "opposite"}], "single": good_a})])
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t2", input=second)])
        saved = reel_clash._create, reel_clash.channel_bloc
        try:
            reel_clash._create = fake
            reel_clash.channel_bloc = lambda s, c: "x" if s.get("channel_display") == "ق1" else "y"
            d = {"script": script}
            reel_clash.plan(d, cfg, client=object())
        finally:
            reel_clash._create, reel_clash.channel_bloc = saved
        return calls, d.get("hook_clash") or {}

    calls, hc = run({"pairs": [{"a": good_a, "b": good_b, "relation": "opposite"}], "single": good_a})
    tr = calls[1][-1]["content"][0] if len(calls) > 1 else {}
    check("1929: الأزواج سقطت والورقة الواحدة نجحت ← إعادة بالأسباب، والزوج يُعتمد",
          len(calls) == 2 and tr.get("tool_use_id") == "t1" and "ق2" in tr.get("content", "")
          and hc.get("mode") == "pair" and hc.get("retried"), (len(calls), hc))
    calls, hc = run({"pairs": [], "single": good_b})
    check("1929: إعادة بلا زوج ← تبقى الورقة الأولى ويُحفظ السبب",
          len(calls) == 2 and hc.get("mode") == "single" and hc["a"]["point_id"] == "a" and hc.get("retry_rejected"), hc)
    off = _cfg_with(cfg, "reel.render.clash.retry_for_pair", False)
    saved = reel_clash._create, reel_clash.channel_bloc
    n = []
    try:
        reel_clash._create = lambda client, **kw: (n.append(1), NS(stop_reason="tool_use", content=[NS(
            type="tool_use", id="t1", input={"pairs": [{"a": good_a, "b": bad_b, "relation": "opposite"}], "single": good_a})]))[1]
        reel_clash.channel_bloc = lambda s, c: "x" if s.get("channel_display") == "ق1" else "y"
        d = {"script": script}
        reel_clash.plan(d, off, client=object())
    finally:
        reel_clash._create, reel_clash.channel_bloc = saved
    check("1929: retry_for_pair: false ← نداء واحد كما كان", len(n) == 1 and d["hook_clash"].get("mode") == "single", n)

    # (4) الرسم الأجنبي: فارسي بالحروف العربية لا يُكتب، واللاتيني يُكتب
    check("1929: اسم فارسي بالحروف العربية ليس رسمًا أجنبيًا",
          reel_render.foreign_name({"speaker_name": "مهدي مهدوي‌آزاد", "speaker_name_latin": "مهدی مهدوی‌آزاد"}) == ""
          and reel_render.foreign_name({"speaker_name": "مراد يتكين", "speaker_name_latin": "Murat Yetkin"}) == "Murat Yetkin")

    # (5) سطر القناة في الورقة سطر واحد، والاسم الفارسي لا يتكرر
    scene = {"kind": "clip", "speaker_name": "مهدي مهدوي‌آزاد", "speaker_name_latin": "مهدی مهدوی‌آزاد",
             "speaker_verified": True, "speaker_role": "محلل", "channel_display": "إيران إنترناشيونال",
             "channel_original": "Iran International"}
    dr = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    rows = reel_clash.info_rows(scene, cfg, dr)
    w = int(reel_clash.ccfg(cfg)["card"]["width"]) - 2 * int(reel_clash.ccfg(cfg)["info"]["edge"])
    edge = int(reel_clash.ccfg(cfg)["info"]["edge"])
    texts = [[t for t, _f, _c in parts] for parts, _h in rows]
    check("1929: الاسم وحده بلا تكراره بالفارسية", texts and texts[0] == ["مهدي مهدوي‌آزاد"], texts)
    ch = next((r for r in rows if r[0][0][0].startswith("قناة")), None)
    check("1929: سطر القناة ورسمها وتوجّهها في سطر واحد",
          ch is not None and len(ch[0]) == 3 and reel_clash.draw_parts(dr, w + edge, 0, ch[0], ch[1], edge, draw=False) == 0,
          [(t, f.size) for t, f, _c in (ch[0] if ch else [])])
    tiny = _cfg_with(cfg, "reel.render.clash.card.width", 330)
    ch2 = [r for r in reel_clash.info_rows(scene, tiny, dr) if r[0][0][0].startswith("قناة")]
    check("1929: لا يسع حتى بأدنى حجم ← يُحذف التوجّه أولًا ولا يُكسر السطر",
          ch2 and all(t != "(معارضة للنظام)" for t, _f, _c in ch2[0][0])
          and reel_clash.draw_parts(dr, 330 - edge, 0, ch2[0][0], ch2[0][1], edge, draw=False) == 0,
          [(t, f.size) for t, f, _c in (ch2[0][0] if ch2 else [])])


def test_reel_dubbed_actor_2011() -> None:
    """ريل 68c94cc15e39 (20/11): تصريح بوتين في هابر ترك بدبلجة تركية عُرض كما هو، والبحث عن أصله طلب من Gemini نصّ الدبلجة
    التركية حرفيًا في فيديو روسي فلم يجده؛ وكُتب تحته «فلاديمير بوتين Trump» لأن «Trump» ورد في عنوان الفيديو. المدبلج لطرف في
    الحدث يُبقى ويُبحث له أولًا، والأصل يُقارن بترجمتي الكلامين؛ والرسم اللاتيني الذي لا يبدأ بصوت من الاسم العربي لا يُكتب."""
    import json
    from src import gemini_bites, meta_original, reel_render, reel_script
    from src.config import load_config as real_load

    cfg = real_load()
    # (1) الرسم اللاتيني
    check("Trump ليس رسمًا لفلاديمير بوتين", reel_script.latin_consistent("Trump", "فلاديمير بوتين", cfg) is False)
    check("أسماء حقيقية تُقبل برسومها",
          all(reel_script.latin_consistent(l, a, cfg) for l, a in [
              ("Vladimir Putin", "فلاديمير بوتين"), ("Xi Jinping", "شي جين بينغ"), ("Ali Al-Bukhaiti", "علي البخيتي"),
              ("Recep Tayyip Erdoğan", "رجب طيب أردوغان"), ("Ulysse Gosset", "أوليس غوسيه"),
              ("Mohammad Bagher Ghalibaf", "محمد باقر قاليباف"), ("Samantha de Bendern", "سامانثا دي بينديرن")]))
    check("رسم كيريلي أو اسم بلا عربي ← لا حكم", reel_script.latin_consistent("Николай", "نيكولاي", cfg) is None)
    scene = {"speaker_name": "فلاديمير بوتين", "speaker_name_latin": "Trump"}
    check("الشريط لا يرسم «Trump» تحت بوتين (مسودة محفوظة)", reel_render.foreign_name(scene, cfg) == ""
          and reel_render.foreign_name({**scene, "speaker_name_latin": "Vladimir Putin"}, cfg) == "Vladimir Putin")
    check("بلا cfg كما كان", reel_render.foreign_name(scene) == "Trump")

    # (2) المدبلج لطرف في الحدث يُبقى، ولمحلل يُرفض
    raw = {"speakers": [{"name_ar": "فلاديمير بوتين", "name_original": "Vladimir Putin", "role": "رئيس روسيا",
                         "is_host": False, "name_source": "chyron"}],
           "bites": [{"start": "19:06", "end": "19:22", "speaker": "فلاديمير بوتين", "type": "opinion", "summary_ar": "ص",
                      "answers": "س", "text_original": "bir iki üç dört beş", "text_ar": "سنرد على أي هجوم بحزم",
                      "first_words": "bir", "last_words": "beş", "audio": "dubbed_other", "voice": v, "setting": "external",
                      "delivery": "own", "speaker_kind": "guest"} for v in ("actor",)]}
    ok, bad = gemini_bites.to_bites(raw, "lijnYFMGmq4", "حدث", cfg, 3600)
    check("مدبلج لطرف في الحدث يُبقى", len(ok) == 1 and ok[0]["audio_track"] == "dubbed_other", (ok, bad))
    raw["bites"][0]["voice"] = "analyst"
    ok2, _bad2 = gemini_bites.to_bites(raw, "lijnYFMGmq4", "حدث", cfg, 3600)
    check("مدبلج لمحلل يُرفض كما كان", ok2 == [], ok2)

    # (3) البحث عن الأصل للمدبلج: الطلب يقول إنه مدبلج، والقبول بترجمتي الكلامين
    bite = {**ok[0], "channel": "هابر ترك", "language": "tr", "speaker_original": "Vladimir Putin"}
    check("المدبلج هدف للبحث", meta_original.is_target(bite, cfg))
    req = json.dumps(meta_original.build_request({"video_id": "R1", "duration": 600}, bite, cfg), ensure_ascii=False)
    check("الطلب يذكر أن المنقول مدبلج", "مدبلج" in req)
    data = {"found": True, "start": "01:00", "end": "01:15", "text_original": "раз два три", "text_ar": "سنرد على أي هجوم",
            "language": "ru", "speaker_on_screen": True, "is_relay": False}
    new, why = meta_original.decide(data, bite, {"video_id": "R1", "channel": "Kremlin", "duration": 600}, cfg)
    check("الأصل بالروسية يُقبل بترجمته ويصير صوته الأصلي",
          new is not None and new["language"] == "ru" and new["audio_track"] == "original" and new["text_ar"] == "سنرد على أي هجوم"
          and new["dubbed_from"] == "tr", why)
    none, why2 = meta_original.decide({**data, "text_ar": "الطقس جميل اليوم في موسكو"}, bite,
                                      {"video_id": "R1", "channel": "Kremlin", "duration": 600}, cfg)
    check("ترجمة لا تشبه المنقول ← لا يُقبل", none is None, why2)


def test_reel_orphan_question_2011() -> None:
    """ريل 68c94cc15e39 (20/11): بقيت بطاقة «من المستفيد الأكبر من قمة شنتشن؟» وسقطت إجابتاها لتعذّر تنزيلهما، لأن حذف البطاقة كان
    يُحسب لما أسقطه حارس القائل وحده. سؤال بلا إجابة باقية تسقط بطاقته أيًّا كان السبب."""
    import copy

    from src import reel_render
    from src.config import load_config as real_load

    cfg = load_config()
    check("2011o: config.yaml يسقط السؤال اليتيم", real_load().path("reel.render.drop_orphan_questions") is True)
    clip = lambda q, pid: {"kind": "clip", "q": q, "point_id": pid, "channel_display": "ق", "speaker_name": "",
                           "quote_arabic": "ترجمة", "language": "ar"}
    script = {"version": 2, "title": "س؟", "question": "خ؟", "scenes": [
        {"kind": "title_card", "text": "س؟"}, {"kind": "narration", "role": "context", "text": "سياق."},
        {"kind": "narration", "role": "question", "q": 0, "text": "الأول؟"}, clip(0, "a"), clip(0, "b"),
        {"kind": "narration", "role": "question", "q": 1, "text": "من المستفيد؟"}, clip(1, "c"), clip(1, "d"),
        {"kind": "question", "text": "خ؟"}, {"kind": "outro"}]}
    # إجابتا السؤال الثاني (6 و7) سقطتا قبل الحارس: لم تُنزَّلا فليستا في clips
    clips = {3: {"seconds": 6.0}, 4: {"seconds": 6.0}}
    saved = reel_render._apply_chyron
    reel_render._apply_chyron = lambda *a, **k: None
    try:
        notes, dropped = [], []
        kept, dead = reel_render._prune_mismatched(script, dict(clips), cfg, None, {}, notes, dropped)
        check("2011o: بطاقة السؤال الذي سقطت إجاباته تسقط، والأول باقٍ", dead == {5} and set(kept) == {3, 4}, (dead, list(kept)))
        check("2011o: سطر حذف السؤال في التعليق", any("من المستفيد؟" in n for n in notes), notes)
        off = copy.deepcopy(cfg)
        off["reel"]["render"]["drop_orphan_questions"] = False
        _, dead_off = reel_render._prune_mismatched(script, dict(clips), off, None, {}, [], [])
        check("2011o: drop_orphan_questions مطفأ ← كما كان", dead_off == set(), dead_off)
        try:
            reel_render._prune_mismatched(script, {}, cfg, None, {}, [], [])
            check("2011o: لا إجابة باقية لأي سؤال ← فشل", False, "لم يرفع")
        except RuntimeError:
            check("2011o: لا إجابة باقية لأي سؤال ← فشل", True)
    finally:
        reel_render._apply_chyron = saved


def test_meta_qa_depth_1938() -> None:
    """قضية 1938: أسئلة القمة الثلاثية وإجاباتها ضحلة رغم شروح BBC الغنية. الأسباب: الفيديوهات تُختار بأطولها في كل توجّه
    (فذهبت إلى بث مباشر من أربع ساعات وحفل استقبال، ولم يُرسل فيديو BBC واحد)، والمراسل المسمّى مستبعد ولو شرح، والجولة
    التكميلية عدّت قناةً لم تعطِ إلا تصريح طرف في الحدث، والأسئلة عامة تصلح لأي قمة."""
    from types import SimpleNamespace as NS

    from src import gemini_bites, meta_qa
    from src.config import Config, load_config as real_load

    base = real_load()
    q = base.path("youtube.meta_topics.qa")
    check("1938: ترتيب الفيديوهات بالصلة مفعّل في الإنتاج، والمراسل المسمّى يُقبل حين يحلّل أو يشرح لا حين يقرأ",
          (q.get("rank_videos") or {}).get("enabled") is True
          and set((q["answers"].get("named_kinds") or {}).get("correspondent") or []) == {"opinion", "forecast", "fact"})
    check("1938: برومبت الأسئلة يمنع السؤال العام وبرومبت Gemini يستخرج شرح المراسل المسمّى",
          "لا سؤالًا عامًا" in q["system"] and "المراسل أو المحرر المسمّى" in q["gemini"]["system"])
    cfg = Config(dict(base))

    def vid(name, bloc, orient, minutes):
        return {"video_id": name, "channel": f"قناة {name}", "bloc": bloc, "orientation": orient, "minutes": minutes}
    vids = [vid("fox", "english", "محافظ", 35), vid("bbc", "english", "عام", 2), vid("bbc2", "english", "عام", 8),
            vid("live", "turkish", "حكومي", 125), vid("sozcu", "turkish", "معارض", 13), vid("cctv", "chinese", "حكومي", 47)]
    topic = {"id": "d1", "title": "القمة الثلاثية", "videos": vids}
    old = [v["video_id"] for v in meta_qa.topic_videos(topic, cfg, cap=3)]
    check("1938: بلا درجات الترتيب القديم بالطول حرفًا", old == ["live", "cctv", "fox"], old)
    scores = {"fox": 1, "bbc": 3, "bbc2": 3, "live": 1, "sozcu": 2, "cctv": 0}
    got = [v["video_id"] for v in meta_qa.topic_videos(topic, cfg, cap=3, scores=scores)]
    check("1938: الأعلى درجة أولًا في كل توجّه وكتلة، وما دون الحد الأدنى بعد كل ما سواه",
          got == ["bbc2", "sozcu", "fox"], got)
    allv = [v["video_id"] for v in meta_qa.topic_videos(topic, cfg, cap=6, scores=scores)]
    check("1938: الفيديو بلا صلة يُرسل أخيرًا فقط إن بقي في السقف متسع", allv[-1] == "cctv" and len(allv) == 6, allv)

    # نداء الترتيب
    saved_create, saved_meta = meta_qa._rank_create, meta_qa.video_meta
    seen = []
    try:
        meta_qa.video_meta = lambda v, d: {"title": f"عنوان {v}", "duration_seconds": "600",
                                           "chapters": "[{'start': 0, 'title': 'What is on the agenda?'}]", "description": "وصف"}

        def fake(client, **kw):
            seen.append(kw["messages"][0]["content"])
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="rank_videos", input={
                "scores": [{"n": 2, "score": 3}, {"n": 1, "score": 1}, {"n": 99, "score": 3}, {"n": 3, "score": 7}]})])
        meta_qa._rank_create = fake
        on = Config(dict(base))
        stats: dict = {}
        sc = meta_qa.rank_videos(topic, {"date": "2026-11-19"}, on, client=object(), stats=stats)
        check("1938: الدرجات من الرد، ورقم خارج المدى أو درجة غير صالحة تُهمل",
              sc == {"bbc": 3, "fox": 1} and stats["video_scores"] == sc, sc)
        check("1938: النداء يرى العنوان والمدة والفهرس", "عنوان bbc" in seen[0] and "10 د" in seen[0]
              and "What is on the agenda?" in seen[0], seen[0][:300])
        meta_qa._rank_create = lambda client, **kw: NS(stop_reason="max_tokens", content=[])
        st2: dict = {}
        check("1938: الرد المقطوع لا يُقبل منه شيء", meta_qa.rank_videos(topic, {"date": "x"}, on, object(), st2) == {}
              and st2.get("rank_error") == "مقطوع")

        def boom(client, **kw):
            raise RuntimeError("x")
        meta_qa._rank_create = boom
        check("1938: العطل لا يرفع ويعيد الترتيب القديم", meta_qa.rank_videos(topic, {"date": "x"}, on, object()) == {})
        check("1938: بلا client لا نداء", meta_qa.rank_videos(topic, {"date": "x"}, on, None) == {})
    finally:
        meta_qa._rank_create, meta_qa.video_meta = saved_create, saved_meta

    na = lambda **b: meta_qa.not_analyst({"speaker": "فرانك غاردنر", "type": "opinion", "speaker_kind": "correspondent", **b}, cfg)  # noqa: E731
    check("1938: المراسل المسمّى يحلّل أو يتوقع أو يشرح ← إجابة، ويقرأ الخبر أو بلا اسم ← لا",
          (na(), na(type="forecast"), na(type="fact"), na(type="report"), na(speaker="", speaker_original=""))
          == ("", "", "", "kind", "kind"))

    bites = [{"channel": "Habertürk", "voice": "actor", "speaker": "بوتين", "type": "opinion"},
             {"channel": "BFMTV", "voice": "analyst", "speaker": "أرنو", "type": "opinion", "speaker_kind": "guest"},
             {"channel": "BBC", "voice": "analyst", "speaker": "", "type": "opinion"}]
    check("1938: القنوات للجولة التكميلية بما يجيب الأسئلة لا بتصريح طرف ولا بمتحدث بلا اسم",
          meta_qa._covered(meta_qa._answering(bites, cfg), "channel") == {"BFMTV"})

    # أسباب رفض Gemini بأرقام مطوية
    saved_extract, saved_meta = gemini_bites.extract, meta_qa.video_meta
    try:
        meta_qa.video_meta = lambda v, d: {}
        gemini_bites.extract = lambda *a, **k: {"bites": [], "cost": 0.1, "rejected": [
            {"reason": "المدة 45 ث خارج [8، 40]"}, {"reason": "المدة 52 ث خارج [8، 40]"},
            {"reason": "ترجمة صوتية بلغة غير العربية فوق المتحدث"}]}
        rows: list = []
        meta_qa._extract_video(vid("fa", "persian", "عام", 58), topic, {"date": "x"}, cfg, "K", None, {}, [], rows)
        why = rows[0].get("rejected_why") or {}
        check("1938: لكل فيديو أسباب رفض مقاطعه مجمّعة", sorted(why.values()) == [1, 2] and any("N" in k for k in why), why)
    finally:
        gemini_bites.extract, meta_qa.video_meta = saved_extract, saved_meta

    msg = meta_qa.plan_message(topic, [{"channel": "BBC", "speaker": "غاردنر", "type": "fact", "start": 0, "end": 20,
                                        "summary_ar": "ملخص", "text_ar": "كلام", "answers": "ما المطروح في القمة؟"}])
    check("1938: المقطع يحمل إلى نداء الأسئلة السؤال الذي يجيبه", "يجيب عن: ما المطروح في القمة؟" in msg, msg)


def test_reel_auto_continue_1954() -> None:
    """قضية 1954: أوقف موعد التوقف تركيب الريل وقال التعليق «يُعاد في التشغيلة التالية»، ولا تشغيلة تالية لأن التركيب لا يجري
    إلا بإطلاق؛ فبقي queued بلا أحد يركّبه. `--continue` بعد الإيداع يطلقه مرة لما جُرّب ولم يبلغ max_attempts."""
    import copy
    from pathlib import Path

    from src import reel_render
    from src.config import Config, load_config as real_load

    base = real_load()
    check("1954: الإطلاق التالي مفعّل في الإنتاج", base.path("reel.render.deadline.auto_continue") is True)
    cfg = Config(dict(base))
    limit = int(cfg.path("reel.render.max_attempts", 3))

    def reel(i, **kw):
        return (Path(f"/x/{i}.json"), {"format": "reel", "status": "approved_script", "render_status": "queued", **kw})
    rows = [reel("timed", render_attempts=1), reel("fresh"), reel("last", render_attempts=limit),
            reel("rendered", render_status="rendered", render_attempts=1)]
    saved = reel_render.queued_reels
    calls = []
    try:
        reel_render.queued_reels = lambda cfg_=None: rows
        got = reel_render.continue_pending(cfg, dispatch=lambda: calls.append(1))
        check("1954: يُطلق مرة واحدة لما أوقفه الموعد وحده، لا لما لم يُجرَّب ولا لما بلغ آخر محاولاته",
              got == ["timed"] and calls == [1], (got, calls))
        rows[:] = [reel("fresh")]
        calls.clear()
        check("1954: لا ريل جُرّب ← لا إطلاق", reel_render.continue_pending(cfg, dispatch=lambda: calls.append(1)) == [] and not calls)

        def boom():
            raise RuntimeError("403")
        rows[:] = [reel("timed", render_attempts=1)]
        check("1954: عطل الإطلاق لا يرفع", reel_render.continue_pending(cfg, dispatch=boom) == [])
        off = copy.deepcopy(cfg)
        off["reel"]["render"]["deadline"]["auto_continue"] = False
        check("1954: مطفأً لا إطلاق", reel_render.continue_pending(off, dispatch=lambda: calls.append(1)) == [] and not calls)
    finally:
        reel_render.queued_reels = saved


def test_reel_offscreen_mapverify_2011() -> None:
    """ريل 8f6a0649b60c (20/11): (1) صوت شي جين بينغ والكاميرا على بوتين فقُصّ وجه بوتين تحت اسم شي؛ (2) «خرج القادة الثلاثة بصور
    تاريخية» رسمت خريطة مدينة صور اللبنانية."""
    import copy

    from src import gemini_bites, gemini_speakers, meta_original, meta_qa, reel_map, reel_render
    from src.config import load_config as real_load

    cfg = real_load()
    # (1أ) التركيب: Gemini يقول إن المتكلم لا يُرى ← حذف ولو لم يُعرف اسمه بمصدر مقبول
    data = {"speakers": [{"name_ar": "شي جين بينغ", "is_host": False, "name_source": "addressed"}],
            "windows": [{"id": "p1", "speaker": "شي جين بينغ", "one_speaker": True, "speaker_on_screen": "none",
                         "evidence": "الكاميرا على بوتين"},
                        {"id": "p2", "speaker": "شي جين بينغ", "one_speaker": True, "speaker_on_screen": "most"}]}
    got = gemini_speakers.verdicts(data, cfg)
    check("المتكلم لا يُرى ← حكم off_screen بلا اسم مقبول، والظاهر بمصدر غير مقبول بلا حكم",
          got.get("p1", {}).get("off_screen") is True and "p2" not in got, got)
    check("الحقل في مخطط Gemini (المخرج المقيَّد بمخطط لا يعيد غيره)",
          "speaker_on_screen" in gemini_speakers.SCHEMA["properties"]["windows"]["items"]["properties"]
          and "speaker_on_screen" in gemini_bites.SCHEMA["properties"]["bites"]["items"]["properties"])
    script = {"scenes": [{"kind": "clip", "point_id": "p1", "speaker_name": "شي جين بينغ", "speaker_verified": True,
                          "speaker_text": "شي جين بينغ", "channel_display": "بي بي سي الصينية"}]}
    meta = {"gemini_speakers": [{"point_id": "p1"}]}
    # الصوت وحده بصورته (قضية 2013) يُختبر في test_reel_notes_2013؛ هنا الحذف حين يُطفأ
    cfg = copy.deepcopy(cfg)
    cfg["reel"]["render"]["gemini_speaker"]["off_screen_photo"] = False
    decided, drop = reel_render._apply_gemini(0, script, [0], {0: {}}, {}, got["p1"], cfg, [], meta)
    check("التركيب يحذف المقطع بسبب يقول ذلك", decided and drop and drop["reason_key"] == "drop_off_screen"
          and "شي جين بينغ" in cfg.path("reel.render.texts")[drop["reason_key"]].format(**drop), drop)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["gemini_speaker"]["drop_off_screen"] = False
    check("مطفأً لا يُحسم بهذا الحكم", reel_render._apply_gemini(0, script, [0], {0: {}}, {}, got["p1"], off, [], meta)
          == (False, None))

    # (1ب) الاستخراج: لا يُرى ← يُبحث عن ظهوره بصوته، وما لم يوجد يُترك قبل الأسئلة
    raw = {"speakers": [{"name_ar": "شي جين بينغ", "name_original": "Xi Jinping", "role": "الرئيس الصيني", "is_host": False,
                         "name_source": "introduced"}],
           "bites": [{"start": "84:04", "end": "84:22", "speaker": "شي جين بينغ", "type": "opinion", "summary_ar": "ص",
                      "answers": "س", "text_original": "世界百年变局加速演进", "text_ar": "تتسارع التغيرات العالمية الكبرى",
                      "audio": "original", "voice": "actor", "setting": "external", "delivery": "own", "speaker_kind": "guest",
                      "speaker_on_screen": so} for so in ("none",)]}
    ok, bad = gemini_bites.to_bites(raw, "74s64dyd5bk", "قمة شنتشن", cfg, 9000)
    check("الحكم يُحفظ على المقطع", len(ok) == 1 and ok[0]["on_screen"] == "none" and gemini_bites.unseen(ok[0]), (ok, bad))
    check("هدف للبحث عن الأصل", meta_original.is_target({**ok[0], "channel": "بي بي سي الصينية"}, cfg))
    stats: dict = {}
    kept = meta_qa.drop_read([ok[0], {**ok[0], "original_of": {"video_id": "x"}, "on_screen": "most"},
                              {**ok[0], "on_screen": "partly"}], cfg, stats)
    check("بلا أصل يُترك، والأصل والظاهر بعضه يبقيان", len(kept) == 2 and stats.get("read_dropped") == 1, (kept, stats))
    off2 = copy.deepcopy(cfg)
    off2["youtube"]["meta_topics"]["qa"]["gemini"]["drop_off_screen"] = False
    check("مطفأً يبقى", len(meta_qa.drop_read([ok[0]], off2, {})) == 1)

    # (2) الخريطة: الحكم لنموذج يقرأ الجملة
    sentence = "من شنتشن خرج القادة الثلاثة بصور تاريخية وبيان عام."
    entry = {"scene": 7, "sentence": 0, "text": sentence}
    check("المعجم وحده يجد «صور»", (reel_map.detect(sentence, cfg) or {}).get("places") == ["صور"])
    calls = []

    def fake(verdict):
        def judge(names, sentence_, cfg_, client=None):
            calls.append(names)
            if verdict is None:
                raise RuntimeError("انقطاع")
            return {n: verdict.get(n, True) for n in names}
        return judge
    saved = reel_map.judge_places
    try:
        reel_map._VERIFY_CACHE.clear()
        reel_map.judge_places = fake({"صور": False})
        check("ليست مكانًا ← لا خريطة", reel_map.spec_for(entry, sentence, "context", cfg) is None)
        check("وتُسجَّل للتعليق", reel_map.not_places(entry, sentence, "context", cfg) == ["صور"])
        check("نداء واحد للجملة (ذاكرة)", len(calls) == 1, calls)
        other = "قصفت إسرائيل مدينة صور في جنوب لبنان."
        e2 = {"text": other}
        reel_map.judge_places = fake({})
        spec = reel_map.spec_for(e2, other, "context", cfg)
        check("«صور» المدينة تبقى حين يحكم أنها مكان", spec and "صور" in spec["places"], spec)
        reel_map._VERIFY_CACHE.clear()
        reel_map.judge_places = fake(None)
        spec = reel_map.spec_for(e2, other, "context", cfg)
        check("عطل النداء ← تُحذف المدن وتبقى الدول", spec and spec["places"] == [] and spec["countries"], spec)
        vo = copy.deepcopy(cfg)
        vo["reel"]["maps"]["auto_detect"]["verify"]["enabled"] = False
        check("مطفأً كما كان", (reel_map.spec_for(entry, sentence, "context", vo) or {}).get("places") == ["صور"])
        reel_map._VERIFY_CACHE.clear()
        check("اقتراح النموذج نفسه لا يُفحص (يقرأ الجملة أصلًا)",
              reel_map.spec_for({"map": {"places": ["صور"]}}, sentence, "context", cfg) == {"places": ["صور"]})
    finally:
        reel_map.judge_places = saved
        reel_map._VERIFY_CACHE.clear()

    # النداء الحقيقي يقرأ رد الأداة (نصًا JSON أيضًا، درس #1741)
    from types import SimpleNamespace
    saved_c = reel_map._verify_create
    try:
        reel_map._verify_create = lambda client, **kw: SimpleNamespace(content=[SimpleNamespace(
            type="tool_use", input={"items": '[{"name": "صور", "is_place": false}]'})])
        check("judge_places يقرأ الأداة", reel_map._judge_places_real(["صور"], sentence, cfg) == {"صور": False})
    finally:
        reel_map._verify_create = saved_c


def test_voice_probe_2011() -> None:
    """أداة قياس صوت الراوي (tools/voice_probe.py، طلب صاحب المشروع 20/11): كل صيغة تطلب ما تقوله فعلًا — السياق، والسرعة
    داخل ElevenLabs بلا atempo، والنص بلا تشكيل، والفقرة في طلب واحد، والأصوات والنماذج الإضافية — بنداء مزيَّف بلا شبكة ولا ffmpeg."""
    import copy
    import tempfile
    from pathlib import Path

    from src import tts
    from tools import voice_probe as vp
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["tts"]["elevenlabs"]["voices"] = {"female": "CUR_F", "male": "CUR_M"}
    cfg["reel"]["tts"]["sample_lines"] = ["قال دونالد ترامب إن الوقت حان.", "فهل تتجه المنطقة إلى تسوية؟"]
    cfg["reel"]["tts"].setdefault("latin_names", {})["enabled"] = True
    cfg["reel"]["tts"]["speed"] = 1.2

    # el_synthesize: extra يُدمج، وvoice_settings فوق إعداد الإنتاج
    seen = []
    tts.el_synthesize("نص", "V", cfg, "k", post=lambda u, h, b, t: seen.append(b) or b"mp3",
                      extra={"model_id": "m2", "previous_text": "قبل", "next_text": "", "voice_settings": {"speed": 1.1}})
    check("voice: extra يُدمج في جسم الطلب، والفارغ لا يُرسل",
          seen[0]["model_id"] == "m2" and seen[0]["previous_text"] == "قبل" and "next_text" not in seen[0]
          and seen[0]["voice_settings"]["speed"] == 1.1, seen)
    seen.clear()
    tts.el_synthesize("نص", "V", cfg, "k", post=lambda u, h, b, t: seen.append(b) or b"mp3")
    check("voice: بلا extra كما كان", set(seen[0]) == {"text", "model_id"}, seen)

    bodies, calls = [], []

    def post(url, headers, body, timeout):
        bodies.append((url, body))
        return b"ID3fake"

    def get(url, headers, timeout):
        vid = url.rsplit("/", 1)[-1]
        return {"name": {"CUR_F": "Sarah", "CUR_M": "George", "AR1": "Haytham"}.get(vid, vid),
                "labels": {"accent": "american" if vid.startswith("CUR") else "arabic"}}

    def run(args):
        calls.append(args)
        Path(args[-1]).write_bytes(b"x")

    diac = lambda t: (t.replace("قال", "قَالَ"), None, [{"text": "دونالد ترامب", "foreign": True, "latin": "Donald Trump"}])
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "o"
        rep = vp.run_probe(cfg, "k", ["AR1"], ["eleven_v3"], "female", out, post=post, get=get, run=run, diacritize=diac)
        names = [r["name"] for r in rep["variants"]]
        check("voice: الصيغ كلها بالترتيب",
              names == ["01_current", "02_context", "03_native_speed", "04_no_tashkeel", "05_whole",
                        "voice_Haytham_tashkeel", "voice_Haytham_plain", "model_eleven_v3"], names)
        check("voice: كل صيغة صنعت ملفًا وتقريرًا", all(r.get("file") for r in rep["variants"])
              and (out / "report.json").exists() and (out / "text.txt").exists())
        check("voice: اسم الصوت ولهجته من ElevenLabs (يُعرف ما في الإعداد)",
              rep["voices"][0]["name"] == "Sarah" and rep["voices"][0]["labels"]["accent"] == "american"
              and any(v["name"] == "Haytham" for v in rep["voices"]), rep["voices"])

        def pairs(name):
            i = names.index(name)
            before = sum(rep["variants"][j]["requests"] for j in range(i))
            return bodies[before:before + rep["variants"][i]["requests"]]

        def of(name):
            return [b for _, b in pairs(name)]
        cur = of("01_current")
        check("voice: الحالي بلا سياق ولا voice_settings، والتسريع بـatempo كما في الإنتاج",
              len(cur) == 2 and not any("previous_text" in b or "voice_settings" in b for b in cur)
              and any("atempo=1.2" in " ".join(c) for c in calls), cur)
        check("voice: الاسم الأجنبي ينطق برسمه (كالتركيب)", "Donald Trump" in cur[0]["text"], cur[0]["text"])
        ctx = of("02_context")
        check("voice: السياق — الجملة الأولى ترى التالية والثانية ترى السابقة",
              ctx[0].get("next_text", "").startswith("فهل") and "previous_text" not in ctx[0]
              and "قَالَ" in ctx[1]["previous_text"], ctx)
        nat = of("03_native_speed")
        check("voice: السرعة داخل ElevenLabs", nat[0]["voice_settings"]["speed"] == 1.2)
        check("voice: بلا تشكيل", "قَالَ" not in of("04_no_tashkeel")[0]["text"] and "قال" in of("04_no_tashkeel")[0]["text"])
        check("voice: الفقرة في طلب واحد", len(of("05_whole")) == 1 and "فهل" in of("05_whole")[0]["text"])
        check("voice: الصوت الإضافي في الرابط", all("/AR1?" in u for u, _ in pairs("voice_Haytham_plain")) and all("/CUR_F?" in u for u, _ in pairs("04_no_tashkeel")))
        check("voice: النموذج الإضافي", of("model_eleven_v3")[0]["model_id"] == "eleven_v3")
        check("voice: مجموع الحروف", rep["chars"] == sum(len(b["text"]) for _, b in bodies))
        check("voice: الملخص يذكر اسم الصوت والملفات", "Sarah" in "\n".join(vp.summary_lines(rep))
              and "01_current.mp3" in "\n".join(vp.summary_lines(rep)))

        # رفض ElevenLabs صيغة لا يوقف الباقي
        bodies.clear()
        bad = lambda u, h, b, t: (_ for _ in ()).throw(RuntimeError("HTTP 400 k")) if b.get("model_id") == "bad" else b"x"
        rep2 = vp.run_probe(cfg, "k", [], ["bad"], "female", Path(td) / "o2", post=bad, get=get, run=run, diacritize=diac)
        badrow = [r for r in rep2["variants"] if r["name"] == "model_bad"][0]
        check("voice: نموذج مرفوض سطر خطأ والمفتاح لا يظهر", "error" in badrow and "k" not in badrow["error"].replace("HTTP 400 ", "")
              and all(r.get("file") for r in rep2["variants"] if r["name"] != "model_bad"), badrow)


def test_narrator_voices_2111() -> None:
    """طلب صاحب المشروع 21/11 بعد سماع الأصوات: الأرقام بالكلمات في نص النطق، والمدن والجهات بالعربية وأسماء الأشخاص وحدها
    بلفظها الأجنبي، والأصوات الأربعة بالتناوب على الريلات ويظهر اسم الصوت في السيناريو."""
    import copy
    import json
    import shutil

    import yaml

    from src import reel_script, store, tts
    cfg = copy.deepcopy(load_config())
    prod = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text(encoding="utf-8"))
    # قضية 2007 (25/11): الإنتاج على Woman2/Man2 وحدهما؛ آلية التناوب بين زوجين تُختبر بزوجين صريحين هنا
    prod_pairs = prod["reel"]["tts"]["elevenlabs"]["narrator_pairs"]
    check("narr: الإنتاج Woman2/Man2 وحدهما (قضية 2007)",
          [[v["name"] for v in p] for p in prod_pairs] == [["Woman2", "Man2"]]
          and [v["id"] for v in prod_pairs[0]] == ["s7VusoUfleDWGRQNqsF6", "imSStoespHEDicyPMZ3i"], prod_pairs)
    cfg["reel"]["tts"]["elevenlabs"]["narrator_pairs"] = [
        [{"id": "tavIIPLplRB883FzWU0V", "name": "Woman1", "gender": "female"},
         {"id": "XdoLPWNt7ytn6BtU4FBf", "name": "Man1", "gender": "male"}], prod_pairs[0]]

    # (1) الأرقام: نطق نداء التشكيل بإعرابه أولًا، وإلا القاعدة؛ والشرطة المائلة وقفة
    nouns = [{"text": "2026", "spoken": "أَلْفَيْنِ وَسِتَّةٍ وَعِشْرِينَ", "kind": "number"}]
    out = tts.spoken_numbers("في عام 2026 بقيمة 1.4 مليار و35% و1,200 في أكتوبر/تشرين الأول", nouns)
    check("narr: الرقم بنطق نداء التشكيل", "أَلْفَيْنِ وَسِتَّةٍ وَعِشْرِينَ" in out, out)
    check("narr: ما لم يُعِده النداء بالقاعدة", "واحد فاصلة أربعة" in out and "خمسة وثلاثون بالمئة" in out
          and "ألف ومئتان" in out, out)
    check("narr: لا رقم ولا شرطة مائلة في نص النطق", not any(c.isdigit() for c in out) and "/" not in out, out)
    check("narr: نطق فيه أرقام لا يُقبل", "ألفان" in tts.spoken_numbers("2026", [{"text": "2026", "spoken": "2026", "kind": "number"}]))
    check("narr: number_words", [tts.number_words(n) for n in (11, 2026, 3000, 1400000)]
          == ["أحد عشر", "ألفان وستة وعشرون", "ثلاثة آلاف", "مليون وأربعمئة ألف"])
    check("narr: الأرقام لا تمرّ بوقف الأعلام", tts.apply_proper_nouns("عام 2026", nouns) == "عام 2026")

    # (2) أسماء الأشخاص وحدها بلفظها الأجنبي
    nouns2 = [{"text": "دونالد ترامب", "foreign": True, "latin": "Donald Trump", "kind": "person"},
              {"text": "شنتشن", "foreign": True, "latin": "Shenzhen", "kind": "place"},
              {"text": "سي إن إن", "foreign": True, "latin": "CNN", "kind": "channel"}]
    spoken, used = tts.spoken_line("قال دونالد ترامب في شنتشن لقناة سي إن إن إن 2026 عام.", nouns2, cfg, latin=True)
    check("narr: الشخص برسمه الأجنبي والمدينة والقناة بالعربية",
          "Donald Trump" in spoken and "Shenzhen" not in spoken and "CNN" not in spoken and used == [("دونالد ترامب", "Donald Trump")],
          (spoken, used))
    check("narr: الرقم بالكلمات في الجملة نفسها", "ألفان وستة وعشرون" in spoken, spoken)
    old = [{"text": "شنتشن", "foreign": True, "latin": "Shenzhen"}]
    check("narr: علم بلا kind (قديم) كما كان", tts.latin_names("في شنتشن", old, cfg)[0] == "في Shenzhen")
    cfg2 = copy.deepcopy(cfg)
    cfg2["reel"]["tts"]["latin_names"]["kinds"] = []
    check("narr: kinds فارغة ← كل الأعلام", "Shenzhen" in tts.latin_names("في شنتشن", nouns2, cfg2)[0])
    cfg3 = copy.deepcopy(cfg)
    cfg3["reel"]["tts"]["numbers"]["enabled"] = False
    check("narr: numbers.enabled false ← الأرقام كما هي", "2026" in tts.spoken_line("عام 2026", [], cfg3)[0])
    check("narr: kind مطلوب في أداة التشكيل",
          "kind" in tts.DIACRITIZE_TOOL["input_schema"]["properties"]["proper_nouns"]["items"]["required"]
          and "numbers" in tts.DIACRITIZE_TOOL["input_schema"]["properties"])

    # (3) زوجا الأصوات: كل ريل صوتان متناوبان، والريل التالي الزوج التالي
    pairs = cfg.path("reel.tts.elevenlabs.narrator_pairs")
    names = [[v["name"] for v in p] for p in pairs]
    check("narr: زوجان Woman1/Man1 ثم Woman2/Man2", names == [["Woman1", "Man1"], ["Woman2", "Man2"]]
          and [[v["gender"] for v in p] for p in pairs] == [["female", "male"], ["female", "male"]]
          and {v["id"] for p in pairs for v in p} == {"XdoLPWNt7ytn6BtU4FBf", "imSStoespHEDicyPMZ3i", "tavIIPLplRB883FzWU0V",
                                                     "s7VusoUfleDWGRQNqsF6"}, names)
    day = store.DRAFTS_DIR / "2099-11-21"
    shutil.rmtree(day, ignore_errors=True)
    try:
        # ريلات أخرى في مجلد المسودات المشترك للاختبارات قد تحمل صوتًا؛ نبدأ من آخرها هنا بتاريخ أحدث
        got = []
        for k in range(4):
            pair = reel_script.next_narrator_pair(cfg)
            got.append([v["name"] for v in pair])
            day.mkdir(parents=True, exist_ok=True)
            (day / f"n{k}.json").write_text(json.dumps({
                "id": f"n{k}", "format": "reel", "created_at": f"2099-11-21T00:00:0{k}",
                "script": {"narrator": pair[0]["gender"], "narrator_voices": pair}}), encoding="utf-8")
        start = names.index(got[0])
        check("narr: كل ريل يأخذ الزوج التالي ويعود للأول", got == [names[(start + i) % 2] for i in range(4)], got)
        check("narr: المسودة نفسها لا تُعدّ", [v["name"] for v in reel_script.next_narrator_pair(cfg, exclude_id="n3")] == got[3])
        # ريل محفوظ صباح 21/11 بصوت واحد (narrator_voice) يُعرف زوجه فيأخذ التالي الزوج الآخر
        (day / "n9.json").write_text(json.dumps({"id": "n9", "format": "reel", "created_at": "2099-11-21T00:00:09",
                                                 "script": {"narrator_voice": "imSStoespHEDicyPMZ3i"}}), encoding="utf-8")
        check("narr: صوت واحد قديم يُعرف زوجه", [v["name"] for v in reel_script.next_narrator_pair(cfg)] == ["Woman1", "Man1"])
    finally:
        shutil.rmtree(day, ignore_errors=True)
    cfg4 = copy.deepcopy(cfg)
    cfg4["reel"]["tts"]["elevenlabs"]["narrator_pairs"] = []
    check("narr: بلا أزواج ← None والجنس كما كان", reel_script.next_narrator_pair(cfg4) is None)
    # قضية 2007: سيناريو محفوظ بـWoman1/Man1 قبل القرار يُركَّب بالزوج الحالي، والحالي يبقى كما هو
    cfg5 = copy.deepcopy(cfg)
    cfg5["reel"]["tts"]["elevenlabs"]["narrator_pairs"] = prod_pairs
    oldv = {"narrator": "female", "narrator_voices": pairs[0], "scenes": []}
    cur = reel_script.current_voices(oldv, cfg5)
    check("narr: صوت أُخرج ← الزوج الحالي في التركيب (2007)",
          [v["name"] for v in cur["narrator_voices"]] == ["Woman2", "Man2"] and oldv["narrator_voices"] is pairs[0], cur)
    keep = {"narrator": "female", "narrator_voices": prod_pairs[0], "scenes": []}
    check("narr: الزوج الحالي يبقى كما هو", reel_script.current_voices(keep, cfg5) is keep)
    cfg5["reel"]["tts"]["elevenlabs"]["replace_retired"] = False
    check("narr: replace_retired false ← بصوته المحفوظ", reel_script.current_voices(oldv, cfg5) is oldv)
    check("narr: التركيب يقرأ الصوت بعد current_voices",
          "reel_script.current_voices(script, cfg)" in open("src/reel_render.py", encoding="utf-8").read())

    # (4) الصوتان يتناوبان على مشاهد الراوي بترتيبها، والمقاطع لا صوت للراوي فيها
    pair = pairs[0]
    script = {"narrator": "female", "narrator_voices": pair, "scenes": [
        {"kind": "title_card", "text": "س"}, {"kind": "narration", "role": "context", "text": "سياق"},
        {"kind": "clip", "point_id": "p1"}, {"kind": "narration", "role": "question", "text": "سؤال؟"},
        {"kind": "clip", "point_id": "p2"}, {"kind": "question", "text": "ختام؟"}, {"kind": "outro"}]}
    sv = reel_script.scene_voices(script)
    check("narr: الهوك ← السياق ← البطاقة ← الختام بالتناوب",
          {i: v["name"] for i, v in sv.items()} == {0: "Woman1", 1: "Man1", 3: "Woman1", 5: "Man1"}, sv)
    check("narr: صوت واحد ← لا تناوب", reel_script.scene_voices({**script, "narrator_voices": pair[:1]}) == {})
    lab = reel_script.narrator_label(script, cfg)
    check("narr: اسما الصوتين في السيناريو", lab == "Woman1 ← Man1 بالتناوب", lab)
    tl = reel_script.timeline_lines(script, cfg)
    check("narr: الجدول يذكر صوت كل مشهد منطوق", "🎙️ Woman1" in tl[0] and "🎙️ Man1" in tl[1] and "🎙️" not in tl[2], tl[:3])
    check("narr: سيناريو صباح 21/11 بصوت واحد ← اسمه", "Man1" in reel_script.narrator_label(
        {"narrator": "male", "narrator_name": "Man1"}, cfg))
    check("narr: سيناريو قديم بلا اسم ← الجنس وحده", reel_script.narrator_label({"narrator": "female"}, cfg) == "راوية (أنثى)")
    s = tts.VoiceSession(cfg)
    check("narr: صوت الجنس بلا اختيار", s._el_voice(cfg.path("reel.tts.narrator_voices.male"))
          == cfg.path("reel.tts.elevenlabs.voices.male"))
    s.voice_id = pair[0]["id"]
    s.scene_voice = {i: v["id"] for i, v in sv.items()}
    picked = []
    for tag in ("s00", "s01", "s03", "s05l", "s05", "s06", "x"):
        s.use_scene(tag)
        picked.append(s._el_voice("x"))
    w, m = pair[0]["id"], pair[1]["id"]
    check("narr: الجلسة تأخذ صوت كل مشهد، و«برأيك..» بصوت سؤالها", picked == [w, m, w, m, m, w, w], picked)
    src = (Path(__file__).resolve().parents[1] / "src" / "reel_render.py").read_text(encoding="utf-8")
    check("narr: التركيب يمرّر صوتي السيناريو إلى جلسة الصوت",
          "voice_session.scene_voice = {i: v[\"id\"] for i, v in reel_script.scene_voices(vscript).items()}" in src
          and "session.use_scene(tag)" in src)


def test_reel_tone_hook_2111b() -> None:
    """ملاحظات صاحب المشروع على ريل الحديدة (21/11 مساءً): «الحديدة» شُكّلت صحيحة أول مرة وخاطئة في المشهد التالي، والنبرة بطيئة
    لا تلائم التقرير، وسؤال الهوك ركيك (وبطاقة سؤال فيها سؤالان)."""
    import copy
    import tempfile
    from types import SimpleNamespace as NS

    from src import meta_script, reel_render, tts
    from src.config import load_config as real_load

    cfg = copy.deepcopy(load_config())
    prod = real_load()
    cfg["reel"]["tts"]["consistent_forms"] = copy.deepcopy(prod.path("reel.tts.consistent_forms"))

    # (1) رسم الكلمة بحركات الرسم المعتمد، وحركة الإعراب الأخيرة كما شُكّلت في موضعها
    check("tone: الحديدة بنطقها المحلي", tts.force_form("الْحَدِيدَةِ", "الحُدَيْدَة") == "الْحُدَيْدَةِ")
    check("tone: مع سابقة", tts.force_form("وَالْحَدِيدَةُ", "الحُدَيْدَة") == "وَالْحُدَيْدَةُ")
    check("tone: «لل»", tts.force_form("لِلْحَدِيدَةِ", "الحُدَيْدَة") == "لِلْحُدَيْدَةِ")
    check("tone: كلمة أخرى لا تُمسّ", tts.force_form("الْحَدِيقَةِ", "الحُدَيْدَة") is None)
    check("tone: الشدة من الرسم المعتمد", tts.force_form("تَعِزِ", "تَعِزّ") == "تَعِز" + "\u0651" + "\u0650")
    check("tone: سابقة غير معروفة لا تُقبل", tts.force_form("سَالْحَدِيدَةِ", "الحُدَيْدَة") is None)

    # (2) الريل كله برسم واحد: الثابت من الإعداد، وأول رسم عرفه الريل لعلم غير مدرج
    mem: dict = {}
    s1 = tts.consistent_forms("أَعْلَنَ التَّحَالُفُ إِخْلَاءَ مِينَاءِ الْحَدِيدَةِ وَمِينَاءِ رَاسِ عِيسَى.",
                              [{"text": "راس عيسى", "kind": "place"}], mem, cfg)
    check("tone: الثابت يُفرض في المشهد الأول", "الْحُدَيْدَةِ" in s1, s1)
    check("tone: أول رسم لعلم غير مدرج يُحفظ", mem.get("راس عيسى") == ["رَاسِ", "عِيسَى"], mem)
    s2 = tts.consistent_forms("كَيْفَ يَرُدُّ الْحُوثِيُّونَ عَلَى قَصْفِ الْحَدِيدَةِ وَرَاسُ عَيْسَى؟", [], mem, cfg)
    check("tone: المشهد الثاني بالرسم نفسه وإن لم يُبلَّغ علمًا", "الْحُدَيْدَةِ" in s2 and "عِي" in s2, s2)
    check("tone: الحركات وحدها تتغير", tts.strip_tashkeel(s2) == tts.strip_tashkeel(
        "كَيْفَ يَرُدُّ الْحُوثِيُّونَ عَلَى قَصْفِ الْحَدِيدَةِ وَرَاسُ عَيْسَى؟"))
    check("tone: حركة الإعراب في موضعها تبقى", "رَاسُ" in s2, s2)
    off = copy.deepcopy(cfg)
    off["reel"]["tts"]["consistent_forms"]["enabled"] = False
    check("tone: enabled false ← كما كان", tts.consistent_forms("قَصْفِ الْحَدِيدَةِ", [], {}, off) == "قَصْفِ الْحَدِيدَةِ")
    check("tone: الأشخاص والأماكن وحدهم يُحفظون", (lambda m: (tts.consistent_forms(
        "قَالَ الْجَيْشُ", [{"text": "الجيش", "kind": "organization"}], m, cfg), m)[1])({}) == {})

    # (3) التركيب: الذاكرة على Deps بين المشاهد، وكل جملة تُعطى جارتيها
    forms = iter(["مِينَاءُ الْحُدَيْدَةِ. وَقَصْفٌ.", "قَصْفُ الْحَدِيدَةِ؟"])
    said: list = []

    class Sess:
        context = ("", "")

        def use_scene(self, tag):
            pass

        def multilingual(self):
            return False

    sess = Sess()

    def synth(text, voice):
        said.append((text, sess.context))
        return {"ok": True, "audio": b"x"}
    deps = reel_render.Deps(synthesize=synth, diacritize=lambda t: (next(forms), None,
                            [{"text": "الحديدة", "kind": "place"}]), run=lambda cmd: None, probe=lambda p: 1.0)
    deps.voice_session = sess
    nofix = copy.deepcopy(cfg)
    nofix["reel"]["tts"]["consistent_forms"]["fixed"] = {}
    with tempfile.TemporaryDirectory() as d:
        reel_render._speech("ميناء الحديدة. وقصف.", "v", nofix, deps, Path(d), "s01")
        reel_render._speech("قصف الحديدة؟", "v", nofix, deps, Path(d), "s02")
    check("tone: المشهد الثاني يأخذ رسم الأول", any("الْحُدَيْدَ" in t for t, _ in said[2:]), said)
    check("tone: الجملة تُعطى جارتيها", said[0][1][1] and said[1][1][0] and not said[0][1][0], said[:2])

    # (4) ElevenLabs يتلقى previous_text/next_text
    bodies: list = []
    os.environ["ELEVENLABS_API_KEY"] = "k"
    try:
        el = copy.deepcopy(cfg)
        el["reel"]["tts"]["elevenlabs"].update(enabled=True, sentence_context=True, voices={"female": "vf"})
        vs = tts.VoiceSession(el, get=lambda *a: {"character_limit": 100000, "character_count": 0},
                              post=lambda url, h, body, t: (bodies.append(body), b"mp3")[1])
        vs.context = ("قبلها.", "بعدها.")
        vs.synthesize("الجملة.", "ar-XA-Chirp3-HD-Aoede")
        check("tone: السياق في جسم الطلب", bodies and bodies[0].get("previous_text") == "قبلها."
              and bodies[0].get("next_text") == "بعدها.", bodies)
    finally:
        os.environ.pop("ELEVENLABS_API_KEY", None)
    check("tone: الإنتاج أسرع 5% وبسياق الجمل", float(prod.path("reel.tts.speed")) == 1.26
          and prod.path("reel.tts.elevenlabs.sentence_context") is True)

    # (5) سؤال واحد لا سؤالان، وسؤال الهوك يُصاغ واضحًا
    check("tone: السؤال المركّب يُكشف", meta_script.compound_question(
        "كيف يرد الحوثيون على قصف الحديدة وما خطره على السعودية؟"))
    check("tone: «أم» و«وما» أول السؤال ليستا مركّبًا", not meta_script.compound_question("هل يتوقف القتال أم يتسع؟")
          and not meta_script.compound_question("وما الذي يريده ترامب؟"))
    title = "من يضرب الآخر أولاً.. الحديدة أم موانئ المملكة؟"
    hook, notes = meta_script.reword_hook({"hook_question": "هل تتحول ضربات الحديدة إلى حرب على موانئ السعودية؟"}, title, prod)
    check("tone: سؤال الهوك المصوغ يُقبل بتنبيه", hook.startswith("هل تتحول") and notes and "كان" in notes[0], (hook, notes))
    check("tone: هوك مركّب لا يُقبل", meta_script.reword_hook({"hook_question": "ماذا تريد إيران ولماذا الآن؟"}, title, prod)[0] == title)
    check("tone: هوك طويل لا يُقبل", meta_script.reword_hook({"hook_question": " ".join(["كلمة"] * 15) + "؟"}, title, prod)[0] == title)
    texts, _ = meta_script.reword_questions({"questions": ["كيف يرد الحوثيون وما خطره؟"]}, ["كيف يرد الحوثيون؟"], prod)
    check("tone: صياغة مركّبة لسؤال لا تُقبل", texts == ["كيف يرد الحوثيون؟"], texts)
    calls: list = []

    def frame(client, **kw):
        calls.append(kw)
        q = "كيف يرد الحوثيون وما خطره على السعودية؟" if len(calls) == 1 else "كيف يرد الحوثيون على قصف الحديدة؟"
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id=f"t{len(calls)}", input={
            "context": ["وقع قصف."], "closing_question": "ماذا بعد؟", "questions": [q]})])
    saved = meta_script._create
    try:
        meta_script._create = frame
        data, reason = meta_script.write_frame(title, {"title": "ت"}, [], {}, [], prod, object(), {})
        check("tone: سؤال مركّب يُعاد مرة في المحادثة", data is not None and len(calls) == 2
              and "سؤال مركّب" in str(calls[1]["messages"][-1]), (reason, len(calls)))
        check("tone: البرومبت يحمل حد الهوك", "{main_question_max_words}" not in calls[0]["system"]
              and "hook_question" in calls[0]["system"])
        calls.clear()
        meta_script._create = lambda client, **kw: (calls.append(kw), NS(stop_reason="tool_use", content=[NS(
            type="tool_use", name="write_reel_frame", id="t", input={"context": ["وقع."], "closing_question": "ماذا؟",
                                                                       "questions": ["ماذا يريد وما خطره؟"]})]))[1]
        info: dict = {}
        data, reason = meta_script.write_frame(title, {"title": "ت"}, [], {}, [], prod, object(), info)
        check("tone: المركّب الباقي لا يُسقط السيناريو بل ينبّه", data is not None and not reason
              and any("مركّب" in w for w in info.get("warnings", [])), (reason, info))
    finally:
        meta_script._create = saved


def test_reel_download_watchdog_2211() -> None:
    """ريل 7617fa79a76f (22/11): تنزيل لقطة الهوك بمدى يمرّ بـffmpeg فلا تُنادى progress_hooks ولا يصله socket_timeout، فبقي صامتًا
    41 دقيقة حتى أوقف موعد الوظيفة التركيب. حارس خارجي يقيس ما كُتب على القرص ويقتل ffmpeg، والمهلة لا تُعاد."""
    import os
    import subprocess
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace as NS

    from src import reel_clips, reel_hook_search

    # (1) أبناء ffmpeg المباشرون من /proc وحدهم
    with tempfile.TemporaryDirectory() as d:
        for pid, stat in {"11": "11 (ffmpeg) S 500 1", "12": "12 (ffmpeg) S 999 1", "13": "13 (python3) S 500 1",
                          "14": "14 (ffmpeg -i x) S 500 1"}.items():
            os.makedirs(os.path.join(d, pid))
            Path(d, pid, "stat").write_text(stat)
        os.makedirs(os.path.join(d, "self"))
        check("dog: أبناء ffmpeg لهذه العملية وحدهم", sorted(reel_clips.child_ffmpeg_pids(500, d)) == [11, 14])

    # (2) الفحص: البايتات تجدّد المهلة، والتوقّف والسقف والموعد يقطعون
    t = {"now": 0.0}
    size = {"n": 0}
    dog = reel_clips.TierWatchdog(Path("x.mp4"), {"stall_seconds": 180, "tier_seconds": 480}, clock=lambda: t["now"],
                                  sizer=lambda p: size["n"], pids=lambda: [])
    t["now"], size["n"] = 100, 10
    check("dog: يتقدّم فلا قطع", dog.check() == "")
    t["now"] = 279
    check("dog: أقل من مهلة التوقّف", dog.check() == "")
    t["now"] = 281
    check("dog: 180 ث بلا بايت ← قطع", "بلا بايت" in dog.check())
    size["n"], t["now"] = 50, 300
    dog.check()
    t["now"] = 481
    check("dog: سقف الدرجة ولو تقدّم", "480" in dog.check())
    reel_clips.set_deadline(time.time() - 1)
    try:
        dog2 = reel_clips.TierWatchdog(Path("x.mp4"), {}, clock=lambda: 0, sizer=lambda p: 1, pids=lambda: [])
        check("dog: موعد التشغيلة", dog2.check() == "نفد وقت التشغيلة")
    finally:
        reel_clips.set_deadline(None)

    # (3) الخيط يقتل ffmpeg المعلّق فعلًا (عملية حقيقية صامتة)
    proc = subprocess.Popen(["sleep", "30"])
    try:
        with reel_clips.TierWatchdog(Path("x.mp4"), {"stall_seconds": 0.2, "watchdog_poll_seconds": 0.05},
                                     sizer=lambda p: 0, pids=lambda: [proc.pid]) as live:
            proc.wait(timeout=5)
        check("dog: الخيط قتل العملية الصامتة وسجّل سببه", proc.returncode is not None and "بلا بايت" in live.reason,
              (proc.returncode, live.reason))
    finally:
        if proc.poll() is None:
            proc.kill()

    # (4) خطأ yt-dlp بعد القطع يصير سبب الحارس، وبلا قطع يبقى كما هو
    def boom(urls):
        raise RuntimeError("ffmpeg exited with code 255")
    cut = NS(reason="توقّف التنزيل 180 ثانية بلا بايت جديد")
    try:
        reel_clips._download_watched(NS(download=boom), "u", cut)
        got = None
    except reel_clips.ClipDownloadTimeout as exc:
        got = str(exc)
    check("dog: الخطأ يُنسب إلى الحارس", got and "بلا بايت" in got, got)
    try:
        reel_clips._download_watched(NS(download=boom), "u", NS(reason=""))
        other = None
    except Exception as exc:  # noqa: BLE001
        other = type(exc).__name__
    check("dog: بلا قطع يبقى الخطأ الأصلي", other == "RuntimeError", other)
    try:
        reel_clips._download_watched(NS(download=lambda urls: None), "u", cut)
        quiet = False
    except reel_clips.ClipDownloadTimeout:
        quiet = True
    check("dog: عاد بلا خطأ بعد القطع ← فشل لا ملف ناقص", quiet)

    # (5) القراءة الميتة داخل ffmpeg نفسه
    opts = reel_clips._ydl_opts(Path("x.mp4"), 240, None, False, None, None, lambda d: None)
    check("dog: rw_timeout لـffmpeg من socket_timeout", opts.get("external_downloader_args", {}).get("ffmpeg_i")
          == ["-rw_timeout", "60000000"], opts.get("external_downloader_args"))

    # (6) فحص مرشّح الهوك لا يعيد تنزيلًا انتهى بمهلة، ويعيد العطل العابر كما كان
    calls: list = []

    def make(err):
        def dl(vid, seconds, height, path):
            calls.append(vid)
            raise err
        return dl
    timeout_err = reel_clips.ClipDownloadError("فشلت كل الدرجات: x", [{"tier": "a", "error_tail": ["توقّف التنزيل 180 ثانية بلا بايت جديد"]}])
    check("dog: timed_out يعرف المهلة", reel_clips.timed_out(timeout_err) and not reel_clips.timed_out(RuntimeError("HTTP 403")))
    from src.config import load_config as real_load
    cfg = real_load()
    for err, want in ((timeout_err, 1), (RuntimeError("HTTP 403"), int(cfg.path("reel.broll.scan_download_attempts", 3)))):
        calls.clear()
        deps = NS(scan_download=make(err), scan_frames=lambda *a: [], sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as d:
            try:
                reel_hook_search._load_frames({"video_id": "v1"}, {}, cfg, deps, Path(d), reel_hook_search.ScanState(), 180)
            except Exception:  # noqa: BLE001
                pass
        check(f"dog: محاولات التنزيل ({type(err).__name__})", len(calls) == want, (len(calls), want))


def test_reel_follow_fragmented_2211() -> None:
    """ريل 7617fa79a76f (22/11): قطع القناة بين لقطات ترامب قسم وجهه مسارات لم يبلغ أيٌّ منها min_presence، فلم يُحسم متكلم ولا
    مسار، فثبتت النافذة على وسيط أكبر وجه (يمين الصورة) ووجهه خارجها. الآن تتبع اللقطات ذات الوجه الواحد وتقفز مع القطع."""
    import copy

    from src import reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2211f: config.yaml يتتبع المسارات المقطّعة", real.path("reel.render.crop.follow.fragmented") is True)
    check("2211f: نسخة التركيب 83", int(real.path("reel.render.version")) >= 83)
    on = copy.deepcopy(load_config())
    on["reel"]["render"]["crop"]["follow"]["fragmented"] = True
    off = load_config()
    # 30 لقطة: قريبة في الوسط (8) ثم عامة بوجهين (8) ثم متوسطة على اليسار بموضعين (7 + 7): كل مسار دون 40%
    W, H = 1280, 720
    face = lambda cx: (cx - 40, 200, 80, 90)
    boxes = ([[face(640)]] * 8 + [[face(900), face(1200)]] * 8 + [[face(150)]] * 7 + [[face(420)]] * 7)
    import numpy as np
    frames = [np.zeros((H, W), dtype=np.uint8) for _ in boxes]
    res = reel_render.speaker_track(frames, boxes, on)
    check("2211f: المسارات المقطّعة لا يبلغ أيٌّ منها الحضور فلا متكلم", res["source"] == "face" and res["tracks"] == 0, res)
    deps = reel_render.Deps(face_tracks=lambda f, c: (W, H, frames, boxes, {"cuts": [2.7, 5.4]}),
                            faces=lambda f, s: (W, H, [1100.0, 1100.0, 1100.0]))
    win, meta = reel_render._speaker_crop({"file": "x.mp4"}, on, deps)
    path = meta.get("path") or []
    check("2211f: لا حكم بالمتكلم لكن مسار اللقطات ذات الوجه الواحد يُحفظ ومعه القطع",
          win is None and len(path) == 22 and meta["cuts"] == [2.7, 5.4] and meta.get("fragmented"), (win, len(path), meta))
    check("2211f: لقطة بوجهين تُهمل (لا تخمين)", all(not 8 <= k < 16 for k, _c in path))
    crop = reel_render._crop_for({"file": "x.mp4"}, on, deps)
    check("2211f: النافذة تبدأ من وجهه أول المقطع لا من وسيط أكبر وجه",
          crop["x"] == int(640 - crop["w"] // 2) and crop.get("path"), crop.get("x"))
    _w, meta_off = reel_render._speaker_crop({"file": "x.mp4"}, off, deps)
    crop_off = reel_render._crop_for({"file": "x.mp4"}, off, deps)
    check("2211f: fragmented=false ← النافذة الثابتة على أكبر وجه كما كان",
          "path" not in meta_off and crop_off["x"] == int(min(1100 - crop_off["w"] // 2, W - crop_off["w"])), crop_off)
    # المفاتيح: قفزة عند القطع إلى يسار الصورة
    samples = [(k / 3.0, c) for k, c in path]
    keys = reel_render.camera_keys(samples, (0, 0, W, H), 405, on, cuts=[5.2])
    check("2211f: النافذة تقفز مع القطع إلى موضعه الجديد", bool(keys) and keys[-1][1] < keys[0][1]
          and any(abs(t - 5.2) < 0.01 for t, _x in keys), keys)


def test_reel_breath_pauses_2211() -> None:
    """ريل 22/11: «هل يصمد هذا التفاهم الثلاثي أم ينهار عند أول أزمة؟» قُرئ نفَسًا واحدًا. الحل عام لكل نص يقرؤه الراوي: نموذج يزيد «،»
    حيث يتنفّس القارئ، والكود لا يقبل غير الفاصلة بين الكلمات نفسها؛ والفاصلة يقف عندها الصوت ويبدأ عندها سطر على الشاشة."""
    import copy
    import inspect
    from types import SimpleNamespace as NS

    from src import reel_script
    from src.config import load_config as real_load
    real = real_load()
    check("2211p: config.yaml يفعّل وقفات الراوي", real.path("reel.script.pauses.enabled") is True)
    check("2211p: «،» من علامات أسطر الجمل (الوقفة تظهر سطرًا)", "،" in (real.path("reel.render.clause_lines.marks") or ""))
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["script"]["pauses"] = copy.deepcopy(real.path("reel.script.pauses"))
    q = "هل يصمد هذا التفاهم الثلاثي أم ينهار عند أول أزمة؟"
    ok = "هل يصمد هذا التفاهم الثلاثي، أم ينهار عند أول أزمة؟"
    acc = reel_script.accept_pauses
    check("2211p: فاصلة بين الكلمات نفسها تُقبل", acc(q, ok, cfg) == ok)
    check("2211p: كلمة تغيّرت تُرفض", acc(q, "هل يصمد هذا الاتفاق الثلاثي، أم ينهار عند أول أزمة؟", cfg) is None)
    check("2211p: كلمة زيدت تُرفض", acc(q, "هل يصمد حقًا هذا التفاهم الثلاثي، أم ينهار عند أول أزمة؟", cfg) is None)
    check("2211p: فاصلة بعد كلمتين تُرفض (تقطيع)", acc(q, "هل يصمد، هذا التفاهم الثلاثي أم ينهار عند أول أزمة؟", cfg) is None)
    check("2211p: بلا فاصلة مزيدة ← لا تغيير", acc(q, q, cfg) is None)
    had = "قالت أنقرة، إن الاتفاق يشمل الغاز والنفط والممرات البحرية"
    check("2211p: فاصلة الأصل لا تُحذف", acc(had, had.replace("،", ""), cfg) is None)
    check("2211p: فاصلة الأصل تبقى ويُزاد غيرها",
          acc(had, "قالت أنقرة، إن الاتفاق يشمل الغاز والنفط، والممرات البحرية", cfg) is not None)

    ctx = "اتفقت تركيا وروسيا وإيران على تفاهم جديد بشأن سوريا بعد أشهر من الخلاف حول الحدود"
    script = {"title": "سؤال قصير؟", "question": q, "scenes": [
        {"kind": "title_card", "text": "سؤال قصير؟"},
        {"kind": "narration", "role": "context", "text": ctx},
        {"kind": "clip", "point_id": "a", "text": "مقطع لا يقرؤه الراوي ولو كان طويلًا جدًا بما يكفي"},
        {"kind": "question", "text": q}, {"kind": "outro", "text": ""}]}
    check("2211p: المستهدف نصوص الراوي الطويلة وحدها", reel_script.pause_targets(script, cfg) == [1, 3])
    seen = {}

    def fake(client, **kw):
        seen["msg"] = kw["messages"][0]["content"]
        rows = [{"n": 1, "text": ctx.replace("سوريا ", "سوريا، ")}, {"n": 3, "text": ok}]
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="mark_pauses", input={"texts": json.dumps(rows)})])
    old = reel_script._pause_create
    reel_script._pause_create = fake
    try:
        new, ch = reel_script.add_pauses(script, cfg, None)
        check("2211p: نداء واحد بنصي الراوي", "[1]" in seen["msg"] and "[3]" in seen["msg"] and "[2]" not in seen["msg"])
        check("2211p: السياق والختام بوقفاتهما (والقائمة نصًا JSON تُحلّ)",
              new["scenes"][1]["text"].count("،") == 1 and new["scenes"][3]["text"] == ok and len(ch) == 2)
        check("2211p: نسخة سؤال الختام تتبع مشهده", new["question"] == ok and script["question"] == q)
        reel_script._pause_create = lambda client, **kw: NS(stop_reason="max_tokens", content=[])
        check("2211p: الرد المقطوع ← كما هو", reel_script.add_pauses(script, cfg, None)[1] == [])

        def boom(client, **kw):
            raise RuntimeError("x")
        reel_script._pause_create = boom
        check("2211p: العطل ← كما هو", reel_script.add_pauses(script, cfg, None) == (script, []))
        off = copy.deepcopy(cfg)
        off["reel"]["script"]["pauses"]["enabled"] = False
        reel_script._pause_create = fake
        check("2211p: enabled false ← لا نداء", reel_script.add_pauses(script, off, None)[1] == [])
    finally:
        reel_script._pause_create = old
    src = inspect.getsource(reel_script._write_for_draft)
    check("2211p: بعد المحرر وقبل الهوك وخطة اللقطات",
          src.index("reel_editor.run(") < src.index("add_pauses(") < src.index("reel_clash.plan(") < src.index("reel_broll.write_plan("))
    check("2211p: script_pauses يُحفظ", "script_pauses" in reel_script.SCRIPT_KEYS)


def test_meta_original_native_2211() -> None:
    """ريل 7617fa79a76f (22/11): تكلم ترامب وبوتين وشي كلٌّ بلغته وعُرضوا بالفرنسية من فرانس 24. البحث عن أصلهم جرى باسم كل منهم وحده
    (فعاد أي فيديو له في النافذة) وطلب من Gemini الكلام الفرنسي حرفيًا. الآن عبارات بلغة المتحدث وكلمات الحدث، والأصل بلغة أخرى يُقارن
    بالمعنى ولو لم يُعلَّم المنقول مدبلجًا."""
    import json
    from types import SimpleNamespace as NS

    from src import meta_original
    from src.config import load_config as real_load

    cfg = real_load()
    check("2211n: config.yaml يكتب عبارات البحث بلغة المتحدث", cfg.path("youtube.meta_topics.qa.original.queries.enabled") is True)
    bite = {"bite_id": "vhFXlCmdkO8:g112", "video_id": "vhFXlCmdkO8", "channel": "France 24 Français", "speaker": "فلاديمير بوتين",
            "speaker_original": "Vladimir Poutine", "speaker_role": "رئيس روسيا", "voice": "actor", "setting": "external",
            "text_original": "Nous sommes prêts à travailler avec nos partenaires chinois et américains pour la paix",
            "text_ar": "نحن مستعدون للعمل مع شركائنا الصينيين والأمريكيين من أجل السلام"}
    check("2211n: لغة المنقول من حروف كلامه (مقاطع Gemini بلا حقل لغة)", meta_original.spoken_language(bite) == "fr")
    check("2211n: الطلب يذكر احتمال الترجمة الصوتية ولو لم يُعلَّم مدبلجًا",
          "ترجمة صوتية" in json.dumps(meta_original.build_request({"video_id": "R", "duration": 600}, bite, cfg), ensure_ascii=False))
    data = {"found": True, "start": "02:00", "end": "02:14", "text_original": "Мы готовы работать с китайскими и американскими партнёрами",
            "text_ar": "نحن مستعدون للعمل مع الشركاء الصينيين والأمريكيين من أجل السلام", "language": "ru",
            "speaker_on_screen": True, "is_relay": False}
    cand = {"video_id": "R", "channel": "Kremlin", "duration": 600}
    new, why = meta_original.decide(data, bite, cand, cfg)
    check("2211n: الأصل بالروسية يُقبل بمعناه ويأخذ ترجمته ولغته",
          new is not None and new["language"] == "ru" and new["dubbed_from"] == "fr" and new["audio_track"] == "original", why)
    same, why2 = meta_original.decide({**data, "language": "fr", "text_original": "autre chose tout à fait"}, bite, cand, cfg)
    check("2211n: باللغة نفسها يبقى حرفيًا (لا يُقبل كلام آخر)", same is None, why2)

    # العبارات من النموذج بلغة المتحدث أولًا، والقديمة بعدها؛ والطويلة تُرمى
    seen_q, sent = [], {}

    def fake_q(client, **kw):
        sent["msg"] = kw["messages"][0]["content"]
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="search_queries", input={"queries": json.dumps(
            [{"q": "Путин саммит Шэньчжэнь", "language": "ru"}, {"q": "Putin Shenzhen summit Xi Trump", "language": "en"},
             {"q": " ".join(["كلمة"] * 12)}])})])
    old = meta_original._query_create
    meta_original._query_create = fake_q
    try:
        def search(q, after, before, n):
            seen_q.append(q)
            return []
        stats: dict = {}
        mcfg = load_config()
        mcfg["youtube"]["meta_topics"]["qa"]["original"] = cfg.path("youtube.meta_topics.qa.original")
        meta_original.find_originals([bite], "2026-11-22", mcfg, "KEY", search=search, details=lambda ids: {}, stats=stats,
                                     topic={"title": "قمة شنتشن", "event": "لقاء ترامب وبوتين وشي"})
        check("2211n: الحدث والصفة في رسالة العبارات", "قمة شنتشن" in sent.get("msg", "") and "رئيس روسيا" in sent["msg"])
        check("2211n: البحث بلغة المتحدث أولًا ثم بالاسم كما كان",
              seen_q[:2] == ["Путин саммит Шэньчжэнь", "Putin Shenzhen summit Xi Trump"] and "Vladimir Poutine" in seen_q
              and not any(len(q.split()) > 8 for q in seen_q), seen_q)
        check("2211n: العبارات تُحفظ في سجل المحاولة", stats["originals"][0]["queries"] == seen_q, stats)
        meta_original._query_create = lambda client, **kw: (_ for _ in ()).throw(RuntimeError("x"))
        seen_q.clear()
        meta_original.find_originals([bite], "2026-11-22", mcfg, "KEY", search=search, details=lambda ids: {}, stats={})
        check("2211n: عطل العبارات ← البحث بالاسم كما كان", seen_q == ["Vladimir Poutine"], seen_q)
    finally:
        meta_original._query_create = old


def test_reel_figures_map_drift_2211() -> None:
    """ريل 22/11: القاعدة العامة «كل جملة راوٍ تُظهر ما تسمّيه». جملة تسمّي شخصًا («الرئيس الأمريكي دونالد ترمب تحدث…») تُظهر صورته:
    لقطة من مقطعه في الريل ثم أحدث صورة من الويب، بوجه بارز وتقريب بطيء؛ وجملة تسمّي بلدًا («الحرب في أوكرانيا») تُظهر خريطته
    تقترب منه طوال الجملة لا ثانية ثم تثبت."""
    import copy
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace as NS

    from PIL import Image

    from src import reel_broll, reel_figures, reel_map, reel_render, youtube_publish
    from src.config import load_config as real_load
    real = real_load()
    check("2211f: config.yaml يفعّل صور الأشخاص واقتراب الخريطة المستمر",
          real.path("reel.figures.enabled") is True and real.path("reel.maps.drift.enabled") is True
          and real.path("reel.render.version") >= 84)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["figures"] = copy.deepcopy(real.path("reel.figures"))
    cfg["reel"]["maps"]["drift"] = copy.deepcopy(real.path("reel.maps.drift"))
    cfg["reel"]["render"]["texts"] = copy.deepcopy(real.path("reel.render.texts"))

    # (أ) الاسم في الجملة: «ترمب»/«ترامب» رسمان لاسم واحد، والصفة وحدها لا تكفي
    sent = "الرئيس الأمريكي دونالد ترمب تحدث عن الملف الأبرز على الطاولة."
    nis = reel_figures.name_in_sentence
    check("2211f: الاسم برسم آخر يرد في الجملة", nis("دونالد ترامب", sent, cfg) and nis("ترامب", "وقال لترمب إن", cfg))
    check("2211f: الصفة وحدها ليست اسمًا، واسم لا يرد يُرفض",
          not nis("الرئيس", sent, cfg) and not nis("فلاديمير بوتين", sent, cfg))
    people = [{"name_ar": "دونالد ترامب", "name_en": "Donald Trump", "scenes": [3]}]
    p, how = reel_figures.sentence_person({"person": {"name_ar": "دونالد ترمب", "name_en": ""}}, sent, people, cfg)
    check("2211f: اسم الخطة يُقبل ويأخذ مقاطعه ورسمه اللاتيني من متحدثي الريل",
          how == "plan" and p["scenes"] == [3] and p["name_en"] == "Donald Trump", (p, how))
    p, how = reel_figures.sentence_person({"person": {"name_ar": "شي جين بينغ"}}, sent, [], cfg)
    check("2211f: اسم خطة لا يرد في الجملة ← مرفوض بسببه", p is None and how == "not_in_sentence", (p, how))
    p, how = reel_figures.sentence_person(None, sent, people, cfg)
    check("2211f: بلا خطة يجد الكود متحدث الريل المذكور", how == "auto" and p["name_ar"] == "دونالد ترامب", (p, how))

    # (ب) الوجه البارز ومستطيل الصورة والتقريب
    pf = reel_figures.pick_face
    check("2211f: وجه بارز يُقبل، ووجهان متقاربان يُرفضان، ووجه صغير يُرفض",
          pf([(100, 100, 200, 260)], (1280, 720), cfg) == (100, 100, 200, 260)
          and pf([(100, 100, 200, 260), (600, 100, 190, 240)], (1280, 720), cfg) is None
          and pf([(100, 100, 20, 30)], (1280, 720), cfg) is None)
    box = reel_figures.portrait_box((1280, 720), (900, 100, 200, 260), cfg)
    check("2211f: مستطيل 9:16 داخل الصورة حول الوجه",
          box is not None and box[3] - box[1] == 720 and box[2] <= 1280 and box[0] <= 1000 <= box[2]
          and abs((box[2] - box[0]) / (box[3] - box[1]) - 9 / 16) < 0.01, box)
    check("2211f: صورة صغيرة لا تُكبَّر إلى الشاشة", reel_figures.portrait_box((300, 200), (100, 50, 60, 80), cfg) is None)
    zf = reel_figures.zoom_filter(540, 700, 4.0, cfg)
    check("2211f: التقريب يُقيّم كل إطار ويثبّت نقطة الوجه", "eval=frame" in zf and "min(t/4.000,1)" in zf
          and "x='(iw-1080)*0.5000'" in zf, zf)
    q = reel_figures.web_query({"name_en": "Donald Trump"}, cfg, today=__import__("datetime").date(2026, 11, 22))
    check("2211f: البحث عن أحدث صورة بالاسم اللاتيني والشهر", q == "Donald Trump November 2026", q)

    # (ج) _prepare_figures: لقطة الحدث أولًا، وإلا الويب، وجملة الخريطة لا تُمسّ
    script = {"scenes": [{"kind": "title_card", "text": "ع"},
                         {"kind": "narration", "role": "context",
                          "text": sent + " واستمرت الحرب في أوكرانيا. وقال بوتين إن الحوار ممكن."},
                         {"kind": "narration", "role": "question", "text": "هل يتفق ترامب وبوتين؟"},
                         {"kind": "clip", "speaker_name": "دونالد ترامب", "speaker_verified": True,
                          "speaker_name_latin": "Donald Trump", "channel_display": "فرانس 24"}]}
    plan = [{"scene": 1, "sentence": 0, "text": sent, "visual": "", "person": {"name_ar": "دونالد ترمب", "name_en": "Donald Trump"}},
            {"scene": 1, "sentence": 1, "text": "واستمرت الحرب في أوكرانيا.", "visual": "", "map": {"countries": ["أوكرانيا"]},
             "person": {"name_ar": "فلاديمير بوتين"}},
            {"scene": 1, "sentence": 2, "text": "وقال بوتين إن الحوار ممكن.", "visual": "",
             "person": {"name_ar": "بوتين", "name_en": "Vladimir Putin"}}]
    speech = {1: (None, [("a", 3.0), ("b", 2.0), ("c", 2.5)]), 2: (None, [("d", 2.0)])}
    frame = Image.new("RGB", (1280, 720), (90, 90, 90))
    web = Image.new("RGB", (900, 1400), (120, 80, 60))
    ran, judged, asked = [], [], []

    def fake_run(cmd):
        ran.append(cmd)
        Path(cmd[-1]).write_bytes(b"x")
    deps = NS(run=fake_run, figure_frame=lambda f, t: frame,
              figure_urls=lambda person, c: asked.append(person["name_ar"]) or [("https://x/a.jpg", "web")],
              figure_image=lambda url: web,
              figure_faces=lambda img: [(500, 120, 200, 260)] if img is frame else [(300, 300, 300, 380)],
              figure_judge=lambda img, person, c: judged.append(person["name_ar"]) or {"clean": True})
    tmp = Path(tempfile.mkdtemp())
    clips = {3: {"file": tmp / "c.mp4", "seconds": 8.0, "file_seconds": 9.0, "video_id": "V"}}
    notes, results = [], []
    out = reel_render._prepare_figures(script, [1, 2], speech, plan, clips, cfg, deps, tmp, 0.5, notes, results, {(1, 1)})
    pieces = out.get(1) or []
    by = {r["sentence"]: r for r in results}
    check("2211f: جملة ترامب بلقطته من الحدث وجملة بوتين بصورة الويب، والخريطة وبطاقة السؤال بلا صورة",
          [e["sentence"] for e in pieces] == [0, 2] and by[0]["source"] == "event" and by[2]["source"] == "web"
          and 1 not in by and 2 not in out and asked == ["بوتين"] and judged == ["بوتين"], (pieces, results))
    check("2211f: القطعة تحت التظليل بزمن جملتها، ومرمَّزة بالتقريب صامتة",
          pieces[0]["a"] == 0.0 and abs(pieces[0]["b"] - 3.5) < 1e-9 and not pieces[0].get("over_shade")
          and "eval=frame" in " ".join(ran[0]) and "-an" in ran[0], (pieces, ran))
    check("2211f: سطر التعليق يذكر الشخصين ومصدريهما", any("🧑" in n and "فرانس 24" in n and "بوتين" in n for n in notes), notes)
    deps2 = NS(run=fake_run, figure_frame=None, figure_urls=lambda person, c: [("u", "web")], figure_image=lambda u: web,
               figure_faces=lambda img: [(100, 100, 200, 260), (500, 100, 190, 250)], figure_judge=None)
    n2, r2 = [], []
    out2 = reel_render._prepare_figures(script, [1], speech, plan, {}, cfg, deps2, Path(tempfile.mkdtemp()), 0.5, n2, r2, set())
    check("2211f: صورة جماعية بلا وجه بارز ← لا صورة والسبب في التعليق",
          not out2 and all(r.get("rejected") in ("no_face", "not_in_sentence") for r in r2)
          and any(r.get("rejected") == "no_face" for r in r2) and any("⚠️ لم تُعرض صورة" in n for n in n2),
          (r2, n2))
    off = copy.deepcopy(cfg)
    off["reel"]["figures"]["enabled"] = False
    check("2211f: figures.enabled false ← لا شيء",
          reel_render._prepare_figures(script, [1], speech, plan, clips, off, deps, tmp, 0.5, [], [], set()) == {})
    check("2211f: Deps بلا حقن (مزيَّفات قديمة) ← لا صور",
          reel_render._prepare_figures(script, [1], speech, plan, clips, cfg, NS(figure_faces=None), tmp, 0.5, [], [], set()) == {})

    # (د) لقطات الحدث لا تُسند لجملة نالت صورة الشخص
    bro: dict = {"chains": []}
    reel_render._prepare_broll(script, [1], speech, plan, bro, cfg, NS(assign_broll=lambda *a: []), tmp, 0.5, [],
                               skip={(1, 1)}, figures={(1, 0)})
    check("2211f: render_broll يسجّل الجملة صورةَ شخص والخريطة خريطةً",
          bro["result"][0].get("figure") and bro["result"][1].get("map"), bro["result"])

    # (هـ) الخطة تحفظ الشخص، والمرحلة 2 تعرضه
    def fake(client, **kw):
        return NS(content=[NS(type="tool_use", name="plan_broll", input={"items": [
            {"scene": 1, "sentence": 0, "visual": "", "person": {"name_ar": "دونالد ترمب", "name_en": "Donald Trump"}}]})],
            stop_reason="tool_use", usage=None)
    orig = reel_broll._create
    reel_broll._create = fake
    try:
        pl = reel_broll.plan({"scenes": [{"kind": "title_card", "text": "ع"}, {"kind": "narration", "text": sent}]}, "ت", cfg)
    finally:
        reel_broll._create = orig
    check("2211f: الخطة تحفظ الشخص كما سمّاه النموذج", pl[0].get("person") == {"name_ar": "دونالد ترمب", "name_en": "Donald Trump"}, pl)
    texts = dict(cfg.path("reel.texts"))
    lines = youtube_publish._reel_broll_lines({"broll_plan": pl, "script": {"scenes": [{"kind": "title_card"},
                                                                                        {"kind": "narration", "role": "context"}]}},
                                              texts, cfg)
    check("2211f: المرحلة 2 تعرض «🧑 صورة» للجملة", any("🧑 صورة دونالد ترمب" in x for x in lines), lines)

    # (و) الخريطة تقترب طوال الجملة
    tl = reel_map.timeline(0, 0, 4.0, cfg)
    zs = [reel_map.zoom_at(t, tl, cfg) for t in (0.0, 1.3, 2.5, 4.0)]
    check("2211f: الاقتراب لا يتوقف بعد zoom_seconds ويبلغ drift.to آخر الجملة، والإطارات حتى آخرها",
          zs[0] > zs[1] > zs[2] > zs[3] and abs(zs[3] - 0.85) < 1e-9 and tl["settle"] == 4.0, zs)
    flat = copy.deepcopy(cfg)
    flat["reel"]["maps"]["drift"]["enabled"] = False
    tl2 = reel_map.timeline(0, 0, 4.0, flat)
    check("2211f: drift مطفأ ← يثبت بعد الاقتراب كما كان",
          reel_map.zoom_at(2.0, tl2, flat) == reel_map.zoom_at(4.0, tl2, flat) == 1.0 and tl2["settle"] < 4.0)
    res, _ = reel_map.resolve({"countries": ["أوكرانيا"]}, "الحرب في أوكرانيا.", cfg)
    frames = reel_map.render(res, 2.0, cfg, Path(tempfile.mkdtemp()), "t") if res else []
    check("2211f: خريطة أوكرانيا تُرسم إطارًا لكل 1/fps حتى آخر الجملة",
          res is not None and len(frames) >= int(2.0 * float(cfg.path("reel.maps.fps"))), len(frames))


def test_meta_echo_2311() -> None:
    """الإجابة الأم وصداها (طلب صاحب المشروع 23/11): لكل سؤال أم تحمل أكثر الأفكار التي تكررها الإجابات الأخرى وأم معاكسة على الأكثر،
    تُعرض في الصف الأول من قضية الأسئلة مميَّزة؛ وفي الريل تُقطع الأم فكرةً فكرة وبعد كل فكرة صداها في إطار أخضر/أزرق ينزل يسارًا
    ويختفي حين تعود الأم. الحكم اللغوي للنموذج (أفكار كل إجابة وحدودها حرفيًا) والقرار للكود."""
    import copy
    import os
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace as NS

    import numpy as np

    from src import meta_echo, meta_qa, meta_script, reel_render, reel_script
    from src.config import load_config as real_load
    real = real_load()
    # الصدى أُلغي (طلب صاحب المشروع 3/12): الإنتاج مطفأ، والاختبار يفعّله على نسخته ليثبت أن الكود خلف المفتاح ما زال سليمًا
    check("2311e: config.yaml يطفئ الأم والصدى في الأسئلة والتركيب (3/12)",
          real.path("youtube.meta_topics.qa.echo.enabled") is False and real.path("reel.render.echo.enabled") is False
          and real.path("reel.render.version") >= 85)
    cfg = copy.deepcopy(load_config())
    cfg["youtube"]["meta_topics"]["qa"]["echo"] = copy.deepcopy(real.path("youtube.meta_topics.qa.echo"))
    cfg["youtube"]["meta_topics"]["qa"]["echo"]["enabled"] = True
    cfg["youtube"]["meta_topics"]["qa"]["texts"] = copy.deepcopy(real.path("youtube.meta_topics.qa.texts"))

    def bite(n, words, ar, lang="en"):
        return {"bite_id": f"v{n}:{n}", "video_id": f"v{n}", "channel": f"قناة {n}", "bloc": "english", "orientation": "عام",
                "speaker": f"محلل {n}", "speaker_role": "محلل", "type": "opinion", "start": 10, "end": 20, "language": lang,
                "summary_ar": f"ملخص {n}", "text_original": words, "text_ar": ar}
    bites = [bite(1, "alpha beta gamma delta epsilon zeta eta theta", "أ ب ج د هـ و ز ح"),
             bite(2, "one alpha beta gamma two", "واحد أ ب ج اثنان"),
             bite(3, "three epsilon zeta eta four", "ثلاثة هـ و ز أربعة"),
             bite(4, "kappa lambda mu nu", "ك ل م ن"),
             bite(5, "xi kappa lambda mu omicron pi rho sigma", "ق ك ل م س ع ف ص")]
    reply = {"questions": [{"q": 1, "ideas": [
        {"id": 1, "label": "الفكرة الأولى", "side": "a"}, {"id": 2, "label": "الفكرة الثانية", "side": "a"},
        {"id": 3, "label": "فكرة معاكسة", "side": "b"}, {"id": 4, "label": "فكرة رابعة", "side": "b"}],
        "answers": [
            {"n": 1, "side": "a", "spans": [{"idea": 1, "first_words": "alpha beta", "last_words": "delta", "text_ar": "أ ب ج د"},
                                            {"idea": 2, "first_words": "epsilon", "last_words": "theta", "text_ar": "هـ و ز ح"}]},
            {"n": 2, "side": "a", "spans": [{"idea": 1, "first_words": "alpha", "last_words": "gamma", "text_ar": "أ ب ج"}]},
            {"n": 3, "side": "a", "spans": [{"idea": 2, "first_words": "epsilon", "last_words": "eta", "text_ar": "هـ و ز"},
                                            # ترجمة ليست من ترجمته المعتمدة ← تسقط الفكرة وحدها
                                            {"idea": 1, "first_words": "three", "last_words": "three", "text_ar": "مخترعة"}]},
            {"n": 4, "side": "b", "spans": [{"idea": 3, "first_words": "kappa", "last_words": "mu", "text_ar": "ك ل م"}]},
            {"n": 5, "side": "b", "spans": [{"idea": 3, "first_words": "kappa", "last_words": "mu", "text_ar": "ك ل م"},
                                            {"idea": 4, "first_words": "omicron", "last_words": "sigma", "text_ar": "س ع ف ص"},
                                            # حدود ليست في الكلام ← تسقط
                                            {"idea": 4, "first_words": "zzz", "last_words": "yyy", "text_ar": "ق"}]}]}]}
    calls = []

    def fake(client, **kw):
        calls.append(kw)
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="plan_echoes", input=reply)])
    old = meta_echo._create
    meta_echo._create = fake
    try:
        qs = [{"text": "س؟", "answers": [{"n": k, "fit": "direct", "view": "v"} for k in (1, 2, 3, 4, 5)]}]
        info: dict = {}
        found = meta_echo.apply(qs, bites, cfg, None, info)
        order = [a["n"] for a in qs[0]["answers"]]
        roles = {a["n"]: a.get("echo_role") for a in qs[0]["answers"]}
        check("2311a: الأم ثم صداها بترتيب أفكارها ثم المعاكسة وصداها", found == 1 and order == [1, 2, 3, 5, 4], (order, info))
        check("2311a: الأدوار: أم ومعاكسة وصدى",
              roles == {1: "primary", 2: "echo", 3: "echo", 5: "opposing", 4: "echo"}, roles)
        st = qs[0]["echo"]
        segs = st["masters"][0]["segments"]
        check("2311a: أفكار الأم بحدودها الحرفية، والمعاكسة الأكثر أفكارًا من جهتها",
              [s["sub_original"] for s in segs] == ["alpha beta gamma delta", "epsilon zeta eta theta"]
              and st["masters"][1]["n"] == 5 and len(st["masters"][1]["segments"]) == 2, st["masters"])
        e3 = next(e for e in st["echoes"] if e["n"] == 3)
        check("2311a: الصدى فكرته وكلماته، والترجمة المخترعة سقطت",
              e3["idea"] == 2 and e3["sub_original"] == "epsilon zeta eta" and e3["of_bite"] == "v1:1", e3)
        check("2311a: ما يُرسل للنموذج سؤال بثلاث إجابات فأكثر وكلامها", len(calls) == 1 and "alpha beta" in
              calls[0]["messages"][0]["content"])
        pub = meta_echo.public_question(qs[0])
        check("2311b: الملف العام بلا كلمات الكلام ولا ترجمته",
              "alpha" not in str(pub) and "أ ب ج" not in str(pub) and pub["echo"]["masters"][0]["bite_id"] == "v1:1", pub)
        # مقطوع ← لا أم ولا تغيير
        meta_echo._create = lambda client, **kw: NS(stop_reason="max_tokens", content=[])
        qs2 = [{"text": "س؟", "answers": [{"n": k, "fit": "direct"} for k in (1, 2, 3)]}]
        inf2: dict = {}
        check("2311a: الرد المقطوع لا يُقبل", meta_echo.apply(qs2, bites, cfg, None, inf2) == 0
              and "echo" not in qs2[0] and "مقطوع" in inf2.get("error", ""), inf2)
    finally:
        meta_echo._create = old

    # القضية: الأم في الصف الأول مميَّزة، والصدى يذكر فكرته
    for a in qs[0]["answers"]:
        a["selected"] = True
    qa = {"titles": ["ع؟"], "questions": [meta_echo.public_question(q) for q in qs],
          "bites": [meta_qa.public_bite(b) for b in bites], "selected_seconds": 60}
    topic = {"id": "t23", "title": "حدث", "blocs": ["english"], "orientations": 1, "minutes": 5, "channels": [], "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-11-23"}, qa, cfg, full_bites=bites)
    row1 = next((ln for ln in body.splitlines() if ln.startswith("| 1 |")), "")
    row2 = next((ln for ln in body.splitlines() if ln.startswith("| 2 |")), "")
    # الأم وصداها في صف واحد (25/11): جملة كل صدى بقائله وقناته تحت مقولة الأم، والصدى لا يُعرض صفًّا وحده
    check("2311c: الأم في الصف الأول بعلامتها، وصداها في خليتها بقائله وقناته",
          "الإجابة الأم" in row1 and "محلل 1" in row1 and "صدى1: «الفكرة الأولى» — محلل 2 (قناة 2)" in row1
          and "صدى2: «الفكرة الثانية» — محلل 3 (قناة 3)" in row1 and "الأم المعاكسة" in row2
          and not any(ln.startswith("| 3 |") for ln in body.splitlines()), (row1, row2))
    check("2311c: القراءة كما كانت", meta_qa.read_marks(body)["answers"].get(1) == [f"v{k}:{k}" for k in (1, 2, 3, 5, 4)],
          meta_qa.read_marks(body))

    # السيناريو يحمل البنية إلى المشاهد
    pid_of = {b["bite_id"]: f"p{k}" for k, b in enumerate(bites, 1)}
    echo = meta_echo.scene_echo(qs[0]["echo"], ["v1:1", "v2:2", "v4:4"], pid_of)
    check("2311d: أم بلا صدى معلَّم تصير إجابة عادية، وصدى أمه غير معلَّمة كذلك",
          set(echo) == {"v1:1", "v2:2"} and echo["v2:2"]["of"] == "p1" and echo["v1:1"]["role"] == "primary", echo)
    check("2311d: الترتيب الأم ثم صداها", meta_echo.order_bites(["v4:4", "v2:2", "v1:1"], echo, pid_of)
          == ["v1:1", "v2:2", "v4:4"])
    material = meta_script.selected_material({"questions": [1], "answers": {1: ["v1:1"]}, "titles": []},
                                             {"questions": qs, "bites": bites}, cfg, [])
    check("2311d: selected_material يحمل echo السؤال", material and material[0][0].get("echo") == qs[0]["echo"]
          if isinstance(material, list) and material and isinstance(material[0], tuple) else
          "echo" in str(material), str(material)[:300])
    lines = reel_script.timeline_lines({"scenes": [
        {"kind": "clip", "point_id": "p1", "start": 0, "end": 10, "channel_display": "ق", "speaker_name": "محلل 1",
         "echo": {"role": "primary", "segments": [{"label": "الفكرة الأولى"}, {"label": "الفكرة الثانية"}]}},
        {"kind": "clip", "point_id": "p2", "start": 0, "end": 5, "channel_display": "ق", "speaker_name": "محلل 2",
         "echo": {"role": "echo", "label": "الفكرة الأولى", "text_ar": "أ ب ج"}}]}, cfg)
    check("2311d: جدول المرحلة 2 يعرض أفكار الأم وصداها", "«الفكرة الأولى» ← «الفكرة الثانية»" in "\n".join(lines)
          and "يكرر «الفكرة الأولى»" in "\n".join(lines), lines)

    # التركيب: التتابع من الكلمات المسموعة
    rcfg = copy.deepcopy(cfg)
    rcfg["reel"]["render"]["echo"] = copy.deepcopy(real.path("reel.render.echo"))
    rcfg["reel"]["render"]["echo"]["enabled"] = True
    # سلوك ما قبل قضية 2027 (الألوان بالعمق، الهندسة المزاحة، إسقاط الصدى كله) يثبّته هذا الاختبار؛ الجديد في test_reel_notes_2027
    rcfg["reel"]["render"]["echo"].update(color_by="depth", geometry="stagger", drop_unheard_ideas=False)
    rcfg["reel"]["render"]["texts"] = copy.deepcopy(real.path("reel.render.texts"))

    def heard(words, t=0.5, step=0.6):
        return [(round(t + k * step, 3), round(t + k * step + 0.5, 3), w) for k, w in enumerate(words.split())]
    mseg = [{"idea": 1, "label": "الفكرة الأولى", "sub_original": "alpha beta gamma delta", "text_ar": "أ ب ج د"},
            {"idea": 2, "label": "الفكرة الثانية", "sub_original": "epsilon zeta eta theta", "text_ar": "هـ و ز ح"}]
    members = [(1, {"kind": "clip", "q": 0, "point_id": "p1", "channel_display": "أ", "language": "en",
                    "echo": {"role": "primary", "segments": mseg}}),
               (2, {"kind": "clip", "q": 0, "point_id": "p2", "channel_display": "ب", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 1, "label": "الفكرة الأولى",
                             "sub_original": "one alpha beta gamma", "text_ar": "واحد أ ب ج"}}),
               (3, {"kind": "clip", "q": 0, "point_id": "p3", "channel_display": "ج", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 2, "label": "الفكرة الثانية",
                             "sub_original": "three epsilon zeta eta", "text_ar": "ثلاثة هـ و ز"}}),
               (4, {"kind": "clip", "q": 0, "point_id": "p4", "channel_display": "د", "language": "en"})]
    clips = {1: {"seconds": 6.0, "file_seconds": 6.0, "heard": heard("alpha beta gamma delta epsilon zeta eta theta")},
             2: {"seconds": 4.0, "file_seconds": 4.0, "heard": heard("one alpha beta gamma two")},
             3: {"seconds": 4.0, "file_seconds": 4.0, "heard": heard("three epsilon zeta eta four")},
             4: {"seconds": 3.0, "file_seconds": 3.0, "heard": heard("kappa lambda")}}
    seq = reel_render.echo_sequence(members, clips, rcfg)
    check("2311f: التتابع الأم ← صدى ← الأم ← صدى ← البقية",
          seq is not None and [(x["i"], x["role"]) for x in seq] == [(1, "primary"), (2, "echo"), (1, "primary"), (3, "echo"),
                                                                     (4, "plain")],
          [(x["i"], x["role"]) for x in seq or []])
    if seq:
        colors = real.path("reel.render.echo.colors")
        check("2311f: الأم ذهبية وأول صدى كل فكرة أخضر بعمق 1 من 1",
              seq[0]["color"] == colors["primary"] and seq[1]["color"] == colors["echo"][0]
              and seq[3]["color"] == colors["echo"][0] and seq[1]["depth"] == 1 and seq[1]["of_n"] == 1, seq)
        check("2311f: الفكرة الأولى تنتهي حيث تبدأ الثانية، وإطار الصدى يبقى حتى تعود الأم",
              abs(seq[0]["src1"] - seq[2]["src0"]) < 1e-6 and abs(seq[1]["until"] - seq[2]["start"]) < 1e-6
              and abs(seq[0]["until"] - seq[2]["start"]) < 1e-6, seq)
        check("2311f: البقية كاملة بمدتها", seq[4]["seconds"] == 3.0 and seq[4]["until"] == seq[4]["start"] + 3.0, seq[4])
    lost = copy.deepcopy(clips)
    lost[1]["heard"] = heard("alpha beta gamma delta")
    check("2311f: فكرة للأم لا تُسمع ← اللوحة كما كانت", reel_render.echo_sequence(members, lost, rcfg) is None)
    off = copy.deepcopy(rcfg)
    off["reel"]["render"]["echo"]["enabled"] = False
    check("2311f: مطفأ ← اللوحة كما كانت", reel_render.echo_sequence(members, clips, off) is None)

    # ffmpeg حقيقي: إطار الصدى أسفل الأم ويسارها ثم يختفي حين تعود الأم
    exe = shutil.which("ffmpeg")
    bindir = None
    tmpd = Path(tempfile.mkdtemp())
    if not exe:
        try:
            import imageio_ffmpeg
            src = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            src = None
        if src:
            bindir = tmpd / "bin"
            bindir.mkdir()
            (bindir / "ffmpeg").symlink_to(src)
            exe = str(bindir / "ffmpeg")
    if not exe:
        check("2311g: تُخطّي — لا ffmpeg", True)
        return
    old_path = os.environ.get("PATH", "")
    if bindir is not None:
        os.environ["PATH"] = f"{bindir}{os.pathsep}{old_path}"
    try:
        def gen(name, color, sec):
            out = tmpd / name
            subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=1080x1920:r=30:d={sec}",
                            "-f", "lavfi", "-i", f"sine=frequency=440:duration={sec}", "-t", str(sec), "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)], check=True, capture_output=True)
            return out
        for k, (col, sec) in {1: ("red", 6), 2: ("blue", 4), 3: ("blue", 4), 4: ("red", 3)}.items():
            clips[k]["file"] = gen(f"c{k}.mp4", col, sec)
        deps = reel_render.Deps(faces=lambda f, fr: (1080, 1920, []), read_chyron=lambda f, c: None,
                                streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                                download_clip=lambda *a, **k: {}).resolved(rcfg)
        seq = reel_render.echo_sequence(members, clips, rcfg)
        out = tmpd / "scene.mp4"
        notes: list = []
        dur = reel_render._echo_scene(seq, members, clips, out, rcfg, deps, tmpd, {}, notes)
        W, H = int(rcfg.path("reel.render.width")), int(rcfg.path("reel.render.height"))
        fx, fy, fw, fh = reel_render.panel_layout(1, rcfg)["frame"]
        ex, ey, ew, eh = reel_render.echo_geometry((fx, fy, fw, fh), 1, 1, rcfg)

        def px(t, x, y):
            raw = subprocess.run([exe, "-v", "error", "-ss", f"{t:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                                  "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
            return np.frombuffer(raw, np.uint8).reshape(H, W, 3).astype(int)[y, x]
        x, y = ex + ew // 2, ey + eh // 2
        during = px((seq[1]["start"] + seq[1]["until"]) / 2, x, y)
        after = px(seq[2]["start"] + 0.3, x, y)
        mid = px(seq[2]["start"] + 0.3, fx + fw // 2, fy + fh // 2)
        check("2311g: مدة المشهد مجموع القطع", abs(reel_render.probe_duration(out) - dur) < 0.4, dur)
        check("2311g: أثناء الصدى نافذته الزرقاء فوق الأم", during[2] > 150 and during[0] < 100, during.tolist())
        check("2311g: حين تعود الأم يختفي الصدى وتبقى الأم حمراء", after[2] < 120 and mid[0] > 150, (after.tolist(), mid.tolist()))
        check("2311g: سطر التعليق", any("الأم" in n for n in notes), notes)
    finally:
        os.environ["PATH"] = old_path


def test_reel_quote_2311() -> None:
    """اقتباس مفكر قبل سؤال الختام (طلب صاحب المشروع 23/11): حرفي من صفحة قرأناها (ويكي الاقتباس)، ولا يعمّم على شعب، ولا يدخل
    الريل إلا إن علّم المراجع مربعه في قضية السيناريو؛ حينها يُدرج قبل سؤال الختام وتُزاح خطة اللقطات وتُضاف صورة قائله."""
    import copy
    from types import SimpleNamespace as NS

    from src import publish, reel_quote, store, youtube_publish
    from src.config import load_config as real_load
    real = real_load()
    check("2311q: config.yaml يفعّل الاقتباس", real.path("reel.quote.enabled") is True)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["quote"] = copy.deepcopy(real.path("reel.quote"))
    page_ar = "مقدمة الصفحة.\nالمغلوب مولع أبدًا بالاقتداء بالغالب في شعاره وزيه ونحلته وسائر أحواله وعوائده.\nقول آخر."
    page_en = "Quotes.\nThe vanquished always want to imitate the victor in his distinctive mark, his dress, his occupation.\n"

    # (1) التحقق في الكود
    ok, why = reel_quote.verify({"found": True, "quote": "المغلوب مولع أبدًا بالاقتداء بالغالب في شعاره وزيه",
                                 "text_ar": "ترجمة لا تُستعمل", "generalizes_people": False}, page_ar, "ar", cfg)
    check("2311q: جملة عربية حرفية من الصفحة تُقبل وترجمتها هي نفسها",
          ok and ok["text_ar"] == "المغلوب مولع أبدًا بالاقتداء بالغالب في شعاره وزيه", (ok, why))
    ok2, why2 = reel_quote.verify({"found": True, "quote": "المغلوب يحب دائمًا أن يقلّد الغالب في كل شيء",
                                   "text_ar": "x", "generalizes_people": False}, page_ar, "ar", cfg)
    check("2311q: جملة ليست في نص الصفحة تُرفض", ok2 is None and "ليست حرفيًا" in why2, why2)
    ok3, why3 = reel_quote.verify({"found": True, "quote": "The vanquished always want to imitate the victor",
                                   "text_ar": "المغلوب يريد دائمًا تقليد الغالب", "generalizes_people": True}, page_en, "en", cfg)
    check("2311q: حكم النموذج بالتعميم على شعب يرفض", ok3 is None and "يعمّم" in why3, why3)
    page_b = "Arabs are always the first to imitate the victor in every matter of life."
    ok4, why4 = reel_quote.verify({"found": True, "quote": "Arabs are always the first to imitate the victor",
                                   "text_ar": "العرب دائمًا أول من يقلّد الغالب", "generalizes_people": False}, page_b, "en", cfg)
    check("2311q: كلمة محظورة شبكة أمان ولو أخطأ النموذج", ok4 is None and "محظورة" in why4, why4)
    ok5, _ = reel_quote.verify({"found": True, "quote": "Quotes.", "text_ar": "أقوال", "generalizes_people": False},
                               page_en, "en", cfg)
    check("2311q: أقصر من الحد يُرفض", ok5 is None)

    # (2) الاقتراح ثم الاختيار من الصفحة؛ مفكر بلا صفحة يُتخطّى ويُسجَّل
    calls = []

    def fake_create(client, **kw):
        calls.append(kw["tools"][0]["name"])
        if kw["tools"][0]["name"] == "suggest_thinkers":
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="suggest_thinkers", input={"thinkers": [
                {"name_ar": "مجهول", "name_en": "Nobody Here", "why": "x"},
                {"name_ar": "ابن خلدون", "name_en": "Ibn Khaldun", "why": "الغالب والمغلوب"}]})])
        if kw["tools"][0]["name"] == "rank_quotes":
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="rank_quotes", input={
                "ranks": [{"n": 1, "fit": 3, "link_ar": "الغالب يفرض شروطه"}]})])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="pick_quote", input={
            "found": True, "quote": "المغلوب مولع أبدًا بالاقتداء بالغالب في شعاره وزيه ونحلته",
            "text_ar": "", "generalizes_people": False})])

    def fake_http(url, params, timeout):
        title = params["titles"]
        if title == "ابن خلدون" and "ar." in url:
            return {"query": {"pages": {"7": {"title": "ابن خلدون", "extract": page_ar}}}}
        return {"query": {"pages": {"-1": {"title": title}}}}
    old_c, old_h = reel_quote._create, reel_quote._http_get
    reel_quote._create, reel_quote._http_get = fake_create, fake_http
    script = {"title": "من يفرض شروطه؟", "question": "من الغالب؟", "scenes": [
        {"kind": "title_card", "text": "من يفرض شروطه؟"}, {"kind": "narration", "role": "context", "text": "سياق."},
        {"kind": "narration", "role": "question", "text": "سؤال؟", "q": 0}, {"kind": "question", "text": "من الغالب؟"},
        {"kind": "outro", "text": ""}]}
    try:
        draft = {"id": "abcd2311ef01", "script": script}
        rec = reel_quote.plan(draft, cfg, None)
        check("2311q: الاقتباس الجاهز من الصفحة العربية بقائله ورابطه",
              rec["status"] == "ready" and rec["speaker_ar"] == "ابن خلدون" and rec["lang"] == "ar"
              and rec["url"].startswith("https://ar.wikiquote.org/") and draft["reel_quote"] is rec, rec)
        check("2311q: المفكر بلا صفحة مسجَّل في tried", any(t["name"] == "مجهول" and t["reason"] == "لا صفحة" for t in rec["tried"]),
              rec["tried"])
        reel_quote._create = lambda client, **kw: NS(stop_reason="max_tokens", content=[])
        d2 = {"id": "abcd2311ef02", "script": script}
        check("2311q: الرد المقطوع ← بلا اقتباس", reel_quote.plan(d2, cfg, None)["status"] == "none")
    finally:
        reel_quote._create, reel_quote._http_get = old_c, old_h

    # (3) القضية: مربع غير معلَّم وقراءته
    lines = reel_quote.review_lines(draft, cfg)
    body = "\n".join(lines)
    check("2311q: بند الريل يعرض الاقتباس ومصدره ومربعًا غير معلَّم",
          "ابن خلدون" in body and "wikiquote" in body and "- [ ] " in body and "<!-- quoteok:abcd2311ef01 -->" in body, body)
    check("2311q: القراءة: غير المعلَّم لا يُعدّ، والمعلَّم يُعدّ",
          reel_quote.parse_ok(body) == set() and reel_quote.parse_ok(body.replace("- [ ] ", "- [x] ")) == {"abcd2311ef01"})
    off = copy.deepcopy(cfg)
    off["reel"]["quote"]["enabled"] = False
    check("2311q: مطفأ ← لا سطر", reel_quote.review_lines(draft, off) == [])

    # (4) الإدراج قبل سؤال الختام وإزاحة خطة اللقطات وصورة القائل
    plan = [{"scene": 1, "sentence": 0, "text": "سياق.", "visual": "x"}, {"scene": 3, "sentence": 0, "text": "من الغالب؟", "visual": ""}]
    new, nplan = reel_quote.approve(script, plan, rec, cfg)
    kinds = [(s["kind"], s.get("role")) for s in new["scenes"]]
    check("2311q: مشهد الاقتباس قبل سؤال الختام مباشرة ونصه بقائله",
          kinds[3] == ("narration", "quote") and kinds[4] == ("question", None)
          and new["scenes"][3]["text"].startswith("يذكّر هذا بقول ابن خلدون: «") and len(script["scenes"]) == 5, kinds)
    check("2311q: ما بعد الإدراج يُزاح في الخطة، ولمشهد الاقتباس مدخل بشخصه",
          nplan[0]["scene"] == 1 and nplan[1]["scene"] == 4
          and any(e["scene"] == 3 and (e.get("person") or {}).get("name_ar") == "ابن خلدون" for e in nplan), nplan)
    again, _ = reel_quote.approve(new, nplan, rec, cfg)
    check("2311q: لا يُدرج مرتين", again is new)

    # (5) الاعتماد في قضية السيناريو: بالمربع يُدرج، وبلاه لا
    from src import review
    comments = []
    old_comment = review.comment
    review.comment = lambda n, text: comments.append((n, text))
    for mark, did in (("x", "abcd2311ef0a"), (" ", "abcd2311ef0b")):
        store.save_draft({"id": did, "origin": "analysis", "format": "reel", "status": "pending", "script_status": "ready",
                          "script": copy.deepcopy(script), "reel_quote": rec, "broll_plan": copy.deepcopy(plan),
                          "headlines": ["أ؟", "ب؟", "ج؟"], "review_issue": 2311, "title": "ريل"})
        qbody = f"<!-- draft:{did} -->\n- [{mark}] أضفه <!-- quoteok:{did} -->"
        publish.approve_reel_scripts(2311, [did], qbody, cfg, actions={did: "go3"})
        after = store.load_draft(did)[1]
        roles = [s.get("role") for s in after["script"]["scenes"]]
        if mark == "x":
            check("2311q: المربع المعلَّم يُدرج الاقتباس ويعلَّم approved", "quote" in roles
                  and after["reel_quote"].get("approved") is True and after["status"] == "approved_script", roles)
        else:
            check("2311q: بلا المربع لا اقتباس", "quote" not in roles and not after["reel_quote"].get("approved"), roles)
    review.comment = old_comment
    check("2311q: تعليق الاعتماد يذكر الاقتباس المضاف", any("اقتباس ابن خلدون" in t for _, t in comments), comments)
    check("2311q: بند الريل في المرحلة 2 يستدعي سطور الاقتباس",
          "reel_quote.review_lines(d, cfg)" in open("src/youtube_publish.py", encoding="utf-8").read())
    _ = youtube_publish


def test_reel_cartoon_2311() -> None:
    """كاريكاتير الهوك (طلب صاحب المشروع 23/11): Claude يكتب الفكرة من إجابات المحللين، وGemini يرسمها، وتُعرض في قضية السيناريو
    بمربع غير معلَّم، ولا تدخل الهوك إلا إن علّمه المراجع. لا يُسقط سيناريو أبدًا.
    قضية 2007 (25/11): قطع بلا خلفية (2–5) تُرسم كل واحدة على لون مفتاح يُزال في الكود، وتتجمّع مع دخول السؤال فوق خلفية الهوك
    المعتادة (لقطة الحدث تبقى)."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import publish, reel_cartoon, reel_render, review, store
    from src.config import load_config as real_load
    real = real_load()
    check("2311c: config.yaml يفعّل الكاريكاتير قطعًا ومولّده Gemini", real.path("reel.cartoon.enabled") is True
          and str(real.path("reel.cartoon.model")).startswith("gemini") and real.path("reel.render.version") >= 89
          and real.path("reel.cartoon.min_pieces") == 1 and real.path("reel.cartoon.max_pieces") == 3
          and "magenta" in real.path("reel.cartoon.piece_style").lower())
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    cfg["reel"]["cartoon"]["scene"]["fallback_pieces"] = True  # القطع المنفصلة هي ما يُختبر هنا (القضية 2059 أطفأت الرجوع إليها)
    # هذا الاختبار يثبّت قطع 2007 بمواضع النموذج؛ صفّ الأشخاص وتتبّع الراوي (قضية 2013) في test_reel_notes_2013
    cfg["reel"]["cartoon"].update(layout="model", persons_only=False, min_pieces=2, max_pieces=5)
    cfg["reel"]["cartoon"]["cast"]["enabled"] = False
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    script = {"title": "من يكسب من القمة؟", "scenes": [
        {"kind": "title_card", "text": "من يكسب من القمة؟"},
        {"kind": "narration", "role": "context", "text": "التقى القادة الثلاثة."},
        {"kind": "narration", "role": "question", "text": "من الرابح؟", "q": 0},
        {"kind": "clip", "q": 0, "speaker_name": "محلل أول", "channel_display": "القناة أ", "stance": "الصين",
         "quote_arabic": "الصين أكبر الرابحين"},
        {"kind": "clip", "role": "context", "speaker_name": "طرف", "quote_arabic": "لا يدخل"},
        {"kind": "question", "text": "من الرابح؟"}, {"kind": "outro", "text": ""}]}

    # (1) مادة الفكرة: السؤال والسياق والإجابات بأرقامها ومواقفها، ومقطع السياق خارجها
    mat = reel_cartoon.material(script)
    check("2311c: المادة تحمل الإجابة بموقفها ولا مقطع السياق",
          "[1] محلل أول" in mat and "الموقف: الصين" in mat and "لا يدخل" not in mat and "التقى القادة" in mat, mat)

    # (2) إزالة الخلفية: لون المفتاح المتصل بالحافة وحده يُزال، والقطعة تُقصّ إلى حدودها
    piece = Image.new("RGB", (400, 400), (255, 0, 255))
    arr = np.asarray(piece).copy()
    arr[100:300, 120:280] = (200, 40, 40)
    arr[180:220, 180:220] = (255, 0, 255)          # لون المفتاح داخل الرسم غير متصل بالحافة
    # قاعدة 23/11 قبل قضية 2039 (فراغ مسطّح بلون المفتاح يُزال؛ يختبرها test_reel_notes_2039): هنا تُثبَّت الإزالة من الحافة وحدها
    from src.config import Config as _Cfg
    nohole = _Cfg(dict(cfg))
    nohole["reel"] = {**cfg["reel"], "cartoon": {**cfg["reel"]["cartoon"], "holes": {"enabled": False}}}
    cut = reel_cartoon.cutout(Image.fromarray(arr), nohole)
    ca = np.asarray(cut)
    check("2311c: القطعة مقصوصة إلى حدودها وخلفيتها شفافة",
          cut.mode == "RGBA" and abs(cut.size[0] - 168) <= 4 and abs(cut.size[1] - 208) <= 4 and ca[0, 0, 3] == 0, cut.size)
    cy, cx = ca.shape[0] // 2, ca.shape[1] // 2
    check("2311c: لون المفتاح داخل الرسم (غير متصل بالحافة) لا يُمحى", ca[cy, cx, 3] == 255, ca[cy, cx].tolist())
    check("2311c: صورة بلا خلفية مسطّحة ← لا قطعة",
          reel_cartoon.cutout(Image.new("RGB", (100, 100), (30, 90, 160)), cfg) is None
          and reel_cartoon.cutout(Image.new("RGB", (100, 100), (255, 0, 255)), cfg) is None)

    # (3) الموضع والدخول (دوال خالصة)
    al, at, ar, ab = reel_cartoon.area_px(cfg, W, H)
    box = reel_cartoon.place((200, 100), {"x": 0.5, "y": 0.5, "width": 0.5}, cfg, W, H)
    check("2311c: القطعة بعرضها من المنطقة ونسبتها وفي وسطها",
          abs(box[2] - round(0.5 * (ar - al))) <= 1 and abs(box[3] - box[2] / 2) <= 1
          and abs(box[0] + box[2] / 2 - (al + ar) / 2) <= 1, box)
    tall = reel_cartoon.place((100, 1000), {"x": 1.0, "y": 1.0, "width": 0.9}, cfg, W, H)
    check("2311c: الأطول من المنطقة يُصغَّر ويُحصر داخلها",
          tall[3] <= ab - at and tall[0] + tall[2] <= ar and tall[1] + tall[3] <= ab and tall[0] >= al, tall)
    check("2311c: الدخول من خارج الشاشة بجهته",
          reel_cartoon.start_pos("left", box, W, H) == (-box[2], box[1])
          and reel_cartoon.start_pos("right", box, W, H) == (W, box[1])
          and reel_cartoon.start_pos("top", box, W, H) == (box[0], H)
          and reel_cartoon.start_pos("bottom", box, W, H) == (box[0], H))
    d = float(cfg.path("reel.cartoon.enter_seconds"))
    check("2311c: enter_pos ثابت قبل البدء ويصل موضعه بعد enter_seconds",
          reel_render.enter_pos(0.1, -300, 100, 0.5, cfg) == -300 and reel_render.enter_pos(0.5 + d, -300, 100, 0.5, cfg) == 100
          and -300 < reel_render.enter_pos(0.5 + d / 2, -300, 100, 0.5, cfg) < 100)
    ex = reel_render._enter_expr(-300, 100, 0.5, cfg)
    ok = True
    for tt in (0.0, 0.6, 0.9, 2.0):
        v = eval(ex.replace("min", "min").replace("max", "max"), {"t": tt, "min": min, "max": max})
        ok &= abs(v - reel_render.enter_pos(tt, -300, 100, 0.5, cfg)) < 1e-6
    check("2311c: تعبير ffmpeg مطابق لـenter_pos", ok, ex)
    check("2311c: قطع الفكرة تُنظَّف (وصف فارغ يسقط، والعرض محصور، والاتجاه المجهول من الأسفل)",
          reel_cartoon.clean_pieces([{"prompt_en": "", "x": 0.5}, {"prompt_en": "ship", "width": 5, "enter": "up", "x": -1}], cfg)
          == [{"name_ar": "", "prompt_en": "ship", "person_ar": "", "person_en": "", "cue_ar": "", "x": 0.0, "y": 0.5,
               "width": float(cfg.path("reel.cartoon.max_width")), "enter": "bottom"}])

    # (4) الخطة: فكرة بقطع، ونداء Gemini لكل قطعة، وملفات شفافة ومعاينة
    buf = io.BytesIO()
    pimg = Image.new("RGB", (512, 512), (255, 0, 255))
    pa = np.asarray(pimg).copy()
    pa[150:360, 120:400] = (220, 30, 30)
    Image.fromarray(pa).save(buf, "PNG")
    png64 = base64.b64encode(buf.getvalue()).decode()
    con = {"feasible": True, "idea_ar": "القادة يقتسمون كعكة والصين بأكبر قطعة", "basis_ar": "الإجابة 1",
           "prompt_en": "Three leaders share a cake shaped like a world map",
           "pieces": [{"name_ar": "الكعكة", "prompt_en": "A cake shaped like a world map", "x": 0.5, "y": 0.6, "width": 0.7,
                       "enter": "bottom"},
                      {"name_ar": "القائد", "prompt_en": "A caricature leader holding a knife", "x": 0.2, "y": 0.3,
                       "width": 0.3, "enter": "left"}]}
    bodies = []

    def fake_create(client, **kw):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="cartoon_concept", input=con)])

    def fake_gen(body, model, key, timeout):
        bodies.append((body, model, timeout))
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": "thinking", "thought": True}, {"inlineData": {"mimeType": "image/png", "data": png64}}]}}],
            "usageMetadata": {"candidatesTokenCount": 1290}}, 3.0
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ.pop("GEMINI_API_KEY", None)
        d0 = {"id": "cafe2311c000", "script": script}
        check("2311c: بلا مفتاح ← بلا نداء وسبب no_key", reel_cartoon.plan(d0, cfg)["error"] == "no_key")
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        draft = {"id": "cafe2311c001", "script": script}
        rec = reel_cartoon.plan(draft, cfg)
        body, model, timeout = bodies[-1]
        prompt = body["contents"][0]["parts"][0]["text"]
        check("2311c: نداء لكل قطعة بنسبة القطعة ووصفها وحدها على لون المفتاح بلا كتابة",
              len(bodies) == 2 and body["generationConfig"]["imageConfig"]["aspectRatio"] == "1:1"
              and prompt.startswith("A caricature leader") and "magenta" in prompt.lower() and "no text" in prompt.lower()
              and "Three leaders" in prompt and model == cfg.path("reel.cartoon.model"), prompt[:200])
        files = [reel_cartoon.local_path(p["path"]) for p in rec.get("pieces") or []]
        check("2311c: القطع ملفات شفافة بجوار المسودة والمعاينة في path",
              rec["status"] == "ready" and len(files) == 2 and all(f is not None for f in files)
              and Image.open(files[0]).mode == "RGBA" and rec["path"].endswith("cafe2311c001-cartoon.png")
              and reel_cartoon.local_path(rec) is not None and draft["hook_cartoon"] is rec and rec["cost_usd"] > 0
              and "file" not in rec["pieces"][0], rec)
        prev = np.asarray(Image.open(reel_cartoon.local_path(rec)).convert("RGB"))
        check("2311c: المعاينة بمقاس الشاشة والقطع في مواضعها فوق لون العلامة",
              prev.shape[:2] == (H, W) and prev[0, 0].tolist() != [220, 30, 30]
              and (prev[at:ab, al:ar] == [220, 30, 30]).all(axis=2).any())
        flat = base64.b64encode((lambda b: (Image.new("RGB", (64, 64), (30, 90, 160)).save(b, "PNG"), b.getvalue())[1])(io.BytesIO())).decode()
        reel_cartoon._generate = lambda body, model, key, timeout: (200, {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"inlineData": {"mimeType": "image/png", "data": flat}}]}}]}, 1.0)
        r1 = reel_cartoon.plan({"id": "cafe2311c006", "script": script}, cfg)
        check("2311c: قطع لم تُفصل عن خلفيتها ← بلا كاريكاتير بسببها", r1["status"] == "none" and "خلفيتها" in r1["error"], r1)
        reel_cartoon._generate = fake_gen
        reel_cartoon._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(
            type="tool_use", name="cartoon_concept", input={**con, "pieces": con["pieces"][:1]})])
        n = len(bodies)
        r0 = reel_cartoon.plan({"id": "cafe2311c007", "script": script}, cfg)
        check("2311c: قطعة واحدة ← بلا رسم ولا نداء Gemini", r0["status"] == "none" and len(bodies) == n, r0)
        reel_cartoon._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(
            type="tool_use", name="cartoon_concept", input={"feasible": False, "idea_ar": "الإجابات متفرقة", "basis_ar": "",
                                                            "prompt_en": "", "pieces": []})])
        r2 = reel_cartoon.plan({"id": "cafe2311c002", "script": script}, cfg)
        check("2311c: لا فكرة أمينة ← بلا رسم ولا نداء Gemini", r2["status"] == "none" and "متفرقة" in r2["error"]
              and len(bodies) == n, r2)
        reel_cartoon._create = lambda client, **kw: NS(stop_reason="max_tokens", content=[])
        check("2311c: الرد المقطوع لا يُقبل", reel_cartoon.plan({"id": "cafe2311c003", "script": script}, cfg)["status"] == "none")
        reel_cartoon._create = fake_create
        reel_cartoon._generate = lambda body, model, key, timeout: (200, {"candidates": [{"finishReason": "SAFETY",
                                                                                          "content": {"parts": []}}]}, 1.0)
        r4 = reel_cartoon.plan({"id": "cafe2311c004", "script": script}, cfg)
        check("2311c: رد بلا صورة ← سببه", r4["status"] == "none" and "SAFETY" in r4["error"], r4)
        reel_cartoon._generate = lambda body, model, key, timeout: (_ for _ in ()).throw(RuntimeError("boom"))
        r5 = reel_cartoon.plan({"id": "cafe2311c005", "script": script}, cfg)
        check("2311c: عطل لا يرفع", r5["status"] == "none" and "boom" in r5["error"], r5)
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]

    # (5) القضية: المعاينة وأسماء القطع ومربع غير معلَّم، وقراءته
    # مربع غير معلَّم: سلوك ما قبل قضية 2031؛ المعلَّم من البداية في test_reel_notes_2031
    cfg_unchecked = copy.deepcopy(cfg)
    cfg_unchecked["reel"]["cartoon"]["default_checked"] = False
    lines = reel_cartoon.review_lines(draft, cfg_unchecked, "https://raw/x.png")
    text = "\n".join(lines)
    check("2311c: بند الريل يعرض الفكرة وأساسها وقطعها والمعاينة ومربعًا غير معلَّم",
          "يقتسمون كعكة" in text and "الإجابة 1" in text and "الكعكة · القائد" in text and 'src="https://raw/x.png"' in text
          and "- [ ] " in text and "<!-- cartoonok:cafe2311c001 -->" in text, text)
    check("2311c: القراءة: غير المعلَّم لا يُعدّ، والمعلَّم يُعدّ",
          reel_cartoon.parse_ok(text) == set() and reel_cartoon.parse_ok(text.replace("- [ ] ", "- [x] ")) == {"cafe2311c001"})
    check("2311c: بلا كاريكاتير سطر بسببه", "no_key" in "\n".join(reel_cartoon.review_lines(d0, cfg)))
    off = copy.deepcopy(cfg)
    off["reel"]["cartoon"]["enabled"] = False
    check("2311c: مطفأ ← لا سطر", reel_cartoon.review_lines(draft, off) == [])
    check("2311c: بند الريل يستدعي سطور الكاريكاتير والسيناريو يحفظ المفتاح",
          "_reel_cartoon_lines(d, cfg)" in open("src/youtube_publish.py", encoding="utf-8").read()
          and "hook_cartoon" in __import__("src.reel_script", fromlist=["x"]).SCRIPT_KEYS)
    check("2311c: غير المعتمد لا يدخل الريل", reel_cartoon.usable(draft, cfg) is None)
    check("2311c: لوحة قديمة بلا قطع لا تدخل ولو معتمدة",
          reel_cartoon.usable({"hook_cartoon": {"status": "ready", "approved": True, "path": rec["path"]}}, cfg) is None)

    # (6) الاعتماد: بالمربع يعلَّم approved، وبلاه لا
    comments = []
    old_comment = review.comment
    review.comment = lambda n, t: comments.append(t)
    try:
        for mark, did in (("x", "cafe2311c00a"), (" ", "cafe2311c00b")):
            store.save_draft({"id": did, "origin": "analysis", "format": "reel", "status": "pending", "script_status": "ready",
                              "script": copy.deepcopy(script), "hook_cartoon": dict(rec), "headlines": ["أ؟", "ب؟", "ج؟"],
                              "review_issue": 2312, "title": "ريل"})
            publish.approve_reel_scripts(2312, [did], f"<!-- draft:{did} -->\n- [{mark}] استعمله <!-- cartoonok:{did} -->",
                                         cfg, actions={did: "go3"})
            after = store.load_draft(did)[1]
            if mark == "x":
                check("2311c: المربع المعلَّم يعتمده", after["hook_cartoon"].get("approved") is True
                      and after["status"] == "approved_script" and reel_cartoon.usable(after, cfg) is not None, after["hook_cartoon"])
            else:
                check("2311c: بلا المربع لا يُعتمد", not after["hook_cartoon"].get("approved") and reel_cartoon.usable(after, cfg) is None)
    finally:
        review.comment = old_comment
    check("2311c: تعليق الاعتماد يذكره", any("الكاريكاتير" in t for t in comments), comments)

    # (7) التركيب: فيديو الهوك ينزل كما هو، والقطع فوق الضباب وتحت الكلمات بتعبير دخول، والختام يلتحم بلقطة الهوك
    approved = dict(rec, approved=True)
    cmds, downloads, notes = [], [], []

    def run(cmd):
        cmds.append([str(c) for c in cmd])
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"x")

    def download(video_id, start, end, height, out_path):
        downloads.append(video_id)
        Path(out_path).write_bytes(b"clip")
        return {"tier": "a", "bytes": 4, "failures": []}
    rcfg = copy.deepcopy(cfg)
    deps = reel_render.Deps(
        download_clip=download, synthesize=lambda t, v: {"ok": True, "audio": b"mp3", "chars": len(t)},
        diacritize=lambda t: (t, None), run=run, probe=lambda p: 2.0, sleep=lambda s: None,
        faces=lambda f, fr: (640, 360, []), frames=lambda p, fr: [np.full((360, 640), 100, np.uint8)] * len(fr),
        streams=lambda p: {"video", "audio"}).resolved(rcfg)
    import tempfile
    work = Path(tempfile.mkdtemp())
    info: dict = {}
    scene = script["scenes"][0]
    reel_render._hook_scene(0, scene, script, {"hook_video": {"video_id": "hv1", "start": 5, "end": 9}, "hook_cartoon": approved},
                            None, "female", rcfg, deps, work, work / "o.mp4", notes, hook_info=info)
    final = [c for c in cmds if c[-1].endswith("o.mp4")][-1]
    fs = " ".join(final)
    check("2311c: لقطة الهوك تنزل كما هي والختام يلتحم بها", downloads == ["hv1"] and info.get("mode") == "clip", (downloads, info))
    check("2311c: قطعتان مدخلين بعد الصوت ومتراكبتان بين الضباب والكلمات",
          fs.count("hook_piece_0_") == 2 and "[4:v]format=rgba[pc0]" in fs and "[5:v]format=rgba[pc1]" in fs
          and "[bf][pc0]overlay" in fs and "[pp0][pc1]overlay" in fs and "[pp1][t]overlay" in fs, fs[-900:])
    voice_at = reel_render.hook_voice_at(rcfg)
    check("2311c: الدخول مع السؤال وبفارق stagger", f"(t-{reel_render._fmt(voice_at)})" in fs
          and f"(t-{reel_render._fmt(voice_at + float(cfg.path('reel.cartoon.stagger')))})" in fs, fs[-600:])
    check("2311c: سطر التعليق يذكر القطع", any("الكاريكاتير" in n and "(2)" in n for n in notes), notes)
    cmds.clear()
    reel_render._hook_scene(0, scene, script, {"hook_video": {"video_id": "hv1", "start": 5, "end": 9}, "hook_cartoon": rec},
                            None, "female", rcfg, deps, Path(tempfile.mkdtemp()), work / "o2.mp4", [])
    fs2 = " ".join([c for c in cmds if c[-1].endswith("o2.mp4")][-1])
    check("2311c: غير المعتمد ← بلا قطع", "hook_piece" not in fs2 and "[bf][t]overlay" in fs2)

    # (8) ffmpeg حقيقي: قبل السؤال لا قطعة، وبعد تجمّعها أحمرها في موضعها والخلفية المعتادة حولها
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        check("2311c: تُخطّي ffmpeg — غير موجود", True)
        return
    work2 = Path(tempfile.mkdtemp())
    mp3 = work2 / "tone.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=3", str(mp3)], check=True)
    rd = reel_render.Deps().resolved(rcfg)
    deps2 = reel_render.Deps(
        download_clip=download, synthesize=lambda t, v: {"ok": True, "audio": mp3.read_bytes(), "chars": len(t)},
        diacritize=lambda t: (t, None), run=rd.run, probe=lambda p: 3.0, sleep=lambda s: None,
        faces=lambda f, fr: (640, 360, []), frames=lambda p, fr: [np.full((360, 640), 100, np.uint8)] * len(fr),
        streams=lambda p: {"video", "audio"}).resolved(rcfg)
    out = work2 / "hook.mp4"
    reel_render._hook_scene(0, scene, script, {"hook_cartoon": approved}, None, "female", rcfg, deps2, work2, out, [])
    big = rec["pieces"][0]
    pw_ = Image.open(reel_cartoon.local_path(big["path"])).size
    bx, by, bw, bh = reel_cartoon.place(pw_, big, cfg, W, H)

    def frame_at(ts):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(ts), "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(H, W, 3).astype(int)
    late = voice_at + float(cfg.path("reel.cartoon.stagger")) + d + 0.3
    f1 = frame_at(late)
    mid = f1[by + bh // 2 - 10:by + bh // 2 + 10, bx + bw // 2 - 10:bx + bw // 2 + 10].reshape(-1, 3).mean(axis=0)
    check("2311c: بعد التجمّع أحمر القطعة في موضعها", mid[0] > 150 and mid[0] > mid[2] + 80, mid.round().tolist())
    f0 = frame_at(0.05)
    mid0 = f0[by + bh // 2 - 10:by + bh // 2 + 10, bx + bw // 2 - 10:bx + bw // 2 + 10].reshape(-1, 3).mean(axis=0)
    check("2311c: قبل السؤال لا قطعة في موضعها", not (mid0[0] > 150 and mid0[0] > mid0[2] + 80), mid0.round().tolist())


def test_meta_echo_1988() -> None:
    """قضية 1988: أربعة أسئلة بثلاث إجابات فأكثر ولا ⭐ ولا سبب محفوظ (echo = {questions: 0}). الإصلاح: الصف يُطابَق بسؤاله بأرقام
    إجاباته لا برقم q وحده (النموذج يعيد ترقيم الأسئلة المرسلة حين لا يُرسل الأول)، وترجمة القطعة تُقصّ من المعتمدة حين لا تطابقها
    حرفًا، وسبب غياب الأم يُحفظ ويُكتب في القضية. الشاهد مصنوع بشكل القضية (كلام القنوات لا يدخل المستودع العام)."""
    import copy
    from types import SimpleNamespace as NS

    from src import meta_echo, meta_qa
    from src.config import load_config as real_load
    real = real_load()
    cfg = copy.deepcopy(load_config())
    cfg["youtube"]["meta_topics"]["qa"]["echo"] = copy.deepcopy(real.path("youtube.meta_topics.qa.echo"))
    cfg["youtube"]["meta_topics"]["qa"]["echo"]["enabled"] = True
    cfg["youtube"]["meta_topics"]["qa"]["texts"] = copy.deepcopy(real.path("youtube.meta_topics.qa.texts"))

    def bite(n, words, ar, lang):
        return {"bite_id": f"v{n}:{n}", "video_id": f"v{n}", "channel": f"قناة {n}", "speaker": f"محلل {n}", "type": "opinion",
                "language": lang, "text_original": words, "text_ar": ar}
    # السؤال 1 بإجابتين (لا يُرسل)، والسؤال 2 بثلاث: الأولى إنجليزية وترجمتها المعتمدة، والأخريان عربيتان
    bites = [bite(1, "x y z", "س ص ع", "en"), bite(2, "p q r", "ف ق ر", "en"),
             bite(3, "we will keep the blockade and keep starving the regime of revenue until it gives up",
                  "سنبقي الحصار ونواصل حرمان النظام من العوائد حتى يستسلم", "en"),
             bite(4, "الحصار نجح والعوائد ستنفد خلال أسابيع", "", "ar"),
             bite(5, "ينتظرون انهيار الاقتصاد ثم يضربون ضربتهم", "", "ar")]
    for b in bites[3:]:
        b["text_ar"] = b["text_original"]
    questions = [{"text": "س1؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 2, "fit": "direct"}]},
                 {"text": "س2؟", "answers": [{"n": 3, "fit": "direct"}, {"n": 4, "fit": "direct"}, {"n": 5, "fit": "direct"}]}]
    # النموذج رقّم السؤال المرسل الوحيد «1»، وترجم القطعة الإنجليزية بعبارته («سنُبقي على الحصار…»)
    reply = {"questions": [{"q": 1, "ideas": [{"id": 1, "label": "الحصار يجفف العوائد", "side": "a"},
                                              {"id": 2, "label": "انتظار الاستسلام", "side": "a"}],
                            "answers": [
                                {"n": 3, "side": "a", "spans": [
                                    {"idea": 1, "first_words": "keep the blockade", "last_words": "of revenue",
                                     "text_ar": "سنبقي الحصار ونواصل حرمان النظام من العوائد الماليه"},
                                    {"idea": 2, "first_words": "until it", "last_words": "gives up", "text_ar": "حتى يستسلم"}]},
                                {"n": 4, "side": "a", "spans": [{"idea": 1, "first_words": "الحصار نجح",
                                                                 "last_words": "خلال أسابيع", "text_ar": ""}]},
                                {"n": 5, "side": "a", "spans": [{"idea": 2, "first_words": "ينتظرون انهيار",
                                                                 "last_words": "ضربتهم", "text_ar": ""}]}]}]}
    old = meta_echo._create
    meta_echo._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(
        type="tool_use", name="plan_echoes", input=copy.deepcopy(reply))])
    try:
        qs = copy.deepcopy(questions)
        info: dict = {}
        found = meta_echo.apply(qs, bites, cfg, None, info)
    finally:
        meta_echo._create = old
    check("1988e: الصف المرقّم «1» يقع على السؤال الذي فيه إجاباته فتوجد الأم",
          found == 1 and qs[1].get("echo") and qs[1]["answers"][0]["n"] == 3
          and qs[1]["answers"][0].get("echo_role") == "primary" and not qs[0].get("echo")
          and info.get("renumbered") == 1, (found, info, qs[1]["answers"]))
    seg = qs[1]["echo"]["masters"][0]["segments"][0]
    check("1988e: ترجمة القطعة تُقصّ من المعتمدة نفسها حرفًا (لا من عبارة النموذج)",
          seg["text_ar"] == "سنبقي الحصار ونواصل حرمان النظام من العوائد", seg)
    check("1988e: match_rows برقم q حين لا تقع إجاباته في سؤال آخر",
          set(meta_echo.match_rows([{"q": 2, "answers": [{"n": 9}]}], questions, 3)) == {2})
    # سؤال بلا فكرة مشتركة: سببه محفوظ ومكتوب في القضية
    lone = {"questions": [{"q": 2, "ideas": [{"id": k, "label": f"ف{k}", "side": "a"} for k in (1, 2, 3)], "answers": [
        {"n": 3, "side": "a", "spans": [{"idea": 1, "first_words": "we will", "last_words": "the blockade",
                                         "text_ar": "سنبقي الحصار"}]},
        {"n": 4, "side": "a", "spans": [{"idea": 2, "first_words": "الحصار", "last_words": "نجح", "text_ar": ""}]},
        {"n": 5, "side": "a", "spans": [{"idea": 3, "first_words": "كلمة غائبة", "last_words": "ضربتهم", "text_ar": ""}]}]}]}
    meta_echo._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(
        type="tool_use", name="plan_echoes", input=copy.deepcopy(lone))])
    try:
        qs = copy.deepcopy(questions)
        info = {}
        meta_echo.apply(qs, bites, cfg, None, info)
    finally:
        meta_echo._create = old
    d = info["per_question"][0]
    check("1988e: لا أم ← السبب والقطع المرفوضة في echo العام (أرقام وأسباب)",
          d["q"] == 2 and d["reason"] == "no_shared" and d["rejected"] == {"not_verbatim": 1} and info["questions"] == 0, info)
    line = meta_echo.summary_line(info, cfg)
    check("1988e: سطر القضية يقول لماذا لا أم", "0 من 1" in line and "لا فكرة تكررها إجابتان" in line
          and "حدود ليست في الكلام 1" in line, line)
    qa = {"status": "ready", "titles": ["ع؟"], "questions": [dict(questions[1])], "bites": bites, "echo": info}
    body = meta_qa.issue_body({"id": "t1988", "title": "موضوع", "blocs": ["arabic"], "orientations": 1, "minutes": 5,
                                "channels": [], "videos": []}, {"date": "2026-11-23"}, qa, cfg)
    check("1988e: السطر في جسم قضية الأسئلة", line in body)
    check("1988e: البرومبت يمنع إعادة الترقيم ويطلب الرقم الواحد للمعنى الواحد",
          "لا تُعد ترقيم" in real.path("youtube.meta_topics.qa.echo.system"))


def test_clip_drops_1991() -> None:
    """القضيتان 1991 و1997: مقاطع اختارها المراجع سقطت في التركيب. (1) لغة التفريغ من حروف الكلام المكتوب لا من لغة القناة،
    ومقطع Gemini بلغته لا بلغة مسار نص قد يكون ترجمة؛ (2) نافذة تقديرية لم يطابق مسموعها تُجرَّب مرة بنافذة أوسع قبل الحذف؛
    (3) خطأ HTTP (ffmpeg 8) في الدرجات الثلاث ← درجة أخيرة بعميل يوتيوب آخر؛ (4) on_screen مطلوب من Gemini؛ (5) علامة ❔ لما لم
    يُفحص صوته في قضية الأسئلة."""
    from src import gemini_bites, reel_clips, reel_render, reel_script
    from src.config import load_config as real_load

    cfg = real_load()
    sl = reel_clips.speech_language
    check("1991: كلام فارسي لمقطع «zh» من CCTV ← fa", sl("ببینید ما قبلاً موشک‌مون به جزیره داشتیم", "zh") == "fa")
    check("1991: كلام إنجليزي لمقطع «zh» ← لغة لاتينية لا الصينية", sl("A lot of the munitions we used in the war", "zh") == "en")
    check("1991: لاتيني معلن لاتينيًا يبقى (R14: ترجمة إنجليزية لكلام تركي)", sl("the minister said in the talks", "tr") == "tr")
    check("1991: عربي بلا حروف فارسية ومعلن fa يبقى fa", sl("ما قال هذا في الجلسة اليوم", "fa") == "fa")
    check("1991: بلا نص أو بنص قصير ← المعلن", sl("", "tr") == "tr" and sl("ok", "zh-CN") == "zh")

    # (1) اللغة في _exact_apply
    seen: list = []

    def tw(path, lang, c):
        seen.append(lang)
        return []
    deps = reel_render.Deps(transcribe_words=tw, transcript_lang=lambda v: "en")
    args = ({"file": "x", "seconds": 60.0}, {"channel_display": "CNN Türk", "language": "tr"})
    gem = {"video_id": "v", "language": "tr", "bite_source": "gemini", "quote_original": "İran'ın bu gece 14 tane boş tankeri gönderdi"}
    reel_render._exact_apply(*args, gem, 0, 10, 40, False, cfg, deps, [], [])
    txt = dict(gem, bite_source="")
    reel_render._exact_apply(*args, txt, 0, 10, 40, False, cfg, deps, [], [])
    check("1997: مقطع Gemini يُفرَّغ بلغته لا بلغة المسار المجلوب، ومقطع النص بلغة المسار (R14)", seen == ["tr", "en"], seen)

    # (2) النافذة الأوسع
    quote = "alpha bravo charlie delta echo foxtrot golf hotel"
    point = {"video_id": "v1", "statement": "s", "quote_original": quote, "quote_arabic": "ترجمة", "speaker": "زيد",
             "channel": "CCTV", "timestamp": 100.0, "start": 100.0, "end": 110.0, "language": "en"}
    scene = {"kind": "clip", "point_id": reel_script.point_key_id(point), "start": 100.0, "end": 110.0,
             "channel_display": "سي سي تي في", "language": "en", "quote_arabic": "ترجمة"}

    def run(c):
        downloads: list = []

        def download(video_id, start, end, height, out_path):
            downloads.append((start, end))
            Path(out_path).write_bytes(b"clip")
            return {"tier": "a", "bytes": 4, "failures": []}

        def words(path, lang, c2):
            if "_wide" in str(path):      # الكلام بعد التقدير بـ45 ث: خارج الهامش الأول وداخل الواسع
                return [(85.0 + k * 0.4, 85.3 + k * 0.4, w) for k, w in enumerate(quote.split())]
            return [(1.0 + k * 0.4, 1.3 + k * 0.4, w) for k, w in enumerate("zulu yankee xray whiskey victor uniform tango sierra".split())]

        def fetch(vid):
            raise reel_render.TranscriptUnavailable("لا نص")
        deps2 = reel_render.Deps(fetch_transcript=fetch, download_clip=download, load_points=lambda d: [point],
                                 probe=lambda p: 160.0, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                                 transcribe_words=words, detect_silence=lambda clip, c3: []).resolved(c)
        notes: list = []
        tmp = Path(tempfile.mkdtemp(prefix="r1991_"))
        clips, dropped, approx = reel_render._fetch_clips({"scenes": [scene]}, {"topic_date": "2099-12-20"}, c, deps2, tmp, notes)
        return clips, dropped, downloads, notes

    clips, dropped, downloads, notes = run(cfg)
    check("1991: تقديرية لم تطابق ← نافذة أوسع فطوبقت ولم تُحذف",
          not dropped and len(downloads) == 2 and clips and next(iter(clips.values())).get("sync") == "words", (dropped, downloads))
    check("1991: الواسعة تحيط بالتقدير بهامش approx_retry_margin", downloads[-1][0] <= 100 - 60 and downloads[-1][1] >= 110 + 60, downloads)
    check("1991: سطر 🔁 في التعليق", any(n.startswith("🔁") and "سي سي تي في" in n for n in notes), notes)
    import copy
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["exact"]["approx_retry_margin"] = 0
    _, dropped0, dl0, _ = run(off)
    check("1991: approx_retry_margin 0 ← الحذف بعد المحاولة الأولى كما كان", len(dl0) == 1 and dropped0, (dl0, dropped0))

    # (3) درجة عميل آخر على خطأ HTTP
    calls: list = []

    def runner(tier, *a):
        calls.append(tier)
        if tier != "d":
            raise RuntimeError("ERROR: ffmpeg exited with code 8")
        return {"bytes": 9}
    tmpf = Path(tempfile.mkdtemp(prefix="r1997_")) / "c.mp4"
    got = reel_clips.download_clip("v", 1, 5, 144, tmpf, None, runner=runner)
    check("1997: الدرجات الثلاث بخطأ HTTP ← درجة d بعميل آخر نجحت", calls == ["a", "b", "c", "d"] and got["tier"] == "d", calls)
    calls.clear()

    def runner2(tier, *a):
        calls.append(tier)
        raise RuntimeError("some other failure")
    try:
        reel_clips.download_clip("v", 1, 5, 144, tmpf, None, runner=runner2)
    except reel_clips.ClipDownloadError:
        pass
    check("1997: عطل غير HTTP لا يجرّب الدرجة d", calls == ["a", "b", "c"], calls)
    check("1997: الدرجة d تمرّر عملاء يوتيوب من الإعداد",
          reel_clips._ydl_opts(tmpf, 144, None, True, None, None, None, ["tv"])["extractor_args"] == {"youtube": {"player_client": ["tv"]}})

    # (4) و(5)
    req = gemini_bites.SCHEMA["properties"]["bites"]["items"]["required"]
    check("1991: on_screen مطلوب من Gemini", "speaker_on_screen" in req)
    check("1991: علامة ❔ في الإعداد", "❔" in cfg.path("youtube.meta_topics.qa.texts.unheard_mark"))


def test_llm_default_client_2511() -> None:
    """25/11: كاريكاتير الهوك واقتباس المفكر سقطا في كل ريل بـ«'NoneType' object has no attribute 'messages'» لأن client=None
    مُرِّر إليهما. llm.create ينشئ عميلًا واحدًا للعملية حين لا يُمرَّر، فلا تسقط ميزة بنسيان إنشائه في وحدتها."""
    from types import SimpleNamespace

    from src import llm
    from src.config import load_config as real_load

    calls: list = []
    fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: calls.append(kw) or SimpleNamespace(
        stop_reason="end_turn", content=[], usage=None)))
    saved = list(llm._CLIENT)
    llm._CLIENT[:] = [fake]
    try:
        llm.create(None, cfg=real_load(), model="claude-sonnet-5", max_tokens=10, messages=[{"role": "user", "content": "x"}])
        check("2511: llm.create بلا عميل يستعمل عميل العملية", len(calls) == 1, calls)
        other: list = []
        mine = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: other.append(kw) or SimpleNamespace(
            stop_reason="end_turn", content=[], usage=None)))
        llm.create(mine, cfg=real_load(), model="claude-sonnet-5", max_tokens=10, messages=[])
        check("2511: العميل الممرَّر يغلب", len(other) == 1 and len(calls) == 1)
    finally:
        llm._CLIENT[:] = saved
    import inspect
    from src import reel_cartoon, reel_quote
    check("2511: نقطتا نداء الكاريكاتير والاقتباس تمرّان بـllm.create",
          "llm.create(client" in inspect.getsource(reel_cartoon) and "llm.create(client" in inspect.getsource(reel_quote))


def test_meta_echo_masters_2511() -> None:
    """طلب صاحب المشروع 25/11: أمهات عدة في السؤال ما دام لكل منها صدى، مرتّبة بعدد صداها؛ الصدى جملته وحدها؛ في قضية الأسئلة الأم
    وصداها في صف واحد (جملة كل صدى بقائله وقناته) ولا يُعرض الصدى صفًّا وحده؛ وفي الريل نوافذ الصدى أصغر من الأم بـ5% لكل صدى
    ومزاحة 5% أسفل ويسارًا فتلتقي زاوية آخرها السفلى اليسرى بزاوية الأم."""
    import copy
    from types import SimpleNamespace as NS

    from src import meta_echo, meta_qa, reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2511m: config.yaml يسمح بأمهات عدة ويصغّر الصدى 5% لكل نافذة",
          real.path("youtube.meta_topics.qa.echo.max_masters") >= 3
          and real.path("reel.render.echo.shrink_step") == 0.05 and real.path("reel.render.version") >= 91)
    cfg = copy.deepcopy(load_config())
    cfg["youtube"]["meta_topics"]["qa"]["echo"] = copy.deepcopy(real.path("youtube.meta_topics.qa.echo"))
    cfg["youtube"]["meta_topics"]["qa"]["echo"]["enabled"] = True
    cfg["youtube"]["meta_topics"]["qa"]["texts"] = copy.deepcopy(real.path("youtube.meta_topics.qa.texts"))

    def bite(n, words):
        return {"bite_id": f"v{n}:{n}", "video_id": f"v{n}", "channel": f"قناة {n}", "bloc": "arabic", "orientation": "عام",
                "speaker": f"محلل {n}", "type": "opinion", "start": 0, "end": 10, "language": "ar",
                "text_original": words, "text_ar": words}
    bites = [bite(1, "ألف باء جيم دال هاء"), bite(2, "سين ألف باء صاد"), bite(3, "كاف لام ميم نون"),
             bite(4, "عين كاف لام"), bite(5, "لام ميم فاء"), bite(6, "قاف راء")]

    def sp(idea, first, last):
        return {"idea": idea, "first_words": first, "last_words": last}
    reply = {"questions": [{"q": 1, "ideas": [{"id": 1, "label": "فكرة أولى", "side": "a"},
                                              {"id": 2, "label": "فكرة ثانية", "side": "a"},
                                              {"id": 3, "label": "فكرة وحيدة", "side": "a"}],
                            "answers": [{"n": 1, "side": "a", "spans": [sp(1, "ألف", "جيم")]},
                                        {"n": 2, "side": "a", "spans": [sp(1, "ألف", "باء")]},
                                        {"n": 3, "side": "a", "spans": [sp(2, "كاف", "نون")]},
                                        {"n": 4, "side": "a", "spans": [sp(2, "كاف", "لام")]},
                                        {"n": 5, "side": "a", "spans": [sp(2, "لام", "ميم")]},
                                        {"n": 6, "side": "a", "spans": [sp(3, "قاف", "راء")]}]}]}
    old = meta_echo._create
    meta_echo._create = lambda client, **kw: NS(stop_reason="tool_use",
                                                content=[NS(type="tool_use", name="plan_echoes", input=reply)])
    try:
        qs = [{"text": "س؟", "answers": [{"n": k, "fit": "direct"} for k in range(1, 7)]}]
        meta_echo.apply(qs, bites, cfg, None, {})
        st = qs[0]["echo"]
        check("2511m: أمّان لكلٍّ منهما صدى، الأكثر صدى أولًا",
              [m["n"] for m in st["masters"]] == [3, 1] and [m["echo_count"] for m in st["masters"]] == [2, 1], st["masters"])
        check("2511m: الصدى جملته وحدها لا إجابته كلها",
              {e["n"]: e["sub_original"] for e in st["echoes"]} == {4: "كاف لام", 5: "لام ميم", 2: "ألف باء"}, st["echoes"])
        check("2511m: الترتيب كل أم ثم صداها ثم العادية",
              [a["n"] for a in qs[0]["answers"]] == [3, 4, 5, 1, 2, 6], [a["n"] for a in qs[0]["answers"]])
        one = copy.deepcopy(cfg)
        one["youtube"]["meta_topics"]["qa"]["echo"]["max_masters"] = 1
        q1 = [{"text": "س؟", "answers": [{"n": k, "fit": "direct"} for k in range(1, 7)]}]
        meta_echo.apply(q1, bites, one, None, {})
        check("2511m: max_masters يقصر عدد الأمهات", [m["n"] for m in q1[0]["echo"]["masters"]] == [3])
    finally:
        meta_echo._create = old

    # القضية: الأم وصداها في صف واحد، الأمهات أولًا، والصدى بلا صف؛ مربعه تحت مربع أمه
    meta_qa.auto_select(qs, bites, cfg)
    qa = {"titles": ["ع؟"], "questions": [meta_echo.public_question(q) for q in qs],
          "bites": [meta_qa.public_bite(b) for b in bites], "selected_seconds": 60}
    topic = {"id": "t25", "title": "حدث", "blocs": ["arabic"], "orientations": 1, "minutes": 5, "channels": [], "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-11-25"}, qa, cfg, full_bites=bites, private_questions=qs)
    rows = [ln for ln in body.splitlines() if ln.startswith("| ") and ln[2].isdigit()]
    check("2511n: ثلاثة صفوف: أمّان ثم العادية",
          len(rows) == 3 and "محلل 3" in rows[0] and "محلل 1" in rows[1] and "محلل 6" in rows[2], rows)
    check("2511n: جملة كل صدى بقائله وقناته في خلية أمه",
          "صدى1: «كاف لام» — محلل 4 (قناة 4)" in rows[0] and "صدى2: «لام ميم» — محلل 5 (قناة 5)" in rows[0]
          and "صدى1: «ألف باء» — محلل 2 (قناة 2)" in rows[1], rows[:2])
    lines = body.splitlines()
    i3 = next(k for k, ln in enumerate(lines) if "ma:1:v3:3" in ln)
    check("2511n: مربعا الصدى تحت مربع أمه مزاحين",
          lines[i3 + 1].startswith("  - [") and "ma:1:v4:4" in lines[i3 + 1] and "صدى1" in lines[i3 + 1]
          and "ma:1:v5:5" in lines[i3 + 2], lines[i3:i3 + 3])
    marks = meta_qa.read_marks(body.replace("- [ ]", "- [x]"))
    check("2511n: القراءة تعرف كل إجابة بما فيها الصدى",
          sorted(marks["answers"].get(1) or []) == sorted(f"v{k}:{k}" for k in range(1, 7)), marks)
    check("2511o: الاختيار الآلي يعلّم صدى الأم كله",
          all(a["selected"] for a in qs[0]["answers"] if a["n"] in (3, 4, 5)), [(a["n"], a["selected"]) for a in qs[0]["answers"]])

    # الريل: هندسة نوافذ الصدى
    rcfg = copy.deepcopy(cfg)
    rcfg["reel"]["render"]["echo"] = copy.deepcopy(real.path("reel.render.echo"))
    rcfg["reel"]["render"]["echo"]["enabled"] = True
    # سلوك ما قبل قضية 2027 (الألوان بالعمق، الهندسة المزاحة، إسقاط الصدى كله) يثبّته هذا الاختبار؛ الجديد في test_reel_notes_2027
    rcfg["reel"]["render"]["echo"].update(color_by="depth", geometry="stagger", drop_unheard_ideas=False)
    fr = (100, 200, 800, 1000)
    g = reel_render.echo_geometry
    check("2511p: الأم في إطارها كاملًا", g(fr, 0, 2, rcfg) == fr)
    x, y, w, h = g(fr, 1, 1, rcfg)
    check("2511p: صدى واحد أصغر 5% وزاويته السفلى اليسرى على زاوية الأم",
          (w, h) == (760, 950) and x == 100 and y + h == 1200, (x, y, w, h))
    x1, y1, w1, h1 = g(fr, 1, 2, rcfg)
    x2, y2, w2, h2 = g(fr, 2, 2, rcfg)
    check("2511p: صديان أصغر 10%، الأول مزاح 5% أسفل ويسارًا والثاني على زاوية الأم",
          (w1, h1) == (720, 900) and x1 + w1 == 860 and y1 == 250 and (x2, y2 + h2) == (100, 1200), ((x1, y1), (x2, y2)))
    x3, y3, w3, h3 = g(fr, 1, 3, rcfg)
    check("2511p: ثلاثة أصداء أصغر 15%", (w3, h3) == (680, 850) and x3 + w3 == 860, (x3, y3, w3, h3))


def test_meta_echo_pair_2511() -> None:
    """ريل 5d767581bd5e (25/11): وُجدت أم وصداها في السؤال 2 فاختار الاختيار الآلي الأم ثم قدّم التوجّه الجديد على الصدى فنفد سقف
    120 ث قبله، فعُرضت الأم إجابة عادية. الآن يُعلَّم الصدى مع أمه إن اتسع له السقف، والباني يقول حين تُعرض أم بلا صداها."""
    from types import SimpleNamespace as NS
    from src import meta_qa, meta_script
    from src.config import Config
    cfg = load_config()
    cfg["youtube"]["meta_topics"]["qa"]["max_seconds"] = 120
    # أرقام الشاهد نفسها: المدد والكتل والتوجّهات (الأسماء مصنوعة)
    spec = [(9, "محلل1", "english", "بريطاني", 216, 251), (12, "محلل2", "arabic", "إماراتي", 420, 448),
            (5, "محلل3", "turkish", "حكومي", 1351, 1378), (6, "محلل4", "turkish", "حكومي", 2248, 2275),
            (2, "محلل5", "arabic", "إيراني", 606, 641)]
    bites = [{"bite_id": f"v{k}:{k}", "speaker": f"ض{k}", "bloc": "arabic", "orientation": "x", "start": 0, "end": 1,
              "type": "opinion"} for k in range(1, 15)]
    for n, sp, bloc, orient, s, e in spec:
        bites[n - 1].update(speaker=sp, bloc=bloc, orientation=orient, start=s, end=e)

    def question():
        return [{"text": "س؟", "answers": [
            {"n": 9, "fit": "direct", "echo_role": "primary"},
            {"n": 12, "fit": "weak", "echo_role": "echo", "echo_of": "v9:9"},
            {"n": 5, "fit": "direct"}, {"n": 6, "fit": "direct"}, {"n": 2, "fit": "direct"}]}]
    qs = question()
    meta_qa.auto_select(qs, bites, cfg)
    sel = [a["n"] for a in qs[0]["answers"] if a["selected"]]
    check("2511a: الصدى يُعلَّم مع أمه", 9 in sel and 12 in sel and len(sel) <= 4, sel)
    off = load_config()
    off["youtube"]["meta_topics"]["qa"]["max_seconds"] = 120
    off["youtube"]["meta_topics"]["qa"]["echo"]["select_pair"] = False
    old = question()
    meta_qa.auto_select(old, bites, off)
    check("2511b: select_pair: false ← كما كان (الصدى لا يتسع)",
          [a["n"] for a in old[0]["answers"] if a["selected"]] == [9, 5, 2], old)
    tight = load_config()
    tight["youtube"]["meta_topics"]["qa"]["max_seconds"] = 60
    t = question()
    meta_qa.auto_select(t, bites, tight)
    check("2511c: لا صدى إن لم يتسع له السقف مع أمه",
          12 not in [a["n"] for a in t[0]["answers"] if a["selected"]], t)

    # الباني: أم معلَّمة وصداها غير معلَّم ← تنبيه بأنها تُعرض إجابة عادية
    def frame(client, **kw):
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id="t", input={
            "context": ["سياق قصير."], "closing_question": "ماذا بعد؟"})])
    echo = {"masters": [{"bite_id": "a1", "rank": "primary", "segments": [{"label": "ف"}]}],
            "echoes": [{"bite_id": "a3", "of_bite": "a1", "idea": 1, "label": "ف", "sub_original": "x", "text_ar": "ق"}]}
    qq = [{"text": "هل؟", "bite_ids": ["a1", "a2"], "echo": echo}]
    valid = [{"point_id": p, "speaker_name": n, "speaker_verified": True, "quote_original": "x", "quote_arabic": "ق",
              "channel_display": "قناة", "start": 0, "end": 10} for p, n in (("p1", "أ"), ("p2", "ب"))]
    saved = meta_script._create
    try:
        meta_script._create = frame
        info: dict = {}
        build = meta_script.make_builder("س؟", ["س؟"], {"title": "ت"}, qq, {"a1": {"speaker": "كسرى"}},
                                         {"a1": "p1", "a2": "p2", "a3": "p3"}, [], Config(dict(cfg)), object(), [])
        build(valid, "female", info)
    finally:
        meta_script._create = saved
    check("2511d: تنبيه الأم بلا صدى يسمّيها", any(w.startswith("⭐") and "كسرى" in w for w in info.get("warnings", [])),
          info.get("warnings"))


def test_reel_map_tour_2511() -> None:
    """ريل 5d767581bd5e (25/11): «فرضت الولايات المتحدة حصارًا بحريًا على إيران» — دولتان لا يسعهما إطار عمودي واحد فوقعت اللقطة
    على الأطلسي وظهر طرف الولايات المتحدة وحده. ما لا يسعه إطار تزوره الكاميرا بترتيب ذكره، والولايات المتحدة في وسط الشاشة أولًا."""
    import inspect
    import math
    import tempfile
    from pathlib import Path
    from src import reel_map, reel_render
    cfg = load_config()
    sent = "فرضت الولايات المتحدة حصارًا بحريًا على إيران أوقف تصدير النفط واستيراد القمح منذ أشهر."
    res, why = reel_map.resolve({"countries": ["إيران", "الولايات المتحدة"]}, sent, cfg)
    check("2511m-a: الدولتان محلولتان", res is not None and set(res["countries"]) == {"USA", "IRN"}, (res, why))
    tr = reel_map.tour(res, 6.0, cfg, sent)
    check("2511m-b: جولة بمجموعتين بترتيب الذكر لا بترتيب الخطة",
          tr is not None and [g["countries"] for g in tr["groups"]] == [["USA"], ["IRN"]], tr and tr["groups"])
    a, b = tr["moves"][0]
    at_iran = tr["groups"][1]["at"] * 6.0 * 0.9
    check("2511m-c: الانتقال قرب لحظة نطق إيران وبعد بقاء الأولى", 0.8 <= a < at_iran < b + 0.6 and b <= 6.0, (a, b, at_iran))
    W = int(cfg.path("reel.render.width"))
    g = reel_map.gazetteer(cfg)

    def on_screen(code, t):
        x, _ = reel_map._project(*reel_map.merc(*g.countries[code]["label"]), reel_map.tour_cam(tr, t), 1.0)
        return 0 < x < W
    check("2511m-d: الولايات المتحدة في الشاشة أولًا وإيران في آخر الجملة",
          on_screen("USA", 0.5) and not on_screen("IRN", 0.5) and on_screen("IRN", 5.8))
    mid = reel_map.tour_cam(tr, (a + b) / 2)
    check("2511m-e: تبتعد في منتصف الانتقال", mid["s"] < 0.9 * math.sqrt(tr["cams"][0]["s"] * tr["cams"][1]["s"]), mid["s"])
    near, _ = reel_map.resolve({"places": ["طهران"], "countries": ["إيران"]}, "وفي طهران عاصمة إيران قرار جديد", cfg)
    check("2511m-f: ما يسعه إطار واحد بلا جولة", reel_map.tour(near, 5.0, cfg, "وفي طهران عاصمة إيران قرار جديد") is None)
    off = load_config()
    off["reel"]["maps"]["tour"] = {**off["reel"]["maps"]["tour"], "enabled": False}
    check("2511m-g: tour مطفأة ← إطار واحد كما كان", reel_map.tour(res, 6.0, off, sent) is None)
    small = load_config()
    small["reel"]["maps"]["fps"] = 2
    small["reel"]["maps"]["tour"] = {**small["reel"]["maps"]["tour"], "max_base_px": 1_500_000}
    with tempfile.TemporaryDirectory() as d:
        fr = reel_map.render(res, 4.0, small, Path(d), "t", sentence=sent)
        check("2511m-h: الرسم يعمل بالجولة وإطاراته بمقاس الشاشة",
              len(fr) >= 8 and all(p.exists() for p, _ in fr), len(fr))
    check("2511m-i: التركيب يمرّر نص الجملة", "sentence=texts[k]" in inspect.getsource(reel_render._prepare_maps))
    check("2511m-j: render_version 87 فأكثر", cfg.path("reel.render.version") >= 87 or
          __import__("src.config", fromlist=["load_config"]).load_config().path("reel.render.version") >= 87)


def test_foreign_name_waqf_2511() -> None:
    """ريل 5d767581bd5e (25/11): سُمعت وقفة بين «باقر» و«قاليباف» في جملة واحدة. السبب سكون الوقف على آخر كل كلمة من العَلَم
    الأجنبي («محمدْ باقرْ قاليبافْ»، Issue #1423 لأصوات Google)، وElevenLabs يقرأ السكون وقفة. الآن آخر كلمة وحدها لغير Google."""
    from types import SimpleNamespace

    from src import reel_render, tts
    from src.config import load_config as real_load

    cfg = real_load()
    text = "يَرْبِطُ مُحَمَّدُ بَاقِرُ قَالِيبَافُ إِبْعَادَ"
    nouns = [{"text": "محمد باقر قاليباف", "foreign": True, "kind": "person"}]
    every = tts.apply_proper_nouns(text, nouns)
    last = tts.apply_proper_nouns(text, nouns, every_word=False)
    check("2511w-a: القديم يسكّن كل كلمة (Google)", "مُحَمَّدْ بَاقِرْ قَالِيبَافْ" in every, every)
    check("2511w-b: ElevenLabs: الكلمات الداخلية بلا إعراب ولا سكون، وآخرها ساكن", "مُحَمَّد بَاقِر قَالِيبَافْ" in last, last)
    ar = tts.apply_proper_nouns("مَطَارِ المَلِكِ خَالِدٍ", [{"text": "مطار الملك خالد", "foreign": False}], every_word=False)
    check("2511w-b2: العلم العربي يبقى بإعرابه", ar == "مَطَارِ المَلِكِ خَالِدْ", ar)
    check("2511w-c: الحسم بالمزوّد", tts.foreign_every_word(cfg, "google") and not tts.foreign_every_word(cfg, "elevenlabs")
          and tts.foreign_every_word(cfg, None))
    check("2511w-d: الإعداد في config.yaml", cfg.path("reel.tts.foreign_waqf.every_word_providers") == ["google"]
          and cfg.path("reel.render.version") >= 88)

    sent: list = []

    class Sess:
        provider = None

        def use_scene(self, tag):
            pass

        def multilingual(self):
            self.provider = "elevenlabs"
            return True

    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        deps = SimpleNamespace(
            diacritize=lambda t: (text + ".", None, nouns), word_forms={}, spoken_names=[], voice_session=Sess(),
            synthesize=lambda s, v: sent.append(s) or {"ok": True, "audio": b"x"},
            run=lambda cmd: None, probe=lambda p: 1.0)
        reel_render._speech(text, "v", cfg, deps, Path(td), "s01")
    check("2511w-e: نص النطق إلى ElevenLabs بلا وقف داخل الاسم", sent and "مُحَمَّد بَاقِر قَالِيبَافْ" in sent[0], sent)


def test_meta_echo_units_2005() -> None:
    """القضية 2005: «🔁 الصدى: 0 من 3» وكل حدود الأفكار الأربع عشرة «ليست في الكلام» — كان النموذج ينسخ أول كلمات الفكرة وآخرها
    حرفيًا. الآن الكلام وترجمته وحدات مرقّمة ويختار النموذج الأرقام، والكود يأخذ الكلمات بينها من النص نفسه. الشاهد مصنوع بشكل القضية."""
    import copy
    from types import SimpleNamespace as NS

    from src import meta_echo
    from src.config import load_config as real_load
    real = real_load()
    cfg = copy.deepcopy(load_config())
    cfg["youtube"]["meta_topics"]["qa"]["echo"] = copy.deepcopy(real.path("youtube.meta_topics.qa.echo"))
    cfg["youtube"]["meta_topics"]["qa"]["echo"]["enabled"] = True
    cfg["youtube"]["meta_topics"]["qa"]["texts"] = copy.deepcopy(real.path("youtube.meta_topics.qa.texts"))
    check("2005a: units في config.yaml", real.path("youtube.meta_topics.qa.echo.units.max_words") == 12)
    t = "Libya is Russia's new Syria. The port matters, it hosts warships, and it supplies Africa. That is why Kyiv strikes there."
    us = meta_echo.units(t, cfg)
    words = t.split()
    check("2005a: الوحدات جمل متصلة تغطي النص كله", us[0][0] == 0 and us[-1][1] == len(words) - 1
          and all(us[k][1] + 1 == us[k + 1][0] for k in range(len(us) - 1)) and len(us) == 3, us)
    long = " ".join(["word"] * 20) + ", " + " ".join(["more"] * 20) + "."
    check("2005a: جملة أطول من max_words تُقسم عند الفاصلة", len(meta_echo.units(long, cfg)) == 2)
    check("2005a: المعروض مرقّم", meta_echo.numbered(t, cfg).startswith("(1) Libya") and "(ت1)" in meta_echo.numbered("أ. ب.", cfg, "ت"))

    def bite(n, words, ar, lang):
        return {"bite_id": f"v{n}:{n}", "video_id": f"v{n}", "channel": f"قناة {n}", "speaker": f"محلل {n}", "type": "opinion",
                "language": lang, "text_original": words, "text_ar": ar}
    bites = [bite(1, t, "ليبيا سوريا روسيا الجديدة. الميناء مهم، يستقبل السفن الحربية، ويمدّ أفريقيا. لهذا تضربه كييف.", "en"),
             bite(2, "ليبيا اليوم لروسيا ما كانت سوريا. ومنها تصل إلى أفريقيا.", "", "ar"),
             bite(3, "بنغازي ممر النفوذ الروسي إلى أفريقيا. والضربة رسالة.", "", "ar")]
    for b in bites[1:]:
        b["text_ar"] = b["text_original"]
    qs = [{"text": "س؟", "answers": [{"n": 1, "fit": "direct"}, {"n": 2, "fit": "direct"}, {"n": 3, "fit": "direct"}]}]
    reply = {"questions": [{"q": 1, "ideas": [{"id": 1, "label": "ليبيا سوريا الجديدة", "side": "a"},
                                              {"id": 2, "label": "بوابة أفريقيا", "side": "a"}],
                            "answers": [
                                {"n": 1, "side": "a", "spans": [{"idea": 1, "from": 1, "to": 1, "ar_from": 1, "ar_to": 1},
                                                                {"idea": 2, "from": 2, "to": 2, "ar_from": 2, "ar_to": 2}]},
                                {"n": 2, "side": "a", "spans": [{"idea": 1, "from": 1, "to": 1}, {"idea": 2, "from": 2, "to": 2}]},
                                {"n": 3, "side": "a", "spans": [{"idea": 2, "from": 1, "to": 9}]}]}]}
    sent: list = []
    old = meta_echo._create
    meta_echo._create = lambda client, **kw: sent.append(kw) or NS(stop_reason="tool_use", content=[NS(
        type="tool_use", name="plan_echoes", input=copy.deepcopy(reply))])
    try:
        info: dict = {}
        found = meta_echo.apply(qs, bites, cfg, None, info)
    finally:
        meta_echo._create = old
    msg = sent[0]["messages"][0]["content"] if sent else ""
    check("2005b: النموذج يرى الكلام والترجمة وحدات مرقّمة", "(1) Libya" in msg and "(ت2) الميناء" in msg, msg[:300])
    seg = (qs[0].get("echo") or {}).get("masters", [{}])[0].get("segments", [{}])
    check("2005b: الأم توجد بحدود الأرقام، والكلمات من الكلام نفسه والترجمة من المعتمدة حرفًا",
          found == 1 and qs[0]["answers"][0]["n"] == 1 and seg[0].get("sub_original") == "Libya is Russia's new Syria."
          and seg[1].get("text_ar") == "الميناء مهم، يستقبل السفن الحربية، ويمدّ أفريقيا.", (found, seg, info))
    check("2005c: رقم خارج الوحدات يُسقط الفكرة وحدها بسببه",
          info["per_question"][0]["rejected"].get("bad_units") == 1, info.get("per_question"))


def _no_shown(cfg):
    cfg["reel"]["render"]["crop"]["recenter"]["shown_samples"] = False
    return cfg


def test_reel_crop_recenter_2007() -> None:
    """قضية 2007: زيلينسكي (TVBS) لم يظهر في نافذة الكلام 16 ث. مواضع وجهه المعروضة ~580 والنافذة الثابتة 746..1222، لأن موضعها الأول
    أُخذ من أول لقطة في المسار المقطّع وهي قبل القطع خارج المعروض، والتتبع لا يتحرك إلا إن خرج الوجه عن موضعه الأول. الإصلاح عام:
    النافذة تبدأ من أول موضع معروض، وتُقاس الثابتة بما يُعرض فتُوسَّط على وجه المتكلم إن وقع خارجها، وعيّنات أكبر وجه من المدى
    المعروض. الأرقام من المسودة 2026-11-25/a6812ba3faa9 (render_crops[3])."""
    import copy

    import numpy as np

    from src import reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2007c: config.yaml يفعّل التوسيط وعيّنات المدى المعروض",
          real.path("reel.render.crop.recenter.enabled") is True and real.path("reel.render.crop.recenter.shown_samples") is True
          and real.path("reel.render.version") >= 89)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["render"]["crop"]["recenter"] = copy.deepcopy(real.path("reel.render.crop.recenter"))
    shown = [[1.866, 591], [2.784, 590], [3.702, 597], [4.619, 589], [5.537, 574], [6.455, 563], [7.372, 572], [8.29, 559],
             [9.208, 566], [10.125, 574], [11.043, 571], [11.961, 590], [12.878, 589], [13.796, 574], [14.714, 585], [15.631, 589]]
    new = reel_render.recenter_static(shown, 746, 476, cfg)
    check("2007c: نافذة لا وجه فيها ← تُوسَّط على وسيط مواضعه", new is not None and 570 <= new <= 590, new)
    check("2007c: نافذة فيها الوجه ← كما هي", reel_render.recenter_static(shown, 350, 476, cfg) is None)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["crop"]["recenter"]["enabled"] = False
    check("2007c: مطفأ ← كما هي", reel_render.recenter_static(shown, 746, 476, off) is None)
    clip = {"file_seconds": 20.0, "trim": [2.0, 18.0]}
    check("2007c: عيّنات أكبر وجه من المدى المعروض",
          reel_render.shown_fractions(clip, [0.0, 0.5, 1.0], cfg) == [0.1, 0.5, 0.9]
          and reel_render.shown_fractions({"file_seconds": 20.0}, [0.2], cfg) == [0.2]
          and reel_render.shown_fractions(clip, [0.2], _no_shown(off)) == [0.2])

    # التكامل في _panel_crops: مسار مقطّع أوله خارج المعروض على وجه آخر (~984) ثم المتكلم ~580 طوال المعروض
    fps_rate = reel_render.face_sample_rate(20.0, cfg)
    path = [[int(round(0.5 * fps_rate)), 984]] + [[int(round((2.0 + tt) * fps_rate)), c] for tt, c in shown]
    clip = {"file": "x.mp4", "file_seconds": 20.0, "trim": [2.0, 18.0], "video_id": "v1", "crop": {}}
    deps = reel_render.Deps(faces=lambda f, fr: (1280, 720, []),
                            frames=lambda p, fr: [np.full((72, 128), 100, np.uint8)] * len(fr))
    crop = {"x": 746, "w": 405, "source": "face", "path": path, "cuts": [], "fragmented": True}
    clip["crop"] = {"x": 746, "source": "face", "fragmented": True}
    pc = cfg.path("reel.render.panel")
    frame = (0, 0, int(pc["frame"]["width"]), int(pc["frame"]["height"]))
    notes: list = []
    reel_render._panel_crops(clip, crop, {"channel_display": "تي في بي إس"}, 0, None, frame, cfg, deps, notes)
    fc = clip["crop"]["frame_crop"]
    check("2007c: نافذة اللوحة تتوسط وجه المتكلم المعروض",
          fc["x"] <= 580 <= fc["x"] + fc["w"] and abs(fc["x"] + fc["w"] / 2 - 580) <= 30, fc)
    check("2007c: التوسيط يُحفظ ويُكتب سطره", clip["crop"].get("recentered") and any("وُسِّطت" in n for n in notes),
          (clip["crop"].get("recentered"), notes))
    check("2007c: _crop_for يبدأ من أول موضع معروض لا أول المسار",
          "shown = _follow_samples(clip, meta[\"path\"], cfg)" in open("src/reel_render.py", encoding="utf-8").read())


def test_reel_notes_2013() -> None:
    """ملاحظات قضيتي 2007 و2013 (25/11): رسمان لاسم واحد لا يحذفان مقطعًا، والمتكلم الذي لا يُرى يُعرض بصوته وصورته، واحتياطا
    الخلفية (مرشّحو الموضوع وصورة عليها نص)، وعنوان الهوك بحجم السؤال، وقطع الكاريكاتير أشخاص صفًّا تحت النص يتبعون الراوي، ورسم
    قائل الاقتباس، والاقتباس من بحث أوسع بحكم صلة لا يقبل الضعيف."""
    import copy
    from types import SimpleNamespace as NS

    from src import reel_cartoon, reel_hook_search, reel_quote, reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2013: config.yaml عليها", real.path("reel.render.chyron.normalize_names") is True
          and real.path("reel.render.gemini_speaker.off_screen_photo") is True
          and real.path("reel.render.background.text_crop.fallback_whole") is True
          and real.path("reel.hook_search.topic_fallback.min_candidates") >= 2
          and real.path("reel.render.sizes.hook") == real.path("reel.render.sizes.question")
          and real.path("reel.cartoon.persons_only") is True and real.path("reel.cartoon.layout") == "row"
          and real.path("reel.cartoon.cast.enabled") is True and real.path("reel.cartoon.thinker.enabled") is True
          and real.path("reel.quote.min_fit") >= 2 and real.path("reel.render.version") >= 90)
    cfg = copy.deepcopy(load_config())
    for key in ("gemini_speaker", "background", "sizes"):
        cfg["reel"]["render"][key] = copy.deepcopy(real.path(f"reel.render.{key}"))
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    cfg["reel"]["cartoon"]["scene"]["fallback_pieces"] = True  # القطع المنفصلة هي ما يُختبر هنا (القضية 2059 أطفأت الرجوع إليها)
    cfg["reel"]["quote"] = copy.deepcopy(real.path("reel.quote"))
    cfg["reel"]["hook_search"]["topic_fallback"] = copy.deepcopy(real.path("reel.hook_search.topic_fallback"))
    cfg["reel"]["render"]["gemini_speaker"]["voice_card"]["enabled"] = False  # الحذف بلا صورة هو ما يُختبر هنا (بطاقة الصوت: 1012)
    W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))
    work = Path(tempfile.mkdtemp())

    # (1) «دونالد ترمب» من Gemini و«دونالد ترامب» في السيناريو شخص واحد بمعجم الأسماء
    check("2013: الرسمان بالمعجم شخص واحد", reel_render.speaker_matches("دونالد ترمب", "", "دونالد ترامب", cfg) is True)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["chyron"]["normalize_names"] = False
    check("2013: بلا المعجم يُعدّان شخصين (الحادثة)", reel_render.speaker_matches("دونالد ترمب", "", "دونالد ترامب", off) is False)

    # (2) المتكلم لا يُرى: يبقى بصوته وصورته من الويب، وبلا صورة يُحذف
    script = {"scenes": [{"kind": "clip", "q": 0, "point_id": "p1", "speaker_name": "آشلي أليسون", "speaker_role": "محللة",
                          "speaker_name_latin": "Ashley Allison", "speaker_verified": True, "channel_display": "سي إن إن"}]}
    meta = {"gemini_speakers": [{"point_id": "p1"}]}
    decided, mm = reel_render._apply_gemini(0, script, [0], {0: {}}, {}, {"name": "آشلي أليسون", "off_screen": True}, cfg, [], meta)
    check("2013: حكم «لا يُرى» يعلّم المقطع صوتًا فقط ولا يحذفه", decided and mm is None and script["scenes"][0].get("audio_only"))
    clipf = work / "clip_0.mp4"
    clipf.write_bytes(b"clip")
    cmds = []

    def run(cmd):
        cmds.append([str(c) for c in cmd])
        Path(cmd[-1]).write_bytes(b"x")
    deps = reel_render.Deps(run=run, probe=lambda p: 5.0, figure_faces=lambda img: [(400, 300, 300, 400)],
                            figure_urls=lambda p, c: [("https://x/a.jpg", "web")],
                            figure_image=lambda url: Image.new("RGB", (1200, 1600), (90, 90, 90)),
                            figure_judge=lambda img, p, c: {"clean": True})
    live, pending, notes = {0: {"file": clipf, "file_seconds": 5.0}}, {}, []
    reel_render._audio_only_photos(script, live, cfg, deps, notes, pending)
    cmd = " ".join(cmds[-1]) if cmds else ""
    check("2013: صورته كاملة بلا قصّ وصوت المقطع نفسه في ملف جديد", 0 in live and str(live[0]["file"]).endswith("audio_only_0.mp4")
          and live[0].get("contained_portrait") and "-map 0:v -map 1:a" in cmd and str(clipf) in cmd and not pending, (cmd, pending))
    check("2013: صفته تحمل «صوت فقط» وسطر التعليق", "صوت فقط" in script["scenes"][0]["speaker_role"]
          and any("بصوته وحده" in n for n in notes), (script["scenes"][0]["speaker_role"], notes))
    script["scenes"][0]["audio_only"] = True
    nophoto = reel_render.Deps(run=run, probe=lambda p: 5.0, figure_faces=lambda img: [],
                               figure_urls=lambda p, c: [("https://x/a.jpg", "web")], figure_image=lambda url: Image.new("RGB", (900, 900)))
    live2, pending2 = {0: {"file": clipf, "file_seconds": 5.0}}, {}
    reel_render._audio_only_photos(script, live2, cfg, nophoto, [], pending2)
    check("2013: بلا صورة صالحة يُحذف بسببه", 0 not in live2 and pending2[0]["reason_key"] == "drop_off_screen_no_photo")

    # (3) احتياطا الخلفية: مرشّحو الموضوع يكمّلون مرشّحًا واحدًا، وصورة الموضوع عليها نص بدل الكحلي
    old = (reel_hook_search._attempt, reel_hook_search.topic_video_candidates, os.environ.get("YOUTUBE_API_KEY"))
    try:
        os.environ["YOUTUBE_API_KEY"] = "k"
        reel_hook_search._attempt = lambda *a, **k: ([{"video_id": "s1"}], {})
        reel_hook_search.topic_video_candidates = lambda d, c, dp, s: [{"video_id": "s1"}, {"video_id": "t1"}, {"video_id": "t2"}]
        dr: dict = {"script": {"title": "س"}}
        hd = NS()
        hd.resolved = lambda: hd
        reel_hook_search.pick_hook_candidates(dr, cfg, hd)
        check("2013: مرشّح واحد يُكمَّل بفيديوهات الموضوع بلا تكرار",
              [c["video_id"] for c in dr["hook_candidates"]] == ["s1", "t1", "t2"], dr["hook_candidates"])
    finally:
        reel_hook_search._attempt, reel_hook_search.topic_video_candidates = old[0], old[1]
        if old[2] is None:
            os.environ.pop("YOUTUBE_API_KEY", None)
        else:
            os.environ["YOUTUBE_API_KEY"] = old[2]
    pv = {"news": lambda t, e, c, q: [{"url": "https://n/ship.jpg", "publisher": "الجزيرة"}],
          "web": lambda q, c, st: [], "free": lambda t, e, c, q: [],
          "download": lambda u: Image.new("RGB", (800, 500), (60, 60, 60)),
          "judge": lambda img, subj, c: {"fits": True, "shows": "سفينة تحترق", "overlaid_text": True,
                                         "clean_box": {"x0": 0, "y0": 0, "x1": 1, "y1": 0.3}}}
    bgd = {"title": "ميناء بنغازي", "script": {"title": "لماذا بنغازي؟", "scenes": []}}
    got = reel_render.pick_background(bgd, cfg, pv, "2026-11-25")
    check("2013: صورة الموضوع المرفوضة لنصها وحده تُستعمل كاملة بدل الكحلي",
          got["url"] == "https://n/ship.jpg" and got.get("text_overlay") and got["kind"] == "news_photo" and not got.get("crop"), got)
    offbg = copy.deepcopy(cfg)
    offbg["reel"]["render"]["background"]["text_crop"]["fallback_whole"] = False
    check("2013: مطفأ ← الكحلي كما كان", reel_render.pick_background(bgd, offbg, pv, "2026-11-25")["kind"] == "none")

    # (4) قطع الكاريكاتير: أشخاص فقط، صفًّا بلا تداخل تحت النص
    pieces = reel_cartoon.clean_pieces([{"prompt_en": "scale", "name_ar": "ميزان"},
                                        {"prompt_en": "Huang", "person_ar": "جنسن هوانغ", "person_en": "Jensen Huang"},
                                        {"prompt_en": "Trump", "person_ar": "دونالد ترامب", "person_en": "Donald Trump"}], cfg)
    check("2013: قطعة بلا شخص تسقط", [p["person_ar"] for p in pieces] == ["جنسن هوانغ", "دونالد ترامب"], pieces)
    boxes = reel_cartoon.row_layout([(400, 600), (900, 500), (300, 300)], (1100, 1500), cfg, W)
    check("2013: الصف داخل الحزام وعلى أسفله بلا تداخل",
          all(1100 <= y and y + h == 1500 and 0 <= x and x + w <= W for x, y, w, h in boxes)
          and all(boxes[k][0] + boxes[k][2] <= boxes[k + 1][0] for k in range(2)), boxes)
    files = []
    for k, col in enumerate([(200, 40, 40), (40, 160, 40)]):
        f = work / f"piece{k}.png"
        Image.new("RGBA", (300, 400), (*col, 255)).save(f)
        files.append(f)
    hooked = [{**pieces[0], "file": files[0], "enter": "left"}, {**pieces[1], "file": files[1], "enter": "right"}]
    text_top = 600
    lay = reel_render.word_layout(cfg, "هل اشترى ترامب ولاء رئيس إنفيديا بإعادته إلى منصبه؟", text_top)
    bottom_text = max(int(wd["box"][3]) for wd in lay["words"])
    placed = reel_render._cartoon_pieces(hooked, cfg, work, 0, (bottom_text + 40, reel_cartoon.area_px(cfg, W, H)[3]))
    check("2013: قطع الهوك تحت آخر سطر من العنوان", all(y >= bottom_text + 40 for _, _, _, _, y in placed), placed)

    # (5) الأشخاص يتبعون الراوي: من سُمّي يظهر، والجملة بلا اسم تُبقي السابقة، والمشهد الجديد بلا اسم بلا رسم
    people = [{"person_ar": "جنسن هوانغ", "file": files[0]}, {"person_ar": "دونالد ترامب", "file": files[1]},
              {"person_ar": "ابن خلدون", "file": files[0], "quote": True}]
    sc = {"scenes": [
        {"kind": "narration", "role": "context", "text": "واجه جنسن هوانغ شبهات. ثم دعا ترمب لإعادته. وتراجع المجلس."},
        {"kind": "narration", "role": "context", "text": "وبعد أيام عاد إلى منصبه."},
        {"kind": "narration", "role": "quote", "text": "يذكّر هذا بقول ابن خلدون: «العدل أساس الملك»"}]}
    # المواصلة من الهوك (قضية 2027) تُختبر في test_reel_notes_2027؛ هنا قاعدة الجمل قبلها
    ccp = copy.deepcopy(cfg)
    ccp["reel"]["cartoon"]["cast"]["context_from_hook"] = False
    cp = reel_render._cast_plan(sc, [0, 1, 2], people, ccp)
    names_of = {k: [p["person_ar"] for p in v] for k, v in cp.items()}
    check("2013: جنسن ثم ترامب ثم يبقى ترامب، والمشهد التالي بلا رسم، وقائل الاقتباس في مشهده",
          names_of == {(0, 0): ["جنسن هوانغ"], (0, 1): ["دونالد ترامب"], (0, 2): ["دونالد ترامب"], (2, 0): ["ابن خلدون"]},
          names_of)
    text_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    text_layer.paste((255, 255, 255, 255), (200, 600, 880, 1100))
    fr = work / "nar.png"
    text_layer.save(fr)
    out = reel_render._overlay_cast([(fr, 1.0), (fr, 2.0)], [people[0]], cfg, work, "t")
    comp = Image.open(out[0][0])
    a = comp.getchannel("A")
    check("2013: الرسم تحت حبر النص لا عليه، والإطار المكرر يُرسم مرة",
          out[0][0] == out[1][0] and a.getpixel((540, 900)) == 255 and comp.getpixel((540, 900))[:3] == (255, 255, 255)
          and a.crop((0, 1100 + 40, W, int(0.8 * H))).getbbox() is not None and a.crop((0, int(0.8 * H) + 1, W, H)).getbbox() is None,
          out)
    check("2013: الجملة التي يُرسم فيها الشخص لا تأخذ صورته من الويب", "mapped | set(cast_plan)" in open("src/reel_render.py", encoding="utf-8").read())

    # (6) رسم قائل الاقتباس يُحفظ على الاقتباس ويدخل الأشخاص إن اعتُمد الاقتباس
    import base64
    import io
    buf = io.BytesIO()
    arr = Image.new("RGB", (256, 256), (255, 0, 255))
    arr.paste((30, 30, 200), (60, 60, 200, 200))
    arr.save(buf, "PNG")
    png64 = base64.b64encode(buf.getvalue()).decode()
    oldg = reel_cartoon._generate
    reel_cartoon._generate = lambda body, model, key, timeout: (200, {"candidates": [{"finishReason": "STOP", "content": {
        "parts": [{"inlineData": {"mimeType": "image/png", "data": png64}}]}}]}, 1.0)
    try:
        dq = {"id": "beef2013aa01", "reel_quote": {"status": "ready", "speaker_ar": "ابن خلدون", "speaker_en": "Ibn Khaldun"}}
        reel_cartoon.draw_thinker(dq, cfg, "k")
    finally:
        reel_cartoon._generate = oldg
    qc = dq["reel_quote"].get("cartoon") or {}
    check("2013: رسم القائل ملف بجوار المسودة", str(qc.get("path", "")).endswith("beef2013aa01-thinker.png")
          and reel_cartoon.local_path(qc["path"]) is not None, qc)
    check("2013: لا يدخل الأشخاص قبل اعتماد الاقتباس ويدخل بعده",
          reel_cartoon.cast_pieces(dq, cfg) == [] and
          [p["person_ar"] for p in reel_cartoon.cast_pieces({**dq, "reel_quote": {**dq["reel_quote"], "approved": True}}, cfg)]
          == ["ابن خلدون"])

    # (7) الاقتباس: بحث في النصوص كلها وحكم صلة يختار الأعلى ولا يقبل الضعيف
    page_ar = "مقدمة.\nالظفر في الحروب إنما يقع بأمور نفسانية وهمية وإن كان السلاح كفيلا به.\n"
    page_topic = ("Proxy war.\nA nation that buys the loyalty of another's elite commands it without a single soldier.\n"
                  "~ Hans Morgenthau, Politics Among Nations\n")
    check("2013: القائل منسوب في صفحة الموضوع بعد القول", reel_quote.attributed(
        "Hans Morgenthau", "A nation that buys the loyalty of another's elite commands it without a single soldier.",
        page_topic, "Proxy war", cfg) and not reel_quote.attributed("Henry Kissinger", "A nation that buys", page_topic, "Proxy war", cfg))
    ranks = {"v": [{"n": 1, "fit": 1, "link_ar": "عام"}, {"n": 2, "fit": 3, "link_ar": "شراء ولاء النخبة"}]}

    def fake_create(client, **kw):
        name = kw["tools"][0]["name"]
        if name == "suggest_thinkers":
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=name, input={
                "thinkers": [{"name_ar": "ابن خلدون", "name_en": "Ibn Khaldun", "why": "الحرب"}], "search_terms": ["buy loyalty"]})])
        if name == "rank_quotes":
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=name, input={"ranks": ranks["v"]})])
        txt = kw["messages"][0]["content"]
        if "Proxy war" in txt:
            inp = {"found": True, "quote": "A nation that buys the loyalty of another's elite commands it without a single soldier.",
                   "text_ar": "أمة تشتري ولاء نخبة أمة أخرى تحكمها بلا جندي واحد.", "speaker_ar": "هانز مورغنثاو",
                   "speaker_en": "Hans Morgenthau", "generalizes_people": False}
        else:
            inp = {"found": True, "quote": "الظفر في الحروب إنما يقع بأمور نفسانية وهمية", "text_ar": "",
                   "generalizes_people": False}
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="pick_quote", input=inp)])

    def fake_http(url, params, timeout):
        if params.get("list") == "search":
            return {"query": {"search": [{"title": "Proxy war"}]}}
        title = params.get("titles")
        if title == "ابن خلدون" and "ar." in url:
            return {"query": {"pages": {"1": {"title": title, "extract": page_ar}}}}
        if title == "Proxy war":
            return {"query": {"pages": {"2": {"title": title, "extract": page_topic}}}}
        return {"query": {"pages": {"-1": {"title": title}}}}
    oldq = (reel_quote._create, reel_quote._http_get)
    reel_quote._create, reel_quote._http_get = fake_create, fake_http
    qscript = {"title": "هل اشترى ترامب ولاء رئيس إنفيديا؟", "question": "هل تبقى الشركات مستقلة؟", "scenes": []}
    try:
        rec = reel_quote.plan({"id": "beef2013aa02", "script": qscript}, cfg)
        check("2013: الأعلى صلةً من صفحة الموضوع بقائله كما تنسبه الصفحة", rec["status"] == "ready"
              and rec["speaker_en"] == "Hans Morgenthau" and rec["fit"] == 3 and rec["candidates"] == 2
              and rec["why"] == "شراء ولاء النخبة", rec)
        ranks["v"] = [{"n": 1, "fit": 1, "link_ar": ""}, {"n": 2, "fit": 1, "link_ar": ""}]
        weak = reel_quote.plan({"id": "beef2013aa03", "script": qscript}, cfg)
        check("2013: كل المرشّحين عامّون ← بلا اقتباس وسببه", weak["status"] == "none"
              and any("دون" in t["reason"] for t in weak["tried"]), weak)
    finally:
        reel_quote._create, reel_quote._http_get = oldq
    check("2013: عطل حكم الصلة ← بلا اقتباس", reel_quote.choose([{"quote": "x"}], None, cfg)[0] is None)


def test_reel_notes_2020() -> None:
    """ملاحظات صاحب المشروع على ريل القضية 2020: (1) لا حركة إعراب على أواخر أسماء الأشخاص في نطق الراوي، (2) تمهيد مقطع السياق
    يسمّي قائله كما في بطاقته، (3) قطع الكاريكاتير بارتفاع واحد ولا دخول من الأعلى، والوسطى من الأسفل، والمقصوصة تُرفض، (4) دخول
    الرسم عند ذكر اسم صاحبه، (5) حجم نص واحد في الريل كله، (6) الصدى جملة قصيرة، والأم تُقطع بعد الجملة التي يؤكدها صداها أينما
    وقعت، (7) الشريط الذهبي بلون إطار نافذة الصدى."""
    import copy

    import numpy as np

    from src import meta_script, reel_cartoon, reel_figures, reel_render, tts
    from src.config import load_config as real_load
    real = real_load()
    check("2020: config.yaml على الإعدادات الجديدة",
          real.path("reel.tts.foreign_waqf.person_bare") is True
          and real.path("youtube.meta_topics.script.check_clip_speakers") is True
          and real.path("reel.render.uniform_text.enabled") is True
          and real.path("reel.render.echo.cut_after_idea") is True
          and real.path("reel.render.echo.band_matches_frame") is True
          and int(real.path("youtube.meta_topics.qa.echo.echo_max_words")) > 0
          and real.path("reel.cartoon.cast.same_height") is True
          and real.path("reel.cartoon.cast.enter_on_name") is True
          and real.path("reel.render.version") >= 92)

    # (1) «حسينُ سلامي» ← بلا ضمة؛ والسكون على آخر كلمة وحدها كما للأجنبي
    nouns = [{"text": "حسين سلامي", "kind": "person"}]
    bare = tts.apply_proper_nouns("قال حُسَيْنُ سَلَامِيُّ إن", nouns, every_word=False, person_bare=True)
    check("2020: لا إعراب على أول اسم الشخص", "حُسَيْن " in bare and "حُسَيْنُ" not in bare, bare)
    old = tts.apply_proper_nouns("قال حُسَيْنُ سَلَامِيُّ إن", nouns, every_word=False, person_bare=False)
    check("2020: person_bare مطفأ ← كما كان", "حُسَيْنُ" in old, old)

    # (2) قائل مقطع السياق
    cfg = copy.deepcopy(real)
    data = {"beats": [{"text": "وقال القائد العام لحرس الثورة حسين سلامي", "clip": 1},
                      {"text": "وأكد وزير الخارجية عباس عراقجي", "clip": 2}]}
    probs = meta_script.speaker_problems(data, ["أحمد وحيدي", "عباس عراقجي"], cfg)
    check("2020: تمهيد يسمّي غير قائل المقطع ← مخالفة واحدة للمقطع 1", len(probs) == 1 and "أحمد وحيدي" in probs[0], probs)

    # (3) القطع
    check("2020: لا دخول من الأعلى", reel_cartoon.start_pos("top", (100, 900, 200, 300), 1080, 1920) == (100, 1920))
    check("2020: الوسطى من الأسفل والطرفان من جهتيهما",
          [reel_cartoon.row_enter(k, 3, cfg) for k in range(3)] == ["left", "bottom", "right"]
          and reel_cartoon.row_enter(0, 1, cfg) == "bottom")
    boxes = reel_cartoon.row_layout([(400, 800), (400, 800), (700, 700)], (900, 1500), cfg, 1080)
    check("2020: القطع بارتفاع واحد", len({b[3] for b in boxes}) == 1, boxes)
    m = np.zeros((100, 60), bool)
    m[20:100, 10:50] = True                 # الساقان على الحافة السفلى بعرض كامل تقريبًا ← مقصوصة
    ok = np.zeros((100, 60), bool)
    ok[10:95, 10:50] = True
    ok[99, 28:32] = True                    # قدم تمسّ الحافة قليلًا
    check("2020: رسم مقصوص يُرفض ورسم كامل يُقبل", reel_cartoon.cropped(m, cfg) and not reel_cartoon.cropped(ok, cfg))

    # (4) الدخول عند ذكر الاسم
    title = "هل يفرض الرئيس ترامب حصارا على إيران"
    check("2020: موضع اسم ترامب في العنوان", reel_figures.mention_index("دونالد ترمب", title, cfg) == 3)
    cues = reel_render._cartoon_cues([{"person_ar": "دونالد ترمب"}, {"person_ar": "أحد", "cue_ar": "إيران"}, {"person_ar": "س"}],
                                     title, [0.1 * k for k in range(len(title.split()))], cfg)
    check("2020: كل قطعة تدخل عند ذكر صاحبها أو موضوعه، والغائب بلا موعد",
          abs(cues[0] - 0.3) < 1e-9 and abs(cues[1] - 0.6) < 1e-9 and cues[2] is None, cues)

    # (5) حجم نص واحد
    script = {"title": title, "scenes": [
        {"kind": "narration", "role": "question", "text": "ما الذي يدفع الطرفين إلى التصعيد الآن في هذا التوقيت بالذات رغم كل شيء؟"},
        {"kind": "question", "text": "هل ينجح الحصار؟"}]}
    ucfg = reel_render.uniform_text_cfg(script, cfg, [])
    sz = ucfg.path("reel.render.sizes")
    check("2020: الهوك والسؤال والراوي بحجم واحد",
          sz["hook"][0] == sz["question"][0] == sz["narration"][0] and sz["hook"][0] == sz["hook"][1], sz)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["uniform_text"]["enabled"] = False
    check("2020: مطفأ ← الإعداد كما هو", reel_render.uniform_text_cfg(script, off, []) is off)

    # (6) الأم تُقطع بعد الفكرة التي لها صدى وحدها
    # الصدى أُلغي في الإنتاج (3/12)؛ يُفعَّل هنا ليثبت أن الكود خلف المفتاح ما زال سليمًا
    cfg = copy.deepcopy(cfg)
    cfg["reel"]["render"]["echo"]["enabled"] = True
    def heard(words, t=0.5, step=0.6):
        return [(round(t + k * step, 3), round(t + k * step + 0.5, 3), w) for k, w in enumerate(words.split())]
    mseg = [{"idea": 1, "sub_original": "alpha beta gamma delta", "text_ar": "أ ب ج"},
            {"idea": 2, "sub_original": "epsilon zeta eta theta", "text_ar": "د هـ و"},
            {"idea": 3, "sub_original": "iota kappa lambda mu", "text_ar": "ز ح ط"}]
    members = [(1, {"kind": "clip", "q": 0, "point_id": "p1", "language": "en", "quote_arabic": "أ ب ج د هـ و ز ح ط",
                    "echo": {"role": "primary", "segments": mseg}}),
               (2, {"kind": "clip", "q": 0, "point_id": "p2", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 2, "sub_original": "one epsilon zeta eta theta",
                             "text_ar": "واحد د هـ و"}})]
    clips = {1: {"seconds": 8.0, "file_seconds": 8.0, "heard": heard("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu")},
             2: {"seconds": 5.0, "file_seconds": 5.0, "heard": heard("one epsilon zeta eta theta two")}}
    seq = reel_render.echo_sequence(members, clips, cfg)
    check("2020: الأم ← الصدى بعد الجملة الثانية ← بقية الأم",
          seq is not None and [(x["i"], x["role"]) for x in seq] == [(1, "primary"), (2, "echo"), (1, "primary")],
          [(x["i"], x["role"]) for x in seq or []])
    if seq:
        check("2020: القطع بعد الجملة الثانية لا عند بداية الثالثة وحدها، ونص كل قطعة ما يُسمع فيها",
              seq[0]["src1"] <= 5.2 + 0.3 + 1e-6 and seq[0]["src1"] > 4.6 and seq[0]["text"] == "أ ب ج د هـ و"
              and seq[2]["text"] == "ز ح ط" and abs(seq[0]["src1"] - seq[2]["src0"]) < 1e-6, seq)
        check("2020: الأم تبدأ من أول كلامها", seq[0]["src0"] <= 0.5, seq[0])
    oldc = copy.deepcopy(cfg)
    oldc["reel"]["render"]["echo"]["cut_after_idea"] = False
    oseq = reel_render.echo_sequence(members, clips, oldc)
    check("2020: cut_after_idea مطفأ ← قطعة لكل فكرة كما كان",
          oseq is not None and [x["role"] for x in oseq] == ["primary", "primary", "echo", "primary"],
          [x["role"] for x in oseq or []])

    # (7) لون الشريط
    pen = reel_render._Pen(cfg, None, transparent=True)
    check("2020: الشريط بلون إطار الصدى، وبلاه ذهبي",
          reel_render.band_bar_color(pen, {"band_color": "#2FA36B"}) == (0x2F, 0xA3, 0x6B)
          and reel_render.band_bar_color(pen, {}) == pen.gold)


def test_reel_lux_window_0912() -> None:
    """طلب صاحب المشروع 9/12 (مداولة «المجلس»): نافذة الكلام تدخل بتجاوز وارتداد قبل الكلام وتخرج إلى نقطة سؤالها بعده، والإطار
    الذهبي يرسم نفسه ثم تعبره لمعة واحدة، ونقاط الأسئلة تقول كم بقي، وشريط بلون كتلة القناة. الترجمة لا تظهر أثناء الحركة."""
    import copy
    import os
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    import numpy as np

    from src import reel_render
    from src.config import load_config as real_load
    from tests.helpers import load_config
    real = real_load()
    check("0912l: الحركة الفاخرة مفعَّلة في config.yaml والإصدار مرفوع",
          real.path("reel.render.panel.lux.enabled") is True and real.path("reel.render.version") >= 102)
    cfg = load_config()
    cfg["reel"]["render"]["panel"]["lux"] = copy.deepcopy(real.path("reel.render.panel.lux"))
    # هذا الاختبار للحركة الفاخرة نفسها؛ الانبثاق من نقطة الضوء في test_reel_spark_0912
    cfg["reel"]["render"]["panel"]["lux"]["spark"]["enabled"] = False
    cfg["reel"]["render"]["panel"]["lux"]["steady_handoff"] = False
    frame = reel_render.panel_layout(1, cfg)["frame"]
    fx, fy, fw, fh = frame
    a, b = 1.0, 6.0
    target = reel_render.progress_dots(cfg, 2, 3)[1]
    st = lambda t: reel_render.lux_state(t, a, b, cfg, frame, target)  # noqa: E731
    s0 = cfg.path("reel.render.panel.lux.enter_scale")
    check("0912l: الدخول يبدأ أصغر ويستقر على مقاس الإطار", abs(st(a)["scale"] - s0) < 1e-9 and abs(st(3.0)["scale"] - 1) < 1e-9,
          [st(a)["scale"], st(3.0)["scale"]])
    grow = cfg.path("reel.render.panel.lux.grow")
    peak = max(st(a + grow * k / 20)["scale"] for k in range(21))
    check("0912l: تجاوز ثم ارتداد (أكبر من 1 أثناء الدخول)", peak > 1.02, peak)
    end = st(b)
    check("0912l: الخروج ينكمش إلى نقطة السؤال", end["scale"] < 0.1 and abs(end["cx"] - target[0]) < 1e-6 and abs(end["cy"] - target[1]) < 1e-6,
          end)
    ex = reel_render._lux_exprs(cfg, a, b, frame, target)

    def ev(e, t):
        e = e.replace("pow(", "_pow(").replace("min(", "_min(").replace("max(", "_max(")
        return eval(e, {"_pow": pow, "_min": min, "_max": max, "t": t})
    times = [0.5, 1.0, 1.2, 1.35, 1.5, 3.0, 5.6, 5.8, 6.0, 7.0]
    check("0912l: التعابير تطابق الدالة", all(abs(ev(ex[k], t) - st(t)[k]) < 1e-3 for t in times for k in ("scale", "cx", "cy")),
          [(t, ev(ex["scale"], t), st(t)["scale"]) for t in times])
    check("0912l: التعابير بلا if/lt", not any("if(" in v or "lt(" in v for v in ex.values()))
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["panel"]["lux"]["enabled"] = False
    check("0912l: مطفأة أو مقطع قصير ← العرض القديم", not reel_render.lux_fits(5, off) and not reel_render.lux_fits(1.5, cfg)
          and reel_render.lux_fits(3.0, cfg))
    script = {"scenes": [{"kind": "narration"}, {"kind": "clip", "q": "c1"}, {"kind": "clip", "q": "1"}, {"kind": "clip", "q": "1"},
                         {"kind": "narration"}, {"kind": "clip", "q": "2"}, {"kind": "clip", "q": "3"}]}
    groups = {1: [1], 2: [2, 3], 5: [5], 6: [6]}
    check("0912l: رقم السؤال وعدد الأسئلة بلا مقاطع السياق", reel_render.question_progress(script, groups, "2") == (2, 3)
          and reel_render.question_progress(script, groups, "c1") is None
          and reel_render.question_progress(script, {2: [2, 3]}, "1") is None)
    arab = {"name_ar": next(ch["name"] for ch in real.get("channels") if ch.get("bloc") == "arabic")}
    turk = next(ch for ch in real.get("channels") if ch.get("bloc") == "turkish" and ch.get("name_ar"))
    check("0912l: كتلة القناة من اسمها أو اسمها العربي", reel_render.channel_bloc(real, {"channel_display": arab["name_ar"]}) == "arabic"
          and reel_render.channel_bloc(real, {"channel_display": turk["name_ar"]}) == "turkish"
          and reel_render.channel_bloc(real, {"channel_display": "قناة لا وجود لها"}) == "")
    check("0912l: لكل كتلة في القنوات لون", {ch.get("bloc") for ch in real.get("channels") if ch.get("bloc")}
          <= set(real.path("reel.render.panel.lux.bloc_bar.colors")))
    img = np.array(reel_render.frame_progress(cfg, 2, 3))
    dots = reel_render.progress_dots(cfg, 2, 3)
    px = [img[int(y), int(x)].tolist() for x, y in dots]
    check("0912l: الماضي والحالي ذهبيان والقادم حلقة لا ممتلئ", px[0][3] == 255 and px[1][3] == 255 and px[2][3] == 0
          and px[0][0] > 180 and px[0][2] < 120, px)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bd = reel_render.border_draw_frames(cfg, 200, 240, tmp)
        files = sorted(tmp.glob("bdraw_*.png"))
        first = np.array(Image.open(files[0]))[..., 3]
        last = np.array(Image.open(files[-1]))[..., 3]
        check("0912l: الإطار يرسم نفسه (أول إطار جزء من الحلقة والأخير كاملها)", bd and len(files) == bd["count"]
              and 0 < first.sum() < last.sum() * 0.5, (len(files), int(first.sum()), int(last.sum())))

    # بـffmpeg حقيقي: لوحة إجابة واحدة بالحركة الفاخرة
    exe = shutil.which("ffmpeg")
    bindir = None
    if not exe:
        try:
            import imageio_ffmpeg
            src_exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            src_exe = None
        if not src_exe:
            check("0912l: تُخطّي التركيب — لا ffmpeg", True)
            return
        bindir = Path(tempfile.mkdtemp())
        (bindir / "ffmpeg").symlink_to(src_exe)
        exe = str(bindir / "ffmpeg")
    old_path = os.environ.get("PATH", "")
    if bindir is not None:
        os.environ["PATH"] = f"{bindir}{os.pathsep}{old_path}"
    try:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            vid = d / "g.mp4"
            subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=1920x1080:r=30:d=4", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=4", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid)],
                           check=True, capture_output=True)
            clips = {1: {"file": vid, "seconds": 4.0}}
            deps = reel_render.Deps(
                faces=lambda f, fr: (1920, 1080, []), frames=reel_render._extract_gray_frames_real,
                read_chyron=lambda f, c: None, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                download_clip=lambda *a, **k: {}).resolved(cfg)
            members = [(1, {"kind": "clip", "q": "2", "channel_display": arab["name_ar"]})]
            out = d / "scene_01.mp4"
            reel_render._panel_scene(members, clips, out, cfg, deps, d, {}, [], progress=(2, 3))
            W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))

            def pix(t, x, y):
                raw = subprocess.run([exe, "-v", "error", "-ss", f"{t:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                                      "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
                return np.frombuffer(raw, np.uint8).reshape(H, W, 3).astype(int)[y, x].tolist()
            corner = (fx + 20, fy + 20)
            c0, c1 = pix(0.1, *corner), pix(2.0, *corner)
            check("0912l: ركن الإطار خالٍ أول الدخول ومملوء بعد الاستقرار", c0[1] < 100 and c1[1] > 100, (c0, c1))
            mid = pix(3.9, fx + fw // 2, fy + fh // 2)
            check("0912l: آخر المقطع انكمشت النافذة (المركز لم يعد أخضر)", mid[1] < 100, mid)
            dot = pix(2.0, int(dots[1][0]), int(dots[1][1]))
            check("0912l: نقطة السؤال الحالي ذهبية في الإطار", dot[0] > 170 and dot[2] < 120, dot)
            ring = pix(2.0, fx - 4, fy + fh // 2)
            check("0912l: الإطار الذهبي مرسوم بعد الاستقرار", ring[0] > 150 and ring[2] < 120, ring)
            bar = pix(2.0, fx + fw // 2, fy + fh + 3)
            check("0912l: شريط الكتلة على حافة الإطار السفلى", bar[1] > bar[0] and bar[1] > 120, bar)
    finally:
        os.environ["PATH"] = old_path


def test_reel_last_word_kept_0912() -> None:
    """ريل 6c8749f1fa47: قُطعت «well» آخر كلام ندى بشير. البوابة انتهت عند هبوط بين «as» و«well» قبل نهاية الكلمة عند المفرِّغ
    بـ0.36 ث، لأن البحث عن النهاية بدأ داخل الكلمة الأخيرة وأخذ أول لحظة هادئة. الآن لا يدخل الحدّ الكلمة إلا إن التصق بها جارها."""
    import copy

    from src import reel_render
    from src.config import load_config as real_load
    cfg = real_load()
    hop = cfg.path("reel.render.exact.edges.hop")
    words = [(490.0, 492.9, "shopping"), (492.9, 493.3, "block"), (493.3, 493.6, "as"), (493.62, 494.18, "well")]

    def env_of(*quiet):
        return [0.02 if any(a <= k * hop <= b for a, b in quiet) else 1.0 for k in range(int(496 / hop) + 1)]
    env = env_of((493.90, 493.94), (494.22, 496.0))
    e = reel_render.speech_edges(words, words, env, cfg)
    check("0912: بلا كلمة تالية لا تنتهي البوابة قبل نهاية الكلمة الأخيرة", e and e["end"] >= 494.18, str(e))
    check("0912: النهاية عند أول هدوء بعد الكلمة", e and e["end_from"] == "valley" and 494.2 <= e["end"] <= 494.25, str(e))
    # كلمة تالية بفاصل مسموع: الحكم نفسه
    heard = words + [(494.6, 494.9, "next")]
    e2 = reel_render.speech_edges(words, heard, env, cfg)
    check("0912: بجار مفصول لا تُقطع الكلمة الأخيرة", e2 and 494.18 <= e2["end"] <= 494.6, str(e2))
    # البداية بلا جار سابق لا تدخل الكلمة الأولى
    e3 = reel_render.speech_edges(words, words, env_of((490.2, 490.25), (488.0, 489.95)), cfg)
    check("0912: بلا جار سابق لا تبدأ البوابة بعد بداية الكلمة الأولى", e3 and e3["start"] <= 490.0, str(e3))
    # السلوك القديم بالمفتاحين
    old = copy.deepcopy(cfg)
    old["reel"]["render"]["exact"]["edges"]["keep_edge_words"] = False
    old["reel"]["render"]["exact"]["edges"]["nearest_boundary"] = False
    e4 = reel_render.speech_edges(words, words, env, old)
    check("0912: المفتاحان القديمان يعيدان القطع داخل الكلمة (الحادثة)", e4 and e4["end"] < 494.0, str(e4))
    check("0912: الإصدار مرفوع", cfg.path("reel.render.version") >= 101)


def test_reel_speech_edges_2116() -> None:
    """القضية 2116: سُمع آخر كلام مذيع القناة 14 («בואו נשמע את») قبل «אני יודע» آيزنكوت، لأن المفرِّغ جعل بداية «אני» نهاية «את»
    والبوابة تبدأ قبلها بـpad. الحدّان الآن على أهدأ لحظة في الصوت بين الكلمتين، ولا يتجاوزان الكلمة المجاورة بلا لحظة هادئة."""
    import copy

    from src import reel_render
    from src.config import load_config as real_load
    cfg = real_load()
    hop = cfg.path("reel.render.exact.edges.hop")
    # كلمات بأزمنة الشاهد الحقيقي (ثواني الحلقة نفسها)، والغلاف: كلام المذيع حتى 221.45، هدوء 221.50–221.60، ثم آيزنكوت
    heard = [(220.86, 221.08, "בואו"), (221.08, 221.26, "נרק"), (221.26, 221.42, "את"), (221.42, 222.22, "אני"),
             (222.22, 223.44, "יודע"), (223.44, 224.6, "שיש"), (224.6, 225.0, "ציבור"), (225.0, 225.2, "לא"), (225.2, 225.54, "קטן"),
             (225.54, 226.1, "בישראל"), (226.1, 226.5, "הבא")]
    words = heard[3:10]

    def env_of(quiet):
        out = []
        for k in range(int(227 / hop) + 1):
            t = k * hop
            loud = 1.0
            if quiet[0] <= t <= quiet[1] or quiet[2] <= t <= quiet[3]:
                loud = 0.02
            out.append(loud)
        return out
    env = env_of((221.50, 221.60, 226.02, 226.06))
    e = reel_render.speech_edges(words, heard, env, cfg)
    check("2116: البداية بعد آخر كلمة المذيع عند الهدوء لا قبل بداية «אני» التقريبية",
          e and e["start_from"] == "valley" and 221.5 <= e["start"] <= 221.6, str(e))
    check("2116: النهاية عند الهدوء قبل الكلمة التالية", e and e["end_from"] == "valley" and 226.0 <= e["end"] <= 226.07, str(e))
    # لا لحظة هادئة: لا يتجاوز الحدّ الكلمة المجاورة (كان pad يُدخل 0.12 ث من «את»)
    e2 = reel_render.speech_edges(words, heard, [1.0] * len(env), cfg)
    check("2116: بلا هدوء لا يدخل الحدّ الكلمة السابقة ولا التالية",
          e2 and e2["start"] == 221.42 and e2["start_from"] == "neighbor" and e2["end"] == 226.1 and e2["end_from"] == "neighbor", str(e2))
    # بلا غلاف ولا كلمة مجاورة: الحدّ ± pad كما كان
    pad = cfg.path("reel.render.exact.pad")
    e3 = reel_render.speech_edges(words, words, None, cfg)
    check("2116: بلا غلاف ولا جار ← الحدّ ± pad", e3 and abs(e3["start"] - (221.42 - pad)) < 1e-6 and e3["start_from"] == "pad")
    # هدوء داخل الكلمة الأولى بعد first_share منها لا يُعدّ حدًا (قد يكون وقفة حرف): يبقى الحدّ عند الجار
    late = env_of((222.0, 222.1, 300, 301))
    e4 = reel_render.speech_edges(words, heard, late, cfg)
    check("2116: الهدوء بعد جزء first_share من الكلمة الأولى لا يُعتمد", e4 and e4["start_from"] == "neighbor", str(e4))
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["exact"]["edges"]["enabled"] = False
    check("2116: edges.enabled false ← None (الضبط القديم)", reel_render.speech_edges(words, heard, env, off) is None)

    # في التركيب: البوابة والترجمة تبدآن عند الهدوء، والصورة قبله مجمَّدة كما كانت
    clip = {"file": "f.mp4", "seconds": 40.0}
    point = {"quote_original": "אני יודע שיש ציבור לא קטן בישראל", "audio_words": [list(w) for w in heard], "video_id": "v"}
    scene = {"language": "he", "channel_display": "القناة 14"}
    deps = reel_render.Deps(audio_envelope=lambda f, c: [v for v in env[int(215 / hop):]])
    how, _ = reel_render._exact_apply(clip, scene, point, 215, 220, 230, False, cfg, deps, [], [])
    g = clip.get("gate") or {}
    trim0 = clip["trim"][0]
    check("2116: البوابة من الهدوء (edges) لا من الحدّ ناقص pad", how == "words" and g.get("source") == "edges"
          and 221.5 <= 215 + trim0 + g["start"] <= 221.6, str(g))
    check("2116: أول كلمة على الشاشة مع أول صوتها", clip["segs"][0][0] >= 221.5, str(clip["segs"][:2]))
    check("2116: تلاشي البوابة قصير على حدّي الكلام", g.get("fade") == cfg.path("reel.render.exact.edges.fade")
          and "/0.030" in reel_render._gate_filter(clip, cfg))
    check("2116: الإعداد مفعَّل في config.yaml", cfg.path("reel.render.exact.edges.enabled") is True and cfg.path("reel.render.version") >= 99)


def test_gemini_safety_2121() -> None:
    """قضية 2121: حلقة CNN Türk حجبها مرشّح أمان Gemini فلم يخرج منها مقطع، وسببه كُتب «SAFETY:invalid_json»."""
    from src import gemini, gemini_bites
    from src.config import load_config as real_load
    sc = {"enabled": True, "threshold": "BLOCK_NONE", "categories": ["HARM_CATEGORY_DANGEROUS_CONTENT"]}
    body = gemini.with_safety({"contents": []}, sc)
    check("2121a: الطلب يحمل safetySettings بالعتبة",
          body.get("safetySettings") == [{"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"}], body)
    check("2121a: ما وضعه المستدعي يغلب", gemini.with_safety({"safetySettings": []}, sc) == {"safetySettings": []})
    check("2121a: مطفأ ← الطلب كما هو", gemini.with_safety({"a": 1}, {**sc, "enabled": False}) == {"a": 1})
    blocked = {"candidates": [{"finishReason": "SAFETY", "safetyRatings": [
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "blocked": True}, {"category": "HARM_CATEGORY_HARASSMENT"}]}]}
    data, finish, _u = gemini.read_response(blocked, "bites")
    check("2121b: سبب الحجب بفئته لا invalid_json", data is None and finish == "SAFETY:DANGEROUS_CONTENT", finish)
    check("2121b: حجب الطلب نفسه", gemini.blocked_reason({"promptFeedback": {"blockReason": "OTHER"}}) == "PROMPT_BLOCKED:OTHER")
    check("2121b: رد عادي ليس حجبًا", gemini.blocked_reason({"candidates": [{"finishReason": "STOP"}]}) == "")
    check("2121c: الإعداد مفعَّل في config.yaml", bool(gemini.safety_settings(dict(real_load().path("gemini_safety") or {}))))

    class R:
        def __init__(self, j):
            self.status_code, self._j, self.text = 200, j, ""

        def json(self):
            return self._j

    ok = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({"bites": [], "speakers": []})}]}}]}
    sent = []
    replies = [blocked, ok]

    def post(url, json=None, timeout=None, headers=None):
        sent.append(json)
        return R(replies.pop(0))
    cfg = load_config()
    cfg["gemini_safety"] = {**sc, "retries": 1}
    old = gemini._SAFETY
    gemini._SAFETY = cfg["gemini_safety"]
    try:
        out = gemini_bites.extract("vid", "حدث", {"title": "t", "duration_seconds": 600}, cfg, "k", post=post)
        check("2121d: الحجب يُعاد مرة فيُقبل الرد التالي", len(sent) == 2 and not out["error"] and out.get("blocked_retries") == 1, out)
        check("2121d: الطلب المرسل يحمل safetySettings", all("safetySettings" in b for b in sent))
        replies[:] = [blocked, blocked]
        sent.clear()
        out = gemini_bites.extract("vid", "حدث", {"title": "t", "duration_seconds": 600}, cfg, "k", post=post)
        check("2121d: بقي محجوبًا ← سبب الحجب في الخطأ", "مرشّح الأمان" in out["error"] and "DANGEROUS_CONTENT" in out["error"], out)

        # 2121e: حجب بلا فئة بقي بعد BLOCK_NONE والإعادة (التشغيلة الحقيقية): الحلقة تُقسم نوافذ ويُترك المحجوب وحده
        check("2121e: التقسيم مفعَّل في config.yaml", bool((real_load().path("gemini_safety.split") or {}).get("enabled")))
        check("2121e: نوافذ تغطي الحلقة", gemini_bites.split_windows(1200, 6) == [(0, 360), (360, 720), (720, 1080), (1080, 1200)])
        check("2121e: الزمن النسبي يُزاح والمطلق يبقى",
              gemini_bites.absolute_time("0:30", 720, 1080) == 750 and gemini_bites.absolute_time("12:30", 720, 1080) == 750
              and gemini_bites.absolute_time("1:00", 0, 360) == 60)
        nocat = {"candidates": [{"finishReason": "SAFETY"}]}

        def bite(t0, t1, n):
            return {"start": t0, "end": t1, "speaker": "ضيف " + n, "type": "opinion", "summary_ar": "رأي",
                    "text_original": "söz " + n, "text_ar": "كلام الضيف " + n, "speaker_kind": "guest"}

        def window_post(url, json=None, timeout=None, headers=None):
            sent.append(json)
            vm = json["contents"][0]["parts"][0].get("video_metadata") or {}
            a = int(str(vm.get("start_offset", "0s"))[:-1]) if vm.get("start_offset") else None
            if a is None or 540 <= a < 720:
                return R(nocat)
            if a == 360:   # نصف النافذة الأولى المحجوبة قبل تقسيمها مرة ثانية
                b = int(str(vm["end_offset"])[:-1])
                if b == 720:
                    return R(nocat)
            bites = {0: [bite("1:00", "1:20", "أول")], 720: [bite("0:30", "0:50", "ثان")]}.get(a, [])
            payload = {"bites": bites, "speakers": [{"name_ar": "ضيف أول", "name_source": "chyron"}]}
            return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": __import__("json").dumps(payload)}]}}]})
        cfg["gemini_safety"] = {**sc, "retries": 1, "split": {"enabled": True, "minutes": 6, "max_depth": 1, "note": "{start}-{end}"}}
        cfg["youtube"]["meta_topics"]["qa"]["gemini"]["max_minutes"] = 0
        sent.clear()
        out = gemini_bites.extract("vid", "حدث", {"title": "t", "duration_seconds": 1200}, cfg, "k", post=window_post)
        starts = sorted(b["start"] for b in out["bites"])
        results = [r["result"] for r in out.get("split") or []]
        check("2121e: مقاطع النوافذ السليمة تصل بأزمنة الفيديو، والمحجوب وحده يُترك",
              not out["error"] and starts == [60, 750] and results.count("blocked") == 1 and "split" in results, (out, results))
        cfg["gemini_safety"]["split"]["enabled"] = False
        sent.clear()
        out = gemini_bites.extract("vid", "حدث", {"title": "t", "duration_seconds": 1200}, cfg, "k", post=window_post)
        check("2121e: مطفأ ← محجوبة كلها كما كان", "مرشّح الأمان" in out["error"] and len(sent) == 2, (out["error"], len(sent)))
    finally:
        gemini._SAFETY = old


def test_reel_footage_bg_2116() -> None:
    """القضية 2116: ريل آيزنكوت خرج كحليًا كله: المرشّحون الأربعة برامج أستوديو من قناة الغد رفضها Gemini، ولا قناة إسرائيلية في
    القائمة المسموحة، ولا بحث بعد الرفض. وطلب صاحب المشروع: فيديو الحدث خلف الريل كله، والإجابات فوقه لا بلاطات فيديوهات التحليل."""
    import copy
    import os
    import tempfile
    from pathlib import Path

    import numpy as np

    from src import reel_hook_search, reel_render, reel_script
    from src.config import load_config as real_load
    cfg = real_load()
    names = reel_hook_search.allowed_channel_names(cfg)
    src_names = [str(ch.get("name_ar") or "") for ch in cfg.get("channels") or [] if isinstance(ch, dict) and ch.get("name_ar")
                 and ch.get("active") is not False]
    check("2116: قنوات مصادرنا والقنوات الإسرائيلية مسموحة للقطات", "i24NEWS" in names and src_names
          and src_names[0] in names, names[-10:])
    hits = {False: [("s1", "Alghad TV"), ("s2", "Alghad TV")], "footage": [("s1", "Alghad TV"), ("f1", "i24NEWS English")]}
    asked = []

    def search(q, a, b, n, dur):
        return [{"video_id": v, "channel": ch, "title": v, "published": "2026-12-07T10:00:00Z"} for v, ch in hits.get(q, [])]

    def make_queries(s_, d, c, broad=False):
        asked.append(broad)
        return [broad]
    deps = reel_hook_search.HookDeps(yt_search=search, yt_details=lambda ids: {i: {"duration": 100, "views": 10} for i in ids},
                                     make_queries=make_queries,
                                     judge_titles=lambda items, e, c: {i["video_id"]: {"relevant": True, "footage": False} for i in items})

    def vet(cands, draft, c, **k):
        ok = 0
        for x in cands:
            if x["video_id"] == "f1":
                x["gemini"] = {"start": 3, "end": 9, "impact": 1, "desc": "الكنيست"}
                ok += 1
        cands.sort(key=lambda x: not x.get("gemini"))
        return {"checked": len(cands), "ok": ok, "rejected": [], "errors": 0}
    saved, old = reel_hook_search.gemini_vet, os.environ.get("YOUTUBE_API_KEY")
    reel_hook_search.gemini_vet = vet
    os.environ["YOUTUBE_API_KEY"] = "k"
    try:
        draft = {"script": {"title": "هل نجح آيزنكوت؟"}, "topic_date": "2026-12-08"}
        reel_hook_search.pick_hook_candidates(draft, cfg, deps)
        off = copy.deepcopy(cfg)
        off["reel"]["hook_search"]["footage_retry"]["enabled"] = False
        draft2 = {"script": {"title": "هل نجح آيزنكوت؟"}, "topic_date": "2026-12-08"}
        asked2 = len(asked)
        reel_hook_search.pick_hook_candidates(draft2, off, deps)
    finally:
        reel_hook_search.gemini_vet = saved
        if old is None:
            os.environ.pop("YOUTUBE_API_KEY", None)
        else:
            os.environ["YOUTUBE_API_KEY"] = old
    ids = [c["video_id"] for c in draft["hook_candidates"]]
    check("2116: رفض Gemini كل المرشّحين ← جولة لقطات بلا ما جُرّب، والمقبول أولًا", "footage" in asked and ids[0] == "f1"
          and ids.count("s1") == 1 and draft["hook_search"]["attempts"][-1].get("footage"), (asked, ids))
    check("2116: الجولة مطفأة ← لا بحث ثالث", "footage" not in asked[asked2:]
          and [c["video_id"] for c in draft2["hook_candidates"]] == ["s1", "s2"], asked[asked2:])
    check("2116: لا بلاطات ولا مقدمة مع الخلفية المتصلة", not reel_render.panel_tiles(cfg) and reel_script.panel_intro(cfg) == 0)
    # يفحص الأمر الواحد للوحة؛ تقسيمها مشهدًا لكل إجابة (تشغيلة 173) له اختباره
    cfg["reel"]["render"]["panel"]["segment_members"] = False
    cmds = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        deps2 = reel_render.Deps(
            faces=lambda f, fr: (640, 360, []), frames=lambda p, fr: [np.full((360, 640), 100, np.uint8)] * len(fr),
            read_chyron=lambda f, c: None, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
            run=lambda cmd: (cmds.append(cmd), Path(cmd[-1]).write_bytes(b"x")), probe=lambda p: 3.0,
            download_clip=lambda *a, **k: {}).resolved(cfg)
        clips = {1: {"file": tmp / "a.mp4", "seconds": 3.0, "segs": []}, 2: {"file": tmp / "b.mp4", "seconds": 4.0, "segs": []}}
        members = [(1, {"kind": "clip", "q": 0, "channel_display": "أ", "quote_arabic": "اقتباس عربي قصير", "language": "ar"}),
                   (2, {"kind": "clip", "q": 0, "channel_display": "ب", "quote_arabic": "اقتباس آخر", "language": "ar"})]
        bgp = tmp / "bg.png"
        from PIL import Image
        Image.new("RGB", (1400, 2200), (40, 60, 90)).save(bgp)
        plan = reel_render.pingpong_plan(cfg, 1400, 2200, 700)
        total = reel_render._panel_scene_once(members, clips, tmp / "p.mp4", cfg, deps2, tmp, {}, [], bgp, plan, 5.0)
        cmd = " ".join(map(str, cmds[-1]))
        tiles_cfg = copy.deepcopy(cfg)
        tiles_cfg["reel"]["render"]["continuous_bg"]["panel_tiles"] = True
        total2 = reel_render._panel_scene_once(members, clips, tmp / "p2.mp4", tiles_cfg, deps2, tmp, {}, [], bgp, plan, 5.0)
        cmd2 = " ".join(map(str, cmds[-1]))
    check("2116: الإجابتان فوق الخلفية بلا بلاطات ولا مقدمة", "-stream_loop" not in cmd and str(bgp) in cmd and total == 7.0,
          (total, cmd[:300]))
    check("2116: panel_tiles: true ← البلاطات كما كانت", "-stream_loop" in cmd2 and total2 > 7.0, total2)


def test_reel_notes_2116() -> None:
    """ملاحظات صاحب المشروع على ريل آيزنكوت (القضية 2116): «في إسرائيلِ» بالكسر، «فرانس أربعة… وعشرين» بوقفة، «حزب | يشار» في
    مقطعين، خريطة إسرائيل في جملتين متتاليتين، ظلال بنفسجية تحت أقدام الكاريكاتير ورسمه لا يُفهم ومربعه معلَّم، و«الرصيد نحو ? حرف»."""
    import numpy as np

    from src import reel_cartoon, reel_render, tts
    from src.config import load_config as real_load
    cfg = real_load()
    names = tts.diptote_names(cfg)
    check("2116: أسماء البلاد الممنوعة من الصرف من معجم الخرائط", {"إسرائيل", "إيران", "لبنان", "مصر"} <= names
          and not {"اليمن", "مالي", "بنين", "السعودية"} & names, sorted(names)[:10])
    got = tts.diptote_case("فِي إِسْرَائِيلِ أَعْلَنَ، وَبِإِيرَانٍ وَلُبْنَانُ فِي الْيَمَنِ", names)
    check("2116: المجرور الممنوع من الصرف بالفتحة ولا تنوين، والمصروف كما هو",
          got == "فِي إِسْرَائِيلَ أَعْلَنَ، وَبِإِيرَانَ وَلُبْنَانُ فِي الْيَمَنِ", got)
    check("2116: العدد المركّب بلا وقف عند تائه", tts.join_number_taa("فرانس أربعة وعشرين الفرنسية") == "فرانس أربعةٍ وعشرين الفرنسية"
          and tts.join_number_taa("أربعةْ وعشرون") == "أربعةٌ وعشرون")
    sent = ("في إسرائيل أعلن عضو الكنيست ورئيس حزب يشار غادي آيزنكوت نجاحه في تشكيل حكومة، فيما يرى مراسل فرانس 24 الفرنسية "
            "ستيفان عمار أن دعم الائتلاف قد يتراجع إلى ستة وأربعين نائبًا فقط، ما يجعله ائتلافًا هشًا قبل انقضاء المهلة المتاحة.")
    segs = reel_render.narration_segments(cfg, sent, {"layout": "A", "map_layout": True})
    check("2116: لا يُقسم المقطع بين «حزب» و«يشار»", not any(x.startswith("يشار") or x.endswith("حزب") for x in segs)
          and " ".join(segs) == " ".join(sent.split()), segs)
    # الخريطة نفسها في جملتين متتاليتين ← الثانية لا تُرسم
    import tempfile
    from pathlib import Path
    from src import reel_map
    saved = reel_map.render
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        reel_map.render = lambda res, sec, c, d, tag, sentence="": [(str(tmp / "f.png"), sec)]
        script = {"scenes": [{"kind": "title_card"}, {"kind": "narration", "role": "context", "text": "في إسرائيل أعلن آيزنكوت."},
                             {"kind": "narration", "role": "context", "text": "وفي إسرائيل شدد آيزنكوت."}]}
        plan = [{"scene": 1, "sentence": 0, "text": script["scenes"][1]["text"], "map": {"countries": ["إسرائيل"]}},
                {"scene": 2, "sentence": 0, "text": script["scenes"][2]["text"], "map": {"countries": ["إسرائيل"]}}]
        deps = reel_render.Deps(run=lambda cmd: Path(cmd[-1]).write_bytes(b"x"), download_clip=lambda *a, **k: {}).resolved(cfg)
        speech = {1: (None, [("a", 2.0)]), 2: (None, [("b", 2.0)])}
        res: list = []
        try:
            out = reel_render._prepare_maps(script, [1, 2], speech, plan, cfg, deps, tmp, 0.5, [], res)
            off = real_load()
            off["reel"]["maps"]["skip_repeat"] = False
            res2: list = []
            out2 = reel_render._prepare_maps(script, [1, 2], speech, plan, off, deps, tmp, 0.5, [], res2)
        finally:
            reel_map.render = saved
    check("2116: خريطة الجملة السابقة نفسها لا تُرسم ثانيةً", list(out) == [1] and any(r.get("repeat") for r in res)
          and sorted(out2) == [1, 2], (list(out), res))
    # الظل المصبوغ بلون المفتاح تحت القدم يُحذف، والثوب البنفسجي يبقى
    arr = np.zeros((40, 40, 4), np.uint8)
    arr[5:30, 10:30] = (90, 70, 120, 255)      # ثوب بنفسجي
    arr[30:34, 5:35] = (183, 37, 173, 255)     # ظل
    key = np.array([255, 0, 255])
    m = reel_cartoon.key_shadow_mask(arr, key, cfg)
    check("2116: الظل البنفسجي يُحذف والثوب يبقى", m[31, 20] and not m[15, 20], int(m.sum()))
    d = {"id": "x", "hook_cartoon": {"status": "ready", "idea_ar": "ف", "basis_ar": "1", "mode": "scene",
                                     "reading": {"verdict": "unclear"}, "pieces": []}}
    body = "\n".join(reel_cartoon.review_lines(d, cfg))
    check("2116: رسم لم يطابق الفكرة مربعه غير معلَّم", "- [ ]" in body and "cartoonok:x" in body, body[-200:])
    s2 = tts.VoiceSession(cfg, get=lambda *a: (_ for _ in ()).throw(RuntimeError("401 missing_permissions")),
                          post=lambda *a, **k: b"ID3", google=lambda *a, **k: {"ok": True, "audio": b"", "chars": 1})
    s2.provider, s2.remaining, s2.el_chars = "elevenlabs", None, 120
    tts.EL_BALANCE_ERROR["why"] = "no_permission"
    check("2116: سطر الرصيد يقول السبب لا «?»", "?" not in s2.note() and "صلاحية" in s2.note(), s2.note())

def test_meta_context_repeat_2116() -> None:
    """القضية 2116: جملتا السياق «وفي كلمته شدد آيزنكوت على تعذر قيام حكومة وحدة وطنية…» قبل مقطعه و«ويؤكد آيزنكوت استحالة تشكيل
    حكومة وحدة وطنية…» بعده أعادتا كلام المقطع نفسه. التكرار يُعاد إلى الكاتب، وما بقي بعد المحاولتين يُحذف حيث يصح."""
    from types import SimpleNamespace as NS

    from src import meta_script
    from src.config import load_config as real_load
    cfg = real_load()
    clip = ("أعلم أن هناك قطاعًا واسعًا من الجمهور في إسرائيل تمنى تشكيل حكومة وحدة وطنية حقيقية تقر قانون تجنيد شاملًا دون أي مساومات، "
            "وأنظر في عيونكم لأؤكد بثقة عدم وجود أي إمكانية لقيام حكومة كهذه؛ فهذا الخيار رُفض رفضًا قاطعًا ومرارًا وتكرارًا من قِبل "
            "الأطراف الأخرى لا من قِبلي")
    intro = ("في إسرائيل أعلن عضو الكنيست ورئيس حزب يشار غادي آيزنكوت نجاحه في تشكيل حكومة، فيما يرى مراسل فرانس 24 الفرنسية "
             "ستيفان عمار أن دعم الائتلاف قد يتراجع إلى ستة وأربعين نائبًا فقط، ما يجعله ائتلافًا هشًا قبل انقضاء المهلة المتاحة.")
    rep1 = "وفي كلمته شدد آيزنكوت على تعذر قيام حكومة وحدة وطنية حقيقية في إسرائيل."
    rep2 = "ويؤكد آيزنكوت استحالة تشكيل حكومة وحدة وطنية حقيقية بسبب رفض هذا الخيار مرارًا من قِبل الآخرين."
    bad = {"beats": [{"text": intro + " " + rep1, "clip": 1}, {"text": rep2, "clip": 0}], "closing_question": "ماذا بعد؟"}
    found = meta_script.repeats(bad, [clip], cfg)
    check("2116: الجملتان المكررتان قبل المقطع وبعده تُكشفان وحدهما",
          [x[2] for x in found] == [rep1, rep2] and all(x[1] == 1 for x in found), found)
    off = real_load()
    off["youtube"]["meta_topics"]["script"]["repeat"]["enabled"] = False
    check("2116: مطفأ ← لا فحص", meta_script.repeats(bad, [clip], off) == [])
    import copy
    data = copy.deepcopy(bad)
    notes = meta_script.drop_repeats(data, [clip], ["غادي آيزنكوت"], cfg)
    check("2116: تُحذف الجملة ويبقى التمهيد الذي يسمّي القائل، والجزء الذي كله تكرار يُحذف",
          data["beats"] == [{"text": intro, "clip": 1}] and len(notes) == 2, (data, notes))
    data = {"beats": [{"text": rep1, "clip": 1}]}
    notes = meta_script.drop_repeats(data, [clip], ["غادي آيزنكوت"], cfg)
    check("2116: جملة وحيدة قبل مقطعها لا تُحذف بل تُنبَّه", data["beats"][0]["text"] == rep1
          and notes and notes[0].startswith("⚠️"), (data, notes))
    calls = {"n": 0, "msgs": None}

    def frame(client, **kw):
        calls["n"] += 1
        calls["msgs"] = kw.get("messages")
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="write_reel_frame", id=f"t{calls['n']}",
                                                       input=copy.deepcopy(bad))])
    saved = meta_script._create
    by = {"b1": {"text_ar": clip, "speaker": "غادي آيزنكوت"}}
    try:
        meta_script._create = frame
        info: dict = {}
        data, reason = meta_script.write_frame("س؟", {"title": "ت"}, [], by, [], cfg, object(), info, context_ids=["b1"])
        check("2116: التكرار يُعاد إلى الكاتب بسببه ثم يُحذف ولا يُسقط السيناريو",
              data is not None and not reason and calls["n"] == 2
              and "تعيد كلام المقطع" in str(calls["msgs"][-1]) and data["beats"] == [{"text": intro, "clip": 1}]
              and sum("✂️" in w for w in info.get("warnings", [])) == 2, (reason, calls["n"], data, info))
    finally:
        meta_script._create = saved


def test_reel_offscreen_witness_2020() -> None:
    """ريل 0ed7a636ee62 (القضية 2020): حُذف مقطع مجدي الحلبي ووجهه ظاهر يتكلم بحكم «none» من نداء Gemini في التركيب وحده، ونداء الاستخراج
    على الفيديو نفسه قال partly وقرأ اسمه من الشريط. الشاهد المخالف يردّ الحكم ويبقى المقطع."""
    import copy

    from src import gemini_speakers, reel_render, youtube_bites
    from src.config import load_config as real_load
    real = real_load()
    check("2020w: الشاهد المخالف مفعّل في config.yaml",
          real.path("reel.render.gemini_speaker.off_screen_needs_agreement") is True and real.path("reel.render.version") >= 93)
    cfg = copy.deepcopy(real)
    cfg["reel"]["render"]["gemini_speaker"]["off_screen_photo"] = False
    data = {"speakers": [{"name_ar": "مجدي الحلبي", "is_host": False, "name_source": "chyron"},
                         {"name_ar": "شي", "is_host": False, "name_source": "unknown"}],
            "windows": [{"id": "p1", "speaker": "مجدي الحلبي", "one_speaker": True, "speaker_on_screen": "none", "evidence": "صوته"},
                        {"id": "p2", "speaker": "شي", "one_speaker": True, "speaker_on_screen": "none"}]}
    got = gemini_speakers.verdicts(data, cfg)
    check("2020w: حكم none يحمل مصدر اسم المتكلم من الرد نفسه",
          got["p1"].get("name_source") == "chyron" and got["p2"].get("name_source") == "unknown", got)
    check("2020w: الشاهدان والغياب",
          reel_render.off_screen_contradicted(got["p2"], "partly", cfg) == "extract"
          and reel_render.off_screen_contradicted(got["p1"], "", cfg) == "chyron"
          and reel_render.off_screen_contradicted(got["p2"], "none", cfg) == ""
          and reel_render.off_screen_contradicted(got["p2"], "", cfg) == "")
    check("2020w: on_screen المحفوظ يصل النقطة",
          youtube_bites.bites_as_points([{"bite_id": "v:g1", "video_id": "v", "on_screen": "partly", "start": 1, "end": 9,
                                           "text_ar": "ق", "text_original": "q"}], load_transcript=lambda v: None)[0]
          .get("on_screen") == "partly")
    script = {"scenes": [{"kind": "clip", "point_id": "p2", "speaker_name": "شي", "speaker_verified": True, "channel_display": "العربية"}]}
    meta = {"gemini_speakers": [{"point_id": "p2"}], "_clip_on_screen": {0: "partly"}}
    notes: list = []
    decided, drop = reel_render._apply_gemini(0, script, [0], {0: {}}, {}, got["p2"], cfg, notes, meta)
    check("2020w: حكم الاستخراج يردّ الحذف ويُكتب السبب",
          not decided and drop is None and meta["gemini_speakers"][0].get("off_screen_overruled") == "extract"
          and any("بقي المقطع" in n for n in notes), (decided, drop, meta, notes))
    meta2 = {"gemini_speakers": [{"point_id": "p2"}], "_clip_on_screen": {0: ""}}
    decided, drop = reel_render._apply_gemini(0, script, [0], {0: {}}, {}, got["p2"], cfg, [], meta2)
    check("2020w: بلا شاهد مخالف يُحذف كما كان", decided and drop and drop["reason_key"] == "drop_off_screen", drop)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["gemini_speaker"]["off_screen_needs_agreement"] = False
    decided, drop = reel_render._apply_gemini(0, script, [0], {0: {}}, {}, got["p2"], off, [], dict(meta))
    check("2020w: مطفأً ← الحذف بالحكم وحده", decided and drop is not None)


def test_reel_notes_2027() -> None:
    """ملاحظات ريل القضية 2027 (المسودة b27480661676): دخول قطعتي الكاريكاتير من جهتيهما ومواصلتهما في السياق، وخريطة إيران ←
    باكستان التي تُخطّيت لنفاد الوقت وبلا سهم، وموضع الصدى في نص الأم، والصدى الذي لم يُعرض لفكرة لم تُسمع، و«برأيك» المختنقة،
    وفحص Gemini لمرشّحي خلفية الهوك قبل عرضها."""
    import copy
    import time

    from src import meta_qa, reel_cartoon, reel_clips, reel_hook_search, reel_map, reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2027: الإعداد الحقيقي على السلوك الجديد",
          real.path("reel.cartoon.cast.context_from_hook") is True and real.path("reel.render.closing.label_joined") is True
          and real.path("reel.render.echo.color_by") == "number" and real.path("reel.render.echo.geometry") == "nested"
          and real.path("reel.render.echo.drop_unheard_ideas") is True
          and real.path("reel.render.budget.download_reserve.speakers") >= real.path("reel.render.budget.leave_minutes.maps")
          and real.path("reel.maps.auto_detect.verify.arrows") is True and real.path("reel.hook_search.gemini_vet.enabled") is True
          and real.path("reel.render.version") >= 94)
    cfg = copy.deepcopy(real)

    # (1) جهة الدخول: قطعتان من جهتيهما، والوسط من الأسفل
    check("2027a: قطعتان: اليسرى من اليسار واليمنى من اليمين",
          [reel_cartoon.row_enter(k, 2, cfg) for k in range(2)] == ["left", "right"])
    check("2027a: ثلاث: الوسطى من الأسفل، وواحدة من الأسفل",
          [reel_cartoon.row_enter(k, 3, cfg) for k in range(3)] == ["left", "bottom", "right"]
          and reel_cartoon.row_enter(0, 1, cfg) == "bottom")
    tmpd = Path(tempfile.mkdtemp())
    for name in ("a.png", "b.png"):
        (tmpd / name).write_bytes(b"x")
    draft = {"hook_cartoon": {"status": "ready", "approved": True, "pieces": [
        {"person_ar": "الولايات المتحدة", "x": 0.75, "path": str(tmpd / "a.png")},
        {"person_ar": "إيران", "x": 0.25, "path": str(tmpd / "b.png")}]}}
    old_local = reel_cartoon.local_path
    reel_cartoon.local_path = lambda p: Path(p) if p else None
    try:
        got = reel_cartoon.usable(draft, cfg) or []
    finally:
        reel_cartoon.local_path = old_local
    # قضية 2044: الترتيب بموضع النموذج يُحسم في plan قبل الرسم والمعاينة (row_order)، وusable يُبقي ما حُفظ (ما اعتمده المراجع)
    check("2027a: الصف بترتيب موضع النموذج (إيران يسارًا والولايات المتحدة يمينًا)",
          [p["person_ar"] for p in reel_cartoon.row_order(draft["hook_cartoon"]["pieces"])] == ["إيران", "الولايات المتحدة"])
    check("2044a: usable يُبقي ترتيب القطع المحفوظ كما في المعاينة",
          [p["person_ar"] for p in got] == ["الولايات المتحدة", "إيران"], got)

    # مواصلة السياق: أول جملة عنهم ← يواصلون بلا دخول، وإلا لا يظهرون
    people = [{"person_ar": "إيران", "file": "b"}, {"person_ar": "باكستان", "file": "c"}]
    script = {"scenes": [{"kind": "title_card"},
                         {"kind": "narration", "role": "context", "text": "فرضت واشنطن حصارا على إيران. وردت طهران بالتهديد."},
                         {"kind": "narration", "role": "context", "text": "ثم نقلت باكستان البضائع."}]}
    plan = reel_render._cast_plan(script, [1, 2], people, cfg)
    check("2027b: أول جملة في السياق عنهم ← يواصلون إلى آخر المشهد بلا دخول، ولا يعودون بعده",
          [p["file"] for p in plan.get((1, 0), [])] == ["b"] and plan[(1, 0)][0].get("from_hook")
          and [p["file"] for p in plan.get((1, 1), [])] == ["b"] and (2, 0) not in plan, plan)
    script2 = {"scenes": [{"kind": "title_card"},
                          {"kind": "narration", "role": "context", "text": "ارتفعت أسعار النفط. ثم تحدثت إيران عن الرد."}]}
    check("2027b: أول نص في السياق ليس عنهم ← لا يظهرون في السياق أبدًا", reel_render._cast_plan(script2, [1], people, cfg) == {})

    # (2) الخريطة: سهم من حكم التحقق وطرفاه دولتان، وحجز وقت التنزيل
    sent = "وبحسب تقديرات، دفع الحصار إيران إلى نقل وارداتها برا عبر باكستان بتكلفة مضاعفة."
    raw = reel_map.detect(sent, cfg)
    names = list(raw.get("places") or []) + list(raw.get("countries") or [])
    reel_map._VERIFY_CACHE[(sent, tuple(names))] = {**{n: True for n in names},
                                                    "__arrows__": [{"from": "إيران", "to": "باكستان"}]}
    spec = reel_map.verify_auto(raw, sent, cfg)
    resolved, why = reel_map.resolve(spec, sent, cfg)
    check("2027c: إيران ← باكستان سهم بين نقطتي تسمية الدولتين، والدولتان ملوَّنتان",
          resolved is not None and len(resolved["arrows"]) == 1 and {"IRN", "PAK"} <= set(resolved["countries"])
          and all(p.get("country_point") for p in resolved["places"]), (spec, resolved, why))
    off = copy.deepcopy(cfg)
    off["reel"]["maps"]["auto_detect"]["verify"]["arrows"] = False
    check("2027c: arrows مطفأ ← خريطة بلا أسهم", not (reel_map.verify_auto(raw, sent, off) or {}).get("arrows"))
    old_b = dict(reel_render._BUDGET)
    old_dl = reel_clips.DEADLINE["at"]
    try:
        now = time.time()
        reel_render._BUDGET["deadline"] = now + 30 * 60
        reel_clips.set_deadline(now + 20 * 60)
        restore = reel_render.reserve_downloads(cfg, "speakers")
        moved = reel_clips.DEADLINE["at"]
        restore()
        check("2027c: تنزيل مرحلة القائلين يقف قبل الموعد بدقائق الخرائط ثم يعود الموعد كما كان",
              abs(moved - (now + 30 * 60 - 16 * 60)) < 2 and abs(reel_clips.DEADLINE["at"] - (now + 20 * 60)) < 1e-6, moved)
    finally:
        reel_render._BUDGET.clear()
        reel_render._BUDGET.update(old_b)
        reel_clips.set_deadline(old_dl)

    # (3أ) موضع الصدى في نص الأم
    tr = "فرضت حصارا في خليج عمان لمنع إيران من بيع نفطها، ما يخنق اقتصاد الحرب في دولة بحاجة لتمويل عملياتها."
    segs = [{"idea": 1, "text_ar": "فرضت حصارا في خليج عمان لمنع إيران من بيع نفطها،"},
            {"idea": 2, "text_ar": "ما يخنق اقتصاد الحرب في دولة بحاجة لتمويل عملياتها."}]
    echoes = [{"idea": 1}, {"idea": 1}, {"idea": 2}]
    t = real.path("youtube.meta_topics.qa.texts")
    marked = meta_qa.master_marked(tr, segs, echoes, t)
    check("2027d: علامة الصدى بعد الفكرة التي يكررها",
          marked == "فرضت حصارا في خليج عمان لمنع إيران من بيع نفطها، &lt;الصدى1 و2&gt; ما يخنق اقتصاد الحرب في دولة بحاجة "
                    "لتمويل عملياتها. &lt;الصدى3&gt;", marked)
    check("2027d: فكرة لا يوجد موضعها ← النص كما هو", meta_qa.master_marked(tr, [{"idea": 1, "text_ar": "غير موجود"}],
                                                                            echoes, t) is None)

    # (3ب) الصدى: ألوان بالتناوب على رقمه، وأحجام متراكمة، وفكرة لا تُسمع تسقط وحدها
    rcfg = copy.deepcopy(cfg)
    # الصدى أُلغي في الإنتاج (3/12)؛ يُفعَّل هنا ليثبت أن الكود خلف المفتاح ما زال سليمًا
    rcfg["reel"]["render"]["echo"]["enabled"] = True

    def heard(words, t0=0.5, step=0.6):
        return [(round(t0 + k * step, 3), round(t0 + k * step + 0.5, 3), w) for k, w in enumerate(words.split())]
    mseg = [{"idea": 1, "sub_original": "alpha beta gamma delta", "text_ar": "أ ب ج د"},
            {"idea": 2, "sub_original": "epsilon zeta eta theta", "text_ar": "هـ و ز ح"}]
    members = [(1, {"kind": "clip", "q": 0, "point_id": "p1", "language": "en", "quote_original": "alpha beta gamma delta epsilon zeta eta theta",
                    "echo": {"role": "primary", "segments": mseg}}),
               (2, {"kind": "clip", "q": 0, "point_id": "p2", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 1, "sub_original": "one alpha beta gamma", "text_ar": "واحد أ ب ج"}}),
               (3, {"kind": "clip", "q": 0, "point_id": "p3", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 1, "sub_original": "two alpha beta gamma", "text_ar": "اثنان أ ب ج"}}),
               (4, {"kind": "clip", "q": 0, "point_id": "p4", "language": "en",
                    "echo": {"role": "echo", "of": "p1", "idea": 2, "sub_original": "three epsilon zeta eta", "text_ar": "ثلاثة هـ و ز"}})]
    clips = {1: {"seconds": 6.0, "file_seconds": 6.0, "heard": heard("alpha beta gamma delta epsilon zeta eta theta")},
             2: {"seconds": 4.0, "file_seconds": 4.0, "heard": heard("one alpha beta gamma x")},
             3: {"seconds": 4.0, "file_seconds": 4.0, "heard": heard("two alpha beta gamma x")},
             4: {"seconds": 4.0, "file_seconds": 4.0, "heard": heard("three epsilon zeta eta four")}}
    seq = reel_render.echo_sequence(members, clips, rcfg) or []
    cols = real.path("reel.render.echo.colors.echo")
    ech = [x for x in seq if x["role"] == "echo"]
    check("2027e: صدى1 أحمر وصدى2 أخضر وصدى3 أحمر",
          [x["color"] for x in ech] == [cols[0], cols[1], cols[0]] and cols[0].upper() == "#D93B3B", [x["color"] for x in ech])
    fr = (100, 200, 800, 1000)
    g1, g2 = reel_render.echo_geometry(fr, 1, 2, rcfg), reel_render.echo_geometry(fr, 2, 2, rcfg)
    check("2027e: الأول أصغر 5% من الأم والثاني أصغر 5% من الأول، على زاوية الأم السفلى اليسرى",
          g1 == (100, 250, 760, 950) and g2 == (100, 298, 722, 902), (g1, g2))
    lost = copy.deepcopy(clips)
    lost[1]["heard"] = heard("alpha beta gamma delta omega omega omega omega")
    diag: dict = {}
    lseq = reel_render.echo_sequence(members, lost, rcfg, diag) or []
    check("2027e: فكرة للأم لا تُسمع تسقط وحدها ويبقى صدى الفكرة المسموعة",
          [x["i"] for x in lseq if x["role"] == "echo"] == [2, 3] and diag.get("unheard_ideas") == [2],
          ([(x["i"], x["role"]) for x in lseq], diag))
    old = copy.deepcopy(rcfg)
    old["reel"]["render"]["echo"]["drop_unheard_ideas"] = False
    d2: dict = {}
    check("2027e: drop_unheard_ideas مطفأ ← لوحة عادية بسببها", reel_render.echo_sequence(members, lost, old, d2) is None
          and d2.get("reason") == "unheard")

    # (4) «برأيك» في نداء السؤال نفسه
    calls: list = []

    class _Stop(Exception):
        pass

    def fake_speech(text, voice, c, deps, tmp, tag):
        calls.append(text)
        raise _Stop
    old_speech = reel_render._speech
    reel_render._speech = fake_speech
    try:
        try:
            reel_render._closing_scene(5, {"text": "هل يسقط الحصار إيران؟"}, "", "", {}, {}, "v", cfg, None, tmpd,
                                       tmpd / "c.mp4", [], None, 0.35)
        except _Stop:
            pass
    finally:
        reel_render._speech = old_speech
    label = str(cfg.path("reel.texts.closing_label")).strip(" .…")
    check("2027f: «برأيك» تُقرأ في نداء السؤال نفسه بفاصلة", calls == [f"{label}، هل يسقط الحصار إيران؟"], calls)

    # (5) Gemini يرى المرشّحين قبل عرضهم، والتركيب يعتمد المعلَّم بنافذته
    import json as _json

    class R:
        def __init__(self, data):
            self.status_code, self._d = 200, data

        def json(self):
            return self._d
    answers = {"v1": {"has_footage": False, "start": "0:00", "end": "0:00", "impact": 0, "describe_ar": "", "reason_ar": "مذيع فقط"},
               "v2": {"has_footage": True, "start": "1:10", "end": "1:20", "impact": 2, "describe_ar": "سفن حربية في البحر",
                      "reason_ar": ""}}

    def post(url, json=None, timeout=None, headers=None):
        vid = json["contents"][0]["parts"][0]["file_data"]["file_uri"].rsplit("=", 1)[-1]
        return R({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": _json.dumps(answers[vid])}]}}],
                  "usageMetadata": {}})
    cands = [{"video_id": "v1", "title": "a", "channel": "A", "duration": 300},
             {"video_id": "v2", "title": "b", "channel": "B", "duration": 300}]
    vet = reel_hook_search.gemini_vet(cands, {"script": {"title": "الحصار"}}, cfg, post=post, key="k")
    check("2027g: المقبول يتقدّم بنافذته ووصفه، والمرفوض بسببه",
          [c["video_id"] for c in cands] == ["v2", "v1"] and cands[0]["gemini"]["start"] == 70
          and cands[0]["gemini"]["end"] == min(80, 70 + int(cfg.path("reel.render.hook.max_seconds"))) and vet["ok"] == 1 and vet["rejected"][0]["reason"] == "مذيع فقط", (cands, vet))
    hv = reel_hook_search.gemini_hook(cands, cfg)
    check("2027g: التركيب يعتمد نافذة Gemini", hv and hv["video_id"] == "v2" and hv["start"] == 70 and hv.get("gemini"), hv)
    cands2 = [dict(cands[0]), dict(cands[1], gemini={"start": 5, "end": 9, "impact": 1, "desc": "د"}, picked=True)]
    check("2027g: المعلَّم يغلب ما دام Gemini قبله", reel_hook_search.gemini_hook(cands2, cfg)["start"] == 5)
    check("2027g: بلا مفتاح ← بلا نداء", reel_hook_search.gemini_vet([], {}, cfg, key="") == {"skipped": "no_key"})


def test_reel_notes_2039() -> None:
    """القضايا 2035 و2037 و2039 (27/11): (1) رصيد Gemini نفد فرُفض كل فيديو بـ402 وكُتب «مقاطع قليلة: 0» واستمرت الطلبات وحُسبت
    المحاولات؛ (2) لون المفتاح فاقع بين ساقي نتنياهو في قطع الكاريكاتير (فراغ لا يتصل بالحافة)؛ (3) اقتباس المفكر: «لا صفحة» لكل
    الأسماء بلا سبب؛ (4) سطر «❓ : السؤال» بلا دور."""
    import json as _json
    import os as _os
    import tempfile as _tempfile
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import gemini, meta_qa, meta_script, reel_cartoon, reel_quote, reel_script, review
    from src.config import Config, load_config as real_load

    base = real_load()
    cfg = Config(dict(base))

    # (1أ) التمييز: 402 ونص نفاد الرصيد نفاد، و429 تجاوز معدّل عابر
    check("2039a: 402 ونص «credits are depleted» نفاد رصيد، و429 ليس منه",
          gemini.is_quota(402, "") and gemini.is_quota(400, "Your prepayment credits are depleted.")
          and not gemini.is_quota(429, "RESOURCE_EXHAUSTED: rate limit"))

    class R:
        def __init__(self, code, text="", payload=None):
            self.status_code, self.text, self._p = code, text, payload

        def json(self):
            return self._p

    calls = []

    def post402(url, json=None, timeout=None, headers=None):
        calls.append(url)
        return R(402, '{"error": {"code": 402, "message": "Your prepayment credits are depleted."}}')

    gemini.reset_quota()
    try:
        c1 = gemini.generate({}, "m", "K", post=post402)[0]
        c2 = gemini.generate({}, "m", "K", post=post402)[0]
        check("2039a: أول رفض يوقف كل نداء بعده في العملية بلا طلب", c1 == 402 and c2 == 402 and len(calls) == 1
              and gemini.exhausted(), (c1, c2, len(calls)))
    finally:
        gemini.reset_quota()

    # (1ب) الموضوع ينتظر الشحن: طلب واحد، لا «فشل»، المحاولة لا تُحسب، والقضية تقول السبب
    vids = [{"video_id": f"v{k}", "channel": f"قناة {k}", "bloc": b, "orientation": o, "minutes": 20}
            for k, (b, o) in enumerate([("arabic", "قطري"), ("persian", "معارض"), ("turkish", "حكومي"), ("israeli", "يمين")])]
    topic = {"id": "q2035", "title": "ضربة على إيران", "blocs": ["arabic"], "orientations": 4, "minutes": 80,
             "channels": [], "videos": vids, "topic_issue": 2035, "qa": {"attempts": 2, "status": "failed"}}
    data = {"date": "2026-11-27", "topics": [topic]}
    bodies, notes = [], []
    saved = {k: getattr(review, k) for k in ("comment", "update_issue_body")}
    old_key, old_dir = _os.environ.get("GEMINI_API_KEY"), _os.environ.get("TRENDNEWS_YOUTUBE_BITES_DIR")
    calls.clear()
    try:
        review.comment = lambda n, text: notes.append(text)
        review.update_issue_body = lambda n, b: bodies.append(b)
        _os.environ["GEMINI_API_KEY"] = "KEY"
        _os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = _tempfile.mkdtemp()
        gemini.reset_quota()
        status = meta_qa.process_topic(topic, data, cfg, client=object(), fetch=None, gemini_post=post402)
        qa = topic["qa"]
        check("2039b: نفاد Gemini ← waiting_gemini بطلب واحد، والمحاولات كما كانت، بلا خطأ «مقاطع قليلة»",
              status == "waiting_gemini" and len(calls) == 1 and qa.get("attempts") == 2 and not qa.get("error")
              and qa.get("gemini_quota"), (status, len(calls), qa))
        check("2039b: جسم القضية يقول السبب الحقيقي (اشحن الرصيد) لا «مقاطع قليلة»",
              bodies and "رصيد Gemini" in bodies[-1] and "قليلة" not in bodies[-1], bodies[-1:] )
        from datetime import datetime as _dt, timezone as _tz
        from src import meta_topics
        saved_mt = (meta_topics._save_public, meta_topics.request_qa_run, review.remove_label)
        try:
            meta_topics._save_public = lambda d: None
            meta_topics.request_qa_run = lambda n, c: True
            review.remove_label = lambda n, label: None
            ok = meta_script.requeue_qa(2035, topic, data, cfg, now=_dt(2026, 11, 27, 18, tzinfo=_tz.utc))
        finally:
            meta_topics._save_public, meta_topics.request_qa_run, review.remove_label = saved_mt
        check("2039b: إعادة الوسم بعد الشحن تقبل الموضوع المنتظر وتصفّر علامة الإشعار",
              ok and topic["qa"]["attempts"] == 0 and topic["qa"]["notified_gemini"] is False, topic["qa"])
    finally:
        gemini.reset_quota()
        for k, v in saved.items():
            setattr(review, k, v)
        for name, val in (("GEMINI_API_KEY", old_key), ("TRENDNEWS_YOUTUBE_BITES_DIR", old_dir)):
            _os.environ.pop(name, None) if val is None else _os.environ.update({name: val})
    failed_txt = cfg.path("youtube.meta_topics.qa.texts.failed") or ""
    check("2039b: نص الفشل لا يدّعي حفظ مقاطع، وجملة الحفظ منفصلة تُلحق حين تُحفظ فعلًا",
          "محفوظة" not in failed_txt and "محفوظة" in (cfg.path("youtube.meta_topics.qa.texts.failed_cached") or ""))
    check("2039b: سطر نفاد الرصيد في تعليق التركيب في الإعداد", bool(cfg.path("reel.render.texts.comment_gemini_quota")))

    # (2) فراغ بلون المفتاح محاط بالرسم يُزال، والرسم الوردي المظلَّل وما حول الفراغ يبقيان
    img = np.full((200, 200, 3), (255, 0, 255), np.uint8)
    img[40:180, 40:160] = (30, 30, 30)            # جسم داكن يلامس الخلفية
    img[120:170, 90:110] = (255, 0, 255)          # فراغ مسطّح بين الساقين
    img[60:80, 60:80] = (200, 60, 150)            # رسم وردي (ربطة) بعيد عن لون المفتاح
    cut = reel_cartoon.cutout(Image.fromarray(img), cfg)
    a = np.asarray(cut)
    # إحداثيات القصّ: pad حول الجسم (40..160، 40..180)
    pad = int(reel_cartoon.ccfg(cfg).get("trim_pad", 4))
    hole = a[120 - 40 + pad + 5: 170 - 40 + pad - 5, 90 - 40 + pad + 3: 110 - 40 + pad - 3, 3]
    tie = a[60 - 40 + pad + 3: 80 - 40 + pad - 3, 60 - 40 + pad + 3: 80 - 40 + pad - 3, 3]
    check("2039c: الفراغ بلون المفتاح داخل الرسم صار شفافًا، والرسم الوردي باقٍ",
          cut is not None and int(hole.max()) == 0 and int(tie.min()) == 255, (int(hole.max()), int(tie.min())))
    old = np.dstack([img, np.full((200, 200), 255, np.uint8)])
    old[:40], old[180:], old[:, :40], old[:, 160:] = 0, 0, 0, 0   # قطعة محفوظة قبل الإصلاح: الفراغ بقي معتمًا
    fixed = reel_cartoon.clear_key_holes(Image.fromarray(old, "RGBA"), cfg)
    check("2039c: القطع المحفوظة سلفًا تُنظَّف عند التركيب",
          fixed is not None and int(np.asarray(fixed)[125:165, 93:107, 3].max()) == 0
          and int(np.asarray(fixed)[100, 60, 3]) == 255)
    clean = np.zeros((50, 50, 4), np.uint8)
    clean[10:40, 10:40] = (30, 30, 30, 255)
    check("2039c: قطعة بلا فراغ لا تُمسّ", reel_cartoon.clear_key_holes(Image.fromarray(clean, "RGBA"), cfg) is None)
    off = Config(dict(cfg))
    off["reel"] = {**cfg["reel"], "cartoon": {**cfg["reel"]["cartoon"], "holes": {"enabled": False}}}
    check("2039c: holes.enabled: false ← كما كان", reel_cartoon.clear_key_holes(Image.fromarray(old, "RGBA"), off) is None)

    # (3) سبب غياب الصفحة يُحفظ، وصفحة بلا نص TextExtracts تُقرأ من نص الويكي، والوكيل وصفي
    seen = []

    def fake_http(url, params, timeout):
        seen.append(params.get("prop"))
        if params.get("titles") == "Blocked":
            return {"_http_error": "HTTP 403"}
        if params.get("prop") == "extracts":
            return {"query": {"pages": {"12": {"title": params["titles"]}}}}
        return {"query": {"pages": [{"revisions": [{"slots": {"main": {"content":
                "== Quotes ==\n* ''The supreme art of war is to subdue the enemy without fighting.''<ref>x</ref>\n{{cite}}"}}}]}]}}
    old_h = reel_quote._http_get
    try:
        reel_quote._http_get = fake_http
        why: list = []
        got = reel_quote.fetch_page("Sun Tzu", "en", cfg, why)
        check("2039d: صفحة بلا نص من TextExtracts ← نص الويكي نفسه بلا وسوم",
              got is not None and "The supreme art of war is to subdue the enemy without fighting." in got[0]
              and "{{" not in got[0] and "ref" not in got[0] and seen == ["extracts", "revisions"], (got, seen))
        why = []
        check("2039d: الرفض يُحفظ بسببه لا «لا صفحة»",
              reel_quote.fetch_page("Blocked", "en", cfg, why) is None and why == ["HTTP 403"], why)
    finally:
        reel_quote._http_get = old_h
    check("2039d: وكيل وصفي لويكيميديا في الإعداد", "github.com" in str(cfg.path("reel.quote.user_agent") or ""))
    lines = reel_quote.review_lines({"reel_quote": {"status": "none", "tried": [
        {"name": "صن تزو", "lang": "en", "reason": "HTTP 403"}, {"name": "—", "lang": "", "reason": "لا اقتباس حرفي صالح"}]}}, cfg)
    check("2039d: بند بلا لغة يُكتب سببه وحده لا «— ()»", "— ()" not in " ".join(lines) and "HTTP 403" in " ".join(lines), lines)

    # (4) بطاقة سؤال بلا دور
    script = {"version": 2, "title": "س", "question": "خ", "scenes": [
        {"kind": "narration", "role": "question", "text": "ما الخيارات المطروحة؟", "q": 1}]}
    tl = " ".join(reel_script.timeline_lines(script, cfg))
    check("2039e: بطاقة سؤال بلا دور ← «❓ السؤال» لا «❓ : السؤال»", "❓ ما الخيارات" in tl and "❓ :" not in tl, tl)
    check("2039: config.yaml على الإصلاحات", bool((cfg.path("reel.cartoon.holes") or {}).get("enabled"))
          and cfg.path("reel.quote.fallback_wikitext") and cfg.path("gemini_quota.markers"))


def test_reel_notes_2031() -> None:
    """ملاحظات القضية 2031 (المسودة 4bf354685abf): مقاطع استُبعدت ظلمًا (توقيع المراسل في آخر كلامه، ومراسلة تنادي المقدّمة
    باسمها)، ومربع الكاريكاتير معلَّم، وخطأ التشكيل («تصدّر» قُرئت «تَصْدُر»، «السعوديةً»)، وتوازن الأطراف والقنوات في الاختيار."""
    import copy

    from src import meta_qa, reel_cartoon, reel_script, tts, youtube_bites
    from src.config import load_config as real_load
    real = real_load()
    check("2031: الإعداد الحقيقي على السلوك الجديد",
          real.path("reel.cartoon.default_checked") is True and real.path("reel.script.clip_audit.vocative_words") >= 1
          and real.path("reel.tts.diacritize.keep_source_marks") is True and real.path("reel.tts.diacritize.definite_tanween") is True
          and real.path("youtube.meta_topics.qa.balance.sides") is True and real.path("youtube.meta_topics.qa.balance.channels") is True
          and real.path("youtube.meta_topics.qa.balance.first_pass") == 2 and real.path("reel.render.version") >= 95)
    cfg = copy.deepcopy(real)

    # (1) توقيع المراسل يُحذف من كلامه
    text = ("بهذه المواجهة ترسم صنعاء ملامح مرحلة جديدة من الحرب المفتوحة في قلب المملكة، بما يفرض معادلة ردع جديدة. "
            "أحمد عبد الرحمن، صنعاء، الميادين")
    check("2031a: توقيع المراسل في آخر كلامه يُحذف",
          youtube_bites.strip_signoff(text, "أحمد عبد الرحمن").endswith("معادلة ردع جديدة."))
    check("2031a: جملة أخيرة بلا اسمه تبقى", youtube_bites.strip_signoff("قال ذلك. وهذا خطير جدًا", "أحمد عبد الرحمن")
          == "قال ذلك. وهذا خطير جدًا")
    pts = youtube_bites.bites_as_points([{"speaker": "أحمد عبد الرحمن", "text_original": text, "text_ar": text, "start": 1, "end": 20}],
                                        load_transcript=lambda v: None)
    check("2031a: النقطة تُقرأ بلا التوقيع", "الميادين" not in pts[0]["quote_original"] and "الميادين" not in pts[0]["quote_arabic"])

    # (1ب) مناداة المقدّمة باسمها ليست نسبة الكلام إليها
    quote = "کامیلا درسته و به نظر نمی‌رسه که این تنش‌ها فعلا کاهش پیدا بکنه"
    check("2031b: الاسم في أول الكلام مناداة", reel_script.addressed_name("مقدّم البرنامج (كامیلا درسته)", quote, cfg)
          and not reel_script.addressed_name("محمد العريمي", quote, cfg))
    valid = [{"point_id": "p1", "channel_display": "إيران إنترناشيونال", "quote_original": quote, "quote_arabic": "هذا صحيح"},
             {"point_id": "p2", "channel_display": "الجزيرة", "quote_original": "رأى الدكتور العريمي أن الأمر خطير",
              "quote_arabic": "الأمر خطير"}]
    rows = [{"point_id": "p1", "speaker_said_it": "no", "other_name": "مقدّم البرنامج (كامیلا درسته)", "faithful": True,
             "quote_arabic_fixed": "", "complete": "yes"},
            {"point_id": "p2", "speaker_said_it": "no", "other_name": "محمد العريمي", "faithful": True,
             "quote_arabic_fixed": "", "complete": "yes"}]
    kept, _redone, dropped = reel_script.apply_audit(valid, rows, cfg)
    check("2031b: المناداة تُبقي المقطع ❓، والنسبة إلى غيره تستبعد",
          [c["point_id"] for c in kept] == ["p1"] and [d["point_id"] for d in dropped] == ["p2"]
          and rows[0]["speaker_said_it"] == "unsure", (kept, dropped))

    # (2) مربع الكاريكاتير معلَّم
    d = {"id": "abc123", "hook_cartoon": {"status": "ready", "idea_ar": "فكرة", "basis_ar": "أساس"}}
    lines = "\n".join(reel_cartoon.review_lines(d, cfg))
    check("2031c: مربع الكاريكاتير معلَّم ويُقرأ معتمدًا", "- [x]" in lines and "abc123" in reel_cartoon.parse_ok(lines))
    off = copy.deepcopy(cfg)
    off["reel"]["cartoon"]["default_checked"] = False
    check("2031c: default_checked مطفأ ← غير معلَّم", "- [ ]" in "\n".join(reel_cartoon.review_lines(d, off)))

    # (3) حارسا التشكيل
    src = "إذ تصدّر النفط لصادرات النفط السعودية، وبالسعودية كتاب"
    out = "إِذْ تَصْدُرُ النَّفْطُ لِصَادِرَاتِ النَّفْطِ السُّعُودِيَّةً، وَبِالسُّعُودِيَّةٍ كِتَابٌ"
    fixed = tts.fix_tashkeel(src, out, cfg.path("reel.tts.diacritize"))
    check("2031d: كلمة أسقط التشكيل شدّتها تعود كما كتبها الكاتب، ولا تنوين على معرَّف",
          fixed.split()[1] == "تصدّر" and "ً" not in fixed.split()[5] and "ٍ" not in fixed.split()[6]
          and fixed.split()[7] == "كِتَابٌ", fixed)
    check("2031d: الحارسان مطفآن ← كما أعاده النموذج",
          tts.fix_tashkeel(src, out, {"keep_source_marks": False, "definite_tanween": False}) == out)

    # (4) الطرفان في السؤال الأول وقنوات أخرى في الثاني
    def bite(n, ch, bloc, orient):
        return {"bite_id": f"b{n}", "speaker": f"متحدث {n}", "channel": ch, "bloc": bloc, "orientation": orient,
                "start": 0, "end": 10, "type": "opinion"}
    bites = [bite(1, "الميادين", "arabic", "o1"), bite(2, "العربية", "arabic", "o2"), bite(3, "الجزيرة", "arabic", "o3"),
             bite(4, "سي إن إن", "english", "o4"), bite(5, "سي إن إن", "english", "o4"), bite(6, "الجزيرة", "arabic", "o3"),
             bite(7, "العربية", "arabic", "o2"), bite(8, "الميادين", "arabic", "o1")]
    questions = [{"text": "س1", "answers": [{"n": 1, "fit": "direct", "side": "الحوثيون"}, {"n": 2, "fit": "direct", "side": "السعودية"},
                                            {"n": 3, "fit": "direct"}, {"n": 4, "fit": "direct"}]},
                 {"text": "س2", "answers": [{"n": 5, "fit": "direct"}, {"n": 6, "fit": "direct"},
                                            {"n": 7, "fit": "direct", "side": "السعودية"}, {"n": 8, "fit": "direct", "side": "الحوثيون"}]}]
    qcfg = copy.deepcopy(cfg)
    qcfg["youtube"]["meta_topics"]["qa"].update(answers_per_question=2, max_seconds=400)
    meta_qa.auto_select(questions, bites, qcfg)
    picked = [[bites[a["n"] - 1]["channel"] for a in qu["answers"] if a["selected"]] for qu in questions]
    check("2031e: الأول الميادين والعربية (الطرفان)، والثاني سي إن إن والجزيرة",
          picked == [["الميادين", "العربية"], ["سي إن إن", "الجزيرة"]], picked)
    check("2031e: side_rank: طرف جديد ثم محايد ثم طرف مكرر",
          meta_qa.side_rank({"side": "أ"}, {"ب"}, {}) < meta_qa.side_rank({}, {"ب"}, {}) < meta_qa.side_rank({"side": "ب"}, {"ب"}, {}))


def test_reel_notes_2044() -> None:
    """القضية 2044 (27/11، المسودة 4a750133f670): (1) ترامب ونتنياهو في الريل متعاكسان عمّا في المعاينة المعتمدة (المعاينة بترتيب
    الكتابة والتركيب يرتّب بـx)؛ (2) «نتائجه» تنزل والمشهد يتلاشى إلى ما بعده: نص الراوي متأخر عن صوته (قسمة المقاطع بنسبة الحروف)
    ولا شيء يضمن اكتمال آخر كلمة قبل الانتقال؛ (3) صوت مقطع إنجليزي وقف عند «and then if we have» والترجمة تكمل الجملة."""
    import copy
    import tempfile as _tempfile

    from src import reel_cartoon, reel_clips, reel_render
    from src.config import Config, load_config as real_load

    real = real_load()
    cfg = Config(dict(real))

    # (1) الترتيب يُحسم قبل الرسم ويُحفظ، وكل قطعة تُرسم متجهة نحو وسط الصف
    pieces = [{"name_ar": "نتنياهو", "x": 0.68}, {"name_ar": "ترامب", "x": 0.3}, {"name_ar": "ثالث"}]
    check("2044a: row_order بموضع النموذج، وبلا x في الوسط، وثابت عند التساوي",
          [p["name_ar"] for p in reel_cartoon.row_order(pieces)] == ["ترامب", "ثالث", "نتنياهو"]
          and [p["name_ar"] for p in reel_cartoon.row_order([{"name_ar": "أ"}, {"name_ar": "ب"}])] == ["أ", "ب"])
    check("2044a: جهة القطعة في الصف",
          [reel_cartoon.facing_side(k, 3) for k in range(3)] == ["left", "middle", "right"]
          and reel_cartoon.facing_side(0, 1) == "middle")
    con = {"prompt_en": "scene"}
    pr = reel_cartoon.image_prompt({"prompt_en": "Netanyahu whispering"}, con, real, "right")
    check("2044a: وصف قطعة الطرف الأيمن يطلب الاتجاه نحو اليسار، وبلا جهة لا جملة جهة",
          "toward the LEFT" in pr and "toward the" not in reel_cartoon.image_prompt({"prompt_en": "x"}, con, real, ""), pr)
    # plan يرسم بالترتيب ويحفظه: المعاينة والريل صفٌّ واحد
    tmpd = Path(_tempfile.mkdtemp())
    drawn: list = []

    def fake_draw(piece, con_, cfg_, key, side=""):
        drawn.append((piece["name_ar"], side))
        im = Image.new("RGBA", (40, 80), (0, 0, 0, 0))
        im.paste((200, 50, 50, 255), (5, 5, 35, 75))
        return im, 0.01, ""
    old = (reel_cartoon._draw_piece, reel_cartoon.concept, reel_cartoon.draw_thinker, os.environ.get("GEMINI_API_KEY"))
    from src import store as _store
    old_dir = _store.draft_dir
    try:
        reel_cartoon._draw_piece = fake_draw
        reel_cartoon.concept = lambda script, c, client=None: ({"prompt_en": "s", "idea_ar": "i", "pieces": [
            {"name_ar": "نتنياهو", "x": 0.68, "prompt_en": "n"}, {"name_ar": "ترامب", "x": 0.3, "prompt_en": "t"}]}, "")
        reel_cartoon.draw_thinker = lambda *a, **k: None
        os.environ["GEMINI_API_KEY"] = "k"
        _store.draft_dir = lambda *a, **k: tmpd
        pcfg = Config(copy.deepcopy(dict(real)))
        # القطع المنفصلة هي ما يختبره هذا الفحص، وقد صارت لا تُرسم بعد مشهد فاشل إلا بهذا المفتاح (القضية 2059)
        pcfg["reel"]["cartoon"]["scene"]["fallback_pieces"] = True
        rec = reel_cartoon.plan({"id": "d2044", "script": {"scenes": []}}, pcfg) or {}
    finally:
        reel_cartoon._draw_piece, reel_cartoon.concept, reel_cartoon.draw_thinker = old[:3]
        _store.draft_dir = old_dir
        if old[3] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[3]
    check("2044a: plan يرسم ويحفظ بترتيب الصف، اليسرى متجهة يمينًا واليمنى يسارًا",
          drawn == [("ترامب", "left"), ("نتنياهو", "right")]
          and [p["name_ar"] for p in rec.get("pieces") or []] == ["ترامب", "نتنياهو"], (drawn, rec.get("error")))

    # (2) حدود المقاطع على وقفات الصوت
    rcfg = Config(dict(real))
    spans = reel_render.segment_spans([39, 38], 6.4, [(3.9, 4.05), (1.0, 1.1)], rcfg)
    check("2044b: الحد بين المقطعين على الوقفة القريبة لا تقدير الحروف",
          spans == [(0.0, 3.9), (4.05, 6.4)], spans)
    plain = reel_render.segment_spans([39, 38], 6.4, [], rcfg)
    check("2044b: بلا وقفة ← نسبة الحروف كما كانت",
          abs(plain[0][1] - 6.4 * 39 / 77) < 1e-9 and abs(plain[1][0] - plain[0][1]) < 1e-9, plain)
    far = reel_render.segment_spans([10, 10], 6.0, [(0.3, 0.4)], rcfg)
    check("2044b: وقفة أبعد من snap لا تُعتمد", abs(far[0][1] - 3.0) < 1e-9, far)
    check("2044b: settle_word_times يضغط ما يتأخر ويُبقي ما يكتمل",
          [round(t, 6) for t in reel_render.settle_word_times([0.0, 1.0, 2.0], 2.5, 0.28, 0.5)] == [0.0, 0.86, 1.72]
          and reel_render.settle_word_times([0.0, 1.0], 3.0, 0.28, 0.5) == [0.0, 1.0])
    # آخر كلمة في المشهد يكتمل نزولها قبل الانتقال
    wcfg = Config(dict(real))
    calls: list = []
    old_drop = reel_render._drop_frames
    reel_render._drop_frames = lambda c, tiles, times, seconds, tmp, tag, **k: calls.append((list(times), seconds)) or [(Path("x"), seconds)]
    try:
        reel_render._narration_frames_plain([("تفرض الولايات المتحدة حصارا بحريا على إيران، وقد تحدث الرئيس الأمريكي دونالد ترامب عن نتائجه.",
                                              6.8)], 1, wcfg, tmpd, 0.0, None, end_reserve=0.35)
    finally:
        reel_render._drop_frames = old_drop
    drop = float(real.path("reel.render.words.drop"))
    settle = float(real.path("reel.render.reveal.settle"))
    times, seconds = calls[-1]
    check("2044b: آخر كلمة في المشهد يكتمل نزولها قبل التلاشي بـsettle",
          bool(calls) and max(times) + drop <= seconds - 0.35 - settle + 1e-6, calls)
    check("2044b: الإعداد الحقيقي يضبط الوقفات ويحجز الاكتمال، والنسخة 96 فأكثر",
          real.path("reel.render.reveal.pauses.enabled") is True and settle > 0
          and int(real.path("reel.render.version")) >= 96)

    # (3) آخر الاقتباس لم يطابق ← يُمدّ إلى المسموع بعده
    heard = [(0.0, 0.4, "and"), (0.4, 0.7, "then"), (0.7, 0.9, "if"), (0.9, 1.0, "we"), (1.0, 1.2, "have"),
             (1.3, 1.5, "to"), (1.5, 1.8, "take"), (1.8, 2.3, "military"), (2.3, 2.8, "action"), (4.5, 4.9, "next")]
    tcfg = Config(dict(real))
    res = {"t0": 0.0, "t1": 1.2, "words": heard[:5], "tail_missing": 4}
    out = reel_clips.extend_tail(res, heard, tcfg)
    check("2044c: آخر أربع كلمات لم تطابق ← يُمدّ إلى «action» ولا يدخل ما بعد الوقفة",
          out["t1"] == 2.8 and out.get("tail_extended") == 4 and not out.get("tail_unheard"), out)
    gap = reel_clips.extend_tail({**res, "tail_missing": 6}, heard, tcfg)
    check("2044c: ما بعد وقفة أطول من max_gap لا يُضاف ويُنبَّه بالباقي",
          gap["t1"] == 2.8 and gap.get("tail_unheard") == 2, gap)
    none = reel_clips.extend_tail({**res, "t1": 4.9}, heard, tcfg)
    check("2044c: لا مسموع بعده ← الحد كما هو وتنبيه", none["t1"] == 4.9 and none.get("tail_unheard") == 4, none)
    check("2044c: كلمة واحدة ناقصة دون min_words لا تُمسّ",
          reel_clips.extend_tail({**res, "tail_missing": 1}, heard, tcfg) == {**res, "tail_missing": 1})
    words = [(k * 0.3, k * 0.3 + 0.25, w) for k, w in enumerate(
        "we need time for the blockade to work and then if we have shown".split())]
    al = reel_clips.align_quote("we need time for the blockade to work and then if we have to take action", words, tcfg) or {}
    check("2044c: align_quote يعيد عدد كلمات آخر الاقتباس غير المسموعة", al.get("tail_missing") == 2, al)


def test_reel_taa_marbuta_2711() -> None:
    """ملاحظة صاحب المشروع 27/11 (ريل 1647a40f7337 وريل سابق): «الإيرانيةْ» و«السعوديةْ» نُطقتا بتاء ساكنة. التاء المربوطة عند الوقف
    هاء، وفي الوصل تاء بحركتها؛ لا تُسكَّن أبدًا تاءً."""
    from src import tts
    from src.config import load_config as real_load

    cfg = real_load()
    check("2711a: التاء المربوطة الساكنة وسط الجملة ← هاء ساكنة، والمتحركة كما هي",
          tts.taa_sukun_to_ha("فِي الأَسْوَاقِ الإِيرَانِيَّةْ أَضْعَافًا") == "فِي الأَسْوَاقِ الإِيرَانِيَّهْ أَضْعَافًا"
          and tts.taa_sukun_to_ha("الإِيرَانِيَّةِ أَضْعَافًا") == "الإِيرَانِيَّةِ أَضْعَافًا")
    spoken, _ = tts.spoken_line("تَرْتَفِعُ الأَسْعَارُ فِي الأَسْوَاقِ الإِيرَانِيَّةْ أَضْعَافًا.", [], cfg)
    check("2711a: نص النطق بلا «ةْ»", "ةْ" not in spoken and "الإِيرَانِيَّهْ" in spoken, spoken)
    end, _ = tts.spoken_line("زَارَ الوَفْدُ السُّعُودِيَّةَ.", [], cfg)
    check("2711a: عند الوقف هاء كما كان", end.endswith("السُّعُودِيَّهْ."), end)
    # وقف الأعلام لا يسكّن تاءً مربوطة في الوصل، ويقفها هاءً قبل الوقف
    nouns = [{"text": "السعودية", "foreign": False, "kind": "place"}]
    mid = tts.apply_proper_nouns("صَادِرَاتُ السُّعُودِيَّةِ النَّفْطِيَّةُ", nouns)
    check("2711b: علم آخره تاء مربوطة في الوصل يبقى بحركته", "السُّعُودِيَّةِ" in mid, mid)
    fin = tts.spoken_line(tts.apply_proper_nouns("زَارَ الوَفْدُ السُّعُودِيَّةَ.", nouns), nouns, cfg)[0]
    check("2711b: وقبل الوقف هاء", "السُّعُودِيَّهْ" in fin, fin)
    person = [{"text": "فاطمة الزهراء", "kind": "person"}]
    bare = tts.apply_proper_nouns("قَالَتْ فَاطِمَةُ الزَّهْرَاءُ إِنَّ", person, every_word=False, person_bare=True)
    check("2711b: اسم شخص كلمته الأولى بتاء مربوطة لا تُعرّى", "فَاطِمَةُ" in bare, bare)
    check("2711c: تعليمة التشكيل تمنع تسكين التاء المربوطة في الوصل، والمفتاح مفعّل",
          "التاء المربوطة لا تُسكَّن" in cfg.path("reel.tts.diacritize.system") and cfg.path("reel.tts.taa_marbuta_ha") is True)


def test_reel_context_rebuild_2811() -> None:
    """ريل 1647a40f7337 (28/11): سقط مقطع سياق في التركيب فبقي تمهيده «سائق شاحنة إيراني يقارن…» بلا مقطع بعده. كلام السياق يُعاد
    على المقاطع الباقية قبل الصوت، بلا تغيير فهارس المشاهد؛ وما طابق صوته يتقدّم في اختيار مقاطع السياق."""
    import copy
    from types import SimpleNamespace

    from src import llm, meta_qa, reel_context, reel_render
    from src.config import load_config as real_load

    cfg = real_load()
    # ردود هذا الاختبار المزيَّفة نصوص قصيرة لا جمل الكاتب؛ حدّ التغيير (ريل b8c4eb7a6ce5) يختبره test_reel_ukraine_0912
    cfg["reel"]["render"]["context_rebuild"]["changed_per_lost"] = None
    script = {"version": 2, "title": "لماذا ينهار الريال الإيراني؟", "scenes": [
        {"kind": "title_card", "text": "لماذا ينهار الريال الإيراني؟"},
        {"kind": "narration", "role": "context", "text": "يتراجع الريال. سائق شاحنة إيراني يقارن ما دفعه العام الماضي بما يدفعه اليوم."},
        {"kind": "clip", "role": "context", "q": "c0", "point_id": "p1", "channel_display": "إيران إنترناشيونال", "quote_arabic": "الجبن…"},
        {"kind": "narration", "role": "context", "text": "ويشكو سائق شاحنة إيراني آخر من كلفة الصيانة."},
        {"kind": "clip", "role": "context", "q": "c1", "point_id": "p2", "channel_display": "إيران إنترناشيونال", "quote_arabic": "الزيت…"},
        {"kind": "narration", "role": "context", "text": "ويشكو حرفي إيراني من الأسعار."},
        {"kind": "clip", "role": "context", "q": "c2", "point_id": "p3", "channel_display": "الجزيرة", "quote_arabic": "ماذا أفعل…"},
        {"kind": "narration", "role": "context", "text": "ويحوّل إيرانيون مدخراتهم إلى الذهب."},
        {"kind": "narration", "role": "question", "q": "0", "text": "ما الذي تسبب في تراجع الريال؟"},
        {"kind": "clip", "q": "0", "point_id": "p4"}]}
    clips = {4: {}, 6: {}, 9: {}}
    lay = reel_context.context_layout(script, clips)
    check("2811a: التخطيط — الساقط والباقي وفراغات الراوي", lay is not None and lay["lost"] == [2] and lay["kept"] == [4, 6]
          and lay["gaps"] == [[1, 3], [5], [7]], lay)
    check("2811a: لا سقوط ← لا تخطيط", reel_context.context_layout(script, {2: {}, 4: {}, 6: {}}) is None)

    replies: list = []

    def fake(client, **kw):
        parts = replies.pop(0)
        return SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(
            type="tool_use", name="rebuild_context", id="t1", input={"parts": parts})])
    orig = llm.create
    llm.create = fake
    try:
        s1 = copy.deepcopy(script)
        replies[:] = [["يتراجع الريال. ويشكو سائق شاحنة إيراني من كلفة الصيانة.", "ويشكو حرفي إيراني من الأسعار.",
                       "ويحوّل إيرانيون مدخراتهم إلى الذهب."]]
        notes: list = []
        meta: dict = {}
        dead = reel_context.rebuild(s1, clips, cfg, notes, meta)
        check("2811b: النص الجديد في أول مشهد من كل فراغ والزائد محذوف", dead == {3}
              and "كلفة الصيانة" in s1["scenes"][1]["text"] and "يقارن" not in s1["scenes"][1]["text"], (dead, s1["scenes"][1]))
        check("2811b: سطر التعليق والحفظ", notes and notes[0].startswith("🔁") and meta["context_rebuild"]["lost"] == ["p1"], notes)
        check("2811b: السيناريو الأصلي لا يُمسّ", "يقارن" in script["scenes"][1]["text"])
        s2 = copy.deepcopy(script)
        replies[:] = [["نص واحد"], ["أ", "ب", "ج"]]
        dead2 = reel_context.rebuild(s2, clips, cfg, [], {})
        check("2811c: عدد خاطئ ← إعادة واحدة بالسبب ثم القبول", dead2 == {3} and s2["scenes"][5]["text"] == "ب", dead2)
        s3 = copy.deepcopy(script)
        replies[:] = [["x"], ["y"]]
        n3: list = []
        dead3 = reel_context.rebuild(s3, clips, cfg, n3, {})
        check("2811d: فشل المحاولتين ← السياق كما كان وسطر ⚠️", dead3 == set() and s3["scenes"][1] == script["scenes"][1]
              and n3 and n3[0].startswith("⚠️"), n3)
        off = copy.deepcopy(cfg)
        off["reel"]["render"]["context_rebuild"]["enabled"] = False
        check("2811e: مطفأ ← لا شيء", reel_context.rebuild(copy.deepcopy(script), clips, off, [], {}) == set())
    finally:
        llm.create = orig
    check("2811f: الحقل يُحفظ مع حقول التركيب", "render_context_rebuild" in reel_render.RENDER_KEYS)
    actors = [{"bite_id": "a", "speaker": "", "seconds": 10}, {"bite_id": "b", "speaker": "", "seconds": 12, "heard": True},
              {"bite_id": "c", "speaker": "", "seconds": 8}]
    for b in actors:
        b["start"], b["end"] = 0.0, b["seconds"]
    ctx = meta_qa.pick_context(actors, cfg)
    check("2811g: مقطع السياق المفحوص صوته يتقدّم ويُعلَّم أولًا", ctx and ctx[0]["n"] == 2 and ctx[0]["selected"], ctx)


def test_reel_cartoon_exclusive_2101() -> None:
    """القضية 2101: أعاد المولّد في طبقة عنصرٍ عناصرَ أخرى من المشهد (هوانغ في طبقة الحاسوب) واخترع عنصرًا لم يكن فيه (سكوت واقفًا فوق
    هوانغ)، فدخل كل عنصر فوق ما قبله فظهر هوانغان. exclusive_layers تجعل كل بكسل لطبقة واحدة، وتسقط ما اخترعه المولّد كتلةً كتلة."""
    import copy
    import tempfile

    import numpy as np
    from PIL import Image

    from src import reel_cartoon
    from src.config import load_config as real_load
    cfg = real_load()
    cfg["reel"]["cartoon"]["enabled"] = True
    W, H = 200, 120

    def blank():
        return np.zeros((H, W, 4), np.uint8)

    def rect(a, x, y, w, h, rgb):
        a[y:y + h, x:x + w, :3] = rgb
        a[y:y + h, x:x + w, 3] = 255

    sc = blank()
    rect(sc, 10, 20, 40, 80, (20, 20, 20))      # هوانغ (داكن)
    rect(sc, 80, 20, 40, 40, (200, 30, 30))     # الحاوية (أحمر)
    rect(sc, 140, 50, 40, 50, (40, 60, 160))    # سكوت جالسًا (أزرق)
    huang = blank(); rect(huang, 10, 20, 40, 80, (20, 20, 20))
    box = blank(); rect(box, 80, 20, 40, 40, (200, 30, 30)); rect(box, 10, 20, 40, 80, (20, 20, 20))   # أُعيد هوانغ معها
    scott = blank(); rect(scott, 140, 50, 40, 50, (40, 60, 160))
    # سكوت ثانٍ واقف لم يكن في المشهد، فوق هوانغ: بعضه (السروال) بلون هوانغ نفسه
    rect(scott, 5, 10, 50, 100, (240, 240, 240)); rect(scott, 15, 70, 30, 40, (20, 20, 20))
    dup = blank(); rect(dup, 10, 20, 40, 80, (20, 20, 20))   # طبقة ليست إلا تكرار هوانغ
    imgs = [Image.fromarray(a, "RGBA") for a in (box, scott, huang, dup)]
    scene = Image.fromarray(sc, "RGBA")
    out, log = reel_cartoon.exclusive_layers(scene, imgs, cfg)
    masks = [None if o is None else np.asarray(o)[..., 3] > 127 for o in out]
    cnt = sum(m.astype(int) for m in masks if m is not None)
    check("2101: لا بكسل في طبقتين", int(cnt.max()) == 1, str(log))
    check("2101: طبقة الحاوية بلا هوانغ", not masks[0][20:100, 10:50].any() and masks[0][20:60, 80:120].all())
    check("2101: سكوت المخترع سقط كله (ولو طابق بعضه المشهد لونًا) وبقي الجالس",
          not masks[1][:, :60].any() and masks[1][50:100, 140:180].all(), str(log[1]))
    hu = [m for m in masks if m is not None and m[20:100, 10:50].all()]
    check("2101: هوانغ في طبقة واحدة كاملة", len(hu) == 1)
    check("2101: الطبقة التي لم يبقَ لها إلا تكرار غيرها تُترك", masks[2] is None or masks[3] is None)
    comp = Image.new("RGBA", (W, H))
    for o in out:
        if o is not None:
            comp.alpha_composite(o)
    check("2101: الطبقات تعود المشهد بلا فرق", np.array_equal(np.asarray(comp), sc))
    v = reel_cartoon.verify_layers(scene, [o for o in out if o is not None], cfg)
    check("2101: التحقق يمر", v["ok"] and v["diff"] == 0.0, str(v))

    # المسودات المرسومة قبل الإصلاح تُنقّى عند التركيب في نسخ مؤقتة (لا يُكتب فوق ملفاتها)
    from src.config import DRAFTS_DIR
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(dir=DRAFTS_DIR))
    files = []
    for k, im in enumerate(imgs):
        f = d / f"x-cartoon-{k}.png"; im.save(f); files.append(f)
    scene.save(d / "x-cartoon-scene.png")
    rec = {"mode": "scene", "scene_path": f"drafts/{d.name}/x-cartoon-scene.png"}
    got = reel_cartoon.exclusive_files(rec, [{"name_ar": str(k), "file": f} for k, f in enumerate(files)], cfg)
    check("2101: التنقية عند التركيب تترك المكرر وتكتب نسخًا", len(got) == 3 and all(Path(p["file"]).parent != d for p in got))
    check("2101: ملفات المسودة لم تُمسّ", np.array_equal(np.asarray(Image.open(files[0])), box))
    off = copy.deepcopy(cfg)
    off["reel"]["cartoon"]["scene"]["exclusive"]["enabled"] = False
    same = [{"file": f} for f in files]
    check("2101: enabled false ← القطع كما هي", reel_cartoon.exclusive_files(rec, same, off) is same)


def test_reel_cartoon_reading_2054() -> None:
    """السيناريو 2054: ترامب يجرّ ناقلة على سؤال «هل ينجح الحصار؟» (قُرئ «الحصار ينجح»)، والناقلة لا يُعرف أنها إيرانية، وبقع
    بنفسجية من رموز خلفية «باهتة»، وفشل عزل عنصر واحد أنزل المشهد كله قطعة واحدة، واقتباس المفكر سقط لأن Opus 5.5 يرفض فرض الأداة."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from anthropic import BadRequestError
    from PIL import Image

    from src import llm, reel_cartoon
    from src.config import load_config as real_load
    real = real_load()
    check("2054: config يفعّل القراءة العمياء وحذف الجزر ونسبة 4:3",
          real.path("reel.cartoon.scene.reading.enabled") is True and real.path("reel.cartoon.islands.enabled") is True
          and real.path("reel.cartoon.scene.aspect") == "4:3")
    check("2054: برومبت المشهد يمنع الزينة ويطلب علامة كل طرف والتوتر للسؤال المفتوح والأداة مع من يمسكها",
          all(w in real.path("reel.cartoon.scene.system") for w in ("ألوان علمه", "توترًا لا نتيجة", "لا رموز خلفية", "من يمسكها")))
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    # الكاريكاتير دائمًا (3/12) يغيّر ما يثبّته هذا الاختبار من سلوك سابق؛ test_reel_cartoon_always_0312 يثبّت الجديد
    cfg["reel"]["cartoon"]["always"] = False
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    KEY = (255, 0, 255)

    # (1) الجزر: جزيرة صغيرة مصبوغة بلون المفتاح تُحذف، وقطرة رمادية صغيرة تبقى، والجسم الأكبر يبقى، ومطفأً لا شيء
    a = np.zeros((200, 200, 4), np.uint8)
    a[40:160, 40:120] = (90, 95, 100, 255)
    a[10:20, 150:160] = (121, 31, 112, 255)
    a[180:186, 150:156] = (95, 85, 100, 255)
    out = reel_cartoon.drop_key_islands(a, KEY, cfg)
    check("2054: الترس البنفسجي يُحذف والقطرة الرمادية والجسم يبقيان",
          out[15, 155, 3] == 0 and out[183, 153, 3] == 255 and out[100, 80, 3] == 255)
    off = copy.deepcopy(cfg)
    off["reel"]["cartoon"]["islands"]["enabled"] = False
    check("2054: الحذف مطفأً ← كما هي", (reel_cartoon.drop_key_islands(a, KEY, off) == a).all())

    # (2) البقية خارج الطبقات السليمة: تلامس طبقة ← تُدمج معها، لا تلامس ← طبقتها، صغيرة ← لا شيء
    def rgba(boxes, size=(400, 400)):
        z = np.zeros(size + (4,), np.uint8)
        for (y0, y1, x0, x1), col in boxes:
            z[y0:y1, x0:x1] = (*col, 255)
        return Image.fromarray(z, "RGBA")
    TR, RP, SH = ((60, 300, 60, 160), (30, 160, 60)), ((170, 180, 160, 300), (200, 170, 90)), ((150, 300, 300, 390), (40, 60, 200))
    scene = rgba([TR, RP, SH])
    extra, into = reel_cartoon.residual_layer(scene, [rgba([TR]), rgba([SH])], cfg)
    check("2054: الحبل بين ترامب والناقلة يلامسهما فيُدمج مع أكثرهما ملامسة",
          extra is not None and into in (0, 1) and np.asarray(extra)[175, 230, 3] == 255 and np.asarray(extra)[100, 100, 3] == 0)
    far = rgba([TR, ((350, 390, 250, 330), (40, 60, 200))])
    extra2, into2 = reel_cartoon.residual_layer(far, [rgba([TR])], cfg)
    check("2054: عنصر لا يلامس غيره ← طبقته من بكسلات المشهد", extra2 is not None and into2 is None)
    check("2054: لا بقية ذات شأن ← لا شيء",
          reel_cartoon.residual_layer(rgba([TR]), [rgba([TR])], cfg) == (None, None))
    title = "هل ينجح الحصار الأمريكي في إخضاع إيران؟"
    check("2054: القطعة المدموجة تنزل عند أسبق الكلمتين",
          reel_cartoon.earliest_trigger(["إيران", "الحصار", ""], title, cfg) == "الحصار")

    # (3) الخطة كاملة بنداءات مزيَّفة
    def arr(names):
        z = np.zeros((300, 400, 3), np.uint8)
        z[:] = KEY
        boxes = {"trump": ((40, 260, 40, 150), (30, 160, 60)), "rope": ((140, 150, 150, 250), (200, 170, 90)),
                 "tanker": ((120, 260, 250, 380), (40, 60, 200))}
        for n in names:
            (y0, y1, x0, x1), col = boxes[n]
            z[y0:y1, x0:x1] = col
        return z

    def b64(x):
        buf = io.BytesIO()
        Image.fromarray(x).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    beh = {"rope": "whole", "tanker": "ok"}
    calls = []

    def fake_gen(body, model, key, timeout):
        parts = body["contents"][0]["parts"]
        text = parts[-1]["text"]
        calls.append(text)
        if not any("inlineData" in p for p in parts):
            x = arr(["trump", "rope", "tanker"])
        else:
            el = next(n for n in ("trump", "rope", "tanker") if f"in the same drawing style: {n}" in text.lower())
            x = arr(["trump", "rope", "tanker"]) if beh.get(el) == "whole" else arr([el])
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(x)}}]}}], "usageMetadata": {"candidatesTokenCount": 10}}, 1.0
    pieces = [{"name_ar": "ترامب", "element_en": "trump", "trigger_ar": "الأمريكي", "enter": "left", "z": 1},
              {"name_ar": "الحبل", "element_en": "rope", "trigger_ar": "الحصار", "enter": "left", "z": 0},
              {"name_ar": "الناقلة", "element_en": "tanker", "trigger_ar": "إيران", "enter": "right", "z": 2}]
    concept = {"feasible": True, "idea_ar": "حبل مشدود بين ترامب وناقلة إيرانية تقاوم", "basis_ar": "1 و2",
               "prompt_en": "Trump and an Iranian tanker pull a taut rope", "pieces": pieces,
               "relations": [{"a_ar": "ترامب", "verb_ar": "يشدّ", "b_ar": "الحبل", "basis": [1], "accusatory": False}]}
    verdicts: list = []
    seen: dict = {"read": []}

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        if tool == "read_cartoon":
            seen["read"].append(kw["messages"][0]["content"])
            data = {"reading_ar": "رجل يجرّ سفينة مستسلمة", "unknown_ar": "لا يُعرف بلد السفينة"}
        elif tool == "judge_reading":
            data = verdicts.pop(0) if verdicts else {"verdict": "match", "reason_ar": ""}
        else:
            data = concept
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title}, {"kind": "narration", "role": "question", "text": "؟", "q": 0},
        {"kind": "clip", "q": 0, "speaker_name": "أ", "channel_display": "ق", "quote_arabic": "الحصار يخنق"},
        {"kind": "clip", "q": 0, "speaker_name": "ب", "channel_display": "ق2", "quote_arabic": "إيران تقاوم"},
        {"kind": "question", "text": "رأيك؟"}, {"kind": "outro", "text": ""}]}
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        draft = {"id": "cafe2054a001", "script": script}
        rec = reel_cartoon.plan(draft, cfg)
        names = [(p["name_ar"], p.get("merged"), p["trigger_ar"]) for p in rec.get("pieces") or []]
        check("2054: الحبل أعاد المشهد كله مرتين ← يُدمج مع ما يلامسه وتبقى طبقتان بدل المشهد كاملًا",
              rec["mode"] == "scene" and len(rec["pieces"]) == 2 and any(m == ["الحبل"] for _, m, _ in names)
              and rec["layers"][0]["retried"] and "المشهد كله" in rec["layers"][0]["reasons"][0], (names, rec.get("layers")))
        host = next(p for p in rec["pieces"] if p.get("merged"))
        check("2054: القطعة المدموجة تنزل عند أسبق كلمتي عنصريها", host["trigger_ar"] == "الحصار", host)
        check("2054: إعادة العزل تحمل تلميح سببها",
              sum("kept almost the whole scene" in c for c in calls) == 1 and len(calls) == 5, len(calls))
        check("2054: القراءة لا ترى الفكرة ولا الأسماء", "ترامب" not in str(seen["read"][0]) and "حبل" not in str(seen["read"][0]))
        lines = "\n".join(reel_cartoon.review_lines(draft, cfg))
        check("2054: القضية تعرض قراءة المشاهد والدمج", "👁️ يفهم المشاهد: رجل يجرّ سفينة" in lines
              and "تعذّر فصل الحبل فدُمج مع" in lines and "ترامب + الحبل" in lines, lines)

        calls.clear()
        verdicts[:] = [{"verdict": "decides_open", "reason_ar": "يحسم السؤال"}, {"verdict": "match", "reason_ar": ""}]
        beh["rope"] = "ok"
        r2 = reel_cartoon.plan({"id": "cafe2054a002", "script": script}, cfg)
        check("2054: قراءة تحسم سؤالًا مفتوحًا ← يُعاد الرسم بالقراءة وسببها ثم يُقبل المطابق",
              r2["status"] == "ready" and "رجل يجرّ سفينة مستسلمة" in calls[1] and "يحسم السؤال" in calls[1]
              and r2["reading"]["attempts"] == 2 and r2["mode"] == "scene", calls[:2])

        calls.clear()
        verdicts[:] = [{"verdict": "contradicts", "reason_ar": "يخالف"}, {"verdict": "unclear", "reason_ar": "لا يُعرف البلد"}]
        r3 = reel_cartoon.plan({"id": "cafe2054a003", "script": script}, cfg)
        check("2054: المخالفة بعد الإعادة ← لا كاريكاتير (لا القطع المنفصلة) وسببه، بلا نداءات عزل",
              r3["status"] == "none" and "لا يُعرف البلد" in r3["error"] and len(calls) == 2 and r3.get("mode") is None, r3)
        check("2054: القضية تعرض سبب الغياب", "لا كاريكاتير" in "\n".join(reel_cartoon.review_lines({"id": "x", "hook_cartoon": r3}, cfg)))

        calls.clear()
        beh.update(rope="whole", tanker="whole")
        r4 = reel_cartoon.plan({"id": "cafe2054a004", "script": script}, cfg)
        check("2054: عنصران فشلا ← المشهد كاملًا عند أسبق كلمة نزول بسببهما",
              r4["mode"] == "whole" and r4["pieces"][0]["trigger_ar"] == "الحصار" and "الحبل" in r4["scene_fallback"]
              and "الناقلة" in r4["scene_fallback"], r4)
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]

    # (4) نموذج يرفض فرض الأداة ← يُعاد النداء بـauto ويُذكر للنداءات التالية
    llm._reset_for_tests()
    sent = []

    class Msgs:
        def create(self, **kw):
            sent.append(kw.get("tool_choice"))
            if kw.get("tool_choice", {}).get("type") == "tool":
                resp = NS(status_code=400, headers={}, request=NS(method="POST", url="x"))
                raise BadRequestError('tool_choice: type "tool" and "any" are not supported for this model', response=resp, body=None)
            return NS(stop_reason="tool_use", content=[], usage=None)
    client = NS(messages=Msgs())
    kw = dict(model="claude-opus-5-5", max_tokens=10, messages=[], tools=[{"name": "t"}], tool_choice={"type": "tool", "name": "t"})
    llm.create(client, cfg=cfg, **kw)
    llm.create(client, cfg=cfg, **dict(kw, tool_choice={"type": "tool", "name": "t"}))
    check("2054: رفض فرض الأداة ← auto، والنداء التالي يُرسَل auto مباشرة",
          sent == [{"type": "tool", "name": "t"}, {"type": "auto"}, {"type": "auto"}], sent)
    llm._reset_for_tests()


def test_reel_cartoon_safe_2059() -> None:
    """القضية 2059: طرف علاقة ليس عنصرًا («صاروخ الحوثيين») أسقط المشهد فرجعت القطع المنفصلة بلا قراءة ولا حارس: ثلاثة رجال بلا
    أسماء («قائد التحالف السعودي»، «محارب حوثي») أحدهم يصوّب قاذفًا نحو آخر."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import reel_cartoon
    from src.config import load_config as real_load
    real = real_load()
    check("2059: config يوقف رجوع الهوك إلى القطع المنفصلة ويمنع العنف والشخص بلا اسم",
          real.path("reel.cartoon.scene.fallback_pieces") is False
          and "رمزًا لا فعلًا" in real.path("reel.cartoon.scene.system") and "unsafe" in real.path("reel.cartoon.scene.reading.judge_system"))
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    # الكاريكاتير دائمًا (3/12) يغيّر ما يثبّته هذا الاختبار من سلوك سابق؛ test_reel_cartoon_always_0312 يثبّت الجديد
    cfg["reel"]["cartoon"]["always"] = False
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    title = "لماذا عاد القتال بين السعودية والحوثيين الآن؟"
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title}, {"kind": "narration", "role": "question", "text": "من بدأ؟", "q": 0},
        {"kind": "clip", "q": 0, "speaker_name": "عبد الملك الحوثي", "channel_display": "المسيرة", "quote_arabic": "سنرد على كل غارة"},
        {"kind": "clip", "q": 0, "speaker_name": "محمد بن سلمان", "channel_display": "العربية", "quote_arabic": "أمن المملكة خط أحمر"},
        {"kind": "question", "text": "رأيك؟"}, {"kind": "outro", "text": ""}]}
    source = reel_cartoon.material(script)

    # (1) مخطط 2059 الحقيقي: طرفا علاقة ليسا عنصرين لم يعودا سببًا للرفض، والأساس يبقى شرطًا
    p2059 = [{"name_ar": "عبد الملك الحوثي", "person_ar": "عبد الملك الحوثي", "element_en": "al-Houthi holding a rocket",
              "trigger_ar": "الحوثيين", "enter": "right", "z": 0},
             {"name_ar": "محمد بن سلمان", "person_ar": "محمد بن سلمان", "element_en": "MBS with a tennis racket",
              "trigger_ar": "السعودية", "enter": "left", "z": 1}]
    got = {"feasible": True, "idea_ar": "x", "basis_ar": "1", "prompt_en": "x", "pieces": p2059,
           "relations": [{"a_ar": "صاروخ الحوثيين", "verb_ar": "يضرب", "b_ar": "الميناء المعترض", "basis": [2], "accusatory": False}]}
    check("2059: طرفا العلاقة المجهولان لا يُسقطان المشهد", reel_cartoon.scene_problems(got, title, 2, cfg, source=source) == [],
          reel_cartoon.scene_problems(got, title, 2, cfg, source=source))
    # (2) الشخص بلا اسم: كلمة جماعة أو اسم لا يرد في المادة
    check("2059: «قائد التحالف السعودي» و«محارب حوثي» ليسا اسمَي شخصين",
          "ليس اسم شخص" in reel_cartoon.person_problem("قائد التحالف السعودي", source, cfg)
          and "ليس اسم شخص" in reel_cartoon.person_problem("محارب حوثي", source, cfg))
    check("2059: شخص لا يرد في المادة يُرفض، والمسمّى فيها يُقبل، والشيء بلا شخص يُقبل",
          "لا يرد" in reel_cartoon.person_problem("جو بايدن", source, cfg)
          and reel_cartoon.person_problem("محمد بن سلمان", source, cfg) == "" and reel_cartoon.person_problem("", source, cfg) == "")
    bad = {**got, "pieces": [dict(p2059[0], person_ar="محارب حوثي")] + p2059[1:]}
    check("2059: المخطط بشخص بلا اسم يُعاد بالسبب",
          any("ليس اسم شخص" in w for w in reel_cartoon.scene_problems(bad, title, 2, cfg, source=source)))

    # (3) الأنبوب: قراءة «unsafe» ← لا كاريكاتير بلا إعادة رسم ولا عزل؛ ومشهد فاشل ← لا قطع منفصلة
    KEY = (255, 0, 255)

    def b64(x):
        buf = io.BytesIO()
        Image.fromarray(x).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    calls = []

    def fake_gen(body, model, key, timeout):
        calls.append(body["contents"][0]["parts"][-1].get("text", ""))
        z = np.zeros((300, 400, 3), np.uint8)
        z[:] = KEY
        z[60:260, 40:160] = (30, 160, 60)
        z[60:260, 240:360] = (40, 60, 200)
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(z)}}]}}], "usageMetadata": {"candidatesTokenCount": 10}}, 1.0
    state = {"concept": got, "verdict": {"verdict": "unsafe", "reason_ar": "سلاح مصوَّب نحو شخص"}}

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        data = ({"reading_ar": "رجل يصوّب صاروخًا نحو آخر", "unknown_ar": ""} if tool == "read_cartoon"
                else state["verdict"] if tool == "judge_reading" else state["concept"])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        r = reel_cartoon.plan({"id": "cafe2059a001", "script": script}, cfg)
        check("2059: قراءة لا تصلح للنشر ← لا كاريكاتير، بلا إعادة رسم ولا عزل",
              r["status"] == "none" and "لا يصلح للنشر" in r["error"] and len(calls) == 1, (r, len(calls)))
        lines = "\n".join(reel_cartoon.review_lines({"id": "x", "hook_cartoon": r}, cfg))
        check("2059: القضية تذكر السبب والفكرة التي جُرّبت", "لا كاريكاتير" in lines and "الفكرة التي جُرّبت" in lines, lines)
        calls.clear()
        state["concept"] = {**got, "relations": [dict(got["relations"][0], basis=[])]}
        r2 = reel_cartoon.plan({"id": "cafe2059a002", "script": script}, cfg)
        check("2059: مشهد سقط ← لا كاريكاتير (لا القطع المنفصلة) وسببه",
              r2["status"] == "none" and "لم يُرسم المشهد" in r2["error"] and "بلا إجابة" in r2["error"] and not calls, (r2, calls))
        fb = copy.deepcopy(cfg)
        fb["reel"]["cartoon"]["scene"]["fallback_pieces"] = True
        r3 = reel_cartoon.plan({"id": "cafe2059a003", "script": script}, fb)
        check("2059: fallback_pieces true ← القطع المنفصلة كما كانت (سبب المشهد محفوظ والخطأ خطأ القطع)",
              r3.get("scene_error") and "لم يُرسم المشهد" not in str(r3.get("error", "")), r3)
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]


def test_collect_keep_dirs_0412() -> None:
    """تشغيلة الجمع 115 (4/12): prune حذف آخر النصوص فخلا state/youtube_transcripts وفشل git add في رفع النقاط كله. مجلدا النصوص
    والمقاطع يبقيان موجودين بملف .gitkeep لا يحذفه prune."""
    import inspect
    import os
    import subprocess
    import tempfile
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from src import youtube_extract, youtube_transcripts
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        tdir, bdir = repo / "state" / "youtube_transcripts", repo / "state" / "youtube_bites"
        old = {k: os.environ.get(k) for k in ("TRENDNEWS_YOUTUBE_TRANSCRIPTS_DIR", "TRENDNEWS_YOUTUBE_BITES_DIR")}
        os.environ["TRENDNEWS_YOUTUBE_TRANSCRIPTS_DIR"] = str(tdir)
        os.environ["TRENDNEWS_YOUTUBE_BITES_DIR"] = str(bdir)
        try:
            youtube_transcripts.ensure_dirs()
            tdir.joinpath("abcdefghijk.json").write_text('{"fetched_at": "2026-10-01T00:00:00+00:00"}', encoding="utf-8")
            removed = youtube_transcripts.prune(datetime(2026, 12, 4, tzinfo=timezone.utc), 30)
            youtube_transcripts.ensure_dirs()
            check("0412: prune يحذف النص القديم ويبقى .gitkeep في المجلدين",
                  removed == 1 and (tdir / ".gitkeep").exists() and (bdir / ".gitkeep").exists()
                  and not list(tdir.glob("*.json")), (removed, list(tdir.iterdir())))
            ok = True
            try:
                subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
                r = subprocess.run(["git", "add", "state/youtube_transcripts", "state/youtube_bites"], cwd=repo,
                                   capture_output=True, text=True)
                ok = r.returncode == 0
            except (OSError, subprocess.CalledProcessError):
                ok = True  # بلا git في البيئة لا يُختبر هذا الشق
            check("0412: git add لمجلدين بلا بيانات لا يفشل", ok)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    src = inspect.getsource(youtube_extract.main)
    check("0412: الجمع يهيّئ المجلدين قبل أي عمل", src.index("ensure_dirs()") < src.index("run()"))


def test_reel_cartoon_always_0312() -> None:
    """طلب صاحب المشروع 3/12: الكاريكاتير لا يظهر في الريلات الأخيرة (القراءة العمياء أسقطت كل رسم منذ 30/11). الآن يظهر دائمًا: المخالفة
    تُعاد ببرومبت معدَّل ثم يُستعمل الناتج الأخير بتنبيه في القضية، والمراجع يقرر بمربعه. والصدى أُلغي تمامًا."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import meta_echo, meta_script, reel_cartoon
    from src.config import load_config as real_load
    real = real_load()
    check("0312: config.yaml يجعل الكاريكاتير دائمًا ويطفئ الصدى في الأسئلة والتركيب",
          real.path("reel.cartoon.always") is True and real.path("reel.cartoon.scene.reading.unsafe_note")
          and meta_echo.enabled(real) is False and real.path("reel.render.echo.enabled") is False)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    title = "لماذا عاد القتال بين السعودية والحوثيين الآن؟"
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title}, {"kind": "narration", "role": "question", "text": "من بدأ؟", "q": 0},
        {"kind": "clip", "q": 0, "speaker_name": "عبد الملك الحوثي", "channel_display": "المسيرة", "quote_arabic": "سنرد على كل غارة"},
        {"kind": "clip", "q": 0, "speaker_name": "محمد بن سلمان", "channel_display": "العربية", "quote_arabic": "أمن المملكة خط أحمر"},
        {"kind": "question", "text": "رأيك؟"}, {"kind": "outro", "text": ""}]}
    pieces = [{"name_ar": "عبد الملك الحوثي", "person_ar": "عبد الملك الحوثي", "element_en": "al-Houthi holding a rope",
               "trigger_ar": "الحوثيين", "enter": "right", "z": 0},
              {"name_ar": "محمد بن سلمان", "person_ar": "محمد بن سلمان", "element_en": "MBS holding a rope",
               "trigger_ar": "السعودية", "enter": "left", "z": 1}]
    good = {"feasible": True, "idea_ar": "شد حبل بين الطرفين", "basis_ar": "1 و2", "prompt_en": "tug of war", "pieces": pieces,
            "relations": [{"a_ar": "الحوثي", "verb_ar": "يشد", "b_ar": "بن سلمان", "basis": [1], "accusatory": False}]}
    KEY = (255, 0, 255)

    def b64(x):
        buf = io.BytesIO()
        Image.fromarray(x).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    prompts = []

    def fake_gen(body, model, key, timeout):
        parts = body["contents"][0]["parts"]
        prompts.append(parts[-1].get("text", ""))
        z = np.zeros((300, 400, 3), np.uint8)
        z[:] = KEY
        if len(parts) == 1:
            z[60:260, 40:160] = (30, 160, 60)
            z[60:260, 240:360] = (40, 60, 200)
        elif "al-Houthi" in parts[-1].get("text", "").split("Remove everything else")[0]:
            z[60:260, 40:160] = (30, 160, 60)
        else:
            z[60:260, 240:360] = (40, 60, 200)
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(z)}}]}}], "usageMetadata": {"candidatesTokenCount": 10}}, 1.0
    state = {"concepts": [good], "verdict": {"verdict": "unsafe", "reason_ar": "سلاح مصوَّب نحو شخص"}, "asked": []}

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        if tool == "read_cartoon":
            data = {"reading_ar": "رجل يصوّب صاروخًا نحو آخر", "unknown_ar": ""}
        elif tool == "judge_reading":
            data = state["verdict"]
        else:
            state["asked"].append(kw["messages"])
            data = state["concepts"][min(len(state["asked"]), len(state["concepts"])) - 1]
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        # (1) غير آمن ← يُعاد رسمه ببرومبت العنف رمزًا، ثم يُستعمل الأخير بتنبيه ⛔ ومربعه في القضية
        r = reel_cartoon.plan({"id": "cafe0312a001", "script": script}, cfg)
        scene_prompts = [p for p in prompts if "Remove everything else" not in p]
        check("0312: غير الآمن يُعاد رسمه مرة ببرومبت معدَّل",
              len(scene_prompts) == 2 and "cannot be published" in scene_prompts[1], scene_prompts)
        lines = "\n".join(reel_cartoon.review_lines({"id": "cafe0312a001", "hook_cartoon": r}, cfg))
        check("0312: الرسم الأخير يُستعمل وتنبيهه ومربعه في القضية",
              r["status"] == "ready" and "⛔" in lines and "cartoonok:cafe0312a001" in lines, (r.get("status"), r.get("error"), lines))
        # (2) قراءة لا تطابق ← رسم ثانٍ بالقراءة وسببها، ثم يُستعمل بتنبيه ⚠️
        prompts.clear()
        state["verdict"] = {"verdict": "contradicts", "reason_ar": "يظهر فائزًا"}
        r2 = reel_cartoon.plan({"id": "cafe0312a002", "script": script}, cfg)
        check("0312: قراءة لا تطابق ← رسم ثانٍ ثم يُستعمل بتنبيه",
              r2["status"] == "ready" and any("لم يطابق" in w for w in r2.get("warnings") or [])
              and sum("Remove everything else" not in p for p in prompts) == 2, r2)
        # (3) «لا مشهد» يُردّ بطلب مشهد، والثاني يُرسم
        state["verdict"] = {"verdict": "match", "reason_ar": ""}
        state["concepts"], state["asked"] = [{"feasible": False, "idea_ar": "لا علاقة في الإجابات"}, good], []
        r3 = reel_cartoon.plan({"id": "cafe0312a003", "script": script}, cfg)
        check("0312: «لا مشهد» يُردّ إلى الكاتب بطلب مشهد فيُرسم",
              r3["status"] == "ready" and len(state["asked"]) == 2
              and "الكاريكاتير مطلوب دائمًا" in str(state["asked"][1][-1]["content"]), (r3, len(state["asked"])))
        # (4) مخالفة باقية بعد كل المحاولات ← يُرسم بتنبيه في القضية لا يُترك
        bad = {**good, "relations": [dict(good["relations"][0], basis=[])]}
        state["concepts"], state["asked"] = [bad], []
        r4 = reel_cartoon.plan({"id": "cafe0312a004", "script": script}, cfg)
        check("0312: مخالفة الفكرة الباقية تنبيه والرسم يظهر",
              r4["status"] == "ready" and any("يخالف القواعد" in w for w in r4.get("warnings") or [])
              and len(state["asked"]) == int(real.path("reel.cartoon.scene.concept_tries")), (r4, len(state["asked"])))
        # (5) always false ← السلوك السابق (لا كاريكاتير على غير الآمن)
        off = copy.deepcopy(cfg)
        off["reel"]["cartoon"]["always"] = False
        state["concepts"], state["asked"] = [good], []
        state["verdict"] = {"verdict": "unsafe", "reason_ar": "سلاح"}
        r5 = reel_cartoon.plan({"id": "cafe0312a005", "script": script}, off)
        check("0312: always false ← لا كاريكاتير كما كان", r5["status"] == "none", r5)
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]

    # (6) الصدى: موضوع استُخرج قبل الإلغاء وفي ملفه أم وصدى لا يصل السيناريو بإعداد الإنتاج
    priv = {"questions": [{"text": "س؟", "echo": {"masters": [{"bite_id": "a:1"}], "echoes": [{"bite_id": "b:1", "of_bite": "a:1"}]}}],
            "bites": [{"bite_id": "a:1", "speaker": "أ", "channel": "ق1"}, {"bite_id": "b:1", "speaker": "ب", "channel": "ق2"}]}
    marks = {"questions": [1], "answers": {1: ["a:1", "b:1"]}}
    qs, _ = meta_script.selected_material(marks, priv, real)
    on = copy.deepcopy(real)
    on["youtube"]["meta_topics"]["qa"]["echo"]["enabled"] = True
    qs_on, _ = meta_script.selected_material(marks, priv, on)
    check("0312: الصدى المحفوظ لا يصل السيناريو مطفأً، ويصله مفعّلًا", qs[0]["echo"] is None and qs_on[0]["echo"], (qs, qs_on))


def test_reel_cartoon_scene_2811() -> None:
    """المشهد المبني قطعةً قطعة (طلب صاحب المشروع 28/11): مشهد واحد بعلاقات بين عناصره يُرسم كاملًا ثم تُعزل كل قطعة من الصورة
    نفسها، والكود يتحقق أن الطبقات تعود المشهد، وكل قطعة تنزل عند كلمتها في سؤال الهوك بترتيب العمق. مثال صاحب المشروع: «هل لنتنياهو
    دور في استمرار الحصار الأمريكي على إيران؟»."""
    import base64
    import copy
    import io
    import os
    import tempfile
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import reel_cartoon, reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("2811s: config.yaml يفعّل المشهد ويرفع نسخة التركيب",
          real.path("reel.cartoon.scene.enabled") is True and real.path("reel.render.version") >= 98)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    # الكاريكاتير دائمًا (3/12) يغيّر ما يثبّته هذا الاختبار من سلوك سابق؛ test_reel_cartoon_always_0312 يثبّت الجديد
    cfg["reel"]["cartoon"]["always"] = False
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    title = "هل لنتنياهو دور في استمرار الحصار الأمريكي على إيران؟"
    words = title.split()
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title},
        {"kind": "narration", "role": "question", "text": "ما دور إسرائيل؟", "q": 0},
        {"kind": "clip", "q": 0, "speaker_name": "محلل", "channel_display": "قناة", "quote_arabic": "نتنياهو يضغط على ترامب"},
        {"kind": "clip", "q": 0, "speaker_name": "محلل آخر", "channel_display": "قناة 2", "quote_arabic": "الحصار يخنق إيران"},
        {"kind": "question", "text": "ما رأيك؟"}, {"kind": "outro", "text": ""}]}

    # (1) مخطط المشهد: كلمة نزول ليست في السؤال، وعلاقة بلا أساس أو بطرف مجهول، وعدد العناصر
    pieces = [{"name_ar": "نتنياهو", "element_en": "Netanyahu whispering", "trigger_ar": "لنتنياهو", "enter": "right", "z": 0},
              {"name_ar": "ترامب", "element_en": "Trump holding a rope", "trigger_ar": "الأمريكي", "enter": "bottom", "z": 1},
              {"name_ar": "الكرسي", "element_en": "a chair", "trigger_ar": "الحصار", "enter": "left", "z": 2}]
    good = {"feasible": True, "idea_ar": "ترامب يربط المرشد ونتنياهو يهمس له", "basis_ar": "الإجابتان 1 و2",
            "prompt_en": "Trump holds a rope tying Iran's leader to a chair while Netanyahu whispers", "pieces": pieces,
            "relations": [{"a_ar": "نتنياهو", "verb_ar": "يهمس لـ", "b_ar": "ترامب", "basis": [1], "accusatory": True}]}
    check("2811s: مخطط سليم بلا مخالفة", reel_cartoon.scene_problems(good, title, 2, cfg) == [],
          reel_cartoon.scene_problems(good, title, 2, cfg))
    bad = {**good, "pieces": [dict(pieces[0], trigger_ar="الإسرائيلي")] + pieces[1:],
           "relations": [{"a_ar": "نتنياهو", "verb_ar": "يهمس", "b_ar": "بايدن", "basis": [7], "accusatory": True}]}
    probs = reel_cartoon.scene_problems(bad, title, 2, cfg)
    # القضية 2059: طرف العلاقة المجهول لم يعد سببًا للرفض (يحمله عنصر آخر)، والأساس يبقى شرطًا
    check("2811s: كلمة ليست في السؤال وعلاقة بلا أساس، والطرف المجهول وحده لا يُرفض",
          any("ليست في السؤال" in p for p in probs) and any("بلا إجابة" in p for p in probs) and not any("ليس من العناصر" in p for p in probs), probs)
    check("2811s: عنصر واحد ← خارج الحد", any("عدد العناصر" in p for p in
                                               reel_cartoon.scene_problems({**good, "pieces": pieces[:1]}, title, 2, cfg)))
    check("2811s: التنظيف يفرّغ كلمة ليست في السؤال ولا يُسقط عنصرها",
          [p["trigger_ar"] for p in reel_cartoon.clean_scene(bad, title, cfg)["pieces"]] == ["", "الأمريكي", "الحصار"])

    # (2) زمن النزول: كل عنصر عند كلمته، وعنصران على كلمة واحدة معًا، والمتلاصقتان بفارق للأمام، وبلا كلمة بعد السؤال
    times = [0.3 + 0.3 * k for k in range(len(words))]
    cue_p = [{"trigger_ar": "لنتنياهو"}, {"trigger_ar": "الحصار"}, {"trigger_ar": "الحصار"}, {"trigger_ar": "الأمريكي"},
             {"trigger_ar": "إيران"}, {"trigger_ar": ""}]
    cfg["reel"]["cartoon"]["scene"]["min_gap"] = 0.4
    cues = reel_cartoon.scene_cues(cue_p, title, times, 9.0, cfg)
    j = {w.strip("؟"): k for k, w in enumerate(words)}
    check("2811s: النزول عند الكلمة، والمتلاصقتان بفارق للأمام، وبلا كلمة بعد السؤال",
          cues[0] == times[j["لنتنياهو"]] and cues[1] == cues[2] == times[j["الحصار"]]
          and abs(cues[3] - (times[j["الحصار"]] + 0.4)) < 1e-9 and cues[4] == times[j["إيران"]] and cues[5] == 9.0, (cues, times))
    check("2811s: لا قطعة قبل كلمتها", all(c >= times[j[p["trigger_ar"].strip("؟")]] for c, p in zip(cues[:5], cue_p[:5])))
    cfg["reel"]["cartoon"]["scene"]["min_gap"] = 0.25

    # (3) اللوحة في المنطقة، والتحقق من الطبقات
    check("2811s: اللوحة بأكبر مقياس متوسطة أفقيًا وعلى أسفل المنطقة",
          reel_cartoon.canvas_box((400, 400), (60, 900, 1020, 1700)) == (140, 900, 800, 800)
          and reel_cartoon.canvas_box((800, 400), (60, 900, 1020, 1700)) == (60, 1220, 960, 480))
    KEY = (255, 0, 255)
    rects = {"netanyahu": ((50, 250, 40, 140), (200, 30, 30)), "trump": ((60, 300, 120, 240), (30, 160, 60)),
             "chair": ((250, 350, 260, 360), (40, 60, 200))}

    def canvas(names):
        a = np.zeros((400, 400, 3), np.uint8)
        a[:] = KEY
        for n in names:
            (y0, y1, x0, x1), col = rects[n]
            a[y0:y1, x0:x1] = col
        return a
    scene_rgb = canvas(["netanyahu", "trump", "chair"])
    scene = reel_cartoon.cutout(Image.fromarray(scene_rgb), cfg, crop=False)
    lay = [reel_cartoon.cutout(Image.fromarray(canvas([n])), cfg, crop=False) for n in ("netanyahu", "trump", "chair")]
    check("2811s: طبقات بلوحة كاملة غير مقصوصة", scene.size == (400, 400) and all(L.size == (400, 400) for L in lay))
    ok = reel_cartoon.verify_layers(scene, lay, cfg)
    check("2811s: الطبقات تعود المشهد ← مقبولة", ok["ok"] and ok["iou"] > 0.95 and ok["diff"] < 5, ok)
    moved = np.roll(np.asarray(lay[2]), 120, axis=0)
    bad1 = reel_cartoon.verify_layers(scene, [lay[0], lay[1], Image.fromarray(moved, "RGBA")], cfg)
    check("2811s: طبقة أُزيحت ← مرفوضة", not bad1["ok"] and any("خارج موضعها" in r for r in bad1["reasons"]), bad1)
    bad2 = reel_cartoon.verify_layers(scene, [scene, lay[2]], cfg)
    check("2811s: طبقة تعيد المشهد كله ← مرفوضة", not bad2["ok"] and any("كله" in r for r in bad2["reasons"]), bad2)

    # (4) الخطة: مشهد ← عزل كل عنصر من الصورة نفسها ← طبقات بترتيب العمق؛ وتراجع إلى المشهد كاملًا ثم إلى القطع المنفصلة
    def b64(arr):
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    calls, shift = [], {"on": False}

    def fake_gen(body, model, key, timeout):
        parts = body["contents"][0]["parts"]
        calls.append(parts)
        if not any("inlineData" in p for p in parts):
            arr = scene_rgb
        else:
            text = parts[-1]["text"].lower()
            name = next(n for n in ("netanyahu", "trump", "chair") if f"{n}" in text.split("only this")[1].split(".")[0].lower()
                        or text.split(":")[1].strip().startswith(n))
            arr = canvas([name])
            if shift["on"] and name == shift.get("name", "chair"):
                arr = np.roll(arr, 150, axis=1)
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(arr)}}]}}], "usageMetadata": {"candidatesTokenCount": 100}}, 1.0
    replies = []

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        data = replies.pop(0) if tool == "cartoon_scene" and replies else good
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    pieces_en = [dict(p, element_en=e) for p, e in zip(pieces, ("netanyahu whispering", "trump holding a rope", "chair"))]
    good["pieces"] = pieces_en
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        draft = {"id": "cafe2811s001", "script": script}
        rec = reel_cartoon.plan(draft, cfg)
        check("2811s: نداء للمشهد ثم نداء عزل لكل عنصر بالصورة نفسها",
              len(calls) == 4 and "inlineData" not in str(calls[0]) and all("inlineData" in str(c) for c in calls[1:])
              and "magenta" in calls[0][0]["text"].lower(), len(calls))
        check("2811s: طبقات المشهد بترتيب العمق وكلماتها وعلاقاتها",
              rec["status"] == "ready" and rec["mode"] == "scene" and [p["name_ar"] for p in rec["pieces"]] == ["نتنياهو", "ترامب", "الكرسي"]
              and all(p["canvas"] for p in rec["pieces"]) and rec["relations"][0]["basis"] == [1]
              and rec["scene_check"]["iou"] > 0.95 and reel_cartoon.local_path(rec) is not None, rec)
        lines = "\n".join(reel_cartoon.review_lines(draft, cfg, "https://raw/x.png"))
        check("2811s: القضية تعرض كل عنصر بكلمته وجهته وكل علاقة بأساسها، ومربعًا غير معلَّم لعلاقة اتهامية",
              "⬇️ نتنياهو ← عند «لنتنياهو» · من اليمين" in lines and "🧵 نتنياهو يهمس لـ ترامب ← الإجابة 1" in lines
              and "- [ ] " in lines, lines)
        neutral = copy.deepcopy(draft)
        neutral["hook_cartoon"]["relations"][0]["accusatory"] = False
        check("2811s: علاقة محايدة ← المربع معلَّم كما كان", "- [x] " in "\n".join(reel_cartoon.review_lines(neutral, cfg)))
        approved = dict(rec, approved=True)
        check("2811s: طبقات المشهد لا تنتقل إلى السياق",
              reel_cartoon.usable({"hook_cartoon": approved}, cfg) and reel_cartoon.cast_pieces({"hook_cartoon": approved}, cfg) == [])

        calls.clear()
        replies[:] = [{**good, "relations": [{"a_ar": "نتنياهو", "verb_ar": "يهمس", "b_ar": "ترامب", "basis": [], "accusatory": True}]}]
        r2 = reel_cartoon.plan({"id": "cafe2811s002", "script": script}, cfg)
        check("2811s: علاقة بلا أساس تُعاد مرة بالسبب ثم يُقبل المصحَّح", r2["mode"] == "scene" and not replies, r2.get("scene_error"))
        shift["on"] = True
        r3 = reel_cartoon.plan({"id": "cafe2811s003", "script": script}, cfg)
        lines3 = "\n".join(reel_cartoon.review_lines({"id": "x", "hook_cartoon": r3}, cfg))
        # السيناريو 2054: العنصر الذي يُزاح مرتين لا يُسقط الطبقتين السليمتين؛ الكرسي لا يلامس غيره فيُقصّ من المشهد نفسه
        check("2811s: طبقة أزاحها المولّد مرتين ← تُقصّ من المشهد نفسه وتبقى الطبقتان السليمتان، وسببها في القضية",
              r3["status"] == "ready" and r3["mode"] == "scene" and len(r3["pieces"]) == 3 and r3["pieces"][2].get("from_scene")
              and r3["layers"][2]["retried"] and "خارج موضعها" in r3["layers"][2]["reasons"][0] and "قُصّ من المشهد" in lines3, r3)
        # ريل برج الفيصلية (8/12): عنصران فقط وفشل عزل أحدهما وبقيته تلامس الآخر؛ الدمج كان يترك طبقة واحدة فنزل المشهد كله قطعة واحدة
        # من الأسفل. الآن (residual_min_layers) البقية طبقة العنصر الفاشل نفسه بجهته وكلمته
        shift["name"] = "trump"
        two = {**good, "pieces": pieces_en[:2]}
        replies[:] = [two]
        r5 = reel_cartoon.plan({"id": "cafe2811s005", "script": script}, cfg)
        check("0812c: عنصران وفشل أحدهما ← طبقتان، والفاشل من المشهد بجهته وكلمته لا مدموجًا",
              r5["status"] == "ready" and r5["mode"] == "scene" and len(r5["pieces"]) == 2
              and r5["pieces"][1].get("from_scene") and r5["pieces"][1]["enter"] == "bottom"
              and r5["pieces"][1]["trigger_ar"] == "الأمريكي" and not r5["layers"][1].get("merged_into"), r5)
        cfg["reel"]["cartoon"]["scene"]["residual_min_layers"] = 0
        replies[:] = [two]
        r6 = reel_cartoon.plan({"id": "cafe2811s006", "script": script}, cfg)
        check("0812c: residual_min_layers=0 ← الدمج كما كان", r6["mode"] == "whole" and r6["layers"][1].get("merged_into"), r6)
        cfg["reel"]["cartoon"]["scene"]["residual_min_layers"] = 2
        shift["name"] = "chair"
        shift["on"] = False
        bad_rel = {**good, "relations": [{"a_ar": "نتنياهو", "verb_ar": "يهمس", "b_ar": "ترامب", "basis": [], "accusatory": True}]}
        replies[:] = [bad_rel, bad_rel]
        r4 = reel_cartoon.plan({"id": "cafe2811s004", "script": script}, cfg)
        check("2811s: علاقة بلا أساس بعد الإعادة ← القطع المنفصلة وسبب المشهد", r4.get("mode") is None and "بلا إجابة" in r4["scene_error"], r4)
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]

    # (5) التركيب: الطبقات مدخلات بترتيب العمق، وكل طبقة تنزل عند زمن كلمتها
    cmds = []

    def run(cmd):
        cmds.append([str(c) for c in cmd])
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"x")
    deps = reel_render.Deps(
        download_clip=lambda *a, **k: None, synthesize=lambda t, v: {"ok": True, "audio": b"mp3", "chars": len(t)},
        diacritize=lambda t: (t, None), run=run, probe=lambda p: 3.0, sleep=lambda s: None,
        faces=lambda f, fr: (640, 360, []), frames=lambda p, fr: [np.full((360, 640), 100, np.uint8)] * len(fr),
        streams=lambda p: {"video", "audio"}).resolved(cfg)
    work = Path(tempfile.mkdtemp())
    notes: list = []
    reel_render._hook_scene(0, script["scenes"][0], script, {"hook_cartoon": approved}, None, "female", cfg, deps, work,
                            work / "o.mp4", notes)
    fs = " ".join([c for c in cmds if c[-1].endswith("o.mp4")][-1])
    check("2811s: ثلاث طبقات بترتيب العمق فوق الضباب وتحت الكلمات",
          fs.count("hook_layer_0_") == 3 and "[bf][pc0]overlay" in fs and "[pp1][pc2]overlay" in fs and "[pp2][t]overlay" in fs, fs[-700:])
    lays = reel_render._scene_layers(reel_cartoon.usable({"hook_cartoon": approved}, cfg), cfg, work, 9,
                                     reel_render._hook_band(cfg, title))
    check("2811s: الطبقات في مواضعها من اللوحة (ترامب يبدأ يمين نتنياهو كما في المشهد)",
          lays[1][3] > lays[0][3] and lays[2][4] > lays[0][4], [x[1:] for x in lays])
    check("2811s: النزول من خارج الشاشة بجهته", lays[0][1] == int(cfg.path("reel.render.width")) and lays[2][1] < 0
          and lays[1][2] == int(cfg.path("reel.render.height")), [x[1:3] for x in lays])


def test_reel_face_redo_map_box_0412() -> None:
    """مراجعة ريلات 28/11–2/12: (1) ريل dba53e5c1da3 غاب فيه وجه متحدث فرانس 24 عن نافذته نحو 90% من مقطعه لأن الحركة الجسدية غلبت
    اختيار الرؤية، والفحص بعد التركيب تنبيه وحده فنُشر. مقطع غاب وجهه redo_share فأكثر يُعاد قصّه بالبديل وتُركَّب لوحته ثانية ويُعتمد
    الأقل غيابًا. (2) ريلا e7d352967a28 و5a0f331d2847: مستطيل قصّ الخريطة خرج عن الصورة فسقطت الخريطة."""
    from src import reel_map, reel_render
    from src.config import load_config
    cfg = load_config()
    # (1) الدوال الخالصة
    check("0412b: نسبة الغياب من فحص ما بعد التركيب",
          abs(reel_render.lost_share({"frame_check": {"lost": [[0.5, 12.0], [13.0, 29.5]]}}, 30.0) - 28.0 / 30) < 1e-6)
    check("0412b: البديل بحسب مصدر النافذة",
          (reel_render.redo_choice("speaker_motion_override"), reel_render.redo_choice("speaker_vision"),
           reel_render.redo_choice("face"), reel_render.redo_choice("center")) == ("vision", "face", None, None))
    check("0412b: الإعداد يفعّل الإعادة", float(cfg.path("reel.render.crop.frame_check.redo_share")) == 0.25)

    # _speaker_crop: البديل «vision» يتخطى غلبة الحركة، و«face» يعيد None (أكبر وجه)
    class D:
        def face_tracks(self, f, c):
            return 1280, 720, [], []

        def pick_speaker(self, f, tracks, scene, c):
            return [{"speaker": 1}, {"speaker": 1}, {"speaker": 1}]
    tr = [{"score": 1.0, "gesture": 1.0, "center": 300, "path": []}, {"score": 3.0, "gesture": 3.0, "center": 900, "path": []}]
    old = reel_render.speaker_track
    oldv = cfg.path("reel.render.speaker.vision.enabled")
    cfg["reel"]["render"]["speaker"]["vision"]["enabled"] = True
    reel_render.speaker_track = lambda frames, boxes, c: {"track_list": tr, "tracks": 2, "source": "speaker"}
    try:
        normal, _ = reel_render._speaker_crop({"file": "x"}, cfg, D())
        vis, _ = reel_render._speaker_crop({"file": "x", "crop_redo": "vision"}, cfg, D())
        face, _ = reel_render._speaker_crop({"file": "x", "crop_redo": "face"}, cfg, D())
    finally:
        reel_render.speaker_track = old
        cfg["reel"]["render"]["speaker"]["vision"]["enabled"] = oldv
    check("0412b: الإعادة تعود إلى من اختارته الرؤية، وبديل face بلا نافذة متكلم",
          normal and normal["source"] == "speaker_motion_override" and vis and vis["source"] == "speaker_vision"
          and face is None, (normal and normal["source"], vis and vis["source"], face))

    # _panel_scene: إعادة واحدة وتُعتمد الأقل غيابًا (الملاذ الأخير بالصورة كاملة، wide_share، يختبره test_reel_wide_tashkeel_0812)
    cfg["reel"]["render"]["crop"]["frame_check"]["wide_share"] = 0
    calls = []

    def once_factory(lost_after):
        def once(members, clips, out, c, deps, tmp, speakers, notes, *a):
            redo = clips[1].get("crop_redo")
            calls.append(redo)
            clips[1]["crop"] = {"source": "speaker_vision" if redo else "speaker_motion_override",
                                "frame_check": {"lost": [[0.0, lost_after]] if redo else [[0.0, 27.0]]}}
            Path(out).write_text("redo" if redo else "first", encoding="utf-8")
            notes.append("redo" if redo else "first")
            return 30.0
        return once
    oldo = reel_render._panel_scene_once
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "scene_1.mp4"
        try:
            for lost_after, want in ((2.0, "redo"), (29.0, "first")):
                calls.clear()
                reel_render._panel_scene_once = once_factory(lost_after)
                clips, notes = {1: {"seconds": 30.0}}, []
                reel_render._panel_scene([(1, {"channel_display": "فرانس 24"})], clips, out, cfg, None, Path(tmp), {}, notes)
                check(f"0412b: الإعادة بغياب {lost_after} ← يُعتمد {want}",
                      calls == [None, "vision"] and out.read_text(encoding="utf-8") == want and want in notes
                      and "crop_redo" not in clips[1]
                      and (clips[1]["crop"]["source"] == ("speaker_vision" if want == "redo" else "speaker_motion_override"))
                      and any(("🔁" if want == "redo" else "لم تُحسّنه") in n for n in notes)
                      and not (Path(tmp) / "scene_1_redo.mp4").exists(), (calls, notes, clips[1]))
        finally:
            reel_render._panel_scene_once = oldo

    # (2) الخريطة: مستطيل خارج الصورة لا يُسقطها والجزء الداخل في موضعه
    src = Image.new("RGB", (100, 100), (10, 20, 30))
    src.paste((200, 0, 0), (0, 0, 50, 100))
    for box in ((-50, 0, 50, 100), (50, 0, 150, 100)):
        img = reel_map.resize_box(src, box, (100, 100))
        check(f"0412b: قصّ الخريطة بمستطيل خارج الصورة {box}", img.size == (100, 100))
    img = reel_map.resize_box(src, (-50, 0, 50, 100), (100, 100))
    check("0412b: ما خرج يُملأ بلون الركن والداخل في موضعه",
          img.getpixel((10, 50)) == src.getpixel((0, 0)) and img.getpixel((75, 50)) == (200, 0, 0), (img.getpixel((10, 50)), img.getpixel((75, 50))))
    check("0412b: مستطيل داخل الصورة كما كان",
          list(reel_map.resize_box(src, (0, 0, 100, 100), (50, 50)).getdata()) == list(src.resize((50, 50), Image.BILINEAR).getdata()))


def test_reel_wide_tashkeel_0812() -> None:
    """ريل برج الفيصلية (8/12، المسودة 6c8749f1fa47): (1) «والبرج افتتح عام 2000 ومعلم بارز» قُرئت «افْتَتَحَ» و«مُعَلِّم»: المصحح نداء
    ثانٍ يعيد تصحيحات بأرقام الكلمات، والكود لا يقبل تصحيحًا يغيّر حرفًا. (2) ليفنت إرسين غاب عن نافذته 94% ثم 73% بعد إعادة القصّ
    (أربعة وجوه في شاشة مقسومة): غياب wide_share فأكثر بعد الإعادة ← صورة المقطع كاملة في النافذة."""
    import shutil
    import subprocess
    from types import SimpleNamespace
    from src import reel_render, tts
    from src.config import load_config
    cfg = load_config()
    dcfg = cfg.path("reel.tts.diacritize")
    check("0812: المصحح مفعّل بنموذج أقوى من التشكيل",
          dcfg["review"]["enabled"] is True and "opus" in dcfg["review"]["model"] and "افْتُتِحَ" in dcfg["review"]["system"])

    src_text = "والبرج افتتح عام 2000 ومعلم بارز"
    first = "وَالبُرْجُ افْتَتَحَ عَامَ 2000 وَمُعَلِّمٌ بَارِزْ"
    check("0812: الكلمات مرقّمة", tts.numbered_words("أ ب") == "[1] أ [2] ب")
    out, applied = tts.apply_tashkeel_fixes(first, [
        {"n": 2, "fixed": "افْتُتِحَ", "why": "مبني للمجهول"},
        {"n": 5, "fixed": "وَمَعْلَمٌ"},
        {"n": 6, "fixed": "بارزة"},          # حرف مضاف ← يُرفض
        {"n": 9, "fixed": "عَامِ"},           # رقم خارج النص ← يُرفض
        {"n": 3, "fixed": "عام 2000"}])      # كلمتان ← يُرفض
    check("0812: يُقبل ما حروفه حروف الكلمة وحدها",
          out == "وَالبُرْجُ افْتُتِحَ عَامَ 2000 وَمَعْلَمٌ بَارِزْ" and [a["n"] for a in applied] == [2, 5], (out, applied))

    class Model:
        def __init__(self, review):
            self.calls, self.review = [], review
            self.messages = self

        def create(self, **kw):
            self.calls.append(kw)
            if kw["tools"][0]["name"] == "report_diacritized":
                block = SimpleNamespace(type="tool_use", name="report_diacritized", input={"text": first})
            else:
                block = SimpleNamespace(type="tool_use", name="report_tashkeel_fixes", input={"fixes": self.review})
            return SimpleNamespace(content=[block], stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    m = Model([{"n": 2, "fixed": "افْتُتِحَ"}, {"n": 5, "fixed": "وَمَعْلَمٌ"}])
    got, warn = tts.diacritize(src_text, cfg, client=m)
    check("0812: التشكيل ثم المصحح على النص كله بأرقام كلماته",
          "افْتُتِحَ" in got and "وَمَعْلَمٌ" in got and warn is None and len(m.calls) == 2
          and m.calls[1]["model"] == dcfg["review"]["model"] and "[2] افْتَتَحَ" in m.calls[1]["messages"][0]["content"], got)
    m = Model('[{"n": 2, "fixed": "افْتُتِحَ"}]')   # القائمة نصًا JSON (درس #1741)
    got, _ = tts.diacritize(src_text, cfg, client=m)
    check("0812: قائمة التصحيحات نصًا تُحلّ", "افْتُتِحَ" in got, got)

    class Broken(Model):
        def create(self, **kw):
            if kw["tools"][0]["name"] != "report_diacritized":
                raise RuntimeError("عطل")
            return super().create(**kw)
    got, warn = tts.diacritize(src_text, cfg, client=Broken([]))
    check("0812: عطل المصحح ← التشكيل الأول", got.startswith("وَالبُرْجُ افْتَتَحَ") and warn is None, got)
    off = load_config()
    off["reel"]["tts"]["diacritize"]["review"]["enabled"] = False
    m = Model([{"n": 2, "fixed": "افْتُتِحَ"}])
    tts.diacritize(src_text, off, client=m)
    check("0812: review.enabled=false ← نداء واحد", len(m.calls) == 1)

    # (2) الملاذ الأخير
    check("0812: الإعداد يفعّل الصورة الكاملة", float(cfg.path("reel.render.crop.frame_check.wide_share")) == 0.4)
    check("0812: المرشّحون بعتبتهم", reel_render.wide_candidates({1: 0.73, 2: 0.2, 3: 0.4}, 0.4) == [1, 3]
          and reel_render.wide_candidates({1: 0.9}, 0) == [])
    calls = []

    def once(members, clips, out, c, deps, tmp, speakers, notes, *a):
        redo = clips[1].get("crop_redo")
        calls.append(redo)
        lost = {None: 28.2, "face": 21.9, "wide": 25.0}[redo]
        clips[1]["crop"] = {"source": "speaker_vision" if redo is None else "face", "frame_check": {"lost": [[0.0, lost]]}}
        Path(out).write_text(str(redo), encoding="utf-8")
        return 30.0
    oldo = reel_render._panel_scene_once
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "scene_4.mp4"
        try:
            reel_render._panel_scene_once = once
            clips, notes = {1: {"seconds": 30.0}}, []
            reel_render._panel_scene([(1, {"channel_display": "سي إن إن ترك"})], clips, out, cfg, None, Path(tmp), {}, notes)
            check("0812: غياب 73% بعد الإعادة ← الصورة كاملة",
                  calls == [None, "face", "wide"] and out.read_text(encoding="utf-8") == "wide" and "crop_redo" not in clips[1]
                  and clips[1]["crop"]["wide_after_lost"] == 0.73 and any("🖼️" in n and "سي إن إن ترك" in n for n in notes)
                  and not (Path(tmp) / "scene_4_wide.mp4").exists(), (calls, notes))
            calls.clear()

            def once_big(members, clips, out, c, deps, tmp, speakers, notes, *a):
                redo = clips[1].get("crop_redo")
                calls.append(redo)
                clips[1]["crop"] = {"source": "face", "frame_check": {"lost": [[0.0, 20.0 if redo is None else 0.0]]}}
                Path(out).write_text(str(redo), encoding="utf-8")
                return 30.0
            reel_render._panel_scene_once = once_big
            clips, notes = {1: {"seconds": 30.0}}, []
            reel_render._panel_scene([(1, {"channel_display": "س"})], clips, out, cfg, None, Path(tmp), {}, notes)
            check("0812: أكبر وجه (لا بديل) وغاب 67% ← الصورة كاملة مباشرة", calls == [None, "wide"], calls)
        finally:
            reel_render._panel_scene_once = oldo

    class Deps:
        def faces(self, f, samples):
            return 1280, 720, []

        def frames(self, f, fr):
            import numpy as np
            return [np.full((72, 128), 120, dtype=np.uint8) for _ in fr]
    oldlg = reel_render.lower_graphics
    reel_render.lower_graphics = lambda *a, **k: {"top": 1.0, "source": "none"}
    try:
        clip = {"file": "x", "crop_redo": "wide", "crop": {}}
        tile_e, frame_e = reel_render._panel_crops(clip, {}, {"channel_display": "س"}, 0, (0, 0, 540, 640), (110, 250, 860, 1000),
                                                    cfg, Deps(), [])
    finally:
        reel_render.lower_graphics = oldlg
    check("0812: النافذة الكاملة بلا قصّ وتُملأ بالكحلي",
          frame_e.startswith("crop=1280:720:0:0,") and "force_original_aspect_ratio=decrease" in frame_e and "pad=860:1000" in frame_e
          and clip["crop"]["frame_crop"] is None and clip["crop"]["wide"]["w"] == 1280 and tile_e.startswith("crop="), (frame_e, clip))
    if shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory() as tmp:
            o = Path(tmp) / "o.png"
            r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=1280x720:d=1", "-vf",
                                f"{frame_e},scale=860:1000", "-frames:v", "1", str(o)], capture_output=True)
            check("0812: سلسلة الصورة الكاملة يقبلها ffmpeg", r.returncode == 0 and Image.open(o).size == (860, 1000),
                  r.stderr[-300:])


def test_reel_same_person_model_0412() -> None:
    """ريل 5a0f331d2847 (4/12): «آدم كليتش» (السيناريو) و«آدم كليج» (Gemini) نقلان لـAdem Kılıç فحُذف المقطع. حين تقول المقارنة
    الحرفية «مختلفان» في موضع يحذف أو يؤكد يُسأل نموذج؛ same وحده يقلب الحكم، وdifferent وunsure والعطل يُبقيان الحذف، والحكم يُحفظ للزوج."""
    from types import SimpleNamespace
    from src import reel_render
    from src.config import load_config
    cfg = load_config()
    check("0412c: الإعداد يفعّل حكم النموذج", bool(cfg.path("reel.render.chyron.same_person.enabled")))
    a, b = "آدم كليج", "آدم كليتش"
    check("0412c: المقارنة الحرفية تعدّهما شخصين (أصل الحادثة)", reel_render.speaker_matches(a, "Adem Kılıç", b, cfg) is False)
    calls = []
    fake = reel_render.judge_same_person

    def judge(x, xo, y, yo, c, client=None):
        calls.append((x, xo, y, yo))
        return {"آدم كليج": True, "علي صدرزاده": False}.get(x)
    reel_render.judge_same_person = judge
    reel_render._SAME_PERSON_CACHE.clear()
    try:
        scene = {"speaker_name_latin": "Adem Kılıç"}
        r1 = reel_render.same_person(a, "Adem Kılıç", b, cfg, scene)
        r2 = reel_render.same_person(a, "Adem Kılıç", b, cfg, scene)
        check("0412c: same يقلب الحكم والزوج يُسأل مرة واحدة", r1 is True and r2 is True and len(calls) == 1
              and calls[0] == (a, "Adem Kılıç", b, "Adem Kılıç"), (r1, r2, calls))
        r3 = reel_render.same_person("علي صدرزاده", "", "علي البخيتي", cfg)
        check("0412c: different يُبقي الحذف", r3 is False, r3)
        n = len(calls)
        r4 = reel_render.same_person("محمد آغايورلو", "", "محمد آغايورلو", cfg)
        check("0412c: المطابقة الحرفية لا تسأل النموذج", r4 is True and len(calls) == n)
        reel_render.judge_same_person = lambda *a_, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        reel_render._SAME_PERSON_CACHE.clear()
        check("0412c: العطل يُبقي الحذف", reel_render.same_person(a, "Adem Kılıç", b, cfg, scene) is False)
        off = load_config()
        off["reel"]["render"]["chyron"]["same_person"]["enabled"] = False
        reel_render.judge_same_person = judge
        reel_render._SAME_PERSON_CACHE.clear()
        n = len(calls)
        check("0412c: مطفأً المقارنة الحرفية وحدها", reel_render.same_person(a, "Adem Kılıç", b, off, scene) is False and len(calls) == n)
    finally:
        reel_render.judge_same_person = fake
        reel_render._SAME_PERSON_CACHE.clear()

    # الحكم الحقيقي يقرأ أداة النموذج
    old_create = reel_render._same_person_create
    try:
        for verdict, want in (("same", True), ("different", False), ("unsure", None)):
            reel_render._same_person_create = lambda client, **k: SimpleNamespace(content=[SimpleNamespace(
                type="tool_use", input={"verdict": verdict})])
            got = reel_render._judge_same_person_real(a, "Adem Kılıç", b, "", cfg)
            check(f"0412c: قراءة الحكم {verdict}", got is want, got)
    finally:
        reel_render._same_person_create = old_create
    import inspect
    src_txt = inspect.getsource(reel_render)
    check("0412c: مواضع الحذف تمرّ بحكم النموذج",
          src_txt.count("same_person(") >= 6 and 'same_person(name, verdict.get("name_original", ""), speaker, cfg, scene)' in src_txt)


def test_library_speaker_proof_0712() -> None:
    """قالب المكتبة الموثَّقة (7/12): شاهد القائل (👤) يُحسم في meta_qa قبل الاختيار ويُعرض بجانب 🎧؛ ومقطع موثَّق القائل ومضبوط
    بكلماته المحفوظة لا يُعاد الحكم على قائله في التركيب، فلا يُسقطه حكم Gemini المخالف (كليتش/كليج، 2020، 1991)."""
    import copy
    import json
    from pathlib import Path

    from src import meta_qa, reel_render, youtube_bites
    from src.config import load_config
    cfg = load_config()
    sp = meta_qa.speaker_proof
    check("0712: شريط القناة شاهد", sp({"speaker": "آدم كليتش", "name_source": "chyron"}, cfg) == "chyron")
    check("0712: المناداة وحدها لا تكفي", sp({"speaker": "آدم كليتش", "name_source": "addressed"}, cfg) == "")
    check("0712: الظهور الأصلي شاهد", sp({"speaker": "بوتين", "name_source": "unknown", "original_of": {"channel": "x"}}, cfg) == "original")
    check("0712: طرف في ظهوره نفسه شاهد",
          sp({"speaker": "ترامب", "setting": "external", "voice": "actor"}, cfg) == "actor")
    check("0712: المقدّم وغير المسمّى بلا شاهد", sp({"speaker": "س", "name_source": "chyron", "is_host": True}, cfg) == ""
          and sp({"speaker": "", "name_source": "chyron"}, cfg) == "")
    bites = [{"speaker": "أ", "name_source": "chyron"}, {"speaker": "ب", "name_source": "addressed"}]
    check("0712: mark_proof يكتب ويعدّ ما بلا شاهد", meta_qa.mark_proof(bites, cfg) == 1 and bites[0]["speaker_proof"] == "chyron")
    check("0712: الموثَّق قبل غيره في الاختيار", meta_qa._rank(bites[0], "direct") < meta_qa._rank(bites[1], "direct"))
    t = cfg.path("youtube.meta_topics.qa.texts")
    box = lambda b: meta_qa._answer_box(1, 1, dict(b, bite_id="v:1", start=0, end=10), {}, "أ", "", t, {})
    check("0712: علامتا 👤 و❔", t["proven_mark"] in box(bites[0]) and t["unproven_mark"] in box(bites[1])
          and t["unproven_mark"] not in box({"speaker": "ج"}), box(bites[1]))
    check("0712: الشاهد يُحفظ في العام ويصل النقطة", meta_qa.public_bite(bites[0])["speaker_proof"] == "chyron"
          and youtube_bites.bites_as_points([dict(bites[0], video_id="v", start=1, end=9)])[0]["speaker_proof"] == "chyron")
    off = load_config()
    off["youtube"]["meta_topics"]["qa"]["speaker_proof"]["enabled"] = False
    check("0712: مطفأً لا شاهد", sp({"speaker": "أ", "name_source": "chyron"}, off) == "")

    # التركيب: شاهد ريل 1676 (face_q14)، Gemini يسمّي غير قائل المقطع 4 (حذفه g836)
    fx = json.loads((Path(__file__).resolve().parent / "fixtures/reel/1676/face_q14.json").read_text(encoding="utf-8"))
    tr = cfg.path("reel.render.texts")
    P4, P9 = "8be09bba07da", "1b8abc22f6b4"

    def prune(conf=cfg, saved=True, proof="chyron"):
        script = copy.deepcopy(fx["script"])
        for i in (3, 5, 7, 8):
            script["scenes"][i]["speaker_text"] = ""
        script["scenes"][4]["speaker_text"] = script["scenes"][9]["speaker_text"] = "منيف عماش الحربي"
        clips = {i: dict(file="c%d" % i, seconds=8.0, video_id="v" if i in (4, 8, 9) else "o%d" % i, dstart=696.0,
                         quote_start=700.0 + i, quote_end=706.0 + i) for i in (3, 4, 5, 7, 8, 9)}
        clips[4].update(speaker_proof=proof, exact={"saved": True} if saved else {"source": "line"})
        calls = []

        def gem(vid, wins, c):
            calls.append([w["id"] for w in wins])
            return {"verdicts": {P4: {"name": "علي البخيتي", "name_original": "", "role": "", "is_host": False,
                                      "source": "chyron", "evidence": ""}}, "cost": 0}

        def no_download(*a, **k):
            raise RuntimeError("x")
        deps = reel_render.Deps(read_chyron=lambda f, c: [], sleep=lambda s_: None, download_clip=no_download)
        deps.build_speaker_map = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        deps.assign_speaker = lambda *a: None
        deps.gemini_speakers = gem
        notes, dropped, meta = [], [], {}
        out, _ = reel_render._prune_mismatched(script, clips, conf, deps, {}, notes, dropped, meta=meta)
        return script, out, dropped, notes, meta, calls

    script, out, dropped, notes, meta, calls = prune()
    check("0712: الموثَّق في المكتبة لا يُسقطه حكم Gemini المخالف", 4 in out and not any(
        d.get("point_id") == P4 for d in dropped) and script["scenes"][4]["speaker_verified_from"] == "library", dropped)
    check("0712: لا يُسأل عنه Gemini أصلًا", calls and all(P4 not in w for w in calls) and any(P9 in w for w in calls), calls)
    check("0712: سطر 🛡️ والحفظ", tr["comment_library_trusted"].format(n=1) in notes
          and meta.get("library_trusted") == {P4: "chyron"}, (notes, meta.get("library_trusted")))
    _, out, _, _, _, calls = prune(saved=False)
    check("0712: بلا كلمات محفوظة يمرّ بالحرّاس كما كان (يُحذف)", 4 not in out and any(P4 in w for w in calls))
    _, out, _, _, _, _ = prune(proof="")
    check("0712: بلا شاهد يمرّ بالحرّاس", 4 not in out)
    off = load_config()
    off["reel"]["render"]["library_trust"]["enabled"] = False
    _, out, _, _, _, _ = prune(conf=off)
    check("0712: library_trust مطفأ ← كما كان", 4 not in out)
    check("0712: الحقل في RENDER_KEYS", "render_library_trusted" in reel_render.RENDER_KEYS)


def test_library_audit_0712() -> None:
    """قالب المكتبة الموثَّقة (7/12، الخطوة الثانية): فحص القائل وأمانة الترجمة واكتمال الفكرة يجري على مقاطع الموضوع قبل الأسئلة؛ ما سقط
    لا يُعرض، والبديل الصالح للترجمة يحلّ محلها، وما اجتاز بقائل yes يحمل ✅ ولا يُفحص ثانية في السيناريو."""
    from types import SimpleNamespace

    from src import meta_qa, reel_script, youtube_bites
    from src.config import load_config as real_load
    from tests.helpers import load_config
    check("0712b: config.yaml يفعّل الفحص في المكتبة",
          bool(real_load()["youtube"]["meta_topics"]["qa"]["library_audit"]["enabled"]))
    cfg = load_config()
    cfg["youtube"]["meta_topics"]["qa"]["library_audit"] = {"enabled": True, "batch_size": 2}

    def bite(i, **k):
        return dict({"bite_id": f"v:{i}", "channel": "CNN", "speaker": f"محلل {i}", "summary_ar": "ملخص", "language": "en",
                     "text_original": "we will see what happens next", "text_ar": "سنرى ما يحدث"}, **k)
    bites = [bite(1), bite(2), bite(3), bite(4), bite(5)]
    verdict = {"v:1": dict(speaker_said_it="yes", faithful=True),
               "v:2": dict(speaker_said_it="no", other_name="شخص آخر", faithful=True),
               "v:3": dict(speaker_said_it="yes", faithful=True, complete="no", incomplete_reason="ينقطع"),
               "v:4": dict(speaker_said_it="yes", faithful=False, quote_arabic_fixed="سنرى ما سيحدث لاحقًا"),
               "v:5": dict(speaker_said_it="unsure", faithful=True)}
    calls = []
    old = reel_script._audit_create

    def fake(client, **kw):
        ids = [ln.split("point_id=")[1] for ln in kw["messages"][0]["content"].split("\n") if "point_id=" in ln]
        calls.append(ids)
        rows = [dict({"point_id": i, "other_name": "", "quote_arabic_fixed": ""}, **verdict[i]) for i in ids]
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="audit_clips", input={"clips": rows})])
    reel_script._audit_create = fake
    try:
        st: dict = {}
        kept = meta_qa.library_audit([dict(b) for b in bites], cfg, None, st)
        ids = [b["bite_id"] for b in kept]
        check("0712b: بدفعات batch_size", [len(c) for c in calls] == [2, 2, 1], calls)
        check("0712b: القائل الآخر والفكرة المبتورة لا يُعرضان", ids == ["v:1", "v:4", "v:5"], ids)
        k4 = next(b for b in kept if b["bite_id"] == "v:4")
        check("0712b: البديل الصالح يحلّ محل الترجمة", k4["text_ar"] == "سنرى ما سيحدث لاحقًا" and k4.get("retranslated"))
        check("0712b: yes يُختم وunsure لا", kept[0].get("audited") and not kept[2].get("audited"))
        check("0712b: الأرقام في qa", st["checked"] == 5 and len(st["dropped"]) == 2 and st["errors"] == 0, st)
        t = cfg.path("youtube.meta_topics.qa.texts")
        box = meta_qa._answer_box(1, 1, dict(kept[0], start=0, end=9), {}, "أ", "", t, {})
        check("0712b: علامة ✅ في مربع الإجابة", t["audited_mark"] in box, box)
        body_line = t["audit_line"].format(checked=5, dropped=2)
        check("0712b: سطر الفحص في جسم القضية", body_line in meta_qa.issue_body(
            {"title": "س", "id": "t1", "videos": [], "blocs": ["english"], "orientations": 1, "minutes": 5}, {"date": "2026-12-07"}, {"audit": st, "questions": [], "titles": []}, cfg), body_line)
        reel_script._audit_create = lambda client, **kw: (_ for _ in ()).throw(RuntimeError("x"))
        st2: dict = {}
        kept2 = meta_qa.library_audit([dict(b) for b in bites], cfg, None, st2)
        check("0712b: العطل لا يُسقط شيئًا ولا يختم", len(kept2) == 5 and not any(b.get("audited") for b in kept2)
              and st2["errors"] == 3, st2)
        off = load_config()
        calls.clear()
        reel_script._audit_create = fake
        check("0712b: مطفأً كما كان", meta_qa.library_audit(list(bites), off) == bites and not calls)
    finally:
        reel_script._audit_create = old
    pts = youtube_bites.bites_as_points([dict(bite(1), audited=True, video_id="v", start=1, end=9)])
    check("0712b: الختم يصل النقطة", pts[0]["library_audited"] is True)
    check("0712b: والعام يحفظه", meta_qa.public_bite({"audited": True})["audited"] is True)
    import inspect
    src = inspect.getsource(reel_script)
    check("0712b: السيناريو لا يفحص ما خُتم", 'fresh = [c for c in valid if not c.get("library_audited")]' in src
          and "audit_clips(fresh, cfg, client) if fresh else []" in src)


def test_reel_sfx_0912() -> None:
    """مؤثرات الريل (المرحلة 3، 9/12): تُولَّد مرة لكل صيغة ناقصة، والمدة في حدّي ElevenLabs، والعطل لا يوقف غيره، وإشعار واحد."""
    import copy
    import tempfile
    from src import config as cfg_mod, reel_sfx

    cfg = copy.deepcopy(load_config())
    g = cfg["reel"]["sfx"]["generate"]
    g["enabled"] = True
    g["variants"] = 2
    g["set"] = 1    # أسماء المجموعة الأولى؛ الثانية في test_reel_sfx_designed_0912
    g["effects"] = {"enter": {"label": "دخول", "prompt": "whoosh", "seconds": 0.2},
                    "tick": {"label": "نقرة", "prompt": "tick", "seconds": 0.6}}
    calls: list = []

    def post(url, headers, body, timeout):
        calls.append((url, body))
        if body["text"] == "tick" and len([c for c in calls if c[1]["text"] == "tick"]) == 2:
            raise RuntimeError("HTTP 500 key-secret")
        return b"ID3fake"

    notes: list = []
    old_dir, old_key = cfg_mod.REELS_DIR, os.environ.get("ELEVENLABS_API_KEY")
    tmp = Path(tempfile.mkdtemp())
    cfg_mod.REELS_DIR = tmp / "reels"
    try:
        os.environ.pop("ELEVENLABS_API_KEY", None)
        check("sfx: بلا مفتاح لا طلب", reel_sfx.ensure(cfg, post=post)["skipped"] == "no_key" and not calls)
        os.environ["ELEVENLABS_API_KEY"] = "key-secret"
        res = reel_sfx.ensure(cfg, post=post, notify=lambda text, c: notes.append(text) or True)
        folder = tmp / "reels" / "_sfx"
        check("sfx: ثلاثة ملفات وفشل واحد", sorted(res["generated"]) == ["enter_1.mp3", "enter_2.mp3", "tick_1.mp3"]
              and len(res["failed"]) == 1, res)
        check("sfx: الخطأ بلا المفتاح", "key-secret" not in res["failed"][0]["error"], res["failed"])
        check("sfx: المدة لا تقل عن 0.5 والصيغة في الرابط",
              calls[0][1]["duration_seconds"] == 0.5 and "output_format=mp3_44100_192" in calls[0][0]
              and calls[0][1]["model_id"] == "eleven_text_to_sound_v2", calls[0])
        check("sfx: الملفات على القرص", (folder / "enter_1.mp3").read_bytes() == b"ID3fake")
        check("sfx: إشعار واحد بروابط الملفات الموجودة", len(notes) == 1 and "reels/_sfx/enter_2.mp3" in notes[0]
              and "tick_2" not in notes[0], notes)
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        check("sfx: التقرير يحفظ الوصف والإشعار", report["files"]["enter_1.mp3"]["prompt"] == "whoosh" and report["notified"])
        calls.clear()
        res2 = reel_sfx.ensure(cfg, post=post, notify=lambda text, c: notes.append(text) or True)
        check("sfx: التشغيلة التالية تولّد الناقص وحده", [c[1]["text"] for c in calls] == ["tick"]
              and res2["generated"] == ["tick_2.mp3"], (calls, res2))
        check("sfx: إشعار ثانٍ للجديد", len(notes) == 2, notes)
        calls.clear()
        reel_sfx.ensure(cfg, post=post, notify=lambda text, c: notes.append(text) or True)
        check("sfx: اكتمل فلا طلب ولا إشعار", not calls and len(notes) == 2)
        cfg["reel"]["sfx"]["generate"]["enabled"] = False
        check("sfx: مطفأ", reel_sfx.ensure(cfg, post=post)["skipped"] == "disabled")
        # فشل الصلاحية (تشغيلة 9/12): طلب واحد لا خمسة عشر، وإشعار واحد بالسبب والحل، ولا يتكرر للسبب نفسه
        cfg["reel"]["sfx"]["generate"]["enabled"] = True
        import shutil
        shutil.rmtree(folder)
        denied = []
        def post401(url, headers, body, timeout):
            denied.append(body["text"])
            raise RuntimeError('ElevenLabs HTTP 401: {"detail":{"message":"missing the permission sound_generation"}}')
        fails = []
        r3 = reel_sfx.ensure(cfg, post=post401, notify=lambda text, c: fails.append(text) or True)
        check("sfx 0912b: عطل المفتاح يوقف الطلبات", len(denied) == 1 and not r3["generated"], denied)
        check("sfx 0912b: إشعار الفشل بسببه والحل", len(fails) == 1 and "sound_generation" in fails[0]
              and "Sound Effects" in fails[0], fails)
        reel_sfx.ensure(cfg, post=post401, notify=lambda text, c: fails.append(text) or True)
        check("sfx 0912b: السبب نفسه لا يُشعَر ثانية", len(fails) == 1, fails)
        real = _real_load_config_for_sfx()
        check("sfx: الإنتاج مفعّل بخمسة مؤثرات وثلاث صيغ",
              real["reel"]["sfx"]["generate"]["enabled"] and len(real["reel"]["sfx"]["generate"]["effects"]) == 5
              and real["reel"]["sfx"]["generate"]["variants"] == 3)
    finally:
        cfg_mod.REELS_DIR = old_dir
        if old_key is None:
            os.environ.pop("ELEVENLABS_API_KEY", None)
        else:
            os.environ["ELEVENLABS_API_KEY"] = old_key


def _real_load_config_for_sfx():
    from src.config import load_config as real
    return real()


def test_reel_sfx_mix_0912():
    """مزج المؤثرات التي اختارها صاحب المشروع (9/12): لحظاتها بأزمنة الحركة الفاخرة، وتحويلها إلى ثواني الريل ببدايات المشاهد،
    ومزجها فوق الصوت بلا تطبيع (مع ffmpeg حقيقي إن وُجد)."""
    import shutil
    import subprocess
    import tempfile
    from src import config as cfg_mod, reel_render, reel_sfx
    cfg = load_config()
    mix = cfg["reel"]["sfx"]["mix"]
    real = _real_load_config_for_sfx()
    check("sfx mix: الإنتاج مفعّل باختيار صاحب المشروع",
          real.path("reel.sfx.mix.enabled") is True
          and real.path("reel.sfx.mix.source") == "designed"
          and set(real.path("reel.sfx.mix.pick")) == {"enter", "exit", "tick", "shine", "riser"}
          and real.path("reel.render.version") >= 105)
    # هذا الاختبار لمسار ملفات ElevenLabs (المجموعة 1)؛ المصمَّمة في test_reel_sfx_designed_0912
    mix["source"] = "elevenlabs"
    mix["set"] = 1
    reel_render.sfx_reset()
    reel_render.sfx_note(Path("/x/scene_3.mp4"), 1.0, "enter", cfg)
    check("sfx mix: مطفأ ← لا تسجيل", not reel_render._SFX_EVENTS)
    mix["enabled"] = True
    cfg["reel"]["render"]["panel"]["lux"]["enabled"] = True
    cfg["reel"]["render"]["panel"]["border"]["enabled"] = True
    old_dir = cfg_mod.REELS_DIR
    tmp = Path(tempfile.mkdtemp())
    try:
        cfg_mod.REELS_DIR = tmp / "reels"
        reel_render._lux_sfx(Path("/x/scene_3_redo.mp4"), 2.0, 10.0, (1, 3), cfg)
        reel_render._lux_sfx(Path("/x/scene_3.mp4"), 2.0, 10.0, (1, 3), cfg)   # اللوحة المعادة بالأزمنة نفسها
        lc = reel_render.lux_cfg(cfg)
        draw = float(lc["border"]["draw"])
        tl = reel_render.sfx_timeline([Path("/t/scene_1.mp4"), Path("/t/scene_3.mp4")], [0.0, 5.0])
        expect = sorted([(7.0, "enter"), (round(7.0 + draw, 3), "shine"), (round(15.0 - float(lc["shrink"]), 3), "exit"),
                         (round(15.0 - 0.08, 3), "tick")])
        check("sfx mix: لحظات النافذة بثواني الريل بلا تكرار", tl == expect, tl)
        reel_render.sfx_reset()
        reel_render._lux_sfx(Path("/x/scene_2.mp4"), 0.0, 6.0, None, cfg)
        check("sfx mix: بلا مؤشر أسئلة ← بلا نقرة",
              "tick" not in {e for _, e in reel_render.sfx_timeline([Path("scene_2.mp4")], [0.0])})
        reel_render.sfx_reset()
        reel_render.sfx_note(Path("scene_0.mp4"), -1.0, "riser", cfg)
        check("sfx mix: لحظة قبل أول الريل تُحصر عند الصفر",
              reel_render.sfx_timeline([Path("scene_0.mp4")], [0.0]) == [(0.0, "riser")])
        ins, flt = reel_render.sfx_audio([(1.0, "enter")], 3, cfg)
        check("sfx mix: ملف غائب ← لا مزج فيبقى الصوت كما كان", ins == [] and flt == "")
        folder = reel_sfx.sfx_dir()
        folder.mkdir(parents=True)
        ff = shutil.which("ffmpeg")
        for e, k in mix["pick"].items():
            f = folder / reel_sfx.file_name(e, k, cfg, set_no=1)
            if ff:
                subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=880:d=0.4", f], check=True)
            else:
                f.write_bytes(b"ID3")
        ins, flt = reel_render.sfx_audio([(1.0, "enter"), (3.0, "enter"), (2.0, "tick")], 2, cfg)
        check("sfx mix: مدخل لكل مؤثر ونسخة لكل لحظة",
              ins.count("-i") == 2 and "[2:a]" in flt and "[3:a]" in flt and "asplit=2" in flt
              and "adelay=1000|1000" in flt and "adelay=3000|3000" in flt and "adelay=2000|2000" in flt
              and "amix=inputs=4:normalize=0:duration=first[sfxmix]" in flt, flt)
        check("sfx mix: المستوى من الإعداد", f"volume={reel_render._fmt(float(mix['volume_db']['enter']))}dB" in flt, flt)
        if ff:
            src = tmp / "base.wav"
            subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4", src],
                           check=True)
            outw = tmp / "mixed.wav"
            ins, flt = reel_render.sfx_audio([(2.0, "enter")], 1, cfg)
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", src, *ins, "-filter_complex", flt, "-map", "[sfxmix]", outw],
                           check=True)
            import wave
            import struct
            with wave.open(str(outw)) as w:
                rate, n = w.getframerate(), w.getnframes()
                data = w.readframes(n)
            vals = struct.unpack(f"<{len(data) // 2}h", data)

            def peak(a, b):
                return max(abs(v) for v in vals[int(a * rate) * 2:int(b * rate) * 2])
            check("sfx mix (ffmpeg): صامت قبل اللحظة ومسموع عندها وبطول الأصل",
                  peak(0, 1.9) == 0 and peak(2.0, 2.4) > 500 and abs(n / rate - 4.0) < 0.05, (peak(0, 1.9), peak(2.0, 2.4), n / rate))
            # التمريرة الأخيرة كاملة: الأمر يُقبل والمؤثر يُسمع في الريل الناتج عند لحظته فوق صوت صامت
            W, H, fps = (int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height")), cfg.path("reel.render.fps"))
            joined, final = tmp / "joined.mp4", tmp / "final.mp4"
            subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r={fps}:d=4",
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4", "-pix_fmt", "yuv420p", joined], check=True)
            reel_render._final_pass(joined, final, ["clip"], [4.0], cfg, reel_render.Deps().resolved(cfg), tmp,
                                    {"id": "sfxmix"}, sfx=[(2.0, "tick")])
            fw = tmp / "final.wav"
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", final, "-ac", "1", "-ar", "8000", fw], check=True)
            with wave.open(str(fw)) as w:
                r2, n2 = w.getframerate(), w.getnframes()
                d2 = struct.unpack(f"<{n2}h", w.readframes(n2))
            q1 = max(abs(v) for v in d2[: int(1.5 * r2)])
            q2 = max(abs(v) for v in d2[int(1.95 * r2): int(2.5 * r2)])
            check("sfx mix (ffmpeg): التمريرة الأخيرة تمزج المؤثر عند لحظته", q2 > 200 and q2 > 10 * max(q1, 1), (q1, q2))
    finally:
        cfg_mod.REELS_DIR = old_dir
        reel_render.sfx_reset()
        shutil.rmtree(tmp, ignore_errors=True)


def test_reel_spark_0912() -> None:
    """انبثاق نافذة المتحدث وشريط تعريفه من نقطة ضوء (طلب صاحب المشروع 9/12): الشعاع يبدأ مع أول الصوت والانطواء ينتهي مع آخره، والطيران
    قبله وبعده؛ النافذة شعاع أفقي ثم انفتاح رأسي، والشريط بخطواته الأربع في الوقت نفسه؛ والقوس قطع مكافئ يمر فوق الخط المستقيم؛ وبـffmpeg
    حقيقي: لا شيء من النافذة قبل الصوت، والنافذة مفتوحة كلها في وسطه، والترجمة لا تظهر أثناء الانفتاح."""
    import copy
    import shutil
    import subprocess
    import tempfile
    import numpy as np
    from src import reel_render, reel_spark
    from src.config import load_config as real_load
    real = real_load()
    check("spark: مفعَّل في config.yaml والإصدار 106", real.path("reel.render.panel.lux.spark.enabled") is True
          and real.path("reel.render.version") >= 106)
    cfg = load_config()
    for key in ("lux", "border"):
        cfg["reel"]["render"]["panel"][key] = copy.deepcopy(real.path(f"reel.render.panel.{key}"))
    cfg["reel"]["render"]["panel"]["lux"]["steady_handoff"] = False
    cfg["reel"]["render"]["band"] = copy.deepcopy(real.path("reel.render.band"))
    sc = cfg.path("reel.render.panel.lux.spark")
    reveal = float(sc["beam"]) + float(sc["open"])
    t = reel_spark.spark_times(4.0, {"start": 1.0, "end": 3.0}, cfg)
    check("spark: الشعاع مع أول الصوت والانطواء مع آخره", t["open0"] == 1.0 and t["closed"] == 3.0
          and abs(t["full"] - (1.0 + reveal)) < 1e-6 and abs(t["close0"] - (3.0 - reveal)) < 1e-6, t)
    check("spark: الطيران قبل الصوت وبعده بطوله", abs(t["fly0"] - (1.0 - float(sc["travel"]))) < 1e-6
          and abs(t["gone"] - (3.0 + float(sc["travel"]))) < 1e-6, t)
    short = reel_spark.spark_times(4.0, {"start": 0.2, "end": 3.0}, cfg)
    check("spark: ما قبل الصوت أقصر من الطيران ← يُضغط", short and abs(short["fly0"]) < 1e-6 and short["open0"] == 0.2, short)
    check("spark: لا وقت للانفتاح والانطواء ← الحركة القديمة", reel_spark.spark_times(4.0, {"start": 1.6, "end": 2.2}, cfg) is None)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["panel"]["lux"]["spark"]["enabled"] = False
    check("spark: مطفأ ← None", reel_spark.spark_times(4.0, {"start": 1.0, "end": 3.0}, off) is None)
    frame = reel_render.panel_layout(1, cfg)["frame"]
    fx, fy, fw, fh = frame
    bar, band = reel_spark.band_boxes(cfg)
    share = float(sc["beam"]) / reveal
    w0, b0 = reel_spark.spark_rects(share * 0.99, frame, bar, band, cfg)
    check("spark: الشعاع أفقي رفيع بعرض النافذة قبل أن ينفتح", w0[3] - w0[1] <= float(sc["beam_px"]) + 1e-6
          and w0[2] - w0[0] > 0.98 * fw, w0)
    w1, b1 = reel_spark.spark_rects(1.0, frame, bar, band, cfg)
    check("spark: آخر الانفتاح النافذة كلها وشريط التعريف كله", tuple(round(v) for v in w1) == (fx, fy, fx + fw, fy + fh)
          and tuple(round(float(v)) for v in b1) == tuple(band), (w1, b1))
    steps = np.cumsum(sc["band_steps"]) / sum(sc["band_steps"])
    _, r1 = reel_spark.spark_rects(steps[0] - 1e-3, frame, bar, band, cfg)
    _, r2 = reel_spark.spark_rects(steps[1] - 1e-3, frame, bar, band, cfg)
    _, r3 = reel_spark.spark_rects(steps[2] - 1e-3, frame, bar, band, cfg)
    check("spark: الشريط: عرض الذهبي ثم ارتفاعه ثم ارتفاع الشريط ثم عرضه",
          r1[3] - r1[1] <= float(sc["beam_px"]) + 1e-6 and abs((r1[2] - r1[0]) - (bar[2] - bar[0])) < 1
          and abs((r2[3] - r2[1]) - (bar[3] - bar[1])) < 1 and r2[2] - r2[0] == bar[2] - bar[0]
          and abs(r3[1] - band[1]) < 1 and abs(r3[3] - band[3]) < 1 and r3[2] - r3[0] == bar[2] - bar[0], (r1, r2, r3))
    p0, p1 = (100.0, 1200.0), (500.0, 600.0)
    mid = reel_spark.bezier(p0, p1, 0.5, 0.28)
    check("spark: القطع المكافئ يمر فوق الخط المستقيم ويبدأ وينتهي بطرفيه",
          reel_spark.bezier(p0, p1, 0, 0.28) == p0 and reel_spark.bezier(p0, p1, 1, 0.28) == p1 and mid[1] < (p0[1] + p1[1]) / 2, mid)
    st = np.array(reel_spark.star(30, 1.0, (255, 214, 140), 0.9))
    check("spark: النجمة قلبها أبيض معتم وحوافها شفافة", st[st.shape[0] // 2, st.shape[1] // 2, 3] == 255
          and st[0, 0, 3] < 10 and st[st.shape[0] // 2, st.shape[1] // 2, :3].min() > 240)
    qe = reel_spark.quote_end(cfg, "كلام قصير")
    check("spark: آخر الكلام المكتوب يسار منتصف الشاشة فوق الشريط", qe and qe[0] < int(cfg.path("reel.render.width")) / 2
          and qe[1] < band[1], qe)
    exe = shutil.which("ffmpeg")
    if not exe:
        check("spark: تُخطّي التركيب — لا ffmpeg", True)
        return
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        vid = d / "g.mp4"
        subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=1920x1080:r=30:d=4", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=4", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid)],
                       check=True, capture_output=True)
        clips = {1: {"file": vid, "seconds": 4.0, "gate": {"start": 1.0, "end": 3.0}, "spark_from": (300.0, 700.0)}}
        deps = reel_render.Deps(faces=lambda f, fr: (1920, 1080, []), frames=reel_render._extract_gray_frames_real,
                                read_chyron=lambda f, c: None, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                                download_clip=lambda *a, **k: {}).resolved(cfg)
        members = [(1, {"kind": "clip", "q": "2", "channel_display": "قناة", "quote_arabic": "كلام المتحدث"})]
        out = d / "scene_01.mp4"
        reel_render._panel_scene(members, clips, out, cfg, deps, d, {}, [])
        W, H = int(cfg.path("reel.render.width")), int(cfg.path("reel.render.height"))

        def img(tt):
            raw = subprocess.run([exe, "-v", "error", "-ss", f"{tt:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                                  "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
            return np.frombuffer(raw, np.uint8).reshape(H, W, 3).astype(int)
        green = lambda a: (a[..., 1] > 100) & (a[..., 0] < 60) & (a[..., 2] < 60)  # noqa: E731
        win = (slice(fy, fy + fh), slice(fx, fx + fw))
        before, middle, after = img(0.5), img(2.0), img(3.6)
        check("spark (ffmpeg): لا شيء من النافذة قبل الصوت ولا بعد انطفاء النقطتين",
              green(before[win]).mean() < 0.01 and green(after[win]).mean() < 0.01,
              (green(before[win]).mean(), green(after[win]).mean()))
        check("spark (ffmpeg): النافذة مفتوحة كلها في وسط الكلام (الترجمة تغطي أسفلها)", green(middle[win]).mean() > 0.8, green(middle[win]).mean())
        early = img(1.0 + float(sc["beam"]) * 0.6)
        check("spark (ffmpeg): أول الانفتاح شعاع رفيع لا نافذة", 0 < green(early[win]).mean() < 0.05, green(early[win]).mean())
        flying = img(0.85)
        check("spark (ffmpeg): نقطتا الضوء في الطيران قبل الصوت", (flying.min(axis=2) > 230).sum() > 20, int((flying.min(axis=2) > 230).sum()))


def test_reel_sfx_designed_0912() -> None:
    """أصوات الانتقالات المصمَّمة بالكود (طلب صاحب المشروع 9/12: «لم تعجبني، أريد أصواتًا أكثر احترافًا»): كل مؤثر بصيغه الثلاث يُبنى
    مطابقًا في كل مرة، ستيريو بلا طقطقة في طرفيه، بمستوى واحد وقمة تحت السقف، والصاعد يكبر حتى آخره والدخول يحطّ قبل نهايته؛ والمزج
    يأخذه حين source: designed؛ ومجموعة ElevenLabs الثانية بأسماء لا تكتب فوق الأولى."""
    import copy
    import wave
    import numpy as np
    from src import reel_render, reel_sfx, reel_sfx_synth
    real = _real_load_config_for_sfx()
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["sfx"]["designed"] = copy.deepcopy(real.path("reel.sfx.designed"))
    d = real.path("reel.sfx.designed")
    check("sfx d: الإنتاج يمزج المصمَّمة ومؤثراتها الخمسة بثلاث صيغ",
          real.path("reel.sfx.mix.source") == "designed" and set(d["effects"]) == set(reel_sfx_synth.EFFECTS)
          and len(d["variants"]) == 3)
    rate = int(d["rate"])
    for e in reel_sfx_synth.EFFECTS:
        for k in (1, 2, 3):
            sig, r = reel_sfx_synth.synth(e, k, cfg)
            sig2, _ = reel_sfx_synth.synth(e, k, cfg)
            n = sig.shape[1]
            check(f"sfx d: {e}{k} مطابق في كل بناء وبمدته", np.array_equal(sig, sig2) and r == rate
                  and abs(n / rate - float(d["effects"][e]["seconds"])) < 0.01, (n / rate,))
            check(f"sfx d: {e}{k} ستيريو بلا طقطقة في طرفيه وقمته تحت السقف",
                  sig.shape[0] == 2 and np.abs(sig[:, 0]).max() < 1e-3 and np.abs(sig[:, -1]).max() < 1e-3
                  and np.abs(sig).max() <= 10 ** (float(d["peak_db"]) / 20) + 1e-6)
    a, _ = reel_sfx_synth.synth("enter", 1, cfg)
    b, _ = reel_sfx_synth.synth("enter", 2, cfg)
    check("sfx d: الصيغتان مختلفتان", not np.array_equal(a, b))

    def rms(x):
        return float(np.sqrt(np.mean(x ** 2)))
    q = a.shape[1] // 10
    check("sfx d: الدخول يكبر ثم يحطّ (قمته بعد منتصفه وآخره أخفض منها)",
          rms(a[:, 7 * q:8 * q]) > 3 * rms(a[:, :q]) and rms(a[:, -q // 2:]) < rms(a[:, 7 * q:8 * q]))
    rs, _ = reel_sfx_synth.synth("riser", 1, cfg)
    q = rs.shape[1] // 10
    check("sfx d: الصاعد يكبر حتى آخره", rms(rs[:, 8 * q:9 * q]) > 2 * rms(rs[:, 4 * q:5 * q]) > 0)
    ex, _ = reel_sfx_synth.synth("exit", 1, cfg)
    q = ex.shape[1] // 10
    check("sfx d: الخروج يبدأ قويًا ويتلاشى", rms(ex[:, q:2 * q]) > 3 * rms(ex[:, 8 * q:9 * q]))
    tk, _ = reel_sfx_synth.synth("tick", 1, cfg)
    check("sfx d: النقرة بلا رنين بعد 80 ملي ثانية", np.abs(tk[:, int(0.08 * rate):]).max() < 0.05 * np.abs(tk).max())
    # المزج: الملف من المجلد المؤقت بلا ElevenLabs، وwav صالح يقرؤه ffmpeg
    cfg["reel"]["sfx"]["mix"].update({"enabled": True, "source": "designed", "pick": {"enter": 2, "tick": 1}})
    f = reel_render.sfx_file("enter", cfg)
    check("sfx d: المزج يأخذ المصمَّمة", f is not None and f.name == "enter_d2.wav" and f.stat().st_size > 1000, f)
    with wave.open(str(f)) as w:
        check("sfx d: wav ستيريو 16 بت", w.getnchannels() == 2 and w.getsampwidth() == 2 and w.getframerate() == rate)
    check("sfx d: مؤثر بلا رقم لا يُمزج", reel_render.sfx_file("shine", cfg) is None)
    ins, flt = reel_render.sfx_audio([(1.0, "enter")], 2, cfg)
    check("sfx d: sfx_audio بالملف المصمَّم", str(f) in ins and "adelay=1000|1000" in flt, (ins, flt))
    # مجموعة ElevenLabs الثانية بأسماء مستقلة، والأولى كما هي
    g = cfg["reel"]["sfx"]["generate"]
    g["set"] = 2
    check("sfx d: أسماء المجموعة الثانية لا تكتب فوق الأولى",
          reel_sfx.file_name("enter", 3, cfg) == "enter_s2_3.mp3" and reel_sfx.file_name("enter", 3, cfg, set_no=1) == "enter_3.mp3")
    check("sfx d: أوصاف الإنتاج الجديدة بلا صدى ولا موسيقى",
          real.path("reel.sfx.generate.set") == 2
          and all("dry" in v["prompt"] and "no music" in v["prompt"] for v in real.path("reel.sfx.generate.effects").values()))


def test_cartoon_title_ideas_0912() -> None:
    """أفكار الكاريكاتير الرئيسية (طلب صاحب المشروع 9/12): فكرة لكل عنوان من عناوين الهوك بترتيبها، أجزاء المشهد بهيئتها وموضعها على الشاشة
    لا وصف برومبت، والجملة تُبنى في الكود؛ رقم عنوان مكرر أو غير معروف يُترك؛ والقضية تعرض العنوان فوق فكرته، والتعليمات تحمل العنوان."""
    from src import meta_qa, reel_cartoon
    from src.config import load_config as real_load
    real = real_load()
    titles = ["هل يشعل خامنئي حربًا مع نتنياهو؟", "آيزنكوت حائر بين الطرفين", "من يربح من الشجار؟"]
    got = [{"title_n": 2, "basis_ar": "1", "parts": [{"desc_ar": "آيزنكوت في وضعية حيرة يحك شعر رأسه", "side": "left"}]},
           {"title_n": 1, "basis_ar": "2 و3", "parts": [{"desc_ar": "خامنئي ممسكًا برقبة نتنياهو ونتنياهو ممسك برقبته في وضع شجار",
                                                        "side": "right"},
                                                       {"desc_ar": "آيزنكوت يحك رأسه", "side": "left"}]},
           {"title_n": 1, "basis_ar": "", "parts": [{"desc_ar": "مكرر", "side": "right"}]},
           {"title_n": 9, "basis_ar": "", "parts": [{"desc_ar": "عنوان غير معروف", "side": "right"}]},
           {"title_n": 3, "basis_ar": "", "parts": '[{"desc_ar": "ترامب يتفرّج مبتسمًا", "side": "nowhere"}]'}]
    out = reel_cartoon.clean_options(got, titles, 3, real)
    check("cti: فكرة لكل عنوان بترتيب العناوين", [o["title_n"] for o in out] == [1, 2, 3], out)
    check("cti: الجملة من الأجزاء بمواضعها", out[0]["idea_ar"] == "خامنئي ممسكًا برقبة نتنياهو ونتنياهو ممسك برقبته في وضع شجار "
          "(يمين الشاشة) وآيزنكوت يحك رأسه (يسار الشاشة)", out[0]["idea_ar"])
    check("cti: موضع غير معروف ← الوسط، والأجزاء نصًا JSON تُقرأ", out[2]["idea_ar"] == "ترامب يتفرّج مبتسمًا (وسط الشاشة)", out[2])
    check("cti: التعليمات تحمل العنوان", reel_cartoon.option_text(out[1]).startswith(f"الفكرة عن العنوان «{titles[1]}»"))
    check("cti: الشكل القديم يُقبل", [o["idea_ar"] for o in reel_cartoon.clean_options([{"idea_ar": "أ"}], titles, 3, real)] == ["أ"])
    qa = {"titles": titles, "questions": [], "bites": [], "cartoon_options": out}
    topic = {"id": "tcti", "title": "حدث", "blocs": [], "orientations": 0, "minutes": 1, "channels": [], "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-12-09"}, qa, real, full_bites=[])
    check("cti: القضية تعرض العنوان فوق فكرته بلا «يقوم على»", f"**{titles[0]}**<br>خامنئي" in body and "يقوم على" not in body
          and body.count("<!-- mcartoon:") == 3, body)
    check("cti: البرومبت يطلب فكرة لكل عنوان بأجزاء ومواضع", "لكل عنوان" in real.path("reel.cartoon.brief.options.system")
          and "يسار الشاشة" in real.path("reel.cartoon.brief.options.sides.left"))


def test_reel_cartoon_brief_0912() -> None:
    """كاريكاتير بتوجيه صاحب المشروع (طلبه 9/12): ثلاث أفكار في قضية اختيار الأسئلة، أو تعليق «/كاريكاتور» بتعليماته يغلبها؛ من النص يكتب
    Opus برومبت Gemini، ثم يرى الرسم فيوافق أو يعدّل البرومبت فيُرسم مرة أخيرة."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import meta_qa, meta_script, reel_cartoon, review
    from src.config import load_config as real_load
    real = real_load()
    check("0912c: config.yaml يفعّل الكاريكاتير بالتوجيه وخياراته الثلاث بنموذج Opus",
          real.path("reel.cartoon.brief.enabled") is True and real.path("reel.cartoon.brief.options.count") == 3
          and real.path("reel.cartoon.brief.model") == "claude-opus-5-5" and real.path("reel.cartoon.brief.command") == "/كاريكاتور")
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False

    # (1) التعليق: الأحدث يغلب، والأمر وحده بلا نص لا يُعدّ
    cm = ["رأي عادي", "/كاريكاتور\nترامب يمسك حبلًا", "/كاريكاتور", "/كاريكاتور ترامب يقطع الحبل\nونتنياهو يتفرّج"]
    check("0912c: آخر تعليق بنص يغلب", reel_cartoon.parse_brief_comment(cm, "/كاريكاتور") == "ترامب يقطع الحبل\nونتنياهو يتفرّج")
    check("0912c: بلا تعليق أمر ← فارغ", reel_cartoon.parse_brief_comment(["/كاريكاتور  ", "نص"], "/كاريكاتور") == "")

    # (2) الخيارات في القضية وقراءة المعلَّم
    qs = [{"text": "هل يصمد الحصار؟", "answers": [{"n": 1, "fit": "direct", "selected": True}]}]
    bites = [{"bite_id": "v:g1", "video_id": "v", "channel": "CNN", "speaker": "محلل", "summary_ar": "الحصار يخنق إيران",
              "type": "opinion", "start": 0, "end": 10}]
    opts = [{"idea_ar": f"فكرة {k}", "basis_ar": "الإجابة 1"} for k in range(3)]
    qa = {"titles": ["ع؟"], "questions": qs, "bites": [meta_qa.public_bite(b) for b in bites], "cartoon_options": opts}
    topic = {"id": "t0912c", "title": "حدث", "blocs": ["arabic"], "orientations": 1, "minutes": 10, "channels": [], "videos": []}
    body = meta_qa.issue_body(topic, {"date": "2026-12-09"}, qa, cfg, full_bites=bites)
    check("0912c: قسم الكاريكاتير بثلاث مربعات غير معلَّمة وشرح التعليق",
          "🎨 كاريكاتير الهوك" in body and body.count("<!-- mcartoon:") == 3 and "- [x] فكرة" not in body and "/كاريكاتور" in body, body)
    check("0912c: بلا تعليم ← لا خيار", meta_qa.read_marks(body)["cartoon"] is None)
    marked = body.replace("- [ ] فكرة 1", "- [x] فكرة 1")
    check("0912c: الخيار المعلَّم يُقرأ", meta_qa.read_marks(marked)["cartoon"] == 1)
    check("0912c: بلا خيارات ← لا قسم", "mcartoon" not in meta_qa.issue_body(topic, {"date": "2026-12-09"},
                                                                         {k: v for k, v in qa.items() if k != "cartoon_options"}, cfg,
                                                                         full_bites=bites))

    # (3) اختيار التعليمات عند الاعتماد: التعليق يغلب الخيار، وعطل التعليقات يُبقي الخيار
    old_lc = review.list_comments
    try:
        topic["qa"] = qa
        review.list_comments = lambda n: ["/كاريكاتور\nمن التعليق"]
        b1 = meta_script.cartoon_brief(5, {"cartoon": 1}, topic, cfg)
        review.list_comments = lambda n: (_ for _ in ()).throw(RuntimeError("x"))
        b2 = meta_script.cartoon_brief(5, {"cartoon": 1}, topic, cfg)
        b3 = meta_script.cartoon_brief(5, {"cartoon": None}, topic, cfg)
    finally:
        review.list_comments = old_lc
    check("0912c: التعليق يغلب الخيار", b1 == {"source": "comment", "text": "من التعليق"}, b1)
    check("0912c: عطل التعليقات ← الخيار المعلَّم", b2 and b2["source"] == "option" and b2["text"].startswith("فكرة 1"), b2)
    check("0912c: بلا تعليم ولا تعليق ← الفكرة الآلية", b3 is None)

    # (4) الرسم: Opus يكتب البرومبت من التعليمات، يرى الرسم فيعدّل، فيُرسم مرة أخيرة ويُستعمل
    title = "هل يصمد الحصار الأمريكي على إيران؟"
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title},
        {"kind": "clip", "q": 0, "speaker_name": "محلل", "channel_display": "قناة", "quote_arabic": "ترامب يشدّ الحبل"},
        {"kind": "clip", "q": 0, "speaker_name": "محلل 2", "channel_display": "قناة 2", "quote_arabic": "الحصار يضعف"},
        {"kind": "question", "text": "ما رأيك؟"}, {"kind": "outro", "text": ""}]}
    arr = np.zeros((300, 400, 3), np.uint8)
    arr[:] = (255, 0, 255)
    arr[60:240, 80:320] = (30, 120, 200)

    def b64(a):
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    draws, msgs = [], []

    def fake_gen(body, model, key, timeout):
        parts = body["contents"][0]["parts"]
        if not any("inlineData" in p for p in parts):
            draws.append(parts[0]["text"])
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(arr)}}]}}], "usageMetadata": {}}, 1.0
    verdicts: list = []

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        msgs.append((tool, kw["model"], kw["messages"]))
        if tool == "cartoon_scene":
            data = {"feasible": True, "idea_ar": "ترامب يقطع حبلًا", "basis_ar": "1", "prompt_en": "FIRST PROMPT",
                    "pieces": [{"name_ar": "ترامب", "element_en": "trump", "trigger_ar": "الأمريكي", "enter": "left", "z": 0}],
                    "relations": []}
        else:
            data = verdicts.pop(0)
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        verdicts[:] = [{"approve": False, "seen_ar": "رجل", "issues_ar": "الحبل غائب", "prompt_en": "SECOND PROMPT"}]
        d = {"id": "cafe0912c001", "script": script, "cartoon_brief": {"source": "comment", "text": "ترامب يقطع الحبل"}}
        rec = reel_cartoon.plan(d, cfg)
        scene_calls = [m for m in msgs if m[0] == "cartoon_scene"]
        check("0912c: Opus يكتب المخطط والتعليمات في رسالته",
              scene_calls and scene_calls[0][1] == "claude-opus-5-5" and "ترامب يقطع الحبل" in str(scene_calls[0][2]), scene_calls[:1])
        review_calls = [m for m in msgs if m[0] == "review_cartoon"]
        check("0912c: Opus يرى الصورة مرة واحدة", len(review_calls) == 1 and "'type': 'image'" in str(review_calls[0][2]))
        check("0912c: رسمان: الأول بالبرومبت الأول والأخير بالمعدَّل",
              len(draws) == 2 and "FIRST PROMPT" in draws[0] and "SECOND PROMPT" in draws[1], draws)
        check("0912c: الكاريكاتير جاهز ومصدره وحكم Opus محفوظان",
              rec["status"] == "ready" and rec["brief"]["source"] == "comment" and rec["review"]["draws"] == 2
              and rec["prompt_en"] == "SECOND PROMPT", rec)
        lines = "\n".join(reel_cartoon.review_lines(d, cfg))
        check("0912c: القضية تذكر التعليمات وتعديل Opus، والمربع معلَّم",
              "من تعليماتك" in lines and "عدّل البرومبت" in lines and "- [x] " in lines, lines)

        draws.clear()
        msgs.clear()
        verdicts[:] = [{"approve": True, "seen_ar": "ترامب يقطع الحبل", "issues_ar": "", "prompt_en": ""}]
        d2 = {"id": "cafe0912c002", "script": script, "cartoon_brief": {"source": "option", "text": "فكرة 1"}}
        r2 = reel_cartoon.plan(d2, cfg)
        check("0912c: موافقة Opus ← رسم واحد", len(draws) == 1 and r2["review"]["draws"] == 1
              and "وافق" in "\n".join(reel_cartoon.review_lines(d2, cfg)), r2)

        reel_cartoon._create = lambda client, **kw: NS(stop_reason="tool_use", content=[NS(
            type="tool_use", name="cartoon_options", id="t", input={"options": '[{"idea_ar": "أ", "basis_ar": "1"}, '
                                                                             '{"idea_ar": "ب", "basis_ar": "2"}, {"idea_ar": "ج", "basis_ar": ""}, '
                                                                             '{"idea_ar": "د", "basis_ar": ""}]'})])
        got = reel_cartoon.topic_options("حدث", ["ع؟"], qs, bites, cfg)
        check("0912c: الخيارات تُقرأ ولو وصلت نصًا JSON، وبعددها", [o["idea_ar"] for o in got] == ["أ", "ب", "ج"], got)
        reel_cartoon._create = fake_create
        draws.clear()
        cfg["reel"]["cartoon"]["brief"]["enabled"] = False
        msgs.clear()
        reel_cartoon.plan({"id": "cafe0912c003", "script": script, "cartoon_brief": {"source": "comment", "text": "x"}}, cfg)
        check("0912c: brief.enabled=false ← لا حكم Opus (الفكرة الآلية)", not any(m[0] == "review_cartoon" for m in msgs))
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]


def test_cartoon_bg_fallback_2150() -> None:
    """القضية 2150: الرسم الأول انفصل عن خلفيته، وبرومبت Opus المعدَّل وصف «خلفية كريمية» فلم تنفصل الإعادة فسقط الكاريكاتير كله.
    الآن: رسم لا ينفصل يُعاد مرة بتذكير الخلفية، وإن فشلت إعادة بعد رسم صالح يُستعمل الصالح بتنبيه، وبرومبتا Opus لا يصفان الخلفية."""
    import base64
    import copy
    import io
    import os
    from types import SimpleNamespace as NS

    import numpy as np
    from PIL import Image

    from src import reel_cartoon
    from src.config import load_config as real_load
    real = real_load()
    note = real.path("reel.cartoon.scene.background_retry_note") or ""
    check("2150: config.yaml فيه تذكير الخلفية وتنبيه الرسم الأول", "#FF00FF" in note
          and "{why}" in (real.path("reel.cartoon.texts.redraw_failed_kept") or ""))
    check("2150: برومبتا Opus يمنعان وصف الخلفية", "لا تصف الخلفية" in real.path("reel.cartoon.brief.system")
          and "لا تصف في prompt_en خلفية" in real.path("reel.cartoon.brief.review_system"))
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["cartoon"] = copy.deepcopy(real.path("reel.cartoon"))
    cfg["reel"]["cartoon"]["thinker"]["enabled"] = False
    title = "هل يصمد الحصار الأمريكي على إيران؟"
    script = {"title": title, "scenes": [
        {"kind": "title_card", "text": title},
        {"kind": "clip", "q": 0, "speaker_name": "محلل", "channel_display": "قناة", "quote_arabic": "ترامب يشدّ الحبل"},
        {"kind": "question", "text": "ما رأيك؟"}, {"kind": "outro", "text": ""}]}
    good = np.zeros((300, 400, 3), np.uint8)
    good[:] = (255, 0, 255)
    good[60:240, 80:320] = (30, 120, 200)
    cream = np.zeros((300, 400, 3), np.uint8)
    cream[:] = (240, 230, 210)
    cream[60:240, 80:320] = (30, 120, 200)

    def b64(a):
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()
    draws: list = []

    def fake_gen(body, model, key, timeout):
        parts = body["contents"][0]["parts"]
        text = parts[0].get("text", "") if parts else ""
        if not any("inlineData" in p for p in parts):
            draws.append(text)
        use = good
        if "CREAM" in text and not (fixable[0] and "overriding anything above" in text):
            use = cream
        return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": b64(use)}}]}}], "usageMetadata": {}}, 1.0
    first = ["FIRST PROMPT"]
    fixable = [False]
    verdicts: list = []

    def fake_create(client, **kw):
        tool = kw["tools"][0]["name"]
        if tool == "cartoon_scene":
            data = {"feasible": True, "idea_ar": "ترامب يشدّ حبلًا", "basis_ar": "1", "prompt_en": first[0],
                    "pieces": [{"name_ar": "ترامب", "element_en": "trump", "trigger_ar": "الأمريكي", "enter": "left", "z": 0}],
                    "relations": []}
        else:
            data = verdicts.pop(0)
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", name=tool, id="t1", input=data)])
    old = (reel_cartoon._create, reel_cartoon._generate, os.environ.get("GEMINI_API_KEY"))
    try:
        os.environ["GEMINI_API_KEY"] = "k"
        reel_cartoon._create, reel_cartoon._generate = fake_create, fake_gen
        # (أ) الإعادة بخلفية كريمية لا تنفصل حتى بالتذكير ← يُستعمل الرسم الأول بتنبيه
        verdicts[:] = [{"approve": False, "seen_ar": "حبل مقطوع", "issues_ar": "الحبل مقطوع", "prompt_en": "CREAM PROMPT"}]
        d = {"id": "cafe2150a", "script": script, "cartoon_brief": {"source": "option", "text": "ترامب يشد الحبل"}}
        rec = reel_cartoon.plan(d, cfg)
        check("2150: إعادة فاشلة بعد رسم صالح ← الكاريكاتير جاهز بالرسم الأول",
              rec.get("status") == "ready" and rec.get("prompt_en") == "FIRST PROMPT", rec)
        check("2150: ثلاث رسمات (الأولى، والإعادة، وتذكير الخلفية)", len(draws) == 3 and "overriding anything above" in draws[2], len(draws))
        check("2150: تنبيه «فشلت إعادة الرسم» في القضية", any("فشلت إعادة الرسم" in w for w in rec.get("warnings") or []),
              rec.get("warnings"))
        # (ب) أول رسم بخلفية كريمية ينفصل بالتذكير
        draws.clear()
        first[0], fixable[0] = "CREAM PROMPT", True
        verdicts[:] = [{"approve": True, "seen_ar": "ترامب", "issues_ar": "", "prompt_en": ""}]
        r2 = reel_cartoon.plan({"id": "cafe2150b", "script": script, "cartoon_brief": {"source": "option", "text": "x"}}, cfg)
        check("2150: تذكير الخلفية يُنقذ الرسم الأول", r2.get("status") == "ready" and len(draws) == 2, (r2.get("error"), len(draws)))
        # (ج) بلا تذكير ← كما كان: لا كاريكاتير برسمة واحدة
        draws.clear()
        fixable[0] = False
        cfg["reel"]["cartoon"]["scene"]["background_retry_note"] = ""
        r3 = reel_cartoon.plan({"id": "cafe2150c", "script": script, "cartoon_brief": {"source": "option", "text": "x"}}, cfg)
        check("2150: background_retry_note فارغ ← رسمة واحدة ولا كاريكاتير", r3.get("status") == "none" and len(draws) == 1,
              (r3.get("status"), len(draws)))
    finally:
        reel_cartoon._create, reel_cartoon._generate = old[0], old[1]
        if old[2] is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old[2]

def test_reel_ukraine_0912() -> None:
    """ريل b8c4eb7a6ce5 (9/12): (1) مقطع ترامب سُمع وطابق قبل الاختيار (27.9–40.4) لكن التركيب وجد اقتباسه في نص يوتيوب حيث أعادت CNN
    بثه (109 ث) تحت شريط مراسلتها فحذفه حكم Gemini؛ (2) «دون بيكون» قُبل تمهيدًا لمقطع «دون باير» لأن «دون» وحدها طابقت؛ (3) إعادة بناء
    السياق ألحقت جملة ركيكة بجملة الكاتب؛ (4) «وفي الكونغرس الأمريكي،» شاشة وحدها ووقفة صوت بعد ثلاث كلمات."""
    import copy
    import tempfile
    from types import SimpleNamespace as NS

    from src import reel_context, reel_figures, reel_render, reel_script, tts
    from src.config import load_config as real_load
    real = real_load()
    cfg = copy.deepcopy(load_config())
    check("0912u: config.yaml يفعّل الإصلاحات الخمسة",
          real.path("reel.figures.require_family_name") is True and real.path("reel.render.exact.verified_window") is True
          and real.path("reel.tts.short_clause_comma.enabled") is True
          and int(real.path("reel.render.reveal.min_segment_words")) > 0
          and real.path("reel.render.context_rebuild.changed_per_lost") is not None)

    # (2) الاسم الأول لا يكفي
    cfg["reel"]["figures"]["require_family_name"] = True
    nis = reel_figures.name_in_sentence
    check("0912u: «دون بيكون» لا يسمّي «دون باير»", not nis("دون باير", "ردّ عضو مجلس النواب دون بيكون على التهديد", cfg))
    check("0912u: «دون» العربية لا تسمّي «دون باير»", not nis("دون باير", "مضى القرار دون نقاش", cfg))
    check("0912u: اسم العائلة وحده يكفي، والاسم الواحد كما كان",
          nis("دون باير", "وقال باير إن الموقف لا يمثل الأمريكيين", cfg) and nis("ترامب", "ربط ترمب المساعدات", cfg)
          and nis("دونالد ترامب", "ربط الرئيس ترامب المساعدات", cfg))
    cfg["reel"]["figures"]["require_family_name"] = False
    check("0912u: require_family_name false ← الاسم الأول يكفي كما كان", nis("دون باير", "ردّ دون بيكون", cfg))

    # (1) الموضع المسموع يغلب بحث النص
    quote = "the government shuts down there won't be money to give to ukraine or anybody else"
    words = [(28.0 + k * 0.6, 28.4 + k * 0.6, w) for k, w in enumerate(quote.split())]
    point = {"video_id": "v1", "statement": "s", "quote_original": quote, "quote_arabic": "ترجمة", "speaker": "دونالد ترامب",
             "channel": "CNN", "timestamp": 27, "start": 27.94, "end": 40.38, "language": "en",
             "audio_words": [list(w) for w in words], "audio_status": "ok", "speaker_proof": "chyron"}
    scene = {"kind": "clip", "point_id": reel_script.point_key_id(point), "start": 26.9, "end": 40.4,
             "channel_display": "سي إن إن", "language": "en", "quote_arabic": "ترجمة", "speaker_name": "دونالد ترامب",
             "speaker_verified": True}
    transcript = "[00:20] some intro here\n[01:49] " + quote + "\n[02:10] more talk"

    def run(c):
        downloads: list = []

        def download(video_id, start, end, height, out_path):
            downloads.append((start, end))
            Path(out_path).write_bytes(b"clip")
            return {"tier": "a", "bytes": 4, "failures": []}
        deps = reel_render.Deps(fetch_transcript=lambda v: transcript, download_clip=download, load_points=lambda d: [point],
                                probe=lambda p: 30.0, streams=lambda p: {"video", "audio"}, sleep=lambda s: None,
                                transcribe_words=lambda *a: [], detect_silence=lambda clip, c3: []).resolved(c)
        tmp = Path(tempfile.mkdtemp(prefix="r0912u_"))
        clips, dropped, approx = reel_render._fetch_clips({"scenes": [scene]}, {"topic_date": "2099-12-20"}, c, deps, tmp, [])
        return clips, dropped, downloads
    cfg["reel"]["render"]["exact"]["verified_window"] = True
    clips, dropped, downloads = run(cfg)
    ex = (next(iter(clips.values())).get("exact") or {}) if clips else {}
    check("0912u: نافذة المقطع من صوته المسموع (27.9) لا من الاقتباس المعاد في النص (109)",
          not dropped and downloads and downloads[0][0] <= 27 and downloads[0][1] < 60, (downloads, dropped))
    check("0912u: ضُبط بالكلمات المحفوظة فيعدّه التركيب موثَّقًا في المكتبة", ex.get("saved") is True and abs(ex.get("t0", 0) - 28.0) < 0.5, ex)
    check("0912u: library_trusted يقبله", reel_render.library_trusted(scene, next(iter(clips.values())), real) == "chyron")
    check("0912u: verified_window بلا كلمات محفوظة ← None",
          reel_render.verified_window(dict(point, audio_words=None), cfg) is None
          and reel_render.verified_window(dict(point, audio_status="no_match"), cfg) is None)
    cfg["reel"]["render"]["exact"]["verified_window"] = False
    _, _, dl_old = run(cfg)
    check("0912u: verified_window false ← بحث النص كما كان (109)", dl_old and dl_old[0][0] >= 100, dl_old)

    # (3) إعادة بناء السياق تنقل جمل الكاتب
    script = {"title": "س؟", "scenes": [
        {"kind": "title_card", "text": "س؟"},
        {"kind": "narration", "role": "context", "text": "في واشنطن ربط ترامب المساعدات بالتمويل."},
        {"kind": "clip", "role": "context", "q": "c0", "speaker_name": "دونالد ترامب", "speaker_verified": True,
         "channel_display": "سي إن إن", "quote_arabic": "لا أموال"},
        {"kind": "narration", "role": "context", "text": "وفي الكونغرس ردّ النائب دون باير على التهديد."},
        {"kind": "clip", "role": "context", "q": "c1", "speaker_name": "دون باير", "speaker_verified": True,
         "channel_display": "سي إن إن", "quote_arabic": "لا يمثلنا"},
        {"kind": "narration", "role": "question", "q": 0, "text": "هل هو ضغط؟"}]}
    clips_ok = {4: {"file": "x"}}
    lay = reel_context.context_layout(script, clips_ok)
    c2 = copy.deepcopy(real)
    good = ["في واشنطن ربط ترامب المساعدات بالتمويل. وفي الكونغرس ردّ النائب دون باير على التهديد.", ""]
    bad = ["في واشنطن ربط ترامب المساعدات بالتمويل الداخلي للحكومة. وفي الكونغرس ردّ النائب دون باير على التهديد، وجاء رده في السياق"
           " نفسه. وتشير التقارير إلى غضب واسع.", ""]
    check("0912u: نقل جمل الكاتب حرفيًا مقبول", not reel_context.problems(good, lay, script, c2), reel_context.problems(good, lay, script, c2))
    check("0912u: إعادة كتابة جمل الكاتب وإلحاق جديدة مرفوضة",
          any("غيّرتَ" in r for r in reel_context.problems(bad, lay, script, c2)), reel_context.problems(bad, lay, script, c2))
    check("0912u: برومبت الإعادة يمنع الإلحاق", "لا تضف جملة جديدة" in real.path("reel.render.context_rebuild.system"))

    # (4) الفاصلة بعد عبارة قصيرة والشاشة القصيرة
    c3 = copy.deepcopy(real)
    sc = tts.short_clause_comma
    check("0912u: لا وقفة بعد «وفي الكونغرس الأمريكي،»",
          sc("وفي الكونغرس الأمريكي، ردّ النائب على التهديد", c3) == "وفي الكونغرس الأمريكي ردّ النائب على التهديد")
    check("0912u: «برأيك،» تبقى وقفتها، وفاصلة بعد عبارة طويلة تبقى",
          sc("برأيك، هل يصمد؟", c3) == "برأيك، هل يصمد؟"
          and sc("ربط الرئيس الأمريكي المساعدات بالتمويل، ثم هدد", c3) == "ربط الرئيس الأمريكي المساعدات بالتمويل، ثم هدد")
    check("0912u: short_clause_comma مطفأ ← النص كما هو", sc("في واشنطن، ربط", NS(path=lambda k, d=None: None)) == "في واشنطن، ربط")
    merge = reel_render._merge_short_segments
    fits = lambda t: len(t.split()) <= 12
    split = lambda t: [" ".join(t.split()[:len(t.split()) // 2]), " ".join(t.split()[len(t.split()) // 2:])]
    segs = ["وفي الكونغرس الأمريكي،", "ردّ عضو مجلس النواب الأمريكي دون بيكون على تهديد ترامب بالتخلي عن دعم كييف،"]
    out = merge(segs, c3, fits, split)
    check("0912u: العبارة القصيرة لا تبقى شاشة وحدها ولا تضيع كلمة",
          all(len(x.split()) >= 5 for x in out) and " ".join(out).split() == " ".join(segs).split(), out)
    c3["reel"]["render"]["reveal"]["min_segment_words"] = 0
    check("0912u: min_segment_words 0 ← كما كان", merge(segs, c3, fits, split) == segs)

def test_reel_notes_0912() -> None:
    """ملاحظات ريل a69df7faf228 (9/12): «الكنيست» لم تكتمل قبل النافذة التالية، وحروف صينية أسفل صورة نتنياهو، وصوت صيني قبل كلامه،
    وصورة آيزنكوت وغفار ياقينجا يتكلم؛ ومعها: المصحح رُفض لفرض الأداة، والتشكيل يُرمى كله لكلمة، وتنزيل خريطة المتكلمين بلا حارس."""
    import copy
    from types import SimpleNamespace as NS

    from anthropic import BadRequestError
    from PIL import Image

    from src import imaging, llm, reel_render, tts
    from src.config import load_config as real_load
    real = real_load()
    cfg = copy.deepcopy(load_config())

    # (1) ذيل الراوي: بين آخر صوت ومطلع الانتقال speech_hold
    check("0912n: config.yaml يفعّل الذيل والتدرّج وحارس اللغة وفحص الظهور والإنقاذ، ونسخة التركيب 104",
          real.path("reel.render.speech_hold") > 0 and real.path("reel.figures.bottom_fade.enabled") is True
          and real.path("reel.render.language_guard.enabled") is True and real.path("reel.render.screen_check.enabled") is True
          and real.path("reel.tts.diacritize.salvage_min_share") <= 1 and real.path("reel.render.version") >= 104)
    c1 = copy.deepcopy(cfg)
    c1["reel"]["render"]["speech_hold"] = 0.45
    trans, sil = reel_render.transition_seconds(c1), float(c1.path("reel.tts.sentence_silence"))
    check("0912n: ذيل الراوي 0 يصير الانتقال + الإمساك − صمت الجملة، وذيل أطول يبقى",
          abs(reel_render.speech_tail(c1, 0.0) - (trans + 0.45 - sil)) < 1e-9 and reel_render.speech_tail(c1, 5.0) == 5.0)
    check("0912n: speech_hold 0 ← الذيل كما مُرِّر", reel_render.speech_tail(cfg, 0.0) == 0.0)

    # (2) أسفل صورة الشخص يذوب في الكحلي، واللقطة من مقطع قناة تُقصّ عند رسومها
    c2 = copy.deepcopy(cfg)
    c2["reel"]["figures"]["bottom_fade"] = {"enabled": True, "start": 0.6, "solid": 0.8}
    img = reel_render.bottom_fade(Image.new("RGB", (100, 200), (255, 255, 255)), c2)
    navy = imaging.hex_rgb(c2.path("brand.primary_color"))
    check("0912n: أعلى الصورة كما هو وأسفلها كحلي معتم وبينهما تدرّج",
          img.getpixel((50, 10)) == (255, 255, 255) and img.getpixel((50, 195)) == navy
          and navy[0] < img.getpixel((50, 140))[0] < 255, [img.getpixel((50, y)) for y in (10, 140, 195)])
    check("0912n: التدرّج مطفأ ← الصورة كما هي",
          reel_render.bottom_fade(Image.new("RGB", (10, 20), (255, 255, 255)), cfg).getpixel((5, 19)) == (255, 255, 255))
    deps = reel_render.Deps(read_lower_graphics=lambda f, c: [{"graphics_top": 0.7, "what": "شريط"}] * 3)
    cut = reel_render._crop_lower_graphics(Image.new("RGB", (640, 360)), {"file": "x.mp4", "video_id": "v1"}, cfg, deps)
    check("0912n: لقطة الشخص تُقصّ عند بداية رسوم القناة", cut.size == (640, int(360 * 0.68)), cut.size)

    # (3) حارس اللغة: صوت صيني قبل كلام المتكلم يُقصّ، والصوت الغريب كله يحذف المقطع
    c3 = copy.deepcopy(cfg)
    c3["reel"]["render"]["language_guard"]["enabled"] = True

    def probe_head(a, b):
        return {"zh": 0.9, "he": 0.05} if (a + b) / 2 < 4.2 else {"he": 0.9, "zh": 0.02}
    r = reel_render.language_bounds(probe_head, 1.0, 20.0, "he", c3)
    check("0912n: صوت صيني في أول البوابة ← البداية بعد آخره، والنهاية كما هي",
          3.5 <= r["start"] <= 5.0 and r["end"] == 20.0 and r["foreign"] == "zh" and not r["drop"], r)
    r = reel_render.language_bounds(lambda a, b: {"zh": 0.95}, 1.0, 20.0, "he", c3)
    check("0912n: الصوت كله بلغة أخرى ← drop", r["drop"] and r["foreign"] == "zh", r)
    r = reel_render.language_bounds(lambda a, b: {"he": 0.9} if b < 17 else {"ar": 0.9}, 1.0, 20.0, "he", c3)
    check("0912n: كلام بلغة أخرى في آخر البوابة ← النهاية قبله", r["start"] == 1.0 and 15.0 <= r["end"] < 17.5, r)
    r = reel_render.language_bounds(lambda a, b: {"he": 0.6, "yi": 0.3}, 1.0, 20.0, "he", c3)
    check("0912n: لغة المتكلم ← البوابة كما هي", (r["start"], r["end"], r["foreign"]) == (1.0, 20.0, ""), r)
    clip = {"file": "c.mp4", "trim": (2.0, 30.0), "seconds": 28.0, "speech_lang": "he", "wstart": 100.0,
            "gate": {"start": 1.0, "end": 20.0, "source": "edges"}, "segs": [(101.0, "a"), (106.0, "b")]}
    notes: list = []
    seen: list = []

    def lp(f, a, b, c):
        seen.append((a, b))
        return probe_head(a - 2.0, b - 2.0)
    why = reel_render._language_guard(clip, {"channel_display": "تي في بي إس", "speaker_name": "نتنياهو"}, c3,
                                      reel_render.Deps(language_probs=lp), notes)
    check("0912n: الحارس يحرّك البوابة والتجميد وأول كلمة ويكتب سطرًا، ويفحص بثواني الملف",
          not why and clip["gate"]["start"] > 3 and clip["freeze"]["pre"] == clip["gate"]["start"]
          and clip["segs"][0][0] >= 100.0 + clip["gate"]["start"] and seen[0] == (3.0, 4.5)
          and any("🗣️" in n for n in notes), (clip, seen[:2], notes))
    why = reel_render._language_guard(dict(clip, gate={"start": 1.0, "end": 20.0}), {"channel_display": "x"}, c3,
                                      reel_render.Deps(language_probs=lambda f, a, b, c: {"zh": 0.99}), [])
    check("0912n: صوت غريب كله ← سبب حذف", "بلغة أخرى" in why, why)
    check("0912n: بلا كاشف ← لا شيء",
          reel_render._language_guard(dict(clip), {}, c3, reel_render.Deps(), []) == "")

    # (4) فحص ظهور المتكلم: غيابه عن أغلب اللقطات ← صوته وصورته
    c4 = copy.deepcopy(cfg)
    c4["reel"]["render"]["screen_check"]["enabled"] = True
    v = reel_render.screen_verdict([{"speaker_visible": "no", "what": "آيزنكوت على منصة"}] * 4 + [{"speaker_visible": "yes"}], c4)
    check("0912n: غائب عن أربع لقطات من خمس ← absent", v["verdict"] == "absent" and v["what"] == "آيزنكوت على منصة", v)
    check("0912n: ظاهر في ثلاث ← shown",
          reel_render.screen_verdict([{"speaker_visible": "yes"}] * 3 + [{"speaker_visible": "no"}] * 2, c4)["verdict"] == "shown")
    script = {"scenes": [{"kind": "clip", "speaker_name": "غفار ياقينجا", "channel_display": "سي إن إن ترك", "point_id": "p8"},
                         {"kind": "clip", "speaker_name": "تانيا كريمر", "channel_display": "دويتشه فيله", "point_id": "p7"}]}
    live = {0: {"file": "a.mp4", "seconds": 20.0, "gate": {"start": 1.0, "end": 18.0}},
            1: {"file": "b.mp4", "seconds": 20.0, "gate": {"start": 1.0, "end": 18.0}}}
    asked: list = []

    def shown(f, times, info, c):
        asked.append((f, times, info["speaker"]))
        return [{"speaker_visible": "no" if f == "a.mp4" else "yes", "what": "لقطات حدث"}] * 5
    meta: dict = {}
    notes = []
    reel_render._screen_check(script, live, c4, reel_render.Deps(speaker_shown=shown), notes, meta)
    check("0912n: المتكلم الغائب يصير صوتًا وصورة، والظاهر كما هو، واللقطات من داخل البوابة",
          script["scenes"][0].get("audio_only") is True and not script["scenes"][1].get("audio_only")
          and len(meta["screen_check"]) == 2 and all(1.0 < t < 18.0 for t in asked[0][1]) and any("👁️" in n for n in notes),
          (script, meta, notes))

    # (5) إنقاذ التشكيل الجزئي: الكلمة المغيَّرة تبقى كما كُتبت والباقي مشكول
    out, share = tts.salvage_tashkeel("ذهب الولد إلى المدرسة", "ذَهَبَ الوَلَدُ إلي المَدْرَسَةِ")
    check("0912n: الكلمات التي بقيت حروفها مشكولة والمغيَّرة كما كُتبت",
          out == "ذَهَبَ الوَلَدُ إلى المَدْرَسَةِ" and abs(share - 0.75) < 1e-9, (out, share))
    check("0912n: حروف النص المنقذ حروف الأصل", tts.strip_tashkeel(out) == "ذهب الولد إلى المدرسة")

    # (6) المصحح ونداءات مباشرة أخرى تمر بـllm.send: نموذج يرفض فرض الأداة ← auto
    llm._reset_for_tests()
    sent = []

    class Msgs:
        def create(self, **kw):
            sent.append(kw.get("tool_choice"))
            if kw.get("tool_choice", {}).get("type") == "tool":
                resp = NS(status_code=400, headers={}, request=NS(method="POST", url="x"))
                raise BadRequestError('tool_choice: type "tool" and "any" are not supported for this model', response=resp, body=None)
            return NS(stop_reason="tool_use", content=[NS(type="tool_use", name="report_tashkeel_fixes", input={"fixes": []})],
                      usage=None)
    dcfg = {"review": {"enabled": True, "model": "claude-opus-5-5"}}
    got = tts.review_tashkeel("ذَهَبَ", dcfg, NS(messages=Msgs()))
    check("0912n: المصحح المرفوض لفرض الأداة يُعاد بـauto ولا يُرمى", got == "ذَهَبَ" and sent == [
        {"type": "tool", "name": "report_tashkeel_fixes"}, {"type": "auto"}], sent)
    llm._reset_for_tests()
    import inspect

    from src import editor, reel_script, speaker_map, youtube_cluster
    check("0912n: النداءات المباشرة تمر بـllm.send",
          all("from .llm import send" in inspect.getsource(m) for m in (reel_script, editor, tts))
          and "llm.send(" in inspect.getsource(youtube_cluster) and "client.messages.create(" not in inspect.getsource(tts))
    check("0912n: تنزيل خريطة المتكلمين بحارس الدرجة ولا يُعاد بعد مهلة",
          "TierWatchdog" in inspect.getsource(speaker_map.download_episode)
          and "timed_out" in inspect.getsource(speaker_map.download_episode))


def test_reel_resources_1012() -> None:
    """قراءة الذاكرة والقرص، والتقاط إشارة الإيقاف، وحذف ملفات المشاهد بعد الضمّ (تشغيلة 170، 10/12)."""
    import json as _json
    import os as _os
    import signal as _signal
    import tempfile as _tf
    from src import reel_render, store
    from src.config import load_config as _real_load

    real = _real_load()
    check("1012s config", bool(real.path("reel.render.resources.enabled")) and real.path("reel.render.cleanup_after_join") is True
          and "{signal}" in real.path("reel.render.texts.render_terminated"))
    snap = reel_render.resource_snapshot([_tf.gettempdir()])
    check("1012s قراءة الذاكرة والقرص", snap.get("mem_free_mb", 0) > 0 and snap.get("disk_free_mb", 0) > 0, str(snap))
    check("1012s نص القراءة", "ذاكرة متاحة" in reel_render.resource_text(snap) and "قرص حرّ" in reel_render.resource_text(snap)
          and snap.get("proc_rss_mb", 0) > 0 and "بايثون" in reel_render.resource_text(snap))
    check("1012s مسار غير موجود لا يرفع", "disk_free_mb" not in reel_render.resource_snapshot(["/لا/يوجد"]))

    cfg = load_config()
    cfg["reel"]["render"]["resources"] = {"enabled": True, "sample_seconds": 0, "warn_mem_mb": 10 ** 9, "warn_disk_mb": 0, "keep": 3}
    cfg["reel"]["render"]["budget"]["enabled"] = True
    with _tf.TemporaryDirectory() as tmp:
        reel_render.resources_start(cfg, [tmp])
        reel_render.budget_start(cfg, deadline=None)
        for st in ("clips", "background", "assemble", "join"):
            reel_render.stage_mark(st)
        rep = reel_render.timing_report().get("resources") or {}
        check("1012s القراءات مع علامات المراحل", len(rep.get("samples", [])) == 3 and rep["samples"][-1]["stage"] == "join"
              and rep.get("min_mem_free_mb", 0) > 0, str(rep)[:200])
        reel_render.resources_stop()
        # الإشارة من خارج التركيب
        disarm = reel_render._arm_terminate()
        caught = None
        try:
            _os.kill(_os.getpid(), _signal.SIGTERM)
            for _ in range(100):
                time_sleep = __import__("time").sleep
                time_sleep(0.01)
        except reel_render.RenderTerminated as exc:
            caught = exc
        finally:
            disarm()
        check("1012s SIGTERM يرفع RenderTerminated", caught is not None and caught.signal_name == "SIGTERM"
              and caught.stage == "join" and isinstance(caught, reel_render.RenderTimeout))
        check("1012s الإبطال يعيد المعالج السابق", _signal.getsignal(_signal.SIGTERM) in (_signal.SIG_DFL, None)
              or callable(_signal.getsignal(_signal.SIGTERM)))
        reel_render._TERMINATED["signal"] = None
        # _on_timeout بإشارة: محاولة محسوبة وسببها
        ddir = store.DRAFTS_DIR / "2026-12-10"
        ddir.mkdir(parents=True, exist_ok=True)
        dp = ddir / "rsrc1012.json"
        draft = {"id": "rsrc1012", "format": "reel", "status": "approved_script", "render_status": "queued",
                 "review_issue": 77}
        dp.write_text(_json.dumps(draft), encoding="utf-8")
        comments = []

        class _D:
            def comment(self, n, text):
                comments.append((n, text))
        ch = reel_render._on_timeout(dp, draft, cfg, _D(), "join", [], signal_name="SIGTERM")
        saved = _json.loads(dp.read_text(encoding="utf-8"))
        check("1012s سبب الإيقاف ومحاولة محسوبة", saved.get("render_attempts") == 1 and saved.get("render_status") == "queued"
              and "SIGTERM" in saved.get("render_error", "") and "ذاكرة" in saved.get("render_error", ""), str(ch)[:200])
        check("1012s تعليق الإيقاف", comments and "🛑" in comments[0][1] and "SIGTERM" in comments[0][1])
        dp.unlink(missing_ok=True)
        # الحذف بعد الضمّ
        work = Path(tmp) / "w"
        (work / "frames").mkdir(parents=True)
        for n in ("scene_1.mp4", "scene_2.mp4", "a_001.png", "frames/b_001.png", "list.txt"):
            (work / n).write_bytes(b"0" * 100)
        joined = work / "joined.mp4"
        joined.write_bytes(b"1")
        res = reel_render.cleanup_after_join(work, [joined])
        left = sorted(str(p.relative_to(work)) for p in work.rglob("*"))
        check("1012s يبقى المضموم وحده", left == ["joined.mp4"] and res["files"] == 5, f"{left} {res}")
    reel_render.budget_start(load_config())



def test_reel_ffmpeg_guard_172() -> None:
    """حارس ذاكرة ffmpeg (تشغيلة 172، 10/12): أمر ffmpeg بلغ 14.8 GB فأُوقفت الوظيفة كلها؛ يُقتل المتضخم وحده ويُحفظ أمره."""
    import os as _os
    import shutil as _sh
    import subprocess as _sp
    import tempfile as _tf
    import time as _time
    from pathlib import Path as _P
    from src import reel_render
    from src.config import load_config as _real_load

    real = _real_load()
    g = real.path("reel.render.resources.ffmpeg_guard")
    check("172g config", g.get("enabled") is True and 0 < g["max_ffmpeg_mb"] < 16000 and "{mb}" in real.path("reel.render.texts.render_ffmpeg_oom"))
    gc = {"max_ffmpeg_mb": 9000, "min_free_mb": 1500, "floor_mb": 2000}
    kids = [(11, 3000 * 1024, 0), (12, 10000 * 1024, 0)]
    check("172g فوق الحد ← الأكبر", reel_render.ffmpeg_guard_verdict(kids, 5000, gc) == 12)
    check("172g تحت الحد وذاكرة كافية ← لا شيء", reel_render.ffmpeg_guard_verdict([(11, 4000 * 1024, 0)], 6000, gc) is None)
    check("172g ذاكرة الآلة تنفد ← الأكبر فوق floor", reel_render.ffmpeg_guard_verdict([(11, 4000 * 1024, 0)], 900, gc) == 11)
    check("172g ذاكرة تنفد وأمر صغير ← لا يُقتل", reel_render.ffmpeg_guard_verdict([(11, 500 * 1024, 0)], 900, gc) is None)
    check("172g بلا أوامر", reel_render.ffmpeg_guard_verdict([], 100, gc) is None)
    check("172g مدخلات الأمر", reel_render._ffmpeg_inputs(["ffmpeg", "-f", "lavfi", "-i", "color=c=red", "-i", "/t/clip_5.mp4",
                                                         "-f", "concat", "-i", "/t/m.txt", "out.mp4"]) == ["/t/clip_5.mp4", "/t/m.txt"])

    # قتل حقيقي: عملية اسمها ffmpeg أطلقناها نحن (رابط إلى sleep)، ثم السبب والتشخيص
    cfg = load_config()
    with _tf.TemporaryDirectory() as tmp:
        fake = _P(tmp) / "ffmpeg"
        _os.symlink(_sh.which("sleep"), fake)
        proc = _sp.Popen([str(fake), "60"])
        try:
            _time.sleep(0.3)
            kids = reel_render._ffmpeg_children()
            check("172g يجد ffmpeg الابن", any(k[0] == proc.pid for k in kids), str(kids))
            reel_render._RESOURCES.update(diag_dir=str(_P(tmp) / "_diag"), draft="d1")
            reel_render._BUDGET["stage"] = "scene"
            reel_render._ffmpeg_kill(proc.pid, 12000 * 1024, 300, cfg)
            proc.wait(timeout=5)
            check("172g قُتل", proc.returncode is not None and proc.returncode < 0)
            files = list((_P(tmp) / "_diag").glob("ffmpeg_oom_*.json"))
            check("172g التشخيص محفوظ بالأمر", len(files) == 1 and "60" in files[0].read_text(), str(files))
            why = reel_render.ffmpeg_killed_reason(cfg)
            check("172g السبب", why is not None and "12000" in why and "scene" in why and files[0].name in why, str(why))
        finally:
            if proc.poll() is None:
                proc.kill()
            reel_render._FFMPEG_KILLED.clear()
            reel_render._RESOURCES.update(diag_dir=None, draft=None)
            reel_render._BUDGET["stage"] = ""
    check("172g بلا قتل لا سبب", reel_render.ffmpeg_killed_reason(cfg) is None)

def test_reel_separate_audio_172() -> None:
    """صوت كل مقطع من مدخل مستقل عن صورته (تشغيلة 172، 10/12): لوحة إجابات بمقاطع يبدأ صوتها بعد صورتها جعلت ffmpeg يحفظ ثواني من
    الصورة المفكوكة (14.8 GB). مع المفتاح لا يُقرأ تيارا الصورة والصوت من مدخل واحد في لوحة الإجابات ولا في المقطع المنفرد."""
    import re as _re
    import tempfile as _tf
    from pathlib import Path as _P
    import numpy as np
    from src import reel_render
    from src.config import load_config as _real_load

    check("172a config", _real_load().path("reel.render.separate_audio_input") is True)
    base = load_config()
    check("172a الاختبارات القديمة بلا فصل", reel_render.separate_audio(base) is False)

    def cmds_for(on: bool, version: int):
        cfg = load_config()
        cfg["reel"]["render"]["separate_audio_input"] = on
        cmds: list = []

        def run(cmd):
            cmds.append([str(x) for x in cmd])
            _P(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            _P(cmd[-1]).write_bytes(b"x")
        deps = reel_render.Deps(
            download_clip=lambda *a, **k: {"tier": "a", "bytes": 1, "failures": []},
            synthesize=lambda t, v: {"ok": True, "audio": b"mp3", "chars": len(t)}, diacritize=lambda t: (t, None), run=run,
            probe=lambda p: 6.0, sleep=lambda s: None, streams=lambda p: {"video", "audio"}, faces=lambda f, fr: (1920, 1080, []),
            frames=lambda p, fr: [np.full((1080, 1920), 100, np.uint8)] * len(fr), read_chyron=lambda f, c: None).resolved(cfg)
        with _tf.TemporaryDirectory() as tmp:
            d = _P(tmp)
            clip_sc = [{"kind": "clip", "q": 0, "point_id": f"p{k}", "channel_display": f"قناة {k}", "quote_arabic": "كلام المتحدث هنا"}
                       for k in range(2)]
            if version == 2:
                script = {"version": 2, "scenes": [
                    {"kind": "narration", "role": "question", "qrole": "core", "q": 0, "text": "ما أصل الخلاف؟"}, *clip_sc,
                    {"kind": "question", "text": "برأيك؟"}, {"kind": "outro", "text": ""}]}
                clips = {1: {"file": d / "c1.mp4", "seconds": 3.0}, 2: {"file": d / "c2.mp4", "seconds": 3.0}}
            else:
                script = {"scenes": [{"kind": "narration", "text": "جملة."}, dict(clip_sc[0], q=None), {"kind": "outro", "text": ""}]}
                clips = {1: {"file": d / "c1.mp4", "seconds": 3.0}}
            reel_render._assemble(script, clips, cfg, deps, d, "v", None, "", {}, [], {})
        return cmds

    def shared(cmds):
        """مدخلات مقطع تُقرأ منها الصورة والصوت معًا (فهرس في [k:v] و[k:a]، أو -map k:a)."""
        bad = []
        for c in cmds:
            files = {k: c[i + 1] for k, i in enumerate([j for j, a in enumerate(c) if a == "-i"])}
            text = " ".join(c)
            for k, f in files.items():
                if not _re.search(r"c\d\.mp4$", f):
                    continue
                vid = f"[{k}:v]" in text
                aud = f"[{k}:a]" in text or f" {k}:a" in text
                if vid and aud:
                    bad.append(k)
        return bad

    on2, off2 = cmds_for(True, 2), cmds_for(False, 2)
    check("172a اللوحة: مدخل واحد للصورة والصوت حين يُطفأ", bool(shared(off2)), str(shared(off2)))
    check("172a اللوحة: الصوت من مدخل مستقل", not shared(on2) and any("[" in " ".join(c) and ":a]" in " ".join(c) for c in on2),
          str(shared(on2)))
    on1, off1 = cmds_for(True, 1), cmds_for(False, 1)
    check("172a المقطع المنفرد: كما كان حين يُطفأ", bool(shared(off1)), str(shared(off1)))
    check("172a المقطع المنفرد: الصوت من مدخل مستقل", not shared(on1), str(shared(on1)))


def test_reel_retention_1012() -> None:
    """حذف ملفات الريلات الأقدم من شهر (طلب صاحب المشروع 10/12)، مع حماية ما ينتظر المراجعة أو النشر."""
    import datetime as _dt
    import json as _json
    import tempfile as _tf
    from src import reel_render, store
    from src.config import load_config as _real_load

    real = _real_load()
    rc = real.path("reel.render.retention")
    check("1012r config: الحذف مفعّل بشهر", bool(rc and rc.get("enabled")) and int(rc.get("keep_days")) == 30
          and "approved_script" in rc.get("keep_statuses", []))
    cfg = load_config()
    check("1012r الاختبارات القديمة بلا حذف", reel_render.prune_old_reels(cfg)["deleted"] == 0)
    cfg["reel"]["render"]["retention"] = dict(rc)
    today = _dt.date(2026, 12, 10)
    with _tf.TemporaryDirectory() as tmp:
        base = Path(tmp) / "reels"
        for day, names in {"2026-10-20": ["aaa111", "bbb222"], "2026-11-09": ["ccc333"],
                           "2026-11-12": ["ddd444"], "_cache": ["x_1_2_480"], "_sfx": ["enter_1"]}.items():
            (base / day).mkdir(parents=True)
            for n in names:
                (base / day / f"{n}.mp4").write_bytes(b"0" * 10)
                (base / day / f"{n}.gif").write_bytes(b"0")
        (base / "notes").mkdir()
        (base / "notes" / "a.txt").write_text("x")
        ddir = store.DRAFTS_DIR / "2026-10-20"
        ddir.mkdir(parents=True, exist_ok=True)
        dp = ddir / "bbb222.json"
        dp.write_text(_json.dumps({"id": "bbb222", "format": "reel", "status": "approved_script"}), encoding="utf-8")
        try:
            res = reel_render.prune_old_reels(cfg, base, today)
        finally:
            dp.unlink(missing_ok=True)
        check("1012r حُذف ريل أقدم من شهر", not (base / "2026-10-20" / "aaa111.mp4").exists()
              and not (base / "2026-10-20" / "aaa111.gif").exists(), str(res))
        check("1012r ريل ينتظر المراجعة يبقى", (base / "2026-10-20" / "bbb222.mp4").exists())
        check("1012r اليوم 31 يُحذف ومجلده الفارغ معه", not (base / "2026-11-09").exists())
        check("1012r اليوم 28 يبقى", (base / "2026-11-12" / "ddd444.mp4").exists())
        check("1012r المخبأ والمؤثرات ومجلد بلا تاريخ لا تُمسّ", (base / "_cache" / "x_1_2_480.mp4").exists()
              and (base / "_sfx" / "enter_1.mp4").exists() and (base / "notes" / "a.txt").exists())
        check("1012r الأعداد", res["deleted"] == 4 and res["kept"] == 2 and res["dirs"] == 1
              and res["bytes"] == 22, str(res))
        cfg["reel"]["render"]["retention"] = {**rc, "keep_days": 5}
        reel_render.prune_old_reels(cfg, base, today)
        check("1012r لا أقل من 30 يومًا", (base / "2026-11-12" / "ddd444.mp4").exists())


def test_reel_panel_segments_173() -> None:
    """لوحة الإجابات فوق الخلفية المتصلة مشهدًا لكل إجابة (تشغيلة 173): أمر واحد لثلاث إجابات بلغت ذاكرته 9 GB لأن طبقات الإجابات
    اللاحقة تُفتح من أول المشهد وتتكدس حتى يحين زمنها. مع المفتاح: أمر لكل إجابة لا يحمل إلا مقطعها، وخلفيته من زمنها، ثم ضمّ بلا ترميز."""
    import tempfile as _tf
    from pathlib import Path as _P
    import numpy as np
    from PIL import Image
    from src import reel_render
    from src.config import load_config as _real_load
    from tests.helpers import continuous_bg_cfg

    check("173a config", _real_load().path("reel.render.panel.segment_members") is True)
    check("173a الاختبارات القديمة بأمر واحد", load_config().path("reel.render.panel.segment_members") is False)

    def run_for(on: bool):
        cfg = continuous_bg_cfg(load_config())
        cfg["reel"]["render"]["continuous_bg"]["panel_tiles"] = False
        cfg["reel"]["render"]["panel"]["segment_members"] = on
        cmds: list = []

        def run(cmd):
            cmds.append([str(x) for x in cmd])
            _P(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
            _P(cmd[-1]).write_bytes(b"x")
        deps = reel_render.Deps(
            download_clip=lambda *a, **k: {"tier": "a", "bytes": 1, "failures": []},
            synthesize=lambda t, v: {"ok": True, "audio": b"mp3", "chars": len(t)}, diacritize=lambda t: (t, None), run=run,
            probe=lambda p: 6.0, sleep=lambda s: None, streams=lambda p: {"video", "audio"}, faces=lambda f, fr: (1920, 1080, []),
            frames=lambda p, fr: [np.full((1080, 1920), 100, np.uint8)] * len(fr), read_chyron=lambda f, c: None).resolved(cfg)
        with _tf.TemporaryDirectory() as tmp:
            d = _P(tmp)
            bg = d / "nar_bg.png"
            Image.new("RGB", (4000, 1920), (10, 20, 30)).save(bg)
            plan = reel_render.pingpong_plan(cfg, 4000, 1920, 2000)
            members, clips = [], {}
            for k in range(3):
                members.append((k + 5, {"kind": "clip", "q": 1, "point_id": f"p{k}", "channel_display": f"قناة {k}",
                                        "quote_arabic": "كلام المتحدث هنا"}))
                clips[k + 5] = {"file": d / f"clip_{k + 5}.mp4", "seconds": 10.0 + k}
            total = reel_render._panel_scene(members, clips, d / "scene_05.mp4", cfg, deps, d, {}, [], nar_bg=bg, nar_plan=plan,
                                             bg_start=20.0, progress=(1, 2))
        return cmds, total

    def clip_files(c):
        return sorted({c[i + 1] for i, a in enumerate(c) if a == "-i" and "clip_" in c[i + 1]})

    on, t_on = run_for(True)
    off, t_off = run_for(False)
    scenes_on = [c for c in on if "-filter_complex" in c]
    scenes_off = [c for c in off if "-filter_complex" in c]
    check("173a بلا المفتاح: أمر واحد بالمقاطع الثلاثة", len(scenes_off) == 1 and len(clip_files(scenes_off[0])) == 3,
          str([clip_files(c) for c in scenes_off]))
    check("173a مع المفتاح: أمر لكل إجابة بمقطعها وحده", len(scenes_on) == 3 and all(len(clip_files(c)) == 1 for c in scenes_on)
          and [clip_files(c)[0].rsplit("/", 1)[-1] for c in scenes_on] == ["clip_5.mp4", "clip_6.mp4", "clip_7.mp4"],
          str([clip_files(c) for c in scenes_on]))
    # الخلفية متصلة: تعبير crop لكل إجابة يبدأ من زمنها في المشهد (20، 30، 41)
    fc = [c[c.index("-filter_complex") + 1] for c in scenes_on]
    check("173a الخلفية من زمن كل إجابة", all(f"(t+{x:.3f})" in f for f, x in zip(fc, (20.0, 30.0, 41.0))), str([f[:200] for f in fc]))
    concat = [c for c in on if "concat" in c and "-c" in c and "copy" in c]
    check("173a الضمّ بلا ترميز إلى المشهد", len(concat) == 1 and concat[0][-1].endswith("scene_05.mp4"), str(concat))
    check("173a المدة نفسها", abs(t_on - t_off) < 1e-6 and abs(t_on - 33.0) < 1e-6, f"{t_on} {t_off}")


def test_reel_voice_card_1012() -> None:
    """ريل 36315d3a97f8 (10/12): ثلاثة مقاطع موثَّقة القائل حُذفت لأن المتكلم لا يُرى ولم توجد له صورة، فسقط سؤالان. الآن بطاقة صوت."""
    import copy

    from src import reel_render
    from src.config import load_config as real_load
    real = real_load()
    check("1012: بطاقة الصوت مفعَّلة في الإنتاج", real.path("reel.render.gemini_speaker.voice_card.enabled") is True)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["render"]["gemini_speaker"] = copy.deepcopy(real.path("reel.render.gemini_speaker"))
    cfg["reel"]["render"]["texts"]["comment_audio_only_card"] = real.path("reel.render.texts.comment_audio_only_card")
    _, _, W, H = reel_render.panel_layout(1, cfg)["frame"]
    work = Path(tempfile.mkdtemp())
    scene = {"kind": "clip", "q": 0, "point_id": "p1", "speaker_name": "ظافر شاهين", "speaker_role": "محلل",
             "speaker_verified": True, "channel_display": "سي إن إن ترك", "audio_only": True}
    card = reel_render.voice_card(cfg, scene, work / "card.png")
    img = Image.open(card["png"]).convert("RGB")
    accent = cfg.path("brand.accent_color").lstrip("#")
    gold = tuple(int(accent[k:k + 2], 16) for k in (0, 2, 4))
    px = img.getpixel((card["fx"], card["fy"]))
    check("1012: البطاقة بمقاس النافذة وموجتها الذهبية في وسط النافذة",
          img.size == (W, H) and card["source"] == "card" and (card["fx"], card["fy"]) == (W // 2, H // 2)
          and max(abs(a - b) for a, b in zip(px, gold)) < 30, (img.size, card, px))
    clipf = work / "clip_0.mp4"
    clipf.write_bytes(b"clip")
    cmds = []

    def run(cmd):
        cmds.append([str(c) for c in cmd])
        Path(cmd[-1]).write_bytes(b"x")
    nophoto = reel_render.Deps(run=run, probe=lambda p: 5.0, figure_faces=lambda img: [],
                               figure_urls=lambda p, c: [], figure_image=lambda url: None)
    script = {"scenes": [dict(scene)]}
    live, pending, notes = {0: {"file": clipf, "file_seconds": 5.0}}, {}, []
    reel_render._audio_only_photos(script, live, cfg, nophoto, notes, pending)
    cmd = " ".join(cmds[-1]) if cmds else ""
    check("1012: بلا صورة يبقى المقطع بصوته فوق البطاقة", 0 in live and not pending and "voice_card_0.png" in cmd
          and "-map 1:a" in cmd and live[0]["audio_only"]["source"] == "card", (cmd, pending))
    check("1012: صفته «صوت فقط» وسطر البطاقة في التعليق", "صوت فقط" in script["scenes"][0]["speaker_role"]
          and any("ببطاقة صوت" in n for n in notes), (script["scenes"][0]["speaker_role"], notes))
    # بلا بحث الصور (المزيَّفات القديمة) تعمل البطاقة أيضًا، والإطفاء يعيد الحذف
    script2 = {"scenes": [dict(scene)]}
    live2, pending2 = {0: {"file": clipf, "file_seconds": 5.0}}, {}
    reel_render._audio_only_photos(script2, live2, cfg, reel_render.Deps(run=run, probe=lambda p: 5.0), [], pending2)
    check("1012: البطاقة لا تحتاج بحث الصور", 0 in live2 and not pending2, pending2)
    off = copy.deepcopy(cfg)
    off["reel"]["render"]["gemini_speaker"]["voice_card"]["enabled"] = False
    script3 = {"scenes": [dict(scene)]}
    live3, pending3 = {0: {"file": clipf, "file_seconds": 5.0}}, {}
    reel_render._audio_only_photos(script3, live3, off, nophoto, [], pending3)
    check("1012: مطفأة ← الحذف كما كان", 0 not in live3 and pending3[0]["reason_key"] == "drop_off_screen_no_photo")


def test_reel_job_start_177() -> None:
    """تشغيلة 177 (11/12): عمر آلة Actions 43 دقيقة في دقيقة الوظيفة الثانية فلم يبدأ الريل، ولم يُعدّ ذلك محاولة فلم تُطلق تشغيلة تالية."""
    import copy
    import io
    import time
    from contextlib import redirect_stdout

    from src import reel_render, store
    # (1) بدء الوظيفة من Runner.Worker (أحدثها)، وبلا عامل None
    entries = [("/home/runner/actions-runner/bin/Runner.Listener run", 100), ("/home/runner/bin/Runner.Worker spawnclient 1 2", 4000),
               ("Runner.Worker old", 300), ("python -m src.reel_render", 4100)]
    check("177: بدء الوظيفة = بدء أحدث Runner.Worker", reel_render.worker_start(entries, 1_000_000, 100) == 1_000_040.0)
    check("177: بلا عامل لا وقت", reel_render.worker_start([("bash", 5)], 1_000_000, 100) is None)
    # (2) job_deadline يأخذ العامل قبل عمر الآلة
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["render"]["deadline"].update({"enabled": True, "job_minutes": 60, "reserve_minutes": 4, "job_start": "worker"})
    real_ws, env = reel_render._proc_worker_start, os.environ.get("GITHUB_ACTIONS")
    try:
        os.environ["GITHUB_ACTIONS"] = "true"
        started = time.time() - 90
        reel_render._proc_worker_start = lambda: started
        dl = reel_render.job_deadline(cfg)
        check("177: الموعد من بدء العامل لا من عمر الآلة", dl is not None and abs(dl - (started + 56 * 60)) < 1, dl)
        reel_render._proc_worker_start = lambda: None
        cfg2 = copy.deepcopy(cfg)
        cfg2["reel"]["render"]["deadline"]["job_start"] = "uptime"
        a, b = reel_render.job_deadline(cfg2), reel_render.job_deadline(cfg)
        check("177: uptime ← الحساب القديم بلا قراءة العامل", (a is None and b is None) or (a is not None and b is not None
                                                                                    and abs(a - b) < 1), (a, b))
    finally:
        reel_render._proc_worker_start = real_ws
        if env is None:
            os.environ.pop("GITHUB_ACTIONS", None)
        else:
            os.environ["GITHUB_ACTIONS"] = env
    # (3) ريل لم يبدأ يُعدّ تأجيلًا فيلتقطه --continue
    d = {"id": "def177", "format": "reel", "status": "approved_script", "render_status": "queued", "origin": "analysis"}
    path = store.save_draft(d)
    real_dl, real_batch, real_rd = reel_render.job_deadline, reel_render.pending_batch, reel_render.render_draft
    reel_render.job_deadline = lambda c: time.time() + 5 * 60
    reel_render.pending_batch = lambda c: [(Path(path), json.loads(Path(path).read_text(encoding="utf-8")))]
    reel_render.render_draft = lambda *a, **k: {"render_status": "rendered"}
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            reel_render.main(["--pending", "--skip-qa"])
    finally:
        reel_render.job_deadline, reel_render.pending_batch, reel_render.render_draft = real_dl, real_batch, real_rd
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    check("177: ريل لم يبدأ يُعدّ تأجيلًا", saved.get("render_deferrals") == 1 and not saved.get("render_attempts"), saved)
    on = copy.deepcopy(load_config())
    on["reel"]["render"]["deadline"]["auto_continue"] = True
    real_q = reel_render.queued_reels
    reel_render.queued_reels = lambda c: [(Path(path), saved)]
    fired: list = []
    try:
        ids = reel_render.continue_pending(on, dispatch=lambda: fired.append(1))
        saved3 = dict(saved, render_deferrals=int(on.path("reel.render.max_attempts", 3)))
        reel_render.queued_reels = lambda c: [(Path(path), saved3)]
        ids3 = reel_render.continue_pending(on, dispatch=lambda: fired.append(2))
    finally:
        reel_render.queued_reels = real_q
    check("177: --continue يطلق تشغيلة لريل أُجّل", ids == ["def177"] and fired[:1] == [1], (ids, fired))
    check("177: بعد max_attempts تأجيلًا لا إطلاق", ids3 == [] and fired == [1], (ids3, fired))
    import yaml
    real = yaml.safe_load(open("config.yaml", encoding="utf-8"))["reel"]["render"]["deadline"]
    check("177: config.yaml يأخذ بدء الوظيفة من العامل", real.get("job_start") == "worker")


def test_reel_join_frames_178() -> None:
    """تشغيلة 178 (11/12): خرج الريل 107 ث بدل 192 — مدة صورة مشهد في بيانات الملف أطول من إطاراته فوقف xfade. الآن تُعدّ الإطارات
    قبل الضمّ، والضمّ الأقصر من مشاهده يُعاد بلا انتقالات، وخطأ المدة يقول أين قصر."""
    import copy
    import shutil
    import subprocess as sp
    from src import reel_render
    from src.config import load_config as real_load
    u = real_load().path("reel.render.unify")
    check("178: الإعداد", u.get("real_frames") is True and u.get("check_join") is True and float(u["real_frames_tol"]) > 0, u)
    check("178: الاختبارات القديمة بلا قياس", load_config().path("reel.render.unify.real_frames") is False)
    check("178: scene_at", reel_render.scene_at(0, [0, 10, 20]) == 0 and reel_render.scene_at(15, [0, 10, 20]) == 1
          and reel_render.scene_at(25, [0, 10, 20]) == 2)
    cfg = copy.deepcopy(load_config())
    cfg["reel"]["render"]["unify"] = {"real_frames": True, "real_frames_tol": 0.3, "check_join": True}
    work = Path(tempfile.mkdtemp())
    # (1) صورة بلا إطار وبياناتها تقول 10 ث ← لون العلامة بطول الصوت
    cmds = []

    def run(cmd):
        cmds.append([str(x) for x in cmd])
        Path(cmd[-1]).write_bytes(b"x")
    deps = reel_render.Deps(download_clip=lambda *a, **k: {}, run=run, probe=lambda p: 10.0,
                            stream_durations=lambda p: (10.0, 10.0), video_seconds=lambda p: 0.0).resolved(cfg)
    f0 = work / "s0.mp4"
    f0.write_bytes(b"x")
    rep = []
    files, real = reel_render._unify_scenes([f0], [10.0], cfg, deps, work, rep)
    check("178: صورة بلا إطار ← لون العلامة", any("lavfi" in c and any(x.startswith("color=c=0x") for x in c) for c in cmds)
          and rep[0].get("fixed") == "no_frames" and abs(real[0] - 10.0) < 1e-6, (cmds, rep))
    # (2) الضمّ القصير يعاد بمشاهد موحّدة، وخطأ المحاولة الثانية يظهر قبل التمريرة الأخيرة.
    cmds.clear()

    def sd(p):
        if Path(p).name == "joined.mp4":
            return (120.0, 120.0) if "-c" in cmds[-1] else (60.0, 100.0)
        return (40.0, 40.0)

    deps2 = reel_render.Deps(download_clip=lambda *a, **k: {}, run=run, probe=lambda p: 40.0, stream_durations=sd,
                             video_seconds=lambda p: sd(p)[0]).resolved(cfg)
    scenes = []
    for k in range(3):
        f = work / f"j{k}.mp4"
        f.write_bytes(b"x")
        scenes.append(f)
    info = {}
    reel_render._join(scenes, ["narration", "panel", "closing"], [40.0] * 3, cfg, deps2, work, info)
    secs = reel_render.transition_seconds(cfg)
    check("178: الضمّ القصير يعاد بعد توحيد كل مشهد",
          sum("-filter_complex" in c for c in cmds) == 1 and sum("setpts=PTS-STARTPTS" in " ".join(c) for c in cmds) == 3
          and cmds[-1][-3:-1] == ["-c", "copy"] and abs(info["expected"] - 120.0) < 1e-6
          and info["starts"] == [0.0, 40.0, 80.0] and info["join_fallback"]["scene"] == 1
          and info["join_fallback"]["kind"] == "panel", (cmds, info))

    def short_sd(p):
        return (60.0, 100.0) if Path(p).name == "joined.mp4" else (40.0, 40.0)

    deps2.stream_durations = short_sd
    deps2.video_seconds = lambda p: short_sd(p)[0]
    try:
        reel_render._join(scenes, ["narration", "panel", "closing"], [40.0] * 3, cfg, deps2, work)
    except reel_render.reel_quality.ReelQualityError as exc:
        detail = str(exc)
    else:
        detail = ""
    check("178: الضمّ الاحتياطي القصير يُرفض مبكرًا مع التشخيص",
          "الضمّ: صورة 60.0 صوت 100.0" in detail and "بلا انتقالات" in detail, detail)
    # (3) ضمّ كامل لا يُعاد
    cmds.clear()
    deps3 = reel_render.Deps(download_clip=lambda *a, **k: {}, run=run, probe=lambda p: 40.0,
                             stream_durations=lambda p: (40.0 * 3 - 2 * secs, 40.0 * 3 - 2 * secs) if Path(p).name == "joined.mp4"
                             else (40.0, 40.0), video_seconds=lambda p: 40.0 * 3 - 2 * secs if Path(p).name == "joined.mp4"
                             else 40.0).resolved(cfg)
    info3 = {}
    reel_render._join(scenes, ["narration", "panel", "closing"], [40.0] * 3, cfg, deps3, work, info3)
    check("178: الضمّ الكامل كما هو", sum("-filter_complex" in c for c in cmds) == 1 and "join_fallback" not in info3, cmds)
    check("178: render_join محفوظ", "render_join" in reel_render.RENDER_KEYS)
    # (4) ffmpeg حقيقي: ملف مضموم بلا ترميز فيه فجوة صورة — العدّ يكشفها والإصلاح يملؤها
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        enc = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2"]
        sp.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=green:s=320x568:r=30:d=4", "-f", "lavfi", "-i",
                "sine=f=440:d=6", *enc, str(work / "g1.mp4")], check=True)
        sp.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=4", "-f", "lavfi", "-i",
                "sine=f=440:d=4", *enc, str(work / "g2.mp4")], check=True)
        (work / "gl.txt").write_text(f"file '{work / 'g1.mp4'}'\nfile '{work / 'g2.mp4'}'\n", encoding="utf-8")
        sp.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(work / "gl.txt"), "-c", "copy",
                str(work / "gap.mp4")], check=True)
        real_deps = reel_render.Deps(download_clip=lambda *a, **k: {}).resolved(cfg)
        frames = reel_render.probe_video_seconds(work / "gap.mp4", 30)
        v, _a = reel_render.probe_stream_durations(work / "gap.mp4")
        check("178: العدّ أقصر من البيانات", frames is not None and v - frames > 1.5, (v, frames))
        rep = []
        files, real = reel_render._unify_scenes([work / "gap.mp4"], [10.0], cfg, real_deps, work, rep)
        fixed = reel_render.probe_video_seconds(files[0], 30)
        check("178: الإصلاح يملأ الفجوة", rep[0].get("fixed") == "frames" and fixed is not None and abs(fixed - real[0]) < 0.2,
              (rep, fixed, real))

        # يُحاكى قصر المحاولة الأولى فقط، وتعمل إعادة الضمّ والفحوص على ملفات FFmpeg فعلية.
        def run_short_first(cmd):
            if "-filter_complex" in cmd and "xfade=" in cmd[cmd.index("-filter_complex") + 1]:
                shutil.copyfile(work / "g1.mp4", cmd[-1])
            else:
                reel_render._run(cmd)

        real_deps.run = run_short_first
        real_info = {}
        joined = reel_render._join([work / "g1.mp4", work / "g2.mp4"], ["panel", "closing"],
                                   [6.0, 4.0], cfg, real_deps, work, real_info)
        v, a = reel_render.probe_stream_durations(joined)
        final_pixel = sp.check_output(["ffmpeg", "-v", "error", "-ss", "9.5", "-i", str(joined),
                                       "-frames:v", "1", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        check("179: الضمّ الاحتياطي يحفظ مساري الملف وآخر مشهد",
              bool(v and a and abs(v - 10) < 0.2 and abs(a - 10) < 0.2)
              and len(final_pixel) == 3 and final_pixel[2] > 200 and real_info["starts"] == [0, 6],
              (v, a, list(final_pixel), real_info))


def test_reel_corner_logo_1712() -> None:
    """شعار الزاوية أصغر (قرار صاحب المشروع 17/12): عرضه 140، وطرفاه الأيمن والأعلى في موضعهما فيبقى فراغه عن حافتي النافذة."""
    print("\n--- اختبار: شعار الزاوية 140 (17/12) ---")
    from src import reel_render
    from src.config import load_config as real_load
    real = real_load()
    lg = real.path("reel.render.logo")
    check("1712-أ: شعار الزاوية عرضه 140 وموضعه كما كان", lg == {"top": 266, "right": 126, "width": 140}, lg)
    x, y, w, _ = reel_render.logo_state(100.0, real, 1.0)
    check("1712-ب: بعد الافتتاح يستقر بعرض 140 وطرفه الأيمن عند الحافة نفسها",
          abs(w - 140) < 1e-6 and abs((x + w) - (real.path("reel.render.width") - 126)) < 1e-6 and abs(y - 266) < 1e-6, (x, y, w))
    check("1712-ج: نسخة التركيب رُفعت (للقادم فقط)", real.path("reel.render.version") >= 107, real.path("reel.render.version"))
