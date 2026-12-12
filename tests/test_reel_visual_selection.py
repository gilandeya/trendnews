import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import meta_qa, meta_script, meta_topics, reel_render, reel_script, review
from src.config import load_config


class VisualSelectionTests(unittest.TestCase):
    def test_visibility_keeps_unknown_distinct_from_audio_only(self):
        self.assertEqual(meta_qa.visual_status({"on_screen": "partly"}), "partial")
        self.assertEqual(meta_qa.visual_status({"on_screen": "most"}), "visible")
        self.assertEqual(meta_qa.visual_status({"on_screen": "none"}), "audio_only")
        self.assertEqual(meta_qa.visual_status({}), "unknown")
        self.assertEqual(meta_qa.public_bite({"on_screen": "none"})["on_screen"], "none")

    def test_override_requires_checked_checkbox(self):
        line = "- [ ] أوافق استثنائيًا <!-- maudio-only -->"
        self.assertFalse(meta_qa.read_marks(line)["allow_audio_only_analysis"])
        self.assertTrue(meta_qa.read_marks(line.replace("[ ]", "[x]"))["allow_audio_only_analysis"])

    def test_all_audio_only_stops_before_script_and_keeps_selections(self):
        cfg = load_config()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps({
                "bites": [{"bite_id": "v1:g24", "on_screen": "none"}],
                "questions": [{"text": "ما السبب؟"}],
            }))
            topic = {"id": "abc123", "title": "اختبار"}
            body = ("<!-- mtopic-issue:abc123 -->\n<!-- meta-date:2026-12-12 -->\n"
                    "- [x] سؤال <!-- mq:1 -->\n- [x] جواب <!-- ma:1:v1:g24 -->\n" + meta_qa.AUDIO_ONLY_OVERRIDE)
            with (patch.object(meta_topics, "_load_public", return_value={"date": "2026-12-12", "topics": [topic]}),
                  patch.object(meta_qa, "private_path", return_value=path),
                  patch.object(review, "comment") as comment, patch.object(review, "remove_label") as remove,
                  patch.object(review, "update_issue_body") as rewrite, patch.object(reel_script, "write_for_draft") as write):
                self.assertEqual(meta_script.finalize(42, body, cfg), 0)
            self.assertIn("صوت فقط", comment.call_args.args[1])
            remove.assert_called_once_with(42, "approved")
            rewrite.assert_not_called()
            write.assert_not_called()

    def test_render_blocks_if_all_remaining_analysis_is_audio_only(self):
        cfg = load_config()
        script = {"scenes": [{"kind": "clip", "role": "context"}, {"kind": "clip"}]}
        clips = {0: {}, 1: {"audio_only": {"source": "web"}}}
        with patch.object(reel_render, "_prune_mismatched", return_value=(clips, set())):
            with self.assertRaisesRegex(RuntimeError, "صوت فقط"):
                reel_render._assemble(script, clips, cfg, reel_render.Deps(), Path("."), "",
                                      draft={"meta_topic_id": "sample"})


class StoryboardTests(unittest.TestCase):
    def test_storyboard_distinguishes_context_evidence_from_analysis(self):
        cfg = load_config()
        scenes = [
            {"kind": "title_card", "text": "ما الذي حدث؟"},
            {"kind": "narration", "role": "context", "text": "شرح | التعريف"},
            {"kind": "clip", "role": "context", "video_url": "https://youtu.be/source", "start": 30, "end": 44},
            {"kind": "clip", "video_url": "https://youtu.be/answer", "start": 2, "end": 16,
             "audio_only": True, "quote_arabic": "الأثر الاقتصادي"},
            {"kind": "question", "text": "ماذا بعد؟"},
        ]
        script = {"version": 2, "scenes": scenes}
        durations = reel_script.scene_durations(script, cfg)
        page = "\n".join(reel_script.storyboard_lines({
            "script": script, "broll_plan": [{"scene": 1, "visual": "خريطة المنطقة"}],
            "hook_cartoon": {"pending": True},
        }, cfg))
        self.assertIn(f"أول مقتطف مصدر **{reel_script._mmss(sum(durations[:2]))}**", page)
        self.assertIn(f"أول إجابة تحليلية **{reel_script._mmss(sum(durations[:3]))}**", page)
        self.assertIn("شرح &#124; التعريف", page)
        self.assertIn("مقترح: خريطة المنطقة", page)
        self.assertIn("https://youtu.be/source?t=30", page)
        self.assertIn("صورة أو بطاقة صوت", page)
        self.assertIn("وكاريكاتير إن اعتُمد", page)
