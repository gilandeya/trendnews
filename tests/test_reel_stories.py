import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from src import meta_script, reel_board, reel_council, reel_decision, reel_event, reel_graphic, reel_script, reel_stories
from src.config import load_config


class StorySelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        hook = "ماذا يحدث في الميناء؟"
        quote = "قد لا يحتاج الميناء إلى إغلاق كامل"
        closing = "ما الذي ينتظر السكان؟"
        self.script = dict(version=2, title=hook, hook_quote=quote, question=closing, scenes=[
            dict(kind="title_card", text=hook),
            dict(kind="narration", role="context", text="قد تغلق السلطات رصيفين دون تحديد الموعد."),
            dict(kind="narration", role="question", text="ما الخطوات التي اتخذتها السلطات؟", q=0),
            dict(kind="clip", point_id="a", q=0, start=5, end=24, quote_arabic=quote),
            dict(kind="narration", role="question", text="ماذا عن المفاوضات؟", q=1),
            dict(kind="clip", point_id="b", q=1, start=1, end=22, quote_arabic="المفاوضات جارية بشأن الأجور"),
            dict(kind="question", text=closing)])
        title = "هل يحتاج الميناء إلى إغلاق كامل؟"
        self.best = dict(hook=title, context=["قد يتوقف رصيفان دون موعد محدد."],
                         questions=[title, "كيف تسير المفاوضات بشأن الميناء؟"],
                         closing="كيف تغيّر المفاوضات احتمال إغلاق الميناء؟")
        self.other = dict(self.best, hook="ما الذي ينتظر الميناء؟", context=["قد يغلق رصيفان دون موعد."],
                          questions=["ماذا عن الإغلاق؟", "أين وصلت المفاوضات؟"], closing="ماذا ينتظر العمال؟")

    def test_writer_and_selection(self):
        schema = reel_event.frame_tool(meta_script.CONTEXT_TOOL)["input_schema"]
        self.assertIn("alternatives", schema["required"])
        self.assertEqual(schema["properties"]["alternatives"]["maxItems"], 2)
        self.assertIn("alternatives", reel_board.brief(dict(_event_rows=[])))
        self.assertNotIn("alternatives", reel_board.brief({}))
        before = deepcopy(self.script)
        selected = reel_stories.select(self.script, [self.other, self.best], self.cfg)
        self.assertEqual(selected["story_selection"], dict(eligible=3, selected=3))
        self.assertEqual(self.script, before)
        self.assertEqual(selected["title"], self.best["hook"])
        self.assertEqual(selected["question"], self.best["closing"])
        draft = dict(script=selected, editorial_date=True)
        reel_decision.repair_lead(draft, self.cfg)
        final = draft["script"]
        self.assertEqual([s for _, s in reel_council.answer_scenes(final)], [before["scenes"][i] for i in (3, 5)])
        self.assertLess(reel_decision.timings(final, self.cfg)[1], reel_decision.timings(before, self.cfg)[1])
        self.assertIn("3 من 3", reel_council.review_lines(final, reel_script.scene_durations(final, self.cfg), self.cfg)[2])

    def test_connected_arc_keeps_clips_and_survives_revision(self):
        from src import reel_revision
        link = "لكن المفاوضات بشأن الأجور مستمرة."
        arc = dict(self.best, questions=[self.best["hook"], link])
        result = reel_stories.select(self.script, [self.best, arc], self.cfg)
        self.assertTrue(result["story_arc"])
        self.assertEqual(result["scenes"][0]["hook_q"], 0)
        self.assertFalse(any(s.get("role") == "question" for s in result["scenes"]))
        self.assertEqual(result["scenes"][3]["role"], "bridge")
        self.assertEqual([s for _, s in reel_council.answer_scenes(result)],
                         [s for _, s in reel_council.answer_scenes(self.script)])
        self.assertEqual(self.script["scenes"][4]["role"], "question")
        valid = [dict(point_id=k, speaker_name=k) for k in "ab"]
        self.assertEqual(reel_script.validate_v2(result, valid, self.cfg), [])
        with patch.object(reel_decision, "problems", return_value=[]):
            draft = dict(script=result)
            revised = reel_revision._apply(draft, [dict(n=4, text="وتستمر المفاوضات بشأن الأجور.")], {4}, self.cfg)
            self.assertEqual(revised["script"]["scenes"][3]["role"], "bridge")
            with self.assertRaises(reel_revision.RevisionStop):
                reel_revision._apply(draft, [dict(n=4, text="ماذا عن المفاوضات؟")], {4}, self.cfg)

    def test_disconnected_or_fabricated_link_falls_back(self):
        for link in ["وهنا المفاجأة الكبرى.", "دخلت المفاوضات يومها 30.", "المفاوضات؟.", ""]:
            arc = dict(self.best, questions=[self.best["hook"], link])
            result = reel_stories.select(self.script, [arc, self.best], self.cfg)
            self.assertFalse(result.get("story_arc"))
            self.assertEqual(result["story_selection"]["selected"], 3)

    def test_non_answer_evidence_is_indexed_without_reopening_exclusions(self):
        topic = dict(title="إغلاق الميناء", auto_editorial=True, qa=dict(excluded=[dict(bite_id="out")]))
        def clip(key, **kw):
            return dict(dict(bite_id=key, heard=True, audio=dict(status="ok"), speaker=key,
                             text_ar="إغلاق الميناء يعطل الشحن", on_screen="most", start=1, end=8,
                             speaker_kind="guest", type="opinion"), **kw)
        bites = [clip(k) for k in ("weak", "out", "old", "context", "witness")]
        bites += [clip("silent", heard=False), clip("host", is_host=True), clip("other", text_ar="أسعار القمح")]
        priv = dict(bites=bites, questions=[dict(text="لماذا؟", answers=[dict(bite_id="weak", fit="weak")])],
                    context=[dict(bite_id="context")])
        pool = reel_board.story_pool(topic, priv, {b["bite_id"] for b in bites} - {"old"}, self.cfg)
        self.assertEqual(len(priv["questions"]), 1)
        self.assertEqual([a["bite_id"] for a in pool["questions"][-1]["answers"]], ["witness"])

    def test_witness_can_extend_but_not_replace_opening_evidence(self):
        topic = dict(title="إغلاق الميناء", auto_editorial=True)
        def clip(bid, name, text):
            return dict(bite_id=bid, speaker=name, text_ar=text, type="opinion", heard=True,
                        audio=dict(status="ok"), on_screen="most", start=1, end=15)
        priv = dict(titles=["كيف يؤثر إغلاق الميناء على السكان؟"],
                    questions=[dict(text="كيف تغيرت الأسعار؟", answers=[dict(bite_id="a", supports=[1])])],
                    bites=[clip("a", "سالم", "ارتفعت أسعار السلع في المدينة"),
                           clip("b", "خالد", "إغلاق الميناء عطّل شحن السلع"),
                           clip("c", "محمود", "إغلاق الميناء أثر في الصيد")])
        pool = reel_board.story_pool(topic, priv, {"a", "b", "c"}, self.cfg)
        marks, reason = reel_board.choose(topic, pool, self.cfg)
        self.assertFalse(reason)
        _, clips = meta_script.selected_material(marks, pool, self.cfg)
        self.assertEqual([b["bite_id"] for b in clips], ["a", "b"])
        topic["qa"] = dict(excluded=[dict(bite_id="a")])
        self.assertFalse(reel_board.choose(topic, pool, self.cfg)[0])

    def test_invalid_variants(self):
        for invalid in [None, dict(clip="b"), dict(self.best, clip="a"), dict(self.best, questions=["لماذا؟"]),
                        dict(self.best, context=["تغلق السلطات رصيفين."]), dict(self.best, context=["قد يغلق 3 دون موعد."]),
                        dict(self.best, context=["قد دون " + "كلمة " * 30]), dict(self.best, closing=self.best["hook"]),
                        dict(self.best, hook="راجع [2]؟"), dict(self.best, questions=["هل؟", "وماذا بعد؟"])]:
            with self.subTest(invalid=invalid):
                selected = reel_stories.select(self.script, [invalid, self.best], self.cfg)
                self.assertEqual(selected["story_selection"], dict(eligible=2, selected=3))

    def test_duplicates_missing_evidence_and_legacy(self):
        result = reel_stories.select(self.script, [self.best, self.best], self.cfg)
        self.assertEqual(result["story_selection"]["eligible"], 2)
        self.assertIs(reel_stories.select(self.script, [], self.cfg), self.script)
        self.script.pop("hook_quote")
        self.assertIs(reel_stories.select(self.script, [self.best, self.other], self.cfg), self.script)

    def test_context_clip_identity(self):
        self.script["scenes"].insert(2, dict(kind="clip", role="context", speaker_name="يوسف الصالح",
                                             quote_arabic="سيستمر العمل", q="c0", start=1, end=4))
        self.assertFalse(reel_stories.context_ok(self.script, self.cfg))
        self.script["scenes"][1]["text"] = "يتحدث يوسف الصالح عن المشروع."
        self.assertTrue(reel_stories.context_ok(self.script, self.cfg))

    def test_local_art_uses_dialogue_from_answers(self):
        draft = dict(id="sample", editorial_date="2026-12-20", script=self.script)
        with TemporaryDirectory() as folder, patch("src.store.draft_dir", return_value=Path(folder)):
            rec = reel_graphic.fallback(draft, self.cfg, {})
            self.assertEqual(rec["model"], "local")
            self.assertIn("حوار", rec["idea_ar"])
            self.assertFalse(rec.get("approved"))

    def test_only_winner_reaches_audit(self):
        draft = dict(editorial_date="2026-12-20", meta_topic_id="topic")
        scenes = self.script["scenes"]
        title = self.script["title"]
        clips = [dict(s, library_audited=True) for _, s in reel_council.answer_scenes(self.script)]
        evidence = "قد تغلق السلطات رصيفين دون تحديد الموعد."
        topic = dict(auto_editorial=True, title=title, _event_rows=[
            dict(video_id="v", channel="channel", description=evidence, published="2026-12-19T10:00:00Z")])
        data = dict(event_status="expected", event_evidence=[dict(video_id="v", quote=evidence)],
                    alternatives=[self.best, self.other], hook_question=title, hook_quote=self.script["hook_quote"],
                    context=[evidence], questions=[scenes[i]["text"] for i in (2, 4)],
                    closing_question=self.script["question"], openings=[title, self.best["hook"], self.other["hook"]])
        block = SimpleNamespace(type="tool_use", name=meta_script.CONTEXT_TOOL["name"], input=data)
        questions = [dict(text=scenes[i]["text"], bite_ids=[bid]) for i, bid in [(2, "a"), (4, "b")]]
        bites = {c["point_id"]: dict(c, heard=True) for c in clips}
        build = meta_script.make_builder(title, [title], topic, questions, bites, {b: b for b in bites},
                                         [], self.cfg, None, [], draft=draft)
        with (patch.object(meta_script, "_create", return_value=SimpleNamespace(content=[block])) as writer,
              patch.object(reel_script, "valid_clips", return_value=clips),
              patch("src.reel_identity.identify", return_value=clips),
              patch.object(reel_script, "next_narrator_pair", return_value=None),
              patch.object(reel_script, "next_narrator", return_value="male"),
              patch.object(reel_script, "_audit_names", side_effect=StopIteration) as audit,
              self.assertRaises(StopIteration)):
            reel_script._write_for_draft(draft, topic, [], "", [], self.cfg, builder=build)
        writer.assert_called_once()
        audit.assert_called_once()
        self.assertEqual(audit.call_args.args[1]["title"], self.best["hook"])
        self.assertEqual(draft["headlines"], [self.best["hook"]])
        self.assertNotIn("_alternatives", draft["event_review"])
