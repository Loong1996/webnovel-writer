---
name: webnovel-dashboard
description: 启动和检查 Webnovel Writer v6 本地只读面板，浏览章节、人物图谱、伏笔和节奏。
---

读取[Codex 执行约定](../../CODEX.md)，按其中的规则映射宿主工具和角色。读取[原版流程](../../skills/webnovel-dashboard/SKILL.md)，按当前用户的参数执行。原版流程中的相对引用以 `skills/webnovel-dashboard/` 为基准。

验收时查询本地的 `/api/project/info` 与 `/api/story-runtime/health`。v6.2.1 的预检命令是 `webnovel.py --project-root "<书根>" preflight`，跳过原文中不存在的 HTTP 路径 `/api/preflight`。新书没有 index.db 时，章节和人物接口可能返回 404；报告实际状态，不为展示数据而写入书仓。
