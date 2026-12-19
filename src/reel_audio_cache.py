"""Reuse sentence audio on runners configured with a persistent private directory."""
from __future__ import annotations

from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


# A silent sentence must not replay the same cached bytes on its one recovery attempt.
refresh_sentence = ContextVar("refresh_sentence", default=False)


def synthesize(provider, request, generate):
    directory = os.environ.get("TRENDNEWS_REEL_AUDIO_CACHE")
    if directory is None and os.environ.get("TRENDNEWS_REELS_DIR"):
        # جذر خاص صريح في عامل التركيب. لا تستخدم state/reels العام افتراضيًا.
        directory = Path(os.environ["TRENDNEWS_REELS_DIR"]) / "_sentence_audio"
    if not directory:
        return generate()
    identity = json.dumps([provider, request], sort_keys=True, ensure_ascii=False).encode()
    path = Path(directory) / (hashlib.sha256(identity).hexdigest() + ".mp3")
    try:
        audio = None if refresh_sentence.get() else path.read_bytes()
        if audio:
            return {"ok": True, "audio": audio, "cached": True}
    except OSError:
        pass
    result = generate()
    if not result.get("ok") or not result.get("audio"):
        return result
    temp = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(result["audio"])
        temp.replace(path)
    except OSError:
        pass
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
    return result
