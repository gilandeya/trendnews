import unittest
from unittest.mock import patch

from src import tts
from src.config import load_config
from src.reel_pronunciation import spoken_names


class NameEndingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_elevenlabs_audio_payload_for_both_voices(self):
        calls = []

        def fake_post(url, headers, body, timeout):
            calls.append((url, body))
            return b"audio"

        session = tts.VoiceSession(self.cfg, post=fake_post)
        session.provider = "elevenlabs"
        phrase = "في تَعِزُّ تلتقي الطرق، وبِتَعِزِّ مررنا. كيف نصل إلى تَعِزّْ؟"
        spoken = spoken_names(phrase, [], {}, self.cfg, provider=session.provider)
        self.assertEqual(spoken, "في تَعِزْ تلتقي الطرق، وبِتَعِزْ مررنا. كيف نصل إلى تَعِزْ؟")
        with patch.dict("os.environ", {"TRENDNEWS_REEL_AUDIO_CACHE": ""}):
            for voice in ("first", "second"):
                session.voice_id = voice
                self.assertTrue(session.synthesize(spoken, "")["ok"])
        self.assertEqual([body["text"] for _, body in calls], [spoken, spoken])
        self.assertNotEqual(calls[0][0], calls[1][0])

    def test_google_keeps_gemination(self):
        self.assertEqual(spoken_names("تَعِزُّْ", [], {}, self.cfg, provider="google"), "تَعِزّْ")

    def test_other_names_and_words(self):
        names = [{"text": "علي"}, {"text": "محمد"}, {"text": "موسى"}]
        self.assertEqual(spoken_names("رَدَّ عَلِيٌّ ومُحَمَّدٌ على مُوسَى.", names, {}, self.cfg,
                                      provider="elevenlabs"), "رَدَّ عَلِيّْ ومُحَمَّدْ على مُوسَى.")
