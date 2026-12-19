"""Book-scoped history for v6 prewriting. Only the writer step saves a receipt."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from pathlib import Path

from chapter_outline_loader import load_chapter_execution_directive
from security_utils import atomic_write_json

from . import bailian
from .rag_adapter import RAGAdapter

logger = logging.getLogger(__name__)


def _query(config, chapter: int) -> str:
    data = load_chapter_execution_directive(config.project_root, chapter)
    parts = [data.get(k) for k in ("goal", "viewpoint", "chapter_change", "obstacles", "cbn")]
    parts.extend(data.get("key_entities") or [])
    parts.extend(data.get("cpns") or [])
    return " ".join(dict.fromkeys(p for p in parts if p))[:config.context_rag_assist_max_query_chars]


def _signature(cfg, chapter, query, local):
    db = cfg.vector_db
    key = [chapter, query, local, cfg.embed_model, cfg.rerank_model, cfg.context_rag_assist_top_k]
    for file in (db, Path(str(db) + "-wal")):
        if file.exists():
            stat = file.stat()
            key.extend([stat.st_size, stat.st_mtime_ns])
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


async def _fetch(config, query: str, chapter: int, local: bool) -> dict:
    adapter = RAGAdapter(config, read_only=True)
    k = max(1, min(int(config.context_rag_assist_top_k), 8))
    reason = ""
    try:
        results = []
        if not local:
            try:
                results = await asyncio.wait_for(
                    adapter.hybrid_search(query, chapter=chapter - 1, rerank_top_n=k, log_query=False),
                    timeout=30,
                )
            except (OSError, TimeoutError, asyncio.TimeoutError, ValueError, RuntimeError):
                reason = "provider_unavailable"
        if local or reason:
            results = adapter.bm25_search(query, top_k=k, chapter=chapter - 1, log_query=False)
            adapter.hybrid_stats = {"vector_hits": 0, "bm25_hits": len(results), "reranked": False}
        stats = adapter.hybrid_stats
        if local and not config.bm25_only:
            reason = "missing_credentials"
        if not local and not stats["vector_hits"]:
            reason = reason or adapter.degraded_mode_reason or "no_vector_hits"
        if not local and not stats["reranked"]:
            reason = reason or "rerank_unavailable"
        hits = [{"chunk_id": r.chunk_id, "chapter": r.chapter, "source": r.source, "type": r.chunk_type,
                 "score": round(r.score, 6), "excerpt": r.content[:240]}
                for r in results if 0 < r.chapter < chapter][:k]
        if not hits:
            reason = reason or "no_hits"
        return {"status": "degraded" if reason else ("local" if local else "ok"),
                "reason": reason, "hits": hits, **stats}
    finally:
        await adapter.api_client.close()


def _sync_fetch(*args):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_fetch(*args))
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(_fetch(*args))).result()


def history(config, chapter: int, *, prefetch: bool = False) -> dict:
    """Read-only on load-context. Persist to local tmp and rag_query_log at contract refresh."""
    if chapter <= 1 or not config.context_rag_assist_enabled:
        return {}
    active = config.bailian_active and bailian.embed_limit(config) and bailian.is_qwen_rerank(config)
    if not active and not config.bm25_only:
        return {}
    query = _query(config, chapter)
    if not query:
        return {"status": "skipped", "reason": "missing_outline", "hits": []}
    if not config.vector_db.is_file():
        return {"status": "degraded", "reason": "missing_index", "hits": []}
    local = config.bm25_only or not (config.embed_api_key and config.rerank_api_key)
    cache = config.webnovel_dir / "tmp" / f"history_ch{chapter:04d}.json"
    start = time.monotonic()
    try:
        signature = _signature(config, chapter, query, local)
        if not prefetch and cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding="utf-8"))
                if (isinstance(saved, dict) and saved.get("signature") == signature
                        and saved.get("status") in {"ok", "local", "degraded"}
                        and all(0 < row["chapter"] < chapter for row in saved["hits"])):
                    return {**saved, "cached": True}
            except (ValueError, KeyError, OSError, TypeError):
                pass
        cfg = copy(config)
        cfg.api_max_retries = 1
        cfg.cold_start_timeout = cfg.normal_timeout = 14
        result = _sync_fetch(cfg, query, chapter, local)
        result.update(through_chapter=chapter - 1, signature=signature, cached=False)
    except Exception as exc:
        logger.warning("history retrieval failed: %s", type(exc).__name__)
        return {"status": "degraded", "reason": "retrieval_failed", "hits": []}
    if prefetch:
        try:
            from .index_manager import IndexManager
            IndexManager(config).log_rag_query(
                query=query, query_type="prewrite_" + result["status"], results_count=len(result["hits"]),
                hit_sources=json.dumps({k: result[k] for k in ("bm25_hits", "vector_hits", "reranked", "reason")}),
                latency_ms=int((time.monotonic() - start) * 1000), chapter=chapter,
            )
            cache.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(cache, result, backup=False)
        except Exception as exc:
            logger.warning("history receipt failed: %s", type(exc).__name__)
            result["receipt_error"] = True
    return result
