"""قرارات المراجعة الموحّدة قبل توليد الرسم والصوت. لا قصّ للإجابات."""
from . import editor, reel_council, reel_event, reel_script, reel_window


def problems(draft, cfg, *, final=False):
    script = draft["script"]
    issues = editor.blocking_reasons(draft, cfg, 0) + reel_council.story_problems(script)
    hook = reel_council.hook_review(script)
    if hook.startswith("⚠"):
        issues.append(hook)
    for issue in (reel_window.draft_error(draft), reel_event.context_warning(draft)):
        if issue:
            issues.append(issue)
    if not draft.get("event_review"):
        issues.append("غاب فحص أدلة الحدث.")
    if not draft.get("editor_review") or draft["editor_review"].get("error"):
        issues.append("تعذّرت مراجعة المحرر.")
    pace = cfg.path("reel.script.pacing") or {}
    if pace.get("enabled"):
        # أول مرور يستهدف الإيقاع المفضل، والثاني يسمح بهامش للفهم.
        elapsed = 0.0
        source = False
        for scene, seconds in zip(script["scenes"], reel_script.scene_durations(script, cfg)):
            if scene.get("kind") == "clip":
                if not source and not final and elapsed > float(pace.get("first_source_seconds", 8)):
                    issues.append(f"اختصر التمهيد، أول مصدر عند {elapsed:.1f} ث.")
                source = True
                if scene.get("role") != "context":
                    limit = float(pace.get("latest_answer_seconds", 20) if final else pace.get("first_answer_seconds", 15))
                    if elapsed > limit:
                        issues.append(f"تأخرت أول إجابة إلى {elapsed:.1f} ث، الحد {limit:g} ث.")
                    break
            elapsed += seconds
        total = reel_script.estimate_seconds(script, cfg)
        limit = float(pace.get("max_total_seconds", 90) if final else pace.get("target_seconds", 85))
        if total > limit:
            issues.append(f"اختصر السرد، المدة {total:.1f} ث، الحد {limit:g} ث.")
    return list(dict.fromkeys(issues))


def retry_material(priv, draft):
    """استبعد الأسماء غير المحسومة قبل إعادة الاختيار من المكتبة نفسها."""
    unresolved = set((draft.get("editor_review") or {}).get("speaker_unresolved") or [])
    unresolved.update(n["arabic"] for n in draft.get("name_unresolved") or [] if isinstance(n, dict) and n.get("arabic"))
    return dict(priv, context=[], bites=[b for b in priv["bites"] if b.get("speaker") not in unresolved])
