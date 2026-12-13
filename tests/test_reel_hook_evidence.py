"""ترابط سؤال الافتتاح ومقاطع الإجابات في النسخة المعروضة."""
import unittest

from src import reel_council, reel_editor, reel_script
from src.config import load_config


class HookEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.script = {"version": 2, "scenes": [
            {"kind": "title_card", "text": "لِماذا تشدّد الجماعة حصار تعز؟"},
            {"kind": "narration", "role": "context", "text": "بسبب الحرب."},
            {"kind": "narration", "role": "question", "text": "ماذا حدث في السوق؟"},
            {"kind": "clip", "speaker_name": "أحمد", "quote_arabic": "يبحث الأهالي عن الغذاء."},
            {"kind": "narration", "role": "question", "text": "ما أهمية تعز؟"},
            {"kind": "clip", "speaker_name": "ليلى", "quote_arabic": "تعز مفترق طرق."},
            {"kind": "question", "text": "كيف تصل الإمدادات؟"},
            {"kind": "outro"},
        ]}

    def test_effect_and_geography_do_not_establish_motive(self):
        note = reel_council.hook_review(self.script)
        self.assertIn("دافعًا", note)
        self.assertIn("[4]، [6]", note)
        self.assertIn(note, reel_council.review_lines(self.script, [4] * 8, self.cfg))
        self.assertIn(note, reel_editor.ADAPTER.context_lines({"script": self.script}, {}))

    def test_later_answer_before_closing_needs_human_check(self):
        self.script["scenes"][5]["quote_arabic"] = "بحسب المتحدث، الهدف معلن."
        note = reel_council.hook_review(self.script)
        self.assertNotIn("⚠️", note)
        self.assertIn("حدّد العبارة", note)
        self.assertIn("[6]", note)

    def test_context_and_post_closing_quote_do_not_answer_hook(self):
        scenes = self.script["scenes"]
        scenes[3].update(role="context", quote_arabic="بسبب الحصار")
        scenes.insert(-1, {"kind": "clip", "quote_arabic": "السبب هو نقص المواد."})
        note = reel_council.hook_review(self.script)
        self.assertIn("⚠️", note)
        self.assertIn("[6]", note)
        self.assertNotIn("[4]", note)
        self.assertNotIn("[8]", note)
        scenes[5]["role"] = "context"
        self.assertIn("لا يوجد مقطع", reel_council.hook_review(self.script))

    def test_review_uses_edited_question(self):
        edited, _ = reel_script.apply_lines(self.script, "[1] كيف تغيرت حياة الناس في تعز؟")
        self.assertNotIn("⚠️", reel_council.hook_review(edited))
        self.assertIn("⚠️", reel_council.hook_review(self.script))
