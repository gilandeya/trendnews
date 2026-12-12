"""Regression coverage for the evidence-first script and continuous answer window."""
import shutil
from array import array
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from src import meta_script, reel_blink, reel_render, reel_script
from src.config import load_config


class EvidenceFirstTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.scenes = [
            {"kind": "title_card", "text": "أين يتجه التصعيد؟"},
            {"kind": "narration", "role": "context", "text": "شهدت المنطقة تصعيدًا."},
            {"kind": "clip", "role": "context", "q": "c0", "point_id": "context", "start": 0, "end": 45},
            {"kind": "narration", "role": "question", "q": 0, "text": "ما خيارات التهدئة؟"},
            {"kind": "clip", "q": 0, "point_id": "first", "start": 5, "end": 22},
            {"kind": "clip", "q": 0, "point_id": "second", "start": 8, "end": 33},
            {"kind": "narration", "role": "question", "q": 1, "text": "ما فرص نجاحها؟"},
            {"kind": "clip", "q": 1, "point_id": "last", "start": 11, "end": 28},
        ]
        self.script = {"version": 2, "scenes": self.scenes}

    def test_moves_whole_group_and_keeps_original_scene_metadata(self):
        revised = reel_script.put_evidence_first(self.script, "تصاعدت التوترات في المنطقة.", [], self.cfg)
        self.assertEqual(revised["scenes"][1]["role"], "opening")
        expected = [self.scenes[i] for i in (0, 3, 4, 5, 1, 2, 6, 7)]
        self.assertEqual(revised["scenes"][:1] + revised["scenes"][2:], expected)
        self.assertEqual(self.script["scenes"][1]["role"], "context")

    def test_falls_back_without_a_short_factual_opening_or_answer(self):
        for opening in (None, "أين يتجه التصعيد؟", "خبر أول. وخبر ثان.", "كلمة " * 13):
            with self.subTest(opening=opening):
                self.assertIs(reel_script.put_evidence_first(self.script, opening, [], self.cfg), self.script)
        missing = {"version": 2, "scenes": self.scenes[:4] + self.scenes[6:]}
        self.assertIs(reel_script.put_evidence_first(missing, "تصاعدت التوترات.", [], self.cfg), missing)

    def test_meta_builder_uses_writer_opening_with_selected_material(self):
        questions = [
            {"text": "ما خيارات التهدئة؟", "bite_ids": ["a", "b"]},
            {"text": "ما فرص نجاحها؟", "bite_ids": ["c"]},
        ]
        ids = {"a": "first", "b": "second", "c": "last", "d": "context"}
        valid = [{"point_id": value} for value in ids.values()]
        frame = {
            "opening": "تصاعدت التوترات في المنطقة.",
            "beats": [{"text": "شهدت المنطقة تصعيدًا.", "clip": 1}],
            "closing_question": "أي المسارات أرجح؟",
        }
        builder = meta_script.make_builder(
            self.scenes[0]["text"], [], {}, questions, {}, ids, [], self.cfg, context_ids=["d"])
        with patch.object(meta_script, "write_frame", return_value=(frame, "")):
            script, reason = builder(valid, "female", {})
        self.assertEqual(reason, "")
        self.assertEqual(script["scenes"][1]["role"], "opening")
        self.assertEqual([s["point_id"] for s in script["scenes"] if s["kind"] == "clip"],
                         ["first", "second", "context", "last"])

    def test_single_question_moves_before_context_with_or_without_context_clip(self):
        ids = {"a": "first", "d": "context"}
        valid = [{"point_id": point_id} for point_id in ids.values()]
        questions = [{"text": "ما خيارات التهدئة؟", "bite_ids": ["a"]}]
        for context_ids in ([], ["d"]):
            with self.subTest(context_ids=context_ids):
                response = {"opening": "ارتفع مستوى التوتر في المنطقة.", "context": ["شهدت المنطقة تصعيدًا."],
                            "closing_question": "أي المسارات أرجح؟"}
                builder = meta_script.make_builder(
                    self.scenes[0]["text"], [], {}, questions, {}, ids, [], self.cfg, context_ids=context_ids)
                with patch.object(meta_script, "write_frame", return_value=(response, "")):
                    script, reason = builder(valid, "female", {})
                self.assertEqual(reason, "")
                self.assertEqual(script["scenes"][1]["role"], "opening")
                self.assertEqual(script["scenes"][3]["point_id"], "first")

    def test_writer_can_keep_essential_context_before_analysis_in_one_call(self):
        questions = [{"text": "ما أثر إغلاق المعبر؟", "bite_ids": ["a"]}]
        for needs_context in (True, False):
            with self.subTest(needs_context=needs_context):
                # An explicit request for context takes precedence even with a stray opening.
                frame = {"context_first": needs_context, "opening": "أُغلق المعبر صباحًا.",
                         "context": ["يمر عبر المعبر معظم غذاء المدينة."],
                         "closing_question": "ما البدائل المتاحة؟"}
                block = SimpleNamespace(type="tool_use", name=meta_script.CONTEXT_TOOL["name"], input=frame)
                builder = meta_script.make_builder(
                    "كيف يصل الغذاء؟", [], {}, questions, {"a": {"text_ar": "تأخرت الشاحنات."}},
                    {"a": "first"}, ["أغلق المعبر صباحًا."], self.cfg)
                info = {}
                with patch.object(meta_script, "_create", return_value=SimpleNamespace(content=[block])) as create:
                    script, reason = builder([{"point_id": "first"}], "female", info)
                create.assert_called_once()
                args = create.call_args.kwargs
                self.assertIn("context_first", args["tools"][0]["input_schema"]["properties"])
                self.assertIn("المصطلح المحوري", args["system"])
                self.assertIn("تأخرت الشاحنات", args["messages"][0]["content"])
                self.assertEqual(reason, "")
                roles = [s.get("role") for s in script["scenes"]]
                self.assertEqual(roles.index("context") < roles.index("question"), needs_context)
                self.assertEqual("opening" in roles, not needs_context)
                self.assertEqual([s["point_id"] for s in script["scenes"] if s["kind"] == "clip"], ["first"])

    def test_caption_sits_inside_speaker_frame(self):
        layout = reel_render.quote_layout(self.cfg, "نص قصير")
        overlay = reel_render.frame_quote_state(self.cfg, layout, 0, 1)
        x, y, w, h = reel_render.panel_layout(1, self.cfg)["frame"]
        left, top, right, bottom = overlay.getbbox()
        self.assertTrue(x <= left < right <= x + w and y <= top < bottom <= y + h)

    def test_speaker_reframing_switches_at_studio_cut(self):
        cfg = self.cfg
        clip = {"file": "source", "seconds": 18, "trim": (3, 21), "crop": {"source": "face"}}
        rows = [{"speaker_visible": "yes", "center_x": x, "center_y": .32, "face_height": h}
                for x, h in [(.49, .36), (.50, .36), (.51, .37), (.72, .15), (.72, .14)]]
        script = {"scenes": [{"speaker_name": "ضيفة"}]}
        reel_render._screen_check(script, {0: clip}, cfg, reel_render.Deps(speaker_shown=lambda *args: rows), [], {})
        content = (0, 0, 1280, 576)
        frame = reel_render.panel_layout(1, cfg)["frame"]
        crop = reel_render.fit_crop(1280, 720, content, *frame[2:], 640, cfg)
        keys = reel_render._screen_camera(clip, 1280, 720, content, crop, [], [9.5], cfg)
        self.assertAlmostEqual(reel_render.camera_x(9.45, keys) + crop["w"]/2, 1280*.49, delta=2)
        self.assertAlmostEqual(reel_render.camera_x(9.51, keys) + crop["w"]/2, 1280*.72, delta=2)
        self.assertEqual(clip["crop"]["shot_zoom"]["zoom"], cfg.path("reel.render.crop.follow.max_shot_zoom"))
        self.assertAlmostEqual(clip["crop"]["screen_anchors"][2][0], 9)
        clip["crop"]["frame_check"] = {"lost": [[9, 18]]}
        with patch.object(reel_render, "_panel_scene_once", return_value=18) as render:
            reel_render._panel_scene([(0, {})], {0: clip}, Path("out.mp4"), cfg, None, None, {}, [])
            render.assert_called_once()
        if shutil.which("ffmpeg"):
            vf = reel_render.follow_crop_expr(crop, keys) + reel_render._shot_filter(clip["crop"], frame, cfg)
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=1280x720:d=0.2",
                            "-vf", vf, "-f", "null", "-"], check=True, capture_output=True)

    def test_incomplete_or_unstable_positions_keep_local_tracking(self):
        crop = {"mode": "full_height", "w": 480, "x": 400}
        for xs in ([.5, None, .5, .5, .5], [.5, .5, .9, .5, .5], [.5, .5, .5, 70, .5]):
            clip = {"crop": {}, "screen_positions": list(enumerate(xs))}
            keys = [(0, 390), (1, 420)]
            self.assertEqual(reel_render._screen_camera(clip, 1280, 720, (0, 0, 1280, 720),
                                                        crop, keys, [], self.cfg), keys)
            self.assertFalse(clip["crop"])

    def test_audio_card_keeps_only_foreign_translation(self):
        with tempfile.TemporaryDirectory() as tmp:
            for lang in ("ar", "en"):
                scene = {"speaker_name": "ضيفة", "quote_arabic": "هذا اختبار", "language": lang}
                clip = {"audio_only": {"source": "card"}, "seconds": 3}
                with patch.object(reel_render, "_apply_chyron"):
                    (static, _), frames = reel_render._clip_layers(
                        0, scene, clip, self.cfg, reel_render.Deps(), Path(tmp), {}, [], cover=False)
                self.assertEqual(bool(frames), lang == "en")
                with Image.open(static) as layer:
                    self.assertIsNone(layer.getbbox())

    def test_blink_masks_source_at_native_coordinates(self):
        source = Image.new("RGB", (200, 300), "red")
        source.paste("green", (0, 80, 200, 120))
        clean = Image.new("RGB", source.size, "black")
        image = reel_blink.frame(0.2, clean, source, source, (20, 10, 180, 190), (0, 200, 200, 245), 4, "gold")
        self.assertEqual(image.getpixel((100, 87)), source.getpixel((100, 87)))
        self.assertEqual(image.getpixel((100, 18)), (0, 0, 0))

    def test_audio_portrait_retains_the_top_and_bottom_of_the_photo(self):
        photo = Image.new("RGB", (500, 1200), "white")
        photo.paste("green", (0, 1000, 500, 1200))
        image = reel_render._contained_audio_portrait(photo, self.cfg)
        _, _, width, height = reel_render.panel_layout(1, self.cfg)["frame"]
        self.assertEqual(image.size, (width, height))
        self.assertEqual(image.getpixel((width // 2, 3)), (255, 255, 255))
        self.assertEqual(image.getpixel((width // 2, height - 3)), (0, 128, 0))

    def test_pacing_warning_skips_context_clips(self):
        revised = reel_script.put_evidence_first(self.script, "تصاعدت التوترات في المنطقة.", [], self.cfg)
        self.assertTrue(any("أول إجابة" in note for note in reel_script.pacing_notes(self.script, self.cfg)))
        self.assertFalse(any("أول إجابة" in note for note in reel_script.pacing_notes(revised, self.cfg)))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class SteadyWindowTests(unittest.TestCase):
    def test_segmented_panel_inserts_blink_between_untouched_audio(self):
        from tests.helpers import continuous_bg_cfg, load_config as test_config

        cfg = continuous_bg_cfg(test_config())
        rcfg = cfg["reel"]["render"]
        rcfg["panel"]["lux"] = load_config().path("reel.render.panel.lux")
        rcfg["panel"]["border"] = load_config().path("reel.render.panel.border")
        rcfg["panel"]["segment_members"] = True
        rcfg["continuous_bg"]["panel_tiles"] = False
        deps = reel_render.Deps(
            download_clip=lambda *args, **kwargs: {},
            faces=lambda file, times: (320, 568, []),
            read_chyron=lambda file, config: None,
            streams=lambda file: {"video", "audio"},
        ).resolved(cfg)
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            bg = work / "background.png"
            Image.new("RGB", (4000, 1920), (10, 20, 30)).save(bg)
            plan = reel_render.pingpong_plan(cfg, 4000, 1920, 2000)
            clips = {}
            members = []
            for i, color, tone in ((0, "red", 440), (1, "lime", 660)):
                source = work / f"{color}.mp4"
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=320x568:r=30:d=3",
                     "-f", "lavfi", "-i", f"sine=f={tone}:d=3", "-c:v", "libx264", "-threads", "2",
                     "-c:a", "aac", "-shortest", str(source)],
                    check=True, capture_output=True,
                )
                clips[i] = {"file": source, "seconds": 3.0, "gate": {"start": 0.15, "end": 2.95}}
                members.append((i, {"kind": "clip", "q": 0, "channel_display": f"قناة {i}",
                                    "quote_arabic": "هذا اختبار للترجمة"}))
            output = work / "panel.mp4"
            blink_seconds = reel_render._panel_blink_frames(cfg) / rcfg["fps"]
            self.assertAlmostEqual(0.46, blink_seconds, delta=0.02)
            self.assertAlmostEqual(6.0 + blink_seconds, reel_render._panel_scene(
                members, clips, output, cfg, deps, work, {}, [], nar_bg=bg, nar_plan=plan, progress=(1, 2)))
            fx, fy, fw, fh = reel_render.panel_layout(1, cfg)["frame"]

            def color_at(seconds):
                return subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(output), "-frames:v", "1",
                     "-vf", f"crop=2:2:{fx + fw // 2}:{fy + fh // 2}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
                )[:3]

            red, green = color_at(2.93), color_at(3.1 + blink_seconds)
            self.assertGreater(red[0], 200)
            self.assertGreater(green[1], 200)
            for duration in reel_render.probe_stream_durations(output):
                self.assertAlmostEqual(duration, 6.0 + blink_seconds, delta=0.12)

            def peak(seconds):
                samples = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(output), "-t", "0.1",
                     "-vn", "-ac", "1", "-f", "s16le", "-"]
                )
                return max(map(abs, array("h", samples)))

            self.assertGreater(peak(2.75), 100)
            self.assertLess(peak(3.18), 10)
            self.assertGreater(peak(3.65), 100)

    def test_geometry_closes_to_line_then_point_and_reverses(self):
        self.assertEqual(reel_blink.geometry(0, 300, 400, 6), (300, 400, 1.0))
        self.assertEqual(reel_blink.geometry(0.5, 300, 400, 6), (6, 6, 0.0))
        width, height, fraction = reel_blink.geometry(0.3, 300, 400, 6)
        self.assertGreater(width, 200)
        self.assertEqual(height, 6)
        self.assertGreater(fraction, 0)
        opposite = reel_blink.geometry(0.7, 300, 400, 6)
        self.assertEqual((width, height), opposite[:2])
        self.assertAlmostEqual(fraction, opposite[2])
