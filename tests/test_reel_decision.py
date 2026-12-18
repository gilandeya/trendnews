import unittest
from copy import deepcopy
from unittest.mock import patch

from src import meta_qa, meta_topics, publish, reel_board, reel_decision, reel_editorial, review, store
from src.config import load_config


class DecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.topic = dict(id="topic", title="نشر الملفات", auto_editorial=True,
                          script_draft="old", script_issue=22, qa={"status": "ready"})
        self.priv = dict(topic_id="topic", date="2026-12-18", titles=["هل يمكن وقف النشر؟"],
                         questions=[dict(text="ما أثر التصويت؟", answers=[dict(bite_id="a")]),
                                    dict(text="من يوقف النشر؟", answers=[dict(bite_id="b", supports=[1]),
                                                                       dict(bite_id="c", supports=[1])])],
                         bites=[dict(bite_id=i, speaker=i, type="opinion", text_ar=text, channel=i, heard=True,
                                     start=1, end=end, video_published="2026-12-17T21:40:33Z")
                                for i, text, end in [("a", "انتصار للضحايا", 12), ("b", "لا يمكن وقفه", 15),
                                                     ("c", "سيطبق القانون", 29)]])
        self.data = dict(date=self.priv["date"], topics=[self.topic])
        self.draft = dict(id="old", status="pending", review_issue=22, meta_topic_id="topic", script_status="ready",
                          editorial_date=self.priv["date"], event_review={"status": "reported", "note": "نقص الدليل"},
                          editor_review={"notes": []}, script={"version": 2, "scenes": [
                              dict(kind="title_card", text="من يوقف النشر؟"),
                              dict(kind="clip", start=1, end=15, video_published="2026-12-17T21:40:33Z"),
                              dict(kind="question", text="كيف نحمي الضحايا؟"), dict(kind="outro")]})

    def test_verified_direct_answer_leads_without_cutting(self):
        self.priv["bites"][2]["heard"] = False
        original = deepcopy(self.priv)
        marks, _ = reel_board.choose(self.topic, self.priv, self.cfg)
        self.assertEqual(marks["questions"], [2, 1])
        self.assertEqual(marks["answers"][2], ["b"])
        self.assertEqual(self.priv, original)
        self.priv["bites"][1]["heard"] = False
        self.assertFalse(reel_board.choose(self.topic, self.priv, self.cfg)[0])

    def test_evidence_and_timing_are_checked_again(self):
        self.assertIn("نقص الدليل", reel_decision.problems(self.draft, self.cfg, final=True))
        self.draft["event_review"]["note"] = ""
        self.assertFalse(reel_decision.problems(self.draft, self.cfg))
        self.draft["script"]["scenes"].insert(1, dict(kind="narration", text="خبر " * 60))
        self.draft["script"]["scenes"][2]["end"] = 90
        problems = reel_decision.problems(self.draft, self.cfg, final=True)
        self.assertTrue(any("إجابة" in p for p in problems))
        self.assertTrue(any("المدة" in p for p in problems))

    def test_two_round_limit_and_removal_of_unresolved_speaker(self):
        import json
        first = dict(self.draft, cost_script={"gemini": .1}, decision_problems=["اسم"],
                     editor_review={"speaker_unresolved": ["b"]})
        with patch.object(meta_qa, "private_path") as path, patch.object(
                reel_editorial, "_attempt", return_value=(first, dict(status="blocked", reason="اسم"))) as attempt:
            path.return_value.read_text.return_value = json.dumps(self.priv)
            self.assertIsNone(reel_editorial._write(self.topic, self.data, self.cfg, None))
        self.assertEqual(attempt.call_count, 2)
        topic, _, priv = attempt.call_args.args[:3]
        self.assertEqual(topic["_previous_cost"], {"gemini": .1})
        self.assertEqual([b["speaker"] for b in priv["bites"]], ["a", "c"])
        self.assertIn("editorial_error", self.topic)

    def test_old_approval_requests_new_review_and_never_queues_render(self):
        def prepare(topic, data, cfg):
            self.assertNotIn("script_issue", topic)
            topic.update(script_issue=23, script_draft="new")
        with (patch.object(store, "load_draft", return_value=("path", self.draft)),
              patch.object(store, "update_draft") as update, patch.object(review, "comment") as comment,
              patch.object(meta_topics, "_load_public", return_value=self.data),
              patch.object(meta_topics, "_save_public"), patch.object(reel_editorial, "prepare", side_effect=prepare)):
            self.assertEqual(publish.approve_reel_scripts(22, ["old"], "", self.cfg), ["old"])
        self.assertIn("#23", comment.call_args.args[1])
        update.assert_called_once_with("path", status="superseded", replaced_by="new")
        self.assertEqual(self.topic["script_redo"], 1)

    def test_failed_audio_overrides_stale_heard_and_does_not_fill_context(self):
        self.priv["bites"][2]["audio"] = {"status": "failed"}
        self.priv["bites"][2]["end"] = 6
        self.priv["context"] = [{"bite_id": "c", "selected": True}]
        marks, _ = reel_board.choose(self.topic, self.priv, self.cfg)
        self.assertEqual(marks["answers"][2], ["b"])
        self.assertEqual(marks["context"], [])

    def test_exhausted_replacement_never_repeats_on_duplicate_approval(self):
        def stop(topic, data, cfg):
            topic["editorial_error"] = "لم تتأكد الأدلة"
        with (patch.object(meta_topics, "_load_public", return_value=self.data),
              patch.object(store, "update_draft", side_effect=lambda path, **kw: self.draft.update(kw)),
              patch.object(reel_editorial, "prepare", side_effect=stop) as prepare):
            for _ in range(2):
                reason = reel_editorial.replace_pending("path", self.draft, 22, self.cfg)
                self.assertEqual(reason, "لم تتأكد الأدلة")
            prepare.assert_called_once()
        self.assertEqual(self.draft["status"], "pending")
        self.assertNotIn("render_status", self.draft)
