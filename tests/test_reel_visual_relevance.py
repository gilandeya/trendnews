import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import reel_hook_search as hooks
from src.config import load_config


class VisualRelevance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.script = {"title": "ما الذي يريده آيزنكوت من لقائه بترامب؟"}
        self.draft = {"script": self.script, "editorial_date": "2026-12-21"}
        self.bad = dict(video_id="war", title="ترمب يرسل قنابل إلى إسرائيل", picked=True,
                        gemini=dict(start=94, end=98, desc="دبابات عسكرية إسرائيلية", impact=3))
        self.good = dict(video_id="visit", title="Eisenkot in Washington",
                         gemini=dict(start=5, end=10, desc="الرئيس يستقبل ضيفه", impact=1))

    def test_cached_choice_cannot_overrule_subject(self):
        cands = [self.bad, self.good]
        selected = hooks.gemini_hook(cands, self.cfg, draft=self.draft)
        self.assertEqual(selected["video_id"], "visit")
        self.draft.update(hook_candidates=cands)
        hooks.prune_hook_candidates(self.draft)
        self.assertEqual(self.draft["hook_candidates"], [self.good])
        self.assertEqual(self.draft["hook_search"]["visual_conflicts"], ["war"])
        self.assertIsNone(hooks.gemini_hook([self.bad], self.cfg, draft=self.draft))

    def test_military_question_can_use_corresponding_footage(self):
        self.script["title"] = "هل يناقش الاجتماع إرسال أسلحة؟"
        self.assertEqual(hooks.gemini_hook([self.bad], self.cfg, draft=self.draft)["video_id"], "war")

    def test_wrong_window_cannot_stop_paid_scan_early(self):
        def answer(desc, related):
            body = dict(has_footage=True, directly_related=related, start="00:01", end="00:05",
                        impact=3, describe_ar=desc)
            return 200, dict(candidates=[dict(content=dict(parts=[dict(text=json.dumps(body))]))]), ""
        cands = [dict(video_id=str(i), duration=12) for i in range(4)]
        replies = [answer("دبابات عسكرية", True), answer("حفلة موسيقية", False), answer("مصافحة", True)]
        with patch("src.gemini.generate", side_effect=replies) as generate:
            result = hooks.gemini_vet(cands, self.draft, self.cfg, key="k")
        self.assertEqual(generate.call_count, 3)
        self.assertEqual(result["ok"], 1)
        self.assertEqual(cands[0]["video_id"], "2")
        self.assertTrue(cands[-1]["vet_deferred"])
        self.draft["hook_candidates"] = cands
        hooks.prune_hook_candidates(self.draft)
        self.assertEqual([c["video_id"] for c in self.draft["hook_candidates"]], ["2", "3"])

    def test_backup_assignments_cannot_reintroduce_rejected_footage(self):
        chains = [dict(video_id="a", start=0, end=7, relevant=True, desc="دبابات تتقدم"),
                  dict(video_id="b", start=1, end=8, relevant=False, desc="احتفال")]
        deps = SimpleNamespace(assign_broll=lambda *args: self.fail("no valid window"))
        self.assertEqual(hooks.topic_hook(chains, [], self.cfg, deps, self.script, self.draft),
                         (None, chains, []))

    def test_frame_scan_does_not_accept_unrelated_impact(self):
        def classify(*args):
            return [dict(t=i, kind="event_footage", relevant=True, impact=3, desc="دبابات") for i in range(6)]
        with patch.object(hooks, "_load_frames", return_value=[None] * 6), \
                patch.object(hooks, "build_sheet"), patch.object(hooks, "sheet_jpeg", return_value=b""):
            result = hooks.scan_candidates(self.draft, self.script, [dict(video_id="a")], self.cfg,
                                           SimpleNamespace(classify_sheet=classify), None)
        self.assertEqual(result, {"errors": 0})
