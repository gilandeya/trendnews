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
                                      provider="elevenlabs"), "رَدَّ عَلِيْ ومُحَمَّدْ على مُوسَى.")

    def test_context_people_and_titles(self):
        for title, name, expected in [
            ("رئيس الوزراء الْعِرَاقِيُّ", "عَلِيُّ الزَّيْدِيُّ", "رئيس الوزراء الْعِرَاقِيْ عَلِيْ الزَّيْدِيْ"),
            ("الوزير الْمِصْرِيُّ", "هَانِي سَعْدٌ", "الوزير الْمِصْرِيْ هَانِيْ سَعْدْ"),
        ]:
            people = [dict(kind="person", text=tts.strip_tashkeel(name))]
            self.assertEqual(spoken_names(title+" "+name, people, {}, self.cfg, provider="elevenlabs"), expected)
        for text in ["الجيش الْعِرَاقِيُّ يتحرك", "الوزير الْمِصْرِيُّ أعلن القرار"]:
            self.assertEqual(spoken_names(text, [], {}, self.cfg, provider="elevenlabs"), text)
        self.assertEqual(spoken_names("رئيس الوزراء الْعِرَاقِيُّ عَلِيّْ الزَّيْدِيّْ", [], {}, self.cfg,
                                      provider="elevenlabs"), "رئيس الوزراء الْعِرَاقِيْ عَلِيْ الزَّيْدِيْ")

    def test_bound_phrases(self):
        from src.reel_pronunciation import connected_speech, pause_filter
        self.assertEqual(connected_speech("لَكِنْ بَعْدَ اعْتِقَالِ عَنَاصِرَ"),
                         "لَكِنْ بَعْدَعْتِقَالِ عَنَاصِرَ")
        self.assertEqual(connected_speech("قَبْلَ اِجْتِمَاعِ"), "قَبْلَجْتِمَاعِ")
        for text in ("بَعْدَ، اعْتِقَالِ", "بَعْدَ إِعْلَانِ", "بَعْدَ أَشْهُرٍ", "بَعْدَ انتهاء", "بَعْدَ الجلسة"):
            self.assertEqual(connected_speech(text), text)
        pause = [(.8, 1.2)]
        self.assertIn("aselect", pause_filter(pause, 2.4, .35, sentence="لكن بعد اعتقال عناصر، عاد"))
        self.assertNotIn("aselect", pause_filter(pause, 2.4, .35, sentence="لكن بعد، اعتقال عناصر"))
        self.assertNotIn("aselect", pause_filter([(1.8, 2.2)], 2.6, .35, sentence="لكن بعد اعتقال عناصر، عاد"))

    def test_short_unpunctuated_gaps_anywhere_in_speech(self):
        from src.reel_pronunciation import pause_filter
        for text in ("لكن بعد اعتقال عناصر من المجموعة.", "وصلت قوات إضافية إلى المدينة."):
            self.assertIn("aselect", pause_filter([(1, 1.128)], 3, .35, sentence=text))
            self.assertNotIn("aselect", pause_filter([(1, 1.06)], 3, .35, sentence=text))
        self.assertNotIn("aselect", pause_filter([(0, .2), (1, 1.128), (2, 2.35)], 2.35, .35,
                                                sentence="قال الوزير، ثم تابع."))

    def test_question_settings_are_local_to_its_request(self):
        from src.reel_pronunciation import synthesize_line
        bodies = []
        def post(url, headers, body, timeout):
            bodies.append(body)
            return b"sample"
        session = tts.VoiceSession(self.cfg, post=post)
        session.provider = "elevenlabs"
        session.voice_id = "test"
        with patch.dict("os.environ", {"TRENDNEWS_REEL_AUDIO_CACHE": ""}):
            for line in ["ما القرارْ؟", "«متى يعودْ؟»", "عاد الرئيسْ."]:
                synthesize_line(session.synthesize, session, line, "")
                self.assertIs(session.cfg, self.cfg)
        self.assertEqual(bodies[0]["voice_settings"], bodies[1]["voice_settings"])
        self.assertNotIn("voice_settings", bodies[-1])

    def test_final_case_is_rechecked_after_expansion(self):
        from src.reel_pronunciation import sentence_end
        for text, expected in [
            ("هَذَا التَّحْذِيرُ؟", "هَذَا التَّحْذِيرْ؟"),
            ("«مَا الْقَرَارُ؟»", "«مَا الْقَرَارْ؟»"),
            ("وَصَلَ الْخَبَرُْ.", "وَصَلَ الْخَبَرْ."),
            ("مَتَى؟", "مَتَى؟"),
            ("بِيَدِ الدَّوْلَهْ؟", "بِيَدِ الدَّوْلَهْ؟"),
            ("الْقَرَارُ وَاضِحٌ.", "الْقَرَارُ وَاضِحْ."),
        ]:
            self.assertEqual(sentence_end(text), expected)
            self.assertEqual(sentence_end(expected), expected)
