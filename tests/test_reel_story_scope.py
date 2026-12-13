import unittest

from src import reel_council as council, reel_script, reel_cartoon, reel_editor
from src.config import load_config


class StoryScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.draft = {"event": "حصار تعز", "meta_topic_id": "sample",
                      "arabic": {"post_title": "كيف يؤثر الحصار على تعز؟"},
                      "script": {"version": 2, "title": "هل يجد الناس الطعام؟", "scenes": [
                          {"kind": "title_card", "text": "هل يجد الناس الطعام؟"},
                          {"kind": "narration", "role": "question", "text": "ماذا رأى المراسل في السوق؟"},
                          {"kind": "clip", "start": 0, "end": 12, "quote_arabic": "الناس يبحثون عن الطعام."},
                          {"kind": "narration", "role": "question", "text": "ما أهمية موقع تعز؟"},
                          {"kind": "clip", "start": 2, "end": 16, "quote_arabic": "تلتقي الطرق هنا."},
                          {"kind": "question", "text": "كيف تتحسن أحوال سوق تعز؟"}]}}

    def test_editor_and_storyboard_flag_narrowing(self):
        for lines in (reel_editor.ADAPTER.context_lines(self.draft, {}),
                      reel_script.storyboard_lines(self.draft, self.cfg)):
            text = "\n".join(lines)
            self.assertIn("حصار تعز", text)
            self.assertIn("كيف يؤثر الحصار على تعز؟", text)
            self.assertIn("«سوق» من السؤال [2]", text)

    def test_local_angle_can_be_the_actual_story(self):
        self.draft["arabic"]["post_title"] = "ماذا يحدث في السوق؟"
        self.assertFalse(any("⚠️" in line for line in council.scope_lines(self.draft)))

    def test_different_topic_and_manual_repair(self):
        self.draft["event"] = "توقف النقل في المدينة"
        self.draft.pop("arabic")
        s = self.draft["script"]
        s["scenes"][1]["text"] = "ماذا حدث في المحطة؟"
        s["scenes"][-1]["text"] = "متى تعود المحطة للعمل؟"
        self.assertTrue(any("⚠️" in line for line in council.scope_lines(self.draft)))
        s["scenes"][-1]["text"] = "كيف يستعيد السكان حرية التنقل؟"
        self.assertFalse(any("⚠️" in line for line in council.scope_lines(self.draft)))

    def test_scope_at_selection_and_writing(self):
        selection = {"bites": [{"speaker": "أ"}], "questions": [{"answers": [{"n": 1}]}, {"answers": []}]}
        self.assertIn("الشهادة المحلية", " ".join(council.coverage_lines(selection, set())))
        self.assertIn("نطاقه", council.writer_brief([], self.cfg))
        self.assertEqual(council.scope_lines({}), [])

    def test_whole_canvas_starts_early_but_layers_keep_cues(self):
        piece = {"canvas": True, "trigger_ar": "لماذا"}
        args = ("تعز لماذا تتألم؟", [.2, 2., 3.], 4., self.cfg)
        self.assertEqual(reel_cartoon.scene_cues([piece], *args), [.2])
        self.assertEqual(reel_cartoon.scene_cues([piece, dict(piece, trigger_ar="تعز")], *args), [2., .2])
