import unittest
from copy import deepcopy
from unittest.mock import patch

from src import reel_broll, reel_map
from src.config import load_config


class PlanSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_edited_context_keeps_taiz_without_replanning(self):
        old = [{"scene": 1, "sentence": 0, "text": "تفرض ميليشيا الحوثي حصارًا على مدينة تعز اليمنية.",
                "visual": "مداخل المدينة", "map": {"places": ["تعز"], "countries": ["اليمن"]}}]
        script = {"scenes": [{"kind": "title_card"}, {"kind": "narration", "role": "context",
                             "text": "بعد فشل هجوم واسع، اشتدّ حصار الحوثيين لمدينة تعز في اليمن."}]}
        original = deepcopy(old)
        with patch.object(reel_broll, "_create") as call, patch.object(reel_map, "judge_places") as judge:
            updated = reel_broll.sync_plan(script, old, self.cfg)
            entry = updated[0]
            self.assertEqual(entry["text"], script["scenes"][1]["text"])
            self.assertEqual(entry["visual"], "")
            spec = reel_map.spec_for(entry, entry["text"], "context", self.cfg)
            resolved, why = reel_map.resolve(spec, entry["text"], self.cfg)
            self.assertEqual(why, "")
            self.assertEqual(resolved["countries"], ["YEM"])
            self.assertEqual(resolved["places"][0]["ar"], "تعز")
            call.assert_not_called()
            judge.assert_not_called()
        self.assertEqual(original, old)
        self.assertEqual(reel_broll.sync_plan(script, updated, self.cfg), updated)

    def test_resplit_removes_stale_directions_and_reindexes_unchanged_sentences(self):
        old = [{"scene": 0, "sentence": 0, "text": "من تعز إلى عدن.", "visual": "طريق",
                "map": {"places": ["تعز", "عدن"], "arrows": [{"from": "تعز", "to": "عدن"}]}},
               {"scene": 0, "sentence": 1, "text": "تظهر السوق.", "visual": "سوق"}]
        script = {"scenes": [{"kind": "narration", "role": "context",
                              "text": "في تعز. يشتد الحصار. تظهر السوق."}]}
        entries = reel_broll.sync_plan(script, old, self.cfg)
        self.assertEqual(entries[0]["map"]["places"], ["تعز"])
        self.assertNotIn("arrows", entries[0]["map"])
        self.assertNotIn("map", entries[1])
        self.assertEqual(entries[2], dict(old[1], sentence=2))

    def test_new_question_drops_obsolete_visual_and_retains_quote(self):
        quote = {"scene": 1, "sentence": 0, "text": "اقتباس.", "person": {"name_ar": "اسم"}, "visual": ""}
        script = {"scenes": [{"kind": "narration", "role": "question", "text": "ماذا حدث في تعز؟"},
                             {"kind": "narration", "role": "quote", "text": "اقتباس."}]}
        old = [{"scene": 0, "sentence": 0, "text": "من تحدث؟", "person": {"name_ar": "شخص"},
                "visual": "صورة", "map": {"places": ["تعز"]}}, quote]
        question, saved = reel_broll.sync_plan(script, old, self.cfg)
        self.assertEqual(question, {"scene": 0, "sentence": 0, "text": "ماذا حدث في تعز؟", "visual": ""})
        self.assertEqual(saved, quote)
