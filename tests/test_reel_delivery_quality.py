import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src import reel_quality as qa
from src.config import load_config


class DeliveryChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def inspect(self, signals, clip):
        return qa.delivery_checks({"signals": signals}, self.cfg, ["hook", "panel", "closing"],
                                  [0, 5, 30], 1., {2: clip})

    def test_skip_stills_and_inserts_in_retimed_panel(self):
        clip = dict(delivery_slot=(1, 1), seconds=15., freeze=dict(pre=1., post=2.),
                    cinematic_inserts=[dict(start=4., end=7.), dict(start=10., end=12.)])
        windows = list(qa._moving_windows(["hook", "panel"], [0., 5.], 1.05, {2: clip}))
        self.assertEqual(windows, [(7/1.05, 10/1.05), (13/1.05, 16/1.05), (18/1.05, 19/1.05)])
        signals = {"freezes": [(0., 5.), (10., 13.), (16., None)]}
        self.assertFalse(self.inspect(signals, clip))
        for kind in ("audio_only", "contained_portrait"):
            self.assertFalse(self.inspect({"freezes": [(0., None)]}, {**clip, kind: True}))

    def test_reject_broken_clocks_warn_for_small_drift(self):
        def check(start, duration):
            streams = [dict(codec_type="audio", start_time=start, duration=duration, nb_read_frames=400),
                       dict(codec_type="video", start_time=0, duration=10, nb_read_frames=300)]
            return qa.delivery_checks({"streams": streams}, self.cfg, [], [], 1., {})
        self.assertEqual(check(.02, 10), [])
        self.assertEqual(len(check(0, 9.7)), 1)
        with self.assertRaisesRegex(qa.ReelQualityError, "نهاية"):
            check(0, 7)
        with self.assertRaisesRegex(qa.ReelQualityError, "بداية"):
            check(3, 7)
        self.assertEqual(len(self.inspect({"lufs": -35., "true_peak": .3}, {})), 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_final_media_freeze_and_audio_in_one_scan(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "still.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=144x256:d=5",
                            "-f", "lavfi", "-i", "sine=d=5", "-c:v", "libx264", "-c:a", "aac", str(path)],
                           check=True, timeout=20)
            info = qa.inspect_mp4(path, timeout=20)
            signals = info["signals"]
            self.assertLess(signals["true_peak"], 0)
            self.assertLess(signals["lufs"], 0)
            self.assertEqual(signals["freezes"], [(0., None)])
            notes = qa.delivery_checks(info, self.cfg, ["panel"], [0.], 1.,
                                       {2: dict(delivery_slot=(0, 0), seconds=5.)})
            self.assertTrue(any("0.0 إلى 5.0" in n for n in notes))
