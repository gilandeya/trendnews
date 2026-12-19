from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from src import reel_render as render, reel_spark
from src.config import load_config
from src.reel_pronunciation import connected_speech


class PanelEdges(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_voice_only(self):
        calls = []
        text = "وخالفه كل الجمهوريين إلا خمسة. لماذا اجتمع الحزبان؟"
        deps = render.Deps(run=lambda cmd: None, probe=lambda path: 2,
                           synthesize=lambda line, voice: calls.append(line) or {"ok": True, "audio": b"mock"},
                           diacritize=lambda line: (line, None, []))
        deps.voice_session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: True, context=None)
        with TemporaryDirectory() as folder:
            _, parts = render._speech(text, "voice", self.cfg, deps, Path(folder), "sample")
        self.assertEqual(" ".join(p[0] for p in parts), text)
        self.assertIn("كُلُّلْجمهوريين", calls[0])
        self.assertIn("لِمَاذَجْتَمَع", calls[1])
        self.assertIn("كُلِّلْجُمْهُورِيِّينَ", connected_speech("مع كُلِّ الْجُمْهُورِيِّينَ"))
        self.assertEqual(connected_speech("لِمَاذَا اِجْتَمَعَ"), "لِمَاذَجْتَمَعَ")
        for phrase in ("لماذا، اجتمع", "لماذا أعلن", "اجتمع الحزبان", "لماذا اُخْتِير", "لماذا\nاجتمع", "كلُّ الناس"):
            self.assertEqual(connected_speech(phrase), phrase)

    def test_mixed_retains_source_and_only_crops_verified_shots(self):
        for yes, verdict in [(2, "mixed"), (0, "absent"), (1, "absent")]:
            frames = [{"speaker_visible": "yes" if i < yes else "no"} for i in range(5)]
            deps = render.Deps(speaker_shown=lambda *args: frames)
            scene = {"speaker_name": "مراسلة", "kind": "clip"}
            clip = {"seconds": 27, "file": "source.mp4"}
            meta = {}
            with patch.object(render, "_speaker_shots", return_value=[]) as shots:
                render._screen_check({"scenes": [scene]}, {0: clip}, self.cfg, deps, [], meta)
            self.assertEqual(meta["screen_check"][0]["verdict"], verdict)
            self.assertEqual(bool(scene.get("audio_only")), yes < 2)
            self.assertEqual(bool(clip.get("split_screen")), yes == 2)
            self.assertEqual(shots.called, yes == 2)

    def test_solo_and_group_edges(self):
        fade = render.transition_seconds(self.cfg)
        for enter, exit in [(True, True), (True, False), (False, True)]:
            times = reel_spark.edge_times(5, fade, self.cfg, enter=enter, exit=exit)
            self.assertAlmostEqual(times["full"], fade + .46 if enter else 0)
            self.assertAlmostEqual(times["close0"], 5 - fade - .46 if exit else 5)
        self.assertIsNone(reel_spark.edge_times(1, fade, self.cfg, enter=True, exit=True))
        self.assertIsNone(reel_spark.edge_times(5, fade, self.cfg, enter=False, exit=False))

    def test_point_beam_and_vertical_reveal_in_rendered_layers(self):
        from copy import deepcopy
        from PIL import Image

        cfg = deepcopy(self.cfg)
        cfg["reel"]["render"].update(width=320, height=568)
        frame = (40, 80, 240, 260)
        times = reel_spark.edge_times(4, .35, cfg, enter=True, exit=True)
        with TemporaryDirectory() as folder:
            built = reel_spark.build(0, 4, times, frame, (0, 0), (0, 0), None, cfg, Path(folder), 30)
            layers = sorted(Path(folder).glob("spark*_fx_*.png"))
            self.assertEqual(len(layers), built["frames"])
            for sequence in (layers, layers[::-1]):
                boxes = []
                for path in sequence[:10]:
                    with Image.open(path) as image:
                        boxes.append(image.crop((25, 65, 295, 355)).getbbox())
                for idx, box in enumerate(boxes):
                    self.assertIsNotNone(box, idx)
                sizes = [(r-l, b-t) for l, t, r, b in boxes]
                self.assertLess(sizes[0][0], 25)
                self.assertTrue(any(w > 180 and h < 25 for w, h in sizes))
                self.assertGreater(sizes[-1][1], 100)
