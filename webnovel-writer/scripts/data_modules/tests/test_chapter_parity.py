"""Cross-host regressions found by resuming one v6 chapter."""
import json
import shutil
import subprocess

import pytest

from data_modules.api_client import EmbeddingAPIClient, RerankAPIClient
from data_modules.config import DataModulesConfig
from data_modules.doctor import _rag_checks
from data_modules.rag_adapter import RAGAdapter
from data_modules.run_ledger import build_write_resume_plan, record_write_step
from data_modules.vector_projection_writer import VectorProjectionWriter
from review_pipeline import build_review_artifacts, render_review_report


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_keyword_mode_keeps_the_document_without_contacting_either_provider(tmp_path, monkeypatch):
    calls = []

    async def unexpected_provider(*_):
        calls.append(True)
        raise AssertionError("provider access")

    monkeypatch.setenv("WEBNOVEL_BM25_ONLY", "1")
    monkeypatch.setattr(EmbeddingAPIClient, "_get_session", unexpected_provider)
    monkeypatch.setattr(RerankAPIClient, "_get_session", unexpected_provider)
    assert _rag_checks(tmp_path)[0]["id"] == "rag.bm25_only"
    payload = {"meta": {"chapter": 2, "status": "accepted"}, "summary_text": "石桥下有空船。"}
    result = VectorProjectionWriter(tmp_path).apply(payload)
    assert result == {"applied": False, "writer": "vector", "reason": "bm25_only", "indexed": 1}
    a = RAGAdapter(DataModulesConfig.from_project_root(tmp_path))
    try:
        assert a.get_stats()["vectors"] == 0
        assert (await a.search("石桥"))[0].source == "bm25"
        assert not await a.search("石桥", chapter=1)
        assert (await a.search("石桥", chapter=2))[0].chapter == 2
        assert not await a.vector_search("石桥")
        assert await a.api_client.rerank("石桥", ["石桥下有空船。"]) is None
    finally:
        await a.api_client.close()
    assert calls == []


def test_keyword_mode_never_masks_database_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBNOVEL_BM25_ONLY", "1")

    async def fail_write(*_):
        raise OSError("read only")

    monkeypatch.setattr(RAGAdapter, "store_chunks", fail_write)
    result = VectorProjectionWriter(tmp_path).apply({
        "meta": {"chapter": 1, "status": "accepted"}, "summary_text": "石桥",
    })
    assert result["reason"] == "error:store_failed"


def _review():
    return {
        "chapter": 1, "issues": [], "issues_count": 0, "blocking_count": 0,
        "has_blocking": False, "summary": "未发现事实错误",
        "dimension_results": [
            {"dimension": dimension, "conclusion": "pass"}
            for dimension in ("setting", "timeline", "continuity", "character", "logic")
        ],
    }


@pytest.mark.parametrize("mode,count", [("default", 5), ("fast", 3)])
def test_dimension_results_round_trip(tmp_path, mode, count):
    raw = _review()
    raw["dimension_results"] = raw["dimension_results"][:count]
    f = _save(tmp_path / "review.json", raw)
    out = build_review_artifacts(tmp_path, 1, f, review_mode=mode)
    assert json.loads(f.read_text(encoding="utf-8"))["dimension_results"] == raw["dimension_results"]
    assert render_review_report(out).count("：pass") == count
    assert build_review_artifacts(tmp_path, 1, f)["review_result"] == out["review_result"]


@pytest.mark.parametrize("bad", [
    {"chapter": 2}, {"chapter": True}, {"issues": None}, {"issues": [None]}, {"issues": [{}]},
    {"issues_count": 1}, {"has_blocking": True}, {"blocking_count": 1},
    {"dimension_results": []}, {"dimension_results": [None]}, {"dimension_results": None},
    {"dimension_results": _review()["dimension_results"][:3]},
    {"dimension_results": [_review()["dimension_results"][0]] * 5},
    {"dimension_results": _review()["dimension_results"][:4] + [{"dimension": "logic", "conclusion": "发现问题"}]},
])
def test_incomplete_or_stale_review_never_becomes_a_clean_review(tmp_path, bad):
    f = _save(tmp_path / "review.json", {**_review(), **bad})
    original = f.read_bytes()
    with pytest.raises(ValueError):
        build_review_artifacts(tmp_path, 1, f, review_mode="default")
    assert f.read_bytes() == original


def test_valid_blocker_survives_strict_review_pipeline(tmp_path):
    raw = _review()
    raw.update(issues_count=1, blocking_count=1, has_blocking=True, summary="1 个阻断问题")
    raw["dimension_results"][1]["conclusion"] = "发现1个问题，时间倒退"
    raw["issues"] = [{
        "category": "timeline", "location": "第2段", "description": "时间倒退",
        "severity": "critical", "blocking": True, "evidence": "黄昏后变成正午", "fix_hint": "交代已过一夜",
    }]
    f = _save(tmp_path / "review.json", raw)
    assert build_review_artifacts(tmp_path, 1, f, review_mode="default")["review_result"]["blocking_count"] == 1


def _book(tmp_path):
    chapter = tmp_path / "正文" / "第0001章-雨夜.md"
    chapter.parent.mkdir(parents=True)
    chapter.write_bytes("石桥下有空船。\r\n".encode())
    facts = _save(tmp_path / ".story-system/commits/chapter_001.commit.json", {
        "meta": {"chapter": 1, "status": "accepted"},
        "projection_status": dict.fromkeys(("state", "index", "summary", "memory", "vector"), "done"),
    })
    return chapter, facts


def test_git_backup_must_cover_current_chapter_and_facts(tmp_path):
    if not shutil.which("git"):
        pytest.skip("requires git")
    chapter, facts = _book(tmp_path)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "core.autocrlf=true", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    git("add", ".")
    git("commit", "-m", "Chapter 1")
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "backup"
    git("tag", "ch0001")
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "done"
    old = chapter.read_bytes()
    chapter.write_text("改稿", encoding="utf-8")
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "revision"
    chapter.write_bytes(old)
    _save(facts, {**json.loads(facts.read_text()), "summary_text": "新事实"})
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "backup"


def test_local_snapshot_requires_the_matching_manuscript(tmp_path):
    chapter, facts = _book(tmp_path)
    snapshot = tmp_path / ".webnovel/backups/snapshot_ch0001_20010101_010101_000001/正文"
    snapshot.mkdir(parents=True)
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "backup"
    shutil.copy2(chapter, snapshot)
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "backup"
    saved_facts = snapshot.parent / facts.relative_to(tmp_path)
    saved_facts.parent.mkdir(parents=True)
    shutil.copy2(facts, saved_facts)
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "done"


@pytest.mark.parametrize("key", ["fulfillment_result", "disambiguation_result", "extraction_result"])
def test_modified_data_requires_reextraction_even_if_files_exist(tmp_path, key):
    chapter = tmp_path / "正文" / "第0001章.md"
    chapter.parent.mkdir()
    chapter.write_text("石桥", encoding="utf-8")
    tmp = tmp_path / ".webnovel/tmp"
    review = _save(tmp / "review_results.json", _review())
    outputs = {name: _save(tmp / (name + ".json"), {}) for name in
               ("fulfillment_result", "disambiguation_result", "extraction_result")}
    for step, files in (("draft", {"chapter_file": chapter}), ("review", {"review_result": review}), ("data", outputs)):
        record_write_step(tmp_path, chapter=1, step=step, status="completed",
                          inputs={"chapter_file": chapter}, outputs=files)
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "commit"
    _save(outputs[key], {"unrelated": "different"})
    assert build_write_resume_plan(tmp_path, chapter=1)["resume_from"] == "data"


def test_repeated_projections_align_entity_cards_and_state_without_losing_metadata(tmp_path):
    from data_modules.index_manager import IndexManager
    from data_modules.index_projection_writer import IndexProjectionWriter
    from data_modules.knowledge_query import KnowledgeQuery
    from data_modules.state_projection_writer import StateProjectionWriter

    config = DataModulesConfig.from_project_root(tmp_path)
    config.ensure_dirs()
    _save(tmp_path / ".webnovel/state.json", {})
    manager = IndexManager(config)
    manager.apply_entity_delta({"entity_id": "lamp", "type": "物品", "current": {"color": "red"}})
    payload = {
        "meta": {"status": "accepted", "chapter": 1},
        "extraction_result": {
            "entity_deltas": [
                {"entity_id": "lamp", "entity_type": "物品", "payload": {"name": "灯"}},
                {"entity_id": "ticket", "entity_type": "物品", "payload": {"name": "票", "desc": "验票孔"}},
            ],
            "accepted_events": [
                {"event_type": "artifact_obtained", "chapter": 1, "subject": "buyer",
                 "payload": {"name": "票", "owner": "buyer", "artifact_id": "ticket"}},
            ],
            "state_deltas": [
                {"entity_id": "lamp", "field": "holder", "new": "clerk"},
                {"entity_id": "ticket", "field_path": "location.current", "new_value": "口袋"},
            ],
        },
    }
    for _ in range(2):
        StateProjectionWriter(tmp_path).apply(payload)
        IndexProjectionWriter(tmp_path).apply(payload)
    state = json.loads((tmp_path / ".webnovel/state.json").read_text(encoding="utf-8"))
    card = manager.get_entity("ticket")
    assert card["current_json"] == {"location": {"current": "口袋"}, "holder": "buyer"}
    assert card["desc"] == "验票孔"
    assert card["first_appearance"] == card["last_appearance"] == 1
    assert manager.get_entity("lamp")["first_appearance"] == 1
    assert manager.get_entity("lamp")["current_json"] == {"holder": "clerk", "color": "red"}
    query = KnowledgeQuery(tmp_path).entity_state_at_chapter("lamp", 1)
    assert query["state_at_chapter"]["holder"] == state["entity_state"]["lamp"]["holder"] == "clerk"
    assert len(manager.get_chapter_state_changes(1)) == 2

    manager.apply_entity_delta({"entity_id": "lamp", "chapter": 2, "current": {"holder": "buyer"}})
    IndexProjectionWriter(tmp_path).apply(payload)
    assert manager.get_entity("lamp")["current_json"]["holder"] == "buyer"
    assert manager.get_entity("lamp")["last_appearance"] == 2


@pytest.mark.parametrize("legacy", [False, True])
def test_world_rules_survive_sibling_events_and_replay(tmp_path, legacy):
    from data_modules.memory.writer import MemoryWriter

    config = DataModulesConfig.from_project_root(tmp_path)
    config.ensure_dirs()
    writer = MemoryWriter(config)
    if legacy:
        writer.update_from_chapter_result(1, {
            "memory_facts": {"world_rules": [
                {"rule": "按票上船", "domain": "码头", "field": "world_rule_revealed"}
            ]},
        })
    events = [
        {"event_type": "world_rule_revealed", "subject": "码头", "payload": {"rule_content": text}}
        for text in ["十分钟后关门", "按票上船"]
    ]
    for batch in (events, list(reversed(events))):
        writer.apply_commit_projection({"meta": {"chapter": 1}, "accepted_events": batch})
    items = writer.store.query(category="world_rule", subject="码头", status=None)
    assert len(items) == 2 and all(item.status == "active" for item in items)
    assert {item.value for item in items} == {"十分钟后关门", "按票上船"}

    for chapter, value in [(2, "三元"), (3, "五元")]:
        writer.apply_commit_projection({"meta": {"chapter": chapter}, "accepted_events": [
            {"event_type": "world_rule_revealed", "subject": "码头",
             "payload": {"field": "票价", "rule_content": value}}
        ]})
    assert {r.value for r in writer.store.query(category="world_rule")} == {"十分钟后关门", "按票上船", "五元"}
