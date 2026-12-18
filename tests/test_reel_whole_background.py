import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src import config, reel_cartoon as c, store


class WholeBackgroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config.load_config()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "DRAFTS_DIR", root))
        self.enterContext(patch.object(store, "draft_dir", return_value=root / "day"))
        self.img = Image.new("RGB", (300, 200), "ivory")
        self.img.paste("navy", (40, 30, 240, 160))
        concept = dict(idea_ar="فكرة", basis_ar="1", prompt_en="test", relations=[], pieces=[
            dict(name_ar="صندوق", element_en="box", trigger_ar="صندوق", enter="bottom", z=0)])
        self.enterContext(patch.object(c, "brief_concept", return_value=(concept, "")))
        self.gen = self.enterContext(patch.object(c, "_gen_image", return_value=(self.img, .01, "")))
        self.isolate = self.enterContext(patch.object(c, "_isolate"))
        self.read = self.enterContext(patch.object(c, "read_scene", return_value={"verdict": "match"}))
        self.rec = {"status": "none"}
        self.draft = dict(id="abc", script={"title": "هل هذا صندوق؟"}, cartoon_brief={"text": "صندوق"},
                          hook_cartoon=self.rec)

    def test_approved_whole_canvas(self):
        self.assertEqual(c._plan_scene(self.draft, self.cfg, None, "fake", self.rec), "ready")
        self.read.assert_called_once()
        self.isolate.assert_not_called()
        self.assertEqual(self.rec["mode"], "whole")
        self.assertAlmostEqual(self.rec["cost_usd"], self.gen.call_count * .01)
        self.assertFalse(c.parse_ok("\n".join(c.review_lines(self.draft, self.cfg))))
        self.assertIsNone(c.usable(self.draft, self.cfg))
        self.rec["approved"] = True
        piece, = c.usable(self.draft, self.cfg)
        self.assertTrue(piece["canvas"])
        with Image.open(piece["file"]) as img:
            self.assertEqual(img.convert("RGB").tobytes(), self.img.tobytes())

    def test_non_match_or_error_never_saved(self):
        for result in ({"error": "network"}, {"verdict": "unsafe"}, {"verdict": "unclear"}):
            self.read.return_value = result
            self.assertEqual(c._plan_scene(self.draft, self.cfg, None, "fake", self.rec), "stop")
            self.assertNotIn("path", self.rec)
        self.isolate.assert_not_called()

    def test_blank_or_key_color_rejected_locally(self):
        self.assertFalse(c._whole_candidate(Image.new("RGB", (100, 100), "white"), self.cfg))
        self.img.paste("magenta", (0, 0, 50, 50))
        self.assertFalse(c._whole_candidate(self.img, self.cfg))
