from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from src import meta_topics as mt, review
from src.config import load_config


class GlobalSelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_fixed_window_and_short_interviews(self):
        now = datetime(2026, 12, 14, 23, tzinfo=timezone.utc)
        row = dict(channel="الجزيرة", duration_seconds=360, title="مقابلة مع خبير", published="2026-12-13T02:00:00Z")
        rows = {"a": row, "b": dict(row, title="خبر"), "c": dict(row, published="2026-12-14T02:00:00Z"),
                "d": dict(row, published="2026-12-13T01:59:59Z"), "e": dict(row, duration_seconds=119)}
        self.assertEqual([v["video_id"] for v in mt.eligible_videos(rows, self.cfg, now)], ["a"])

    def test_global_rank_duplicate_and_multiple_topics(self):
        items = [dict(video_id=str(i), channel=name, bloc=bloc, orientation=name, title="هذا عنوان فيديو طويل",
                      minutes=20) for i, (name, bloc) in enumerate([("a", "arabic"), ("b", "turkish"),
                                                                   ("a", "arabic"), ("c", "english")])]
        events = [{"title": "X", "members": [0, 1, 2, 2]}, {"title": "Y", "members": [0, 1, 3]},
                  {"title": "Z", "members": [0, 2]}]
        ranked = mt.score_events(events, items, self.cfg)
        self.assertEqual([e["title"] for e in ranked], ["Y", "X"])
        self.assertEqual(ranked[0]["reach"], 100)
        self.assertEqual(ranked[1]["episodes"], 2)
        self.assertEqual(ranked[1]["minutes"], 40)
        self.assertEqual(len(ranked[1]["videos"]), 3)

    def test_optional_note_only_on_selected_topic(self):
        data = mt.slim({"ranked": [dict(title=t, blocs=["arabic", "english"], orientations=2, minutes=21,
                                        channels=["A", "B"], episodes=2, reach=88, videos=[]) for t in ["أ", "ب"]]},
                       "2026-12-13")
        first, other = data["topics"]
        marker = f"<!-- angle:{first['id']} -->"
        body = mt.selection_body(data, self.cfg).replace("[ ]", "[x]", 1).replace(marker, marker + " ركز على السكان")
        self.assertIn("إسطنبول", body)
        with (patch.object(mt, "_load_public", return_value=data), patch.object(mt, "_save_public"),
              patch.object(mt, "_open_remaining"), patch.object(mt, "request_qa_run") as launch,
              patch.object(review, "update_issue_body"), patch.object(review, "close_issue"),
              patch.object(mt, "ensure_topic_issue") as create):
            mt.finalize(1, body, self.cfg)
            mt.finalize(1, body, self.cfg)
        self.assertEqual(first["editorial_note"], "ركز على السكان")
        self.assertTrue(first["auto_editorial"])
        self.assertNotIn("auto_editorial", other)
        launch.assert_called_once()
        create.assert_not_called()

    def test_retry_editorial_error_only_once_before_review(self):
        qa = {"status": "ready", "questions": [{"text": "ما الذي تغيّر؟"}]}
        topic = dict(id="abc", title="حدث", editorial_error="timeout", auto_editorial=True,
                     qa=qa, qa_requested_at="old", selected_from=9)
        data = {"date": "2026-12-13", "topics": [topic]}
        body = "<!-- meta-date:2026-12-13 -->\n- [x] **1. حدث** <!-- mtopic:abc -->\n<!-- angle:abc --> جديد"
        with (patch.object(mt, "_load_public", return_value=data), patch.object(mt, "_save_public"),
              patch.object(mt, "_open_remaining") as rest, patch.object(mt, "request_qa_run") as launch,
              patch.object(review, "update_issue_body") as update, patch.object(review, "close_issue")):
            mt.finalize(10, body, self.cfg)
            self.assertNotIn("editorial_error", topic)
            self.assertEqual(topic["qa"], qa)
            self.assertNotEqual(topic["qa_requested_at"], "old")
            self.assertEqual(topic["selected_from"], 10)
            self.assertEqual(topic["editorial_note"], "جديد")
            mt.finalize(10, body, self.cfg)
            topic.update(script_issue=11, editorial_error="old error")
            mt.finalize(10, body, self.cfg)
            self.assertIn("#11", update.call_args.args[1])
            launch.assert_called_once_with(10, self.cfg)
            rest.assert_not_called()
