---
name: webnovel-status
description: 查看 v6 小说当前进度、上次有效提交和下一步建议，不改书稿。
---

读取[Codex 执行约定](../../CODEX.md)，按其中的规则映射宿主工具和角色。核对书根后执行 `python -X utf8 "<插件根>/scripts/webnovel.py" --project-root "<书根>" project-status --format summary`。报告书名、阶段、最近接受的章节和下一步。失败时说明具体原因，不初始化、不更新状态。
