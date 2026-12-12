import base64
import os
import tempfile
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from src import reel_render, reel_review
from src.config import load_config
from src.reel_preview import handler_for, watch_url


class ReelPreviewTests(unittest.TestCase):
    key = "reels/2026-12-12/2c4f21c4e557.mp4"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        file = root / self.key
        file.parent.mkdir(parents=True)
        file.write_bytes(b"abcdef")
        outside = root.parent / (root.name + "-outside.mp4")
        outside.write_bytes(b"private")
        self.addCleanup(outside.unlink)
        (file.parent / "aaaaaaaaaaaa.mp4").symlink_to(outside)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(root, "review", "fixture-password"))
        self.port = server.server_port
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def fetch(self, target, *, auth=True, method="GET", **headers):
        if auth:
            token = base64.b64encode(b"review:fixture-password").decode("ascii")
            headers["Authorization"] = "Basic " + token
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, target, headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_auth_is_required_for_every_endpoint(self):
        for endpoint in ("watch", "video", "download"):
            code, headers, body = self.fetch(f"/{endpoint}/{self.key}", auth=False, Range="bytes=0-1")
            self.assertEqual((code, body), (401, b""))
            self.assertIn("WWW-Authenticate", headers)

    def test_watch_and_download(self):
        code, headers, body = self.fetch(f"/watch/{self.key}")
        self.assertEqual(code, 200)
        self.assertIn(b"playsinline", body)
        self.assertIn(f"/video/{self.key}".encode(), body)
        self.assertIn(f"/download/{self.key}".encode(), body)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        code, headers, body = self.fetch(f"/download/{self.key}")
        self.assertEqual((code, body), (200, b"abcdef"))
        self.assertTrue(headers["Content-Disposition"].startswith("attachment"))

    def test_safari_range_seek_and_head(self):
        target = f"/video/{self.key}"
        for request, expected_range, expected_body in (
            ("bytes=0-1", "bytes 0-1/6", b"ab"),
            ("bytes=3-", "bytes 3-5/6", b"def"),
            ("bytes=-2", "bytes 4-5/6", b"ef"),
        ):
            code, headers, body = self.fetch(target, Range=request)
            self.assertEqual((code, body), (206, expected_body))
            self.assertEqual(headers["Content-Range"], expected_range)
            self.assertEqual(headers["Content-Type"], "video/mp4")
        code, headers, body = self.fetch(target, Range="bytes=6-")
        self.assertEqual((code, body), (416, b""))
        self.assertEqual(headers["Content-Range"], "bytes */6")
        code, headers, body = self.fetch(target, method="HEAD")
        self.assertEqual((code, headers["Content-Length"], body), (200, "6", b""))
        self.assertEqual(headers["Accept-Ranges"], "bytes")

    def test_only_reel_files_within_the_archive_are_served(self):
        for target in ("/video/reels/%2e%2e/config.yaml", "/video/reels/2026-12-12/aaaaaaaaaaaa.mp4"):
            self.assertEqual(self.fetch(target)[0], 404)

    def test_links_require_https_service_and_archive_key(self):
        for base in ("", "http://preview.example.org", "https://user:pass@preview.example.org", "https://[bad"):
            with patch.dict(os.environ, {"TRENDNEWS_REEL_PREVIEW_URL": base}):
                self.assertIsNone(watch_url(self.key))
        with patch.dict(os.environ, {"TRENDNEWS_REEL_PREVIEW_URL": "https://preview.example.org/"}):
            self.assertEqual(watch_url(self.key), f"https://preview.example.org/watch/{self.key}")
            self.assertIsNone(watch_url("reels/../private.mp4"))

    def test_review_and_render_comment_keep_archive_fallback(self):
        cfg = load_config()
        draft = {"id": "2c4f21c4e557", "reel_file": self.key, "duration_seconds": 30,
                 "render_status": "rendered", "script": {"title": "عنوان تجريبي"}}
        with patch.dict(os.environ, {"TRENDNEWS_REEL_PREVIEW_URL": "https://preview.example.org"}):
            mobile = f"https://preview.example.org/watch/{self.key}"
            self.assertIn(f"```text\n{mobile}\n```", reel_review.build_body(draft, cfg))
            for text in (reel_review.build_body(draft, cfg), reel_render._comment_text(cfg, draft, draft, [])):
                self.assertIn(mobile, text)
                self.assertIn("github.com/gilandeya/trendnews-data/blob/main/" + self.key, text)
        with patch.dict(os.environ, {"TRENDNEWS_REEL_PREVIEW_URL": ""}):
            self.assertNotIn("شاهد الفيديو على الهاتف", reel_review.build_body(draft, cfg))
