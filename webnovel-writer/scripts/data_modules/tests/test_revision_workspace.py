import json
import shutil
import subprocess

import pytest

from chapter_paths import find_chapter_file
from data_modules.chapter_commit_service import ChapterCommitService
from data_modules.config import DataModulesConfig
from data_modules.projections import retry_projection
from data_modules.run_ledger import build_write_resume_plan, load_ledger, record_write_step
from data_modules.story_contracts import write_json
from revision import prepare, stage_draft, verify


def git(root, *args):
    if not shutil.which("git"):
        pytest.skip("needs git")
    subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=test@local.invalid", *args],
                   cwd=root, capture_output=True, check=True)


def book(root):
    root.mkdir()
    for item in (".webnovel", "正文", "大纲", "设定集"):
        (root / item).mkdir()
    write_json(root / ".webnovel/state.json", {
        "project_info": {"title": "小桥", "genre": "都市"},
        "progress": {"current_chapter": 0, "total_words": 0},
    })
    (root / "大纲/第1章.md").write_text("目标：收钱", encoding="utf-8")
    (root / ".env").write_text("DO_NOT_COPY=mock", encoding="utf-8")
    git(root, "init")
    git(root, "add", ".webnovel", "大纲")
    git(root, "commit", "-m", "Planning")
    for n in (1, 2, 3):
        (root / f"正文/第{n:04d}章.md").write_text(f"原稿{n}", encoding="utf-8")
        payload = {"meta": {"status": "accepted", "chapter": n},
                   "summary_text": f"老摘要{n}", "accepted_events": [],
                   "projection_status": dict.fromkeys(["state", "index", "summary", "memory", "vector"], "done")}
        ChapterCommitService(root).persist_commit(payload)
        git(root, "add", "正文", ".story-system")
        git(root, "commit", "-m", str(n))
        git(root, "tag", f"ch{n:04d}")
    return root


def test_revision_requires_clean_seed_new_space_and_original_backups(tmp_path, monkeypatch):
    src = book(tmp_path / "source")
    out = tmp_path / "rebuild"
    with pytest.raises(ValueError, match="之外"):
        prepare(src, src / "unsafe", 1)
    with pytest.raises(ValueError, match="连续"):
        prepare(src, out, 5)
    with pytest.raises(ValueError, match="未启用"):
        prepare(src, out, 1, with_bailian=True)
    with pytest.raises(ValueError, match="零章|同一本书"):
        prepare(src, out, 1, src / ".story-system/commits/chapter_001.commit.json")
    assert not out.exists()
    assert prepare(src, out, 1)["rebuild"] == [1, 2, 3]
    assert DataModulesConfig.from_project_root(out).bm25_only
    assert not (out / ".env").exists() and not (out / ".story-system/commits").exists()
    draft = tmp_path / "draft.md"
    draft.write_text("修订一", encoding="utf-8")
    with pytest.raises(ValueError, match="写前"):
        stage_draft(out, 1, draft)
    monkeypatch.setattr("revision.run_prewrite_gate", lambda *args: {"ok": True})
    with pytest.raises(ValueError, match="顺序"):
        stage_draft(out, 2, draft)
    with pytest.raises(ValueError, match="仅适用于"):
        stage_draft(src, 1, draft)
    assert stage_draft(out, 1, draft)["status"] == "pending_review"
    assert build_write_resume_plan(out, chapter=1)["resume_from"] == "review"
    with pytest.raises(ValueError, match="禁止覆盖"):
        stage_draft(out, 1, draft)
    result = verify(out, src)
    assert result["pending"] == [1, 2, 3] and not result["ready_for_author"] and result["changed"] == [1]
    assert find_chapter_file(src, 1).read_text(encoding="utf-8") == "原稿1"
    find_chapter_file(src, 1).write_text("老稿也改了", encoding="utf-8")
    with pytest.raises(ValueError, match="已变化"):
        verify(out, src)
    with pytest.raises(ValueError, match="未核验"):
        prepare(src, tmp_path / "unsafe", 1)


def test_rebuild_only_retains_chapters_before_revision(tmp_path):
    src = book(tmp_path / "source")
    out = tmp_path / "rebuild"
    (src / ".webnovel/index.db").write_bytes(b"no copying")
    result = prepare(src, out, 2)
    assert result["kept"] == 1
    assert verify(out, src)["pending"] == [2, 3]
    assert (out / ".story-system/commits/chapter_001.commit.json").exists()
    assert not (out / ".story-system/commits/chapter_002.commit.json").exists()
    assert not find_chapter_file(out, 2)
    assert (out / ".webnovel/index.db").read_bytes() != b"no copying"
    assert (out / ".webnovel/summaries/ch0001.md").is_file()
    assert not (out / ".webnovel/summaries/ch0002.md").exists()


def test_retry_only_rebuilds_failed_vector_and_blocks_stale_text(tmp_path, monkeypatch):
    # Dashboard tests can reload data_modules. Patch the same lazy writer as the service.
    from data_modules.vector_projection_writer import VectorProjectionWriter
    import aiohttp
    async def no_network(*args, **kwargs):
        raise AssertionError("unexpected provider request in a simulated retry")
    monkeypatch.setattr(aiohttp.ClientSession, "_request", no_network)
    source = book(tmp_path / "source")
    service = ChapterCommitService(source)
    path = source / ".story-system/commits/chapter_003.commit.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["projection_status"]["vector"] = "failed:store_failed"
    service.persist_commit(payload)
    record_write_step(source, step="projection", chapter=3, status="failed")
    calls = []

    def store(*args):
        calls.append("vector")
        return len(args[-1])

    monkeypatch.setattr(VectorProjectionWriter, "_store_chunks", store)
    state = source / ".webnovel/state.json"
    initial = state.read_bytes()
    assert retry_projection(source, chapter=3)["ok"]
    assert calls == ["vector"] and initial == state.read_bytes()
    assert load_ledger(source)["write"]["chapter_003"]["steps"]["projection"]["status"] == "completed"
    assert retry_projection(source, chapter=3)["ok"] and calls == ["vector"]
    with pytest.raises(ValueError, match="不能被覆盖"):
        service.persist_commit({**payload, "summary_text": "试图改动老记录"})
