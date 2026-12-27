"""Offline tests for the private editorial handoff."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src import (config, meta_qa, meta_topics, meta_verify, reel_cartoon, reel_chat as chat,
                 reel_discovery, reel_editorial, reel_render, review, store, youtube_transcripts)


class Chat(unittest.TestCase):
    day = "2026-04-05"
    now = datetime(2026, 4, 5, 2, tzinfo=timezone.utc)

    @classmethod
    def setUpClass(cls):
        cls.cfg = config.load_config()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.enterContext(patch.object(chat, "root", return_value=self.base))
        self.enterContext(patch("src.llm.create", side_effect=AssertionError("paid call")))
        self.data = dict(date=self.day)
        self.topic = dict(id="abc012345678", title="اللقاء المرتقب", chat_edition=True,
                          auto_editorial=True, qa=dict(status="ready"), videos=[])
        self.story = dict(topic_id=self.topic["id"], date=self.day, title=self.topic["title"], revision=0)
        self.path = chat.script_file(self.topic, self.day)

    def test_no_paid_fallback_and_stale_files(self):
        with patch.object(store, "load_draft", return_value=None), patch.object(reel_editorial, "_write") as paid, \
                patch.object(review, "create_issue") as issue:
            reel_editorial.prepare(self.topic, self.data, self.cfg)
            self.assertNotIn("editorial_error", self.topic)
            for key, val in [("revision", 1), ("topic_id", "x"), ("date", "y"), ("title", "z")]:
                chat.write(self.path, dict(self.story, **{key: val}))
                with self.assertRaises(ValueError):
                    chat.read_story(self.topic, self.day)
                reel_editorial.prepare(self.topic, self.data, self.cfg)
                self.assertIn("chat_problem", self.topic)
            paid.assert_not_called()
            issue.assert_not_called()
        chat.write(self.path, self.story)
        self.assertEqual(chat.read_story(self.topic, self.day), self.story)

    def test_selection_and_private_sources(self):
        videos = [dict(video_id=str(i)*11, channel="Channel"+str(i), bloc=str(i), title="news",
                       duration_seconds=1800, published="2026-04-05T01:59:59Z") for i in range(5)]
        ids = [v["video_id"] for v in videos]
        chat.write(self.base / self.day / "topics.json",
                   dict(date=self.day, events=[dict(title=self.topic["title"], videos=ids)]))
        with patch.object(meta_topics, "_load_public", return_value=None), \
                patch.object(meta_topics, "_save_public") as save, \
                patch.object(review, "create_issue", return_value=dict(number=12)), \
                patch.object(meta_topics, "eligible_videos", return_value=videos):
            meta_topics.open_selection(self.cfg, self.day)
        topic = save.call_args.args[0]["topics"][0]
        self.assertTrue(topic["chat_edition"])
        topic["auto_editorial"] = True
        with patch.object(reel_discovery, "_library", return_value=dict(zip(ids, videos))), \
                patch.object(meta_qa, "get_segments", return_value=([dict(text="private words")], "en", False)):
            self.assertEqual(meta_qa.process_topic(topic, self.data, self.cfg, fetch=object(), now=self.now), "ready")
        self.assertEqual(json.loads((chat.folder(topic, self.day) / "sources.json").read_text())["narration"],
                         "fully_vocalized_ar")
        self.assertNotIn("private words", json.dumps(topic))
        self.assertIn("private words", (chat.folder(topic, self.day) / "sources.json").read_text())

    def test_transcript_binding_and_audio(self):
        clips = []
        library = {}
        for i, name in enumerate(("أحمد سليم", "خالد فؤاد")):
            vid = str(i)*11
            library[vid] = dict(channel="Channel"+str(i), published="2026-04-05T01:59:59Z")
            self.topic["videos"].append(dict(video_id=vid))
            clips.append(dict(video_id=vid, speaker=name, speaker_original=name, introduction="ضيفنا "+name,
                              lines=[1, 2], language="ar", original="هذه تجربة للتحقق من سلامة الصوت في المقطع.",
                              role="باحث سياسي", summary="اختبار", on_screen="most"))
        def load(vid):
            row = clips[int(vid[0])]
            return dict(segments=[dict(text=row["introduction"]), dict(start=10, dur=9, text=row["original"])])
        with patch.object(reel_discovery, "_library", return_value=library), \
                patch.object(youtube_transcripts, "load", side_effect=load), patch.object(meta_verify, "verify") as audio:
            def run():
                return chat.clips_for(self.topic, self.day, dict(clips=clips), self.cfg)
            with self.assertRaisesRegex(ValueError, "الصوت"):
                run()
            audio.assert_called_once()
            clips[0]["lines"] = [0, 1]
            with self.assertRaisesRegex(ValueError, "الأصلي"):
                run()
            clips[0]["lines"] = [1, 2]
            clips[0]["speaker_original"] = "آخر"
            with self.assertRaisesRegex(ValueError, "تعريف"):
                run()
            library["0"*11]["published"] = "2026-04-05T02:00:00Z"
            with self.assertRaisesRegex(ValueError, "نافذة"):
                run()
            audio.assert_called_once()

    def test_artwork_requires_approval(self):
        with patch.object(config, "DRAFTS_DIR", self.base), patch.object(store, "DRAFTS_DIR", self.base):
            draft = dict(id="a"*12, editorial_date=self.day, script=dict(scenes=[]))
            im = Image.new("RGBA", (60, 60))
            im.putpixel((20, 20), (255, 255, 255, 255))
            im.save(self.base / "shape.png")
            piece = dict(png="shape.png", name="ورقة", cue="اللقاء")
            chat.artwork(draft, self.base, dict(pieces=[piece, piece], idea="ورقتان", basis="اللقاء"), self.cfg)
            self.assertFalse(reel_cartoon.usable(draft, self.cfg))
            draft["hook_cartoon"]["approved"] = True
            self.assertEqual(len(reel_cartoon.usable(draft, self.cfg)), 2)
            with self.assertRaises(ValueError):
                chat.image_asset(self.base, "../shape.png", draft, "piece")

    def test_vocalized_narration_and_legacy_sources(self):
        fields = ["مَنْ يَقْرَأُ؟", "هَذَا خَبَرٌ.", "كَيْفَ قَرَأَ لِقَاءْ مَكِّيّْ؟", "مَاذَا تَغَيَّرَ؟"]
        hook, context, question, closing = fields
        chat.check_narration(hook, context, [question], closing)
        for i in range(4):
            edited = fields.copy()
            edited[i] = "هل تَغَيَّرَ؟"
            with self.assertRaisesRegex(ValueError, f"السطر {i+1}"):
                chat.check_narration(*edited[:2], [edited[2]], edited[3])
        story = dict(hook=hook, context="سياق", closing=closing, clips=[dict(question=question)])
        path = self.path.parent / "sources.json"
        chat.write(path, dict(narration="fully_vocalized_ar"))
        with self.assertRaisesRegex(ValueError, "السطر 2"):
            chat.build(self.topic, self.data, self.cfg, story)
        chat.write(path, {})
        with self.assertRaisesRegex(ValueError, "المراجعة غير مكتملة"):
            chat.build(self.topic, self.data, self.cfg, dict(story, review={}))

    def test_local_render(self):
        cfg = chat.render_config(self.cfg)
        deps = chat.render_deps(reel_render.Deps(), cfg)
        self.assertIsNone(deps.gemini_speakers)
        self.assertIsNone(deps.read_chyron)
        self.assertIsNone(deps.make_queries)
        self.assertTrue(deps.transcribe_words)
        self.assertEqual(deps.diacritize("تَعِزْ")[0], "تَعِزْ")
        with self.assertRaises(RuntimeError):
            deps.voice_session._google("test", "x")
        draft = dict(chat_edition=True, editorial_date=self.day, meta_topic_id=self.topic["id"],
                     id="a"*12, chat_digest="wrong")
        chat.write(self.path.parent / ("a"*12+".verified.json"), dict(bites=[]))
        with self.assertRaises(ValueError):
            reel_render._render_points(draft, deps)

    def test_retry_missing_transcript_without_models(self):
        self.topic["qa"] = {}
        video = dict(video_id="a"*11, channel="A", published="2026-04-05T01:59:59Z")
        self.topic["videos"] = [video]
        with patch.object(reel_discovery, "_library", return_value={video["video_id"]: video}), \
                patch.object(meta_qa, "get_segments", side_effect=[(None, "blocked", True),
                                                                  ([dict(text="local")], "ar", True)]):
            def run():
                return meta_qa.process_topic(self.topic, self.data, self.cfg, fetch=object(), now=self.now)
            self.assertEqual(run(), "failed")
            self.assertEqual(run(), "ready")
            self.assertNotIn("error", self.topic["qa"])

    def test_collection_skips_paid_grouping(self):
        with patch.object(meta_topics, "run") as paid, patch.object(chat, "collect_day") as export:
            meta_topics.preview_safe(self.cfg)
            export.assert_called_once_with(self.cfg)
            paid.assert_not_called()
        with self.assertRaises(ValueError):
            chat.write(config.STATE_DIR / "reel_chat" / "sources.json", {})
