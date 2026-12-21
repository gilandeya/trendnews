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
