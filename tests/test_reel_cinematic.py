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

    def test_distinct_mentions_have_guest_between_them(self):
        words = ["تفاصيل"] * 28
        words[5], words[14], words[23] = "كوبا", "فنزويلا", "كوبا"
        text = " ".join(words)
        clips = {0: {"seconds": 28}}
        meta = {}
        def prepare(plan, excerpt, frame, cfg, deps, tmp, idx):
            (a, b), kind, data = plan
            self.assertEqual(len(excerpt.split()), 4)
            return dict(start=a, end=b, file=str(idx), source=director.reel_map.summary(data, cfg), kind=kind)
        with patch.object(director, "_prepare", side_effect=prepare):
            director.direct({"scenes": [dict(kind="clip", quote_arabic=text)]}, clips, {}, self.cfg, None,
                            Path("."), [], meta, lambda *args: list(range(28)), (0,0,128,100))
        inserts = clips[0]["cinematic_inserts"]
        self.assertEqual([r["source"] for r in inserts], ["كوبا", "فنزويلا"])
        self.assertNotIn("file", meta["cinematic_inserts"][0])
        self.assertGreaterEqual(inserts[1]["start"] - inserts[0]["end"], 3)
        self.assertEqual(director.exclude_cutaway([[1, 26]], clips[0], self.cfg),
                         [[1,4.2], [8.2,13.2], [17.2,26]])
        self.assertNotEqual(inserts[0]["file"], inserts[1]["file"])
        graph = []
        end = director.overlay(graph, Mock(side_effect=[1,2]), "base", [(0,{})], clips, [2], (0,0,128,100), self.cfg)
        self.assertIn("6.200", graph[0])
        self.assertIn("[guest0_0]", graph[1])
        self.assertEqual(end, "guest0_1")

    def test_uncertain_footage_and_invalid_metadata_do_not_displace_map(self):
        text = "تحدث الضيف طويلا اليوم عن كوبا ولم تبدأ مراسم توقيع اتفاقية السلام"
        win = dict(video_id="x", channel="channel", start=1, end=5, desc="مراسم توقيع اتفاقية السلام")
        shots = {1: [dict(win=win, clip=__file__)]}
        def choose():
            return director._plan(text, list(range(len(text.split()))), 18, shots, set(), self.cfg)
        self.assertEqual(choose()[1], "map")
        text = text.replace("ولم تبدأ", "وبالفعل بدأت")
        win["desc"] = "لقطات أرشيفية لمراسم توقيع اتفاقية السلام"
        self.assertEqual(choose()[1], "map")
        win.update(desc="مراسم توقيع اتفاقية السلام", start=None)
        self.assertEqual(choose()[1], "map")

    def test_crowded_or_impossible_timecodes(self):
        words = ["تفاصيل"] * 20
        words[5], words[10] = "كوبا", "فنزويلا"
        def choices(times):
            return director._plans(" ".join(words), times, 20, {}, set(), self.cfg)
        self.assertEqual(len(choices(list(range(20)))), 1)
        self.assertFalse(choices([5, 10]))
        self.assertFalse(choices(list(reversed(range(20)))))
