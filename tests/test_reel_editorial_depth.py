import os
import unittest
from unittest.mock import patch

from src import meta_qa, reel_board, reel_cartoon, reel_decision, reel_hook_search, youtube_publish
from src.config import load_config


class EditorialDepth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.topic = dict(auto_editorial=True, title="تصويت الكونغرس على القانون")
        self.quote = "لن تصبح الوثائق متاحة غدا وقد يستغرق النشر وقتا"
        self.draft = dict(editorial_date="2026-12-19", script=dict(version=2, hook_quote=self.quote, scenes=[
            dict(kind="title_card", text="هل يعني تصويت الكونغرس نشر ملفات التحقيق فورًا؟"),
            dict(kind="narration", role="context",
                 text="في 17 ديسمبر، صوّت الكونغرس الأمريكي لتجاوز فيتو الرئيس على قانون يلزم وزارة العدل بنشر مزيد من ملفات التحقيق."),
            dict(kind="narration", role="question", q=0, text="ما المسار القانوني المتوقع للملفات بعد سريان هذا القانون؟"),
            dict(kind="clip", q=0, start=1, end=15, quote_arabic=self.quote),
        ]))

    def test_evidence_required_for_shorter_lead(self):
        script = self.draft["script"]
        for quote in ["نص غير موجود في المقطع", self.quote]:
            script["hook_quote"] = quote
            reel_decision.repair_lead(self.draft, self.cfg)
            self.assertEqual(len(self.draft["script"]["scenes"]), 3 if quote == self.quote else 4)
        self.assertEqual(self.draft["script"]["scenes"][0]["hook_q"], 0)
        self.assertEqual(self.draft["script"]["scenes"][-1], script["scenes"][-1])

    def test_specific_transition_stays(self):
        self.draft["script"]["scenes"][2]["text"] = "ما المسار القانوني إذا رفضت الوزارة النشر؟"
        reel_decision.repair_lead(self.draft, self.cfg)
        self.assertEqual(len(self.draft["script"]["scenes"]), 4)

    def choose(self, second):
        texts = ["النشر يحتاج قرار المحكمة الفدرالية بعد رفض الوزارة تنفيذ القانون", second,
                 "الضحايا يطالبون بحماية بياناتهم الشخصية قبل الإعلان عن الوثائق"]
        bites = [dict(bite_id=str(i), speaker=str(i), type="opinion", start=1, end=11+i,
                      text_ar=t, heard=True, channel=str(i)) for i, t in enumerate(texts)]
        priv = dict(titles=["متى تظهر الوثائق؟"], bites=bites,
                    questions=[dict(text="متى تظهر الوثائق؟",
                                    answers=[dict(bite_id=b["bite_id"], supports=[1]) for b in bites])])
        result, error = reel_board.choose(self.topic, priv, self.cfg)
        self.assertFalse(error)
        return result["answers"][1]

    def test_prefer_new_contribution(self):
        self.assertIn("2", self.choose("بعد رفض الوزارة تنفيذ القانون يحتاج النشر قرار المحكمة الفدرالية"))

    def test_jurisdiction(self):
        self.assertNotIn("1", self.choose("سينتقل الخلاف إلى المحكمة الدستورية"))
        self.assertIn("قانون وقضاء", reel_board.brief(self.topic))
        self.draft["script"]["scenes"][-1]["quote_arabic"] = "ثم المحكمة الدستورية"
        self.assertIn("jurisdiction", [r["code"] for r in reel_decision.findings(self.draft, self.cfg)])

    @patch.dict(os.environ, GEMINI_API_KEY="fake")
    def test_neutral_without_drawing_risky_concept(self):
        self.assertTrue(reel_cartoon._direction_sensitive(dict(idea_ar="حبل مربوط بصندوق ويشده الطرف الآخر")))
        with patch.object(reel_cartoon, "scene_concept",
                          side_effect=[(None, reel_cartoon._RISKY_SCENE), (None, "لا بديل")]) as plans, \
                patch.object(reel_cartoon, "_draw_read") as draw:
            result = reel_cartoon.plan(self.draft, self.cfg)
        self.assertTrue(result["neutral_retry"])
        self.assertTrue(plans.call_args.args[0]["_neutral"])
        self.assertEqual(plans.call_count, 2)
        draw.assert_not_called()

    def test_topic_reports_share_retry_budget(self):
        old = [dict(video_id="old")]
        pool = [dict(video_id=str(i)) for i in range(4)]
        search = dict(attempts=[], gemini_vet=dict(checked=1, ok=0))
        with patch.object(reel_hook_search, "_attempt", return_value=(pool, {})), \
                patch.object(reel_hook_search, "topic_video_candidates", return_value=old + [dict(video_id="report")]), \
                patch.object(reel_hook_search, "gemini_vet", return_value=dict(checked=4, ok=0)) as vet:
            result = reel_hook_search._footage_retry(self.draft, {}, "", self.cfg, None, [], old,
                                                     search["gemini_vet"], search)
        self.assertEqual(len(vet.call_args.args[0]), 4)
        self.assertIn("report", [r["video_id"] for r in result])
        self.assertEqual(result.count(old[0]), 1)
        self.draft.update(id="id", hook_search=search, hook_pick=3, hook_candidates=result)
        self.assertIn("شمل 5", " ".join(youtube_publish._reel_hook_lines(self.draft, {})))

    def test_only_defer_low_scores_after_coverage(self):
        rows = [dict(video_id=str(i)) for i in range(6)]
        scores = {str(i): (0 if i in (1, 4) else 3) for i in range(6)}
        stats = {}
        def extract(v, *args, **kwargs):
            return [dict(speaker=v["video_id"], channel=v["video_id"], type="opinion", text_ar="مداخلة")]
        with patch.object(meta_qa, "rank_videos", return_value=scores), \
                patch.object(meta_qa, "topic_videos", return_value=rows), \
                patch.object(meta_qa, "_extract_video", side_effect=extract) as calls, \
                patch("src.meta_original.find_originals", return_value=[]):
            meta_qa.gemini_topic_bites(self.topic, dict(date="2026-12-19"), self.cfg, "fake", stats=stats)
        self.assertEqual(stats["deferred_low_score"], ["4"])
        self.assertEqual(calls.call_count, 5)

    def test_old_review_stops_before_render_once(self):
        from src import publish, review, store
        self.draft.update(id="draft", status="pending", script_status="ready", decision_pass=1,
                          meta_topic_id="news", review_issue=22)
        self.draft["script"]["scenes"][-1].update(quote_arabic="ثم المحكمة الدستورية",
                                                 video_published="2026-12-18T18:00:05Z")
        with (patch.object(store, "load_draft", return_value=("path", self.draft)),
              patch.object(store, "update_draft") as save, patch.object(review, "comment"),
              patch("src.reel_recovery.request", return_value="requested") as request):
            self.assertEqual(publish.approve_reel_scripts(22, ["draft"], "", self.cfg), ["draft"])
            request.assert_called_once()
            save.assert_not_called()
        reel_decision.refresh_timing(self.draft, self.cfg)
        self.assertFalse(reel_decision.needs_domain_review(self.draft))
