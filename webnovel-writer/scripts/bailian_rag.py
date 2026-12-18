#!/usr/bin/env python3
"""Select or verify Bailian for a single v6 book, without editing its legacy .env."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from copy import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from data_modules import bailian
from data_modules.api_client import ModalAPIClient
from data_modules.config import DataModulesConfig
from data_modules.rag_adapter import RAGAdapter
from data_modules.vector_projection_writer import VectorProjectionWriter
from runtime_compat import normalize_windows_path


def read_selection(path: Path) -> dict:
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("Refusing to replace a linked profile")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_selection(path: Path, profile: dict) -> None:
    raw = json.dumps(profile, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        f.write(raw.encode("utf-8"))
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def describe(config: DataModulesConfig, selection: dict) -> dict:
    return {
        "enabled": bool(selection.get("enabled")),
        "embedding": config.embed_model,
        "rerank": config.rerank_model,
        "embedding_key_present": bool(config.embed_api_key),
        "rerank_key_present": bool(config.rerank_api_key),
        "vector_db": config.vector_db.name,
        "index_exists": config.vector_db.is_file(),
        "batch_size": min(config.embed_batch_size, bailian.embed_limit(config) or config.embed_batch_size),
    }


async def probe(config: DataModulesConfig) -> dict:
    """Only fixed synthetic inputs, never book text. No rerank fallback in this check."""
    if not config.embed_api_key or not config.rerank_api_key:
        raise ValueError("DASHSCOPE_API_KEY is missing. No requests sent.")
    client = ModalAPIClient(config)
    try:
        vectors = await client.embed_batch(["雪落在窗台上。", "列车驶入车站。"])
        if not vectors:
            raise RuntimeError("Bailian embedding probe failed")
        results = await client.rerank("火车在哪里？", ["窗台积雪。", "列车停在车站。"], top_n=2)
        if not results:
            raise RuntimeError("Bailian rerank probe failed")
        return {"vectors": len(vectors), "dimensions": len(vectors[0]), "ranked": len(results),
                "top_index": results[0]["index"], "synthetic_only": True}
    finally:
        await client.close()


def snapshot(root: Path) -> dict[Path, tuple[int, int]]:
    folder = root / ".story-system/commits"
    files = sorted(folder.glob("chapter_*.commit.json"))
    return {p: (s.st_size, s.st_mtime_ns) for p in files for s in [p.stat()]}


def chunks_by_chapter(root: Path, commits: dict):
    writer = VectorProjectionWriter(root)
    for path in commits:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict) or not isinstance(doc.get("meta"), dict):
            raise ValueError(f"Invalid chapter metadata in {path.name}")
        status = doc["meta"].get("status")
        if status == "rejected":
            continue
        if status != "accepted":
            raise ValueError(f"Unexpected commit status in {path.name}")
        chapter = str(doc["meta"].get("chapter", ""))
        number = path.name.removeprefix("chapter_").removesuffix(".commit.json")
        if not chapter.isdecimal() or not number.isdecimal() or int(chapter) <= 0 or int(chapter) != int(number):
            raise ValueError(f"Ambiguous chapter number in {path.name}")
        yield writer._collect_chunks(doc)


def index_stamp(path: Path) -> tuple | None:
    if path.is_symlink() or any(Path(str(path) + ext).exists() for ext in ("-journal", "-wal", "-shm")):
        raise ValueError("Index is linked or has active SQLite side files")
    if not path.exists():
        return None
    s = path.stat()
    return s.st_size, s.st_mtime_ns, s.st_ino


async def rebuild(config: DataModulesConfig, *, dry_run: bool) -> dict:
    """Recreate just the Bailian index from accepted facts, then publish it atomically."""
    root = config.project_root
    commits = snapshot(root)
    expected = set()
    chapters = 0
    for chunks in chunks_by_chapter(root, commits):
        chapters += 1
        for chunk in chunks:
            if chunk["chunk_id"] in expected:
                raise ValueError("Duplicate chunk ID in accepted commits")
            expected.add(chunk["chunk_id"])
    stats = {"accepted_chapters": chapters, "expected_chunks": len(expected), "dry_run": dry_run}
    if dry_run:
        return stats
    if not expected:
        raise ValueError("No indexable accepted commits. Current databases left intact.")
    if (not bailian.embed_limit(config) or config.embed_model not in (bailian.STANDARD, bailian.FLASH)
            or not config.embed_api_key):
        raise ValueError("Bailian Qwen3.7 and its key must be configured before reindexing.")
    target = config.vector_db
    before = index_stamp(target)
    profile = read_selection(root / bailian.PROFILE)
    with tempfile.TemporaryDirectory(prefix=".br-", dir=config.webnovel_dir) as staging:
        isolated = copy(config)
        isolated.project_root = Path(staging)
        adapter = RAGAdapter(isolated)
        try:
            for chunks in chunks_by_chapter(root, commits):
                if chunks and await adapter.store_chunks(chunks) != len(chunks):
                    raise RuntimeError("Incomplete embeddings. Previous index left intact.")
        finally:
            await adapter.api_client.close()
        # A native Windows path also works on UNC shares whose server would
        # otherwise be parsed as the authority component of a file URI.
        if not isolated.vector_db.is_file():
            raise RuntimeError("No staging database was created")
        with closing(sqlite3.connect(str(isolated.vector_db))) as db:
            rows = db.execute("SELECT chunk_id, length(embedding) FROM vectors").fetchall()
            if ({key for key, _ in rows} != expected
                    or any(size != 4 * bailian.DIMENSIONS for _, size in rows)
                    or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
                raise RuntimeError("Incomplete index. Previous index left intact.")
        if (snapshot(root) != commits or index_stamp(target) != before
                or read_selection(root / bailian.PROFILE) != profile):
            raise RuntimeError("Book or configuration changed during reindexing. No replacement made.")
        os.replace(isolated.vector_db, target)
    return {**stats, "stored": len(expected), "vector_db": target.name}


def run(args) -> dict:
    root = normalize_windows_path(args.project_root).expanduser().resolve()
    if args.action != "probe" or args.project_root:
        if not args.project_root or not (root / ".webnovel/state.json").is_file():
            raise ValueError("Specify a v6 book with --project-root")
    config = DataModulesConfig.from_project_root(root)
    path = root / bailian.PROFILE
    previous = read_selection(path)
    if args.action == "status":
        return describe(config, previous)
    if args.action == "reindex":
        return asyncio.run(rebuild(config, dry_run=args.dry_run))
    if args.action == "disable":
        if previous.get("enabled"):
            save_selection(path, {**previous, "enabled": False})
        return describe(DataModulesConfig.from_project_root(root), {"enabled": False})
    workspace = args.workspace_id
    if workspace is None:
        workspace = previous.get("workspace_id", os.environ.get("DASHSCOPE_WORKSPACE_ID", ""))
    model = args.embedding or previous.get("embedding", bailian.STANDARD)
    bailian.apply_profile(config, workspace, model)
    profile = {"provider": "bailian", "version": 1, "enabled": True,
               "workspace_id": workspace, "embedding": model}
    if args.action == "probe":
        return {**describe(config, previous), **asyncio.run(probe(config))}
    if previous != profile:
        save_selection(path, profile)
    return {**describe(config, profile), "has_commits": bool(snapshot(root))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", default="", help="Explicit book root, required except for probe")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="Offline check of the active book settings")
    commands.add_parser("disable", help="Restore the previous configuration without deleting either index")
    for action, help_text in (
        ("enable", "Set the book-local profile. No requests, no stored key."),
        ("probe", "Send two synthetic test requests to Bailian. May incur API charges."),
    ):
        sub = commands.add_parser(action, help=help_text)
        sub.add_argument("--workspace-id", help="Beijing workspace ID. Omit for saved, environment or legacy endpoint.")
        sub.add_argument("--embedding", choices=(bailian.STANDARD, bailian.FLASH))
    sub = commands.add_parser("reindex", help="Send accepted chapter data to Bailian and rebuild its index")
    sub.add_argument("--dry-run", action="store_true", help="Only count chapters and chunks locally")
    args = parser.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
