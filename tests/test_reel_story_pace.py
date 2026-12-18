import unittest

from src import meta_script
from src.config import load_config


class StoryPace(unittest.TestCase):
    def test_budget_adapts_without_cutting_answers(self):
        cfg = load_config()
        questions = [{"bite_ids": ["a"]}, {"bite_ids": ["b"]}]
        bites = {"a": {"start": 0, "end": 27}, "b": {"start": 0, "end": 23}, "c": {"start": 0, "end": 9}}
        brief = meta_script.story_brief(questions, bites, ["c"], cfg)
        self.assertIn("59 ثانية", brief)
        self.assertIn("قبل أول مقتطف", brief)
        self.assertIn("استهدف نحو", brief)
        bites["a"]["end"] = 80
        self.assertIn("زمن المقاطع طويل", meta_script.story_brief(questions, bites, ["c"], cfg))
        self.assertEqual(bites["a"]["end"], 80)

    def test_duplicate_rewrite_reverts_only_colliding_question(self):
        old = ["لماذا غاب الرئيس؟", "كيف تأثرت القمة؟"]
        self.assertEqual(meta_script.unique_questions(["ماذا حدث؟", "ما الأثر؟"], old, "ماذا حدث؟"),
                         [old[0], "ما الأثر؟"])
        self.assertEqual(meta_script.unique_questions(["ما التفسير؟", "ما التفسير؟"], old, "ماذا حدث؟"),
                         ["ما التفسير؟", old[1]])
        self.assertEqual(meta_script.unique_questions(old[::-1], old, "ماذا حدث؟"), old)
