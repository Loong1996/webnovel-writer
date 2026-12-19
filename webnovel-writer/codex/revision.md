# Webnovel Writer v6 旧章修订

本流程将作者提供的修订稿逐章送审、提取事实、重建索引。源书继续保留原稿、已接受的章节记录和备份标签。修订仓通过检查后仍需作者裁定。验收、比较或试改时，不要将它设为默认书仓。

## 书内创作方向

可选文件 `设定集/创作方向.json` 记录作者明确的创作选择。下例仅演示字段。没有定下的目标不代填。运行 `story-system` 时仍传本章真实目标和题材。

```json
{
  "primary_genre": "都市经营",
  "canonical_genre": "都市",
  "core_tone": "现实轻喜剧",
  "pacing_strategy": "每次交易都留出决策和后果",
  "themes": ["旧物交易", "家庭关系"],
  "constraints": ["同伴只提供信息，主角自己决定是否出手"],
  "risks": ["转场略过主角改主意的理由"],
  "volume_goals": {"1": "拿到第一张采购单"}
}
```

最前面的四项必填。主分类使用 v6 已有中文大类，具体题材与主题分别记录。作品启用该配置时，审稿按原技能传完整逐维结果。旧项目可先在副本中运行 `repair-book` 查看受影响文件，应用时指定外部新 ZIP。该命令仅刷新已有派生合同和能够用已接受事件 ID 唯一核对的伏笔，保留原始创作材料。变更正式书仓前核对 Git 状态，避免与其他写入并发。

## 从零章状态建立副本

先明确原书、首个发生变化的章号、空的新目录和作者的逐章修订稿。使用真实 Python 和插件目录。以下用 PowerShell 变量表示对应路径。

```powershell
& $python -X utf8 $cli --project-root $source where
& $python -X utf8 $cli --project-root $source revision prepare --from-chapter 1 --output $stage
& $python -X utf8 $cli --project-root $stage where
```

- 默认只在本机做关键词检索。已授权且源书已启用百炼时，为 prepare 添加 `--with-bailian`。仅复制百炼的非密钥开关，不复制旧环境和数据库。若起点晚于第 1 章，会按已核验的原始提交重建前缀资料，包括获授权的向量请求。
- 默认读取 `ch0001^` 的初始状态。没有这个版本时可以用 `--seed-state` 指向同一本书未开写时的状态备份。无法确认原稿、历史事实或初始状态时先停下核对。
- 将修订仓作为独立的本机 Git 仓。首次起草前保存初始版本，使用机主选定的 Git 身份，不能在书架上初始化或全量提交。书仓串行操作，不能同时运行多个写入流程。

## 在修订仓按章重建

1. 指定修订仓，按原版 webnovel-write 刷新合同、做写前检查、委派独立 context-agent。先审第一个有变化的章节，以后逐章推进。旧章即使没有改字，也需核对上文变化造成的影响。
2. 作者已提供本章文本时，使用下列命令把一份 UTF-8 单章稿登记为待审稿。正文已存在时命令拒绝覆盖。

   ```powershell
   & $python -X utf8 $cli --project-root $stage revision stage --chapter $number --draft $draft
   ```
3. 独立 reviewer 审查，主流程运行 review-pipeline 保存原始问题及五维结论。按原技能处理问题、润色并核对版本。仅作框架测试时保留输入字节，单独报告意见，不宣称完成润色或可以发布。
4. 独立 data-agent 重做三份临时文件，按原版运行提交前校验、Git 差异核对、章节入账、提交后校验与独立备份。禁止从源书复制变更范围内的旧提取结果或索引。断点恢复先核对 `run-ledger write-resume`。
5. 最后运行以下命令，核对原稿与待审稿的版本是否在此期间发生变化。检查返回的 pending 和 changed，给作者展示对照与审查结果。

```powershell
& $python -X utf8 $cli --project-root $stage revision verify --source $source
```

`ready_for_author` 仅表示修订范围内的章节已入账、资料更新和备份可核对。工具不自动切换书仓、覆盖正文、移动原有 Git 标签或发布作品。
