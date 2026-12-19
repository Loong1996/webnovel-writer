"""Bailian text retrieval for v6. No network traffic or configuration on import."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)
PROFILE = ".env.bailian.json"
STANDARD = "qwen3.7-text-embedding"
FLASH = STANDARD + "-flash"
RERANK = "qwen3.7-text-rerank"
DIMENSIONS = 1024
LIMITS = {STANDARD: 20, FLASH: 20, "text-embedding-v4": 10}
DEFAULT_HOST = "dashscope.aliyuncs.com"
WORKSPACE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
HOST = re.compile(
    r"(?:dashscope(?:-intl|-us)?\.aliyuncs\.com|"
    r"[a-z0-9-]+\.[a-z0-9-]+\.maas\.aliyuncs\.com)",
    re.ASCII,
)


def profile_host(workspace_id: str) -> str:
    if not isinstance(workspace_id, str) or (workspace_id and not WORKSPACE.fullmatch(workspace_id.lower())):
        raise ValueError("Invalid Bailian workspace ID. Supply an ID, not a URL.")
    workspace_id = workspace_id.lower()
    if workspace_id.startswith(("sk-", "ms-")):
        raise ValueError("A key must not be used as a workspace ID.")
    return f"{workspace_id}.cn-beijing.maas.aliyuncs.com" if workspace_id else DEFAULT_HOST


def configure(config) -> None:
    """A book-local switch never mutates os.environ or consumes legacy provider keys."""
    path = Path(config.project_root) / PROFILE
    if path.is_symlink():
        raise ValueError(f"Linked {PROFILE} is not supported")
    if not path.exists():
        return
    try:
        profile = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise ValueError(f"Cannot read {PROFILE}. No fallback to other providers.") from exc
    if (not isinstance(profile, dict) or profile.get("provider") != "bailian"
            or type(profile.get("version")) is not int or profile["version"] != 1
            or not isinstance(profile.get("enabled"), bool)
            or set(profile) - {"provider", "version", "enabled", "workspace_id", "embedding"}):
        raise ValueError(f"Invalid {PROFILE}. No fallback to other providers.")
    if not profile["enabled"]:
        return
    apply_profile(config, profile.get("workspace_id", ""), profile.get("embedding", STANDARD))
    config.bailian_active = True


def apply_profile(config, workspace_id: str, embedding: str = STANDARD) -> None:
    host = profile_host(workspace_id)
    if embedding not in (STANDARD, FLASH):
        raise ValueError("Unknown Bailian embedding model")
    config.embed_base_url = f"https://{host}/compatible-mode/v1"
    config.rerank_base_url = f"https://{host}/compatible-api/v1"
    config.embed_model, config.rerank_model = embedding, RERANK
    config.embed_api_type = config.rerank_api_type = "openai"
    config.embed_api_key = config.rerank_api_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    config.embed_batch_size = min(config.embed_batch_size, LIMITS[embedding])


def origin(url: str) -> str | None:
    """Match DNS labels, never infer a provider from a model name alone."""
    if not isinstance(url, str) or not url:
        return None
    parts = urlsplit(url)
    if not HOST.fullmatch(parts.hostname or ""):
        return None
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or parts.query or parts.fragment):
        raise ValueError("Bailian requires an HTTPS endpoint without user info, query or fragment")
    return f"https://{parts.netloc}"


def embed_limit(config) -> int | None:
    if config.embed_api_type != "openai":
        return None
    limit = LIMITS.get(config.embed_model)
    return limit if limit and origin(config.embed_base_url) else None


def is_qwen_rerank(config) -> bool:
    return (config.rerank_api_type == "openai" and config.rerank_model == RERANK
            and bool(origin(config.rerank_base_url)))


def vector_filename(config) -> str:
    # Leave the original database intact, even for legacy models of the same dimension.
    if config.embed_model in (STANDARD, FLASH) and embed_limit(config):
        return "vectors.db.q37.sqlite" if config.embed_model == STANDARD else "vectors.db.q37-flash.sqlite"
    return "vectors.db"


def decode_embeddings(data: dict, count: int, dimensions: int | None) -> list:
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("Embedding response count mismatch")
    ordered = [None] * count
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or not 0 <= index < count or ordered[index] is not None:
            raise ValueError("Invalid or duplicate embedding index")
        vector = row.get("embedding")
        if not isinstance(vector, list) or not vector:
            raise ValueError("Empty embedding")
        dimensions = dimensions or len(vector)
        if len(vector) != dimensions or any(
            type(x) not in (float, int) or not math.isfinite(x) or abs(x) > 3.4028234e38
            for x in vector
        ) or not any(vector):
            raise ValueError("Invalid embedding dimension or values")
        ordered[index] = vector
    return ordered


def decode_ranking(data: dict, count: int, top_n: int) -> list:
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not min(count, top_n) <= len(rows) <= count:
        raise ValueError("Rerank response count mismatch")
    seen = set()
    result = []
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or not 0 <= index < count or index in seen:
            raise ValueError("Invalid or duplicate rerank index")
        score = row.get("relevance_score")
        if type(score) not in (float, int) or not math.isfinite(score):
            raise ValueError("Invalid relevance score")
        seen.add(index)
        result.append({"index": index, "relevance_score": score})
    result.sort(key=lambda r: r["relevance_score"], reverse=True)
    return result[:top_n]


def failure(client, operation: str, status: int | None, reason: str) -> None:
    # Provider error bodies and exception strings may echo document text or a key.
    client.stats.errors += 1
    client.last_error_status = status
    client.last_error_message = reason
    LOG.warning("Bailian %s failed (%s): %s", operation, status or "local", reason)


async def request(client, session, payload, decode, operation):
    """Send only to the configured official origin. Retain v6 retry and timeout settings."""
    import aiohttp

    headers = client._build_headers()
    if not headers.get("Authorization", "").removeprefix("Bearer ").strip():
        failure(client, operation, 401, "API key missing")
        return None
    cfg = client.config
    timeout = cfg.normal_timeout if client._warmed_up else cfg.cold_start_timeout
    attempts = max(1, cfg.api_max_retries)
    started = time.monotonic()
    for attempt in range(attempts):
        status = None
        try:
            async with session.post(client._build_url(), headers=headers, json=payload,
                                    timeout=aiohttp.ClientTimeout(total=timeout),
                                    allow_redirects=False) as response:
                status = response.status
                if status == 200:
                    result = decode(json.loads(await response.text()))
                    client._warmed_up = True
                    client.stats.total_calls += 1
                    client.stats.total_time += time.monotonic() - started
                    client.last_error_status = None
                    client.last_error_message = ""
                    return result
                reason = f"HTTP {status}"
                if status not in (429, 500, 502, 503, 504):
                    failure(client, operation, status, reason)
                    return None
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
            reason = type(exc).__name__
        except (ValueError, TypeError, OverflowError):
            failure(client, operation, status, "Invalid response")
            return None
        if attempt + 1 == attempts:
            failure(client, operation, status, reason)
            return None
        await asyncio.sleep(cfg.api_retry_delay * 2**attempt)


async def embed(client, texts, limit):
    """Validate all batches before allowing any writes to the v6 vector store."""
    import aiohttp

    batch_size = max(1, min(limit, client.config.embed_batch_size))
    dimensions = DIMENSIONS if client.config.embed_model in (STANDARD, FLASH) else None
    vectors = []
    # One batch at a time to stop on errors, avoid quota spikes and keep index order.
    async with client.sem, aiohttp.ClientSession() as session:
        for start in range(0, len(texts), batch_size):
            batch = [s if s else " " for s in texts[start:start + batch_size]]
            part = await request(
                client, session, client._build_payload(batch),
                lambda data: decode_embeddings(data, len(batch), dimensions), "embedding",
            )
            if not part:
                return None
            dimensions = len(part[0])
            vectors.extend(part)
    return vectors


async def rerank(client, query, documents, top_n):
    import aiohttp

    count = len(documents)
    if count > 500:
        failure(client, "rerank", None, "More than 500 candidate documents")
        return None
    top_n = min(count, top_n or count)
    async with client.sem, aiohttp.ClientSession() as session:
        return await request(
            client, session, client._build_payload(query, documents, top_n),
            lambda data: decode_ranking(data, count, top_n), "rerank",
        )
