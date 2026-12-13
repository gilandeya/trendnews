import io
import unittest
from unittest.mock import patch

from PIL import Image

from src import reel_render as rr
from src.config import load_config


class MixedShotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()
        buf = io.BytesIO()
        Image.new("RGB", (320, 180)).save(buf, "JPEG")
        cls.frame = buf.getvalue()

    def shots(self, boxes, votes=("no", "no", "yes", "split", "split")):
        clip = {"file": "studio.mp4", "seconds": 15, "trim": (5, 20)}
        frames = [{"speaker_visible": v, "center_x": .5} for v in votes]
        with patch.object(rr, "_scene_cuts", return_value=[10., 15.]), \
                patch.object(rr, "_screen_jpegs", return_value=[self.frame] * 3) as reads, \
                patch.object(rr.imaging, "face_boxes", side_effect=boxes):
            result = rr._speaker_shots(clip, [6., 9., 12., 16., 19.], frames, self.cfg)
        return result, reads

    def test_single_studio_sample_recovers_only_studio(self):
        shots, reads = self.shots([[(144, 44, 32, 44)]] * 3)
        self.assertEqual(shots, [(5., 10., .5)])
        reads.assert_called_once()
        self.assertTrue(all(10 < t < 15 for t in reads.call_args.args[1]))

    def test_no_crop_on_uncertainty(self):
        center = [(144, 44, 32, 44)]
        for bad in ([], center * 2, [(140, 34, 25, 10)], [(260, 34, 32, 42)], OSError("decoder")):
            with self.subTest(bad=bad):
                self.assertFalse(self.shots([center, bad, center])[0])

    def test_split_and_conflicting_evidence_never_request_local_replacement(self):
        for votes in (["split"] * 5, ["yes", "no", "unsure", "split", "split"]):
            shots, reads = self.shots([], votes)
            self.assertFalse(shots)
            reads.assert_not_called()

    def test_frozen_frames_cannot_count_as_confirmation(self):
        clip = {"file": "x", "freeze": {"src0": 3, "src1": 3.5, "pre": 2.5}}
        with patch.object(rr, "_screen_jpegs") as reads:
            self.assertFalse(rr._local_shot_centers(clip, 0., 5., .5, self.cfg))
            reads.assert_not_called()
