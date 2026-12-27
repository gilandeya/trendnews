import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import publish, reel_cartoon, reel_render as render, reel_review
from src.config import load_config
from src.reel_pronunciation import narration_forms, spoken_names


class DeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_names_in_audio_and_context_only(self):
        calls = []
        session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: True, context=None)
        def synth(text, voice):
            calls.append((text, session.context))
            return {"ok": True, "audio": b"mock"}
        deps = render.Deps(run=lambda cmd: None, probe=lambda path: 2, synthesize=synth,
                           diacritize=lambda text: (text, None, [{"kind": "person", "text": "طه صالح", "foreign": True, "latin": "Taha Saleh"}]))
        deps.voice_session = session
        with tempfile.TemporaryDirectory() as folder:
            _, parts = render._speech("تعزُ هنا. ماذا رأى طَهَ صَالِحٌ في تعزِ اليوم؟", "voice",
                                      self.cfg, deps, Path(folder), "sample")
        self.assertIn("تَعِزْ", calls[0][0])
        self.assertIn("طَاهَا صَالِحْ في تَعِزْ", calls[1][0])
        self.assertEqual(calls[0][1][1], calls[1][0])
        self.assertEqual(parts[1][0], "ماذا رأى طه صالح في تعز اليوم؟")

    def test_state_singular_keeps_prefix_and_case(self):
        self.assertEqual(narration_forms("الدُوَلِةُ وَالدولةِ لِلدولةِ الدول الدولية دولة"),
                         "الدَّوْلَةُ وَالدَّوْلَةِ لِلدَّوْلَةِ الدول الدولية دولة")

    def test_speaker_and_state_in_voice_only(self):
        calls = []
        def synth(text, voice):
            calls.append(text)
            return {"ok": True, "audio": b"mock"}
        deps = render.Deps(run=lambda cmd: None, probe=lambda path: 2, synthesize=synth,
                           diacritize=lambda text: (text, None, []))
        deps.speaker_names = ("لقاء مكي",)
        deps.voice_session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: True, context=None)
        with tempfile.TemporaryDirectory() as folder:
            _, parts = render._speech("كيف قرأ لقاءُ مكيٌّ بيان الدُوَلِة؟", "voice",
                                      self.cfg, deps, Path(folder), "sample")
        self.assertIn("لقاءْ مكيْ", calls[0])
        self.assertIn("الدَّوْلَهْ", calls[0])
        self.assertEqual(parts[0][0], "كيف قرأ لقاء مكي بيان الدولة؟")

    def test_prefixes_and_repeated_names(self):
        text = "وسطه وطه طهارة وبِتَعِزِّ لِحَلَبَ وسميرٌ"
        self.assertEqual(spoken_names(text, [], {"سمير": ["سمير"]}, self.cfg),
                         "وسطه وطَاهَا طهارة وبِتَعِزّْ لِحَلَبْ وسميرْ")

    def test_known_speaker_without_model_marks(self):
        self.assertEqual(spoken_names("قال عادلُ منصورٌ اليوم", [{"text": "عادل منصور"}], {}, self.cfg),
                         "قال عادل منصورْ اليوم")

    def test_headline_to_preview_without_publishing(self):
        d = dict(id="abc", status="pending", script_status="ready", script={"title": "سؤال"},
                 headlines=["أ", "ب", "ج"])
        with patch.object(publish.store, "load_draft", return_value=("x", d)), \
                patch.object(publish.store, "update_draft") as save, patch.object(publish.review, "comment"), \
                patch("src.editor.blocking_reasons", return_value=[]):
            publish.approve_reel_scripts(1, ["abc"], "- [x] 3. ج <!-- hl:abc:2 -->", self.cfg)
        saved = save.call_args.kwargs
        self.assertNotIn("publish_on_render", saved)
        self.assertEqual(reel_review.selected_headline({**d, **saved}), "ج")

    def test_missing_cartoon_trigger_starts_with_new_hook(self):
        self.assertEqual(reel_cartoon.scene_cues([{"trigger_ar": "لماذا"}], "هل نعرف؟",
                                                  [.2, 1.], 4., self.cfg), [.2])

    def test_shot_selection(self):
        frames = [dict(speaker_visible=v, center_x=.6) for v in ["no", "yes", "yes", "split"]]
        with patch.object(render, "_scene_cuts", return_value=[3, 7]):
            result = render._speaker_shots({"file": "x", "seconds": 10}, [1, 4, 6, 8], frames, self.cfg)
        self.assertEqual(result, [(3, 7, .6)])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_mixed_crop_only_applies_inside_shot(self):
        expr = render._mixed_screen_filter(120, 120, [(1, 2, .5)], self.cfg)
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            "color=red:size=320x180:rate=1:duration=3", "-vf", expr, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
        self.assertEqual([raw[i * 120 * 120 * 3] > 190 for i in range(3)], [False, True, False])

    def test_no_lonely_connector(self):
        with tempfile.TemporaryDirectory() as folder:
            frames = render.quote_frames(self.cfg, "ومع ذلك", [.1, .5], 2., Path(folder), "words")
        self.assertEqual(len(frames), 2)
        self.assertAlmostEqual(frames[0][1], .5)

    def test_vocalized_context_before_synthesis(self):
        calls = []
        def synth(text, voice):
            calls.append(text)
            return {"ok": True, "audio": b"mock"}
        deps = render.Deps(run=lambda cmd: None, probe=lambda path: 2, synthesize=synth,
                           diacritize=lambda text: (text, None, []))
        deps.voice_session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: True, context=None)
        deps.speaker_names = ("علي الزيدي",)
        with tempfile.TemporaryDirectory() as folder:
            _, parts = render._speech("رئيس الوزراء الْعِرَاقِيُّ عَلِيّْ الزَّيْدِيّْ تحدّث بَعْدَ اعْتِقَالِ عناصر.",
                                      "voice", self.cfg, deps, Path(folder), "s01")
        self.assertIn("الْعِرَاقِيْ عَلِيْ الزَّيْدِيْ", calls[0])
        self.assertIn("بَعْدَعْتِقَالِ", calls[0])
        self.assertEqual(parts[0][0], "رئيس الوزراء العراقي علي الزيدي تحدث بعد اعتقال عناصر.")
