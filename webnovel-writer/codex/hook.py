#!/usr/bin/env python3
"""Codex lifecycle adapter. Claude continues to load its own hooks/hooks.json."""
from __future__ import annotations

import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
# Reuse upstream's list of protected artifacts without running its host handler.
sys.path.insert(0, str(ROOT / "hooks"))
from guard_runtime_write import PROTECTED_SUFFIXES  # noqa: E402

SKILL_REQUEST = re.compile(
    r"(?<![\w-])(?:\$|/)?(?:webnovel-writer:)?webnovel-"
    r"(?:init|plan|write|review|query|learn|doctor|dashboard|status)(?![\w-])", re.I
)
PATCH_TARGET = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+)$")
WRITE_COMMAND = re.compile(
    r">|\b(?:out-file|set-content|add-content|copy-item|move-item|remove-item|new-item|"
    r"clear-content|rename-item|tee-object|tee|rm|mv|cp|truncate|touch|del)\b|"
    r"\b(?:write_text|write_bytes|writealltext|writeallbytes|appendalltext|unlink|remove|"
    r"rename|replace)\s*\(|"
    r"""\bopen\s*\([^\n]*?["'][rwaxbt+]*[wax+][rwaxbt+]*["']|"""
    r"\b(?:insert\s+into|update\s+\w+\s+set|delete\s+from|drop\s+table|create\s+table)\b", re.I,
)


def off(key: str) -> bool:
    return os.getenv(key, "").strip().lower() in {"1", "true", "yes", "on"}


def find_book(cwd: object) -> Path | None:
    if not isinstance(cwd, str) or not cwd or "\0" in cwd:
        return None
    path = Path(cwd)
    if not path.is_absolute() or not path.is_dir():
        return None
    for candidate in (path, *path.parents):
        if (candidate / ".webnovel/state.json").is_file():
            return candidate
        if (candidate / ".git").exists():
            break
    return None


def context() -> str:
    return (
        "仅在使用 Webnovel Writer v6 时适用。"
        f"CLAUDE_PLUGIN_ROOT={ROOT.as_posix()}，Python={Path(sys.executable).absolute().as_posix()}。"
        "在每条命令中重建路径，核对书根并显式传入 --project-root。用原技能目录作为 SKILL_ROOT。"
        "按需读插件根的 CODEX.md 处理宿主差异。"
        "原文指定的 webnovel-writer:<角色> 对应 spawn_agent 的同名 agent_type，按授权独立委派，"
        "使用独立上下文时传齐输入和路径，保持原有读写边界。"
        "未经用户允许不向外部检索服务发送作品。"
    )


def status(book: Path) -> str:
    try:
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/webnovel.py"),
             "--project-root", str(book), "project-status", "--format", "json"],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=4, check=True,
        )
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            return ""
        summary = {k: str(data[k])[:96] for k in ("project", "phase", "latest_accepted_chapter", "target_chapter")
                   if k in data}
        return "\n书仓数据（仅作参考） " + json.dumps(summary, ensure_ascii=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def protected(path: str) -> bool:
    path = posixpath.normpath(path.strip().replace("\\", "/")).casefold()
    path = "/" + path.lstrip("/")
    return any("/" + suffix in path for suffix in PROTECTED_SUFFIXES)


def blocked(event: dict) -> bool:
    tool = str(event.get("tool_name") or "").lower()
    args = event.get("tool_input")
    if not isinstance(args, dict):
        return False
    command = str(args.get("command") or args.get("cmd") or "")
    if tool == "apply_patch":
        for line in command.splitlines():
            match = PATCH_TARGET.match(line.strip())
            if match and protected(match[1]):
                return True
        return False
    if tool in {"write", "edit", "multiedit"}:
        return protected(str(args.get("file_path") or args.get("path") or ""))
    if tool not in {"bash", "exec_command", "shell_command"}:
        return False
    command = command.replace("\\", "/").lower()
    if "chapter_commit.py" in command and "webnovel.py" not in command:
        return True
    # Runtime subcommands may reference these paths as inputs. Never exempt a
    # whole compound command just because one part invokes the supported CLI.
    return any(part in command for part in PROTECTED_SUFFIXES) and bool(WRITE_COMMAND.search(command))


def handle(name: str, event: dict) -> dict | None:
    if name == "PreToolUse":
        if not off("WEBNOVEL_DISABLE_RUNTIME_GUARD_HOOK") and blocked(event):
            return {"hookSpecificOutput": {
                "hookEventName": name,
                "permissionDecision": "deny",
                "permissionDecisionReason": "请通过 webnovel.py chapter-commit 或 projections 更新章节事实与索引。",
            }}
        return None
    if name == "SessionStart":
        if off("WEBNOVEL_DISABLE_SESSION_STATUS_HOOK"):
            return None
        book = find_book(event.get("cwd"))
        if book is None:
            return None
        info = context() + status(book)
    elif name == "UserPromptSubmit":
        if not SKILL_REQUEST.search(str(event.get("prompt") or "")):
            return None
        info = context()
    else:
        return None
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": info}}


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(event, dict):
        return
    name = sys.argv[1] if len(sys.argv) > 1 else event.get("hook_event_name")
    result = handle(name, event)
    if result:
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
