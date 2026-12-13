import unittest

from src import reel_render
from src.config import load_config


class QuoteTailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def apply_tail(self, extra, missing=3):
        words = [(0., .6, "هذا"), (.6, 1., "الحصار")]
        res = {"words": words, "heard": words + extra, "t1": 1., "tail_missing": missing}
        return reel_render._guard_quote_tail(res, "هذا الحصار والسماح بإدخال المواد.", self.cfg)

    def test_supported_ending_is_kept_without_next_voice(self):
        extra = [(1., 1.42, "بصمح"), (1.42, 1.92, "بإدخال"), (1.92, 2.6, "المواد"), (3.04, 3.44, "المساعدات")]
        res = self.apply_tail(extra)
        self.assertEqual((res["t1"], res["tail_extended"]), (2.6, 3))
        self.assertEqual(res["words"][-1][2], "المواد")

    def test_no_unverified_or_partial_extension(self):
        for extra in (
            [(1., 1.3, "هنا"), (1.3, 1.6, "نعود"), (1.6, 1.9, "للأخبار")],
            [(1., 1.3, "بإدخال"), (1.3, 1.6, "المواد")],
            [(1., 1.3, "والسماح"), (1.3, 1.6, "بإدخال"), (2.5, 2.9, "المواد")],
            [(1., 1.3, "والسماح"), (1.2, 1.6, "بإدخال"), (1.6, 1.9, "المواد")],
            [(.95, 1.1, "هنا"), (1., 1.3, "والسماح"), (1.3, 1.6, "بإدخال"), (1.6, 1.9, "المواد")],
            [(1., 1.3, "والسماح"), (1.3, 1.6, "بإدخال"), (1.6, 1.9, "المواد"), (1.8, 2.1, "كما")],
        ):
            with self.subTest(extra=extra):
                res = self.apply_tail(extra)
                self.assertNotIn("tail_extended", res)
                self.assertEqual((res["t1"], res["tail_unheard"]), (1., 3))

    def test_gate_cannot_seek_quiet_inside_the_next_word(self):
        words = [(0., .6, "this"), (.6, 1., "ends")]
        env = [1.] * 200
        env[110] = 0.
        edge = reel_render.speech_edges(words, words + [(1.04, 1.5, "next")], env, self.cfg)
        self.assertEqual(edge["end"], 1.04)

    def test_full_match_unchanged(self):
        words = [(0., .6, "one"), (.6, 1., "two"), (1., 1.4, "three"), (1.5, 2., "next")]
        res, _ = reel_render._exact_align(None, "en", {"quote_original": "one two three"}, self.cfg,
                                          reel_render.Deps(), words=words)
        self.assertEqual(res["t1"], 1.4)
        self.assertNotIn("tail_unheard", res)
