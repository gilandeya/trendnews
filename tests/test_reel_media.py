import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import (meta_qa, meta_script, meta_topics, reel_clips, reel_editorial, reel_media,
                 reel_render as render, reel_script, store)
from src.config import load_config


class MediaRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TRENDNEWS_REELS_DIR=str(self.root)))
        self.enterContext(patch.dict(render._CLIP_CACHE, dir=None, used=[], hits=0))
        self.enterContext(patch.dict(reel_clips.DEADLINE, at=None))
        self.enterContext(patch.object(meta_qa, "video_meta", return_value={}))
        self.day = "2026-12-20"
        self.bites = [dict(bite_id=b, video_id=b, speaker=b, channel=b, text_original="a full sentence",
                           text_ar="نص الشاهد", start=4, end=11, heard=True, type="opinion",
                           video_published="2026-12-19T13:00:00Z") for b in "ab"]
        self.points = meta_script.bites_points(self.bites, self.day)
        self.scenes = [dict(s, kind="clip") for s in reel_script.valid_clips(self.points, [], self.cfg)]
        self.draft = dict(id="demo", format="reel", editorial_date=self.day, review_issue=12,
                          status="approved_script", script=dict(scenes=self.scenes))
        self.calls = []
        self.failed = {"a"}

    def download(self, vid, start, end, height, out):
        self.calls.append(vid)
        if vid in self.failed:
            raise RuntimeError("Sign in to confirm you’re not a bot")
        out.write_bytes(b"av")

    def deps(self):
        return render.Deps(load_points=lambda day: self.points, fetch_transcript=lambda vid: None,
                           download_clip=self.download, streams=lambda p: {"video", "audio"},
                           probe=lambda p: 15, sleep=Mock(), comment=Mock())

    def test_partial_retry_only_missing(self):
        deps = self.deps()
        for i in range(2):
            tmp = self.root / str(i)
            tmp.mkdir()
            render._cache_open(self.cfg, self.root)
            if not i:
                with self.assertRaises(render.ClipDownloadFailed) as failed:
                    render._fetch_clips(self.draft["script"], self.draft, self.cfg, deps, tmp)
                self.assertEqual(failed.exception.missing, [self.scenes[0]["point_id"]])
                self.failed.clear()
            else:
                clips, dropped, _ = render._fetch_clips(self.draft["script"], self.draft, self.cfg, deps, tmp)
                self.assertEqual(len(clips), 2)
                self.assertFalse(dropped)
        self.assertEqual(self.calls, ["a", "b", "a"])
        deps.sleep.assert_not_called()

    def test_confirmation_stops_tiers(self):
        runner = Mock(side_effect=RuntimeError("Sign in to confirm you're not a bot"))
        with self.assertRaises(reel_clips.ClipDownloadError):
            reel_clips.download_clip("a", 1, 10, 720, self.root / "x.mp4", None, runner=runner)
        runner.assert_called_once()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg")
    def test_preflight_real_streams_and_restore(self):
        sample = self.root / "test.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:d=13",
                        "-f", "lavfi", "-i", "sine=d=13", "-c:v", "libx264", "-c:a", "aac", str(sample)], check=True)
        deps = self.deps()
        deps.streams = render.probe_streams
        deps.download_clip = Mock(side_effect=lambda *args: shutil.copyfile(sample, args[-1]))
        with patch.object(render.Deps, "resolved", return_value=deps):
            self.assertEqual(reel_media.preflight(self.bites, self.day, self.cfg), (set(), ""))
        render._cache_open(self.cfg, self.root)
        clips, _, _ = render._fetch_clips(self.draft["script"], self.draft, self.cfg, deps, self.root)
        self.assertEqual(len(clips), 2)
        self.assertEqual(deps.download_clip.call_count, 2)
        self.assertEqual(render._CLIP_CACHE["hits"], 2)

    def test_alternative_before_writer(self):
        topic = dict(qa={})
        priv = dict(bites=self.bites + [dict(self.bites[0], bite_id="c", video_id="c")],
                    questions=[dict(text="سؤال")])
        def choose(t, *_):
            ids = [e["bite_id"] for e in t["qa"]["excluded"]]
            return dict(questions=[1], answers={1: ["b", "c" if "a" in ids else "a"]}), ""
        with (patch.object(reel_media.reel_board, "choose", side_effect=choose),
              patch.object(reel_media, "preflight", side_effect=[({"a"}, ""), (set(), "")]),
              patch.object(meta_script, "_compose", return_value=({}, {"status": "ready"})) as compose):
            reel_editorial._attempt(topic, dict(date=self.day), priv, self.cfg, None)
        compose.assert_called_once()
        self.assertEqual([b["bite_id"] for b in compose.call_args.args[5]], ["b", "c"])
        self.assertEqual(topic, dict(qa={}))

    def test_budget_and_no_infinite_revive(self):
        path = self.root / "day" / "demo.json"
        path.parent.mkdir()
        path.write_text(json.dumps(self.draft))
        deps = self.deps()
        failure = render.ClipDownloadFailed("channel", "unavailable")
        failure.missing = ["a"]
        with (patch.object(render, "_render", side_effect=failure),
              patch.object(store, "DRAFTS_DIR", self.root),
              patch.object(reel_media, "reselect", return_value="pending") as replace):
            for expected in ("queued", "queued", "failed"):
                d = json.loads(path.read_text())
                result = render.render_draft(path, d, self.cfg, deps, reels_dir=self.root)
                self.assertEqual(result["render_status"], expected)
            replace.assert_called_once()
            self.assertFalse(render.queued_reels(self.cfg))
            self.assertFalse(render.continue_pending(self.cfg, Mock()))
        self.assertEqual(json.loads(path.read_text())["render_attempts"], 3)

    def test_replacement_needs_new_review(self):
        self.draft.update(meta_topic_id="topic", publish_on_render=True)
        topic = dict(id="topic", qa={"status": "ready"}, auto_editorial=True, script_issue="12", script_draft="demo")
        source = self.root / "qa.json"
        source.write_text(json.dumps(dict(date=self.day, topic_id="topic", bites=self.bites)))
        def prepare(t, *_):
            self.assertNotIn("script_issue", t)
            self.assertNotIn("publish_on_render", t)
            self.assertEqual(t["qa"]["excluded"][0]["bite_id"], "a")
            t.update(script_issue=99, script_draft="fresh")
        with (patch.object(meta_qa, "private_path", return_value=source),
              patch.object(meta_topics, "_load_public", return_value=dict(topics=[topic])),
              patch.object(meta_topics, "_save_public") as save,
              patch.object(store, "update_draft") as update,
              patch.object(reel_editorial, "prepare") as run):
            ids = [self.scenes[0]["point_id"]]
            reel_media.reselect("path", self.draft, ids, self.cfg)
            update.assert_not_called()
            save.assert_not_called()
            run.side_effect = prepare
            self.assertIn("#99", reel_media.reselect("path", self.draft, ids, self.cfg))
            update.assert_called_once_with("path", status="superseded", replaced_by="fresh")
            self.assertEqual(topic["script_draft"], "fresh")

    def test_outage_defers_once_without_writing_or_spending_on_art(self):
        source = self.root / "topic.json"
        env = self.root / "env"
        source.write_text(json.dumps(dict(topic_id="topic", date=self.day, questions=[], bites=[])))
        topic = dict(title="خبر", id="topic", selected_from=7, auto_editorial=True)
        with (patch.object(meta_qa, "private_path", return_value=source),
              patch.dict(os.environ, GITHUB_ENV=str(env)),
              patch.object(reel_media, "choose", side_effect=reel_media.MediaUnavailable("توقف التنزيل")) as choose,
              patch.object(meta_script, "_compose") as write, patch("src.review.comment")):
            for i in range(3):
                self.assertIsNone(reel_editorial._write(topic, dict(date=self.day), self.cfg, None))
                self.assertEqual("editorial_error" in topic, i > 0)
            self.assertEqual(choose.call_count, 2)
            self.assertEqual(env.read_text().count("TRENDNEWS_MORE_EDITORIAL=1"), 1)
            write.assert_not_called()

    def test_actions_failure_only_on_terminal_error(self):
        with (patch.object(render, "load_config", return_value=self.cfg),
              patch("src.reel_recovery.process"), patch.object(reel_editorial, "process_pending"),
              patch("src.reel_sfx.ensure_safe", return_value={}),
              patch.object(render, "prune_old_reels", return_value=dict(deleted=0)),
              patch.object(render, "open_missing_reviews", return_value=0),
              patch.object(render, "pending_batch", return_value=[(self.root, self.draft)]),
              patch.object(render, "job_deadline", return_value=None), patch.object(render, "render_draft") as run):
            for status, code in [("queued", 0), ("failed", 1), ("rendered", 0)]:
                run.return_value = dict(render_status=status)
                self.assertEqual(render.main(["--pending", "--skip-qa"]), code)
