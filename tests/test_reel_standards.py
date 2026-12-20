from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest
from unittest.mock import patch

from src import reel_board, reel_cartoon, reel_decision, reel_script, reel_standards as checks
from src.config import load_config


class EditorialStandards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        output = patch("src.store.draft_dir", return_value=Path(folder.name))
        output.start()
        self.addCleanup(output.stop)
        self.title = "هل يدفع أنصاره إلى الشارع لتفادي محاكمته؟"
        self.clip = dict(kind="clip", q=0, point_id="a", start=1, end=15, language="tr",
                         video_published="2026-12-18T18:00:05Z", library_audited=True,
                         quote_original="Yarın muhtemelen hedef göstereceği kanaatindeyim",
                         quote_arabic="على الأرجح سيوجه تحريضًا مباشرًا ضد غادي آيزنكوت")
        self.draft = dict(editorial_date="2026-12-19", id="draft", status="pending",
                          script_status="ready", decision_pass=1, revision_checked=True,
                          meta_topic_id="news", review_issue=22, script=dict(version=2, title=self.title,
                          scenes=[dict(kind="title_card", text=self.title), self.clip]))

    def test_recovery_before_render(self):
        from src import publish, review, store
        with (patch.object(store, "load_draft", return_value=("path", self.draft)),
              patch.object(store, "update_draft") as save, patch.object(review, "comment"),
              patch("src.reel_recovery.request", return_value="requested") as request):
            self.assertEqual(publish.approve_reel_scripts(22, ["draft"], "", self.cfg), ["draft"])
            request.assert_called_once()
            save.assert_not_called()

    def test_evidence_and_review(self):
        script = self.draft["script"]
        self.assertTrue(checks.unsupported_purpose(script))
        self.clip["quote_arabic"] = "قد يدفع أنصاره إلى الشارع لتفادي محاكمته"
        self.assertFalse(checks.unsupported_purpose(script))
        self.assertFalse(reel_decision.needs_domain_review(self.draft))
        self.draft["hook_cartoon"] = dict(status="ready", idea_ar="زعيم يحمل مطرقة قضائية")
        self.assertTrue(reel_decision.needs_domain_review(self.draft))
        self.draft["hook_cartoon"]["status"] = "none"
        self.assertFalse(reel_decision.needs_domain_review(self.draft))

    def test_historical_comparison(self):
        self.assertTrue(checks.violent_analogy("هل يكرر المسؤول سيناريو اغتيال زعيم سابق؟"))
        self.assertFalse(checks.violent_analogy("لماذا يستحضر المحلل ذكرى اغتيال زعيم سابق؟"))

    @patch.dict(os.environ, GEMINI_API_KEY="fake")
    def test_automatic_option_can_retry_but_preserve_manual_brief(self):
        for source in ("option", "comment"):
            self.draft["cartoon_brief"] = dict(source=source, text="فكرة")
            with (patch.object(reel_cartoon, "brief_concept", return_value=(dict(idea_ar="مطرقة القاضي"), "")),
                  patch.object(reel_cartoon, "scene_concept", return_value=(None, "لا بديل")) as retry,
                  patch.object(reel_cartoon, "draw_thinker")):
                reel_cartoon.plan(self.draft, self.cfg)
                self.assertEqual(retry.call_count, int(source == "option"))

    def test_uncertainty(self):
        self.assertTrue(checks.translation_risk(self.clip))
        self.clip["quote_arabic"] = "سيستهدف خصمه"
        self.assertTrue(checks.translation_risk(self.clip))
        self.clip["quote_arabic"] = "ربما يستهدف خصمه"
        self.assertFalse(checks.translation_risk(self.clip))

    def audit(self, rows):
        clean = dict(self.clip, point_id="b", quote_arabic="قد يستهدف خصمه")
        with (patch.object(reel_script, "valid_clips", return_value=[clean, self.clip]),
              patch.object(reel_script, "audit_clips", return_value=rows) as audit,
              patch("src.reel_identity.identify", side_effect=lambda d, valid, *args: valid),
              patch.object(reel_script, "next_narrator_pair", return_value=[dict(gender="male")])):
            result = reel_script._write_for_draft(self.draft, dict(auto_editorial=True), [], "", [], self.cfg,
                                                 builder=lambda valid, *_: (None, valid[-1]["quote_arabic"]))
            self.assertEqual(audit.call_args.args[0], [self.clip])
            return result["reason"]

    def test_translation_only_audit(self):
        fixed = "قد يستهدف غادي أيزنكوت في التجمع غدا"
        self.assertEqual(self.audit([dict(point_id="a", speaker_said_it="no", complete="no",
                                          faithful=False, quote_arabic_fixed=fixed)]), fixed)
        self.assertEqual(self.draft["quote_retranslated"], ["a"])
        self.assertIn("تحريض", self.clip["quote_arabic"])

    def test_missing_result_blocks(self):
        self.assertIn("لم يكتمل", self.audit([]))

    def test_diversity_after_eligibility(self):
        channels = ["CNN Türk", "Habertürk", "BBC News"]
        texts = ["وقعت احتجاجات واسعة", "القضاء ينتظر قرارا", "المجلس يدرس الخيارات المتاحة"]
        bites = [dict(bite_id=str(i), speaker=str(i), type="opinion", start=1, end=11+i,
                      text_ar=texts[i], heard=True, channel=c) for i, c in enumerate(channels)]
        self.assertIn("بلد واحد", checks.scope(bites[:2], self.cfg))
        self.assertFalse(checks.scope(bites, self.cfg))
        priv = dict(titles=["ما تداعيات القرار؟"], bites=bites, questions=[dict(text="ما تداعيات القرار؟",
                    answers=[dict(bite_id=b["bite_id"], supports=[1]) for b in bites])])
        for heard in (True, False):
            bites[2]["heard"] = heard
            result, error = reel_board.choose(dict(auto_editorial=True, title="القرار"), priv, self.cfg)
            self.assertFalse(error)
            self.assertEqual("2" in result["answers"][1], heard)

    @patch.dict(os.environ, GEMINI_API_KEY="fake")
    def test_retry_before_drawing(self):
        with patch.object(reel_cartoon, "scene_concept",
                          side_effect=[(dict(prompt_en="politician holding a gavel"), ""), (None, "لا بديل")]) as plans, \
                patch.object(reel_cartoon, "_draw_read") as draw, patch.object(reel_cartoon, "draw_thinker"):
            result = reel_cartoon.plan(self.draft, self.cfg)
        self.assertTrue(result["neutral_retry"])
        self.assertEqual(plans.call_count, 2)
        draw.assert_not_called()

    def test_quote_and_spelling(self):
        self.assertTrue(checks.biased_quote("تتعلق الجماهير بالأوهام"))
        self.assertFalse(checks.biased_quote("تستطيع الجماهير إسماع صوتها"))
        self.draft["name_corrections"] = [{"from": "غادي آيزنكوت", "to": "غادي أيزنكوت", "sources": ["source"]}]
        self.draft["script"]["title"] = "ماذا عن آيزنكوت؟"
        checks.normalize_spelling(self.draft)
        self.assertIn("أيزنكوت", self.draft["script"]["title"])
        self.assertIn("آيزنكوت", self.clip["quote_arabic"])
