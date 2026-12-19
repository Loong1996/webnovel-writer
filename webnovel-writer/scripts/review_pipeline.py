#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Step 3 审查结果处理。

读取 reviewer agent 的原始输出 JSON，解析为 ReviewResult，
生成 metrics 用于 index.db 沉淀。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

from runtime_compat import enable_windows_utf8_stdio


def _ensure_scripts_path() -> None:
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))


_ensure_scripts_path()

from data_modules.chapter_commit_schema import review_matches_chapter
from chapter_paths import find_chapter_file
from data_modules.run_ledger import manuscript_hash, record_write_step
from data_modules.review_author_view import render_review_author_view
from data_modules.review_schema import append_ai_flavor_anti_patterns, parse_review_output


def _resolve_report_path(project_root: Path, report_file: str) -> Path:
    root = project_root.expanduser().resolve()
    report_path = Path(report_file).expanduser()
    if not report_path.is_absolute():
        report_path = root / report_path
    report_path = report_path.resolve()
    try:
        report_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("report-file 必须位于 project_root 目录内") from exc
    return report_path


def _format_issue(issue: Dict[str, Any], index: int) -> List[str]:
    description = str(issue.get("description") or "未填写问题描述")
    severity = str(issue.get("severity") or "medium")
    category = str(issue.get("category") or "other")
    location = str(issue.get("location") or "未标注位置")
    evidence = str(issue.get("evidence") or "未提供证据")
    fix_hint = str(issue.get("fix_hint") or "未提供修复方向")
    blocking = "是" if issue.get("blocking") else "否"

    return [
        f"{index}. **{description}**",
        f"   - 严重级别：{severity}",
        f"   - 分类：{category}",
        f"   - 位置：{location}",
        f"   - 阻断：{blocking}",
        f"   - 证据：{evidence}",
        f"   - 修复方向：{fix_hint}",
    ]


def render_review_report(payload: Dict[str, Any]) -> str:
    result = payload["review_result"]
    metrics = payload["metrics"]
    issues = list(result.get("issues", []))
    blocking_issues = [issue for issue in issues if issue.get("blocking")]
    non_blocking_issues = [issue for issue in issues if not issue.get("blocking")]
    severity_counts = metrics.get("severity_counts", {})

    lines: List[str] = [
        f"# 第{payload['chapter']}章审查报告",
        "",
        render_review_author_view(payload).rstrip(),
        "",
        "## 总览",
        "",
        f"- 问题数：{result.get('issues_count', 0)}",
        f"- 阻断数：{result.get('blocking_count', 0)}",
        f"- 结论：{'需修复后重审' if result.get('has_blocking') else '无阻断问题'}",
    ]
    summary = str(result.get("summary") or "").strip()
    if summary:
        lines.append(f"- 摘要：{summary}")
    if severity_counts:
        ordered = [
            f"{level}={severity_counts.get(level, 0)}"
            for level in ("critical", "high", "medium", "low")
        ]
        lines.append(f"- 严重级别统计：{', '.join(ordered)}")

    if result.get("dimension_results"):
        lines.extend(["", "## 逐项审查", ""])
        for item in result["dimension_results"]:
            lines.append(f"- {item['dimension']}：{item['conclusion']}")

    lines.extend(["", "## 阻断问题", ""])
    if blocking_issues:
        for index, issue in enumerate(blocking_issues, start=1):
            lines.extend(_format_issue(issue, index))
            lines.append("")
    else:
        lines.append("无。")
        lines.append("")

    lines.extend(["## 其他问题", ""])
    if non_blocking_issues:
        for index, issue in enumerate(non_blocking_issues, start=1):
            lines.extend(_format_issue(issue, index))
            lines.append("")
    else:
        lines.append("无。")
        lines.append("")

    lines.extend(["## 修复方向", ""])
    if issues:
        ordered_issues = [*blocking_issues, *non_blocking_issues]
        for index, issue in enumerate(ordered_issues, start=1):
            description = str(issue.get("description") or "未填写问题描述")
            fix_hint = str(issue.get("fix_hint") or "未提供修复方向")
            lines.append(f"{index}. {description}：{fix_hint}")
    else:
        lines.append("暂无需要修复的问题。")

    return "\n".join(lines).rstrip() + "\n"


def write_review_report(project_root: Path, report_file: str, payload: Dict[str, Any]) -> Path:
    report_path = _resolve_report_path(project_root, report_file)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_review_report(payload), encoding="utf-8")
    return report_path


def _build_review_metrics_record(metrics: Dict[str, Any]):
    from data_modules.index_manager import ReviewMetrics

    return ReviewMetrics(
        start_chapter=int(metrics["start_chapter"]),
        end_chapter=int(metrics["end_chapter"]),
        overall_score=float(metrics.get("overall_score", 0.0)),
        dimension_scores=dict(metrics.get("dimension_scores", {})),
        severity_counts=dict(metrics.get("severity_counts", {})),
        critical_issues=list(metrics.get("critical_issues", [])),
        report_file=str(metrics.get("report_file", "")),
        notes=str(metrics.get("notes", "")),
    )


def build_review_artifacts(
    project_root: Path,
    chapter: int,
    review_results_path: Path,
    report_file: str = "",
    review_mode: str | None = None,
) -> Dict[str, Any]:
    raw = json.loads(review_results_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not review_matches_chapter(raw, chapter):
        raise ValueError(f"review_result.chapter does not match chapter {chapter}")
    issues = raw.get("issues")
    if not isinstance(issues, list) or not all(isinstance(item, dict) for item in issues):
        raise ValueError("review_result.issues must be a list of objects")
    dimensions = raw.get("dimension_results")
    if not review_mode and raw.get("review_mode") in ("default", "fast"):
        review_mode = raw["review_mode"]
    text = find_chapter_file(project_root, chapter)
    if text and ((project_root / "设定集" / "创作方向.json").is_file()
                 or (project_root / ".webnovel" / "revision.json").is_file()):
        review_mode = review_mode or "default"
    if text and raw.get("manuscript_sha256") and raw["manuscript_sha256"] != manuscript_hash(text):
        raise ValueError("不能用旧审稿结果覆盖正文变更，请重新核对。")
    if review_mode or "dimension_results" in raw:
        if not isinstance(dimensions, list) or not dimensions or any(
            not isinstance(row, dict) or not isinstance(row.get("dimension"), str)
            or not row["dimension"].strip() or not isinstance(row.get("conclusion"), str)
            or not row["conclusion"].strip() for row in dimensions
        ):
            raise ValueError("invalid dimension_results")
        fast = {"setting", "timeline", "continuity"}
        full = fast | {"character", "logic"}
        allowed = {"fast": [fast], "default": [full], None: [fast, full]}[review_mode]
        actual = {row["dimension"] for row in dimensions}
        if len(dimensions) != len(actual) or actual not in allowed:
            raise ValueError("dimension_results must cover each required reviewer dimension exactly once")
        if review_mode:
            if "chapter" not in raw or not str(raw.get("summary") or "").strip():
                raise ValueError("reviewer must include chapter and summary")
            for item in issues:
                if (item.get("category") not in actual or item.get("severity") not in ("critical", "high", "medium", "low")
                        or not isinstance(item.get("blocking"), bool)
                        or not all(isinstance(item.get(key), str) and item[key].strip()
                                   for key in ("location", "description", "evidence", "fix_hint"))):
                    raise ValueError("incomplete reviewer issue")
            for row in dimensions:
                has_issue = any(issue["category"] == row["dimension"] for issue in issues)
                if has_issue == (row["conclusion"].strip() == "pass"):
                    raise ValueError("reviewer conclusion contradicts issues")
    result = parse_review_output(chapter=chapter, raw=raw)
    if review_mode:
        for key in ("issues_count", "blocking_count", "has_blocking"):
            value = getattr(result, key)
            if type(raw.get(key)) is not type(value) or raw[key] != value:
                raise ValueError(f"reviewer {key} contradicts issues")
    anti_patterns_added = append_ai_flavor_anti_patterns(project_root, result)
    metrics = result.to_metrics_dict(report_file=report_file)
    normalized_review = result.to_dict()
    if dimensions is not None:
        normalized_review["dimension_results"] = dimensions
    if text:
        normalized_review["manuscript_sha256"] = manuscript_hash(text)
    if review_mode:
        normalized_review["review_mode"] = review_mode
    review_results_path.parent.mkdir(parents=True, exist_ok=True)
    review_results_path.write_text(
        json.dumps(normalized_review, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "chapter": chapter,
        "review_result": normalized_review,
        "metrics": metrics,
        "anti_patterns_added": anti_patterns_added,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Review pipeline v6")
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--chapter", type=int, required=True)
    parser.add_argument("--review-results", required=True)
    parser.add_argument("--review-mode", choices=["default", "fast"])
    parser.add_argument("--metrics-out", default="")
    parser.add_argument("--report-file", default="")
    parser.add_argument("--save-metrics", action="store_true",
                        help="直接写入 index.db，省去单独调用 save-review-metrics")

    args = parser.parse_args()
    started = time.monotonic()
    project_root = Path(args.project_root)
    review_results_path = Path(args.review_results)

    payload = build_review_artifacts(
        project_root=project_root,
        chapter=args.chapter,
        review_results_path=review_results_path,
        report_file=args.report_file,
        review_mode=args.review_mode,
    )

    if args.metrics_out:
        out_path = Path(args.metrics_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload["metrics"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    if args.report_file:
        write_review_report(
            project_root=project_root,
            report_file=args.report_file,
            payload=payload,
        )

    if args.save_metrics:
        from data_modules.config import DataModulesConfig
        from data_modules.index_manager import IndexManager
        config = DataModulesConfig.from_project_root(project_root)
        manager = IndexManager(config)
        manager.save_review_metrics(_build_review_metrics_record(payload["metrics"]))

    from data_modules.run_ledger import _commit_status, load_ledger
    text = find_chapter_file(project_root, args.chapter)
    if text and _commit_status(project_root, args.chapter) != "accepted":
        mode = payload["review_result"].get("review_mode", "default")
        steps = load_ledger(project_root)["write"].get(f"chapter_{args.chapter:03d}", {}).get("steps", {})
        if "draft" not in steps:
            record_write_step(project_root, chapter=args.chapter, step="draft", mode=mode, status="completed",
                              outputs={"chapter_file": text}, auto_handled=["审稿时核对现有正文"])
        record_write_step(project_root, chapter=args.chapter, step="review", mode=mode, status="completed",
                          inputs={"chapter_file": text}, outputs={"review_result": review_results_path},
                          problems=["审查有阻断项"] if payload["review_result"]["blocking_count"] else [],
                          duration_ms=round(1000 * (time.monotonic() - started)))

    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if sys.platform == "win32":
        enable_windows_utf8_stdio()
    main()
