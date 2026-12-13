import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import bite_audio, meta_qa, meta_verify, reel_clips, speaker_map
from src.config import load_config


class AudioRecoveryTests(unittest.TestCase):
    def simulate(self, primary, fallback="ok", budget=480, after=105, independent=False):
        cfg = load_config()
        cfg.path("youtube.meta_topics.qa.verify").update(budget_seconds=budget, audio_retry_after=after)
        now = [0]
        events = []
        bites = [dict(video_id="vid", start=t, end=t + 6) for t in (1276, 1287)]

        class Job:
            def __init__(self, vid, ranges, out, mode=primary):
                self.ranges, self.mode, self.dead = ranges, mode, False

            def done(self):
                return self.dead or self.mode in ("fail", "ok") or (self.mode == "slow" and now[0] >= 120)

            def progress(self):
                return now[0] * 100 if self.mode == "slow" else 0

            def sections(self):
                if self.mode != "flushed" and (self.dead or self.mode == "fail" or not self.done()):
                    return []
                return [(a, b, Path("clip")) for a, b in self.ranges]

            def retry_audio(self):
                events.append(("retry", now[0]))
                return Job("vid", self.ranges, None, fallback)

            def kill(self):
                self.dead = True
                events.append(("kill", now[0]))

            def bytes(self):
                return 0

            def error(self):
                return "ffmpeg" if self.mode == "fail" else ""

        def sleep(sec):
            now[0] += sec

        deps = bite_audio.Deps(selfcheck=lambda cfg: (True, ""))
        with patch.object(meta_verify, "check_bite", return_value={"status": "no_match"}) as check:
            stats = meta_verify.verify(bites, cfg, deps, launch=Job, clock=lambda: now[0], sleep=sleep,
                                       independent=independent)
        self.assertIn("unit_log", stats, stats)
        return stats, events, check.call_count, bites

    def test_stalled_clip_replaced_once_for_both_quotes(self):
        stats, events, calls, bites = self.simulate("stall")
        self.assertEqual(events, [("kill", 105), ("retry", 105)])
        self.assertTrue(stats["unit_log"][0]["audio_fallback"])
        self.assertEqual((calls, stats["no_match"]), (2, 2))
        self.assertFalse(any(b.get("heard") for b in bites))

    def test_finished_section_before_child_exit_is_not_a_timeout(self):
        stats, events, calls, _ = self.simulate("fail", "flushed")
        self.assertEqual((calls, stats["cut_off"]), (2, 0))
        self.assertNotIn("deadline", stats["unit_log"][0])

    def test_failures_never_count_as_mismatch(self):
        stats, events, calls, bites = self.simulate("fail", "fail")
        self.assertEqual(events, [("retry", 0)])
        self.assertEqual((calls, stats["failed"], stats["no_match"]), (0, 2, 0))
        report = meta_qa._retry_report(bites, ["vid"], stats)
        note = meta_qa._retry_note(report, [{"video_id": "vid", "channel": "CCTV"}])
        self.assertIn("CCTV", note)
        self.assertIn("تعذّر تنزيل", note)
        self.assertNotIn("ffmpeg", str(report) + note)

    def test_no_repeat_for_progress_or_disabled_retry(self):
        for mode, after in (("slow", 105), ("ok", 105), ("fail", 0)):
            stats, events, calls, _ = self.simulate(mode, after=after)
            self.assertEqual((events, calls), ([], 0 if mode == "fail" else 2))

    def test_audio_uses_remaining_budget(self):
        stats, events, calls, _ = self.simulate("stall", "stall", budget=110)
        self.assertEqual([e for e, _ in events], ["kill", "retry", "kill"])
        self.assertEqual((calls, stats["left"], stats["cut_off"]), (0, 2, 1))
        self.assertIn("مهلة", stats["skipped"])
        self.assertLessEqual(stats["seconds"], 111)

    def test_audio_child_never_falls_back_to_video(self):
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(bite_audio, "_real_download", side_effect=RuntimeError("failed")) as audio,
              patch.object(reel_clips, "download_clip") as clip):
            meta_verify.main(["--fetch=vid", "--out", folder, "--ranges", "[[5, 12]]",
                              "--result", str(Path(folder) / "result.json"), "--audio-only"])
            self.assertEqual(audio.call_args.args[-1], [(5, 12)])
            clip.assert_not_called()

    def test_empty_and_partial_clips_are_not_sections(self):
        with (tempfile.TemporaryDirectory() as folder, patch.object(speaker_map, "proxy_url"),
              patch.object(reel_clips, "download_clip", return_value={})):
            Path(folder, "vsec_vid_1.mp4").touch()
            Path(folder, "vsec_vid_1.mp4.part").write_bytes(b"x")
            with self.assertRaises(RuntimeError):
                meta_verify.download_sections("vid", Path(folder), [(1, 5)], load_config())

    def test_recheck_reports_timeout_and_duplicate_separately(self):
        stats, _, _, bites = self.simulate("stall", "stall", budget=110, independent=True)
        report = meta_qa._retry_report(bites, ["vid", "other"], stats, ["other"])
        self.assertEqual(report["sources"], {"vid": {"timeout": 2}, "other": {"repeated": 1}})
        note = meta_qa._retry_note(report, [])
        self.assertIn("انتهت المهلة", note)
        self.assertIn("المتحدث موجود", note)

    def test_overlapping_margins_do_not_lose_both_answers(self):
        cfg = load_config()
        ranges_seen = []

        def download(vid, out, ranges):
            ranges_seen.extend(ranges)
            return [(a, z, out / "sample") for a, z in ranges if a == 1305]

        deps = bite_audio.Deps(download_sections=download, selfcheck=lambda cfg: (True, ""))
        for independent in (True, False):
            ranges_seen.clear()
            bites = [dict(video_id="vid", start=a, end=z) for a, z in ((1276, 1305), (1325, 1358))]
            with patch.object(meta_verify, "check_bite", return_value={"status": "ok", "t0": 1325, "t1": 1358}):
                stats = meta_verify.verify(bites, cfg, deps, independent=independent)
            if independent:
                self.assertEqual(ranges_seen, [(1256, 1325), (1305, 1378)])
                self.assertEqual((stats["ok"], stats["failed"]), (1, 1))
                self.assertTrue(bites[1]["heard"])
            else:
                self.assertEqual(ranges_seen, [(1256, 1378)])
