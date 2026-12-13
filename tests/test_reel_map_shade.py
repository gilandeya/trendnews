import unittest

from src import reel_map
from src.config import load_config


class MapShadeTests(unittest.TestCase):
    def test_narration_unchanged_and_coast_visible_below(self):
        cfg = load_config()
        shade = reel_map.text_shade(cfg).getchannel("A")
        width, height = shade.size
        safe = cfg.path("reel.render.safe")
        band = cfg.path("reel.maps.text_shade")
        start = height - safe["bottom"]
        profile = [shade.getpixel((width // 2, y)) for y in range(height)]
        for y in range(start + 1):
            expected = reel_map.ease((y - band["from_y"]) / (band["to_y"] - band["from_y"]))
            self.assertEqual(profile[y], int(255 * band["alpha"] * expected))
        self.assertEqual(profile[start:], sorted(profile[start:], reverse=True))
        self.assertEqual(profile[safe["caption_top"]], int(255 * band["alpha"] / 2))
        self.assertEqual(profile[-1], profile[safe["caption_top"]])

    def test_no_reserved_bottom_preserves_existing_shade(self):
        cfg = load_config()
        cfg["reel"]["render"]["safe"] = {}
        shade = reel_map.text_shade(cfg)
        self.assertEqual(shade.getpixel((0, shade.height - 1))[3],
                         int(255 * cfg.path("reel.maps.text_shade.alpha")))
