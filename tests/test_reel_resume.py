import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src import costs, meta_qa, meta_script, meta_topics, reel_checkpoint, reel_editorial, reel_script, review, store
from src.config import ROOT, load_config


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.topic = dict(title="ملفات", id="topic", auto_editorial=True, qa={"status": "ready"})
        self.day = "2026-12-18"
        self.data = dict(date=self.day, topics=[self.topic])
        self.source = Path(self.enterContext(TemporaryDirectory())) / "topic.json"
        self.priv = dict(topic_id="topic", date=self.day, questions=[], bites=[])
        self.source.write_text(json.dumps(self.priv))
        self.enterContext(patch.object(meta_qa, "private_path", return_value=self.source))
        did = meta_script.build_draft(self.topic, self.data, "ملفات")["id"]
        self.file = reel_checkpoint.private_file(self.source, did)
        self.draft = dict(id=did, review_issue=22, status="pending", meta_topic_id="topic", editorial_date=self.day,
                          script_status="blocked", script={"title": "سؤال", "scenes": []},
                          decision_problems=["توقيت"], cost_script={"gemini": .2},
                          decision_findings=[dict(severity="block", code="first_answer")])
        self.failed = dict(status="blocked", reason="توقيت")

    def write(self):
        return reel_editorial._write(self.topic, self.data, self.cfg, None)

    def test_no_private_script_in_public_state(self):
        self.assertIsNone(reel_checkpoint.private_file(ROOT / "state" / "topic.json", "abc"))

    def test_identical_retry_stops_but_change_of_material_reopens_and_keeps_cost(self):
        self.topic["_previous_cost"] = {"gemini": .5}
        with patch.object(reel_editorial, "_attempt", return_value=(self.draft, self.failed)) as attempt:
            self.assertIsNone(self.write())
            self.assertIsNone(self.write())
            self.assertEqual(attempt.call_count, 2)
            self.topic["editorial_note"] = "زاوية جديدة"
            self.assertIsNone(self.write())
            self.topic.pop("editorial_note")
            self.assertIsNone(self.write())
            self.assertEqual(attempt.call_count, 4)
            self.assertEqual(json.loads(self.file.read_text())["attempts"][0]["rejected_script"], self.draft["script"])
            self.assertAlmostEqual(attempt.call_args_list[2].args[0]["_previous_cost"]["gemini"], .9)
        self.assertNotIn("decision_problems", self.topic)
        self.assertEqual(len(json.loads(self.file.read_text())["attempts"]), 4)

    def test_timing_policy_upgrade_reuses_saved_text(self):
        self.draft.update(editor_review={"notes": []}, event_review={"status": "reported", "note": ""},
                          cost_script_previous={"gemini": .2})
        self.draft["script"]["scenes"] = [dict(kind="clip", start=0, end=10,
                                                video_published="2026-12-17T23:00:00Z")]
        with patch.object(reel_editorial, "_attempt", return_value=(self.draft, self.failed)) as attempt:
            self.assertIsNone(self.write())
            with (patch.object(reel_checkpoint, "POLICY", 99),
                  patch.object(reel_script, "finish_review", return_value={"status": "ready"}) as finish):
                out = self.write()
                self.assertEqual(out["script_status"], "ready")
                self.assertAlmostEqual(costs.draft_total(out, self.cfg), .4)
                self.assertEqual(self.write(), out)
                finish.assert_called_once()
            self.assertEqual(attempt.call_count, 2)

    def test_restart_legacy_stop_once_then_deduplicate(self):
        self.topic.update(script_issue=22, script_draft=self.draft["id"])
        self.draft["repair_stopped"] = "خطأ من النسخة القديمة"
        with (patch.object(meta_topics, "_load_public", return_value=self.data),
              patch.object(store, "update_draft", side_effect=lambda p, **changes: self.draft.update(changes)),
              patch.object(reel_editorial, "prepare", side_effect=lambda t, *a: t.update(editorial_error="توقف")) as run):
            for _ in range(2):
                self.assertEqual(reel_editorial.replace_pending("p", self.draft, 22, self.cfg), "توقف")
            run.assert_called_once()
            self.assertEqual(self.draft["status"], "pending")

    def test_existing_bot_review_survives_lost_response(self):
        self.draft.pop("review_issue")
        self.draft.update(script_status="ready")
        self.draft["script"]["scenes"] = [dict(kind="clip", video_published="2026-12-17T23:00:00Z")]
        row = dict(number=24, body=f"<!-- draft:{self.draft['id']} -->", user={"login": "github-actions[bot]"})
        with (patch.dict(os.environ, GITHUB_TOKEN="fake"),
              patch.object(store, "load_draft", return_value=("p", self.draft)),
              patch.object(store, "update_draft"), patch.object(reel_editorial.notify, "say"),
              patch.object(reel_editorial.youtube_publish, "build_review_body", return_value="new"),
              patch.object(review, "list_open_issues", return_value=[row, dict(row, user={"login": "other"})]),
              patch.object(review, "create_issue") as create):
            reel_editorial.prepare(self.topic, self.data, self.cfg)
        self.assertEqual(self.topic["script_issue"], 24)
        create.assert_not_called()

    def test_interrupted_paid_write_keeps_cost_and_allows_one_more_attempt(self):
        with patch.object(costs, "LEDGER", {"gemini": 0}), patch.object(reel_editorial, "_attempt") as attempt:
            def interrupted(*args):
                costs.add("gemini", .1)
                raise RuntimeError("offline")
            attempt.side_effect = interrupted
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    self.write()
            self.assertIsNone(self.write())
            self.assertEqual(attempt.call_count, 2)
            self.assertEqual(attempt.call_args.args[0]["_previous_cost"]["gemini"], .1)
            self.assertNotIn("offline", self.file.read_text())

    def test_download_outage_does_not_consume_the_editorial_retry(self):
        miss = ({}, dict(status="media_unavailable", reason="offline"))
        with patch.object(reel_editorial, "_attempt", side_effect=[
                miss, (self.draft, self.failed), (dict(ok=True), dict(status="ready"))]) as attempt:
            self.assertIsNone(self.write())
            self.assertEqual(self.write(), dict(ok=True))
            self.assertEqual(attempt.call_count, 3)
