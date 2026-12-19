"""Refresh derived v6 contracts and reconcile ID-linked closures. Preview by default."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from filelock import FileLock

from chapter_outline_loader import load_chapter_execution_directive, volume_num_for_chapter_from_state
from data_modules.book_health import inspect_contracts, loop_repairs
from data_modules.config import DataModulesConfig
from data_modules.memory.writer import MemoryWriter
from data_modules.runtime_contract_builder import RuntimeContractBuilder
from data_modules.state_projection_writer import StateProjectionWriter
from data_modules.story_contracts import (
    MARKER_BEGIN, MARKER_END, StoryContractPaths, persist_runtime_contracts,
    persist_story_seed, read_json_if_exists,
)
from data_modules.story_system_engine import BookDirection, StorySystemEngine
from story_system import _default_csv_dir


def repair(root: Path, *, backup: Path | None = None, refresh: bool = False) -> dict:
    root = root.resolve()
    paths = StoryContractPaths.from_project_root(root)
    state_file = root / ".webnovel" / "state.json"
    state = read_json_if_exists(state_file)
    if not state:
        raise ValueError("请指定已初始化的书根")
    book = state.get("project_info") or {}
    genre = book.get("genre_label") or book.get("genre")
    engine = StorySystemEngine(_default_csv_dir(), direction=BookDirection.load(root))
    contracts = {}
    targets = set()
    closures = loop_repairs(root)
    writer = StateProjectionWriter(root)
    protagonist = writer.reconcile_protagonist(state)
    for path in paths.chapters_dir.glob("chapter_*.json"):
        number = re.fullmatch(r"chapter_(\d+)\.json", path.name)
        if not number:
            continue
        chapter = int(number[1])
        if not refresh and not inspect_contracts(root, chapter):
            continue
        directive = load_chapter_execution_directive(root, chapter)
        if not directive.get("goal"):
            raise ValueError(f"第{chapter}章缺少真实章纲目标，不能覆盖原合同。")
        contracts[chapter] = engine.build(directive["goal"], genre, chapter, directive)
        volume = volume_num_for_chapter_from_state(root, chapter) or 1
        targets.update([paths.chapter_json(chapter), paths.review_json(chapter), paths.volume_json(volume)])
    if contracts:
        targets.update([paths.master_json, paths.anti_patterns_json])
        targets.update([p.with_suffix(".md") for p in list(targets)
                        if p.parent in (paths.chapters_dir, paths.root)])
    if closures:
        targets.update([state_file, root / ".webnovel" / "memory_scratchpad.json"])
    if protagonist:
        targets.add(state_file)
    result = {"applied": False, "chapters": sorted(contracts), "closures": [r["ref"] for r in closures],
              "protagonist_fields": protagonist,
              "paths": sorted(p.relative_to(root).as_posix() for p in targets)}
    if not targets or not backup:
        return result
    if backup.resolve().is_relative_to(root):
        raise ValueError("请在书根以外指定新的备份文件。")
    for path in targets:
        if path.resolve() != path:
            raise ValueError(f"不能覆盖重定向文件 {path}")
        if path.suffix == ".md" and path.exists():
            text = path.read_text(encoding="utf-8")
            if text.count(MARKER_BEGIN) != 1 or text.count(MARKER_END) != 1:
                raise ValueError(f"保留手写文件 {path}，请先核对标记。")
    with ZipFile(backup, "x", compression=ZIP_DEFLATED) as snapshot:
        for path in targets:
            if path.exists():
                snapshot.write(path, path.relative_to(root).as_posix())
        snapshot.writestr("repair-manifest.json", json.dumps(result, ensure_ascii=False))
    with ZipFile(backup) as snapshot:
        if snapshot.testzip():
            raise OSError("备份校验失败。")
    builder = RuntimeContractBuilder(root)
    for chapter, contract in sorted(contracts.items()):
        persist_story_seed(root, contract["master_setting"], contract["chapter_brief"], contract["anti_patterns"])
        persist_runtime_contracts(root, chapter, *builder.build_for_chapter(chapter))
    if protagonist:
        with writer._locked_state() as data:
            writer.reconcile_protagonist(data)
    if closures:
        memory = MemoryWriter(DataModulesConfig.from_project_root(root))
        for fix in closures:
            chapter = fix["chapter"]
            payload = {"meta": {"chapter": chapter, "status": "accepted"},
                       "extraction_result": {"accepted_events": [fix["event"]]}}
            with writer._locked_state() as data:
                writer._apply_foreshadowing(data, chapter, payload)
            memory.apply_commit_projection(payload)
    if loop_repairs(root) or any(inspect_contracts(root, c) for c in contracts):
        raise RuntimeError(f"派生状态未恢复一致，请核对 {backup}。")
    return {**result, "applied": True, "backup": str(backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--refresh", action="store_true", help="刷新所有已有章节合同")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path, help="书仓外的新 ZIP 路径")
    args = parser.parse_args()
    if args.apply != bool(args.backup):
        parser.error("应用修复需同时指定 --apply 和 --backup")
    if args.apply:
        with FileLock(str(args.project_root / ".webnovel" / "maintenance.lock"), timeout=10):
            result = repair(args.project_root, backup=args.backup, refresh=args.refresh)
    else:
        result = repair(args.project_root, refresh=args.refresh)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
