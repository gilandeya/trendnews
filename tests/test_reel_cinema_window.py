import shutil
import subprocess
import unittest

from src.config import load_config
from src import reel_cinema_window as cinema, reel_render as render, reel_spark


class CinemaWindow(unittest.TestCase):
    def test_production_layout_and_rollback(self):
        cfg = load_config()
        original = render.panel_layout(1, cfg)["frame"]
        active = cinema.profile(cfg)
        x, y, width, height = render.panel_layout(1, active)["frame"]
        self.assertEqual((x, width), (0, cfg.path("reel.render.width")))
        self.assertEqual(render.band_top(active), y + height)
        self.assertLessEqual(y + height + active.path("reel.render.band.height"),
                             active.path("reel.render.safe.caption_top"))
        self.assertLessEqual(y + height,
                             active.path("reel.render.height") - active.path("reel.render.safe.bottom"))
        self.assertEqual(render._panel_blink_frames(active), 0)
        self.assertEqual(render.panel_layout(1, cfg)["frame"], original)
        cfg.path("reel.render.cinematic")["enabled"] = False
        self.assertIs(cinema.profile(cfg), cfg)
        self.assertGreater(render._panel_blink_frames(cfg), 0)

    def test_speaker_bar_touches_like_circle_in_phone_crop(self):
        cfg = load_config()
        active = cinema.profile(cfg)
        b = cfg.path("reel.render.band")
        anchor = b["like_button"]["x"] - b["like_button"]["r"]
        bar, _ = reel_spark.band_boxes(active)
        self.assertEqual(bar[0], anchor)
        self.assertEqual(render.band_text_right(active), anchor - b["text_gap"])
        # 590 px phone viewport, 1163 px visible video height, centred cover.
        right = 590 / 2 + (bar[2] - 1080 / 2) * 1163 / 1920
        self.assertAlmostEqual(right, 524, delta=1)
        for verified in (True, False):
            scene = dict(speaker_verified=verified, speaker_name="لقاء مكي", channel="الجزيرة")
            _, layer = render.frame_clip_layers(active, scene)
            y = (bar[1] + bar[3]) // 2
            color = layer.getpixel((bar[0], y))
            self.assertEqual(layer.getpixel((bar[2], y)), color)
            self.assertNotEqual(layer.getpixel((bar[2]+1, y)), color)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_aperture_reveals_center_and_returns_to_background(self):
        cfg = cinema.profile(load_config())
        graph = []
        label, _ = cinema.window(graph, "0:v", 0, 1, "null", 0, 2, (0, 12, 100, 100), cfg)
        data = subprocess.check_output([
            "ffmpeg", "-v", "error", "-filter_complex_threads", "1",
            "-f", "lavfi", "-i", "color=black:s=100x124:r=30:d=2",
            "-f", "lavfi", "-i", "color=white:s=100x100:r=30:d=2",
            "-filter_complex", ";".join(graph), "-map", f"[{label}]",
            "-pix_fmt", "gray", "-f", "rawvideo", "-"], timeout=20)
        self.assertEqual(len(data), 12400 * 60)
        def lit_rows(i):
            return sum(x > 170 for x in data[12400*i + 50:12400*(i+1):100])
        self.assertEqual(lit_rows(0), 0)
        self.assertTrue(30 < lit_rows(7) < 65)
        self.assertGreaterEqual(lit_rows(30), 95)
        self.assertLess(lit_rows(59), 5)
