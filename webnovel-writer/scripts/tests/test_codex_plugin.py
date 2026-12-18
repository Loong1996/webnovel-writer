"""Codex packaging, hook payloads and the v6 book lifecycle, without network access."""
import json
import os
import re
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT.parent


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_codex_marketplace_and_shared_workflows():
    market = read_json(REPO / ".agents/plugins/marketplace.json")
    plugin, = market["plugins"]
    assert (REPO / plugin["source"]["path"]).resolve() == ROOT
    manifest = read_json(ROOT / ".codex-plugin/plugin.json")
    claude = read_json(ROOT / ".claude-plugin/plugin.json")
    assert manifest["name"] == plugin["name"] == claude["name"]
    assert manifest["version"] == claude["version"]
    assert manifest["skills"] == ["./skills/", "./codex-skills/webnovel-status/"]
    shared = {s.parent.name for s in (ROOT / "skills").glob("*/SKILL.md")}
    assert shared == {"webnovel-" + name for name in (
        "dashboard", "doctor", "init", "learn", "plan", "query", "review", "write"
    )}
    assert {p.parent.name for p in (ROOT / "codex-skills").rglob("SKILL.md")} == {"webnovel-status"}
    assert (ROOT / "CODEX.md").is_file()
    entries = [p for directory in manifest["skills"] for p in (ROOT / directory).rglob("SKILL.md")]
    assert len(entries) == len(shared) + 1
    for path in entries:
        name = path.parent.name
        assert f"name: {name}\n" in path.read_text(encoding="utf-8")
        if name in shared:
            assert path.samefile(ROOT / "skills" / name / "SKILL.md")
    assert manifest["hooks"] == "./codex/hooks.json"
    assert read_json(ROOT / "hooks/hooks.json") != read_json(ROOT / manifest["hooks"])


def run_hook(event, payload, cwd):
    manifest = read_json(ROOT / ".codex-plugin/plugin.json")
    rule, = read_json(ROOT / manifest["hooks"])["hooks"][event]
    if event == "PreToolUse":
        assert re.fullmatch(rule["matcher"], payload["tool_name"])
    hook, = rule["hooks"]
    env = dict(os.environ, PLUGIN_ROOT=str(ROOT))
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
    for var in ("WEBNOVEL_DISABLE_RUNTIME_GUARD_HOOK", "WEBNOVEL_DISABLE_SESSION_STATUS_HOOK"):
        env.pop(var, None)
    return subprocess.run(
        hook["command"], shell=True, env=env, cwd=cwd,
        input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=12,
    )


@pytest.mark.parametrize("change", [
    "*** Add File: .story-system/commits/new.json\n+{}",
    "*** Update File: .webnovel/memory_scratchpad.json\n@@\n-{}\n+[]",
    r"*** Delete File: D:\书 甲\.webnovel\index.db",
    "*** Update File: 正文/旧.md\n*** Move to: .webnovel/vectors.db",
    "*** Add File: 正文/新.md\n+ok\n*** Delete File: .webnovel/./projection_log.jsonl",
])
def test_codex_protects_patch_targets(tmp_path, change):
    patch = f"*** Begin Patch\n{change}\n*** End Patch"
    result = run_hook("PreToolUse", {"tool_name": "apply_patch", "tool_input": {"command": patch}}, tmp_path)
    assert_denied(result)


@pytest.mark.parametrize("tool,command", [
    ("apply_patch", "*** Begin Patch\n*** Add File: 正文/卷一.md\n+.webnovel/index.db\n*** End Patch"),
    ("apply_patch", "*** Begin Patch\n*** Update File: .webnovel/state.json\n@@\n-{}\n+{}\n*** End Patch"),
    ("Bash", 'python -X utf8 "scripts/webnovel.py" projections retry --chapter 3'),
    ("Bash", 'Get-Item -LiteralPath ".webnovel/index.db"'),
    ("Bash", "python -c \"print(open('.webnovel/projection_log.jsonl', 'r').read())\""),
    ("Bash", "python -c \"sqlite3.connect('file:.webnovel/index.db?mode=ro', uri=True)\""),
])
def test_codex_allows_prose_and_runtime(tmp_path, tool, command):
    result = run_hook("PreToolUse", {"tool_name": tool, "tool_input": {"command": command}}, tmp_path)
    assert result.returncode == 0, result.stderr
    assert not result.stdout


@pytest.mark.parametrize("command", [
    "echo data > .webnovel/index.db",
    "python -c \"open('.webnovel/index.db','wb').write(b'')\"",
    "sqlite3 .webnovel/index.db 'DELETE FROM entities'",
    "Set-Content -LiteralPath '.webnovel/memory_scratchpad.json' -Value '{}'",
    "python scripts/webnovel.py projections retry --chapter 1 && rm .webnovel/index.db",
    "python -c \"from pathlib import Path; Path('.webnovel/index.db').write_bytes(b'')\"",
])
def test_codex_blocks_direct_shell_writes(tmp_path, command):
    result = run_hook("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": command}}, tmp_path)
    assert_denied(result)


def assert_denied(result):
    assert result.returncode == 0, result.stderr
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert "chapter-commit" in decision["permissionDecisionReason"]


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    project = tmp_path / "风起 西楼"
    (project / ".webnovel").mkdir(parents=True)
    (project / "正文").mkdir()
    (project / ".webnovel/state.json").write_text(
        json.dumps({"project_info": {"title": "西楼"}, "progress": {"current_chapter": 0}}),
        encoding="utf-8",
    )
    return project


def test_session_start_uses_codex_cwd_and_ignores_other_workspaces(book, tmp_path):
    result = run_hook("SessionStart", {"cwd": str(book / "正文")}, tmp_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["hookSpecificOutput"]
    assert data["hookEventName"] == "SessionStart"
    assert "西楼" in data["additionalContext"]
    assert ROOT.as_posix() in data["additionalContext"]
    assert "agent_type" in data["additionalContext"]
    # Do not infer an active book just because a workspace contains a single child book.
    assert not run_hook("SessionStart", {"cwd": str(tmp_path)}, book).stdout
    nested = book / "正文"
    (nested / ".git").mkdir()
    assert not run_hook("SessionStart", {"cwd": str(nested)}, tmp_path).stdout


@pytest.fixture
def invoke(book, monkeypatch, capsys):
    """Run the same book through both the host CLI and its standalone module."""
    from data_modules import webnovel

    def call(*args, module=webnovel, code=0):
        monkeypatch.setattr(sys, "argv", [module.__name__, "--project-root", str(book), *args])
        try:
            module.main()
        except SystemExit as exc:
            assert exc.code == code
        else:
            assert code == 0
        return capsys.readouterr()

    return call


@pytest.mark.parametrize("args,code,marker", [
    (["project-status", "--format", "summary"], 0, "西楼"),
    (["doctor", "--deep", "--format", "text"], 1, "blocking:"),
    (["write-gate", "--stage", "prewrite", "--chapter", "1", "--format", "text"], 1, "ERROR write-gate prewrite"),
    (["write-gate", "--stage", "postcommit", "--chapter", "1", "--format", "text"], 1, "ERROR write-gate postcommit"),
    (["projections", "retry", "--chapter", "1", "--format", "text"], 1, "ERROR projections retry"),
    (["projections", "replay", "--from-chapter", "1", "--to-chapter", "2", "--format", "text"], 1, "ERROR projections replay"),
])
def test_incomplete_book_diagnostics(book, invoke, args, code, marker):
    assert marker in invoke(*args, code=code).out
    assert not list(book.rglob("*.commit.json"))


def test_resume_after_user_edits_draft(book, invoke):
    from data_modules import run_ledger

    draft = book / "正文" / "第0001章-风.md"
    draft.write_text("风起", encoding="utf-8")
    step = ["record-write-step", "--chapter", "1", "--step", "draft", "--status", "completed",
            "--outputs-json", json.dumps({"chapter_file": str(draft)}, ensure_ascii=False)]
    assert json.loads(invoke("run-ledger", *step).out)["step"] == "draft"
    resume = ["write-resume", "--chapter", "1"]
    assert json.loads(invoke(*resume, module=run_ledger).out)["resume_from"] == "review"

    draft.write_text("作者改稿", encoding="utf-8")
    plan = invoke("run-ledger", *resume, "--format", "text").out
    assert "chapter_file_changed" in plan
    assert "needs_user_confirmation" in plan
    assert draft.read_text(encoding="utf-8") == "作者改稿"
    assert "draft: completed" in invoke(*step, "--format", "text", module=run_ledger).out
    assert not json.loads(invoke("run-ledger", *resume).out)["needs_user_confirmation"]


@pytest.mark.parametrize("flag,bad", [
    ("--inputs-json", "{"),
    ("--outputs-json", "[]"),
    ("--problems-json", "{}"),
    ("--auto-handled-json", "invalid"),
])
def test_invalid_ledger_args_do_not_create_a_checkpoint(book, invoke, monkeypatch, flag, bad):
    from data_modules import run_ledger

    step = ["record-write-step", "--chapter", "2", "--step", "review", "--status", "completed", flag, bad]
    assert "JSON" in invoke("run-ledger", *step, code=2).err
    monkeypatch.setattr(sys, "argv", ["run_ledger", "--project-root", str(book), *step])
    with pytest.raises(SystemExit, match="JSON"):
        run_ledger.main()
    assert not list(book.rglob("*ledger*.json"))


def test_run_log_redacts_diagnostics(book, invoke):
    from data_modules import run_logger

    args = ["--event", "write", "--payload-json", json.dumps({"items": [{"api_key": "dummy-value"}, 2]})]
    path = Path(invoke("run-log", *args, "--format", "text").out.strip())
    assert path.is_relative_to(book)
    record = json.loads(invoke(*args, "--append", module=run_logger).out)
    assert record["record"]["payload"]["items"][0]["api_key"] == "<redacted>"
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
    assert "dummy-value" not in path.read_text(encoding="utf-8")
    for invalid in ["[", "[]"]:
        assert "JSON" in invoke("run-log", "--event", "write", "--payload-json", invalid, code=2).err
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_diagnostics_agree_after_host_switch(invoke):
    from data_modules import doctor, project_status, projections

    status = json.loads(invoke("--format", "json", module=project_status).out)
    assert status["project"] == "西楼"
    assert status["next_action"] in invoke("project-status").out
    report = json.loads(invoke("--deep", "--format", "json", module=doctor, code=1).out)
    assert report["blocking_count"] > 0
    for args in (["retry", "--chapter", "1"], ["replay", "--from-chapter", "2", "--to-chapter", "1"]):
        old = json.loads(invoke(*args, module=projections, code=1).out)
        assert old == json.loads(invoke("projections", *args, code=1).out)
        assert old["error"] in ("missing_commit", "invalid_chapter_range")


@pytest.mark.parametrize("prompt", [
    "$webnovel-writer:webnovel-init 新建一本书",
    "按 /webnovel-plan 规划第一卷",
    "用 webnovel-write 写开头",
])
def test_explicit_skill_in_empty_workspace_receives_codex_mapping(tmp_path, prompt):
    result = run_hook("UserPromptSubmit", {"cwd": str(tmp_path), "prompt": prompt}, tmp_path)
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit"
    assert ROOT.as_posix() in output["additionalContext"]
    assert prompt not in output["additionalContext"]


def test_prompt_hook_does_not_echo_or_attach_to_unrelated_work(book):
    for prompt in ("普通脚本测试", "webnovel-write-back", "something-webnovel-review"):
        result = run_hook("UserPromptSubmit", {"cwd": str(book), "prompt": prompt}, book)
        assert result.returncode == 0 and not result.stdout and not result.stderr


@pytest.mark.parametrize("tool,argument", [
    ("exec_command", {"cmd": "Remove-Item .webnovel/vectors.db"}),
    ("Write", {"file_path": ".webnovel/index.db"}),
    ("Edit", {"path": ".story-system/commits/chapter_010.commit.json"}),
])
def test_guard_covers_other_adapter_shapes(tmp_path, tool, argument):
    assert_denied(run_hook("PreToolUse", {"tool_name": tool, "tool_input": argument}, tmp_path))


def agents_cli(directory, *args, code=0):
    result = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(ROOT / "codex/install_agents.py"),
         "--agents-dir", str(directory), *args],
        text=True, capture_output=True, encoding="utf-8", timeout=12,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return result


def test_codex_agent_install_preserves_the_four_role_bodies_and_is_idempotent(tmp_path):
    directory = tmp_path / "测试角色 with spaces"
    agents_cli(directory, "--check", code=1)
    assert not directory.exists()
    agents_cli(directory)
    roles = {"context-agent", "data-agent", "deconstruction-agent", "reviewer"}
    original = {p.name: p.read_bytes() for p in directory.iterdir()}
    assert len(original) == len(roles)
    for role in roles:
        content = original[f"webnovel-writer-{role}.toml"].decode("utf-8")
        if sys.version_info >= (3, 11):
            import tomllib
            config = tomllib.loads(content)
        else:
            config = {k: json.loads(v) for k, v in
                      (line.split(" = ", 1) for line in content.splitlines() if " = " in line)}
        assert config["name"] == f"webnovel-writer:{role}"
        assert set(config) == {"name", "description", "developer_instructions"}
        body = (ROOT / "agents" / (role + ".md")).read_text(encoding="utf-8").split("\n---\n", 1)[1].strip()
        assert config["developer_instructions"].endswith(body + "\n")
        assert ROOT.as_posix() in config["developer_instructions"]
    assert "0 updated" in agents_cli(directory, "--check").stdout
    assert "0 updated" in agents_cli(directory).stdout
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == original


def test_codex_agent_install_does_not_overwrite_local_files(tmp_path):
    target = tmp_path / "webnovel-writer-reviewer.toml"
    target.write_text("# maintained by the user\n", encoding="utf-8")
    agents_cli(tmp_path, code=2)
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_text(encoding="utf-8") == "# maintained by the user\n"
    directory = tmp_path / "generated"
    agents_cli(directory)
    modified = directory / target.name
    with modified.open("a", encoding="utf-8") as f:
        f.write("# local edits\n")
    agents_cli(directory, "--check", code=2)
    agents_cli(directory, code=2)
    assert modified.read_text(encoding="utf-8").endswith("# local edits\n")
