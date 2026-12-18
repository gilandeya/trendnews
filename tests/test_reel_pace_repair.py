import unittest
from copy import deepcopy
from unittest.mock import patch

from src import meta_script, reel_decision
from src.config import load_config


class PaceRepair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = load_config()

    def setUp(self):
        self.cfg = deepcopy(self.base)
        self.script = dict(version=2, scenes=[
            dict(kind="title_card", text="هل تفتح الطرق؟"),
            dict(kind="narration", role="context", text="في هذا السياق، لم تفتح الطرق حتى اليوم."),
            dict(kind="narration", role="question", q=0, text="والسؤال الذي يطرح نفسه، كيف يصل السكان إلى المستشفى؟"),
            dict(kind="clip", q=0, start=10, end=27, quote_arabic="قال المتحدث إن الطريق مغلق."),
            dict(kind="question", text="ماذا تقترح لضمان الوصول؟"), dict(kind="outro")])
        self.draft = dict(script=self.script, editor_review={"notes": []},
                          event_review={"status": "reported", "note": ""})

    def test_grace_at_estimated_boundary_and_no_rewrite_for_soft_target(self):
        for seconds in (8.1, 15, 20, 21.3, 22, 22.01):
            for final in (False, True):
                with self.subTest(seconds=seconds, final=final), patch.object(
                        reel_decision, "timings", return_value=(seconds, seconds, 85.4)):
                    issues = reel_decision.problems(self.draft, self.cfg, final=final)
                    self.assertEqual(bool(issues), seconds > 22)
                    rows = {r["code"]: r for r in self.draft["decision_findings"]}
                    self.assertEqual(rows["first_source"]["severity"], "warning")
                    self.assertEqual(rows["duration"]["severity"], "warning")
                    if seconds > 15:
                        self.assertEqual(rows["first_answer"]["limit"], 22)
                        self.assertEqual(rows["first_answer"]["severity"], "block" if seconds > 22 else "warning")

    def test_independent_blocks_survive_timing_grace(self):
        self.draft["editor_review"].update(notes=[dict(severity="high", note="ادعاء غير موثوق")],
                                           speaker_unresolved=["اسم"])
        self.draft["event_review"]["note"] = "لا دليل"
        with patch.object(reel_decision, "timings", return_value=(7, 21.3, 90.1)):
            reel_decision.problems(self.draft, self.cfg, final=True)
        codes = {r["code"] for r in self.draft["decision_findings"] if r["severity"] == "block"}
        self.assertEqual(codes, {"identity", "editor", "evidence", "duration"})

    def test_local_repair_preserves_negation_and_all_evidence(self):
        original = deepcopy(self.script)
        shorter = meta_script.shorten_lead(self.script, self.cfg)
        self.assertEqual(self.script, original)
        self.assertEqual(shorter["scenes"][1]["text"], "لم تفتح الطرق حتى اليوم.")
        self.assertEqual(shorter["scenes"][2]["text"], "كيف يصل السكان إلى المستشفى؟")
        self.assertEqual(shorter["scenes"][3:], original["scenes"][3:])
        self.assertIs(meta_script.shorten_lead(shorter, self.cfg), shorter)
        self.cfg.path("reel.script.pacing")["enabled"] = False
        self.assertIs(meta_script.shorten_lead(self.script, self.cfg), self.script)

    def test_context_clip_and_panel_precede_speech(self):
        self.cfg.path("reel.render.continuous_bg")["panel_tiles"] = True
        self.cfg.path("reel.render.panel")["intro"] = 2
        scenes = self.script["scenes"]
        scenes.insert(2, dict(kind="clip", role="context", start=1, end=6))
        scenes.insert(5, dict(kind="clip", q=0, start=10, end=15))
        source, answer, _ = reel_decision.timings(self.script, self.cfg)
        self.assertAlmostEqual(answer - source, 5 + 2 + 9 / (1.7 * 1.26), places=5)

    def test_custom_hard_limit_on_saved_script(self):
        self.cfg.path("reel.script.pacing").update(latest_answer_seconds=18, answer_grace_seconds=0)
        before = deepcopy(self.script)
        with patch.object(reel_decision, "timings", return_value=(6, 19, 60)):
            self.assertTrue(reel_decision.problems(self.draft, self.cfg, final=True))
        self.assertEqual(self.script, before)

    def test_retry_replaces_identity_conflict_but_keeps_known_original(self):
        priv = dict(context=["c"], bites=[dict(speaker="سليم"), dict(speaker="جورج")])
        self.draft.update(speaker_identities={"a": dict(decision="original", arabic="جورج", original="George Hill"),
                                              "b": dict(decision="conflict", arabic="سليم")},
                          name_unresolved=[dict(arabic="جورج")])
        material = reel_decision.retry_material(priv, self.draft)
        self.assertEqual(material["bites"], [dict(speaker="جورج")])
        self.assertEqual(material["context"], ["c"])
        self.assertEqual(len(priv["bites"]), 2)

    def test_only_blocking_time_violation_reduces_material(self):
        priv = dict(context=["c"], bites=[dict(speaker="سليم")])
        self.draft["decision_findings"] = [dict(code="hook", severity="block"), dict(code="duration", severity="warning")]
        self.assertEqual(reel_decision.retry_material(priv, self.draft), priv)
        self.draft["decision_findings"].append(dict(code="first_answer", severity="block"))
        material = reel_decision.retry_material(priv, self.draft)
        self.assertTrue(material["_trim_for_timing"])
        self.assertEqual(material["context"], [])
        self.assertEqual(priv["context"], ["c"])
