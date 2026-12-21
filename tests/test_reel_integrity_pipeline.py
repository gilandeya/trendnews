from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src import (publish, reel_decision, reel_graphic, reel_quality, reel_render, reel_revision,
                 reel_script, review, store)
from src.config import load_config


class IntegrityPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.bite = dict(bite_id="a", video_id="v", summary_ar="زيارة", speaker="ضيف")
        self.pid = reel_script.point_key_id(dict(video_id="v", statement="زيارة"))
        self.en = dict(kind="clip", point_id=self.pid, video_published="2026-12-20T21:00:00Z", language="en", library_audited=True,
                       quote_original="He doesn't not want to be here.", quote_arabic="لا يريد أن يكون هنا.")
        self.ar = dict(kind="clip", point_id="other", library_audited=True, language="ar",
                       quote_original="ربما يكون رئيس حكومة", quote_arabic="هو رئيس الحكومة")
        self.d = dict(editorial_date="2026-12-21", id="draft", status="pending", meta_topic_id="news",
                      decision_pass=1, revision_checked=True, translation_reviewed=[self.pid],
                      review_issue=22, script_status="ready", script=dict(version=2, title="ما أهمية اللقاء؟",
                      scenes=[dict(kind="title_card", text="ما أهمية اللقاء؟"), self.en]))

    def test_cached_translation_cannot_override_evidence(self):
        self.assertTrue(reel_decision.needs_domain_review(self.d))
        with (patch.object(store, "load_draft", return_value=("path", self.d)),
              patch.object(store, "update_draft") as save, patch.object(review, "comment"),
              patch("src.reel_recovery.request", return_value="requested") as request):
            self.assertEqual(publish.approve_reel_scripts(22, ["draft"], "", self.cfg), ["draft"])
            request.assert_called_once()
            save.assert_not_called()
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "نفي مزدوج"):
            reel_render._render(None, self.d, self.cfg, None, None, None, [], [])

    def test_only_risky_caption_rechecked_then_alternative_before_writer(self):
        draft = dict(editorial_date="2026-12-21", meta_topic_id="news")
        builder = Mock()
        audit = dict(point_id=self.pid, speaker_said_it="yes", faithful=True, complete=None)
        with (patch.object(reel_script, "valid_clips", return_value=[self.en, self.ar]),
              patch.object(reel_script, "audit_clips", return_value=[audit]) as check):
            result = reel_script._write_for_draft(draft, dict(auto_editorial=True), [], "", [], self.cfg,
                                                  builder=builder)
        self.assertEqual(check.call_args.args[0], [self.en])
        self.assertEqual(result["status"], "blocked")
        builder.assert_not_called()
        alternate = dict(self.bite, bite_id="b", summary_ar="العودة")
        pool = dict(bites=[self.bite, alternate])
        before = deepcopy(pool)
        self.assertEqual(reel_decision.retry_material(pool, draft)["bites"], [alternate])
        self.assertEqual(pool, before)

    def test_repair_narrow_closing_after_question_merge(self):
        title = "ما الذي يريده غادي آيزنكوت فعلاً من لقائه بترامب؟"
        quote = "يريد أن ينال الشرعية الداخلية"
        self.d.update(event="لقاء آيزنكوت مع ترامب", script=dict(version=2, title=title, hook_quote=quote, scenes=[
            dict(kind="title_card", text=title, hook_q=0),
            dict(kind="narration", role="context", text="يتوجه إلى واشنطن في لقاء خاطف."),
            dict(kind="clip", q=0, quote_arabic=quote),
            dict(kind="narration", role="question", text="لماذا اختصر الزيارة إلى لقاء خاطف؟"),
            dict(kind="clip", q=1, quote_arabic="يعود إلى بلاده بعد اللقاء"),
            dict(kind="question", text="ما الذي يحسمه اللقاء الخاطف؟")]))
        self.assertIn(6, reel_revision.flags(self.d))
        with self.assertRaisesRegex(reel_revision.RevisionStop, "محصورًا"):
            reel_revision._apply(self.d, [dict(n=6, text="ما معنى اللقاء الخاطف؟")], {6}, self.cfg)
        self.d["script"]["scenes"][-1]["text"] = "كيف يؤثر اللقاء على مكانته في بلاده؟"
        self.assertNotIn(6, reel_revision.flags(self.d))
        with TemporaryDirectory() as folder, patch.object(store, "draft_dir", return_value=Path(folder)):
            graphic = reel_graphic.fallback(self.d, self.cfg, {})
            self.assertEqual([p["name_ar"] for p in graphic["pieces"]], ["حوار", "وقت الزيارة"])

    def test_old_automatic_hook_is_rechecked_but_not_manual_choice(self):
        draft = dict(script=dict(title="كيف جرى اللقاء؟"), hook_video=dict(
            source="auto", video_id="v", title="إرسال قنابل", impact=3, render_version=99999))
        with patch.object(store, "update_draft") as save:
            reel_render._drop_stale_auto_hook(None, draft)
            self.assertNotIn("hook_video", draft)
            draft["hook_video"] = dict(video_id="v", title="إرسال قنابل")
            reel_render._drop_stale_auto_hook(None, draft)
            self.assertIn("hook_video", draft)
            save.assert_called_once()

    def test_render_rejects_span_that_reverses_checked_translation(self):
        deps = Mock(transcript_lang=Mock(return_value="en"),
                    pick_span=Mock(return_value=dict(display_text="لا يريد أن يكون هنا.")))
        segs = [(0., self.en["quote_original"])]
        with patch("src.reel_clips.check_span", return_value=(dict(start_line=0, end_line=0), "")):
            result = reel_render._decide_span(dict(self.en, quote_arabic="يريد أن يكون هنا."), {}, segs,
                                              dict(first=0, last=0), (0, 10), self.cfg, deps)
        self.assertEqual(result["action"], "fallback")
        self.assertIn("نفي مزدوج", result["rec"]["reason"])

    def test_verified_fix_reaches_writer_and_retains_uncertainty(self):
        draft = dict(editorial_date="2026-12-21", meta_topic_id="news")
        fixed = "يريد أن يكون هنا."
        audit = dict(point_id=self.pid, speaker_said_it="unsure", faithful=False,
                     quote_arabic_fixed=fixed, complete=None)
        builder = Mock(return_value=(None, "وقف اختبار"))
        with (patch.object(reel_script, "valid_clips", return_value=[self.en, self.ar]),
              patch.object(reel_script, "audit_clips", return_value=[audit]),
              patch("src.reel_identity.identify", side_effect=lambda d, v, *args: v),
              patch.object(reel_script, "next_narrator_pair", return_value=[dict(gender="male")])):
            reel_script._write_for_draft(draft, dict(auto_editorial=True), [], "", [], self.cfg, builder=builder)
        clips = builder.call_args.args[0]
        self.assertEqual([c["quote_arabic"] for c in clips], [fixed, self.ar["quote_original"]])
        self.assertNotEqual(self.ar["quote_arabic"], clips[1]["quote_arabic"])

    def test_explicit_panel_intro_keeps_delivery_clock(self):
        cfg = deepcopy(self.cfg)
        cfg["reel"]["render"]["continuous_bg"]["panel_tiles"] = True
        self.assertFalse(reel_render._tile_intro(1, cfg))
        self.assertTrue(reel_render._tile_intro(2, cfg))
        intro = reel_script.panel_intro(cfg)
        clips = {i: dict(seconds=4.) for i in (1, 2)}
        reel_render.reel_sequence.assign([(1, {}), (2, {})], clips, 3, intro)
        self.assertEqual(clips[2]["delivery_slot"], (3, intro + 4.))
