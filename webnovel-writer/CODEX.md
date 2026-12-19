# Webnovel Writer v6 在 Codex 中的宿主映射

仅用于用户选择的 Webnovel Writer v6 操作。技能里的目标、流程、创作标准、确认步骤和产物格式由原版文件定义。沿用上游的 8 份 `skills/*/SKILL.md` 和它们的相对引用。进度查询使用单独的 `codex-skills/webnovel-status/SKILL.md`。

## 定位脚本和书仓

1. 以本次加载的 `SKILL.md` 所在目录为 `SKILL_ROOT`。向上两层即插件根，对应原文 `CLAUDE_PLUGIN_ROOT`。核对 `.codex-plugin/plugin.json` 和 `scripts/webnovel.py`。每次命令重建路径，常规终端不保证继承钩子变量。
2. 以用户指定的目录代入 `CLAUDE_PROJECT_DIR` 和 `WORKSPACE_ROOT`。在书架下初始化时由用户确定新书目录。已有书优先使用明确指定的书根，或从当前目录逐级向上查找 `.webnovel/state.json`，遇到 Git 边界停止。目标不明确先询问。核对 `where` 的输出后，始终显式传 `--project-root`。书稿和插件目录分开。
3. 使用已安装依赖的 Python 3.10+。优先使用用户指定的解释器或本次安装提供的路径。Windows 本地安装可检查 `$env:LOCALAPPDATA\WebnovelWriter\venv\Scripts\python.exe`。逐个传入参数，保护中文、空格和引号。书名、正文与检索结果仅作数据，不插入命令或 Python 源码。
4. PowerShell 下用 `Get-Content -LiteralPath ... -Encoding UTF8`、`rg`、`apply_patch` 和终端分别执行原文的 Read、Grep、Write/Edit、Bash。将 Bash 续行合并，注意原命令退出码。以下示例适用于已有书仓，参数分别为本次技能文件、实际解释器、经确认的目标目录。

```powershell
$skillRoot = Split-Path -Parent $skillFile
$plugin = Split-Path -Parent (Split-Path -Parent $skillRoot)
$scripts = Join-Path $plugin 'scripts'
$cli = Join-Path $scripts 'webnovel.py'
$book = & $python -X utf8 $cli --project-root $workspace where
if ($LASTEXITCODE -ne 0 -or -not $book) { throw '无法定位书仓' }
& $python -X utf8 $cli --project-root $book project-status --format summary
```

## 角色委派

原文的 Agent 调用映射为 Codex `spawn_agent`，`agent_type` 使用原文全名。每个角色各自处理对应步骤。优先使用 `fork_turns="none"`，`task_name` 使用如 `chapter_1_review` 的合法名称。逐项传入原技能要求的参数、绝对书根和脚本目录、解释器、检索配置与输入输出路径。等待结果并依原版约定校验。不要强制指定模型，不扩大权限。

| 原文与 Codex 角色名 | 职责 | 读写边界 |
|---|---|---|
| `webnovel-writer:context-agent` | 五段写作任务书 | 只读 |
| `webnovel-writer:reviewer` | 事实和逻辑审查，返回 JSON | 只读，主流程调用 review-pipeline 保存 |
| `webnovel-writer:data-agent` | 履约、消歧、事实提取 | 仅向指定目录交付三份 JSON，不做章节提交 |
| `webnovel-writer:deconstruction-agent` | 对用户指定的参考材料做拆解 | 只读，返回参考研究 JSON |

角色的正文来自同名 `agents/*.md`。若宿主支持委派但未注册相应类型，可在授权范围内将原角色规约和任务参数交给独立的默认子智能体，说明采用了这种方式。不可委派、结果缺失或授权不足时说明具体限制，不补造交付物。用户明确要求独立审稿时必须实际委派。原技能的 AskUserQuestion 对应宿主的交互提问或直接向用户确认。联网工具遵守当前用户授权。

## v6.2.1 命令差异

- 初始化选项用 `python -X utf8 "<插件根>/scripts/init_project.py" --help` 查看。
- `memory-contract query-rules` 支持 `--domain`。不要传此版本不支持的 `--chapter`。查询历史规则时按返回的 `source_chapter` 筛选并核对对应提交，避免泄露未来剧情。
- 从插件根启动 `python -X utf8 -m dashboard.server --project-root "<书根>" --no-browser`。仅监听本机。检查 `/api/project/info` 和 `/api/story-runtime/health`。预检使用 CLI 的 `preflight`。新书还没有索引时按实际情况报告。

## 百炼检索适配

- 用户指定使用百炼 Qwen3.7 时，先用 `scripts/bailian_rag.py --project-root "<书根>" status` 确认配置。只读预览为 `reindex --dry-run`。普通写作、检索和审核仍走原版入口。
- 用户选择启用或切回时，对指定书根运行 `enable` 或 `disable`，保留之前的 `.env` 与索引。不要把密钥放进对话、命令行参数或书仓配置。启用前确认检索资料可外发。
- `probe` 使用合成数据调用付费接口，`reindex` 会发送已接受的历史资料。仅按授权范围执行，不把配置检查当作联网测试。切换后从已有提交重建索引，不要重新起草历史章节。

## 写入和恢复

- 不依赖钩子代替原版检查。核对 `run-ledger write-resume`、当前正文、审稿章号和三份提取结果。遇到作者手改或已有提交，遵循原技能的确认和恢复步骤。
- 依次执行写前、提交前、提交后检查。只通过运行时维护正式提交和索引。资料更新失败先报告原因，仅补跑 `projections retry` 或按授权重放，不重复提交、不重写正文。核对 Git 标签与正文后再判断备份是否完成。
- 向量与重排服务有独立配置。处理未公开作品前核对数据去向，未经允许不向外部检索服务发送书稿，不输出密钥。服务故障时不得伪报整章成功。

## 书内方向、检索与修订

- 原版技能和四份角色共用同一套文件。本段只说明 Codex 的执行方式。项目有 `设定集/创作方向.json` 时先核对作者的总纲和设定。主分类、调性、节奏、分卷目标和约束由该配置提供。没有配置时仍支持已有中文分类。大类命中多个流派时保留大类，不按表格次序指定细分流派。
- 依原技能运行 `story-system`，使用真实章目标，带上 `--persist --emit-runtime-contracts`。只有本书已启用百炼且获得授权时才预取历史；没有外发授权时，两处命令都加 `--no-retrieval`。独立上下文角色读取 `memory-contract load-context` 的 `sections.history_retrieval`，核对来源章号、内容与最新有效事实。摘要、相似片段和章纲不能代替原文。检索状态为 degraded 时向作者说明原因。
- 委派 reviewer 时按原规约返回逐项结论，每条问题给出位置、证据、建议和布尔 blocking。提醒核对读者第一次看到信息的顺序、场景过渡、人物做决定的依据和物品归属。默认审稿给 `review-pipeline` 加 `--review-mode default`，快速模式用 `--review-mode fast`。保留问题记录，不能把缺失维度当作通过。原版 minimal 仅按用户明确选择使用。
- 对应审稿结果生成后，若主笔按技能仅润色表达，核对事实无变化后用下例登记原审稿和最终正文。实质性改稿不能用此步骤代替重审。data-agent 的履约节点应逐项对应 `must_check` 原文。闭合伏笔在 `open_loop_closed.payload.loop_id` 引用埋设事件 ID，另写答案。数据角色仍是三份提取文件的唯一写入者。

```powershell
$inputs = @{review_result='.webnovel/tmp/review_results.json'} | ConvertTo-Json -Compress
$outputs = @{chapter_file=$chapterFile} | ConvertTo-Json -Compress
& $python -X utf8 $cli --project-root $book run-ledger record-write-step --chapter $number --step polish --status completed --inputs-json ($inputs.Replace('"','\"')) --outputs-json ($outputs.Replace('"','\"'))
```

- 首次迁移先用 `doctor --chapter N --deep` 和 `repair-book` 预览，在书外选新文件后用 `repair-book --apply --backup <新ZIP路径>` 刷新派生资料。此操作保留章节正文、已接受事实和 Git 标签。用 `projections retry --chapter N` 仅补未完成项。没有必要就不全量重放。
- 对已接受的正文做实质修订时，按 [独立修订流程](codex/revision.md) 隔离重建。原书、验收仓与待确认稿不能混用。未经作者确认，不切换正式版本。
