"""Cross-check generated contracts and legacy open-loop projections without writes."""
from __future__ import annotations

from pathlib import Path

from chapter_outline_loader import load_chapter_execution_directive

from .commit_artifacts import extraction_list
from .loop_events import accepted_commits, loop_text, resolve_closures
from .story_contracts import StoryContractPaths, read_json_if_exists
from .story_system_engine import BookDirection


def loop_repairs(root: Path) -> list[dict]:
    state = read_json_if_exists(root / ".webnovel" / "state.json") or {}
    scratch = read_json_if_exists(root / ".webnovel" / "memory_scratchpad.json") or {}
    threads = (state.get("plot_threads") or {}).get("foreshadowing") or []
    memories = scratch.get("open_loops") or []
    pending = []
    for commit in accepted_commits(root):
        chapter = int(commit["meta"]["chapter"])
        events = extraction_list(commit, "accepted_events")
        bindings = resolve_closures(root, chapter, events)
        for event in events:
            if not isinstance(event, dict) or event.get("event_type") != "open_loop_closed":
                continue
            ref = str((event.get("payload") or {}).get("loop_id") or "").strip()
            if not ref:
                continue
            content, planted, key = bindings[ref]
            memory_active = any(isinstance(r, dict) and r.get("subject") == content
                                and r.get("source_chapter") == planted and r.get("status") == "active"
                                and (r.get("payload") or {}).get("loop_id", key) == key for r in memories)
            state_active = any(isinstance(r, dict) and r.get("content") == content
                               and r.get("planted_chapter") == planted and r.get("loop_id", key) == key
                               and r.get("status") != "resolved" for r in threads)
            ghost = {"content": loop_text(event), "status": "resolved", "resolved_chapter": chapter}
            if memory_active or state_active or (loop_text(event) != content and ghost in threads):
                pending.append({"chapter": chapter, "ref": ref, "event": event})
    return pending


def inspect_contracts(root: Path, chapter: int) -> list[tuple[str, str]]:
    paths = StoryContractPaths.from_project_root(root)
    master = read_json_if_exists(paths.master_json) or {}
    route = master.get("route") or {}
    direction = BookDirection.load(root)
    notes = []
    if direction and master:
        expected = direction.model_dump()
        merged = {**route, **(master.get("master_constraints") or {})}
        if route.get("route_source") != "book_direction" or any(merged.get(k) != v for k, v in expected.items()):
            notes.append(("direction", "运行中的题材或约束与设定集/创作方向.json 不一致。"))
    elif route.get("route_source") in {"explicit_genre_fallback", "inferred_genre_fallback"}:
        if route.get("primary_genre") != route.get("canonical_genre"):
            notes.append(("direction", "旧版由大类推断了细分题材，请核对总纲和创作方向。"))
    elif route.get("route_source") == "book_direction":
        notes.append(("direction", "创作方向文件缺失。"))
    review = read_json_if_exists(paths.review_json(chapter)) or {}
    brief = read_json_if_exists(paths.chapter_json(chapter)) or {}
    if chapter > 0 and (review or brief):
        directive = load_chapter_execution_directive(root, chapter)
        for source, target in (("must_cover_nodes", "must_check"), ("forbidden_zones", "blocking_rules")):
            if directive.get(source) and review.get(target) != directive[source]:
                notes.append((target, f"第{chapter}章审查合同的 {target} 与章纲不一致。"))
        if directive and brief and brief.get("chapter_directive") != directive:
            notes.append(("directive", f"第{chapter}章执行指令与当前章纲不一致。"))
    return notes
