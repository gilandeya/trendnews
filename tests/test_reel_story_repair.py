import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src import (meta_script, reel_cartoon, reel_checkpoint, reel_decision, reel_event,
                 reel_graphic, reel_quote, reel_render, reel_revision, store)
from src.config import load_config


class StoryRepair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        title = "هل تتجنب واشنطن حشدًا عسكريًا جديدًا قبل أي عملية ضد كوبا؟"
        quote = "قد لا يحتاجون إلى حشد جديد"
        transition = "هل يستبعد الخيار العسكري في ظل هذه المفاوضات؟"
        closing = "أي الخيارين يحسم مصير كوبا؟"
        stamp = "2026-12-19T16:00:00Z"
        self.draft = dict(id="draft", editorial_date="2026-12-20", meta_topic_id="topic",
                          decision_pass=1, decision_findings=[dict(code="first_answer", severity="warning")],
                          event_review=dict(status="expected", sources=[]),
                          editor_review=dict(notes=[
                              dict(severity="low", original=transition, note="يوحي بجواب حاسم"),
                              dict(severity="low", original=closing, note="يفترض خيارين حصريين")]),
                          hook_cartoon=dict(status="none", neutral_retry=True, cost_usd=.04),
                          reel_quote=dict(status="ready", text_ar="الخداع من أنفع ما يستعمل في الحرب"),
                          script=dict(version=2, title=title, hook_quote=quote, question=closing, scenes=[
                              dict(kind="title_card", text=title),
                              dict(kind="narration", role="context", text="بعد العملية العسكرية الأمريكية في فنزويلا، تتحدث مصادر عن تحضيرات أمريكية لعملية محتملة ضد كوبا، بالتوازي مع مفاوضات مع مسؤولين كوبيين."),
                              dict(kind="narration", role="question", q=0, text="ما طبيعة التحضيرات الأمريكية الجارية بشأن كوبا؟"),
                              dict(kind="clip", q=0, start=1, end=22, video_published=stamp, quote_arabic=quote),
                              dict(kind="narration", role="question", q=1, text=transition),
                              dict(kind="clip", q=1, start=1, end=19, video_published=stamp, quote_arabic="هناك مفاوضات مستمرة"),
                              dict(kind="question", text=closing)]))
        self.edits = [dict(n=1, text="هل تستطيع واشنطن مهاجمة كوبا دون حشد جديد؟"),
                      dict(n=5, text="وماذا يجري على طاولة المفاوضات؟"),
                      dict(n=7, text="كيف نميّز الضغط العسكري عن الاستعداد الفعلي للهجوم؟")]

    def test_repair_revision_cache_and_graphic(self):
        d = self.draft
        d["broll_plan"] = [dict(scene=1, sentence=0, text=d["script"]["scenes"][1]["text"],
                                map=dict(countries=["كوبا", "فنزويلا"]))]
        self.edits.append(dict(n=2, text="تتحدث مصادر عن تحضيرات أمريكية لعملية محتملة ضد كوبا. وتتواصل مفاوضات مع مسؤولين كوبيين."))
        self.assertEqual(set(reel_revision.flags(d)), {1, 2, 5, 7})
        with (patch.object(store, "draft_dir", return_value=self.root/"day"),
              patch("src.config.DRAFTS_DIR", self.root),
              patch.object(reel_revision.meta_qa, "private_path", return_value=self.root/"qa.json"),
              patch.object(reel_event, "collect", return_value=[]),
              patch.object(reel_cartoon, "plan") as paid,
              patch.object(reel_revision, "_ask", side_effect=[dict(edits=self.edits),
                           dict(approved=True, reason="ok")]) as ask):
            for _ in range(2):
                result = reel_revision.pending(d, "new", self.cfg, {}, dict(date=d["editorial_date"]))
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(len(result["script"]["scenes"]), 6)
            self.assertEqual(result["broll_plan"][0]["map"]["countries"], ["كوبا"])
            self.assertEqual([s["n"] for s in reel_revision._judge_view(result, d["script"], None, {})],
                             [1, 2, 4, 5, 6, 7])
            paid.assert_not_called()
            self.assertFalse(result["editor_review"]["notes"])
            self.assertEqual(result["reel_quote"]["status"], "none")
            self.assertEqual(result["hook_cartoon"]["mode"], "graphic")
            self.assertIsNone(reel_cartoon.usable(result, self.cfg))
            result["hook_cartoon"]["approved"] = True
            pieces = reel_cartoon.usable(result, self.cfg)
            self.assertEqual(len(reel_render._cartoon_pieces(pieces, self.cfg, self.root, 0)), 2)
            result["script"]["title"] = "عنوان مختلف"
            self.assertIsNone(reel_cartoon.usable(result, self.cfg))
        self.assertEqual(len(d["editor_review"]["notes"]), 2)

    def test_no_silent_approval_or_clip_edit(self):
        for changes in [[], self.edits[:2], [dict(n=4, text="تغيير؟")]]:
            with self.assertRaises(ValueError):
                reel_revision._apply(self.draft, changes, reel_revision.flags(self.draft), self.cfg)

    def test_no_stale_notes(self):
        self.draft["script"]["scenes"][4]["text"] = "ما الذي تغيّر؟"
        self.assertEqual(set(reel_revision.editorial_lines(self.draft)), {7})

    def test_earlier_answer_only_if_supported(self):
        d = self.draft
        before = reel_decision.timings(d["script"], self.cfg)[1]
        clips = [s for s in d["script"]["scenes"] if s["kind"] == "clip"]
        d["script"]["hook_quote"] = "هناك مفاوضات مستمرة"
        reel_decision.repair_lead(d, self.cfg)
        self.assertEqual(len(d["script"]["scenes"]), 7)
        d["script"]["hook_quote"] = clips[0]["quote_arabic"]
        reel_decision.repair_lead(d, self.cfg)
        self.assertLess(reel_decision.timings(d["script"], self.cfg)[1], before)
        self.assertEqual([s for s in d["script"]["scenes"] if s["kind"] == "clip"], clips)

    def test_context_has_own_sources_and_checkpoint(self):
        day = self.draft["editorial_date"]
        topic = dict(title="احتجاجات مزارعي فرنسا", auto_editorial=True, id="t", videos=[dict(video_id="a"*11)])
        row = dict(title=topic["title"], channel="news", description="تستمر احتجاجات مزارعي فرنسا في باريس",
                   published="2026-12-19T16:00:00Z")
        library = {"b"*11: row, "c"*11: dict(row, published="2026-12-19T01:59:59Z"),
                   "d"*11: dict(row, title="فرنسا", channel="other")}
        with patch("src.reel_discovery._library", return_value=library):
            key = reel_checkpoint.material_key(topic, day, dict(bites=[]))
            self.assertEqual([r["video_id"] for r in reel_event.collect(topic, day, [], self.cfg)], ["b"*11])
            row["description"] += " اليوم"
            self.assertNotEqual(key, reel_checkpoint.material_key(topic, day, dict(bites=[])))

    def test_openings(self):
        schema = reel_event.frame_tool(meta_script.CONTEXT_TOOL)["input_schema"]
        self.assertIn("openings", schema["required"])
        candidates = ["ما الذي تغير؟", "كيف حدث ذلك؟", "من يتأثر؟"]
        data = dict(openings=candidates, hook_question=candidates[0])
        self.assertEqual(reel_event.assess(data, [])["compared"], 3)
        candidates[2] = candidates[0]
        self.assertNotIn("compared", reel_event.assess(data, []))

    def test_quote_and_manual_art(self):
        d = self.draft
        self.assertFalse(reel_quote.suitable(d["reel_quote"], d["script"]))
        self.assertTrue(reel_quote.suitable(dict(text_ar="الحوار باب التفاهم"), d["script"]))
        d["cartoon_brief"] = dict(source="comment", text="فكرة المحرر")
        self.assertIs(reel_graphic.fallback(d, self.cfg, d["hook_cartoon"]), d["hook_cartoon"])

    def test_comparison_only_and_window(self):
        day = "2026-12-19T12:30:00Z"
        first = dict(video_id="a", published=day, channel="العربية", description="خبر عن بيروت وفي ملف آخر كوبا")
        second = dict(video_id="b", published=day, channel="CNN", description="Planning for Cuba", topic_match=True)
        self.draft["event_review"]["sources"] = [first]
        rows = [first, second, dict(second, video_id="c", channel="نسخة"),
                dict(second, video_id="d", channel="قديمة", published="2026-12-19T01:00:00Z", description="old"),
                dict(second, video_id="e", channel="أخرى", topic_match=False, description="unrelated")]
        original, extra = reel_event.review_evidence(self.draft, rows)
        self.assertEqual(original, [first])
        self.assertEqual(extra, [dict(second, comparison_only=True)])
        with self.assertRaises(ValueError):
            reel_event.review_evidence(self.draft, [second])

    def test_resume_rejected_context_only(self):
        day = "2026-12-19T12:30:00Z"
        first = dict(video_id="a", published=day, channel="العربية", description="خبر عن بيروت وفي ملف آخر كوبا")
        second = dict(video_id="b", published=day, channel="CNN", description="Planning for Cuba", topic_match=True)
        d = self.draft
        d["event_review"]["sources"] = [{k: first[k] for k in ("video_id", "published", "channel")}]
        reject = dict(approved=False, issue="scope", line=2, reason="السياق")
        with (patch.object(reel_revision.meta_qa, "private_path", return_value=self.root/"qa.json"),
              patch.object(reel_revision, "_ask", side_effect=[
                  dict(edits=[]), dict(edits=self.edits), reject,
                  dict(text="تتحدث مصادر عن خطط محتملة في كوبا."), reject]) as ask):
            for rows in ([first], [first], [first, second], [first, second]):
                with self.assertRaisesRegex(reel_revision.RevisionStop, "جملة السياق"):
                    reel_revision.correct(d, self.cfg, rows=rows)
            self.assertEqual([a.args[5] for a in ask.call_args_list],
                             ["edit_lines", "edit_lines", "verify_lines", "repair_context", "verify_lines"])
            self.assertEqual(ask.call_args_list[3].args[4]["must_change"], [2])
            self.assertEqual(len(ask.call_args_list[-1].args[4]["event"]), 2)
            self.assertNotIn("revision_checked", d)

    def test_judge_sees_extra_sources_without_publishing_descriptions(self):
        stamp = "2026-12-19T12:30:00Z"
        a = dict(video_id="a", published=stamp, channel="أ", description="خبر عن بيروت وفي ملف آخر كوبا")
        b = dict(video_id="b", published=stamp, channel="ب", description="Planning for Cuba", topic_match=True)
        self.draft["event_review"]["sources"] = [dict(video_id="a", channel="أ", published=stamp)]
        with (patch.object(reel_revision.meta_qa, "private_path", return_value=self.root/"qa.json"),
              patch.object(reel_revision, "_ask", side_effect=[dict(edits=self.edits),
                           dict(approved=False, issue="scope", line=2, reason="scope"),
                           dict(text="تتحدث مصادر عن خطط محتملة في كوبا."), dict(approved=True, reason="ok")]) as ask):
            result = reel_revision.correct(self.draft, self.cfg, rows=[a, b])
            self.assertEqual(ask.call_args_list[2].args[5], "repair_context")
            self.assertEqual(len(ask.call_args_list[-1].args[4]["event"]), 2)
            record = result["event_review"]
            self.assertEqual(record["status"], "expected")
            self.assertEqual(len(record["sources"]), 1)
            self.assertNotIn("description", record["compared_sources"][0])
            self.assertIn("للمقارنة فقط", " ".join(reel_event.review_lines(record)))

    def test_scope_budget_counts_other_lines_and_clip_allowance(self):
        scenes = self.draft["script"]["scenes"]
        scenes.append(dict(kind="narration", role="context", text="أربع كلمات في السياق"))
        scenes.append(dict(kind="clip", role="context"))
        edits = [dict(n=len(scenes)-1, text="نص مختصر")]
        self.assertEqual(reel_revision._remaining_context(scenes, edits, 2, self.cfg),
                         self.cfg.path("reel.script.v2.context_max_words") +
                         self.cfg.path("youtube.meta_topics.script.words_per_context_clip") - 2)

    def test_scope_too_long_then_short_in_same_call(self):
        long = "محتملة " * 44
        short = "نشرت القناة تقريرًا عن عملية محتملة في كوبا."
        reject = dict(approved=False, issue="scope", line=2, reason="scope")
        with (patch.object(reel_revision.meta_qa, "private_path", return_value=self.root/"qa.json"),
              patch.object(reel_revision, "_ask", side_effect=[dict(edits=self.edits), reject,
                           dict(text=long, short=short), dict(approved=True, reason="ok")]) as ask):
            for _ in range(2):
                result = reel_revision.correct(self.draft, self.cfg)
                self.assertEqual(result["script"]["scenes"][1]["text"], short)
            self.assertEqual(ask.call_count, 4)
            self.assertEqual(ask.call_args_list[2].args[4]["max_words"], {2: 25})
            self.assertIn("25", ask.call_args_list[2].args[3])

    def test_scope_budget_retry_once_then_stop(self):
        long = dict(text="عملية محتملة " * 22, short="عملية محتملة " * 18)
        reject = dict(approved=False, issue="scope", line=2, reason="scope")
        with (patch.object(reel_revision.meta_qa, "private_path", return_value=self.root/"qa.json"),
              patch.object(reel_revision, "_ask", side_effect=[dict(edits=self.edits), reject, long, long]) as ask):
            for _ in range(2):
                with self.assertRaisesRegex(reel_revision.RevisionStop, "الحد 25"):
                    reel_revision.correct(self.draft, self.cfg)
            self.assertEqual([c.args[5] for c in ask.call_args_list],
                             ["edit_lines", "verify_lines", "repair_context", "repair_context"])

    def test_no_loss_of_negation_or_condition(self):
        for cue in ("لم يحصل", "إذا حصل", "قد يحصل"):
            self.assertTrue(reel_revision._lost_context_guard(cue, "حصل"))
            self.assertFalse(reel_revision._lost_context_guard(cue, cue))
