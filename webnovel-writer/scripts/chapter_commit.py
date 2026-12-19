#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from runtime_compat import enable_windows_utf8_stdio

from data_modules.chapter_commit_service import ChapterCommitService
from data_modules.run_ledger import _commit_status, _projection_done, record_write_step
from chapter_paths import find_chapter_file
from filelock import FileLock


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Chapter commit CLI")
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--chapter", type=int, required=True)
    parser.add_argument("--review-result", required=True)
    parser.add_argument("--fulfillment-result", required=True)
    parser.add_argument("--disambiguation-result", required=True)
    parser.add_argument("--extraction-result", required=True)
    args = parser.parse_args()

    root = Path(args.project_root)
    with FileLock(str(root / ".webnovel" / "maintenance.lock"), timeout=10):
        if _commit_status(root, args.chapter) == "accepted":
            parser.error("本章已经入账。修复投影用 projections retry，修改旧章用 revision prepare。")
        commit(root, args)


def commit(root: Path, args) -> None:
    started = time.monotonic()
    service = ChapterCommitService(root)
    payload = service.build_commit(
        chapter=args.chapter,
        review_result=_read_json(args.review_result),
        fulfillment_result=_read_json(args.fulfillment_result),
        disambiguation_result=_read_json(args.disambiguation_result),
        extraction_result=_read_json(args.extraction_result),
    )
    text = find_chapter_file(root, args.chapter)
    mode = payload["review_result"].get("review_mode", "default")
    inputs = {"chapter_file": text} if text else {}
    if text:
        record_write_step(root, chapter=args.chapter, step="data", mode=mode, status="completed", inputs=inputs,
                          outputs={field: Path(getattr(args, field)).resolve()
                                   for field in ("fulfillment_result", "disambiguation_result", "extraction_result")})
    path = service.persist_commit(payload)
    stored = time.monotonic()
    payload = service.apply_projections(payload)
    if text:
        accepted = payload["meta"]["status"] == "accepted"
        record_write_step(root, chapter=args.chapter, step="commit", mode=mode,
                          status="completed" if accepted else "failed", inputs=inputs,
                          outputs={"chapter_commit": path}, problems=[] if accepted else ["章节未接受"],
                          duration_ms=round(1000 * (stored - started)))
        if accepted:
            ok = _projection_done(root, args.chapter)
            record_write_step(root, chapter=args.chapter, step="projection", mode=mode,
                              status="completed" if ok else "failed", inputs={"chapter_commit": path},
                              problems=[] if ok else ["有未完成的资料更新，请仅重试投影。"],
                              duration_ms=round(1000 * (time.monotonic() - stored)))
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    if sys.platform == "win32":
        enable_windows_utf8_stdio()
    main()
