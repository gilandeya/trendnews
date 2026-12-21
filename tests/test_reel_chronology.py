import json
import unittest
from unittest.mock import patch

from src import reel_board, reel_chronology as clock, reel_decision, reel_event, publish, review, store
from src.config import load_config


class Chronology(unittest.TestCase):
    subject = "لقاء رئيس الوزراء الإسرائيلي غادي آيزنكوت مع ترامب"

    def setUp(self):
        self.rows = [dict(video_id="a", channel="العربية", published="2026-12-20T21:10:57Z",
                          description="كشف مسؤول تفاصيل الاجتماع المرتقب بين الرئيسين."),
                     dict(video_id="b", channel="ILTV", published="2026-12-20T15:43:50Z",
                          description="Analysts discuss the meeting with President Trump.")]
        self.script = dict(version=2, title="ماذا يريد آيزنكوت من ترامب؟", scenes=[
            dict(kind="title_card", text="ماذا يريد آيزنكوت من ترامب؟"),
            dict(kind="narration", role="context", text="يستعد آيزنكوت للقاء ترامب في واشنطن."),
            dict(kind="clip", quote_arabic="ربما سيكون رئيس حكومة", video_published=self.rows[0]["published"]),
            dict(kind="narration", role="question", text="لماذا يخطط لزيارة قصيرة؟"),
            dict(kind="question", text="هل يكفي اللقاء لمنحه شرعية داخلية؟")])

    def check(self, status, rows=None):
        rows = rows or self.rows
        refs = [dict(video_id=r["video_id"], quote=r.get("quote", r["description"])) for r in rows]
        record = reel_event.assess(dict(event_status=status, event_evidence=refs), rows)
        clock.constrain(record, self.subject, rows)
        self.assertNotIn("كشف مسؤول", json.dumps(record, ensure_ascii=False))
        return record

    def test_cited_sentence_not_bare_quote(self):
        self.rows[0]["quote"] = "بين الرئيسين"
        self.assertTrue(self.check("reported")["note"])
        self.assertFalse(self.check("expected")["note"])
        self.assertIn("expected", reel_board.brief(dict(title=self.subject, _event_rows=self.rows)))
        self.assertEqual(clock.signals("عشية لقاء المسؤولين"), {"expected"})
        self.assertEqual(clock.signals("The leaders are set to meet tomorrow."), {"expected"})
        self.assertEqual(clock.signals("They did not meet yesterday."), {"negative"})

    def test_questions_and_negation_do_not_prove_completion(self):
        self.assertEqual(clock.signals("He has not yet met with Trump."), {"negative"})
        self.assertEqual(clock.signals("ولم يلتقيا في واشنطن."), {"negative"})
        for line in ("هل التقى الرئيسان؟", "The leaders met with Trump?", "اختتم المؤتمر الصحفي."):
            self.assertNotIn("reported", clock.signals(line))

    def test_two_completed_sources_and_conflict(self):
        a, b = self.rows
        done = [dict(a, description="التقى الرئيسان في واشنطن."), dict(b, description="They held talks yesterday.")]
        self.assertFalse(self.check("reported", done)["note"])
        for status in ("reported", "expected"):
            self.assertTrue(self.check(status, [a, done[1]])["note"])
        self.assertTrue(self.check("reported", [dict(a, description="لم ينعقد الاجتماع."), done[1]])["note"])

    def test_context_questions_and_locked_speech(self):
        draft = dict(event=self.subject, script=self.script, event_review=self.check("expected"))
        self.assertFalse(reel_event.context_warning(draft))
        self.script["scenes"][3]["text"] = "لماذا اختصر زيارته إلى لقاء خاطف؟"
        self.assertEqual(reel_event.context_warning(draft), clock.TIME)
        self.script["scenes"][1]["text"] = "وسط حديث عن احتمال أن يخلف نتنياهو قريبًا."
        self.assertEqual(reel_event.context_warning(draft), clock.OFFICE)
        self.script["scenes"][1]["text"] = "يستعد رئيس الوزراء الإسرائيلي آيزنكوت للقاء ترامب."
        self.assertEqual(reel_event.context_warning(draft), clock.OFFICE)
        self.assertEqual(self.script["scenes"][2]["quote_arabic"], "ربما سيكون رئيس حكومة")

    def test_existing_approval_queues_recheck_without_render(self):
        draft = dict(id="d", status="pending", script_status="ready", editorial_date="2026-12-21",
                     script=self.script, meta_topic_id="topic", decision_pass=1, review_issue=2272,
                     event=self.subject, event_review=dict(status="reported", sources=[]))
        self.assertTrue(reel_decision.needs_domain_review(draft))
        with (patch.object(store, "load_draft", return_value=("path", draft)),
              patch.object(store, "update_draft") as save, patch.object(review, "comment"),
              patch("src.reel_recovery.request", return_value="retry") as request):
            self.assertEqual(publish.approve_reel_scripts(2272, ["d"], "", load_config()), ["d"])
            request.assert_called_once()
            save.assert_not_called()
        draft["event_review"] = self.check("expected")
        self.assertFalse(reel_decision.needs_domain_review(draft))

    def test_appointment_with_intervening_name_repaired_before_review(self):
        from src import reel_editor
        draft = dict(event=self.subject, script=self.script, event_review=self.check("expected"),
                     editorial_date="2026-12-21")
        context = self.script["scenes"][1]
        context["text"] = ("تولى غادي آيزنكوت رئاسة الحكومة الإسرائيلية هذا الشهر، "
                           "ومن المرتقب أن يلتقي الرئيس الأمريكي دونالد ترامب في واشنطن.")
        self.assertEqual(clock.warning(draft), clock.OFFICE)
        expected = "من المرتقب أن يلتقي غادي آيزنكوت الرئيس الأمريكي دونالد ترامب في واشنطن."
        def inspect(d, adapter, ctx, *args, **kwargs):
            self.assertEqual(ctx["script"]["scenes"][1]["text"], expected)
            self.assertIn(clock.OFFICE, " ".join(adapter.context_lines(d, ctx)))
            self.assertEqual(d["script"]["scenes"][2]["quote_arabic"], "ربما سيكون رئيس حكومة")
            return {"notes": []}
        with patch.object(reel_editor.editor, "run", side_effect=inspect) as check:
            reel_editor.run(draft, {"event_rows": self.rows}, load_config())
            check.assert_called_once()
        self.assertFalse(clock.warning(draft))

    def test_no_guessing_actor_condition_or_unconfirmed_timing(self):
        draft = dict(event=self.subject, script=self.script, event_review=self.check("expected"))
        ctx = self.script["scenes"][1]
        original = "تولى غادي آيزنكوت رئاسة الحكومة، ومن المرتقب أن يلتقي ترامب."
        for line in ("لم يَتولّ غادي آيزنكوت رئاسة الحكومة، ومن المرتقب أن يلتقي ترامب.",
                     "بحسب المحلل " + original, original.replace("ترامب", "الرئيس"),
                     original.replace("غادي آيزنكوت", "شخص آخر")):
            ctx["text"] = line
            self.assertFalse(clock.neutral_context(draft))
            self.assertEqual(ctx["text"], line)
        ctx["text"] = original
        draft["event_review"]["sources"] = []
        self.assertFalse(clock.neutral_context(draft))
        self.assertEqual(clock.warning(draft), clock.OFFICE)
