"""Check source reuse without contacting any model or publishing issues."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src import meta_qa, reel_source_cache
from src.config import load_config


class SourceCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = load_config()
        self.q = self.cfg.path("youtube.meta_topics.qa")
        self.topic = {"id": "topic", "title": "خبر", "videos": [
            {"video_id": str(i), "channel": str(i), "minutes": 10 - i} for i in range(7)]}
        self.meta = {"duration_seconds": 200, "description": "ضيوف"}
        self.data = {"date": "2026-12-12"}
        for name, value in (("_private_dir", self.root), ("video_meta", self.meta)):
            stub = patch.object(meta_qa, name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        stub = patch("src.gemini_bites.extract", side_effect=self.answer)
        self.model = stub.start()
        self.addCleanup(stub.stop)

    @staticmethod
    def answer(vid, *args, **kwargs):
        return {"bites": [{"bite_id": vid + ":g1", "speaker": "ضيف", "text_ar": "خاص"}],
                "cost": .15, "finish": "STOP"}

    def extract(self, refresh=False):
        return reel_source_cache.extract(self.root, "0", self.topic["title"], self.meta, self.cfg,
                                         "test-secret", None, refresh=refresh)

    def test_only_matching_requests_reused(self):
        self.assertFalse(self.extract()[1])
        self.assertTrue(self.extract()[1])
        self.assertFalse(self.extract(refresh=True)[1])
        self.topic["title"] = "خبر آخر"
        self.assertFalse(self.extract()[1])
        self.meta["duration_seconds"] += 5
        self.assertFalse(self.extract()[1])
        self.meta["description"] = "ضيف آخر"
        self.assertFalse(self.extract()[1])
        self.q["gemini"]["model"] = "another-model"
        self.assertFalse(self.extract()[1])
        self.q["gemini"]["system"] += "!"
        self.assertFalse(self.extract()[1])
        self.assertEqual(self.model.call_count, 7)
        self.assertTrue(all("test-secret" not in p.read_text() for p in self.root.rglob("*.json")))

    def test_corruption_expiry_disabled_and_write_failure(self):
        self.extract()
        path = next(self.root.rglob("*.json"))
        path.write_text("{")
        self.assertFalse(self.extract()[1])
        entry = json.loads(path.read_text())
        entry["at"] = (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
        path.write_text(json.dumps(entry))
        self.assertFalse(self.extract()[1])
        entry = json.loads(path.read_text())
        entry["result"]["bites"][0]["speaker"] = "آخر"
        path.write_text(json.dumps(entry))
        with patch.object(Path, "replace", side_effect=OSError):
            self.assertFalse(self.extract()[1])
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.q["bites_cache_hours"] = 0
        self.assertFalse(self.extract()[1])
        self.assertFalse(self.extract()[1])

    def test_no_cache_for_failures_empty_and_partial(self):
        for extra in ({"error": "timeout"}, {"bites": []}, {"finish": "MAX_TOKENS"},
                      {"split": [{"result": "ok"}, {"result": "blocked"}]}):
            self.model.side_effect = None
            self.model.return_value = dict(self.answer("0"), **extra)
            self.assertFalse(self.extract()[1])
            self.assertFalse(list(self.root.rglob("*.json")))

    def test_restart_after_quota_retains_seven_distinct_sources(self):
        self.topic["videos"].append(dict(self.topic["videos"][0]))
        with patch("src.gemini.exhausted", side_effect=lambda: self.model.call_count >= 2), \
                patch("src.gemini.quota_reason", return_value="quota"):
            _, _, reason = meta_qa.gemini_topic_bites(self.topic, self.data, self.cfg, "key")
            self.assertEqual(reason, "gemini")
        with patch("src.gemini.exhausted", return_value=False), \
                patch("src.meta_original.find_originals", side_effect=lambda bites, *a, **k: bites):
            stats = {}
            bites, failures, reason = meta_qa.gemini_topic_bites(self.topic, self.data, self.cfg, "key", stats=stats)
        self.assertFalse(failures or reason)
        self.assertEqual([b["video_id"] for b in bites], list("0123456"))
        self.assertEqual(self.model.call_count, 7)
        self.assertEqual(stats["gemini_cost"], .75)
        self.assertEqual(sum(bool(r.get("cached")) for r in stats["videos"]), 2)
        self.assertNotIn("خاص", json.dumps(stats, ensure_ascii=False))

    def test_topic_cache_excludes_failures_and_tracks_inputs(self):
        now = datetime.now(timezone.utc)
        stats = {"videos": [{"video_id": "0"}]}
        args = (self.topic, self.cfg, now)
        meta_qa.save_bites_cache(self.topic, [{"b": 1}], [{"error": "fail"}], self.cfg, now, stats)
        self.assertIsNone(meta_qa.load_bites_cache(*args))
        meta_qa.save_bites_cache(self.topic, [{"b": 1}], [], self.cfg, now, stats, date=self.data["date"])
        self.assertTrue(meta_qa.load_bites_cache(*args, date=self.data["date"]))
        self.meta["duration_seconds"] += 1
        self.assertIsNone(meta_qa.load_bites_cache(*args, date=self.data["date"]))
        self.meta["duration_seconds"] -= 1
        self.topic["videos"].pop()
        self.assertIsNone(meta_qa.load_bites_cache(*args, date=self.data["date"]))

    def test_trial_counts_context_and_relays_without_changing_choices(self):
        rows = self.topic["videos"]
        answers = [{"n": 1, "selected": True}, {"n": 2, "selected": False}]
        kept = [{"video_id": "original", "original_of": {"video_id": "5"}}, {"video_id": "6"}]
        trial = meta_qa.source_trial(rows, [{"answers": answers}], [{"n": 2, "selected": True}], kept, 5)
        self.assertEqual(trial, {"limit": 5, "later_sources": 2, "selected_answers": 1, "selected_context": 1})
        self.assertTrue(answers[0]["selected"])
        self.assertFalse(answers[1]["selected"])
