"""Exercise production guardrails with local fixtures only."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import reel_audio_cache, reel_director, reel_pronunciation, reel_quality
from src import reel_render as rr
from src.config import load_config


class Decisions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config()

    def test_same_guest_in_stable_pane_only(self):
        row = dict(speaker_visible="split", pane_left=.5, pane_right=1, center_x=.73)
        for change, count in [({}, 1), ({"center_x": .14}, 0), ({"pane_left": .37}, 0),
                              ({"speaker_visible": "unsure"}, 0), ({"pane_right": None}, 0)]:
            frames = [row, {**row, **change}, dict(speaker_visible="no")]
            with patch.object(rr, "_scene_cuts", return_value=[4]):
                shots = rr._speaker_shots({"file": "x", "seconds": 6}, [1, 3, 5], frames, self.cfg)
            self.assertEqual(len(shots), count)
            if count:
                self.assertEqual(shots, [(0, 4, .73, .5, 1)])

    def test_only_missing_shot_is_recovered(self):
        shots = [(0, 4, .75, .5, 1), (4, 8, .5)]
        clip = dict(speaker_shots=shots, split_screen=True, crop={}, seconds=8)
        faces = [[]] * 8 + [[(50, 40, 60, 100)]] * 8
        deps = rr.Deps(frame_faces=lambda *args: faces)
        observed = []
        members = [(0, {})]

        def panel(members, clips, out, *args, **kwargs):
            observed.append(list(clip["speaker_shots"]))
            rr._check_frame_faces(out, [(0, 0, 8)], (0, 0, 300, 300), members, clips, self.cfg, deps, [])
            out.write_text(str(len(observed)))
            return 8

        with tempfile.TemporaryDirectory() as folder, patch.object(rr, "_panel_scene_once", side_effect=panel):
            out = Path(folder) / "panel.mp4"
            rr._panel_scene(members, {0: clip}, out, self.cfg, deps, out.parent, {}, [])
            self.assertEqual(out.read_text(), "2")
        self.assertEqual(observed, [shots, shots[1:]])

    def test_phonetics_and_pauses(self):
        for before, after in [("كيف اجتمع", "كَيْفَجْتَمَع"), ("كلُّ النَّاس", "كُلُّنَّاس"),
                              ("كيف أعلن", "كيف أعلن"), ("كيف، اجتمع", "كيف، اجتمع")]:
            self.assertEqual(reel_pronunciation.connected_speech(before), after)
        self.assertNotIn("aselect", reel_pronunciation.pause_filter([(.2, .5)], 1, .35))

    def test_sentence_recovery_and_cache(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, TRENDNEWS_REEL_AUDIO_CACHE=folder):
            calls = []
            def generate():
                calls.append(1)
                return {"ok": True, "audio": str(len(calls)).encode()}
            def say(line, voice):
                return reel_audio_cache.synthesize("test", line, generate)
            deps = rr.Deps(run=lambda cmd: None, probe=lambda p: 1,
                           speech_pauses=lambda *args: [(0., 1.)] if len(calls) == 1 else [],
                           diacritize=lambda s: (s, None), synthesize=say)
            deps.voice_session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: False)
            rr._speech("سؤال.", "v", self.cfg, deps, Path(folder), "speech")
            self.assertEqual(len(calls), 2)
            self.assertFalse(reel_audio_cache.refresh_sentence.get())
            self.assertEqual(next(Path(folder).glob("?" * 64 + ".mp3")).read_bytes(), b"2")
            deps.speech_pauses = lambda *args: [(0., 1.)]
            with self.assertRaises(reel_quality.ReelQualityError):
                rr._speech("جملة.", "v", self.cfg, deps, Path(folder), "silent")
            self.assertEqual(len(calls), 4)

    def test_quote_fits_panel(self):
        line = "ما الذي يحدث الآن في مجلس النواب الأمريكي وهل هناك فرصة لتجاوز الخلاف"
        layout = rr.quote_layout(self.cfg, line)
        self.assertEqual([w for row in layout for w in row["words"]], line.split())
        x, y, w, h = rr.panel_layout(1, self.cfg)["frame"]
        for i, row in enumerate(layout):
            l, top, r, bottom = rr.frame_quote_state(self.cfg, layout, i, len(row["words"])).getbbox()
            self.assertTrue(x <= l < r <= x+w and y <= top < bottom <= y+h)

    def test_bridge_retries_without_rendering_speakers_again(self):
        cfg = load_config()
        cfg.path("reel.render.cinematic")["enabled"] = False  # legacy silent bridge
        members = [(0, {}), (1, {})]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            deps = rr.Deps(run=lambda cmd: None)
            for permanent in (False, True):
                attempts = []

                def bridge(prev, current, seconds, path, *args):
                    attempts.append(path)
                    if len(attempts) == 1 or permanent:
                        raise RuntimeError("encoder failure")
                    path.write_bytes(b"ok")

                with patch.object(rr, "_panel_scene_once", return_value=3) as build, \
                        patch.object(rr, "_panel_blink", side_effect=bridge):
                    args = (members, {}, work/"scene.mp4", cfg, deps, work, {}, [], None, {}, 0, None)
                    if permanent:
                        with self.assertRaises(reel_quality.ReelQualityError):
                            rr._panel_segments(*args)
                    else:
                        self.assertGreater(rr._panel_segments(*args), 6)
                    self.assertEqual(build.call_count, 2)
                    self.assertEqual(len(attempts), 2)

    def test_duration_is_bounded(self):
        self.assertEqual(reel_quality.delivery_speed(90, 90, 30), 1)
        self.assertAlmostEqual(93.5 / reel_quality.delivery_speed(93.5, 90, 30), 89.9)
        with self.assertRaises(reel_quality.ReelQualityError):
            reel_quality.delivery_speed(96, 90, 30)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class Media(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def fixture(self, video="testsrc2", audio="sine", seconds=3):
        file = self.work / "input.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", video+"=s=320x180:r=30",
                        "-f", "lavfi", "-i", audio, "-t", str(seconds), "-c:v", "libx264", "-c:a", "aac", str(file)], check=True)
        return file

    def test_paced_delivery(self):
        src, dest = self.fixture(seconds=6), self.work / "final.mp4"
        deps = rr.Deps(run=rr._run, probe=rr.probe_duration)
        self.assertGreater(reel_quality.speech_level(src, 30), -40)
        for music in [None, src.name]:
            with patch.object(rr, "pick_music", return_value=music), patch.object(rr, "MUSIC_DIR", self.work):
                rr._final_pass(src, dest, ["panel"], [6], self.cfg, deps, self.work, {}, speed=1.04, bed_lufs=-32)
            info = reel_quality.inspect_mp4(dest, 30)
            for stream in info["streams"]:
                self.assertAlmostEqual(float(stream["duration"]), 6/1.04, delta=.08)

    def test_black_and_silent_streams(self):
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "سوداء"):
            reel_quality.inspect_mp4(self.fixture(video="color"), 30)
        silent = self.fixture(audio="anullsrc")
        self.assertLessEqual(reel_quality.speech_level(silent, 30), -69)
        info = reel_quality.inspect_mp4(silent, 30)
        with self.assertRaisesRegex(reel_quality.ReelQualityError, "صمت"):
            reel_quality.validate_mp4(info, expect_audio=True, expected=3, tolerance=.1, error_short="short")

    def test_split_and_motion_filters(self):
        src = self.fixture()
        filters = [rr._mixed_screen_filter(120, 160, [(0, 1, .75, .5, 1), (1, 2, .4)], self.cfg)]
        filters.extend(reel_director.portrait_filter(320, 180, 30, 3, card) for card in [True, False])
        for vf in filters:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", vf,
                            "-frames:v", "90", "-f", "null", "-"], check=True, timeout=20)

    def test_internal_pause_keeps_both_tones(self):
        wav = self.work / "spoken.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "sine=d=0.5,apad=pad_dur=1[a];sine=f=800:d=0.5[b];[a][b]concat=n=2:v=0:a=1",
                        "-af", reel_pronunciation.pause_filter([(.5, 1.5)], 2, .35), str(wav)], check=True)
        self.assertAlmostEqual(rr.probe_duration(wav), 1.70, delta=.05)
        self.assertEqual(len(rr._real_speech_pauses(wav, self.cfg)), 2)

    def test_bound_phrase_shortens_the_gap_not_the_comma(self):
        def measure(text, name):
            wav = self.work / name
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=d=0.5,apad=pad_dur=0.4[a];sine=f=800:d=1[b];[a][b]concat=n=2:v=0:a=1",
                            "-af", reel_pronunciation.pause_filter([(.5, .9)], 1.9, .35, sentence=text),
                            str(wav)], check=True)
            return rr.probe_duration(wav), rr._real_speech_pauses(wav, self.cfg)
        duration, gaps = measure("لَكِنْ بَعْدَ اعْتِقَالِ عَنَاصِرَ.", "linked.wav")
        self.assertAlmostEqual(duration, 1.5 + .04 + .35, delta=.01)
        self.assertAlmostEqual(gaps[-1][0], 1.54, delta=.01)
        self.assertAlmostEqual(measure("قال الضيف، ثم تابع.", "comma.wav")[0], 2.25, delta=.05)
