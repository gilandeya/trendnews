import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import reel_cinematic as director, reel_render as render
from src.config import load_config


class GuestInserts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_map_on_mention_only(self):
        text = "في البداية عرض الضيف التفاصيل ثم تحدث عن كوبا وفنزويلا"
        times = list(range(len(text.split())))
        span, kind, resolved = director._plan(text, times, 16, {}, set(), self.cfg)
        self.assertEqual(kind, "map")
        self.assertTrue(span[0] < 8 < span[1] < 15)
        self.assertIn("كوبا", director.reel_map.summary(resolved, self.cfg))
        self.assertFalse(director._plan(text, [0]*len(times), 16, {}, set(), self.cfg))

    def test_only_assigned_footage_with_matching_description(self):
        text = "قبل ساعات من الإعلان بدأت مراسم توقيع اتفاقية السلام"
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "cut.mp4"
            f.touch()
            win = dict(video_id="source", channel="channel", start=1, end=5, desc="مراسم توقيع اتفاقية السلام")
            scenes = {1: [dict(win=win, clip=f)]}
            def choose():
                return director._plan(text, list(range(len(text.split()))), 16, scenes, set(), self.cfg)
            self.assertEqual(choose()[1], "footage")
            win["fallback"] = True
            self.assertIsNone(choose())
            win.update(fallback=False, desc="مراسم أخرى")
            self.assertIsNone(choose())

    def test_insert_does_not_mask_real_face_loss(self):
        clip = {"cinematic_insert": {"start": 4, "end": 7}}
        self.assertEqual(director.exclude_cutaway([[1, 10]], clip, self.cfg), [[1,4],[7,10]])
        self.assertFalse(director.exclude_cutaway([[4,7]], clip, self.cfg))

    def test_optional_failure_and_guardrails(self):
        script = {"scenes": [dict(kind="clip", quote_arabic="في كوبا")]*3}
        clips = {0: dict(seconds=7), 1: dict(seconds=15, audio_only=True), 2: dict(seconds=15)}
        with patch.object(director, "_prepare", side_effect=RuntimeError) as prepare:
            director.direct(script, clips, {}, self.cfg, Mock(), Path("."), [], {}, lambda *a: [0, 6],
                            (0, 0, 540, 500))
            prepare.assert_called_once()
        self.assertFalse(any("cinematic_insert" in c for c in clips.values()))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_event_insert_is_silent_and_short_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "footage.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=160x160:r=30:d=4", "-f", "lavfi", "-i",
                            "sine=d=4", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
            deps = render.Deps(run=render._run, probe=render.probe_duration)
            win = dict(video_id="example", start=.5)
            item = dict(win=win, clip=src, cexpr="null", wstart=0)
            def prepare():
                return director._prepare(((4, 7), "footage", item), "", (0, 0, 128, 100),
                                         self.cfg, deps, tmp, 3)
            result = prepare()
            self.assertEqual(render.probe_streams(result["file"]), {"video"})
            win["start"] = 2
            with self.assertRaisesRegex(ValueError, "truncated"):
                prepare()
