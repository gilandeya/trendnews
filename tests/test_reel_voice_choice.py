import unittest
from copy import deepcopy

from src import reel_board
from src.config import load_config


class VoiceChoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.topic = {"title": "سلامة الطرق"}
        self.priv = {"titles": ["هل ستتغير الطرق؟", "كيف نعالج الازدحام؟"],
                     "questions": [{"text": "لماذا الازدحام؟", "answers": [
                         {"bite_id": "a", "view": "نقص التمويل", "side": "البلدية", "supports": [2]},
                         {"bite_id": "b", "view": "نقص الطرق", "side": "البلدية", "supports": [2]},
                         {"bite_id": "c", "view": "ضعف التخطيط", "side": "السكان", "supports": [2]}]}],
                     "bites": [dict(bite_id=i, speaker=name, type="opinion", channel=i,
                                    text_ar=quote, start=1, end=end, heard=True)
                               for i, name, quote, end in [
                                   ("a", "أحمد", "الطرق تحتاج تمويلا جديدا في العاصمة", 15),
                                   ("b", "باسم", "نحتاج إلى توسيع الطرق", 19),
                                   ("c", "سامي", "الطرق كافية لكن التخطيط ضعيف", 21)]]}

    def choose(self):
        before = deepcopy(self.priv)
        marks, reason = reel_board.choose(self.topic, self.priv, self.cfg)
        self.assertEqual(self.priv, before)
        self.assertFalse(reason)
        return marks

    def test_prioritizes_two_sides_and_common_evidence(self):
        marks = self.choose()
        self.assertEqual(marks["title"], 1)
        self.assertEqual(marks["answers"][1], ["a", "c"])

    def test_repetition_penalized_without_cutting_audio(self):
        self.priv["bites"][0]["text_ar"] = "هذه الطرق هذه الطرق تحتاج تمويلا جديدا"
        self.assertEqual(self.choose()["answers"][1], ["b", "c"])

    def test_side_cannot_make_duplicate_or_weak_content_useful(self):
        self.priv["questions"][0]["answers"][2]["view"] = "نقص التمويل"
        self.assertEqual(self.choose()["answers"][1], ["b", "c"])
        self.priv["questions"][0]["answers"][2]["fit"] = "weak"
        self.assertEqual(self.choose()["answers"][1], ["a", "b"])

    def test_no_side_topic_added_only_to_fill_time(self):
        self.priv["questions"][0]["answers"].pop()
        self.priv["questions"].append(dict(text="ما نتيجة المباراة؟", answers=[dict(bite_id="c", supports=[])]))
        self.assertEqual(self.choose()["questions"], [1])

    def test_no_supported_title_uses_the_shared_question(self):
        for row in self.priv["questions"][0]["answers"]:
            row["supports"] = []
        marks = self.choose()
        self.assertEqual(marks["question_hook"], "لماذا الازدحام؟")
        self.assertIsNone(marks["cartoon"])
