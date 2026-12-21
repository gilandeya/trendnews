import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from src import publish, reel_audio_cache, reel_editorial, reel_recovery, reel_render, review, store
from src.config import load_config


class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_deferred_video_keeps_private_request(self):
        draft = dict(review_issue=22, repair_request=22, editorial_date="2026-12-18")
        with (patch.object(store, "pending_drafts", return_value=[("path", draft)]),
              patch.object(store, "update_draft") as save, patch.object(review, "comment") as note,
              patch.object(review, "issue_state", return_value="open"),
              patch.object(reel_editorial, "replace_pending", return_value=None)):
            reel_recovery.process(self.cfg)
            save.assert_not_called()
            self.assertIn("متابعة واحدة", note.call_args.args[1])

    def test_defer_repair_until_private_worker_without_render(self):
        draft = dict(review_issue=22, status="pending", editorial_date="2026-12-18", id="original")
        with TemporaryDirectory() as tmp:
            dispatch = Path(tmp) / "dispatch.json"
            with (patch.dict(os.environ, {publish.RENDER_DISPATCH_ENV: str(dispatch)}),
                  patch.object(store, "update_draft") as update,
                  patch.object(reel_editorial, "replace_pending", return_value="جديدة") as replace,
                  patch.object(store, "pending_drafts", return_value=[("path", draft)]),
                  patch.object(review, "issue_state", return_value="open"),
                  patch.object(review, "comment") as comment):
                reel_recovery.request("path", draft, 22, self.cfg)
                update.assert_called_once_with("path", repair_request=22)
                self.assertEqual(json.loads(dispatch.read_text()), {"meta_issue": 22})
                replace.assert_not_called()
                draft["repair_request"] = 22
                reel_recovery.process(self.cfg)
                replace.assert_called_once_with("path", draft, 22, self.cfg)
                update.assert_called_with("path", remove=["repair_request"])
                comment.assert_called_once()

    def test_closed_review_skips_repair(self):
        draft = dict(review_issue=22, repair_request=22, editorial_date="2026-12-18")
        with (patch.object(store, "pending_drafts", return_value=[("path", draft)]),
              patch.object(store, "update_draft"), patch.object(review, "issue_state", return_value="closed"),
              patch.object(reel_editorial, "replace_pending") as replace):
            reel_recovery.process(self.cfg)
            replace.assert_not_called()

    def test_approved_locked_name_cannot_be_replaced_by_new_guess(self):
        scene = dict(speaker_name_locked="Danielle Bensky", speaker_name="Danielle Bensky",
                     speaker_name_latin="Danielle Bensky", speaker_verified=True)
        self.assertEqual(reel_render.foreign_name(scene, self.cfg), "")
        self.assertTrue(reel_render.same_person("اسم", "Danielle Bensky", "", self.cfg, scene))
        for original, conflict in [("Daniel Pinsky", True), ("Danielle Bensky", False)]:
            result = reel_render._relabel(0, {"scenes": [scene]}, [0], {}, {},
                                          dict(name_arabic="اسم", name_original=original), "map", "", [],
                                          self.cfg, [], {})
            self.assertEqual(bool(result), conflict)
            self.assertEqual(scene["speaker_name"], "Danielle Bensky")

    def test_panel_measurement_uses_final_offsets_and_intro(self):
        draft, notes = {}, []
        reel_render._record_analysis_time(draft, (2, 1.1), {"starts": [0, 4, 20.2]}, self.cfg, notes)
        self.assertEqual(draft["render_answer_start"], 21.3)
        self.assertTrue(notes)

    def test_worker_reuses_unchanged_sentences_only(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, TRENDNEWS_REELS_DIR=tmp):
            os.environ.pop("TRENDNEWS_REEL_AUDIO_CACHE", None)
            generate = Mock(return_value=dict(ok=True, audio=b"sound"))
            for text in ["أ", "أ", "ب"]:
                reel_audio_cache.synthesize("google", {"voice": "v", "text": text}, generate)
            self.assertEqual(generate.call_count, 2)

    def test_prune_only_expired_generated_audio(self):
        with TemporaryDirectory() as tmp:
            cache = Path(tmp) / "_sentence_audio"
            cache.mkdir()
            old, other, recent = [cache / (name + ".mp3") for name in ("a"*64, "other", "b"*64)]
            for entry in (old, other, recent):
                entry.touch()
            for entry in (old, other):
                os.utime(entry, (0, 0))
            reel_render.prune_old_reels(self.cfg, Path(tmp))
            self.assertFalse(old.exists())
            self.assertTrue(other.exists())
            self.assertTrue(recent.exists())
