import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src import meta_qa, meta_script, meta_verify, reel_checkpoint, reel_editorial, reel_script
from src.config import load_config


class Reserve(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.day = "2026-12-21"
        self.topic = dict(id="topic", title="زيارة الرئيس", auto_editorial=True,
                          qa=dict(excluded=[dict(bite_id="x")]))
        self.bites = [dict(video_id=b, bite_id=b, speaker=b, channel=b, type="opinion",
                           video_published="2026-12-20T14:00:00Z", start=10, end=20,
                           text_ar="شهادة حول الزيارة " + b, summary_ar=b,
                           audio=dict(status="failed", stage="download")) for b in "abcdefx"]
        a, b, c, d, e, f, x = self.bites
        for clip in (a, b):
            clip.update(heard=True, audio=dict(status="ok"))
        d.update(video_published="2026-12-20T01:59:59Z")
        e.update(audio=dict(status="no_match"))
        f.update(speaker="c")
        self.priv = dict(topic_id="topic", date=self.day, titles=["ماذا تعني الزيارة؟"], bites=self.bites,
                         questions=[dict(text="ماذا تعني الزيارة؟", answers=[
                             dict(bite_id=b["bite_id"], fit="direct") for b in self.bites])])
        self.enterContext(patch.dict(os.environ, TRENDNEWS_REELS_DIR=""))
        root = Path(self.enterContext(TemporaryDirectory()))
        source = root / "input.json"
        source.write_text(json.dumps(self.priv))
        self.enterContext(patch.object(meta_qa, "private_path", return_value=source))
        self.enterContext(patch.object(reel_checkpoint, "material_key", return_value="same"))
        self.data = dict(date=self.day)
        did = meta_script.build_draft(self.topic, self.data, "title")["id"]
        self.journal = reel_checkpoint.Journal(reel_checkpoint.private_file(source, did), "same", "previous")
        pid = reel_script.point_key_id(dict(video_id="b", statement="b"))
        self.journal.record(dict(decision_findings=[dict(code="quote_integrity", severity="block", point_id=pid)]),
                            dict(status="blocked"), {})
        self.journal.record({}, dict(status="failed"), {})
        self.journal.data["stopped"] = "stopped"
        self.journal.save()
        self.verify = self.enterContext(patch.object(meta_verify, "verify"))
        self.writer = self.enterContext(patch.object(meta_script, "_compose", return_value=({}, dict(status="ready"))))

    def run_write(self):
        return reel_editorial._write(self.topic, self.data, self.cfg, None)

    def test_upgrade_skips_rejected_quote_and_verifies_only_one_per_speaker(self):
        def verify(targets, cfg, independent):
            self.assertTrue(independent)
            self.assertEqual([b["bite_id"] for b in targets], ["c"])
            targets[0].update(heard=True, audio=dict(status="ok"))
        self.verify.side_effect = verify
        self.run_write()
        self.verify.assert_called_once()
        self.assertEqual({b["bite_id"] for b in self.writer.call_args.args[5]}, {"a", "c"})
        self.assertNotIn("heard", self.bites[2])

    def test_no_match_no_writer_no_repeat(self):
        self.run_write()
        self.assertIn("المطابقة للصوت 0", self.topic["editorial_error"])
        self.run_write()
        self.verify.assert_called_once()
        self.writer.assert_not_called()

    def test_changed_material_does_not_inherit_rejections(self):
        self.journal.data["material"] = "old"
        self.journal.save()
        self.run_write()
        self.verify.assert_not_called()
        self.assertEqual({b["bite_id"] for b in self.writer.call_args.args[5]}, {"a", "b"})

    def test_interrupted_writer_reuses_verified_audio(self):
        def verify(targets, cfg, independent):
            targets[0].update(heard=True, audio=dict(status="ok"))
        self.verify.side_effect = verify
        self.writer.side_effect = [RuntimeError("offline"), ({}, dict(status="ready"))]
        with self.assertRaises(RuntimeError):
            self.run_write()
        self.run_write()
        self.verify.assert_called_once()
        self.assertEqual({b["bite_id"] for b in self.writer.call_args.args[5]}, {"a", "c"})

    def test_resume_old_video_stop_once_preserves_verified_speech(self):
        from src import meta_topics, reel_media, store
        topic = dict(self.topic, script_issue=22, script_draft="old", qa=dict(status="ready"))
        data = dict(self.data, topics=[topic])
        key = reel_checkpoint.fingerprint("same", self.cfg)
        old = dict(status="pending", id="old", meta_topic_id="topic", editorial_date=self.day,
                   review_issue=22, repair_request=22, repair_stopped="old stop", repair_key=key)
        did = meta_script.build_draft(dict(topic, script_redo=1), data, "title")["id"]
        journal = reel_checkpoint.Journal(self.journal.path.with_name(did + ".json"), "same", key)
        journal.data["audio_recovery"] = dict(key=key, allowed=["a", "c"], report="ok",
            passed={"c": dict(self.bites[2], heard=True, audio=dict(status="ok"))})
        journal.record({}, dict(status="media_unavailable", reason="offline"), {})
        with (patch.object(meta_topics, "_load_public", return_value=data),
              patch.object(store, "load_draft", return_value=None),
              patch.object(store, "update_draft", side_effect=lambda p, **kw: old.update(kw)),
              patch.object(reel_media, "choose", side_effect=reel_media.MediaUnavailable("offline")) as choose):
            for _ in range(2):
                self.assertEqual(reel_editorial.replace_pending("path", old, 22, self.cfg), "offline")
            choose.assert_called_once()
            self.assertEqual([x["bite_id"] for x in choose.call_args.args[2]["bites"] if x["heard"]], ["a", "c"])
            self.writer.assert_not_called()
            self.verify.assert_not_called()

    def test_wording_upgrade_reuses_audio_and_keeps_exclusions(self):
        self.journal.data.update(key=reel_checkpoint.fingerprint("same", self.cfg, policy=11))
        self.journal.data["audio_recovery"] = dict(
            key=self.journal.data["key"], allowed=["a", "c"], report="ok",
            passed={"c": dict(self.bites[2], heard=True, audio=dict(status="ok"))})
        self.journal.save()
        self.run_write()
        self.verify.assert_not_called()
        self.assertEqual({b["bite_id"] for b in self.writer.call_args.args[5]}, {"a", "c"})
