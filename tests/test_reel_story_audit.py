import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import (meta_script, publish, reel_cartoon, reel_council, reel_hook_search,
                 reel_recovery, reel_render, reel_script, review, store)
from src.config import load_config


def response(tool, **fields):
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name=tool["name"], id="x", input=fields)])


class StoryAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.quote = "لا يمكن للرئيس إلغاء القانون بمفرده"
        self.script = dict(version=2, title="هل يستطيع الرئيس إلغاء القانون؟", scenes=[
            dict(kind="title_card", text="هل يستطيع الرئيس إلغاء القانون؟"),
            dict(kind="narration", role="context", text="تجاوز البرلمان الاعتراض."),
            dict(kind="clip", start=2, end=9, quote_arabic=self.quote, video_published="2026-12-17T18:30:00Z"),
            dict(kind="narration", role="question", text="ما دلالة نتيجة هذا التصويت في الكونغرس؟"),
            dict(kind="question", text="في رأيك، أي الشهادتين أهم: ضمان أم اعتراف؟")])

    def test_one_label_in_edits_and_audio(self):
        for label in ("برأيك.. في رأيك، ", "وَبِرَأْيِكَ، ", "في نظركم: "):
            text = label + "هل يكفي النشر؟"
            script, _ = reel_script.apply_lines(self.script, "[5] " + text)
            self.assertEqual(script["question"], "هل يكفي النشر؟")
            self.assertEqual(reel_render.closing_question_text(text, self.cfg), script["question"])
        self.assertEqual(reel_council.clean_closing("هل في رأيك حل؟"), "هل في رأيك حل؟")
        self.assertEqual(reel_council.clean_closing("في رأيكمات"), "في رأيكمات")

    def test_generic_bridge_and_ranking_only(self):
        self.assertEqual(len(reel_council.story_repairs(self.script)), 2)
        script, _ = reel_script.apply_lines(self.script, "[4] كيف استقبلت ناجية القرار؟\n[5] هل يكفي النشر لتحقيق العدالة؟")
        self.assertFalse(reel_council.story_repairs(script))

    def test_legacy_review_requests_repair_not_render(self):
        old = dict(id="old", status="pending", review_issue=22, script_status="ready", decision_pass=2,
                   editorial_date="2026-12-18", meta_topic_id="topic", script=self.script)
        with (patch.object(store, "load_draft", return_value=("p", old)),
              patch.object(store, "update_draft") as update,
              patch.object(reel_recovery, "request", return_value="مراجعة") as request,
              patch.object(review, "comment")):
            self.assertEqual(publish.approve_reel_scripts(22, ["old"], "", self.cfg), ["old"])
            request.assert_called_once()
            update.assert_not_called()

    def test_hook_evidence_must_be_in_an_answer_before_closing(self):
        self.script["hook_quote"] = self.quote
        self.assertIn("[3]", reel_council.hook_review(self.script))
        self.assertIn(self.quote, reel_council.hook_review(self.script))
        self.script["scenes"][2]["role"] = "context"
        self.script["scenes"].append(dict(kind="clip", quote_arabic=self.quote))
        self.assertIsNone(reel_council.hook_support(self.script))

    def test_writer_repairs_fabricated_evidence(self):
        def output(quote):
            return response(meta_script.CONTEXT_TOOL, hook_quote=quote, context=["صدر القرار."],
                            closing_question="في رأيك، ماذا يتغير؟")
        with patch.object(meta_script, "_create", side_effect=[output("عبارة غير موجودة في المادة"), output(self.quote)]) as call:
            result, reason = meta_script.write_frame(self.script["title"],
                dict(auto_editorial=True, _event_rows=[]), [dict(text="سؤال", bite_ids=["a"])],
                {"a": dict(text_ar=self.quote)}, [], self.cfg)
        self.assertFalse(reason)
        self.assertEqual(result["closing_question"], "ماذا يتغير؟")
        self.assertEqual(call.call_count, 2)

    def test_direction_requires_source_even_when_drawing_matches_artist(self):
        for direction in ["supported", "reversed", "unsupported", None]:
            calls = [response(reel_cartoon.READ_TOOL, reading_ar="يحاول فتح الصندوق"),
                     response(reel_cartoon.JUDGE_TOOL, verdict="match", source_roles="يمنع النشر",
                              seen_roles="يحاول فتحه", direction=direction)]
            with (patch.object(reel_cartoon, "_create", side_effect=calls) as call,
                  patch.object(reel_cartoon, "_jpeg_block", return_value={})):
                con = {"_source": reel_cartoon.material(self.script)}
                result = reel_cartoon.read_scene(None, con, self.script["title"], self.cfg)
            self.assertNotIn(self.quote, str(call.call_args_list[0].kwargs))
            self.assertIn(self.quote, str(call.call_args_list[1].kwargs))
            self.assertEqual(result["verdict"] == "match", direction == "supported")

    def test_unverified_cartoon_stops_before_paid_isolation(self):
        draft = dict(script=self.script, id="demo", editorial_date="2026-12-18")
        con = dict(idea_ar="فكرة", basis_ar="سبب", prompt_en="idea", relations=[], pieces=[])
        for result in [{"direction": "reversed", "verdict": "contradicts"}, {"error": "offline"}, {"verdict": "match"}]:
            with (patch.object(reel_cartoon, "scene_concept", return_value=(con, "")),
                  patch.object(reel_cartoon, "_draw_scene_once", return_value=("image", "scene", .1, "")) as draw,
                  patch.object(reel_cartoon, "read_scene", return_value=result),
                  patch.object(reel_cartoon, "_isolate") as isolate):
                rec = {}
                self.assertEqual(reel_cartoon._plan_scene(draft, self.cfg, None, "k", rec), "stop")
                self.assertNotIn("source_checked", rec)
                draw.assert_called_once()
                isolate.assert_not_called()

    def test_only_top_impact_saves_calls_and_keeps_alternatives(self):
        for impact, expected in ((3, 1), (1, 2)):
            data = dict(has_footage=True, start="0:05", end="0:10", impact=impact)
            reply = dict(candidates=[dict(content=dict(parts=[dict(text=json.dumps(data))]))])
            cands = [dict(video_id=vid, duration=30) for vid in ("a", "b")]
            with patch("src.gemini.generate", return_value=(200, reply, "")) as generate:
                stats = reel_hook_search.gemini_vet(cands, dict(editorial_date="d", script=self.script), self.cfg, key="k")
            self.assertEqual(stats["checked"], expected)
            self.assertEqual(generate.call_count, expected)
            self.assertEqual(len(cands), 2)
            self.assertEqual(bool(cands[1].get("vet_deferred")), impact == 3)

    def test_cartoon_check_expires_when_context_changes(self):
        from src.reel_checkpoint import digest
        rec = dict(source_checked=True, source_digest=digest(reel_cartoon.material(self.script)))
        self.assertTrue(reel_cartoon.source_matches(rec, self.script))
        self.script["scenes"][1]["text"] = "رفض البرلمان التجاوز."
        self.assertFalse(reel_cartoon.source_matches(rec, self.script))
