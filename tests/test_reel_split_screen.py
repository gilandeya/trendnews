import shutil
import subprocess
import unittest
from unittest.mock import Mock

from src import reel_render
from src.config import load_config


class SplitScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def check_clip(self, verdicts):
        scene = {"kind": "clip", "speaker_name": "ضيف", "point_id": "p"}
        clip = {"file": "source.mp4", "seconds": 10}
        check = Mock(return_value=[{"speaker_visible": v} for v in verdicts])
        notes, meta = [], {}
        reel_render._screen_check({"scenes": [scene]}, {0: clip}, self.cfg,
                                  reel_render.Deps(speaker_shown=check), notes, meta)
        check.assert_called_once()
        return scene, clip, notes, meta

    def test_confirmed_split_counts_as_visible(self):
        scene, clip, notes, meta = self.check_clip(["yes", "split", "split", "no", "no"])
        self.assertTrue(clip["split_screen"])
        self.assertFalse(scene.get("audio_only"))
        self.assertEqual(meta["screen_check"][0]["split"], 2)
        self.assertIn("مقسومة", notes[0])

    def test_partial_split_stays_wide(self):
        scene, clip, _, meta = self.check_clip(["split", "yes", "no", "no", "no"])
        self.assertFalse(scene.get("audio_only"))
        self.assertTrue(clip["split_screen"])
        self.assertEqual(meta["screen_check"][0]["verdict"], "mixed")

    def test_one_sighting_still_uses_audio(self):
        scene, clip, _, _ = self.check_clip(["split", "no", "no", "no", "no"])
        self.assertTrue(scene["audio_only"])
        self.assertFalse(clip.get("split_screen"))

    def test_incomplete_or_invalid_response_cannot_replace_video(self):
        for votes in (["no"], ["no"] * 4 + ["bad"]):
            scene, clip, _, meta = self.check_clip(votes)
            self.assertFalse(scene.get("audio_only"))
            self.assertNotIn("screen_check", meta)

    def test_normal_speaker_keeps_tracking(self):
        scene, clip, _, _ = self.check_clip(["yes"] * 5)
        self.assertFalse(clip.get("split_screen"))
        self.assertFalse(scene.get("audio_only"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_both_edges_and_motion_survive_in_tile_and_window(self):
        scene, clip, _, _ = self.check_clip(["split"] * 5)
        boxes = [(0, 0, 120, 120), (0, 0, 240, 180)]
        filters = reel_render._panel_crops(clip, {}, scene, 0, *boxes, self.cfg, reel_render.Deps(), [])
        for expr, (_, _, w, h) in zip(filters, boxes):
            raw = subprocess.check_output([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                "testsrc2=size=320x180:rate=5,drawbox=0:0:32:180:red:t=fill,drawbox=288:0:32:180:lime:t=fill",
                "-vf", expr, "-frames:v", "2", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
            size = w * h * 3
            self.assertEqual(len(raw), 2 * size)
            self.assertNotEqual(raw[:size], raw[size:])
            for offset in (0, size):
                start = offset + (h // 2) * w * 3
                self.assertGreater(raw[start + 3 * 3], 200)
                self.assertGreater(raw[start + (w - 4) * 3 + 1], 200)

    def test_storyboard_reuses_reviewed_map_and_portrait(self):
        from src import reel_script, youtube_publish
        plan = [
            {"scene": 0, "text": "توقفت الرحلات في مصر.", "map": {"countries": ["مصر"]}, "visual": "مطار"},
            {"scene": 1, "text": "تحدث أحمد سالم.", "person": {"name_ar": "أحمد سالم"}, "visual": "منصة"},
        ]
        scenes = [{"kind": "narration", "role": "opening", "text": p["text"]} for p in plan]
        draft = {"script": {"version": 2, "scenes": scenes}, "broll_plan": plan}
        visuals = {}
        details = youtube_publish._reel_broll_lines(draft, {"broll_line": "{tail}"}, self.cfg, visuals=visuals)
        page = "\n".join(reel_script.storyboard_lines(draft, self.cfg, visuals=visuals))
        for label in ("خريطة: مصر", "صورة أحمد سالم"):
            self.assertIn(label, "\n".join(details))
            self.assertIn(label, page)
        self.assertNotIn("مطار", page)
