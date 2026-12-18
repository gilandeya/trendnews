import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src import meta_qa, meta_script, meta_topics, notify, publish, reel_editorial, reel_script, review, stages, store
from src.config import load_config


class EditorialFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.now = datetime(2026, 12, 14, 6, tzinfo=timezone.utc)
        self.topic = dict(id="abc", title="حصار تعز", qa={"status": "ready"}, auto_editorial=True,
                          selected_from=1, qa_requested_at=self.now.isoformat())
        self.data = dict(date="2026-12-14", topics=[self.topic])
        self.priv = dict(topic_id="abc", date=self.data["date"], titles=["كيف تأثرت تعز؟"],
                         questions=[dict(text="ماذا تغير؟", answers=[dict(bite_id=b) for b in "ab"])],
                         bites=[dict(bite_id=b, video_id=b, speaker=who, text_ar=text, text_original=text,
                                     type="opinion", channel=b, start=5, end=20, heard=True,
                                     video_published="2026-12-13T02:00:00Z")
                                for b, who, text in [("a", "محمد", "تعز تحت الحصار"), ("b", "سالم", "الطرق مغلقة")]])
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "qa.json"
        self.path.write_text(json.dumps(self.priv))
        self.enterContext(patch.object(meta_qa, "private_path", return_value=self.path))
        self.enterContext(patch.object(meta_qa, "video_meta", return_value={}))
        self.enterContext(patch.object(meta_topics, "_load_public",
                                       side_effect=lambda d: self.data if d == self.data["date"] else None))
        self.enterContext(patch.object(meta_topics, "_save_public"))
        self.enterContext(patch.object(notify, "say"))
        self.comment = self.enterContext(patch.object(review, "comment"))
        self.issue = self.enterContext(patch.object(review, "create_issue", return_value={"number": 22}))
        self.saved = {}
        self.enterContext(patch.object(store, "load_draft", side_effect=lambda i: self.saved.get(i)))
        self.enterContext(patch.object(store, "save_draft", side_effect=self.save))
        self.enterContext(patch.object(store, "update_draft", side_effect=self.update))
        self.enterContext(patch.object(meta_script, "write_frame", return_value=(
            {"context": "حوصرت المدينة.", "opening": "تمهيد", "context_first": False,
             "closing_question": "متى تفتح الطرق؟"}, "")))
        self.writer = self.enterContext(patch.object(reel_script, "write_for_draft", side_effect=self.write))

    def save(self, draft):
        self.saved[draft["id"]] = (draft["id"], draft)
        return draft["id"]

    def update(self, path, **fields):
        self.saved[path][1].update(fields)

    def write(self, draft, topic, points, article, unresolved, cfg, client, builder):
        script, reason = builder(reel_script.valid_clips(points, [], cfg), "female", {})
        self.assertFalse(reason)
        # يحاكي الكاتب المزيّف مسودة اجتازت تدقيق الأدلة والتحرير.
        draft.update(script=script, script_status="ready", decision_pass=1,
                     event_review={"status": "reported", "note": "", "sources": []})
        return {"status": "ready"}

    def test_qa_to_review_to_render(self):
        self.assertFalse(meta_qa.pending_topics(self.cfg, self.now))
        self.assertEqual(meta_qa.process_topic(self.topic, self.data, self.cfg), "ready")
        self.issue.assert_not_called()
        for _ in range(2):
            reel_editorial.process_pending(self.cfg, self.now)
        self.assertEqual(self.topic.get("script_issue"), 22)
        self.writer.assert_called_once()
        self.issue.assert_called_once()
        body = self.issue.call_args.args[1]
        did = self.topic["script_draft"]
        self.assertEqual(stages.read_actions(body, 2), ({did: "go3"}, []))
        d = self.saved[did][1]
        self.assertEqual(d["status"], "pending")
        self.assertEqual(d["script"]["scenes"][1]["role"], "context")
        self.assertFalse(publish.approve_reel_scripts(22, [did], body.replace("حوصرت المدينة.", "سياق جديد."),
                                                     self.cfg, {did: "publish"}))
        self.assertEqual(d["script"]["scenes"][1]["text"], "سياق جديد.")
        self.assertEqual(d["render_status"], "queued")
        self.assertFalse(d["publish_on_render"])

    def test_retry_after_github_outage(self):
        self.issue.side_effect = [RuntimeError("offline"), {"number": 22}]
        with self.assertLogs("src.reel_editorial", level="ERROR"):
            reel_editorial.process_pending(self.cfg, self.now)
        self.topic.pop("editorial_error")
        reel_editorial.process_pending(self.cfg, self.now)
        self.assertEqual(self.topic["script_issue"], 22)
        self.writer.assert_called_once()

    def test_expired_clip_stops_before_writing(self):
        self.priv["bites"][0]["video_published"] = "2026-12-13T01:59:59Z"
        self.path.write_text(json.dumps(self.priv))
        for _ in range(2):
            reel_editorial.process_pending(self.cfg, self.now)
        self.writer.assert_not_called()
        self.issue.assert_not_called()
        self.comment.assert_called_once()
        self.assertTrue(self.topic["editorial_error"])

    def test_extraction_uses_only_edition_and_no_questions_issue(self):
        from src import meta_verify, reel_cartoon, reel_discovery
        self.topic.pop("qa")
        self.topic["videos"] = [dict(video_id=b, published="2026-12-13T04:00:00Z") for b in "abcd"]
        self.topic["videos"].append(dict(video_id="old", published="2026-12-11T07:00:00Z"))
        material = [dict(self.priv["bites"][0], video_id=b, bite_id=b, speaker="ضيف " + b, channel=b,
                         summary_ar="ملخص", voice="analyst", speaker_proof=True) for b in "abcd"]
        questions = [dict(text="ما السبب؟", answers=[dict(n=i, fit="direct") for i in range(1, 5)])]
        with (patch.object(reel_discovery, "_library", return_value={}),
              patch.object(meta_qa, "gemini_key", return_value="fake"),
              patch.object(meta_qa, "load_bites_cache", return_value={"bites": material}) as cache,
              patch.object(meta_qa, "_bites_cache_path", return_value=self.path.parent / "cache"),
              patch.object(meta_qa, "mark_proof", return_value=0),
              patch.object(meta_qa, "library_audit", side_effect=lambda bs, *args: bs),
              patch.object(meta_qa, "plan_questions", return_value=(["تعز؟"], questions, "")),
              patch.object(meta_verify, "verify", return_value={}),
              patch.object(reel_cartoon, "topic_options", return_value=[]),
              patch.object(meta_topics, "ensure_topic_issue") as create):
            result = meta_qa.process_topic(self.topic, self.data, self.cfg, client=object(), now=self.now)
        self.assertEqual(result, "ready", self.topic["qa"].get("error"))
        self.assertEqual(len(cache.call_args.args[0]["videos"]), 4)
        self.assertEqual(len(self.topic["videos"]), 5)
        self.assertTrue(all(b["video_published"] == "2026-12-13T04:00:00Z"
                            for b in json.loads(self.path.read_text())["bites"]))
        create.assert_not_called()
        self.issue.assert_not_called()

    def test_no_material_no_paid_extraction(self):
        self.topic.pop("qa")
        with (patch.object(meta_qa, "gemini_key", return_value="fake"),
              patch("src.reel_discovery.expand", return_value=[]),
              patch.object(meta_qa, "gemini_topic_bites") as fetch):
            result = meta_qa.process_topic(self.topic, self.data, self.cfg, client=object(), now=self.now)
        self.assertEqual(result, "failed")
        fetch.assert_not_called()
        self.comment.assert_called_once()
        self.assertFalse(meta_qa.pending_topics(self.cfg, self.now))

    def test_remaining_batch_dispatched_after_progress_only(self):
        import os
        from src import reel_render
        queue = [(dict(self.topic, id=str(i), qa={}), self.data) for i in range(3)]
        env_file = self.path.parent / "env"
        with (patch.object(meta_qa, "pending_topics", return_value=queue),
              patch.object(meta_qa, "process_topic", return_value="ready"),
              patch.dict(os.environ, GITHUB_ENV=str(env_file))):
            self.assertEqual(meta_qa.process_pending(self.cfg, now=self.now), 2)
        self.assertEqual(env_file.read_text().strip(), "TRENDNEWS_MORE_EDITORIAL=1")
        with (patch.object(reel_render, "queued_reels", return_value=[]),
              patch.dict(os.environ, TRENDNEWS_MORE_EDITORIAL="1")):
            sent = []
            reel_render.continue_pending(self.cfg, dispatch=lambda: sent.append(1))
            self.assertEqual(sent, [1])

    def test_one_alternative_reuses_audited_clips_and_switches_cartoon(self):
        old, new = "كيف تأثرت تعز؟", "ماذا تغير في الطرق؟"
        self.topic["qa"]["cartoon_options"] = [dict(title_n=2, title=new, idea_ar="طريق")]
        draft = {"arabic": {"post_title": old}, "cartoon_brief": {"text": "قديم"}}
        builder = meta_script.make_builder(old, [old, new], self.topic,
            [{"text": new, "bite_ids": ["a", "b"]}], {b["bite_id"]: b for b in self.priv["bites"]},
            {"a": "a", "b": "b"}, [], self.cfg, draft=draft)
        valid = [{"point_id": bid} for bid in "ab"]
        def gap(title, topic, live, by_bite, facts, cfg, client, info, **kwargs):
            info["title_gap"] = True
            return None, "لا دليل"
        def second(title, *args, **kwargs):
            if title == old:
                return gap(title, *args, **kwargs)
            return {"context": "حوصرت المدينة.", "closing_question": "هل تفتح الطرق؟"}, ""
        info = {}
        with patch.object(meta_script, "write_frame", side_effect=second) as write:
            script, reason = builder(valid, "female", info)
        self.assertFalse(reason)
        self.assertEqual([c.args[0] for c in write.call_args_list], [old, new])
        self.assertEqual(script["title"], new)
        self.assertEqual(draft["arabic"]["post_title"], new)
        self.assertIn("طريق", draft["cartoon_brief"]["text"])
        self.assertNotIn(old, info["headlines"])
        with patch.object(meta_script, "write_frame", side_effect=gap) as failed:
            self.assertIsNone(builder(valid, "female", {})[0])
        self.assertEqual(failed.call_count, 2)
        self.assertTrue(draft["title_gap"])
        with patch.object(meta_script, "write_frame", return_value=(None, "network")) as network:
            self.assertIsNone(builder(valid, "female", {})[0])
        network.assert_called_once()
