import unittest
from copy import deepcopy

from src import reel_council, reel_decision, reel_script
from src.config import load_config


class OpeningIntegrity(unittest.TestCase):
    hook = "ما الذي يريده غادي آيزنكوت فعلاً من لقائه بترامب؟"
    lead = "ما الذي يبحث عنه آيزنكوت عند ترامب؟"

    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_rephrased_motive_and_new_information(self):
        same = reel_council.same_opening_question
        self.assertTrue(same(self.hook, self.lead))
        self.assertTrue(same("ماذا تريد أنقرة من واشنطن؟", "ما الذي تبحث عنه أنقرة عند واشنطن؟"))
        self.assertFalse(same("ماذا يريد رئيس الحكومة من واشنطن؟", "ماذا تريد الحكومة من واشنطن؟"))
        for other in ("ماذا يريد آيزنكوت من ترامب بعد القمة؟", "ماذا يريد ترامب من آيزنكوت؟",
                      "ما الذي لا يريده آيزنكوت من ترامب؟", "ما الذي يبحث عنه آيزنكوت عند الكونغرس؟",
                      "لماذا اختصر آيزنكوت زيارته للقاء ترامب؟", "ما الذي يبحث عنه آيزنكوت عند ترامب إن فاز؟"):
            self.assertFalse(same(self.hook, other), other)

    def test_lead_budget_follows_configured_voice_and_hook(self):
        cfg = deepcopy(self.cfg)
        cfg["reel"]["script"]["pacing"].update(enabled=True, first_source_seconds=9, first_answer_seconds=12)
        cfg["reel"]["render"]["hook"]["question_at"] = 1
        cfg["reel"]["script"]["narration_wps"] = 2
        cfg["reel"]["tts"]["speed"] = 1.25
        brief = reel_council.writer_brief([], cfg)
        self.assertIn("20 كلمة منطوقة", brief)
        self.assertIn("12 ثانية", brief)
        cfg["reel"]["script"]["pacing"]["enabled"] = False
        self.assertNotIn("كلمة منطوقة", reel_council.writer_brief([], cfg))

    def test_2269_merge_requires_evidence_and_preserves_context_and_audio(self):
        quote = "يريد أن ينال الشرعية الداخلية وأن ينال الاعتراف الخارجي"
        scenes = [dict(kind="title_card", text=self.hook),
                  dict(kind="narration", role="context", text="يتوجه آيزنكوت إلى واشنطن للقاء ترامب."),
                  dict(kind="narration", role="question", text=self.lead, q=0),
                  dict(kind="clip", q=0, start=87, end=110.6, quote_arabic=quote)]
        draft = dict(editorial_date="2026-12-21", script=dict(version=2, scenes=scenes, title=self.hook))
        reel_decision.repair_lead(draft, self.cfg)
        self.assertEqual(draft["script"]["scenes"], scenes)
        draft["script"]["hook_quote"] = quote
        reel_decision.repair_lead(draft, self.cfg)
        self.assertEqual(draft["script"]["scenes"][1:], [scenes[1], scenes[3]])
        self.assertEqual(draft["script"]["scenes"][0]["hook_q"], 0)
        self.assertEqual(reel_script.scene_duration(scenes[3], self.cfg), scenes[3]["end"] - scenes[3]["start"])
