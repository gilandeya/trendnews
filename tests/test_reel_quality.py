"""اختبارات بوابة التركيب والمعاينة: python -m unittest tests.test_reel_quality."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from src import reel_quality, reel_render, reel_review, store
from src.config import load_config


def final_metadata(duration):
    """بيانات ffprobe للمقاطع الوهمية في اختبارات أوامر الرندر."""
    return {
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": duration},
        "streams": [{"codec_type": kind, "duration": duration, "nb_read_frames": 1}
                    for kind in ("video", "audio")],
    }


class ReelQualityTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.rcfg = self.cfg.path("reel.render")

    def validate(self, metadata, expected=2.0, expect_audio=True):
        return reel_quality.validate_mp4(
            metadata, expect_audio=expect_audio, expected=expected,
            tolerance=self.rcfg["duration_tolerance"], error_short=self.rcfg["texts"]["error_short"],
        )

    def test_duration_uses_shortest_required_track(self):
        info = final_metadata(2.0)
        info["streams"][0]["duration"] = 0.5
        self.assertEqual(self.validate(info), 2.0)
        info["streams"][0]["duration"] = 0.49
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "0.5"):
            self.validate(info)
        for invalid in (None, "N/A", "nan", "inf", 0, -1):
            with self.subTest(duration=invalid):
                info["format"]["duration"] = invalid
                with self.assertRaisesRegex(reel_quality.ReelQualityError, "مدة MP4"):
                    self.validate(info)

    def test_require_decoded_video_and_expected_audio(self):
        info = final_metadata(2.0)
        info["streams"].pop()
        self.assertEqual(self.validate(info, expect_audio=False), 2.0)
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "صوت"):
            self.validate(info)
        video = info["streams"][0]
        video["disposition"] = {"attached_pic": 1}
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "صورة"):
            self.validate(info, expect_audio=False)
        video["disposition"] = {}
        video["nb_read_frames"] = 0
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "صورة"):
            self.validate(info, expect_audio=False)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "يتطلب FFmpeg")
    def test_real_mp4_and_truncated_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            full = Path(folder) / "valid.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:d=2",
                 "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-c:a", "aac",
                 "-movflags", "+faststart", str(full)], check=True, capture_output=True,
            )
            info = reel_quality.inspect_mp4(full, timeout=30)
            self.assertAlmostEqual(self.validate(info), 2.0, places=1)
            damaged = full.with_name("damaged.mp4")
            payload = full.read_bytes()
            damaged.write_bytes(payload[:len(payload) * 3 // 4])
            with self.assertRaises(reel_quality.ReelQualityError):
                reel_quality.inspect_mp4(damaged, timeout=30)


class ReelDraftQualityTests(unittest.TestCase):
    def render(self, root, gif_error=None, bad_video=False):
        cfg = load_config()
        cfg["reel"]["review"]["enabled"] = False
        cfg["reel"]["render"]["budget"]["enabled"] = False
        cfg["reel"]["render"]["background"]["navy_canvas"] = False
        path = root / "drafts" / "2026-12-03" / "sample.json"
        path.parent.mkdir(parents=True)
        draft = {"id": "sample", "review_issue": 123, "script": {"scenes": [{"kind": "narration"}]},
                 "reel_gif": "reels/2026-12-03/sample.gif", "publish_on_render": bad_video}
        path.write_text("{}", encoding="utf-8")
        store.update_draft(path, **draft)
        reels = root / "reels"
        dest = reels / path.parent.name / "sample.mp4"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"old mp4")
        gif = dest.with_suffix(".gif")
        gif.write_bytes(b"old gif")
        info = final_metadata(4.0)
        if bad_video:
            info["streams"].pop(0)
        commands = []

        def run(cmd):
            candidate = Path(cmd[-1])
            self.assertNotEqual(candidate, gif)
            self.assertEqual(gif.read_bytes(), b"old gif")
            self.assertEqual(dest.read_bytes(), b"new mp4")
            commands.append(candidate)
            candidate.write_bytes(b"new gif")
            if gif_error:
                raise gif_error

        def join(*args):
            args[-1]["expected"] = 4.0
            return root / "joined.mp4"

        def final_pass(joined, final, *args, sfx=None):
            final.write_bytes(b"new mp4")

        with ExitStack() as stack:
            for name, value in {
                "_fetch_clips": ({0: {}, 1: {}}, [], []),
                "_resolve_background": (None, {}),
                "_ensure_broll_plan": None,
                "_ensure_hook_candidates": None,
                "_broll_wanted": False,
                "_drop_stale_auto_hook": None,
                "_auto_hook": None,
                "_pre_hook_entries": [],
                "_assemble": ([], ["narration"], [4.0]),
                "_cache_open": None,
                "_cache_clear_used": None,
            }.items():
                stack.enter_context(patch.object(reel_render, name, return_value=value))
            stack.enter_context(patch.object(reel_render, "_join", side_effect=join))
            stack.enter_context(patch.object(reel_render, "_final_pass", side_effect=final_pass))
            publish = stack.enter_context(patch.object(reel_render, "_publish_on_render"))
            stack.enter_context(patch.object(reel_render, "_after_failure", return_value=(123, "")))
            comments = []
            deps = reel_render.Deps(run=run, comment=lambda issue, text: comments.append(text),
                                    synthesize=lambda *args: None, inspect_final=lambda _: info)
            result = reel_render.render_draft(path, draft, cfg, deps, reels_dir=reels, workdir=root / "work")
            publish.assert_not_called()
            self.assertEqual(len(comments), 1)
            if bad_video:
                self.assertNotIn("رابط الفيديو للمتصفح", comments[0])
            else:
                url = cfg.path("reel.render.data_link_base") + result["reel_file"]
                block = f"```text\n{url}\n```"
                self.assertIn(block, comments[0])
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(reel_review.build_body(saved, cfg).count(block), 1)
                self.assertNotIn("رابط الفيديو للمتصفح", "\n".join(saved["render_notes"]))
        return result, json.loads(path.read_text(encoding="utf-8")), cfg, dest, gif, commands

    def test_invalid_mp4_preserves_previous_version(self):
        with tempfile.TemporaryDirectory() as folder:
            result, saved, _, dest, gif, commands = self.render(Path(folder), bad_video=True)
            self.assertEqual(result["render_status"], "failed")
            self.assertEqual(saved["render_status"], "failed")
            self.assertEqual(dest.read_bytes(), b"old mp4")
            self.assertEqual(gif.read_bytes(), b"old gif")
            self.assertFalse(commands)

    def test_gif_replaced_only_after_success(self):
        with tempfile.TemporaryDirectory() as folder:
            result, saved, _, dest, gif, commands = self.render(Path(folder))
            self.assertEqual(result["render_status"], "rendered")
            self.assertEqual(saved["reel_gif"], result["reel_gif"])
            self.assertEqual(dest.read_bytes(), b"new mp4")
            self.assertEqual(gif.read_bytes(), b"new gif")
            self.assertFalse(commands[0].parent.exists())

    def test_gif_failure_or_watchdog_keeps_mp4_ready_without_preview_link(self):
        for error in (RuntimeError("GIF failed"), reel_render.RenderTimeout("gif")):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as folder:
                result, saved, cfg, dest, gif, commands = self.render(Path(folder), gif_error=error)
                self.assertEqual(result["render_status"], "rendered")
                self.assertEqual(saved["render_status"], "rendered")
                self.assertEqual(dest.read_bytes(), b"new mp4")
                self.assertEqual(gif.read_bytes(), b"old gif")
                self.assertFalse(commands[0].parent.exists())
                self.assertNotIn("reel_gif", result)
                self.assertNotIn("reel_gif", saved)
                self.assertNotIn("المعاينة", "\n".join(saved["render_notes"]))
                self.assertNotIn("المعاينة](", reel_review.build_body(saved, cfg))
