import unittest
from unittest.mock import patch

from src import reel_clips, reel_render
from src.config import load_config


class ReviewBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()
        cls.quote = "الوضع صعب في هذه المدينة منذ أكثر من شهرين، وهناك مطالبات برفع الحصار الآن."
        cls.caption = "الوضع صعب في المدينة منذ أكثر من شهرين. وهناك مطالبات برفع الحصار الآن."
        cls.words = [(i, i + 1, w) for i, w in enumerate(cls.quote.split())]

    def test_boundary_needs_agreement_and_unique_timing(self):
        review = reel_clips.review_tail_boundary
        self.assertEqual(review(self.quote, self.caption, self.words, self.cfg), 9)
        self.assertIsNone(review(self.quote, self.caption.replace(".", "،"), self.words, self.cfg))
        self.assertIsNone(review(self.quote, "A difficult situation. Other news.", self.words, self.cfg))
        self.assertIsNone(review(self.quote, self.caption, self.words * 2, self.cfg))
        self.assertIsNone(review(self.quote, self.caption, self.words[:9] + [(8.9, 11, "وهناك")], self.cfg))
        self.assertIsNone(review(self.quote, self.caption, [(2*a, 2*b, w) for a, b, w in self.words], self.cfg))

    def test_review_uses_source_time_without_altering_approved_clip(self):
        clip = {"seconds": 30, "file": "clip"}
        scene = {"language": "ar", "quote_arabic": self.caption}
        result = {"t0": 0, "t1": 14, "words": self.words, "ratio": .85, "tail_extended": 2}
        with patch.object(reel_render, "_exact_align", return_value=(result, "")):
            reel_render._exact_apply(clip, scene, {"quote_original": self.quote}, 300, 300, 320, False,
                                     self.cfg, reel_render.Deps(), [], [])
        self.assertEqual(clip["exact"]["review_end"], 309)
        self.assertEqual(clip["exact"]["t1"], 314)
        self.assertEqual(scene["quote_arabic"], self.caption)
