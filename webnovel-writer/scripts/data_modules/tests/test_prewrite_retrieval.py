import asyncio
from contextlib import closing
import json
import sqlite3

import pytest

from data_modules import rag_adapter, prewrite_retrieval
from data_modules.bailian import PROFILE
from data_modules.config import DataModulesConfig
from data_modules.prewrite_retrieval import history


class Client:
    def __init__(self):
        self.calls = []
        self.problem = None

    async def embed_batch(self, texts):
        return [[1., 0.] for _ in texts]

    async def embed(self, texts):
        self.calls.append("embedding")
        if self.problem == "timeout":
            raise asyncio.TimeoutError()
        if self.problem == "no_vector":
            return None
        return await self.embed_batch(texts)

    async def rerank(self, query, documents, top_n):
        self.calls.append("rerank")
        assert all("后续" not in d for d in documents), "future text sent to remote reranker"
        if self.problem == "no_rank":
            return None
        return [{"index": i, "relevance_score": .93} for i in range(min(top_n, len(documents)))]

    async def close(self):
        self.calls.append("close")


@pytest.fixture
def history_book(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic")
    (tmp_path / PROFILE).write_text(json.dumps({"version": 1, "enabled": True, "provider": "bailian"}), encoding="utf-8")
    client = Client()
    monkeypatch.setattr(rag_adapter, "get_client", lambda _: client)
    cfg = DataModulesConfig.from_project_root(tmp_path)
    (tmp_path / "大纲").mkdir()
    (tmp_path / "大纲/第2章.md").write_text("目标：修包\n阻力：不懂拆线", encoding="utf-8")
    rag = rag_adapter.RAGAdapter(cfg)
    assert asyncio.run(rag.store_chunks([
        {"chapter": n, "scene_index": 1, "content": ("修包要找谁" if n == 1 else "后续修包")}
        for n in (1, 2, 3)
    ])) == 3
    return cfg, client


@pytest.mark.parametrize("limit", [0, 500])
def test_prefetch_scoped_logged_cached_and_invalidated(history_book, limit):
    cfg, client = history_book
    cfg.vector_full_scan_max_vectors = limit
    before = cfg.vector_db.read_bytes()
    receipt = history(cfg, 2, prefetch=True)
    assert receipt["status"] == "ok" and receipt["reranked"] and receipt["through_chapter"] == 1
    assert [r["chapter"] for r in receipt["hits"]] == [1]
    assert client.calls == ["embedding", "rerank", "close"]
    assert history(cfg, 2)["cached"]
    assert len(client.calls) == 3 and cfg.vector_db.read_bytes() == before
    with closing(sqlite3.connect(cfg.webnovel_dir / "index.db")) as db:
        assert db.execute("SELECT query_type, chapter, results_count FROM rag_query_log").fetchall() == [("prewrite_ok", 2, 1)]
    (cfg.project_root / "大纲/第2章.md").write_text("目标：修包和改色", encoding="utf-8")
    assert not history(cfg, 2)["cached"] and len(client.calls) == 6
    (cfg.webnovel_dir / "tmp/history_ch0002.json").write_text("{", encoding="utf-8")
    assert history(cfg, 2)["status"] == "ok" and len(client.calls) == 9


@pytest.mark.parametrize("problem,reason", [
    ("timeout", "provider_unavailable"), ("no_rank", "rerank_unavailable"),
    ("no_vector", "no_vector_hits"), ("missing_key", "missing_credentials"),
])
def test_failures_not_silently_promoted(history_book, problem, reason):
    cfg, client = history_book
    client.problem = problem
    if problem == "missing_key":
        cfg.embed_api_key = ""
    result = history(cfg, 2)
    assert result["status"] == "degraded" and result["reason"] == reason
    assert [h["chapter"] for h in result["hits"]] == [1]
    assert client.calls[-1] == "close"
    if problem == "missing_key":
        assert client.calls == ["close"]


def test_no_remote_on_disabled_book_or_chapter_one(history_book):
    cfg, client = history_book
    assert history(cfg, 1) == {}
    assert history(cfg, 4)["reason"] == "missing_outline"
    cfg.bailian_active = False
    assert history(cfg, 2) == {}
    cfg.bm25_only = True
    assert history(cfg, 2)["status"] == "local"
    assert client.calls == ["close"]
    cfg.vector_db.rename(cfg.webnovel_dir / "offline")
    assert history(cfg, 2)["reason"] == "missing_index"


def test_event_loop_caller_and_non_disclosing_failure(history_book, monkeypatch):
    cfg, client = history_book

    async def load_context():
        return history(cfg, 2)

    assert asyncio.run(load_context())["status"] == "ok"

    def broken(*args, **kwargs):
        raise RuntimeError("ignored details")

    monkeypatch.setattr(prewrite_retrieval, "_sync_fetch", broken)
    assert history(cfg, 2) == {"status": "degraded", "reason": "retrieval_failed", "hits": []}
