import unittest
from unittest.mock import patch

from src import reel_cartoon, reel_quote, reel_script, review, stages, youtube_publish
from src.config import load_config


class UnifiedReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.draft = {
            "id": "abc", "title": "موضوع", "format": "reel", "origin": "analysis",
            "tier": 3, "agreement": "", "editorial_date": "2026-12-13",
            "headlines": ["أ", "ب"], "headline_selected": 1, "script_status": "ready",
            "script": {"version": 2, "title": "سؤال الافتتاح؟", "narrator": "female", "scenes": [
                {"kind": "title_card", "text": "سؤال الافتتاح؟"},
                {"kind": "narration", "role": "context", "text": "سياق الموضوع."},
                {"kind": "narration", "role": "question", "text": "سؤال التحليل؟"},
                {"kind": "clip", "quote_arabic": "كلام الضيف.", "start": 3, "end": 12,
                 "video_url": "https://youtu.be/fixture", "speaker_name": "ضيف", "channel_display": "قناة"},
                {"kind": "question", "text": "سؤال الختام؟"}, {"kind": "outro"}]},
            "hook_cartoon": {"status": "ready", "idea_ar": "فكرة الرسم", "brief": {"source": "option", "text": "اقتراح"}},
            "reel_quote": {"status": "ready", "lang": "ar", "speaker_ar": "كاتب",
                           "text_ar": "مقولة موثقة", "url": "https://example.org/quote"},
        }

    def body(self, *drafts):
        return youtube_publish.build_review_body(list(drafts) or [self.draft], "test/repo", "main", self.cfg)

    def test_single_review_preserves_native_parser_and_requires_visual_consent(self):
        body = self.body()
        self.assertIn("مراجعة اختيارات المجلس", body)
        for text in ("كلام الضيف", "https://youtu.be/fixture", "فكرة الرسم", "مقولة موثقة", "https://example.org/quote"):
            self.assertIn(text, body)
        self.assertEqual(stages.read_actions(body, 2), ({"abc": "go3"}, []))
        self.assertNotIn("go:publish", body)
        self.assertEqual(review.parse_headline_choice(body), {"abc": 1})
        self.assertEqual(reel_quote.parse_ok(body), set())
        self.assertEqual(reel_cartoon.parse_ok(body), set())
        for name, parse in [("quoteok", reel_quote.parse_ok), ("cartoonok", reel_cartoon.parse_ok)]:
            line = next(line for line in body.splitlines() if f"<!-- {name}:" in line)
            self.assertEqual(parse(body.replace(line, line.replace("[ ]", "[x]"))), {"abc"})
        edit = reel_script.parse_edit_blocks(body)["abc"]
        script, warnings = reel_script.apply_lines(self.draft["script"], edit.replace("سياق الموضوع.", "سياق جديد."))
        self.assertFalse(warnings)
        self.assertEqual(script["scenes"][1]["text"], "سياق جديد.")
        self.assertEqual(script["scenes"][3]["quote_arabic"], "كلام الضيف.")
        self.assertFalse(stages.parse_editor_ok(body))

    def test_return_to_script_undoes_quote_and_cartoon_approval(self):
        from src import publish
        plan = [{"scene": 1, "text": "سياق"}, {"scene": 4, "text": "الختام"}]
        q = self.draft["reel_quote"]
        script, shifted = reel_quote.approve(self.draft["script"], plan, q, self.cfg)
        draft = dict(self.draft, stage2_issue=11, script=script, broll_plan=shifted,
                     reel_quote=dict(q, approved=True), hook_cartoon=dict(self.draft["hook_cartoon"], approved=True))
        with patch.object(publish.store, "update_draft") as update, \
                patch.object(publish, "_reopen_stage2_or_none", return_value=11):
            publish._back_from_reel_review("path", draft, "عنوان", "go2", 12, {})
        changes = update.call_args_list[0].kwargs
        self.assertEqual(changes["script"], self.draft["script"])
        self.assertEqual(changes["broll_plan"], plan)
        self.assertFalse(changes["reel_quote"]["approved"])
        self.assertFalse(changes["hook_cartoon"]["approved"])
        self.assertEqual(reel_quote.reset_for_revision(changes), {})
        body = self.body(dict(draft, **changes))
        self.assertIn("quoteok:abc", body)
        self.assertIn("cartoonok:abc", body)
        self.assertFalse(reel_quote.parse_ok(body) or reel_cartoon.parse_ok(body))

    def test_multi_draft_never_preselects_approval(self):
        body = self.body(self.draft, dict(self.draft, id="def"))
        self.assertEqual(stages.read_actions(body, 2), ({}, []))
        self.assertNotIn("go:publish", body)

    def test_legacy_review_unchanged(self):
        self.draft.pop("editorial_date")
        body = self.body()
        self.assertIn("go:publish:abc", body)
        self.assertEqual(stages.read_actions(body, 2), ({}, []))
        self.assertEqual(reel_cartoon.parse_ok(body), {"abc"})
