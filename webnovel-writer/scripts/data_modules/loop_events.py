"""Resolve open-loop references against accepted facts, never against answer text."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .commit_artifacts import extraction_list


def loop_text(event: dict) -> str:
    payload = event.get("payload") or {}
    for key in ("content", "unanswered_question"):
        text = str(payload.get(key) or "").strip()
        if text:
            return text
    pieces = [str(payload.get(k) or "").strip() for k in ("loop_type", "description")]
    return "：".join(filter(None, pieces)) or str(event.get("subject") or "").strip()


def loop_key(event: dict) -> str:
    return str((event.get("payload") or {}).get("loop_id") or event.get("event_id") or "").strip()


def accepted_commits(root: Path, before: int | None = None):
    paths = Path(root) / ".story-system" / "commits"
    for path in sorted(paths.glob("chapter_*.commit.json"), key=lambda p: (len(p.name), p.name)):
        number = re.fullmatch(r"chapter_(\d+)\.commit\.json", path.name)
        if not number or (before is not None and int(number[1]) >= before):
            continue
        commit = json.loads(path.read_text(encoding="utf-8-sig"))
        meta = commit.get("meta") or {}
        if meta.get("status") != "accepted":
            continue
        if int(meta.get("chapter") or 0) != int(number[1]):
            raise ValueError(f"chapter mismatch: {path.name}")
        yield commit


def _plants(events: list, chapter: int):
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "open_loop_created":
            continue
        text = loop_text(event)
        # Older get-open-loops output exposed the scratchpad key, not event_id.
        digest = hashlib.sha256(f"open_loop|{text}|status|{chapter}".encode()).hexdigest()[:16]
        keys = {loop_key(event), event.get("event_id"), f"mem-open_loop-{digest}"}
        for key in filter(None, keys):
            yield key, (text, chapter, loop_key(event))


def resolve_closures(root: Path, chapter: int, events: list, *, existing=()) -> dict:
    """Return a unique (question, chapter, stable id) for every explicit close."""
    refs = {str((e.get("payload") or {}).get("loop_id") or "").strip()
            for e in events if isinstance(e, dict) and e.get("event_type") == "open_loop_closed"}
    refs.discard("")
    if not refs:
        return {}
    matches = {ref: set() for ref in refs}
    for key, binding in _plants(events, chapter):
        if key in refs:
            matches[key].add(binding)
    for commit in accepted_commits(root, before=chapter):
        for key, binding in _plants(extraction_list(commit, "accepted_events"), int(commit["meta"]["chapter"])):
            if key in refs:
                matches[key].add(binding)
    # Projection-only clients may have a previous plant but no commit history.
    for key, text, planted in existing:
        if key in refs and 0 < planted <= chapter:
            matches[key].add((text, planted, key))
    for ref, candidates in matches.items():
        if len(candidates) != 1:
            raise ValueError(f"伏笔 {ref} 没有唯一的已接受埋设事件，请核对 loop_id")
    return {key: next(iter(rows)) for key, rows in matches.items()}
