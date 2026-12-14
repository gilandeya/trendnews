import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import editor, meta_script, reel_editor, reel_event
from src.config import load_config


class EventEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.day = "2026-12-14"
        self.rows = [
            dict(video_id="a" * 11, channel="قناة أ", published="2026-12-13T21:00:00Z",
                 description="تولت الحكومة الجديدة مهامها يوم الخميس في العاصمة."),
            dict(video_id="b" * 11, channel="قناة ب", published="2026-12-13T12:33:00Z",
                 description="شهدت المدينة مظاهرة لدعم الحكومة بعد تسلّمها السلطة.")]
        self.proofs = [dict(video_id=r["video_id"], quote=r["description"]) for r in self.rows]
        self.data = dict(event_status="reported", event_evidence=self.proofs,
                         context=["تولت الحكومة الجديدة مهامها."], closing_question="ماذا سيتغير؟")
        self.topic = dict(auto_editorial=True, title="تولي الحكومة مهامها", _event_rows=self.rows)

    def test_no_title_as_evidence_duplicate_or_stale(self):
        a, b = self.rows
        library = {r["video_id"]: r for r in self.rows}
        library.update({"c"*11: dict(a, channel="نسخة"), "d"*11: dict(a, description="خبر الحكومة", channel="قناة أ"),
                        "e"*11: dict(b, channel="قديم", published="2026-12-13T01:59:59Z"),
                        "f"*11: dict(a, channel="عنوان", title=a["description"]),
                        "g"*11: dict(a, channel="مجهول", published="")})
        topic = dict(self.topic, videos=[dict(video_id=k) for k in library])
        with patch("src.reel_discovery._library", return_value=library):
            actual = reel_event.collect(topic, self.day, [a], self.cfg)
        self.assertEqual({r["video_id"] for r in actual}, {"a"*11, "b"*11})

    def test_writer_editor_and_revision_share_private_descriptions(self):
        tool = SimpleNamespace(type="tool_use", name=meta_script.CONTEXT_TOOL["name"], input=self.data)
        with patch.object(meta_script, "_create", return_value=SimpleNamespace(content=[tool])) as create:
            data, reason = meta_script.write_frame("ما التالي؟", self.topic, [], {}, [], self.cfg)
        self.assertFalse(reason)
        create.assert_called_once()
        call = create.call_args.kwargs
        self.assertIn("event_status", call["tools"][0]["input_schema"]["required"])
        self.assertNotIn("event_status", meta_script.CONTEXT_TOOL["input_schema"]["properties"])
        record = reel_event.assess(data, self.rows)
        self.assertFalse(record["note"])
        draft = dict(script={"version": 2, "scenes": []}, event_review=record)
        ctx = dict(event_rows=self.rows)
        for row in self.rows:
            for msg in (call["messages"][0]["content"],
                        editor.user_message(draft, reel_editor.ADAPTER, ctx, self.day),
                        editor.revision_message(draft, reel_editor.ADAPTER, ctx, self.day, [])):
                self.assertIn(row["description"], msg)
            self.assertNotIn(row["description"], json.dumps(draft, ensure_ascii=False))
            self.assertIn(row["video_id"], " ".join(reel_event.review_lines(record)))

    def test_unmatched_or_repeated_evidence_requires_human_review(self):
        first, second = self.proofs
        for bad in (first, dict(second, quote="توقع لم يرد في المادة"), dict(second, video_id="fake"), {}):
            record = reel_event.assess(dict(self.data, event_evidence=[first, bad]), self.rows)
            self.assertEqual(len(record["sources"]), 1)
            draft = dict(event_review=record)
            with patch.object(editor, "run", return_value={"notes": []}):
                reel_editor.run(draft, {}, self.cfg)
            self.assertTrue(editor.blocking_reasons(draft, self.cfg))

    def test_future_disputed_missing_and_unavailable_editor(self):
        forecast = dict(self.rows[0], description="من المتوقّع أن تتولى الحكومة مهامها الشهر القادم.")
        ref = dict(video_id=forecast["video_id"], quote=forecast["description"])
        result = reel_event.assess(dict(event_status="expected", event_evidence=[ref]), [forecast])
        self.assertEqual(result["status"], "expected")
        self.assertIn("توقّع", reel_event.review_lines(result)[0])
        for data in ({}, dict(self.data, event_status="disputed"), dict(self.data, event_status=["reported"])):
            self.assertTrue(reel_event.assess(data, self.rows)["note"])
        draft = dict(event_review=result)
        with patch.object(editor, "run", return_value={"error": "timeout"}):
            reel_editor.run(draft, {}, self.cfg)
        self.assertTrue(editor.blocking_reasons(draft, self.cfg))

    def test_legacy_prompts_unchanged(self):
        self.assertIsNone(meta_script.CONTEXT_TOOL["input_schema"]["properties"].get("event_evidence"))
        self.assertNotIn("أوصاف الناشرين", " ".join(reel_editor.ADAPTER.context_lines({}, {})))
        self.assertEqual(reel_event.review_lines(None), [])

    def test_2208_conditional_introduced_by_editor_is_flagged(self):
        scene = dict(kind="narration", role="context", text="تولت الحكومة مهامها.")
        draft = dict(event="تولي رئيس جديد رئاسة الحكومة", script={"scenes": [scene]},
                     event_review=reel_event.assess(self.data, self.rows))
        def revise(*args, **kwargs):
            scene["text"] = "يتوقع محللون في حال توليه رئاسة الحكومة أن يعيّن سفيرًا."
            return {"notes": []}
        with patch.object(editor, "run", side_effect=revise):
            reel_editor.run(draft, {}, self.cfg)
        self.assertIn("شرطية", editor.blocking_reasons(draft, self.cfg)[0])
        scene["text"] = "تولى رئيس جديد رئاسة الحكومة. في حال تعيين سفير تتغير العلاقات."
        self.assertFalse(reel_event.context_warning(draft))
        scene["text"] = "في حال توليه رئاسة الحكومة."
        draft["event_review"]["status"] = "expected"
        self.assertFalse(reel_event.context_warning(draft))
