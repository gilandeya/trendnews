import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PIL import Image

from src import config, reel_cartoon, reel_render, reel_revision as revision


class LocalRevision(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config.load_config()

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = patch.object(revision.meta_qa, "private_path", return_value=Path(self.tmp.name) / "qa.json")
        path.start()
        self.addCleanup(path.stop)
        title = "هل يستطيع المجلس منع القرار؟"
        self.d = dict(editorial_date="2026-12-18", meta_topic_id="test",
                      editor_revision=dict(before=[dict(original="طلب مزيد من الوثائق", fix="طلب الوثائق")]),
                      script=dict(title=title, hook_quote="شهادة", scenes=[
                          dict(kind="title_card", text=title),
                          dict(kind="narration", role="context", text="طلب الوثائق"),
                          dict(kind="narration", role="question", text="هل يملك المجلس حق التعطيل؟"),
                          dict(kind="clip", speaker_name="شاهد", quote_arabic="شهادة"),
                          dict(kind="narration", role="question", text="ماذا يعني القرار بالنسبة لها؟"),
                          dict(kind="question", text="هل تصل كل وثيقة؟")]))
        self.proposal = dict(edits=[dict(n=2, text="طلب مزيد من الوثائق.")])
        self.followup = dict(edits=[dict(n=5, text="كيف تلقت الشاهدة القرار؟")])
        self.approved = dict(approved=True, reason="مقبول")

    def test_flags(self):
        self.assertEqual(set(revision.flags(self.d)), {1, 2, 3, 5, 6})
        self.assertFalse(revision.flags(dict(self.d, editorial_date=None)))

    def test_no_charge(self):
        self.d["script"].pop("hook_quote")
        with patch.object(revision, "_ask") as ask:
            self.assertIs(revision.correct(self.d, self.cfg), self.d)
            ask.assert_not_called()

    def test_rejects_unsafe_edits(self):
        for changes in ([], [dict(n=4, text="من؟")], [dict(n=1, text="https://x؟")],
                        [dict(n=2, text="طلب الوثائق")], self.proposal["edits"] * 2, ["invalid"]):
            with self.assertRaises(ValueError):
                revision._apply(self.d, changes, revision.flags(self.d), self.cfg)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_retry_feedback_and_replay(self, problems):
        original = deepcopy(self.d)
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved=False, reason="ضمير"),
                                                       self.followup, self.approved]) as ask:
            result = revision.correct(self.d, self.cfg)
            self.assertEqual(result, revision.correct(self.d, self.cfg))
            self.assertEqual(self.d, original)
            self.assertEqual(ask.call_count, 4)
            self.assertEqual(ask.call_args_list[2].args[4]["feedback"]["reason"], "ضمير")
            self.assertEqual(result["script"]["scenes"][3], original["script"]["scenes"][3])

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_interrupted_judge(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.proposal, TimeoutError, self.approved]) as ask:
            with self.assertRaises(TimeoutError):
                revision.correct(self.d, self.cfg)
            self.assertTrue(revision.correct(self.d, self.cfg)["revision_checked"])
            self.assertEqual([call.args[5] for call in ask.call_args_list], ["edit_lines", "verify_lines", "verify_lines"])

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_no_third_round(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved=False, reason="x"),
                                                       self.followup, dict(approved=False, reason="x")]) as ask:
            for _ in range(2):
                with self.assertRaises(ValueError):
                    revision.correct(self.d, self.cfg)
            self.assertEqual(ask.call_count, 4)

    @patch.dict(os.environ, GEMINI_API_KEY="test")
    def test_defer_portrait(self):
        self.d["reel_quote"] = dict(status="ready", speaker_ar="شاهد")
        with patch.object(reel_cartoon, "_draw_piece", return_value=(None, 0, "failed")) as draw, \
                patch("src.store.update_draft") as save:
            reel_cartoon.draw_thinker(self.d, self.cfg, "test")
            draw.assert_not_called()
            self.d["reel_quote"]["approved"] = True
            for _ in range(2):
                reel_cartoon.approved_thinker("path", self.d, self.cfg)
            draw.assert_called_once()
            save.assert_called_once()

    @patch.dict(os.environ, GEMINI_API_KEY="test")
    def test_one_neutral_attempt(self):
        def reject(draft, cfg, client, key, rec):
            rec.update(reading=dict(direction="unsupported"), cost_usd=.04)
            return "stop"
        with patch.object(reel_cartoon, "_plan_scene", side_effect=reject) as draw:
            record = reel_cartoon.plan(self.d, self.cfg)
            self.assertEqual(draw.call_count, 2)
            self.assertEqual(record["status"], "none")
            self.assertTrue(record["neutral_retry"])
            self.assertAlmostEqual(record["cost_usd"], .08)

    def test_duplicate_background(self):
        judge = Mock(return_value=dict(fits=False))
        with patch.object(reel_render, "face_reason", return_value=""):
            reel_render.pick_background(self.d, self.cfg, dict(
                news=lambda *a: [dict(url="https://example.org/" + i) for i in "abc"],
                web=lambda *a: [], free=lambda *a: [], judge=judge,
                download=lambda url: Image.new("RGB", (40, 40), "red" if url.endswith("c") else "blue")))
        self.assertEqual(judge.call_count, 2)

    def test_more_than_one_quantity(self):
        self.assertEqual(revision._lost_limits("تبرع بعض السكان بأكثر من مليون على الأقل", "تبرع السكان بمليون"),
                         ["بعض", "على الأقل"])

    def test_old_approval_only_requests_review(self):
        from src import publish
        self.d.update(id="old", status="pending", script_status="ready", review_issue=42, decision_pass=1)
        with patch("src.store.load_draft", return_value=("path", self.d)), patch("src.review.comment"), \
                patch("src.reel_window.draft_error", return_value=""), patch("src.store.update_draft") as update, \
                patch("src.reel_recovery.request", return_value="requested") as request:
            for number in (41, 42):
                self.assertEqual(publish.approve_reel_scripts(number, ["old"], "", self.cfg), ["old"])
            request.assert_called_once_with("path", self.d, 42, self.cfg)
            update.assert_not_called()

    def test_word_limits_from_config(self):
        scenes = self.d["script"]["scenes"]
        for n, key in [(0, "main_question"), (1, "context"), (2, "question")]:
            self.assertEqual(revision._limit(scenes[n], self.cfg), self.cfg.path(f"reel.script.v2.{key}_max_words"))

    @patch.object(revision.llm, "create")
    def test_tool_response(self, create):
        from types import SimpleNamespace
        create.return_value = SimpleNamespace(content=[
            SimpleNamespace(type="tool_use", name="edit_lines", input=self.proposal)])
        self.assertEqual(revision._ask(self.cfg, None, "haiku", "test", {}, "edit_lines", {}), self.proposal)
        create.return_value.stop_reason = "max_tokens"
        with self.assertRaises(ValueError):
            revision._ask(self.cfg, None, "haiku", "test", {}, "edit_lines", {})

    def long_context(self):
        return dict(edits=[dict(n=2, text="مزيد من الوثائق " + "كلمة " * 23)])

    def test_word_diagnostics_and_clip_allowance(self):
        edits = self.long_context()["edits"]
        with self.assertRaisesRegex(revision.WordLimit, r"26 والحد 25.*\[2\]"):
            revision._apply(self.d, edits, revision.flags(self.d), self.cfg)
        self.d["script"]["scenes"].append(dict(kind="clip", role="context"))
        with patch.object(revision.reel_decision, "problems", return_value=[]):
            revision._apply(self.d, edits, revision.flags(self.d), self.cfg)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_length_feedback_escalates_once(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.long_context(), self.proposal, self.approved]) as ask:
            revision.correct(self.d, self.cfg)
            revision.correct(self.d, self.cfg)
        self.assertEqual([c.args[5] for c in ask.call_args_list], ["edit_lines", "edit_lines", "verify_lines"])
        self.assertEqual(ask.call_args_list[1].args[2], "claude-sonnet-5")
        self.assertIn("26 والحد 25", ask.call_args_list[1].args[4]["feedback"]["reason"])

    def legacy(self, judged=False):
        data = dict(round=2, calls={"0edit": 1, "1edit": 1},
                    feedback=dict(previous=self.long_context()["edits"], reason="نص غير صالح"))
        if judged:
            data["calls"]["0judge"] = 1
        path = Path(self.tmp.name) / "legacy.json"
        path.write_text(revision.json.dumps(data))
        mock = patch.object(revision.reel_checkpoint, "private_file", return_value=path)
        mock.start()
        self.addCleanup(mock.stop)
        return path

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_old_length_checkpoint_only(self, problems):
        path = self.legacy()
        with patch.object(revision, "_ask", side_effect=[self.proposal, self.approved]) as ask:
            revision.correct(self.d, self.cfg)
            revision.correct(self.d, self.cfg)
            self.assertEqual(ask.call_count, 2)
        state = revision.json.loads(path.read_text())
        self.assertEqual(state["calls"], {"0edit": 1, "1edit": 1, "2edit": 1, "2judge": 1})
        self.assertTrue(state["approved"])

    def test_old_judgment_not_reopened(self):
        self.legacy(judged=True)
        with patch.object(revision, "_ask") as ask, self.assertRaises(revision.RevisionStop):
            self.addCleanup(ask.assert_not_called)
            revision.correct(self.d, self.cfg)

    def test_repeated_length_failure_stops(self):
        self.legacy()
        with patch.object(revision, "_ask", return_value=self.long_context()) as ask:
            for _ in range(2):
                with self.assertRaisesRegex(revision.RevisionStop, "26 والحد 25"):
                    revision.correct(self.d, self.cfg)
            ask.assert_called_once()

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_truncated_judge_only_retries_judge(self, problems):
        from types import SimpleNamespace
        def reply(name, data, stopped="tool_use"):
            return SimpleNamespace(stop_reason=stopped, content=[SimpleNamespace(
                type="tool_use", name=name, input=data)])
        with patch.object(revision.llm, "create", side_effect=[
                reply("edit_lines", self.proposal),
                reply("verify_lines", self.approved, "max_tokens"),
                reply("verify_lines", self.approved)]) as create:
            revision.correct(self.d, self.cfg)
            revision.correct(self.d, self.cfg)
            self.assertEqual([c.kwargs["max_tokens"] for c in create.call_args_list], [1300, 2600, 4096])

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_no_partial_or_third_judge(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.proposal, revision.TruncatedReply,
                                                       revision.TruncatedReply]) as ask:
            for _ in range(2):
                with self.assertRaisesRegex(revision.RevisionStop, "حد الإخراج"):
                    revision.correct(self.d, self.cfg)
            self.assertEqual(ask.call_count, 3)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_resume_paid_judge_and_follow_up_one_real_rejection(self, problems):
        path = self.legacy()
        data = revision.json.loads(path.read_text())
        data.update(length_recovery=True, edits=self.proposal["edits"],
                    expenses=[dict(step="2judge", cost={"claude": {"sonnet": .02}})])
        data["calls"]["2judge"] = 1
        path.write_text(revision.json.dumps(data))
        self.d.update(revision_of="parent", cost_script_previous={"claude": {"sonnet": .05}})
        with patch.object(revision, "_ask", side_effect=[dict(approved=False, reason="ضيّق السؤال"),
                                                       self.followup, self.approved]) as ask:
            for _ in range(2):
                result = revision.correct(self.d, self.cfg)
                self.assertEqual(result["cost_script_previous"]["claude"]["sonnet"], .07)
            self.assertEqual([c.args[5] for c in ask.call_args_list], ["verify_lines", "edit_lines", "verify_lines"])
            self.assertTrue(ask.call_args_list[0].kwargs["retry"])

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_malformed_verdict_is_not_editorial_feedback(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved="yes", reason="x")]) as ask:
            with self.assertRaisesRegex(revision.RevisionStop, "قرارًا صالحًا"):
                revision.correct(self.d, self.cfg)
            self.assertEqual(ask.call_count, 2)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_partial_update_preserves_fixed_context_after_restart(self, problems):
        patch_only = dict(edits=[dict(n=5, text="كيف تلقت الشاهدة النتيجة؟")])
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved=False, reason="السؤال"),
                                                       TimeoutError, patch_only, self.approved]) as ask:
            with self.assertRaises(TimeoutError):
                revision.correct(self.d, self.cfg)
            result = revision.correct(self.d, self.cfg)
            self.assertEqual(result["revision_checked"]["lines"], [2, 5])
            self.assertIn("مزيد من", result["script"]["scenes"][1]["text"])
            self.assertEqual(ask.call_args_list[3].args[4]["base_edits"], self.proposal["edits"])
            final = ask.call_args_list[-1].args[4]["final"]
            self.assertEqual([final[i]["text"] for i in (1, 4)], ["طلب مزيد من الوثائق.", "كيف تلقت الشاهدة النتيجة؟"])

    def test_merge_validates_replacements(self):
        base = self.proposal["edits"]
        for change in ([dict(n=2, text="طلب الوثائق")], base * 2, [dict(n=4, text="من؟")], [None]):
            with self.assertRaises(ValueError):
                revision._apply(self.d, revision._merge_edits(base, change), revision.flags(self.d), self.cfg)
        self.assertEqual(revision._merge_edits(base, []), base)

    def lost_checkpoint(self):
        path = self.legacy(judged=True)
        data = revision.json.loads(path.read_text())
        data.update(length_recovery=True, judge_feedback_retry=True, round=4,
                    feedback=dict(previous=[dict(n=5, text="ما رأي الشاهدة؟")], reason="لم يُستعد قيد الكمية"))
        path.write_text(revision.json.dumps(data))
        return path

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_restore_once_then_require_judgment(self, problems):
        self.lost_checkpoint()
        restored = {f"line_{n}": "ما مصير القرار؟" for n in revision.flags(self.d)}
        restored["line_2"] = "طلب مزيد من الوثائق."
        with patch.object(revision, "_ask", side_effect=[restored, self.approved]) as ask:
            for _ in range(2):
                result = revision.correct(self.d, self.cfg)
                self.assertIn("مزيد من", result["script"]["scenes"][1]["text"])
            self.assertEqual([c.args[5] for c in ask.call_args_list], ["restore_lines", "verify_lines"])
            self.assertIn("line_2", ask.call_args_list[0].args[6])

    def test_restore_no_budget_reset_on_missing_quantity(self):
        self.lost_checkpoint()
        restored = {f"line_{n}": "ما مصير القرار؟" for n in revision.flags(self.d)}
        with patch.object(revision, "_ask", return_value=restored) as ask:
            for _ in range(2):
                with self.assertRaisesRegex(revision.RevisionStop, "مزيد من"):
                    revision.correct(self.d, self.cfg)
            ask.assert_called_once()

    def paired_draft(self):
        script = self.d["script"]
        script.update(version=2, hook_quote="أصبح القرار نافذًا بعد التصويت")
        script["scenes"][2]["q"] = 0
        script["scenes"][3].update(q=0, quote_arabic=script["hook_quote"])
        script["scenes"].insert(5, dict(kind="clip", speaker_role="شاهدة", quote_arabic="شعرت بالراحة"))
        return script

    def test_pair_requires_matching_clip(self):
        script = self.paired_draft()
        allowed = revision.flags(self.d)
        self.assertEqual(revision._lead_pair(script, allowed, self.cfg), 3)
        script["scenes"][3]["q"] = 9
        self.assertIsNone(revision._lead_pair(script, allowed, self.cfg))
        script["scenes"][3].update(q=0, quote_arabic="جواب آخر")
        self.assertIsNone(revision._lead_pair(script, allowed, self.cfg))

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_source_questions_exclude_rejected_copy(self, problems):
        self.paired_draft()
        reply = dict(line_1="متى أصبح القرار نافذًا؟", line_5="كيف تلقت الشاهدة النتيجة؟",
                     line_7="ماذا سيتغير غدًا؟")
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved=False, reason="rejected"),
                                                       reply, self.approved]) as ask:
            result = revision.correct(self.d, self.cfg)
        self.assertEqual(ask.call_args_list[2].args[5], "source_questions")
        self.assertEqual(set(ask.call_args_list[2].args[6]), set(reply))
        self.assertNotIn("rejected", str(ask.call_args_list[2].args[4]))
        self.assertIn("شعرت بالراحة", str(ask.call_args_list[2].args[4]["anchors"]["line_5"]))
        self.assertEqual([row["n"] for row in ask.call_args_list[3].args[4]["final"]], [1, 2, 4, 5, 6, 7])
        self.assertEqual(result["script"]["scenes"][0]["hook_q"], 0)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_same_rejected_text_never_paid_twice(self, problems):
        with patch.object(revision, "_ask", side_effect=[self.proposal, dict(approved=False, reason="x"),
                                                       dict(edits=[])]) as ask:
            for _ in range(2):
                with self.assertRaisesRegex(revision.RevisionStop, "النص المرفوض"):
                    revision.correct(self.d, self.cfg)
            self.assertEqual(ask.call_count, 3)

    def test_public_reason_is_allowlisted(self):
        final = revision._view(self.d["script"])
        message = revision._decline(dict(issue="attribution", line=5, reason="private"), final)
        self.assertIn("[5]", message)
        self.assertNotIn("private", message)
        self.assertNotIn("private", revision._decline(dict(issue="private", line="private"), final))

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_old_rejection_rebuilds_once_and_preserves_context(self, problems):
        self.paired_draft()
        path = self.lost_checkpoint()
        base = self.proposal["edits"]
        data = revision.json.loads(path.read_text())
        data.update(round=5, restore_line=2, base_edits=base, feedback=dict(previous=base, reason="رفض"),
                    stop_detail="لم يعتمد المحكّم المستقل النسخة أمام الشواهد المتاحة.")
        path.write_text(revision.json.dumps(data))
        reply = dict(line_1="متى أصبح القرار نافذًا؟", line_5="كيف تلقت الشاهدة النتيجة؟",
                     line_7="ماذا سيتغير غدًا؟")
        refusal = dict(approved=False, issue="attribution", line=5, reason="رفض")
        with patch.object(revision, "_ask", side_effect=[reply, refusal]) as ask:
            for _ in range(2):
                with self.assertRaisesRegex(revision.RevisionStop, "نسبة قول"):
                    revision.correct(self.d, self.cfg)
            self.assertEqual([c.args[5] for c in ask.call_args_list], ["source_questions", "verify_lines"])
            self.assertEqual(ask.call_args_list[-1].args[4]["final"][1]["text"], base[0]["text"])

    def test_shortening_keeps_negation_and_numbers(self):
        text = "والسؤال هنا، ما الذي يمنع تسليم 12 وثيقة إن لم يكتمل الفحص؟"
        self.assertEqual(revision._short_question(text, {}, None, 10, ""),
                         "ماذا يمنع تسليم 12 وثيقة إن لم يكتمل الفحص؟")
        self.assertEqual(revision._short_question(text, {}, None, 4, ""), text)

    def test_witness_transition_requires_verified_role(self):
        scene = dict(role="question")
        text = "كيف كانت تجربتك شخصيًا مع هذا التصويت كناجية من انتهاكات إبستين؟"
        clip = dict(speaker_role="ناجية من انتهاكات جيفري إبستين", speaker_verified=True)
        context = "نشر مزيد من ملفات جيفري إبستين"
        self.assertEqual(revision._short_question(text, scene, clip, 10, context),
                         "ماذا يعني هذا التصويت لناجية من انتهاكات جيفري إبستين؟")
        for wrong in (None, dict(clip, speaker_verified=False), dict(clip, speaker_role="صحفية")):
            self.assertEqual(revision._short_question(text, scene, wrong, 10, context), text)
        self.assertEqual(revision._short_question(text, scene, clip, 10, ""), text)

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_saved_length_failure_resumes_only_unpaid_judgment(self, problems):
        script = self.paired_draft()
        script["scenes"][5].update(speaker_role="ناجية من انتهاكات خطيرة للشهود", speaker_verified=True)
        text = "كيف كانت تجربتك شخصيًا مع هذا التصويت كناجية من انتهاكات خطيرة للشهود؟"
        edits = self.proposal["edits"] + [dict(n=5, text=text)]
        path = self.legacy()
        data = dict(round=6, source_pass=5, restore_line=2, over_limit=True,
                    feedback=dict(previous=edits), calls={"5edit": 1})
        path.write_text(revision.json.dumps(data))
        with patch.object(revision, "_ask", return_value=self.approved) as ask:
            for _ in range(2):
                result = revision.correct(self.d, self.cfg)
                self.assertEqual(result["script"]["scenes"][4]["text"],
                                 "ماذا يعني هذا التصويت لناجية من انتهاكات خطيرة للشهود؟")
            ask.assert_called_once()
            self.assertEqual(ask.call_args.args[5], "verify_lines")
        self.assertEqual(revision.json.loads(path.read_text())["calls"], {"5edit": 1, "5judge": 1})

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_new_long_question_fixed_before_judging(self, problems):
        patch_only = dict(n=5, text="والسؤال هنا، ما الذي يمنع تسليم 12 وثيقة إن لم يكتمل الفحص؟")
        with patch.object(revision, "_ask", side_effect=[dict(edits=self.proposal["edits"] + [patch_only]),
                                                       self.approved]) as ask:
            result = revision.correct(self.d, self.cfg)
            self.assertEqual(result["script"]["scenes"][4]["text"],
                             "ماذا يمنع تسليم 12 وثيقة إن لم يكتمل الفحص؟")
            self.assertEqual([c.args[5] for c in ask.call_args_list], ["edit_lines", "verify_lines"])

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_only_merged_card_uses_title_limit(self, problems):
        self.paired_draft()
        title = "ما الذي يترتب على هذا القرار بعد التصويت في المجلس اليوم؟"
        edits = self.proposal["edits"] + [dict(n=1, text=title), dict(n=3, text=title)]
        result = revision._apply(self.d, edits, revision.flags(self.d), self.cfg)
        self.assertEqual(result["script"]["scenes"][0]["hook_q"], 0)
        edits[-1]["text"] = title.replace("اليوم", "أمس")
        with self.assertRaises(revision.WordLimit):
            revision._apply(self.d, edits, revision.flags(self.d), self.cfg)

    def identity_fixture(self):
        from src import reel_script
        bite = dict(video_id="abc12345678", channel="source", speaker="سارة سالم", speaker_original="Sara Salem",
                    speaker_role="مراسلة", name_source="chyron", speaker_proof="chyron", start=12.18, end=18.6,
                    text_original="the original words", summary_ar="ملخص", heard=True, audited=True, audio=dict(status="ok"))
        library = dict(date=self.d["editorial_date"], topic_id=self.d["meta_topic_id"], bites=[bite])
        pid = reel_script.point_key_id(dict(video_id=bite["video_id"], statement=bite["summary_ar"]))
        start, end = reel_script.clip_window(bite, self.cfg)
        scene = self.d["script"]["scenes"][3]
        scene.update(point_id=pid, speaker_name=bite["speaker"], speaker_role=bite["speaker_role"],
                     speaker_name_locked=bite["speaker_original"], speaker_name_latin=bite["speaker_original"],
                     channel_original=bite["channel"], speaker_verified=True, start=start, end=end,
                     quote_original=bite["text_original"], video_url="https://www.youtube.com/watch?v=abc12345678")
        self.d["speaker_identities"] = {pid: dict(source="chyron", original=bite["speaker_original"],
                                                arabic=bite["speaker"], role=bite["speaker_role"], decision="sound")}
        return library, pid

    def test_proof_is_bound_to_the_clip(self):
        from src import reel_identity
        library, pid = self.identity_fixture()
        self.assertEqual(reel_identity.clip_proofs(self.d, library, self.cfg)[pid]["source"], "chyron")
        for changes in (dict(start=0), dict(speaker_name="سارة"), dict(speaker_role="خبيرة"),
                        dict(speaker_name_locked="Other Name"), dict(quote_original="different"),
                        dict(speaker_verified=False), dict(video_url="wrong"), dict(channel_original="wrong")):
            draft = deepcopy(self.d)
            draft["script"]["scenes"][3].update(changes)
            self.assertFalse(reel_identity.clip_proofs(draft, library, self.cfg))
        for changes in (dict(date="wrong"), dict(topic_id="wrong"), dict(bites=library["bites"] * 2),
                        dict(bites=[dict(library["bites"][0], heard=False)])):
            self.assertFalse(reel_identity.clip_proofs(self.d, dict(library, **changes), self.cfg))

    @patch.object(revision.reel_decision, "problems", return_value=[])
    def test_identity_recheck_once_only(self, problems):
        library, pid = self.identity_fixture()
        (Path(self.tmp.name) / "qa.json").write_text(revision.json.dumps(library))
        edits = self.proposal["edits"]
        candidate = revision._apply(self.d, edits, revision.flags(self.d), self.cfg)
        path = self.legacy()
        data = dict(round=2, base_edits=edits, rejected=[revision._spoken_key(candidate["script"])],
                    stop_detail="لم يعتمد المحكّم النص. نسبة قول أو صفة بلا سند.",
                    feedback=dict(previous=edits, reason="السطر4 اسم سارة سالم غير مذكور في وصف الخبر"))
        path.write_text(revision.json.dumps(data))
        with patch.object(revision, "_ask", return_value=self.approved) as ask:
            for _ in range(2):
                result = revision.correct(self.d, self.cfg)
                self.assertEqual(candidate["script"], result["script"])
            ask.assert_called_once()
            self.assertEqual(ask.call_args.args[5], "verify_lines")
            final = ask.call_args.args[4]["final"]
            self.assertEqual(final[3]["speaker_proof"]["original"], "Sara Salem")
            self.assertIn("[4]", revision._decline(dict(issue="attribution", line=4), final))
            library["bites"][0]["audited"] = False
            (Path(self.tmp.name) / "qa.json").write_text(revision.json.dumps(library))
            with self.assertRaises(revision.RevisionStop):
                revision.correct(self.d, self.cfg)
            ask.assert_called_once()

    def test_unrelated_decline_never_opens_identity_retry(self):
        state = dict(base_edits=[1], rejected=["k"], stop_detail="لم يعتمد المحكّم النص. نسبة قول أو صفة بلا سند.")
        final = [dict(n=6, speaker_proof=dict(display="سارة سالم"))]
        for reason in ("السطر6 كلام الضيف لا يثبت الادعاء", "السطر5 اسم سارة سالم غير مذكور",
                       "السطر6 اسم شخص آخر غير مذكور"):
            state["feedback"] = dict(previous=[1], reason=reason)
            self.assertFalse(revision._identity_retry(state, final, "k"))
