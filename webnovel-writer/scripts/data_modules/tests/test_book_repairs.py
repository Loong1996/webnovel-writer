import json

import pytest

from chapter_outline_loader import load_chapter_execution_directive, load_chapter_plot_structure
from data_modules.book_health import inspect_contracts, loop_repairs
from data_modules.config import DataModulesConfig
from data_modules.doctor import _book_checks
from data_modules.loop_events import accepted_commits, loop_text, resolve_closures
from data_modules.memory.writer import MemoryWriter
from data_modules.memory_contract_adapter import MemoryContractAdapter
from data_modules.run_ledger import check_artifact_version, record_write_step
from data_modules.state_projection_writer import StateProjectionWriter
from data_modules.story_system_engine import BookDirection, StorySystemEngine, StorySystemRoutingError
from repair_book import repair
from story_system import _default_csv_dir


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_outline_preserves_triples_and_stops_at_other_headings(tmp_path):
    folder = tmp_path / "大纲"
    folder.mkdir()
    p = folder / "第1卷-详细大纲.md"
    p.write_text(
        "## 第1章　标题｜第一天\n- 时间锚点：当天\n- 章内时间跨度：两小时\n- 关键实体：甲、乙\n"
        "- 本章变化：结账\n- 钩子：铜钱\n- CPNs：\n  - 甲 | 退钱 | 乙\n  - 乙 ｜ 找回 ｜ 钥匙\n"
        "- 必须覆盖节点：\n  - 甲 | 出示 | 箱子，账单\n  - 乙 | 核对 | 账单\n- 本章禁区：不能开箱\n"
        "- 额外条件：保留\n## 幕间\n- 本章禁区：别串章\n### 第二章：新门\n- 必须覆盖节点：甲|乙；丙\n",
        encoding="utf-8-sig")
    d = load_chapter_execution_directive(tmp_path, 1)
    p1 = load_chapter_plot_structure(tmp_path, 1)
    assert p1["mandatory_nodes"] == d["must_cover_nodes"] == ["甲 | 出示 | 箱子，账单", "乙 | 核对 | 账单"]
    assert d["key_entities"] == ["甲", "乙"]
    assert d["hook"] == "铜钱" and d["chapter_span"] == "两小时"
    assert p1["cpns"] == d["cpns"] == ["甲 | 退钱 | 乙", "乙 ｜ 找回 ｜ 钥匙"]
    assert p1["prohibitions"] == ["不能开箱"]
    assert load_chapter_plot_structure(tmp_path, 2)["mandatory_nodes"] == ["甲", "乙", "丙"]


def test_genre_avoids_first_row_and_preserves_explicit_choice():
    engine = StorySystemEngine(_default_csv_dir())
    for genre in ("现言", "现言脑洞", "现言脑洞,真假千金,都市经营"):
        route = engine._route("豪门夜宴", genre)
        assert route["meta"]["route_source"] == "category_only"
        assert route["meta"]["canonical_genre"] == "现言"
        assert route["meta"]["primary_genre"] == genre
    assert engine._route("归还清单", "追妻火葬场")["meta"]["primary_genre"] == "追妻火葬场"


def test_direction_and_contract_repair(tmp_path):
    root = tmp_path / "book"
    story = root / ".story-system"
    save(root / ".webnovel/state.json", {"project_info": {"genre": "现言"}})
    save(story / "MASTER_SETTING.json", {"route": {"route_source": "explicit_genre_fallback",
                                                  "primary_genre": "追妻火葬场", "canonical_genre": "现言"}})
    save(story / "chapters/chapter_001.json", {"chapter_directive": {"goal": "旧稿"}})
    save(story / "reviews/chapter_001.review.json", {"must_check": [], "blocking_rules": []})
    assert inspect_contracts(root, 1)[0][0] == "direction"
    with pytest.raises(ValueError, match="章纲目标"):
        repair(root)
    outline = root / "大纲"
    outline.mkdir()
    (outline / "第1章.md").write_text("目标：还钱\n必须覆盖节点：归还\n本章禁区：不得借款", encoding="utf-8")
    profile = {"primary_genre": "姐妹经营", "canonical_genre": "现言", "core_tone": "轻喜",
               "pacing_strategy": "核对再还钱", "risks": ["请人代付"], "volume_goals": {"1": "重获信用"}}
    file = save(root / "设定集/创作方向.json", profile)
    assert len(_book_checks(root, 1, deep=True)) == 4
    assert repair(root)["chapters"] == [1]
    with pytest.raises(ValueError, match="书根以外"):
        repair(root, backup=root / "snapshot.zip")
    assert repair(root, backup=tmp_path / "before.zip")["applied"]
    assert read(story / "MASTER_SETTING.json")["route"]["primary_genre"] == "姐妹经营"
    assert read(story / "reviews/chapter_001.review.json")["must_check"] == ["归还"]
    assert read(story / "volumes/volume_001.json")["volume_goal"]["summary"] == "重获信用"
    assert _book_checks(root, 1, deep=True) == []
    assert repair(root)["paths"] == []
    save(file, {**profile, "canonical_genre": "invalid"})
    with pytest.raises(StorySystemRoutingError):
        BookDirection.load(root)
    save(file, {"wrong": True})
    assert _book_checks(root, 1, deep=True)[0]["status"] == "error"


def plant():
    return {"event_type": "open_loop_created", "event_id": "evt-1",
            "payload": {"content": "她找什么？", "urgency": 90}}


def close(ref="evt-1"):
    return {"event_type": "open_loop_closed", "event_id": "evt-2",
            "payload": {"loop_id": ref, "content": "她找一封信", "resolution": "她亲口解释"}}


def commit(chapter, *events):
    return {"meta": {"chapter": chapter, "status": "accepted"},
            "extraction_result": {"accepted_events": list(events)}}


def test_loop_repair_only_closes_accepted_reference_and_preserves_authored_notes(tmp_path):
    root = tmp_path / "book"
    paths = root / ".story-system/commits"
    c1, c2 = commit(1, plant()), commit(2, close())
    one = save(paths / "chapter_001.commit.json", c1)
    two = save(paths / "chapter_002.commit.json", c2)
    save(paths / "chapter_003.commit.json", {"meta": {"chapter": 3, "status": "rejected"}})
    question, answer = loop_text(plant()), loop_text(close())
    ghost = {"content": answer, "status": "resolved", "resolved_chapter": 2}
    manual = {**ghost, "note": "作者备注"}
    state = save(root / ".webnovel/state.json", {"plot_threads": {"foreshadowing": [
        {"content": question, "status": "active", "planted_chapter": 1}, ghost, manual,
        {"content": "信在哪里？", "status": "active", "planted_chapter": 2}]}})
    cfg = DataModulesConfig.from_project_root(root)
    memory = MemoryWriter(cfg)
    memory.update_from_chapter_result(1, {"memory_facts": {"open_loops": [{"content": question}]}})
    assert [r["ref"] for r in loop_repairs(root)] == ["evt-1"]
    assert _book_checks(root, 2, deep=True)[0]["id"] == "book.loop"
    repair(root, backup=tmp_path / "loops.zip")
    assert not loop_repairs(root)
    assert read(one) == c1 and read(two) == c2
    assert len(list(accepted_commits(root))) == 2
    rows = read(state)["plot_threads"]["foreshadowing"]
    assert manual in rows and ghost not in rows and len(rows) == 3
    assert rows[0]["resolution"] == "她亲口解释" and rows[0]["loop_id"] == "evt-1"
    assert rows[-1]["status"] == "active"
    memory.apply_commit_projection(c1)
    assert not MemoryContractAdapter(cfg).get_open_loops()
    assert not repair(root)["applied"]


def test_loop_handles_same_chapter_unordered_events_and_refuses_unknown_id(tmp_path):
    save(tmp_path / ".webnovel/state.json", {})
    writer = StateProjectionWriter(tmp_path)
    with writer._locked_state() as state:
        writer._apply_foreshadowing(state, 1, commit(1, close(), plant()))
        assert state["plot_threads"]["foreshadowing"][0]["status"] == "resolved"
    with pytest.raises(ValueError, match="loop_id"):
        resolve_closures(tmp_path, 2, [close("unknown")])
    save(tmp_path / ".story-system/commits/chapter_001.commit.json", commit(1, plant()))
    with pytest.raises(ValueError, match="loop_id"):
        resolve_closures(tmp_path, 2, [close(), {**plant(), "payload": {"content": "第二条"}}])
    assert loop_text({"payload": {"loop_type": "过去", "description": "她是谁"}}) == "过去：她是谁"
    assert loop_text({"subject": "人"}) == "人"


def test_manuscript_change_requires_explicit_verified_polish(tmp_path):
    from data_modules.run_ledger import manuscript_hash
    text = tmp_path / "正文/第0001章.md"
    text.parent.mkdir()
    text.write_text("旧句", encoding="utf-8")
    review = {"chapter": 1, "manuscript_sha256": manuscript_hash(text)}
    artifact = save(tmp_path / ".webnovel/tmp/review_results.json", review)
    record_write_step(tmp_path, chapter=1, step="review", status="completed", outputs={"review_result": artifact})
    text.write_text("新句", encoding="utf-8")
    with pytest.raises(ValueError, match="润色"):
        check_artifact_version(tmp_path, 1, review, {})
    record_write_step(tmp_path, chapter=1, step="polish", status="completed",
                      inputs={"review_result": artifact}, outputs={"chapter_file": text})
    check_artifact_version(tmp_path, 1, review, {})
    with pytest.raises(ValueError, match="其他章号"):
        check_artifact_version(tmp_path, 1, review, {"accepted_events": [{"chapter": 2}]})
    save(tmp_path / "设定集/创作方向.json", {})
    with pytest.raises(ValueError, match="审稿"):
        check_artifact_version(tmp_path, 1, review, {})
    save(tmp_path / ".story-system/reviews/chapter_001.review.json", {"must_check": ["交钱"]})
    with pytest.raises(ValueError, match="履约"):
        check_artifact_version(tmp_path, 1, {**review, "dimension_results": [{}]*5}, {}, {})


def test_same_text_is_not_a_stable_loop_identity(tmp_path):
    cfg = DataModulesConfig.from_project_root(tmp_path)
    writer = MemoryWriter(cfg)
    payload = commit(1, plant(), {**plant(), "event_id": "second"})
    writer.apply_commit_projection(payload)
    writer.apply_commit_projection(commit(2, close("second")))
    writer.apply_commit_projection(payload)
    assert [row.id for row in MemoryContractAdapter(cfg).get_open_loops()] == ["evt-1"]


def test_protagonist_signal_follows_later_deltas_and_repairs_only_corroborated_data(tmp_path):
    root = tmp_path / "book"
    state_file = save(root / ".webnovel/state.json", {"protagonist_state": {"name": "阿桥"}})
    writer = StateProjectionWriter(root)
    for n in (1, 2):
        payload = commit(n)
        fields = payload["extraction_result"]
        fields["entity_deltas"] = [{"entity_id": "qiao", "payload": {"is_protagonist": True}}] if n == 1 else []
        fields["state_deltas"] = [{"entity_id": "qiao", "field": "location.current", "new": f"门{n}"}]
        save(root / f".story-system/commits/chapter_{n:03d}.commit.json", payload)
        writer.apply(payload)
    data = read(state_file)
    assert data["protagonist_state"]["location"]["current"] == "门2"
    assert data["protagonist_state"].pop("entity_id") == "qiao"
    data["protagonist_state"]["location"]["current"] = "门1"
    save(state_file, data)
    assert _book_checks(root, 2, deep=True)[0]["id"] == "book.protagonist"
    assert repair(root, backup=tmp_path / "p.zip")["protagonist_fields"] == ["location.current", "entity_id"]
    assert read(state_file)["protagonist_state"]["location"]["current"] == "门2"
    assert repair(root)["paths"] == []
    data["entity_state"]["qiao"]["location"]["current"] = "未知"
    assert writer.reconcile_protagonist(data) == ["entity_id"]
    assert data["protagonist_state"]["location"]["current"] == "门1"
