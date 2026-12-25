# Feishu Assistant

服务由宿主按需启动，通过本机 stdio 连接。使用 Python 3.10+，依赖安装在私有目录。原有 CLI、机器人和用户 OAuth 继续适用。

## 安装与检查

在技能目录执行以下命令之一，再重开宿主会话。安装器同时把[会话规则](AGENTS-template.md)写入 Codex 的用户级 `AGENTS.md` 或 Claude Code 的用户级 `CLAUDE.md`。

```bash
python3 scripts/install_mcp.py --host codex
python3 scripts/install_mcp.py --host claude-code
```

自定义安装可传 `--config`、`--session` 和 `--gate-home`。MCP 与宿主 Hook 使用同一套私有配置、用户会话和批次目录。Codex 默认使用 `~/.feishu-assistant/hooks/codex`，Claude Code 默认使用 `~/.feishu-assistant/hooks/claude-code`。

DeepSeek Harness 的 `python3 scripts/install_mcp.py --host dsh` 只准备 Python 环境。另从项目仓库安装 DSH 适配 Bundle；它复用本机绑定并注册 `mcp__feishu-dsh__*` 工具。它使用 `hooks/dsh` 独立批次目录，不安装 Hook。

升级后重新运行对应的安装命令以同步 MCP 依赖，再重新打开客户端加载服务。安装器保留原有绑定和宿主工具设置。传入 `--config`、`--session` 或 `--gate-home` 时，仅覆盖对应路径。

先调用 `binding_status` 检查本地配置，再用 `verify=true` 回读已绑定用户并检查应用令牌。MCP 审批要求客户端支持标准表单。通用飞书写入和发信按[宿主接入](host-integration.md)安装并核验 Hook。

`search_documents` 和 `search_messages` 可并行调用，按各自返回的 `has_more` 和 `page_token` 续页。`get_document` 读 Docx 正文，`list_document_blocks` 列出 Docx 块 ID。

## 读取聊天截图与附件

1. 用搜索结果中的消息 ID 调用 `get_message(message_id)`。解析 `items[].body.content` 的 JSON，图文消息需查看段落内的图片元素。
2. 用同一消息的 ID 调用 `download_message_resource(message_id, file_key, resource_type)`。图片将 `image_key` 传给 `file_key` 并选 `image`，文件传原 `file_key` 并选 `file`。这两项操作使用已绑定用户的读取权限，无需写入审批。
3. 返回值含本机临时文件路径 `path`、大小 `size_bytes` 和类型 `content_type`。打开文件核验实际内容，使用后删除临时文件。下载失败时报告未读范围。

## 绑定项目交付位置

1. 在可编辑的飞书 Docx 中留一个专用纯文本段落，例如写入「项目交付占位」。
2. 用 `list_document_blocks` 从文本定位该段落，取得 `block_id`。
3. 在技能目录执行以下命令，填入项目绝对路径、Docx 链接和段落 ID。企业绑定使用对应的私有配置和会话路径。

```bash
python3 scripts/delivery.py bind /absolute/project \
  'https://your-tenant.feishu.cn/docx/DOCUMENT_ID' BLOCK_ID
```

绑定命令读取现有段落并检查类型，将其位置保存在本机私有配置同级目录。目标文档须由当前用户拥有编辑权限。换文档时重新绑定。

## 同步一次交付

1. 用 `prepare_delivery(project, session_id, content, evidence)` 生成预览。提供当前真实会话 ID、拟同步正文和已核实的 HTTPS 依据链接。Codex 可读取 `CODEX_THREAD_ID`，Claude Code 可使用加载技能时展开的会话变量。
2. 展示文档链接、段落、全部替换前后内容、依据、机器人回执和发起人。内容已一致时工具返回 `already_current`，无需确认。
3. 用同一 `session_id` 和 `batch_id` 调用一次 `review_delivery`。无输入表单展示完整预览及批次号。客户端按实际生效的审批策略处理表单。服务收到有效的接受回包后才执行。拒绝和取消结束当前批次，宿主不支持表单时报告结果。文档修订变化后重新预览。段落更新并回读后，机器人按同一批次批准的模板发送回执。
4. 收到 `needs_ai_recovery` 时，先用 `reconcile_delivery` 回读实际段落。逐字一致时调用 `finalize_delivery` 完成原回执，其他结果保持现场并报告实际观察。已记录业务结果但回执尚未发出，或回执接口明确拒绝且未创建消息时，可调用 `retry_delivery_feedback`，沿用原确认与 UUID。

`delivery_status(project)` 可回读当前绑定的交付段落。用 `batch_status(session_id, batch_id)` 查询已有批次及回执。表单异常时可调用 `probe_approval` 检查客户端回包。探测会请求同样的无输入表单，不访问飞书。`unsupported` 表示客户端未声明表单能力。`decline` 表示客户端返回拒绝，回包无法区分人工拒绝和宿主策略拒绝。升级时为旧待确认批次重新预览。

## MCP 审批通用批次

创建、编辑、删除文档及发送消息时，助手按[执行器契约](executor.md)准备本地批次，在计划中设 `approval: "mcp"`。展示完整操作和完成回执，再按同一会话和批次 ID 调用一次 `review_batch`。批次号随无输入表单展示，由客户端按上述权限处理。表单异常时报告结果并暂停本批次。

在 DSH 中，准备阶段用 `$DSH_SESSION_ID`，通用计划通过 `FEISHU_ASSISTANT_GATE_HOME` 指向同一 DSH 批次目录。展示完整预览后，调用 `feishu_dsh_review_batch(kind, batch_id)`：通用批次用 `kind="batch"`，项目交付用 `kind="delivery"`。适配器从 DSH 取得真实会话 ID，完全权限预设下自动接受当前表单，否则按原生策略审批。审批能力使用 `feishu_dsh_probe_approval` 检查；拒绝、取消或审批不可用时停止，不改走终端或普通聊天确认。

DSH 先展示完整操作与回执，随后立即调用一次批次审批，不等聊天回复。当前会话为「完全权限」且适配器支持时，按预设自动接受；其他模式才提醒用户关注底部输入区，按宿主决定处理。不能把 `never` 或聊天里的“完全权限”当成授权。单独调用审批工具，外层 `run_code` 设为 `timeoutMs: 720000`，不并行重试。

DSH 文档上传不额外运行审批探针。优先用同一工作区准备脚本合并核对身份、目标、权限、文件摘要和批次预览。仅在沙箱实际拒绝必要访问后，按原范围申请一次，不预先逐步提权。上传脚本内完成位置、正文或附件摘要回读，核验结果随原批次返回；已核实的结果不再另启脚本重复查验。 遇到审批已在进行（`in_progress`）、连接中断或状态不明时，只查原批次。收到拒绝、取消或过期结果后不自动新建批次，不并行调用另一套插件，也不为同一操作重新发起原生询问。

DSH 审批超时、取消或结果未知时，先用 `feishu_dsh_batch_status(batch_id)` 查询原批次，不使用其他宿主的同名状态记录。取消、拒绝和过期的批次不会重新弹窗；核实远端仍需操作后，重新生成批次和完整预览再审批。已执行或结果不明时按原批次回查，不能重复写入。

## 发布验收

用候选包逐项验证并记录全新安装、升级与回滚、旧绑定迁移、会话启动与主动更新。回归使用隔离宿主配置和模拟飞书。用本机实际绑定验证聊天历史、文档读写、发信，以及宿主的批次确认、执行拦截、回读和异常恢复。失败或待核验时暂停发布。

MCP 表单在实际使用的客户端中验证完整预览、用户配置的审批方式、隔离文档写入及回执。用隔离测试覆盖拒绝、取消、协议错误、不支持表单和重复调用。

验证发行包可绑定自有应用并完成本人 OAuth，核对企业、安装文件清单和凭证范围。
