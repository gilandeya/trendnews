import unittest
from unittest.mock import patch

from src import publish, reel_council, reel_editor, reel_script, review, store
from src.config import load_config


class StoryChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        hook = "هل غاب الرئيس بسبب موقف الوزير؟"
        self.script = {"title": hook, "version": 2, "scenes": [
            {"kind": "title_card", "text": hook},
            {"kind": "narration", "role": "question", "text": "ما سبب الغياب؟"},
            {"kind": "clip", "quote_arabic": "غاب الرئيس عن القمة."},
            {"kind": "clip", "quote_arabic": "لم يسافر الوزير لأنه يخشى اللقاء."},
            {"kind": "question", "text": "كيف فسّر الضيوف الغياب؟"}]}
        self.draft = dict(id="abc", script=self.script, headlines=["قديم"], editorial_date="2026-12-14",
                          arabic={"post_title": "قديم"}, cartoon_brief={"source": "option", "text": "قديم"},
                          status="pending", script_status="ready")

    def test_separate_claims_and_school_closing(self):
        self.assertEqual(len(reel_council.story_problems(self.script)), 2)
        self.script["scenes"][2]["quote_arabic"] = "غاب الرئيس بسبب موقف الوزير."
        self.script["scenes"][-1]["text"] = "من يملك التأثير الأكبر في القمة؟"
        self.assertFalse(reel_council.story_problems(self.script))

    def test_after_revision(self):
        with patch.object(reel_editor.editor, "run", return_value={"notes": []}):
            reel_editor.run(self.draft, {}, self.cfg)
        self.assertEqual(self.draft["headlines"], [self.script["title"]])
        self.assertNotIn("cartoon_brief", self.draft)
        self.assertEqual(len(reel_editor.editor.blocking_reasons(self.draft)), 2)

    def test_manual_repair_and_sync(self):
        with patch.object(reel_editor.editor, "run", return_value={"notes": []}):
            reel_editor.run(self.draft, {}, self.cfg)
        body = "\n".join(reel_script.edit_block("abc", self.script))
        with patch.object(store, "load_draft", return_value=("p", self.draft)), \
             patch.object(store, "update_draft") as update, patch.object(review, "comment"), \
             patch.object(review, "update_issue_body"), patch("src.reel_window.draft_error", return_value=""):
            self.assertEqual(publish.approve_reel_scripts(1, ["abc"], body, self.cfg), ["abc"])
            update.assert_not_called()
            hook = "ماذا يعني غياب الرئيس عن القمة؟"
            body = body.replace(self.script["title"], hook).replace("كيف فسّر الضيوف الغياب؟", "من يملك التأثير الأكبر؟")
            self.assertFalse(publish.approve_reel_scripts(1, ["abc"], body, self.cfg))
            self.assertEqual(update.call_args.kwargs["headlines"], [hook])
