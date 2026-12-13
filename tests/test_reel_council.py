import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import meta_qa, meta_script, meta_topics, meta_verify, reel_clips, reel_council, reel_script, review
from src.config import load_config


class CouncilTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_editor_cannot_turn_a_viewer_prompt_into_a_repeated_question(self):
        from src import reel_editor
        q = "ما الأهمية الإستراتيجية لتعز في خريطة الصراع اليمني؟"
        script = {"scenes": [{"kind": "narration", "role": "question", "text": q},
                             {"kind": "clip"}, {"kind": "question", "text": "كيف تصل الإمدادات؟"}]}
        adapter = reel_editor.ReelAdapter()
        ctx = {"script": script}
        self.assertIn("[3] سؤال ختامي", " ".join(adapter.context_lines(ctx, {})))
        with patch.object(reel_script, "validate", return_value=[]):
            for ending, duplicate in [(q, True), (q.replace("لتعز", "لمدينة تعز"), True),
                                      ("كيف تصل الإمدادات؟", False), (q.replace("ما ", "لماذا "), False)]:
                problems = adapter.problems("", f"[1] {q}\n[3] {ending}", [], ctx, self.cfg)
                self.assertEqual(bool(problems), duplicate, ending)

    def test_han_alignment_keeps_asr_times(self):
        quote = "这座城市，位于交通要道。当地居民每天去市场"
        chunks = ["昨天", "这座", "城市位于", "交通", "要道当地", "居民每天", "去市场。", "新闻"]
        words = [(i, i + .8, w) for i, w in enumerate(chunks)]
        match = reel_clips.align_quote(quote, words, self.cfg)
        self.assertEqual((match["t0"], match["t1"], match["ratio"]), (1, 6.8, 1))
        self.assertEqual(match["words"], words[1:-1])
        deps = SimpleNamespace(cut=lambda *args: "clip", transcribe=lambda *args: words)
        rec = meta_verify.check_bite({"text_original": quote, "language": "zh", "start": 1, "end": 7},
                                     [(0, 100, Path("source"))], deps, self.cfg, Path("."))
        self.assertEqual(rec["status"], "ok")

    def test_han_rejects_short_wrong_and_ambiguous(self):
        quote = "这座城市位于交通要道"
        for text, heard, reason in [(quote[:3], quote, "short_quote"), (quote, "另一个完全不同的句子", "low_ratio"),
                                    (quote, quote + "完全不同的长句子" + quote, "ambiguous")]:
            diag = {}
            words = [(i, i + 1, w) for i, w in enumerate(heard)]
            self.assertIsNone(reel_clips.align_quote(text, words, self.cfg, diag))
            self.assertEqual(diag["reason"], reason)

    def test_incomplete_or_repeated_selection_stops_before_writer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "qa.json"
            path.write_text(json.dumps({"questions": [{"text": "أ؟"}, {"text": "ب؟"}],
                                        "bites": [{"speaker": "ضيف واحد", "bite_id": k} for k in ("a", "b")]}))
            data = {"topics": [{"id": "abc"}], "date": "2026-12-12"}
            body = ("<!-- mtopic-issue:abc -->\n<!-- meta-date:2026-12-12 -->\n"
                    "- [x] س <!-- mq:1 -->\n- [x] ج <!-- ma:1:a -->\n- [x] س <!-- mq:2 -->\n")
            with (patch.object(meta_topics, "_load_public", return_value=data),
                  patch.object(meta_qa, "private_path", return_value=path),
                  patch.object(review, "comment") as comment, patch.object(review, "remove_label") as remove,
                  patch.object(reel_script, "write_for_draft") as write):
                for suffix in ("", "- [x] ج <!-- ma:2:b -->"):
                    self.assertEqual(meta_script.finalize(42, body + suffix, self.cfg), 0)
                self.assertEqual(remove.call_count, 2)
                self.assertIn("2", comment.call_args_list[0].args[1])
                self.assertIn("مكررة", comment.call_args.args[1])
                write.assert_not_called()

    def test_explicit_recheck_only_queues_unrepresented_sources(self):
        qa = {"source": "gemini", "status": "ready", "videos": [
            {"video_id": "a", "bites": 2}, {"video_id": "b", "bites": 1}, {"video_id": "c", "bites": 0}],
              "questions": [{"answers": [{"n": 1}]}], "bites": [{"video_id": "a", "speaker": "المراسل"}]}
        lines = "\n".join(reel_council.coverage_lines(qa, set()))
        self.assertIn("واحد", lines)
        today = datetime.now(timezone.utc).date().isoformat()
        head = f"<!-- mtopic-issue:abc -->\n<!-- meta-date:{today} -->\n"
        with (patch.object(meta_topics, "_save_public"), patch.object(meta_topics, "request_qa_run") as launch,
              patch.object(review, "comment"), patch.object(review, "remove_label")):
            for command in (lines.replace("[ ]", "[x]"), "/إعادة-التحقق"):
                topic = {"id": "abc", "qa": qa}
                with patch.object(meta_topics, "_load_public", return_value={"date": today, "topics": [topic]}):
                    meta_script.finalize(42, head + command, self.cfg)
                self.assertEqual(topic["qa"]["retry_videos"], ["b"])
                self.assertTrue(topic["qa"]["diversity_retry"])
            self.assertEqual(launch.call_count, 2)

    def test_title_gap_stops_after_one_existing_call(self):
        tool = SimpleNamespace(type="tool_use", name="write_reel_frame", input={"title_gap": "لا دليل على السبب"})
        with patch.object(meta_script, "_create", return_value=SimpleNamespace(content=[tool])) as call:
            result, why = meta_script.write_frame("لماذا؟", {}, [{"text": "ماذا؟", "bite_ids": ["a"]}],
                                                   {"a": {"speaker": "شاهد"}}, [], self.cfg)
        self.assertIsNone(result)
        self.assertIn("لا دليل", why)
        call.assert_called_once()
        self.assertIn("مصدر واحد", call.call_args.kwargs["system"])

    def test_review_distinguishes_context_from_answers(self):
        scenes = [{"kind": "clip", "role": "context", "speaker_name": "ضيف"},
                  {"kind": "narration", "role": "context"}, {"kind": "clip", "speaker_name": "مراسل", "audio_only": True}]
        lines = " ".join(reel_council.review_lines({"scenes": scenes}, [3, 12, 5], self.cfg))
        self.assertIn("تقرير", lines)
        self.assertIn("التنفّس", lines)
        self.assertIn("صوتية", lines)

    def test_recheck_replaces_choices_only_with_verified_new_voice(self):
        from src import notify, reel_cartoon

        def bite(i):
            return {"bite_id": f"v{i}:g1", "video_id": f"v{i}", "speaker": "المراسل" if i < 4 else "الضيف",
                    "channel": "محلية" if i < 4 else "خارجية", "type": "opinion", "name_source": "chyron",
                    "start": 1, "end": 11, "heard": i < 4, "audio": {"status": "ok" if i < 4 else ""}}

        def plan(*args):
            return ["س؟"], [{"text": "س؟", "answers": [{"n": i, "fit": "direct"} for i in (1, 5)]}], ""

        def verify(targets, cfg, *, independent):
            self.assertTrue(independent)
            seen.append([b["video_id"] for b in targets])
            targets[0]["heard"] = passes
            targets[0]["audio"] = {"status": "ok" if passes else "no_match"}
            return {}

        for passes in (False, True):
            seen = []
            qa = {"status": "retry_failed", "source": "gemini", "retry_videos": ["v4"],
                  "diversity_retry": True, "bites": [bite(i) for i in range(4)]}
            topic = {"title": "اختبار", "id": "abc", "topic_issue": 42, "qa": qa}
            with (tempfile.TemporaryDirectory() as folder, patch.object(meta_qa, "_private_dir", return_value=Path(folder)),
                  patch.object(meta_qa, "retry_failed_bites", return_value=([bite(i) for i in range(5)], [], False)),
                  patch.object(meta_qa, "library_audit", side_effect=lambda b, *args: b),
                  patch.object(meta_qa, "plan_questions", side_effect=plan) as planner,
                  patch.object(meta_qa, "gemini_key", return_value="stub"),
                  patch.object(meta_verify, "verify", side_effect=verify),
                  patch.object(notify, "say"), patch.object(review, "comment") as comment,
                  patch.object(meta_qa, "issue_body", return_value="updated"),
                  patch.object(reel_cartoon, "topic_options", return_value=[]),
                  patch.object(review, "update_issue_body") as update):
                path = meta_qa.private_path("abc")
                path.write_text("previous")
                meta_qa.process_topic(topic, {"date": "2026-12-12"}, self.cfg, client=object())
                self.assertEqual(seen, [["v4"]])
                self.assertEqual(topic["qa"]["status"], "ready")
                self.assertEqual(update.called, passes)
                self.assertEqual(planner.called, passes)
                self.assertEqual(path.read_text() == "previous", not passes)
                if passes:
                    self.assertEqual(len(reel_council.speakers(topic["qa"]["bites"])), 2)
                    self.assertNotIn("retry_report", topic["qa"])
                else:
                    self.assertEqual(topic["qa"]["retry_report"]["sources"], {"v4": {"no_match": 1}})
                    self.assertIn("لم يطابق الصوت النص", comment.call_args.args[1])
                    self.assertNotIn("RuntimeError", comment.call_args.args[1])

    def test_four_channels_repeating_one_voice_do_not_end_source_search(self):
        from src import meta_original
        from copy import deepcopy
        cfg = deepcopy(self.cfg)
        cfg["youtube"]["meta_topics"]["qa"].update(max_videos=4, max_extra_videos=2, min_channels=4)
        videos = [{"channel": str(i), "video_id": str(i), "minutes": 10-i} for i in range(6)]

        def extract(v, *args, **kwargs):
            args[-1].append(v)
            return [dict(v, speaker="المحلل الأول" if int(v["video_id"]) < 4 else "ضيف مختلف", type="opinion")]

        with patch.object(meta_original, "find_originals", side_effect=lambda b, *a, **kw: b), \
                patch.object(meta_qa, "_extract_video", side_effect=extract) as calls:
            meta_qa.gemini_topic_bites({"title": "س", "videos": videos}, {"date": "2026-12-12"}, cfg, "key")
            self.assertEqual(calls.call_count, 5)
