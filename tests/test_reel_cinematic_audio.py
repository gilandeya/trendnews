import array
import math
import shutil
import subprocess
import unittest
import wave
from pathlib import Path

from src import reel_cinematic_audio as sound, reel_render as rr
from src.config import load_config


class CinematicAudio(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.cfg["reel"]["render"]["cinematic"] = {"enabled": True}

    def test_guest_handoff_keeps_speech_and_closing_clock(self):
        kinds = ["narration", "panel", "panel", "closing"]
        overlap = 2 * rr.transition_seconds(self.cfg) + 1 / self.cfg.path("reel.render.fps")
        self.assertAlmostEqual(rr._overlap(kinds, self.cfg), overlap)
        start = rr._outro_start(kinds, [5, 12, 13, 11], self.cfg)
        self.assertAlmostEqual(start, 30 - overlap + rr.closing_logo_offset(11, self.cfg))

    def test_logo_follows_measured_join_after_retry(self):
        start = rr._outro_start(["panel", "closing"], [16, 11], self.cfg, [0., 16.04])
        self.assertAlmostEqual(start, 16.04 + rr.closing_logo_offset(11, self.cfg))

    def test_missing_music_preserves_question_and_logo_timing(self):
        short = sound.quiet_closing(self.cfg)
        normal = rr.closing_plan(7, self.cfg, .35)
        plan = rr.closing_plan(7, short, .35)
        self.assertEqual(plan["voice"], normal["voice"])
        self.assertGreaterEqual(plan["logo"], plan["voice"] + 7)
        self.assertLess(plan["total"] - plan["voice"] - 7, 3.5)
        self.assertAlmostEqual(rr.closing_logo_offset(plan["total"], short), plan["logo"])
        self.assertGreater(normal["total"], plan["total"])

    def test_one_cue_per_change(self):
        self.assertEqual(sound.movement_cues([
            (0, "riser"), (1, "enter"), (1.2, "shine"), (4, "exit"), (4.2, "tick"),
            (4.51, "enter"), (4.6, "enter"), (8, "exit"),
        ]), [(1, "enter"), (4.51, "enter"), (8, "exit")])

    def test_story_bookends_and_no_repeated_handoff(self):
        events = [(.2, "enter"), (2, "exit"), (2.35, "enter"), (8.5, "exit")]
        result = sound.story_cues(events, ["hook", "panel", "closing"], 9, self.cfg)
        self.assertEqual(result, [(0., "opening"), (2.35, "enter"), (9, "logo")])
        expression = sound.music_envelope(["hook", "panel", "closing"], [0, 2.35, 6], logo_at=9)
        self.assertIn("t-9.000", expression)
        self.cfg.path("reel.sfx.mix")["enabled"] = False
        self.assertEqual(sound.story_cues(events, ["hook", "closing"], 9, self.cfg), [])
        self.assertIsNone(sound.cue_file("opening", self.cfg))

    def test_local_cues_are_short_quiet_non_ringing_and_mono_safe(self):
        import numpy as np
        for key in ("opening", "enter", "exit", "logo"):
            path = sound.cue_file(key, self.cfg)
            self.assertEqual(sound.cue_file(key, self.cfg), path)
            with wave.open(str(path)) as f:
                seconds = f.getnframes() / f.getframerate()
                self.assertLess(seconds, .75)
                pcm = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, 2) / 32768.
                self.assertLess(np.max(abs(pcm)), .51)
                self.assertLess(np.max(abs(pcm[[0, -1]])), .0001)
                mono = pcm.mean(axis=1)
                self.assertGreater(np.std(mono), .04)
                spectrum = np.abs(np.fft.rfft(mono)) ** 2
                self.assertLess(spectrum[round(seconds * 1500):].sum() / spectrum.sum(), .01)

    def test_speech_edges(self):
        self.assertIn("st=1.992", sound.speech_edges(2, self.cfg))
        self.assertEqual(sound.speech_edges(.02, self.cfg), "")
        self.cfg["reel"]["render"]["cinematic"]["enabled"] = False
        self.assertEqual(sound.speech_edges(2, self.cfg), "")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_music_envelope_and_real_mix(self):
        envelope = sound.music_envelope(["hook", "panel", "closing"], [0, 1.1, 2.3])
        self.assertEqual(sound.music_envelope(["panel"], []), "")
        def render(filters, *extra):
            output = subprocess.check_output([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=330:d=3.5",
                *extra, "-filter_complex", filters, "-map", "[a]", "-f", "f32le",
                "-ar", "48000", "-ac", "1", "-",
            ], timeout=20)
            return array.array("f", output)
        audio = render("[0:a]anull" + envelope + "[a]")
        def rms(seconds):
            i = int(48000 * seconds)
            return math.sqrt(sum(x*x for x in audio[i:i+4800])/4800)
        self.assertAlmostEqual(rms(2)/rms(.5), .50/.90, delta=.02)
        self.assertAlmostEqual(rms(3.2)/rms(.5), .36/.90, delta=.02)
        effects, sfx = rr.sfx_audio([(1, "enter"), (2, "exit")], 3, self.cfg)
        self.assertIn("lowpass=f=900", sfx)
        _, mix = rr._music_mix(self.cfg, Path("music.mp3"), 3.5, envelope=envelope)
        full = render(sfx + ";" + mix.replace("[0:a]", "[sfxmix]", 1),
                      "-f", "lavfi", "-i", "nullsrc=s=16x16:d=3.5",
                      "-f", "lavfi", "-i", "sine=f=220:d=4", *effects)
        self.assertAlmostEqual(len(full)/48000, 3.5, delta=.03)
        self.assertGreater(max(full), .02)
