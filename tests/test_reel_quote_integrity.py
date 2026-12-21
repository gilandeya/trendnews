import unittest

from src import reel_quote_integrity as guard
from src.config import load_config


class QuoteIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_restores_exact_words_including_modal_without_changing_point(self):
        clip = dict(kind="clip", language="ar", quote_original="ربما سيكون رئيس حكومة.",
                    quote_arabic="رئيس الحكومة يريد الاعتراف.", point_id="p")
        self.assertTrue(guard.risk(clip))
        fixed = guard.restore_arabic(clip, self.cfg)
        self.assertEqual(fixed["quote_arabic"], clip["quote_original"])
        self.assertNotEqual(clip["quote_arabic"], fixed["quote_arabic"])
        self.assertIs(guard.restore_arabic(fixed, self.cfg), fixed)
        self.assertFalse(guard.risk(fixed))

    def test_keeps_only_typographic_difference(self):
        clip = dict(language="ar-SA", quote_original="لَنْ يذهب", quote_arabic="لن يذهب.")
        self.assertIs(guard.restore_arabic(clip, self.cfg), clip)
        self.assertFalse(guard.risk(clip))
        self.assertTrue(guard.risk(dict(clip, quote_arabic="يذهب.")))

    def test_bad_transcript_preserves_caption_but_prevents_release(self):
        clip = dict(kind="clip", language="ar", quote_original="[موسيقى] لم يذهب", quote_arabic="ذهب.")
        self.assertIs(guard.restore_arabic(clip, self.cfg), clip)
        [issue] = guard.findings(dict(scenes=[dict(kind="title_card"), clip]))
        self.assertEqual(issue["severity"], "block")
        self.assertIn("[2]", issue["message"])

    def test_double_negative_not_explained_by_later_negatives(self):
        clip = dict(kind="clip", language="en",
                    quote_original="He doesn't not want to be here. Not staying on, not meeting others.",
                    quote_arabic="لا يريد أن يكون هنا. لا يبقى هناك ولا يلتقي أحدا.")
        self.assertTrue(guard.risk(clip))
        self.assertTrue(guard.risk(dict(clip, quote_original="He doesn’t not want to be here.")))
        self.assertTrue(guard.risk(dict(clip, quote_original="He does not not want to be here.")))
        self.assertTrue(guard.risk(dict(clip, quote_arabic="لا يريد أن يكون هنا ولا يلتقي أحدا.")))
        self.assertTrue(guard.risk(dict(clip, quote_arabic="يريد ألا يكون هنا.")))
        self.assertFalse(guard.risk(dict(clip, quote_arabic="لا يريد ألا يكون هنا.")))
        self.assertFalse(guard.risk(dict(clip, quote_arabic="يريد أن يكون هنا. لا يبقى هناك.")))
        self.assertIs(guard.restore_arabic(clip, self.cfg), clip)

    def test_ordinary_and_independent_negations_pass(self):
        for text in ("He doesn't want to stay.", "Not now. Not today.", "He does not know, not yet."):
            self.assertFalse(guard.risk(dict(quote_original=text, quote_arabic="لا يعرف.")))
