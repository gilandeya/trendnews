"""Private, request-specific checkpoints for reel source extraction."""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


def _digest(value) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _settings(cfg):
    from .gemini_bites import SCHEMA
    # Bump when conversion rules change independently of the prompt and settings.
    return [1, SCHEMA, cfg.get("editorial_notes"), cfg.path("youtube.meta_topics.qa.gemini"),
            cfg.path("gemini_safety"), cfg.path("youtube.bites")]


def topic_signature(topic, cfg, inputs):
    q = cfg.path("youtube.meta_topics.qa") or {}
    return _digest([topic.get("title"), topic.get("videos"), inputs, _settings(cfg),
                    {k: q.get(k) for k in ("max_videos", "min_channels", "max_extra_videos", "rank_videos",
                                            "context", "answers", "original")}])


def complete(result):
    return (not result.get("error") and result.get("finish") == "STOP" and bool(result.get("bites"))
            and all(r.get("result") in ("ok", "split") for r in result.get("split") or []))


def _read(path, signature, hours, now):
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
        age = (now - datetime.fromisoformat(entry["at"])).total_seconds()
        result = entry["result"]
        if (0 <= age < hours * 3600 and entry["signature"] == signature and complete(result)
                and isinstance(result["bites"], list) and all(isinstance(b, dict) and b.get("bite_id")
                                                             for b in result["bites"])
                and _digest(result) == entry["checksum"]):
            return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def extract(directory: Path, vid, title, meta, cfg, key, post, *, refresh=False):
    from . import gemini_bites
    hours = float(cfg.path("youtube.meta_topics.qa.bites_cache_hours", 0) or 0)
    if hours <= 0:
        return gemini_bites.extract(vid, title, meta, cfg, key, post=post), False
    duration = meta.get("duration_seconds")
    try:
        request = gemini_bites.build_request(vid, title, meta, cfg, duration)
        signature = _digest([vid, title, duration, request, _settings(cfg)])
    except (TypeError, ValueError, KeyError):
        return gemini_bites.extract(vid, title, meta, cfg, key, post=post), False
    # No raw topic titles, credentials or model responses in public state.
    path = directory / "sources" / f"{signature}.json"
    if not refresh:
        cached = _read(path, signature, hours, datetime.now(timezone.utc))
        if cached:
            return cached, True
    result = gemini_bites.extract(vid, title, meta, cfg, key, post=post)
    if complete(result):
        payload = {k: result[k] for k in ("finish", "bites", "rejected", "split") if k in result}
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
                tmp = Path(f.name)
                json.dump({"at": datetime.now(timezone.utc).isoformat(), "signature": signature,
                           "result": payload, "checksum": _digest(payload)}, f, ensure_ascii=False)
            tmp.replace(path)
        except (OSError, TypeError, ValueError) as exc:
            log.warning("Cannot save source checkpoint for %s (%s)", vid, type(exc).__name__)
        finally:
            if tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
    return result, False
