"""Authenticated mobile playback for a private reel archive."""
from __future__ import annotations

import argparse
import base64
import hmac
import os
import re
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

MEDIA = re.compile(r"reels/\d{4}-\d{2}-\d{2}/[a-f0-9]{12}\.mp4", re.ASCII)
BYTE_RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})", re.ASCII)


def watch_url(path: str) -> str | None:
    base = os.environ.get("TRENDNEWS_REEL_PREVIEW_URL", "").strip().rstrip("/")
    try:
        parts = urlsplit(base)
    except ValueError:
        return None
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.path or parts.query or parts.fragment or not MEDIA.fullmatch(path)):
        return None
    return f"{base}/watch/{path}"


def browser_link(path: str, cfg) -> str:
    """Keep the URL selectable on phones that route GitHub links back to the app."""
    if not path:
        return ""
    url = watch_url(path) or cfg.path("reel.render.data_link_base") + path
    return ("📋 **رابط الفيديو للمتصفح** — انسخه والصقه في شريط العنوان في Safari أو Chrome.\n\n"
            f"```text\n{url}\n```")


def byte_bounds(header: str | None, size: int) -> tuple[int, int] | None:
    """Return the inclusive byte range. None means send the full response."""
    if not header:
        return None
    # Unsupported units and multipart ranges can be served as a full response.
    if not header.startswith("bytes=") or "," in header:
        return None
    match = BYTE_RANGE.fullmatch(header)
    if not match or not any(match.groups()) or not size:
        raise ValueError("invalid range")
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(size - int(last), 0), size - 1
    if start > end:
        raise ValueError("unsatisfiable range")
    return start, end


def handler_for(root: Path, username: str, password: str):
    root = root.resolve()
    credential = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, *, mime=None, length=0, headers=()):
            self.send_response(status)
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            if mime:
                self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(length))
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()

        def do_HEAD(self):
            self.serve(send_body=False)

        def do_GET(self):
            self.serve(send_body=True)

        def serve(self, *, send_body):
            auth = (self.headers.get("Authorization") or "").encode("utf-8")
            if not hmac.compare_digest(auth, credential.encode("ascii")):
                self.reply(401, headers=(("WWW-Authenticate", 'Basic realm="Trendnews reels"'),))
                return
            route, _, key = self.path.partition("?")[0].lstrip("/").partition("/")
            if route not in {"watch", "video", "download"} or not MEDIA.fullmatch(key):
                self.reply(404)
                return
            file = (root / key).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                self.reply(404)
                return
            if route == "watch":
                page = watch_page(f"/video/{key}", f"/download/{key}")
                self.reply(200, mime="text/html; charset=utf-8", length=len(page))
                if send_body:
                    self.wfile.write(page)
                return
            try:
                stream = file.open("rb")
            except OSError:
                self.reply(404)
                return
            with stream:
                size = os.fstat(stream.fileno()).st_size
                headers = [("Accept-Ranges", "bytes")]
                disposition = "attachment" if route == "download" else "inline"
                headers.append(("Content-Disposition", f'{disposition}; filename="{file.name}"'))
                try:
                    bounds = byte_bounds(self.headers.get("Range"), size)
                except ValueError:
                    self.reply(416, headers=[*headers, ("Content-Range", f"bytes */{size}")])
                    return
                start, end = bounds if bounds is not None else (0, size - 1)
                if bounds is not None:
                    headers.append(("Content-Range", f"bytes {start}-{end}/{size}"))
                remaining = end - start + 1
                self.reply(206 if bounds is not None else 200, mime="video/mp4", length=remaining, headers=headers)
                if send_body:
                    stream.seek(start)
                    while remaining and (chunk := stream.read(min(remaining, 128 * 1024))):
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            return
                        remaining -= len(chunk)

    return Handler


def watch_page(video: str, download: str) -> bytes:
    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>مشاهدة الريل</title>
<style>
body {{ margin: 0; padding: 1.25rem; background: #121a29; color: #f6f7fb; font: 1rem system-ui }}
main {{ max-width: 34rem; margin: auto }} h1 {{ font-size: 1.4rem }}
video {{ display: block; margin: 0 auto 1rem; width: 100%; max-height: 70vh; background: #000 }}
a {{ display: inline-block; color: #121a29; background: #f1cb78; border-radius: .5rem; padding: .8rem 1rem }}
</style>
<main>
<h1>مشاهدة الريل</h1>
<video controls playsinline preload="metadata" src="{escape(video, quote=True)}"></video>
<a href="{escape(download, quote=True)}">تنزيل MP4</a>
</main>
</html>""".encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="Private archive checkout containing reels/")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    username = os.environ.get("TRENDNEWS_REEL_PREVIEW_USER", "")
    password = os.environ.get("TRENDNEWS_REEL_PREVIEW_PASSWORD", "")
    if not username or ":" in username or len(password) < 24 or not (args.archive / "reels").is_dir():
        parser.error("Provide a private archive checkout, preview user, and preview password (at least 24 characters).")
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(args.archive, username, password)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
