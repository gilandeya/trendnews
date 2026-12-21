"""حفظ تكاليف ومحاولات الكتابة في مستودع المقاطع الخاص فقط."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import costs, reel_discovery
from .config import ROOT

# يتغير عند تعديل قواعد القرار، لا عند كل إيداع بيانات في المستودع.
POLICY = 12


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def material_key(topic, day, priv):
    videos = {b["video_id"] for b in [*topic.get("videos", []), *priv["bites"]] if b.get("video_id")}
    library = reel_discovery._library(day) if videos else {}
    if library and topic.get("auto_editorial"):
        from . import reel_event
        terms = reel_discovery._terms(topic["title"])
        videos.update(r["video_id"] for r in reel_event.supplements(library, terms, videos, day))
    evidence = {v: [library[v].get(k) for k in ("published", "title", "description", "channel", "live")]
                for v in videos if v in library}
    qa = topic.get("qa") or {}
    return digest([day, topic["id"], topic["title"], topic.get("editorial_note"), qa.get("excluded"),
                   qa.get("video_scores"), priv, evidence])


def fingerprint(material, cfg, *, policy=None):
    return digest([POLICY if policy is None else policy, 'story-arc-v2', material, cfg.path("reel.script"), cfg.path("reel.identity"),
                   cfg.path("youtube.meta_topics.script"), cfg.path("editor.path_overrides.reel")])


def private_file(source, did):
    if not isinstance(source, Path):
        return None
    path = (source.resolve().parent / "checkpoints" / f"{did}.json").resolve()
    if path.is_relative_to(ROOT) and not path.is_relative_to(ROOT / "youtube-data"):
        return None  # لا يُكتب شيء في state العام حتى في التشغيل المحلي.
    return path


class Journal:
    def __init__(self, path, material, key):
        self.path = path
        self.data = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        self.material, self.key = material, key

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as f:
            json.dump(self.data, f, ensure_ascii=False)
        Path(f.name).replace(self.path)

    def record(self, draft, result, expense):
        self.data.setdefault("attempts", []).append(dict(
            key=self.key, status=result["status"], cost=expense,
            rejected_script=draft.get("script") if result["status"] == "blocked" else None,
            findings=draft.get("decision_findings", []), reason=result.get("reason", "")))
        self.data.pop("stopped", None)
        self.data.update(key=self.key, material=self.material, draft=draft, result=result)
        self.save()

    def total(self, prior):
        return costs.merge(prior, *(a["cost"] for a in self.data.get("attempts", [])))

    def resume_timing(self, cfg, client):
        """لا تعاد الكتابة إذا كان سبب التوقف الوحيد توقيتًا اجتاز القواعد الجديدة."""
        from . import reel_decision, reel_script
        draft = self.data.get("draft") or {}
        blockers = {f["code"] for f in draft.get("decision_findings", []) if f["severity"] == "block"}
        if (self.data.get("material") != self.material or draft.get("script_status") != "blocked"
                or not blockers or not blockers <= {"first_source", "first_answer", "duration"}):
            return None
        from copy import deepcopy
        draft = deepcopy(draft)
        reel_decision.repair_lead(draft, cfg)
        if reel_decision.problems(draft, cfg, final=True):
            return None
        from . import reel_revision
        if reel_revision.flags(draft):
            return None
        draft.update(decision_pass=2, script_status="ready")
        draft.pop("decision_problems", None)
        draft["cost_script_previous"] = costs.merge(draft.get("cost_script_previous"), draft.pop("cost_script", None))
        with costs.stage(draft, "cost_script"):
            result = reel_script.finish_review(draft, cfg, client)
        self.record(draft, result, draft.get("cost_script", {}))
        return draft
