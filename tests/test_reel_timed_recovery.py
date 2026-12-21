import unittest
from unittest.mock import Mock, patch

from src import reel_quote_integrity as guard, reel_script
from src.config import load_config


class TimedRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        words = "He doesn't not wanna be here on a weekend, on a Shabbat.".split()
        self.point = dict(video_id="v", statement="زيارة", start=10, end=23, audio_status="ok",
                          video_url="https://www.youtube.com/watch?v=v",
                          audio_words=[[10+i, 10.5+i, w] for i, w in enumerate(words)],
                          quote_original="He doesn't not want to be here on a weekend, on a Shabbat.")
        self.pid = reel_script.point_key_id(self.point)
        self.clip = dict(point_id=self.pid, language="en", library_audited=True,
                         video_url=self.point["video_url"], start=9, end=24,
                         quote_original=self.point["quote_original"],
                         quote_arabic="لا يريد أن يكون هنا في عطلة نهاية الأسبوع، في السبت.")

    def test_negative_and_timing_must_match(self):
        fixed = guard.timed_candidate(self.clip, self.point, self.cfg)
        self.assertIn("لا يريد ألّا", fixed["quote_arabic"])
        self.assertFalse(guard.risk(fixed))
        self.assertIsNone(guard.timed_candidate(fixed, self.point, self.cfg))
        for change in (dict(audio_status="open"), dict(audio_words=[]), dict(start=11), dict(end=12),
                       dict(audio_words=[w for w in self.point["audio_words"] if w[2] != "not"]),
                       dict(video_url="another"), dict(audio_words=[["oops"]]), dict(quote_original="changed")):
            self.assertIsNone(guard.timed_candidate(self.clip, dict(self.point, **change), self.cfg))
        for ar in ("لا تريد أن تكون هنا.", "لا يريد أن يكون هناك.", "قال إنه لا يريد أن يكون هنا."):
            self.assertIsNone(guard.timed_candidate(dict(self.clip, quote_arabic=ar), self.point, self.cfg))

    def test_must_be_reviewed_even_when_library_was_audited(self):
        for verdict in (True, False, None):
            draft = dict(editorial_date="2026-12-21", meta_topic_id="topic")
            rows = [] if verdict is None else [dict(point_id=self.pid, speaker_said_it="yes",
                                                    faithful=verdict, quote_arabic_fixed="")]
            builder = Mock(return_value=(None, "stop at writer"))
            with (patch.object(reel_script, "valid_clips", return_value=[self.clip]),
                  patch.object(reel_script, "audit_clips", return_value=rows) as audit,
                  patch("src.reel_identity.identify", side_effect=lambda d, v, *args: v),
                  patch.object(reel_script, "next_narrator_pair", return_value=[dict(gender="male")])):
                result = reel_script._write_for_draft(draft, dict(auto_editorial=True), [self.point], "", [],
                                                      self.cfg, builder=builder)
            audit.assert_called_once()
            self.assertTrue(audit.call_args.args[0][0]["timed_negation"])
            self.assertTrue(guard.risk(self.clip))
            if verdict:
                self.assertEqual(draft["quote_retranslated"], [self.pid])
                self.assertFalse(guard.risk(builder.call_args.args[0][0]))
                self.assertNotIn("timed_negation", builder.call_args.args[0][0])
            else:
                builder.assert_not_called()
                self.assertIn(result["status"], ("blocked", "failed"))
