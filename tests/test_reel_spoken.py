import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src import reel_board, reel_editor, reel_render, reel_revision, reel_spoken, tts
from src.config import load_config


class SpokenArabic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.script = dict(version=2, title="لماذا تأخر القطار؟", scenes=[
            dict(kind="title_card", text="عنوان قديم"),
            dict(kind="narration", role="context", text="انتظر الناس ساعة. ثم وصل القطار."),
            dict(kind="clip", quote_arabic="نص الضيف"),
            dict(kind="narration", role="bridge", text="لكن الرحلة لم تنته هنا."),
            dict(kind="question", text="وكيف سيعود الناس؟")])
        self.draft = dict(editorial_date="2026-12-21", script=self.script)

    def test_same_voice_brief_from_planning_to_revision(self):
        for prompt in [reel_board.brief({}), reel_board.brief(dict(_event_rows=[])),
                       "\n".join(reel_editor.ReelAdapter().context_lines(self.draft, {}))]:
            self.assertIn(reel_spoken.STYLE, prompt)

    def test_style_applies_to_rewrites_without_instructing_fact_judge(self):
        with patch.object(reel_revision.llm, "create", side_effect=RuntimeError) as create:
            for name in ("runtime_lines", "verify_lines"):
                with self.assertRaises(RuntimeError):
                    reel_revision._ask(self.cfg, None, "model", "task", {}, name, {})
                self.assertEqual(reel_spoken.STYLE in create.call_args.kwargs["system"], name != "verify_lines")

    def test_vocalized_closing_preserves_marks_after_conjunction(self):
        scene = dict(kind="question", text="وَكَيْفَ نَعْرِفُ؟")
        self.assertEqual(reel_spoken.line({}, scene, self.cfg), "بِرَأْيِكَ، كَيْفَ نَعْرِفُ؟")

    def test_read_aloud_matches_closing_and_omits_guest_text(self):
        before = deepcopy(self.script)
        text = "\n".join(reel_spoken.reading_lines(self.draft, self.cfg))
        self.assertIn("لماذا تأخر القطار؟", text)
        self.assertNotIn("عنوان قديم", text)
        self.assertIn("برأيك، كيف سيعود الناس؟", text)
        self.assertNotIn("نص الضيف", text)
        self.assertEqual(text.count("برأيك"), 1)
        self.assertEqual(self.script, before)
        self.assertEqual(reel_spoken.reading_lines(dict(script=self.script), self.cfg), [])

    @patch("src.tts.reel_audio_cache.synthesize", side_effect=lambda provider, request, generate: generate())
    def test_textual_context_without_extra_synthesis(self, cache):
        calls = {}

        def post(url, headers, body, timeout):
            calls[body["text"]] = (body.get("previous_text", ""), body.get("next_text", ""))
            return b"fake"

        session = tts.VoiceSession(self.cfg, post=post, google=lambda *args: self.fail("unexpected fallback"))
        session.provider = "elevenlabs"
        session.voice_id = "fixture"
        session.scene_voice = {0: "woman", 1: "man"}
        order = list(enumerate(self.script["scenes"]))
        deps = reel_render.Deps(run=lambda cmd: None, probe=lambda path: 2, diacritize=lambda s: (s, None),
                                synthesize=session.synthesize, voice_session=session,
                                speech_context=reel_spoken.neighbours(self.script, order, self.cfg))
        with TemporaryDirectory() as tmp:
            for i, scene in reversed(order):
                line = reel_spoken.line(self.script, scene, self.cfg)
                if line:
                    reel_render._speech(line, "test", self.cfg, deps, Path(tmp), f"s{i:02d}")
        self.assertEqual(cache.call_count, 5)
        self.assertEqual(len(calls), 5)
        pairs = list(calls.values())
        self.assertEqual(pairs[0], ("لكن الرحلة لم تنته هنا.", ""))
        self.assertEqual(pairs[1], ("", "برأيك، كيف سيعود الناس؟"))
        self.assertEqual(pairs[2][0], "لماذا تأخر القطار؟")
        self.assertEqual(pairs[3][1], "")
        self.assertEqual(pairs[4], ("", "انتظر الناس ساعة."))
        self.assertEqual(pairs[2][1], list(calls)[3])
        self.assertNotIn("نص الضيف", str(calls))

    def test_dropped_scene_and_quote_boundaries(self):
        scenes = self.script["scenes"]
        order = [(0, scenes[0]), (3, scenes[3]), (4, scenes[4])]
        self.assertEqual(reel_spoken.neighbours(self.script, order, self.cfg)["s00"][1], scenes[3]["text"])
        scenes[3]["role"] = "quote"
        self.assertEqual(reel_spoken.neighbours(self.script, order, self.cfg)["s00"][1], "")

    def test_style_is_soft_and_only_scores_narrator(self):
        self.script["scenes"][2]["quote_arabic"] = "وهنا يطرح السؤال نفسه…"
        self.assertEqual(reel_spoken.friction(self.script), 0)
        self.script["scenes"][-1]["text"] = "وهنا يطرح السؤال نفسه، كيف سيعود الناس؟"
        self.assertEqual(reel_spoken.friction(self.script), 1)
