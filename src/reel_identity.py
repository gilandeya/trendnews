"""Keep a source-confirmed speaker separate from the Arabic spelling of their name."""
import json
import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import names_audit

log = logging.getLogger(__name__)


def _original(clip, cfg):
    """Only trust evidence tied to the speaker, never an arbitrary name in a headline."""
    if clip.get("is_host") or clip.get("name_source") not in (cfg.path("reel.identity.accept_name_sources") or []):
        return ""
    name = " ".join((clip.get("speaker_original") or "").split())
    if not (2 <= len(name.split()) <= 8 and len(name) <= 90 and re.search("[A-Za-z]", name)):
        return ""
    if not all(ch.isalpha() or ch in " .-’'·" for ch in name):
        return ""
    return name


def _cache_path(draft, clip):
    from . import meta_qa, reel_checkpoint
    evidence = [clip.get(k) for k in ("point_id", "video_url", "start", "end", "quote_original", "name_source",
                                      "speaker_original", "speaker_text", "speaker_role_hint")]
    digest = reel_checkpoint.digest(evidence)
    return reel_checkpoint.private_file(meta_qa.private_path(draft["meta_topic_id"]), f"speaker-v1-{digest}")


def _save(path, decision):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            json.dump(decision, tmp, ensure_ascii=False)
        Path(tmp.name).replace(path)
    except OSError:
        log.warning("تعذّر حفظ نتيجة تدقيق الاسم محليًا")


def identify(draft, clips, points, cfg, client):
    """Audit only the spelling of a locked original. Unanchored speakers follow the existing path."""
    from . import reel_script
    out = [dict(c) for c in clips]
    ordinary, pending = [], []
    verified = names_audit._usable(names_audit.load_verified()["entries"], cfg)
    records = draft["speaker_identities"] = {}
    for i, c in enumerate(out):
        original = _original(c, cfg)
        if not original or not reel_script._accept_source_name(c, cfg).get("speaker_verified"):
            ordinary.append(i)
            continue
        arabic = c["speaker_name"]
        c["speaker_name_locked"] = original
        record = records[c["point_id"]] = dict(original=original, arabic=arabic, source=c["name_source"],
                                                role=c.get("speaker_role") or "")
        if reel_script.latin_consistent(original, arabic, cfg) is False:
            record["decision"] = "conflict"
            continue
        entry = verified.get(names_audit._fold_latin(original)) or {}
        preferred = names_audit.align_spelling(arabic, entry.get("arabic", ""), cfg)
        if preferred or arabic in names_audit._canonical_names(cfg):
            c["speaker_name"] = preferred or arabic
            record.update(decision="verified", arabic=c["speaker_name"])
            continue
        path = _cache_path(draft, c)
        try:
            prior = json.loads(path.read_text(encoding="utf-8")) if path else None
        except (OSError, ValueError):
            prior = None
        if isinstance(prior, dict) and prior.get("decision") in ("original", "sound") and prior == dict(
                record, decision=prior["decision"]):
            record.update(prior)
        else:
            pending.append((path, record))

    if pending:
        # One batch, no reverse transliteration used as a search key or learned alias.
        pairs = [r for _, r in pending]
        try:
            rows = names_audit._detect([r["original"] for r in pairs],
                                       "\n".join(r["arabic"] for r in pairs), cfg) if names_audit._enabled(cfg) else []
        except Exception:
            log.warning("تعذّر تدقيق التهجئة، ستظهر الأسماء الأصلية الموثقة")
            rows = []
        for path, record in pending:
            matches = [r for r in rows if r.get("arabic") == record["arabic"]]
            sound = (len(matches) == 1 and matches[0].get("verdict") == "sound" and
                     str(matches[0].get("latin") or "").casefold() == record["original"].casefold())
            record["decision"] = "sound" if sound else "original"
            if matches and path:
                _save(path, record)

    for c in out:
        record = records.get(c["point_id"])
        if record and record["decision"] == "original":
            c.update(speaker_original_only=True, speaker_name=record["original"])
    if ordinary:
        other = reel_script.identify_speakers([out[i] for i in ordinary], points, cfg, client)
        for i, c in zip(ordinary, reel_script._audit_speakers(draft, other, points, cfg)):
            out[i] = c
    return out


def restore(draft, cfg):
    """Reapply the saved display choice only when point, proof and locked original still agree."""
    changed = False
    for scene in (draft.get("script") or {}).get("scenes") or []:
        rec = (draft.get("speaker_identities") or {}).get(scene.get("point_id")) or {}
        original = rec.get("original")
        if (not original or not scene.get("speaker_verified") or original != scene.get("speaker_name_locked")
                or original != scene.get("speaker_name_latin") or rec.get("decision") != "original"
                or rec.get("source") not in (cfg.path("reel.identity.accept_name_sources") or [])):
            continue
        if scene.get("speaker_name") != original or not scene.get("speaker_original_only"):
            scene.update(speaker_name=original, speaker_original_only=True)
            changed = True
    return changed


def concerns(draft):
    """Keep genuine identity conflicts and unresolved spoken names blocking."""
    scenes = (draft.get("script") or {}).get("scenes") or []
    spoken = names_audit._fold_ar(" ".join(s.get("text") or "" for s in scenes)).casefold()
    for scene in scenes:
        rec = (draft.get("speaker_identities") or {}).get(scene.get("point_id")) or {}
        if rec.get("decision") == "conflict":
            yield "تعارض اسم الشريط مع اسم المتحدث المستخرج. استبدل المقطع."
        elif rec.get("decision") == "original" and (
                names_audit._fold_ar(rec["arabic"]) in spoken or rec["original"].casefold() in spoken):
            yield "تعريب الاسم غير محسوم في السرد. استخدم صفة المتحدث فقط."


def audit_narration(proxy, sources, draft, script, cfg):
    """Keep locked names out of the generic reverse-transliteration pass."""
    fields = proxy["arabic"]
    protected = {}
    scenes = script.get("scenes") or []
    for i, (pid, rec) in enumerate((draft.get("speaker_identities") or {}).items()):
        name = rec["arabic"]
        marker = f"__speaker_{i}__"
        if not name or any(marker in text for text in fields.values()):
            continue
        role = rec.get("role") or ""
        if (rec["decision"] == "original" and role and len(role.split()) <= 10
                and name not in role and role not in fields["post_body"]
                and len([r for r in draft["speaker_identities"].values() if r["arabic"] == name]) == 1):
            # Only an introduction directly preceding that person's clip.
            for n, scene in enumerate(scenes):
                if (scene.get("point_id") == pid and n and scenes[n - 1].get("kind") == "narration"
                        and scenes[n - 1].get("role") == "context"):
                    fields["post_body"] = re.sub(rf"(?m)^(\[{n}\] .*?)(?<!\w)" + re.escape(name) + r"(?!\w)",
                                                 lambda m: m[1] + role, fields["post_body"])
        protected[marker] = name
        for key, text in fields.items():
            fields[key] = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", marker, text)
    names_audit.run(proxy, sources, cfg)
    for marker, name in protected.items():
        for key, text in fields.items():
            fields[key] = text.replace(marker, name)


def clip_proofs(draft, library, cfg):
    """أدلة هوية من ملف المقاطع الخاص، مستقلة عن وصف الحدث وعن النص المترجم."""
    from . import meta_qa, reel_script

    records = draft.get("speaker_identities") or {}
    if (not records or not draft.get("meta_topic_id") or not draft.get("editorial_date")
            or library.get("topic_id") != draft["meta_topic_id"]
            or library.get("date") != draft["editorial_date"]):
        return {}
    matches = {}
    for bite in library.get("bites") or []:
        vid = bite.get("video_id")
        if not vid or not bite.get("summary_ar"):
            continue
        pid = reel_script.point_key_id(dict(video_id=vid, statement=bite["summary_ar"]))
        if pid in records:
            matches.setdefault(pid, []).append(bite)
    proofs = {}
    ids = [s.get("point_id") for s in draft["script"]["scenes"] if s.get("kind") == "clip"]
    for scene in draft["script"]["scenes"]:
        pid = scene.get("point_id")
        if scene.get("kind") != "clip" or ids.count(pid) != 1 or len(matches.get(pid, [])) != 1:
            continue
        bite = matches[pid][0]
        rec = records[pid]
        source = meta_qa.speaker_proof(bite, cfg)
        original = _original(bite, cfg)
        display = original if rec.get("decision") == "original" else rec.get("arabic")
        if (not source or not original or rec.get("decision") not in ("sound", "verified", "original")
                or not (source == bite.get("speaker_proof") == rec.get("source"))
                or not scene.get("speaker_verified") or not display or display != scene.get("speaker_name")
                or not (original == rec.get("original") == scene.get("speaker_name_locked") == scene.get("speaker_name_latin"))
                or not (bite.get("speaker_role") == rec.get("role") == scene.get("speaker_role"))
                or not bite.get("audited") or not bite.get("heard") or (bite.get("audio") or {}).get("status") != "ok"
                or not bite.get("channel") or bite["channel"] != scene.get("channel_original")
                or not bite.get("text_original") or bite["text_original"] != scene.get("quote_original")
                or scene.get("video_url") != f"https://www.youtube.com/watch?v={bite['video_id']}"):
            continue
        try:
            if (not 0 <= float(bite["start"]) < float(bite["end"])
                    or reel_script.clip_window(bite, cfg) != (scene["start"], scene["end"])):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        proofs[pid] = dict(source=source, original=original, display=display, role=rec.get("role"),
                           video_id=bite["video_id"], start=bite["start"], end=bite["end"],
                           channel=bite.get("channel"), point_id=pid)
    return proofs
