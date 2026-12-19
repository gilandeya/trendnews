import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src import config, reel_checkpoint, reel_decision, reel_editorial, reel_revision, reel_script


class RuntimeBudget(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load_config()
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.journal = reel_checkpoint.Journal(root / "saved.json", "same", "new")
        path = patch.object(reel_revision.meta_qa, "private_path", return_value=root / "qa.json")
        path.start()
        self.addCleanup(path.stop)
        title = "هل يستطيع المجلس أن يفرض تنفيذ القرار الجديد؟"
        quote = "المحكمة تستطيع إلزام الوزارة بنشر الوثائق"
        self.scenes = [
            dict(kind="title_card", text=title),
            dict(kind="narration", role="context", text="طلب المجلس نشر مزيد من الوثائق خلال 30 يوما رغم اعتراض الحكومة."),
            dict(kind="narration", role="question", q=0, text="من الذي يستطيع إلزام الوزارة بتنفيذ هذا القرار؟"),
            dict(kind="clip", start=0, end=37.4, q=0, quote_arabic=quote, video_published="2026-12-18T10:00:00Z"),
            dict(kind="narration", role="question", q=1, text="ما موقف الوزارة من طلب المجلس نشر هذه الوثائق؟"),
            dict(kind="clip", start=10, end=35.6, q=1, quote_arabic="الوزارة تعترض على طلب المجلس.",
                 video_published="2026-12-18T11:00:00Z"),
            dict(kind="question", text="هل تصل الوثائق إلى الجمهور في الموعد الذي حدده المجلس؟"),
            dict(kind="outro")]
        self.d = dict(editorial_date="2026-12-19", meta_topic_id="test", script_status="blocked",
                      editor_review=dict(notes=[]), event_review=dict(status="reported", sources=[dict(video_id="a")]),
                      script=dict(version=2, title=title, hook_quote=quote, scenes=self.scenes))
        reel_decision.problems(self.d, self.cfg)
        self.journal.data.update(material="same", draft=self.d)
        self.changes = [dict(n=i, text=t) for i, t in [
            (1, "هل ينفذ قرار المجلس؟"), (2, "طلب المجلس نشر مزيد من الوثائق خلال 30 يوما رغم اعتراض الحكومة."),
            (3, "من يلزم الوزارة؟"), (5, "كيف ردت الوزارة؟"), (7, "هل تصل الوثائق في الموعد؟")]]

    def test_limits_include_fixed_time_and_spoken_numbers(self):
        budget = reel_revision.runtime_budget(self.d, self.cfg)
        self.assertEqual((budget["maximum"], budget["target"]), (44, 34))
        self.assertEqual(budget["current"], reel_script.spoken_words_v2(self.d["script"], self.cfg))
        self.cfg.path("reel.script.pacing")["max_total_seconds"] = 70
        self.assertIsNone(reel_revision.runtime_budget(self.d, self.cfg))

    def test_restore_same_clips_only_after_judgment(self):
        before = deepcopy(self.scenes)
        with (patch("src.reel_event.collect", return_value=[dict(video_id="a")]),
              patch.object(reel_revision, "_ask", side_effect=[dict(edits=self.changes),
                           dict(approved=True, reason="ok")]) as ask,
              patch.object(reel_script, "finish_review", return_value=dict(status="ready")) as finish):
            handled, fixed = reel_editorial._fit_runtime(dict(id="test"), self.journal, self.cfg, None)
        self.assertTrue(handled)
        self.assertEqual([c.args[5] for c in ask.call_args_list], ["edit_lines", "verify_lines"])
        finish.assert_called_once()
        self.assertLessEqual(reel_script.estimate_seconds(fixed["script"], self.cfg), 90)
        self.assertEqual([s for s in fixed["script"]["scenes"] if s["kind"] == "clip"], [before[3], before[5]])
        self.assertEqual(before, self.scenes)

    def test_preserve_quantity_and_digits(self):
        for text in ("طلب المجلس نشر الوثائق خلال 30 يوما.", "طلب المجلس نشر مزيد من الوثائق."):
            with self.assertRaises(reel_revision.RevisionStop):
                reel_revision._apply(self.d, [dict(n=2, text=text)], {2}, self.cfg)

    def test_no_retry_on_missing_sources_or_other_block(self):
        with patch("src.reel_event.collect", return_value=[]), patch.object(reel_revision, "correct") as call:
            self.assertEqual(reel_editorial._fit_runtime(dict(id="test"), self.journal, self.cfg, None), (False, None))
            self.d["decision_findings"].append(dict(code="identity", severity="block"))
            self.assertIsNone(reel_revision.runtime_budget(self.d, self.cfg))
            call.assert_not_called()

    def test_overlong_edits_never_reach_assets(self):
        with (patch("src.reel_event.collect", return_value=[dict(video_id="a")]),
              patch.object(reel_revision, "_ask", return_value=dict(edits=[])) as ask,
              patch.object(reel_script, "finish_review") as finish):
            self.assertEqual(reel_editorial._fit_runtime(dict(id="test"), self.journal, self.cfg, None), (True, None))
            self.assertEqual(ask.call_count, 2)
            finish.assert_not_called()
            self.assertIn("السقف", self.journal.data["stopped"])
