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

## 注册独立角色

Codex 直接加载原版 `skills/`。角色文件通过单独的生成器安装，原版的 `agents/*.md` 仍是每个角色的唯一来源。生成器读取 4 份原始正文，补充 Codex 的路径、终端和输出边界。它只生成带 `webnovel-writer-` 前缀的 TOML，不更改全局模型、权限或钩子信任设置。

在实际运行 Codex 的环境中，使用安装了依赖的解释器，并指向**安装缓存**里的生成器。下面的示例用于 Windows PowerShell。若有自建虚拟环境，请将 `$python` 设成那个环境里的绝对路径。

```powershell
$codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$plugin = Join-Path $codexHome 'plugins/cache/webnovel-v6/webnovel-writer/6.2.1'
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
& $python -I -X utf8 "$plugin/codex/install_agents.py"
& $python -I -X utf8 "$plugin/codex/install_agents.py" --check
```

默认写入当前 Codex 用户目录的 `agents/`，同一环境下的书仓可共用。若只希望某一个受信任的项目加载角色，在两条命令上均追加 `--agents-dir "<项目根>/.codex/agents"`。升级插件或更换 Python 后重新运行。重复运行会核对并更新由生成器管理的角色，遇到同名文件冲突或手工改动时会停止。卸载插件后可单独移除这四个角色文件。

原版的 `webnovel-writer:context-agent`、`webnovel-writer:reviewer`、`webnovel-writer:data-agent` 和 `webnovel-writer:deconstruction-agent` 映射到 Codex 同名角色。主流程传入书根、章号、文件路径和任务要求。原版角色的读写边界通过角色指令和适用的钩子约束，运行权限仍继承宿主。参考 [Codex 子智能体文档](https://learn.chatgpt.com/docs/agent-configuration/subagents)。

## 钩子和工作区

Codex 插件单独声明 [codex/hooks.json](../webnovel-writer/codex/hooks.json)。`SessionStart` 只在书仓或其子目录补充状态，`UserPromptSubmit` 只对显式 Webnovel 技能名补充宿主路径，`PreToolUse` 检查补丁目标及常见的直接写入。钩子使用 PATH 中的 Python。Windows 图形界面如未继承虚拟环境，可在本地市场副本中将这三个命令的解释器替换为已配置的绝对路径，然后重新安装插件。不要向仓库提交个人路径。

在相同 Codex 环境使用 `/hooks` 查看并自行决定是否信任。未信任的钩子不会执行。手动检查不能省略，写入检查也无法覆盖任意脚本。详见 [Codex 钩子文档](https://learn.chatgpt.com/docs/hooks)。

无钩子时可在书架的 `AGENTS.md` 添加一条限定到小说任务的宿主说明，或在请求中指定先读插件根的 [CODEX.md](../webnovel-writer/CODEX.md)。以当前技能路径的上三级目录为插件根。新开会话后检查技能和角色是否加载。

## 可选的百炼检索

[百炼使用指南](bailian.md)说明按书启用 Qwen3.7、使用固定测试句验证连通性、隔离历史索引和恢复原有配置的方法。此扩展不改变默认服务商。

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

- 原版 8 个技能由插件清单直接注册。额外进度查询是唯一的 Codex 专属技能。不要把原版技能再装入个人技能目录，以免重复发现。
- 宿主没有注册某一角色时，可在支持独立委派的环境按角色文件执行。未实际独立审稿时必须说明，禁止伪造结果。
- `webnovel.py`、`write-gate`、`chapter-commit` 和 `projections` 仍是原有运行时。不要并发写同一书仓。已接受章节若投影失败，应先补投影。未写第一章的新书可能还没有索引库。
- 模型登录由当前 Codex 负责。Embedding 与 Rerank 沿用原版设置，可能向 ModelScope 或 Jina 发出外部请求。请先核对书仓 `.env`、环境变量、用户级配置和数据去向。缺少向量服务可能影响新内容的关键词召回。详见[原版说明](../README.md)。
- 此分支的 Codex 适配不要求 DSH、额外 OAuth 桥或全局代理。Dashboard 默认只监听 `127.0.0.1`，编辑和提交仍从创作流程发起。

## 开发验证

在仓库根运行 `python -m pytest`。聚焦 Codex 时可用 `python -m pytest -o addopts= -q webnovel-writer/scripts/tests/test_codex_plugin.py`。测试覆盖共享入口、四份角色正文与安装冲突、三类钩子、书仓检查、补丁保护、投影错误、手改后的断点判断和日志脱敏。测试不会自动信任钩子或使用真实模型。
