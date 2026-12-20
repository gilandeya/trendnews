import unittest
from unittest.mock import patch

from src import reel_sequence as seq, reel_render as rr, reel_review, reel_figures
from src.config import load_config


class SequenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_panel_members_and_retimed_insert_on_actual_clock(self):
        clips = {1: {"seconds": 11}, 2: {"seconds": 16, "cinematic_inserts": [
            {"kind": "map", "source": "كوبا", "start": 4}]}}
        script = {"scenes": [{}, {"speaker_name": "مجهول", "channel_display": "قناة"},
                              {"speaker_verified": True, "speaker_name": "ضيف"}]}
        seq.assign([(1, {}), (2, {})], clips, 1)
        meta = {"visual_marks": [{"slot": 0, "offset": 2, "kind": "figure", "label": "صورة"}]}
        records = seq.timeline(["narration", "panel", "closing"], [0, 7, 34], 1.1, clips, script, meta)
        self.assertEqual([r["at"] for r in records], [0, 1.82, 6.36, 16.36, 20, 30.91])
        self.assertEqual(records[2]["label"], "قناة")
        self.assertEqual(records[3]["label"], "ضيف")
        self.assertEqual(rr._saved_render_fields({}, {"timeline": records})["render_timeline"], records)
        body = reel_review.build_body({"id": "abc", "script": script, "render_timeline": records}, self.cfg)
        self.assertIn("`00:20` خريطة كوبا", body)
        self.assertNotIn("مجهول", body)
        self.assertFalse(seq.review_lines([]))

    def test_atlas_is_local_and_handles_missing_map(self):
        with patch.object(seq.reel_map, "countries", side_effect=OSError):
            image = seq.atlas("كوبا", self.cfg)
        self.assertGreater(image.width, self.cfg.path("reel.render.width"))
        self.assertGreater(len(image.getcolors()), 1)

    def test_motion_and_reversals(self):
        self.assertEqual(seq.pan(0, 12, 0, 0), "0")
        self.assertIn("cos", seq.pan(100, 14, 200, 5))
        self.assertIn("cos", reel_figures.zoom_filter(180, 200, 4, self.cfg))
        self.assertIn("cos", rr._bg_crop(self.cfg, (15, 20, 30), 4, None))
        self.assertNotIn("cos", rr._bg_crop(self.cfg, (15, 20, 30), 4, "track"))
