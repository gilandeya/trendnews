import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import reel_discovery as discovery
from src.config import load_config


def video(title, channel="الميادين", when="2026-12-12T23:00:00Z", **fields):
    return dict(channel=channel, title=title, published=when, duration_seconds=800, bloc="arabic", **fields)


class DiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_expands_at_selection_only_and_respects_edition(self):
        topic = {"title": "حصار مدينة تعز", "videos": [
            {"video_id": "a", "channel": "الجزيرة"}, {"video_id": "b", "channel": "العربية"},
            {"video_id": "a", "channel": "الجزيرة"}, {"video_id": "unknown"}, {"video_id": "old"}]}
        saved = copy.deepcopy(topic)
        first = {"a": video("حصار تعز", "الجزيرة", "2026-12-12T02:00:00Z"),
                 "old": video("حصار تعز", when="2026-12-12T01:59:59Z"),
                 "b": video("أخبار تعز", "العربية")}
        second = {"other": video("ملفات | صعدة وتعز والحديدة"),
                  "wrong": video("تعزيز التعاون الدولي"), "expired": video("حصار تعز", when="2026-12-13T02:00:00Z"),
                  "live": video("حصار تعز", live=True), "irrelevant": video("حصار مدينة أخرى")}
        with tempfile.TemporaryDirectory() as tmp, patch.object(discovery.youtube_meta_probe, "probe_dir", return_value=Path(tmp)):
            for day, records in ((12, first), (13, second)):
                Path(tmp, f"2026-12-{day}.json").write_text(json.dumps({"videos": records}))
            found = discovery.expand(topic, {"date": "2026-12-13"}, self.cfg)
        self.assertEqual([v["video_id"] for v in found], ["a", "b", "other"])
        self.assertTrue(found[-1]["library_candidate"])
        self.assertNotIn("description", found[-1])
        self.assertEqual(topic, saved)

    def test_no_single_unsupported_term_or_cross_chapter_match(self):
        library = {"good": video("نقاش", chapters=[{"start": 0, "title": "حصار تعز"}]),
                   "split": video("نقاش", chapters=[{"start": 0, "title": "حصار"}, {"start": 300, "title": "تعز"}]),
                   "one": video("مستجدات تعز")}
        with patch.object(discovery, "_library", return_value=library):
            found = discovery.expand({"title": "حصار تعز"}, {"date": "2026-12-13"}, self.cfg)
        self.assertEqual([v["video_id"] for v in found], ["good"])

    def test_person_and_country_do_not_collapse_two_topics(self):
        other = {"title": "رئاسة آيزنكوت للحكومة الإسرائيلية"}
        topic = {"title": "العلاقات بين إسرائيل وإيران في عهد آيزنكوت"}
        with patch.object(discovery, "_library", return_value={"a": video("إسرائيل في عهد آيزنكوت")}):
            self.assertEqual(discovery.expand(topic, {"date": "2026-12-13", "topics": [other]}, self.cfg), [])
