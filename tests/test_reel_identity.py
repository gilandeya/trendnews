from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src import meta_qa, names_audit, reel_editor, reel_identity, reel_script
from src.config import load_config, ROOT


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.draft = {"meta_topic_id": "topic", "editorial_date": "2026-12-18"}
        self.clip = dict(point_id="one", speaker_original="Danielle Bensky", speaker_text="دانييل بينسكي",
                         name_source="chyron", speaker_role_hint="ناجية", video_url="https://youtu.be/example",
                         start=390, end=403, quote_original="A win", speaker_verified=False)
        self.path = Path(self.enterContext(TemporaryDirectory())) / "topic.json"
        self.private = self.enterContext(patch.object(meta_qa, "private_path", return_value=self.path))
        self.enterContext(patch.object(names_audit, "load_verified", return_value={"entries": {}}))
        self.detect = self.enterContext(patch.object(names_audit, "_detect", return_value=[
            dict(arabic="دانييل بينسكي", latin="Daniel Pinsky", verdict="sound")]))
        self.lookup = self.enterContext(patch.object(reel_script, "identify_speakers", side_effect=lambda clips,*a: clips))

    def identify(self, **fields):
        return reel_identity.identify(self.draft, [dict(self.clip, **fields)], [], self.cfg, None)[0]

    def test_no_invented_latin_or_repeated_lookup(self):
        result = self.identify()
        self.assertTrue(result["speaker_original_only"])
        self.assertEqual(result["speaker_name_locked"], "Danielle Bensky")
        self.assertEqual(reel_script.speaker_band(result, self.cfg), "Danielle Bensky · ناجية")
        self.assertNotIn("Pinsky", str(self.draft))
        self.assertEqual(result, self.identify())
        self.detect.assert_called_once()
        self.lookup.assert_not_called()
        self.identify(start=391)
        self.identify(speaker_original="Danielle Benski")
        self.assertEqual(self.detect.call_count, 3)

    def test_exact_match_retains_arabic_and_source(self):
        self.detect.return_value[0]["latin"] = "Danielle Bensky"
        result = self.identify()
        self.assertEqual(result["speaker_name"], self.clip["speaker_text"])
        self.assertEqual(result["speaker_name_latin"], self.clip["speaker_original"])
        self.assertFalse(result.get("speaker_original_only"))

    def test_no_cache_in_public_tree_or_after_error(self):
        self.private.return_value = ROOT / "state" / "topic.json"
        self.assertIsNone(reel_identity._cache_path(self.draft, self.clip))
        self.private.return_value = self.path
        self.detect.side_effect = RuntimeError()
        self.assertTrue(self.identify()["speaker_original_only"])
        self.assertFalse(self.path.parent.joinpath("checkpoints").exists())

    def test_untrusted_original_does_not_override_checks(self):
        for fields in (dict(is_host=True), dict(name_source="guess"), dict(speaker_original="Bensky")):
            self.assertFalse(self.identify(**fields).get("speaker_name_locked"))
        self.assertEqual(self.lookup.call_count, 3)

    def test_conflicting_evidence_and_unsafe_narration_still_block(self):
        result = self.identify(speaker_text="عمر فارس")
        self.draft["script"] = dict(scenes=[result])
        self.assertTrue(list(reel_identity.concerns(self.draft)))
        scene = self.identify()
        self.draft["script"]["scenes"] = [scene, dict(kind="narration", text="وتقول دانييل بينسكي")]
        self.assertTrue(list(reel_identity.concerns(self.draft)))
        self.draft["script"]["scenes"].pop()
        self.assertFalse(list(reel_identity.concerns(self.draft)))
        self.assertFalse(reel_editor.ADAPTER.speakers_unresolved(self.draft, {"valid": [scene]}))
        scene.update(speaker_name="خطأ")
        self.assertTrue(reel_identity.restore(self.draft, self.cfg))
        self.assertEqual(scene["speaker_name"], "Danielle Bensky")

    def test_doubtful_spelling_is_not_reconstructed_from_narration(self):
        self.detect.return_value = [dict(arabic="دانييل بينسكي", latin="Danielle Bensky", verdict="doubtful")]
        scene = self.identify()
        self.assertTrue(scene["speaker_original_only"])
        proxy = {"arabic": {"post_title": "ماذا حدث؟", "post_body": "[2] وتقول دانييل بينسكي."}}
        with patch.object(names_audit, "run"):
            script = dict(scenes=[{}, dict(kind="narration", role="context"), scene])
            reel_identity.audit_narration(proxy, [], self.draft, script, self.cfg)
        self.assertEqual(proxy["arabic"]["post_body"], "[2] وتقول ناجية.")
