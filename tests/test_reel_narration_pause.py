import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src import reel_render
from src.config import load_config


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class NarrationPauseTests(unittest.TestCase):
    def test_existing_tail_is_balanced_to_the_same_target_without_cutting_tones(self):
        cfg = load_config()
        cfg["reel"]["tts"]["sentence_silence"] = 0.35

        def size(path):
            return float(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ]))

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            samples = []
            for i, tail in enumerate((0.20, 0.70)):
                source = folder / f"fixture-{i}.wav"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"sine=frequency=440:duration=0.4,apad=pad_dur={tail}", str(source)], check=True)
                samples.append(source.read_bytes())

            deps = reel_render.Deps(
                run=reel_render._run, probe=size, diacritize=lambda text: (text, None),
                synthesize=lambda *args: {"ok": True, "audio": samples.pop(0)},
                speech_pauses=reel_render._real_speech_pauses,
            )
            deps.voice_session = SimpleNamespace(provider="elevenlabs", multilingual=lambda: False)
            output, parts = reel_render._speech("جملة أولى. جملة ثانية.", "voice", cfg, deps, folder, "sample")
            self.assertEqual(len(parts), 2)
            for index, (_, seconds) in enumerate(parts):
                path = folder / f"sample_{index}.wav"
                measured = reel_render._narration_silence_tail(path, seconds, cfg, deps)
                self.assertAlmostEqual(measured, 0.35, delta=0.025)
                raw = folder / f"sample_{index}_unpadded.wav"
                original = size(raw)
                original_tail = reel_render._narration_silence_tail(raw, original, cfg, deps)
                self.assertAlmostEqual(seconds - measured, original - original_tail, delta=0.012)
            self.assertAlmostEqual(size(output), sum(seconds for _, seconds in parts), delta=0.015)
