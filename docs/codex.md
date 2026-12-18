# 在 Codex / Orca 中使用 Webnovel Writer v6

此分支基于 lingfengQAQ/webnovel-writer 的 v6.2.1。Codex 与 Claude Code 共用同一套 Python 引擎、创作流程、角色文件、模板和书仓。已有 v6 书仓可直接打开，首次试用建议使用副本。DSH Scriptor v8 书仓格式不同，请分开管理。

## 安装

需要 Git、Python 3.10+ 和支持插件的 Codex。Windows 下已用 Python 3.12 和 Codex CLI 0.179.0 验证。下列命令在终端执行。只需选择一种市场来源。

### 从 GitHub 安装

```sh
codex plugin marketplace add Loong1996/webnovel-writer
codex plugin add webnovel-writer@webnovel-v6
```

### 从本地源码安装

```sh
git clone https://github.com/Loong1996/webnovel-writer.git
cd webnovel-writer
codex plugin marketplace add .
codex plugin add webnovel-writer@webnovel-v6
```

### 准备 Python 环境

插件安装不会执行 pip。请在运行 Codex 的 Python 环境安装依赖。使用 GitHub 安装时可运行以下命令。只使用核心功能时可省略第二行。

```sh
python -m pip install -r https://raw.githubusercontent.com/Loong1996/webnovel-writer/master/webnovel-writer/scripts/requirements.txt
python -m pip install -r https://raw.githubusercontent.com/Loong1996/webnovel-writer/master/webnovel-writer/dashboard/requirements.txt
```

本地源码安装可直接在仓库根执行 `python -m pip install -r requirements.txt`。推荐先建立虚拟环境，在同一环境启动 Codex。以下为 Windows PowerShell 示例。

```powershell
py -3.12 -m venv .venv
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m pip install -r requirements.txt
python -X utf8 -c "import sys, aiohttp, filelock, pydantic; print(sys.executable)"
```

Orca 中选 Codex 并新建会话，确认使用与安装时相同的用户目录、`CODEX_HOME` 和可执行的 `python`。图形界面可能不继承其他终端的虚拟环境。若插件不可见，先在对应环境检查 `codex plugin list`，再从 `$` 技能选择器查找。建议将源码和书稿放在不同目录。

## 开始写作

已有书稿时直接打开包含 `.webnovel/state.json` 的目录。新书从一个空书架目录开始。可使用完整技能名，或用自然语言描述目标。

| 技能 | 示例 |
|---|---|
| `$webnovel-writer:webnovel-init` | 构思一本渡船悬疑小说，先讨论三种核心冲突，确认后建书。 |
| `$webnovel-writer:webnovel-plan` | 规划第 1 卷和前三章的情节目标。 |
| `$webnovel-writer:webnovel-write` | 续写第 1 章，约 2500 字，执行完整审查和提交。 |
| `$webnovel-writer:webnovel-review` | 审查第 1 到 3 章，列出矛盾和证据。 |
| `$webnovel-writer:webnovel-query` | 第 2 章结束时，谁知道船票的来历？ |
| `$webnovel-writer:webnovel-learn` | 记住我已确认的偏好，章末避免总结式旁白。 |
| `$webnovel-writer:webnovel-status` | 查看当前进度和下一步建议。 |
| `$webnovel-writer:webnovel-doctor` | 深度检查书仓、依赖和索引。 |
| `$webnovel-writer:webnovel-dashboard` | 启动只读面板并返回本机地址。 |

## 运行边界

- [宿主适配说明](../webnovel-writer/CODEX.md)解释角色映射、路径、审稿和断点恢复。Codex 只在宿主允许且用户授权时委派任务。单会话模式会明确标注；若要求独立审稿而无法委派，流程停在该步骤。
- [Codex 钩子](../webnovel-writer/hooks/codex.json)使用 PATH 中的 `python`。请在 Codex CLI 的 `/hooks` 中审阅后决定是否信任。未信任时不会运行，切勿跳过技能中的显式检查。SessionStart 只在书仓及其子目录显示状态。PreToolUse 检查 `apply_patch` 的目标、移动目标及常见命令写入，减少误改提交和索引。它无法覆盖所有写入方式，请保留备份。
- `webnovel.py`、`write-gate`、`chapter-commit` 和 `projections` 仍是原有运行时。不要并发写同一书仓。已接受章节若投影失败，应先补投影。未写第一章的新书可能还没有索引库。
- 模型登录由当前 Codex 负责。Embedding 与 Rerank 沿用原版设置，可能向 ModelScope 或 Jina 发出外部请求。请先核对书仓 `.env`、环境变量、用户级配置和数据去向。缺少向量服务可能影响新内容的关键词召回。详见[原版说明](../README.md)。
- 此分支的 Codex 适配不要求 DSH、额外 OAuth 桥或全局代理。Dashboard 默认只监听 `127.0.0.1`，编辑和提交仍从创作流程发起。

## 开发验证

在仓库根运行 `python -m pytest`。聚焦 Codex 时可用 `python -m pytest -o addopts= -q webnovel-writer/scripts/tests/test_codex_plugin.py`。测试覆盖插件入口、书仓检查、补丁保护、投影错误、手改后的断点判断和日志脱敏。测试不会自动信任钩子或使用真实模型。
