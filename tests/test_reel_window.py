"""The storyboard, render and publication share one fixed edition."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from src import meta_original, publish, reel_render, reel_window as rw
from src.config import load_config


class WindowTests(unittest.TestCase):
    day = "2026-12-13"
    fresh = "2026-12-12T02:00:00Z"
    stale = "2026-12-12T01:59:59Z"

    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_fixed_istanbul_day(self):
        self.assertEqual(rw.edition_date(datetime(2026, 1, 1, 1, 59, tzinfo=timezone.utc)), "2025-12-31")
        self.assertEqual(rw.edition_date(datetime(2026, 1, 1, 2, tzinfo=timezone.utc)), "2026-01-01")
        for t in (self.fresh, "2026-12-13T04:59:59.999+03:00", "2026-12-12T22:00:00-03:00"):
            self.assertTrue(rw.in_window(t, self.day))
        for t in (self.stale, "2026-12-13T02:00:00Z", None, "", "bad", "2026-12-12T16:00"):
            self.assertFalse(rw.in_window(t, self.day))

    def test_metadata_and_original(self):
        self.assertTrue(rw.bite_eligible({"published_at": self.fresh}, self.day))
        self.assertFalse(rw.bite_eligible({"published": self.fresh}, self.day, {"publishedAt": self.stale}))
        self.assertFalse(rw.bite_eligible({"published": self.fresh, "original_published": self.stale}, self.day))
        text = "we will not accept this deal at all"
        relay = {"video_id": "R", "published": self.fresh, "text_original": text}
        data = {"found": True, "start": "00:10", "end": "00:25", "text_original": text}
        cand = {"video_id": "C", "channel": "CNN", "duration": 600, "published": self.stale}
        bite, reason = meta_original.decide(data, relay, cand, self.cfg)
        self.assertIsNotNone(bite, reason)
        self.assertFalse(rw.bite_eligible(bite, self.day))
        self.assertEqual(rw.publication(bite), self.stale)

    def test_filter_before_paid_lookup(self):
        relay = {"video_id": "R", "setting": "other_channel", "speaker": "Guest", "source_channel": "CNN"}
        search = Mock(return_value=[{"video_id": "V", "channel": "CNN", "published": self.fresh}])
        with patch.object(meta_original, "search_queries", return_value=[]), patch("src.gemini.generate") as paid:
            got = meta_original.find_originals([relay], self.day, self.cfg, "test", search=search,
                details=lambda ids: {"V": {"published": self.stale}}, topic={"auto_editorial": True})
        paid.assert_not_called()
        self.assertEqual(got, [relay])
        self.assertEqual(search.call_args.args[1:3], (self.fresh, "2026-12-13T02:00:00Z"))

    def test_context_is_exempt_and_legacy_is_unchanged(self):
        clip = {"kind": "clip", "video_published": self.fresh}
        script = {"scenes": [dict(clip, role="context", video_published=self.stale), clip]}
        self.assertFalse(rw.draft_error({"editorial_date": self.day, "script": script}))
        clip.clear()
        self.assertTrue(rw.draft_error({"editorial_date": self.day, "script": script}))
        self.assertFalse(rw.draft_error({"script": script}))

    def test_render_and_publish_block_stale(self):
        draft = {"id": "sample", "editorial_date": self.day, "reel_file": "sample.mp4",
                 "script": {"scenes": [{"kind": "clip", "video_published": self.stale}]}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(reel_render, "_render") as render, \
                patch.object(publish.facebook, "publish_reel") as send, \
                patch.object(publish, "reel_data_root", return_value=Path(tmp)), \
                patch.object(publish.store, "update_draft", return_value=draft):
            (Path(tmp) / draft["reel_file"]).touch()
            path = Path(tmp) / "sample.json"
            self.assertFalse(publish.publish_reel_draft(path, draft, self.cfg)[0])
            result = reel_render.render_draft(path, draft, self.cfg, reels_dir=Path(tmp))
            self.assertEqual(result["render_status"], "failed")
            self.assertIn("نافذة الإصدار", result["render_error"])
            render.assert_not_called()
            send.assert_not_called()
