"""Rehearse revisions in a new book; no operation writes back to the source."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from chapter_paths import find_chapter_file
from data_modules import bailian
from data_modules.chapter_commit_service import ChapterCommitService
from data_modules.config import DataModulesConfig
from data_modules.loop_events import accepted_commits
from data_modules.run_ledger import backup_evidence, build_write_resume_plan, manuscript_hash, record_write_step
from data_modules.story_contracts import StoryContractPaths, read_json_if_exists, write_json
from data_modules.write_gates.prewrite import run_prewrite_gate

MARKER = ".webnovel/revision.json"


def _seed(source: Path, seed_file: Path | None) -> dict:
    if seed_file:
        state = json.loads(seed_file.read_text(encoding="utf-8-sig"))
    else:
        result = subprocess.run(["git", "show", "refs/tags/ch0001^:.webnovel/state.json"],
                                cwd=source, capture_output=True, timeout=15)
        if result.returncode:
            raise ValueError("无法读取首章之前的初始记录，请提供 --seed-state 对应的零章状态。")
        state = json.loads(result.stdout)
    progress = state.get("progress") or {}
    current = read_json_if_exists(source / ".webnovel/state.json") or {}
    if not state.get("project_info", {}).get("title") or (
        state["project_info"]["title"] != (current.get("project_info") or {}).get("title")
        or int(progress.get("current_chapter", -1)) != 0 or progress.get("chapter_status")
        or int(progress.get("total_words") or 0) or state.get("chapter_meta")
    ):
        raise ValueError("需要同一本书、未写任何章节的初始状态。")
    progress["volumes_planned"] = current.get("progress", {}).get("volumes_planned", [])
    return state


def _fingerprint(root: Path, chapter: int) -> dict:
    text = find_chapter_file(root, chapter)
    facts = StoryContractPaths.from_project_root(root).commit_json(chapter)
    if not text or not text.resolve().is_relative_to(root) or not facts.is_file():
        raise ValueError(f"第{chapter}章原稿或事实缺失")
    return {"text": manuscript_hash(text), "facts": hashlib.sha256(facts.read_bytes()).hexdigest()}


def prepare(source: Path, output: Path, start: int, seed_file: Path | None = None,
            with_bailian: bool = False) -> dict:
    source, output = source.resolve(), output.resolve()
    if output.exists() or output.is_relative_to(source):
        raise ValueError("修订仓必须是原书仓之外尚不存在的目录。")
    commits = list(accepted_commits(source))
    chapters = [int(row["meta"]["chapter"]) for row in commits]
    if not 1 <= start <= len(chapters) or chapters != list(range(1, len(chapters) + 1)):
        raise ValueError("修订起点必须在连续、已接受的章节内。")
    initial = _seed(source, seed_file)
    fingerprints = {}
    for number in chapters:
        if not backup_evidence(source, number)[0]:
            raise ValueError(f"第{number}章原稿或备份未核验，请先核对，勿覆盖历史。")
        fingerprints[str(number)] = _fingerprint(source, number)
    if with_bailian:
        profile = read_json_if_exists(source / bailian.PROFILE)
        cfg = DataModulesConfig.from_project_root(source)
        if not profile or not profile.get("enabled") or not cfg.embed_api_key or cfg.bm25_only:
            raise ValueError("源书未启用百炼或缺少授权凭证。")
    output.mkdir(parents=True, exist_ok=False)
    for folder in ("正文", "审查报告", ".webnovel/tmp", ".webnovel/summaries",
                   ".webnovel/backups", ".webnovel/archive"):
        (output / folder).mkdir(parents=True)
    for folder in ("大纲", "设定集"):
        for path in (source / folder).rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {".md", ".txt", ".json"}:
                continue
            if path.resolve() != path or path.name.startswith("."):
                raise ValueError(f"请核对隐藏文件或链接 {path}")
            target = output / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    (output / ".env.example").write_text("# Revision workspace. Do not store keys here.\n", encoding="utf-8")
    (output / ".gitignore").write_text(
        ".env\n.env.*\n!.env.example\n.webnovel/*.lock\n.webnovel/*.bak\n.webnovel/run_ledger.json\n"
        "**/*.bak\n__pycache__/\n", encoding="utf-8")
    write_json(output / ".webnovel/state.json", initial)
    marker = {"version": 1, "from_chapter": start, "through": len(chapters),
              "with_bailian": with_bailian, "original": fingerprints}
    write_json(output / MARKER, marker)
    if with_bailian:
        write_json(output / bailian.PROFILE, profile)

    # Only accepted prefix facts seed the new index. No source DB, events,
    # review temp files, stale summaries or later manuscripts are copied.
    service = ChapterCommitService(output)
    for number, commit in enumerate(commits[:start - 1], 1):
        text = find_chapter_file(source, number)
        target = output / text.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(text, target)
        if _fingerprint(source, number) != fingerprints[str(number)] or manuscript_hash(target) != fingerprints[str(number)]["text"]:
            raise ValueError("修订期间原稿发生变化，请重新核对。")
        applied = service.apply_projections(commit)
        if any(v not in {"done", "skipped"} for v in applied["projection_status"].values()):
            raise RuntimeError(f"第{number}章历史资料重建未完成，请在修订仓核对投影状态。")
    return {"project_root": str(output), "kept": start - 1, "rebuild": chapters[start - 1:],
            "with_bailian": with_bailian}


def _stage(root: Path) -> dict:
    marker = read_json_if_exists(root / MARKER)
    if not marker or marker.get("version") != 1:
        raise ValueError("仅适用于 revision prepare 创建的独立修订仓。")
    return marker


def stage_draft(root: Path, chapter: int, draft: Path) -> dict:
    marker = _stage(root)
    existing = [c["meta"]["chapter"] for c in accepted_commits(root)]
    if not marker["from_chapter"] <= chapter <= marker["through"] or existing != list(range(1, chapter)):
        raise ValueError("请按顺序重审并提交修订范围内的章节。")
    if chapter > marker["from_chapter"] and build_write_resume_plan(root, chapter=chapter - 1)["resume_from"] != "done":
        raise ValueError("前一章尚未完成入账与备份。")
    if find_chapter_file(root, chapter):
        raise ValueError("已有正文，禁止覆盖。")
    gate = run_prewrite_gate(root, chapter)
    if not gate["ok"]:
        raise ValueError(f"请先通过写前检查。{gate['errors']}")
    raw = draft.read_bytes()
    if draft.suffix.lower() not in (".md", ".txt") or not raw.decode("utf-8-sig").strip():
        raise ValueError("需要非空 UTF-8 单章正文。")
    target = root / "正文" / f"第{chapter:04d}章.md"
    if target.resolve().parent != root / "正文":
        raise ValueError("禁止使用重定向的正文路径。")
    with target.open("xb") as stream:
        stream.write(raw)
    record_write_step(root, chapter=chapter, step="draft", status="completed", outputs={"chapter_file": target})
    return {"draft": str(target), "chapter": chapter, "status": "pending_review"}


def verify(root: Path, source: Path) -> dict:
    marker = _stage(root)
    source = source.resolve()
    changed, pending = [], []
    for number, original in marker["original"].items():
        chapter = int(number)
        if _fingerprint(source, chapter) != original:
            raise ValueError(f"原仓第{number}章已变化，禁止自动合并。")
        text = find_chapter_file(root, chapter)
        if text and manuscript_hash(text) != original["text"]:
            changed.append(chapter)
        if chapter < marker["from_chapter"]:
            if chapter in changed or not text:
                raise ValueError("修订范围前的正文有变化。")
            continue
        if build_write_resume_plan(root, chapter=chapter)["resume_from"] != "done":
            pending.append(chapter)
    return {"changed": changed, "pending": pending, "ready_for_author": not pending,
            "published": False, "source_replaced": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    prepare_cmd = sub.add_parser("prepare")
    prepare_cmd.add_argument("--output", required=True, type=Path)
    prepare_cmd.add_argument("--from-chapter", required=True, type=int)
    prepare_cmd.add_argument("--seed-state", type=Path)
    prepare_cmd.add_argument("--with-bailian", action="store_true")
    stage = sub.add_parser("stage")
    stage.add_argument("--chapter", required=True, type=int)
    stage.add_argument("--draft", required=True, type=Path)
    sub.add_parser("verify").add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    root = args.project_root.resolve()
    if args.action == "prepare":
        result = prepare(root, args.output, args.from_chapter, args.seed_state, args.with_bailian)
    elif args.action == "stage":
        result = stage_draft(root, args.chapter, args.draft)
    else:
        result = verify(root, args.source)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
