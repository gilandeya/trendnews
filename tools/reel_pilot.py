"""Read-only reel cohort report, blind review sheets, and optional OpenAI calls.

Run from the repository root with python -m tools.reel_pilot --help.
"""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from src import costs, reel_advisory, reel_script
from src.config import load_config


def read_drafts(root, since, until):
    drafts = []
    for path in sorted(root.glob("*/*.json")):
        if since <= path.parent.name <= until:
            draft = json.loads(path.read_text(encoding="utf-8"))
            if draft.get("format") == "reel":
                drafts.append(draft)
    return drafts


def cohort(drafts, cfg):
    stages = {}
    statuses = Counter(str(draft.get("status", "unknown")) for draft in drafts)
    measured_published = 0
    measured = 0
    for draft in drafts:
        parts = costs.draft_stages(draft)
        if parts:
            measured += 1
            measured_published += draft.get("status") == "published"
        for name, part in parts.items():
            stages[name] = costs.merge(stages.get(name), part)
    total = costs.usd(costs.merge(*stages.values()), cfg)
    published = statuses["published"]
    return {
        "statuses": dict(statuses), "drafts_with_costs": measured,
        "published_with_costs": measured_published,
        "render_attempts_recorded": sum(len(d.get("cost_renders") or []) for d in drafts),
        "recorded_stage_usd": {name: round(costs.usd(part, cfg), 5) for name, part in stages.items()},
        "recorded_openai_calls": sum(part.get("openai_calls", 0) for part in stages.values()),
        "recorded_total_usd": round(total, 5),
        "recorded_usd_per_published": round(total / published, 5) if published and measured else None,
    }


def sample(drafts, count):
    dated = sorted(drafts, key=lambda d: d.get("created_at") or "", reverse=True)
    return [draft for status in ("published", "rejected")
            for draft in [d for d in dated if d.get("status") == status and d.get("script")][:count]]


def review_sheet(draft, cfg, alternatives=None, chooser=None):
    script = draft["script"]
    scenes = script.get("scenes") or []
    baseline = []
    elapsed = 0.0
    for index, (scene, seconds) in enumerate(zip(scenes, reel_script.scene_durations(script, cfg)), 1):
        if elapsed >= 20:
            break
        baseline.append({"at": round(elapsed, 1), "text": scene.get("text") or scene.get("quote_arabic"),
                         "scene": index, "url": reel_script.video_link(scene)})
        elapsed += seconds
    variants = [{"scenes": baseline}]
    if alternatives:
        option = alternatives[0]
        variants.append({"scenes": [
            {"at": 0, "text": option["narration"]},
            {"scene": option["scene"], "text": scenes[option["scene"] - 1].get("quote_arabic"), "url": option["url"]},
        ]})
    labels = list(range(len(variants)))
    if chooser is None:
        chooser = random.SystemRandom()
    chooser.shuffle(labels)
    return {
        "draft_id": draft["id"],
        "variants": {chr(65 + label): variants[i] for i, label in enumerate(labels)},
        "score": {"preferred": None, "first_answer_seconds": {}, "edit_minutes": {}, "unsupported_claims": {}},
    }, {chr(65 + label): ("baseline" if i == 0 else "alternative") for i, label in enumerate(labels)}


def storyboard(draft, cfg):
    script = draft["script"]
    rows = []
    elapsed = 0.0
    first_answer = None
    for scene, seconds in zip(script.get("scenes") or [], reel_script.scene_durations(script, cfg)):
        if first_answer is None and scene.get("kind") == "clip" and scene.get("role") != "context":
            first_answer = elapsed
        text = escape(scene.get("text") or scene.get("quote_arabic") or "")
        channel = escape(scene.get("channel_display") or "")
        url = reel_script.video_link(scene)
        link = (f'<a href="{escape(url)}">افتح المصدر عند توقيت المقطع</a>'
                if urlsplit(url).scheme in ("http", "https") else "")
        rows.append(f'<li><time>{elapsed:.0f} ث</time> <b>{channel}</b><p>{text}</p>{link}</li>')
        elapsed += seconds
    title = escape(script.get("title") or draft.get("title") or "")
    estimate = f"المدة المقدّرة {elapsed:.0f} ث"
    if first_answer is not None:
        estimate += f" · أول جواب عند {first_answer:.0f} ث"
    return f"""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
body {{ margin: auto; max-width: 40rem; padding: 1.5rem; background: #111c2e; color: #fcfaf6;
        font: 1rem/1.7 system-ui, sans-serif }}
ol {{ padding-inline-start: 1.5rem }} li {{ padding: .8rem; margin: .6rem 0; background: #21324b }}
p {{ margin: .35rem 0 }} time, a {{ color: #f2cf86 }}
</style><main><h1>{title}</h1><p>{estimate}</p><ol>{"".join(rows)}</ol></main></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drafts", type=Path, default=Path("drafts"))
    parser.add_argument("--since", default="0000")
    parser.add_argument("--until", default="9999")
    parser.add_argument("--config")
    action = parser.add_subparsers(dest="action", required=True)
    action.add_parser("cost")
    pilot = action.add_parser("sample")
    pilot.add_argument("--per-status", type=int, default=3)
    pilot.add_argument("--openai", action="store_true")
    pilot.add_argument("--model")
    pilot.add_argument("--answer-key", type=Path)
    preview = action.add_parser("preview")
    preview.add_argument("draft", type=Path)
    translation = action.add_parser("translation")
    translation.add_argument("draft", type=Path)
    translation.add_argument("scene", type=int)
    translation.add_argument("--model")
    search = action.add_parser("search")
    search.add_argument("query")
    args = parser.parse_args()
    if args.action == "sample" and args.openai and not args.answer_key:
        parser.error("sample --openai requires --answer-key so the reviewer gets a blind sheet")
    cfg = load_config(args.config)
    if args.action == "preview":
        draft = json.loads(args.draft.read_text(encoding="utf-8"))
        print(storyboard(draft, cfg))
        return
    if args.action == "translation":
        draft = json.loads(args.draft.read_text(encoding="utf-8"))
        result = reel_advisory.translation_review(draft, cfg, args.scene, model=args.model)
    elif args.action == "search":
        result = reel_advisory.search_assets(args.query, cfg)
    else:
        drafts = read_drafts(args.drafts, args.since, args.until)
        if args.action == "cost":
            result = cohort(drafts, cfg)
        else:
            result, key = [], {}
            for draft in sample(drafts, args.per_status):
                options = reel_advisory.review(draft, cfg, model=args.model)["openings"] if args.openai else []
                sheet, labels = review_sheet(draft, cfg, options)
                result.append(sheet)
                key[draft["id"]] = labels
            if args.answer_key:
                with args.answer_key.open("x", encoding="utf-8") as output:
                    json.dump(key, output, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
