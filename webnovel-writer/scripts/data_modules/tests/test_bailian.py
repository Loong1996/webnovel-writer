"""Provider contract tests. All responses are synthetic. No API account required."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import aiohttp
import pytest

import bailian_rag as cli
from data_modules import bailian
from data_modules.api_client import EmbeddingAPIClient, RerankAPIClient
from data_modules.config import DataModulesConfig
from data_modules.rag_adapter import RAGAdapter
from data_modules.vector_projection_writer import VectorProjectionWriter


WORKSPACE = "https://ws-test.cn-beijing.maas.aliyuncs.com"
LEGACY = "https://dashscope.aliyuncs.com"


class MockResponse:
    def __init__(self, code, body):
        self.status = code
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def text(self):
        return json.dumps(self.body, ensure_ascii=False)


class Service:
    def __init__(self):
        self.calls = []
        self.failures = {}
        self.rewrite = None

    def send(self, url, **kwargs):
        body = kwargs["json"]
        assert kwargs["allow_redirects"] is False
        assert kwargs["headers"]["Authorization"] == "Bearer synthetic-test"
        self.calls.append((url, body))
        failure = self.failures.get(len(self.calls))
        if isinstance(failure, Exception):
            raise failure
        if failure:
            return MockResponse(failure, {"message": "synthetic-test provider-echo"})
        if url.endswith("/compatible-mode/v1/embeddings"):
            assert body["encoding_format"] == "float"
            assert 0 < len(body["input"]) <= bailian.LIMITS[body["model"]]
            data = {"data": [
                {"index": i, "embedding": [float(text) if text.isdecimal() else 1.0] + [1.0] * 1023}
                for i, text in reversed(list(enumerate(body["input"])))
            ]}
        else:
            assert url.endswith("/compatible-api/v1/reranks")
            assert set(body) == {"model", "query", "documents", "top_n"}
            assert body["model"] == bailian.RERANK
            data = {"results": [
                {"index": i, "relevance_score": (i + 1) / len(body["documents"])}
                for i in range(body["top_n"])
            ]}
        if self.rewrite:
            self.rewrite(data)
        return MockResponse(200, data)


@pytest.fixture
def service(monkeypatch):
    fake = Service()
    monkeypatch.setattr(aiohttp.ClientSession, "post", lambda _session, *a, **kw: fake.send(*a, **kw))
    return fake


@pytest.fixture
def book(tmp_path, monkeypatch):
    path = tmp_path / "青山 旧事"
    (path / ".webnovel").mkdir(parents=True)
    (path / ".webnovel/state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic-test")
    monkeypatch.delenv("DASHSCOPE_WORKSPACE_ID", raising=False)
    return path


def enable(book, model=bailian.STANDARD):
    cli.save_selection(book / bailian.PROFILE, {
        "version": 1, "provider": "bailian", "enabled": True,
        "workspace_id": "ws-test", "embedding": model,
    })
    cfg = DataModulesConfig.from_project_root(book)
    cfg.api_retry_delay = 0
    return cfg


def invoke(book, monkeypatch, capsys, *args, rc=0):
    monkeypatch.setattr(sys, "argv", ["bailian_rag", "--project-root", str(book), *args])
    assert cli.main() == rc
    out = capsys.readouterr().out
    assert "synthetic-test" not in out and "provider-echo" not in out
    return json.loads(out)


def payload(n=1, chapter=1):
    return {
        "meta": {"chapter": chapter, "status": "accepted"},
        "extraction_result": {"scenes": [
            {"index": i, "content": f"山门旧事{i}"} for i in range(1, n + 1)
        ]},
    }


def count(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT count(embedding) FROM vectors").fetchone()[0]


@pytest.mark.parametrize("base", [WORKSPACE, LEGACY, "https://dashscope-intl.aliyuncs.com"])
@pytest.mark.parametrize("suffix", ["", "/v1", "/compatible-mode/v1/", "/compatible-mode/v1/embeddings",
                                     "/compatible-api/v1", "/compatible-api/v1/reranks", "/v1/rerank"])
def test_bailian_endpoints_are_canonical(book, base, suffix):
    cfg = DataModulesConfig(project_root=book, embed_model=bailian.STANDARD, rerank_model=bailian.RERANK,
                            embed_base_url=base+suffix, rerank_base_url=base+suffix)
    assert EmbeddingAPIClient(cfg)._build_url() == base + "/compatible-mode/v1/embeddings"
    assert RerankAPIClient(cfg)._build_url() == base + "/compatible-api/v1/reranks"
    cfg.rerank_model = "gte-rerank-v2"
    r = RerankAPIClient(cfg)
    assert r._build_url() == base + "/api/v1/services/rerank/text-rerank/text-rerank"
    assert r._build_payload("查找", ["甲"], 1)["input"]["documents"] == ["甲"]


@pytest.mark.parametrize("base", ["https://api.siliconflow.cn/v1", "https://api.jina.ai/v1",
                                  "http://127.0.0.1:11434/v1", "https://api-inference.modelscope.cn/v1",
                                  "https://ws-test.cn-beijing.maas.aliyuncs.com.example.org/v1"])
def test_model_name_alone_does_not_change_compatible_services(book, base):
    cfg = DataModulesConfig(project_root=book, embed_base_url=base, rerank_base_url=base,
                            embed_model=bailian.STANDARD, rerank_model=bailian.RERANK,
                            embed_api_key="", rerank_api_key="")
    assert EmbeddingAPIClient(cfg)._build_url() == base + "/embeddings"
    assert RerankAPIClient(cfg)._build_url() == base + "/rerank"
    assert "Authorization" not in EmbeddingAPIClient(cfg)._build_headers()
    assert cfg.vector_db.name == "vectors.db"
    assert cfg.embed_batch_size == 64
    cfg.embed_api_type = cfg.rerank_api_type = "modal"
    cfg.embed_base_url = cfg.rerank_base_url = WORKSPACE
    assert EmbeddingAPIClient(cfg)._build_url() == RerankAPIClient(cfg)._build_url() == WORKSPACE


@pytest.mark.parametrize("bad", ["https://unrelated.invalid", "../broken", "x.y", "sk-secret", "a b"])
def test_workspace_is_an_id_not_an_endpoint_or_key(bad):
    with pytest.raises(ValueError):
        bailian.profile_host(bad)


@pytest.mark.parametrize("bad", ["http://dashscope.aliyuncs.com", WORKSPACE+"?key=x",
                                  "https://user:password@dashscope.aliyuncs.com", WORKSPACE+":8443"])
def test_official_endpoints_require_safe_urls(bad):
    with pytest.raises(ValueError):
        bailian.origin(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("model,size,expected", [
    (bailian.STANDARD, 16, [16]), (bailian.STANDARD, 20, [20]),
    (bailian.STANDARD, 21, [20, 1]), (bailian.STANDARD, 65, [20, 20, 20, 5]),
    (bailian.FLASH, 65, [20, 20, 20, 5]), ("text-embedding-v4", 21, [10, 10, 1]),
])
async def test_official_batch_limits_and_order(book, service, model, size, expected):
    cfg = enable(book)
    cfg.embed_model = model
    cfg.embed_batch_size = 64
    client = EmbeddingAPIClient(cfg)
    for method in (client.embed_batch, client.embed):
        service.calls.clear()
        vectors = await method([str(x) for x in range(size)])
        assert [row[0] for row in vectors] == list(range(size))
        assert [len(data["input"]) for _, data in service.calls] == expected
        assert all(url == WORKSPACE+"/compatible-mode/v1/embeddings" for url, _ in service.calls)


@pytest.mark.asyncio
async def test_smaller_batch_retry_and_bad_responses(book, service, caplog):
    cfg = enable(book)
    cfg.embed_batch_size = 2
    client = EmbeddingAPIClient(cfg)
    service.failures = {1: 429, 2: asyncio.TimeoutError()}
    result = await client.embed_batch(["", "x", "y"])
    assert len(result) == 3 and client.stats.total_calls == 2
    assert service.calls[0][1]["input"] == [" ", "x"]
    service.failures[5] = 401
    assert await client.embed_batch(["x"]) == []
    assert client.last_error_status == 401 and len(service.calls) == 5
    assert "synthetic-test" not in caplog.text and "provider-echo" not in caplog.text
    service.failures.update({6: 500, 7: 503, 8: 503})
    assert await client.embed(["x"]) is None
    assert client.last_error_status == 503 and len(service.calls) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", [
    lambda d: d["data"].pop(),
    lambda d: d["data"][0].update(index=0),
    lambda d: d["data"][0].update(index=-1),
    lambda d: d["data"][0].update(index=True),
    lambda d: d["data"][0].update(embedding=[0.0] * 1024),
    lambda d: d["data"][0].update(embedding=[1.0]),
    lambda d: d["data"][0].update(embedding=[]),
    lambda d: d["data"][0].update(embedding=[float("nan")] * 1024),
])
async def test_malformed_vectors_are_rejected_before_storage(book, service, corrupt):
    client = EmbeddingAPIClient(enable(book))
    service.rewrite = corrupt
    assert await client.embed_batch(["1", "2"]) == []
    assert client.last_error_message == "Invalid response"


@pytest.mark.asyncio
async def test_rerank_failure_uses_local_fallback(book, service):
    cfg = enable(book)
    adapter = RAGAdapter(cfg)
    assert await adapter.store_chunks([{"chapter": 1, "scene_index": 1, "content": "故人重回山门"}]) == 1
    rerank = adapter.api_client._rerank_client
    docs = ["甲", "乙"]
    ranked = await rerank.rerank("查询", docs, top_n=10)
    assert [row["index"] for row in ranked] == [1, 0]
    assert service.calls[-1][1]["top_n"] == 2
    assert await rerank.rerank("查询", ["段落"] * 501) is None
    service.rewrite = lambda d: d["results"][0].update(index=77) if "results" in d else None
    assert await rerank.rerank("查询", docs) is None
    assert (await adapter.hybrid_search("山门"))[0].content == "故人重回山门"
    await adapter.api_client.close()


def test_one_failed_batch_never_publishes_a_partial_projection(book, service):
    cfg = enable(book)
    service.failures = {2: 400}
    writer = VectorProjectionWriter(book)
    failed = writer.apply(payload(65))
    assert failed["applied"] is False and failed["stored"] == 0
    assert count(cfg.vector_db) == 0
    assert len(service.calls) == 2
    assert writer.apply(payload(65))["stored"] == 65
    assert count(cfg.vector_db) == 65
    assert writer.apply(payload(65))["stored"] == 65
    assert count(cfg.vector_db) == 65
    assert not (book / ".webnovel/vectors.db").exists()


def test_enable_disable_keeps_legacy_values_and_isolates_other_books(book, service, monkeypatch, capsys):
    legacy = book / ".webnovel/vectors.db"
    legacy.write_bytes(b"old index untouched")
    original = book / ".env"
    original.write_text("# managed by the author\n", encoding="utf-8")
    settings = {
        "EMBED_BASE_URL": "https://api.siliconflow.cn/v1", "EMBED_MODEL": "BAAI/bge-m3",
        "EMBED_API_KEY": "old-E", "RERANK_BASE_URL": "https://api.jina.ai/v1",
        "RERANK_MODEL": "jina-reranker-v3", "RERANK_API_KEY": "old-R",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert invoke(book, monkeypatch, capsys, "status")["enabled"] is False
    enabled = invoke(book, monkeypatch, capsys, "enable", "--workspace-id", "ws-test")
    assert enabled["embedding"] == bailian.STANDARD
    assert enabled["rerank"] == bailian.RERANK
    assert enabled["batch_size"] == 20
    assert "synthetic-test" not in (book / bailian.PROFILE).read_text(encoding="utf-8")
    model = DataModulesConfig.from_project_root(book)
    assert model.embed_api_key == "synthetic-test" == model.rerank_api_key
    assert model.embed_base_url == WORKSPACE + "/compatible-mode/v1"
    assert model.vector_db != legacy
    model.vector_db.write_bytes(b"new index untouched")
    other = DataModulesConfig.from_project_root(book.parent / "other")
    assert other.embed_model == "BAAI/bge-m3" and other.rerank_model == "jina-reranker-v3"
    assert other.vector_db.name == "vectors.db"
    flash = invoke(book, monkeypatch, capsys, "enable", "--embedding", bailian.FLASH)
    assert flash["embedding"] == bailian.FLASH and flash["vector_db"] != model.vector_db.name
    assert invoke(book, monkeypatch, capsys, "disable")["vector_db"] == "vectors.db"
    assert invoke(book, monkeypatch, capsys, "disable")["enabled"] is False
    restored = DataModulesConfig.from_project_root(book)
    assert restored.embed_api_key == "old-E" and restored.rerank_api_key == "old-R"
    assert legacy.read_bytes() == b"old index untouched"
    assert model.vector_db.read_bytes() == b"new index untouched"
    assert original.read_text(encoding="utf-8") == "# managed by the author\n"
    assert not service.calls


def test_no_key_no_request_and_no_legacy_key_reuse(book, service, monkeypatch, capsys):
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    monkeypatch.setenv("EMBED_API_KEY", "old")
    monkeypatch.setenv("RERANK_API_KEY", "old")
    assert not invoke(book, monkeypatch, capsys, "enable")["embedding_key_present"]
    assert not invoke(book, monkeypatch, capsys, "probe", rc=1)["ok"]
    assert not VectorProjectionWriter(book).apply(payload())["applied"]
    assert not service.calls


def test_probe_only_sends_synthetic_data_and_requires_both_endpoints(book, service, monkeypatch, capsys):
    (book / "material.txt").write_text("secret-unpublished", encoding="utf-8")
    result = invoke(book, monkeypatch, capsys, "probe", "--workspace-id", "ws-test")
    assert result["synthetic_only"] and result["top_index"] == 1 and result["dimensions"] == 1024
    assert len(service.calls) == 2 and "secret-unpublished" not in str(service.calls)
    assert not (book / bailian.PROFILE).exists()
    service.failures[4] = 403
    assert "rerank" in invoke(book, monkeypatch, capsys, "probe", rc=1)["error"]
    service.failures[5] = 401
    assert "embedding" in invoke(book, monkeypatch, capsys, "probe", rc=1)["error"]
    assert len(service.calls) == 5
    assert service.calls[-1][0] == LEGACY + "/compatible-mode/v1/embeddings"


@pytest.mark.parametrize("broken", ["invalid", "{}", '{"provider":"other","enabled":true}', "[]"])
def test_corrupt_profile_never_routes_a_book_to_default_providers(book, broken):
    path = book / bailian.PROFILE
    path.write_text(broken, encoding="utf-8")
    with pytest.raises(ValueError):
        DataModulesConfig.from_project_root(book)


def commits(book):
    target = book / ".story-system/commits"
    target.mkdir(parents=True)
    for ch, n in [(1, 21), (2, 44), (3, 6)]:
        doc = payload(n, ch)
        if ch == 3:
            doc["meta"]["status"] = "rejected"
        (target / f"chapter_{ch:03d}.commit.json").write_text(json.dumps(doc), encoding="utf-8")
    return target


def test_rebuild_stages_all_accepted_chapters_and_rolls_back_on_failure(book, service, monkeypatch, capsys):
    config = enable(book)
    legacy = book / ".webnovel/vectors.db"
    legacy.write_bytes(b"legacy")
    folder = commits(book)
    snapshot = {p: p.read_bytes() for p in folder.iterdir()}
    preview = invoke(book, monkeypatch, capsys, "reindex", "--dry-run")
    assert preview["expected_chunks"] == 65 and preview["accepted_chapters"] == 2
    assert not service.calls and not config.vector_db.exists()
    report = invoke(book, monkeypatch, capsys, "reindex")
    assert report["stored"] == count(config.vector_db) == 65
    assert [len(body["input"]) for _, body in service.calls] == [20, 1, 20, 20, 4]
    before = config.vector_db.read_bytes()
    service.failures[9] = 403
    assert not invoke(book, monkeypatch, capsys, "reindex", rc=1)["ok"]
    assert config.vector_db.read_bytes() == before
    assert legacy.read_bytes() == b"legacy"
    assert not list(config.webnovel_dir.glob(".br-*"))
    assert {p: p.read_bytes() for p in folder.iterdir()} == snapshot


@pytest.mark.asyncio
async def test_rebuild_checks_for_concurrent_changes(book, service):
    config = enable(book)
    folder = commits(book)
    service.rewrite = lambda _data: (folder / "chapter_004.commit.json").write_text("{}")
    with pytest.raises(RuntimeError, match="changed"):
        await cli.rebuild(config, dry_run=False)
    assert not config.vector_db.exists()


def test_never_overwrite_unselected_or_empty_book_index(book, monkeypatch, capsys, service):
    assert not invoke(book.parent, monkeypatch, capsys, "enable", rc=1)["ok"]
    assert not invoke(book, monkeypatch, capsys, "reindex", rc=1)["ok"]
    commits(book)
    assert not invoke(book, monkeypatch, capsys, "reindex", rc=1)["ok"]
    assert not service.calls


@pytest.mark.parametrize("broken", [
    {"meta": {"chapter": 8, "status": "accepted"}}, {"meta": "bad"},
    {"meta": {"chapter": 1, "status": "pending"}}, [],
])
def test_ambiguous_history_never_replaces_index(book, service, broken):
    cfg = enable(book)
    path = commits(book) / "chapter_001.commit.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    cfg.vector_db.write_bytes(b"existing")
    with pytest.raises(ValueError):
        asyncio.run(cli.rebuild(cfg, dry_run=False))
    assert not service.calls
    assert cfg.vector_db.read_bytes() == b"existing"


def test_explicit_six_field_configuration_works_without_switch(book, monkeypatch):
    original = {
        "EMBED_BASE_URL": WORKSPACE + "/compatible-mode/v1", "EMBED_API_KEY": "embed-test",
        "RERANK_BASE_URL": WORKSPACE + "/compatible-api/v1/reranks", "RERANK_API_KEY": "rank-test",
        "EMBED_MODEL": bailian.STANDARD, "RERANK_MODEL": bailian.RERANK,
    }
    for key, value in original.items():
        monkeypatch.setenv(key, value)
    cfg = DataModulesConfig.from_project_root(book)
    assert EmbeddingAPIClient(cfg)._build_headers()["Authorization"] == "Bearer embed-test"
    assert RerankAPIClient(cfg)._build_headers()["Authorization"] == "Bearer rank-test"
    assert "embed-test" not in repr(cfg) and "rank-test" not in repr(cfg)
    assert bailian.embed_limit(cfg) == 20
    assert not (book / bailian.PROFILE).exists()


@pytest.mark.parametrize("data", [
    {"results": []}, {"results": [{"index": 1}]},
    {"results": [{"index": 0, "relevance_score": float("nan")}]},
    {"results": [{"index": 0, "relevance_score": 1}, {"index": 0, "relevance_score": 0}]},
])
def test_missing_or_invalid_rerank_scores_do_not_pass(data):
    with pytest.raises(ValueError):
        bailian.decode_ranking(data, 3, 1)


def test_legacy_modelscope_and_jina_keep_default_paths(book, monkeypatch):
    for key in ("EMBED_MODEL", "EMBED_API_KEY", "EMBED_BASE_URL",
                "RERANK_MODEL", "RERANK_API_KEY", "RERANK_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    cfg = DataModulesConfig.from_project_root(book)
    assert EmbeddingAPIClient(cfg)._build_url() == "https://api-inference.modelscope.cn/v1/embeddings"
    assert RerankAPIClient(cfg)._build_url() == "https://api.jina.ai/v1/rerank"
    assert cfg.embed_model == "Qwen/Qwen3-Embedding-8B"
    assert cfg.rerank_model == "jina-reranker-v3"
    assert not cfg.embed_api_key and not cfg.rerank_api_key
    assert cfg.vector_db.name == "vectors.db"


def test_explicit_book_required_for_changes(book, monkeypatch, capsys, service):
    monkeypatch.chdir(book)
    monkeypatch.setattr(sys, "argv", ["bailian_rag", "enable"])
    assert cli.main() == 1
    assert "project-root" in capsys.readouterr().out
    assert not (book / bailian.PROFILE).exists()
    assert not service.calls
