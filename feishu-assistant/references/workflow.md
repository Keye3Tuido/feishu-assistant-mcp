# Feishu Assistant

服务由宿主按需启动，通过本机 stdio 连接。使用 Python 3.10+，依赖安装在私有目录。原有 CLI、机器人和用户 OAuth 继续适用。

## 安装与检查

在技能目录执行以下命令之一，再重开宿主会话。安装器同时把[会话规则](AGENTS-template.md)写入 Codex 的用户级 `AGENTS.md` 或 Claude Code 的用户级 `CLAUDE.md`。

```bash
python3 scripts/install_mcp.py --host codex
python3 scripts/install_mcp.py --host claude-code
```

自定义安装可传 `--config`、`--session` 和 `--gate-home`。MCP 与宿主 Hook 使用同一套私有配置、用户会话和批次目录。Codex 默认使用 `~/.feishu-assistant/hooks/codex`，Claude Code 默认使用 `~/.feishu-assistant/hooks/claude-code`。

先调用 `binding_status` 检查本地配置，再用 `verify=true` 回读已绑定用户并检查应用令牌。飞书写入和机器人回执需要按[宿主接入](host-integration.md)安装并核验对应 Hook。

`search_documents` 和 `search_messages` 可并行调用，按各自返回的 `has_more` 和 `page_token` 续页。`get_document` 读 Docx 正文，`list_document_blocks` 列出 Docx 块 ID。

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

1. 用 `prepare_delivery(project, session_id, content, evidence)` 生成预览。提供宿主当前真实会话 ID、拟同步正文和已核实的 HTTPS 依据链接，例如 PR、测试报告或发布记录。Codex 可读取当前的 `CODEX_THREAD_ID`，Claude Code 通过加载技能时展开的会话变量提供 ID。
2. 展示文档链接、段落、全部替换前后内容、依据、机器人回执和发起人。把 `confirmation` **原样放在单独的纯文本代码块**，让用户复制整行到当前对话。内容已一致时工具返回 `already_current`，无需确认。
3. 用户发送确认后，用同一 `session_id` 和 `batch_id` 调用 `apply_delivery`。文档修订已变化时请生成新的预览与确认。段落更新并回读后，机器人使用同一批次批准的模板向发起人发回执。
4. 收到 `needs_ai_recovery` 时，先用 `reconcile_delivery` 回读实际段落。逐字一致时调用 `finalize_delivery` 完成原回执，其他结果保持现场并报告实际观察。已记录业务结果但回执尚未发出，或回执接口明确拒绝且未创建消息时，可调用 `retry_delivery_feedback`，沿用原确认与 UUID。

`delivery_status(project)` 可回读当前绑定的交付段落。

## 发布验收

用候选包逐项验证并记录全新安装、升级与回滚、旧绑定迁移、会话启动与主动更新。回归使用隔离宿主配置和模拟飞书。用本机实际绑定验证聊天历史、文档读写、发信，以及宿主的批次确认、执行拦截、回读和异常恢复。失败或待核验时暂停发布。

验证公开包可绑定自有应用并拒绝私有绑定文件。用测试凭证验证私有 ZIP 解压后仅需本人 OAuth，企业错配或授权取消时保留本机状态，并核对 ZIP 的文件清单和凭证范围。
