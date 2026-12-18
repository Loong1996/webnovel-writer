# Webnovel Writer v6 接入百炼 Qwen3.7

使用百炼生成检索向量，并对候选段落做重排。小说生成与审稿继续使用当前宿主。此适配通过 v6 的配置模块和 API 客户端接入，不需要代理进程或新增 Python 依赖。

## 使用前

未开启百炼的书继续沿用已有配置。向量和重排是独立计费的 API。启用后，生成索引时会向百炼传输章节摘要、场景、事件和实体等文本，检索时还会发送查询和候选段落。确认作品允许外发后再进行相关操作。先在测试书仓验证。

准备北京地域的 API Key。优先使用业务空间专属域名，所需参数为业务空间 ID。密钥放在运行插件的进程或用户环境变量 `DASHSCOPE_API_KEY`，可选 `DASHSCOPE_WORKSPACE_ID`。不要把密钥写入 Git、聊天记录或命令行参数。

### Windows PowerShell 示例

在已安装插件的计算机上设置路径。使用其他 Python 环境时，相应替换 `$python`。把 `$book` 改成已初始化的 v6 书根。

```powershell
$codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$plugin = Join-Path $codexHome 'plugins/cache/webnovel-v6/webnovel-writer/6.2.1'
$python = Join-Path $env:LOCALAPPDATA 'WebnovelWriter/venv/Scripts/python.exe'
$tool = Join-Path $plugin 'scripts/bailian_rag.py'
$book = 'D:\Books\测试书'
& $python -I -B -X utf8 $tool --project-root $book status
```

也可直接运行仓库内的 `webnovel-writer/scripts/bailian_rag.py`。如果当前 PowerShell 没有 Key，可使用以下方式做临时输入。它只对本终端和它启动的进程有效。已启动的 Orca 不继承其他终端临时设置的环境变量。要在 Orca 使用，可在 Windows 用户环境中设置变量，再重新启动 Orca。

```powershell
$secret = Read-Host '百炼 API Key' -AsSecureString
$env:DASHSCOPE_API_KEY = [Net.NetworkCredential]::new('', $secret).Password
$env:DASHSCOPE_WORKSPACE_ID = Read-Host '北京业务空间 ID'
```

### 连通性验证

`probe` 发送两句内置短文本和一个固定问题，分别验证向量和重排。会产生少量 API 用量，不发送书稿、不启用书仓，不写索引。缺少 Key 时直接返回错误。只有两项都成功才会输出 `ok: true`。

```powershell
& $python -I -B -X utf8 $tool probe
```

可在 `probe` 或 `enable` 后追加 `--workspace-id ws-example` 指定实际业务空间。优先顺序为命令行、本书已有选择、环境变量。都未提供时使用北京旧域名 `dashscope.aliyuncs.com`。如需测试另一本书的已保存配置，显式传入 `--project-root`。

### 选择、查看和切回

```powershell
& $python -I -B -X utf8 $tool --project-root $book enable --embedding qwen3.7-text-embedding
& $python -I -B -X utf8 $tool --project-root $book status
```

- 初次启用默认标准版。Flash 版将模型名改为 `qwen3.7-text-embedding-flash`。两者均使用 `qwen3.7-text-rerank`。
- `enable` 只写本书的 `.env.bailian.json`，包括启用状态、版本、模型和工作空间 ID。不会写入 Key，也不会改原来的 `.env` 或立即触发付费请求。即使未配置 Key 也可先保存选择，缺失时不会回退到旧 Key。
- `status` 只显示配置和密钥是否存在，不代表服务已连通。原版 `webnovel.py` 的写章、查询、资料更新和仪表盘会读取该配置。切换后重新启动已有长驻进程。
- 标准版用 `.webnovel/vectors.db.q37.sqlite`，Flash 版用 `.webnovel/vectors.db.q37-flash.sqlite`。原有 `vectors.db` 不参与新模型计算。

```powershell
& $python -I -B -X utf8 $tool --project-root $book disable
```

`disable` 恢复之前的配置来源，保留各自索引。若原先的 `.env` 本身配置了百炼，关闭独立开关后仍会遵循该文件。切回旧模型时，切换期间新增的章节应按旧模型补建索引。

## 已有书稿的切换

启用后，可先预览重建规模。它只统计已接受的 v6 事实提交，不联网，不写正文，不改历史。

```powershell
& $python -I -B -X utf8 $tool --project-root $book reindex --dry-run
```

确认可发送历史资料并接受相应用量后，停止同一书仓的其他写入，再运行以下命令。

```powershell
& $python -I -B -X utf8 $tool --project-root $book reindex
```

重建只处理 `.story-system/commits/` 下已接受的提交，跳过被拒绝的提交。旧版手工导入而没有对应 v6 事实提交的资料不在范围内。新库在同一书仓临时目录中生成，校验条目、维度及数据库完整性后替换目标。失败或检测到并发修改时保留旧库。重建不提交章节、不变更投影日志或备份状态。已有失败投影仍用原版 `projections retry` 恢复。

## 兼容模式

已有六项 `EMBED_*`、`RERANK_*` 配置仍可使用。在未启用独立开关时，也可以手工将下列字段写入原有配置。示例中的工作空间和占位符需本地替换。手工模式分别使用两个原有 Key 字段。

```dotenv
EMBED_BASE_URL=https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
EMBED_MODEL=qwen3.7-text-embedding
EMBED_API_KEY=<本机填写>
RERANK_BASE_URL=https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-api/v1
RERANK_MODEL=qwen3.7-text-rerank
RERANK_API_KEY=<本机填写>
```

- 百炼兼容接口支持北京新旧域名、基础路径与完整接口地址。Qwen3.7 向量每批最多 20 条，兼容旧 `text-embedding-v4` 每批最多 10 条。Qwen3.7 使用默认 1024 维。其他 OpenAI 兼容服务保持原来的路径与分批行为。
- 批内按索引复原顺序，拒绝条数不符、索引缺漏或重复、非法数值和 Qwen3.7 维度错误。百炼批量请求有一批失败即放弃整组向量，避免误报写入成功。
- Qwen3.7 重排使用 `/compatible-api/v1/reranks`。原版使用原生结构的 GTE 和 Qwen3-VL 路径保留。正常检索时重排失败会按 v6 原方案回退，连通性测试则返回失败。
- 参考[百炼向量接口](https://help.aliyun.com/zh/model-studio/embedding-interfaces-compatible-with-openai/)和[百炼重排接口](https://help.aliyun.com/zh/model-studio/text-rerank-api)。本地测试命令为 `python -m pytest -o addopts= -q webnovel-writer/scripts/data_modules/tests/test_bailian.py`，使用合成响应，不需要真实账号。
