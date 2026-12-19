import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import reel_cartoon, reel_decision, reel_editor, reel_render, youtube_publish
from src.config import load_config


class CreativeReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.script = dict(version=2, scenes=[
            dict(kind="title_card", text="من يملك القرار؟"),
            dict(kind="narration", role="context", text="صوّت المجلس على القانون."),
            dict(kind="clip", start=2, end=12),
        ])
        self.draft = dict(script=self.script, editorial_date="2026-12-18", decision_pass=1,
                          warnings=["أول مصدر عند 20.4 ث.", "أول إجابة عند 20.4 ث. راجع إيقاع السياق قبل الاعتماد.",
                                    "المدة التقديرية 87.0 ث ضمن الحد المقبول.", "تنبيه المصدر"],
                          decision_findings=[dict(code="identity"), dict(code="first_answer")])

    def test_refresh_after_edit(self):
        with patch.object(reel_decision, "timings", return_value=(16.64, 16.64, 59)):
            for _ in range(2):
                reel_decision.refresh_timing(self.draft, self.cfg)
        self.assertEqual(self.draft["warnings"], ["تنبيه المصدر", "أول مصدر عند 16.6 ث.",
                                                 "أول إجابة عند 16.6 ث ضمن الوقت المقبول."])
        reel_decision.refresh_timing(self.draft, self.cfg)
        self.assertEqual(self.draft["warnings"], ["تنبيه المصدر"])
        self.assertEqual(self.draft["decision_findings"], [dict(code="identity")])

    def test_feedback_uses_existing_editor(self):
        with patch.object(reel_decision, "timings", return_value=(18, 18, 59)), \
                patch.object(reel_editor.editor, "run", return_value={}) as run:
            reel_editor.run(self.draft, {}, self.cfg)
        run.assert_called_once()
        ctx = run.call_args.args[2]
        self.assertIn("الهدف 15", ctx["lead_hint"])
        self.assertIn(ctx["lead_hint"], reel_editor.ADAPTER.context_lines(self.draft, ctx))

    def test_neutral_reject_before_image(self):
        payload = dict(feasible=True, prompt_en="a courtroom balance scale")
        block = SimpleNamespace(type="tool_use", name=reel_cartoon.SCENE_TOOL["name"], input=payload, id="x")
        with patch.object(reel_cartoon, "_create", return_value=SimpleNamespace(content=[block])) as call, \
                patch.object(reel_cartoon, "scene_problems", return_value=[]), \
                patch.object(reel_cartoon, "_draw_read") as draw:
            rec = dict(neutral_retry=True)
            reel_cartoon._plan_scene(self.draft, self.cfg, None, "unused", rec)
        call.assert_called_once()
        draw.assert_not_called()
        self.assertIn("الميزان", rec["scene_error"])
        self.assertNotIn("_editorial", self.script)
        self.assertFalse(reel_cartoon._direction_sensitive({"idea_ar": "تقرير الميزان التجاري"}))

    def test_context_fallback(self):
        text = self.script["scenes"][1]["text"]
        plan = [dict(scene=1, sentence=0, text=text, visual="")]
        self.draft.update(broll_plan=plan, hook_candidates=[dict(video_id="a")])
        lines = youtube_publish._reel_broll_lines(self.draft, {"broll_line": "{tail}"}, self.cfg)
        self.assertIn("إن اجتازت الفحص", " ".join(lines))
        deps = Mock()
        for active, skip, expected in [(False, set(), 0), (True, {(1, 0)}, 0), (True, set(), 1)]:
            broll = dict(hook=dict(video_id="a", start=1, end=9), chains=[
                dict(video_id="a", start=0, end=10, relevant=True),
                dict(video_id="b", start=0, end=9, relevant=False),
                dict(video_id="c", start=0, end=8, relevant=True)])
            with patch.object(reel_render, "_download_with_retries", return_value=None) as get:
                reel_render._prepare_broll(self.script, [1], {1: (None, [(None, 4)])}, plan, broll,
                                           self.cfg, deps, Path("."), 0, [], skip=skip, context_fallback=active)
            self.assertEqual(get.call_count, expected)
            if expected:
                self.assertEqual(get.call_args.args[2], "c")
            deps.assign_broll.assert_not_called()
