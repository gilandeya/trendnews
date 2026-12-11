import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from src import costs, reel_advisory, reel_audio_cache
from src.config import load_config
from tools import reel_pilot


class ReelAdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.draft = {"id": "sample", "status": "published", "script": {"title": "عنوان", "scenes": [
            {"kind": "title_card", "text": "عنوان"},
            {"kind": "clip", "quote_arabic": "تأخر الاتفاق بسبب ترتيب الخطوات.",
             "video_url": "https://www.youtube.com/watch?v=example", "start": 12, "end": 27},
        ]}}
        costs.reset()
        self.addCleanup(costs.reset)

    def test_only_approved_clip_references_and_no_script_write(self):
        post = Mock()
        post.return_value.json.return_value = {
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "openings": [
                    {"narration": "ما الذي أخّر الاتفاق؟", "scene": 2, "reason": "يشرح السبب"},
                    {"narration": "هل اتفق الطرفان؟", "scene": 42, "reason": "ردّ من مصدر آخر"},
                    {"narration": "ما الذي أخّر الاتفاق؟", "scene": 2, "reason": "تكرار"},
                ],
            })}]}],
        }
        self.cfg["reel"]["advisory"]["prices_per_million"] = {"gpt-5-mini": {"input": 1, "output": 2}}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture"}):
            result = reel_advisory.review(self.draft, self.cfg, post=post)
        self.assertEqual(len(result["openings"]), 1)
        self.assertTrue(result["openings"][0]["url"].endswith("&t=12"))
        self.assertEqual(self.draft["script"]["scenes"][0]["text"], "عنوان")
        self.assertFalse(post.call_args.kwargs["json"]["store"])
        self.assertNotIn("tools", post.call_args.kwargs["json"])
        self.assertAlmostEqual(costs.usd(costs.snapshot(), self.cfg), 0.00014)

    def test_missing_key_preserves_ready_script(self):
        self.cfg["reel"]["advisory"]["enabled"] = True
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            reel_advisory.run(self.draft, self.cfg)
        self.assertNotIn("advisory_review", self.draft)
        self.assertTrue(self.draft["script"])

    def test_search_is_explicit_bounded_and_returns_citations(self):
        post = Mock()
        post.return_value.json.return_value = {"output": [{"type": "message", "content": [{
            "type": "output_text", "text": "مادة للمراجعة", "annotations": [
                {"type": "url_citation", "url": "https://example.com/archive"},
            ],
        }]}]}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture"}):
            result = reel_advisory.search_assets("صورة المؤتمر وتاريخها", self.cfg, post=post)
        self.assertEqual(result["citations"], ["https://example.com/archive"])
        self.assertEqual(post.call_args.kwargs["json"]["max_tool_calls"], 1)

    def test_translation_candidate_preserves_approved_quote(self):
        self.draft["script"]["scenes"][1]["quote_original"] = "It may take longer."
        post = Mock()
        post.return_value.json.return_value = {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": "قد يستغرق ذلك وقتًا أطول."},
        ]}]}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture"}):
            result = reel_advisory.translation_review(self.draft, self.cfg, 2, post=post)
        self.assertIn("قد", result["candidate"])
        self.assertEqual(result["approved"], self.draft["script"]["scenes"][1]["quote_arabic"])
        self.assertNotIn("tools", post.call_args.kwargs["json"])

    def test_audio_reused_only_for_same_provider_request(self):
        generate = Mock(return_value={"ok": True, "audio": b"mp3"})
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ", {"TRENDNEWS_REEL_AUDIO_CACHE": directory}
        ):
            request = {"text": "اختبار", "voice": "voice-a", "context": ["x", "y"]}
            reel_audio_cache.synthesize("elevenlabs", request, generate)
            cached = reel_audio_cache.synthesize("elevenlabs", request, generate)
            reel_audio_cache.synthesize("elevenlabs", {**request, "context": ["a", "b"]}, generate)
            reel_audio_cache.synthesize("google", request, generate)
        self.assertTrue(cached["cached"])
        self.assertEqual(generate.call_count, 3)

    def test_cohort_includes_rejected_spend_and_previous_writes(self):
        self.draft.update(cost_script={"tts": 0.5}, cost_script_previous={"tts": 0.25},
                          cost_renders=[{"tts": 1}, {"tts": 0.5}])
        rejected = {"status": "rejected", "cost_script": {"tts": 0.75}}
        result = reel_pilot.cohort([self.draft, rejected], self.cfg)
        self.assertEqual(result["recorded_usd_per_published"], 3.0)
        self.assertEqual(result["render_attempts_recorded"], 2)

    def test_storyboard_escapes_text_and_links_to_source(self):
        self.draft["script"]["title"] = "<script>"
        html = reel_pilot.storyboard(self.draft, self.cfg)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("example&amp;t=12", html)
        self.assertIn("أول جواب", html)
