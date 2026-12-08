# Claude Code 原生适配

本目录仅处理 Claude Code 的事件和配置。共用规则、批次、API 和反馈逻辑位于 `scripts/`。

安装：`python3 <技能目录>/adapters/claude-code/install.py --hook-config ~/.claude/settings.json`。可用 `--runtime-dir` 指定安装目录，默认 `~/.feishu-doc-assistant-portable/hooks/claude-code`。卸载：加 `--remove`，只移除本闸门的注册，其他设置和 Hook 保留。

从旧企业绑定版迁移时，指定现有的 `--runtime-dir`、`--config` 和 `--session`。安装器用 `feishu-workflow-confirmation-feedback-gate` 接替旧注册，复用已绑定的应用、会话和批次目录。

安装器把 `runtime.py` 和 `gate_core.py` 复制到安装目录，把完整代码的摘要固定到不可变版本目录，只改 settings.json 里的 `hooks` 字段，修改前备份到安装目录。

| Claude Code 事件 | 通用事件 |
| --- | --- |
| `SessionStart` | `session_start` |
| `UserPromptSubmit` | `user_message` |
| `PreToolUse` | `before_tool` |
| `PostToolUse` | `after_tool` |
| `Stop` | `session_end` |

与 Codex 适配的差异：
- `UserPromptSubmit` 没有轮次编号，适配器在收到真实用户消息事件时生成 `turn_id`。
- 含 `[SYSTEM NOTIFICATION`、`<task-notification`、`<system-reminder>` 等宿主注入标记的消息按空用户消息处理，不能登记确认。
- 拒绝转换：`PreToolUse` 用 `permissionDecision=deny`，`UserPromptSubmit`、`PostToolUse`、`Stop` 用 `decision=block`；需要助手看到的提示通过 `additionalContext` 传递，同时用 `systemMessage` 显示给用户。
- `SessionStart` 检查并下载 GitHub 新版。用户也可随时主动检查，见 `references/update.md`。
- 不写 `statusMessage` 字段，注册项靠命令里的 Hook ID 识别。

验证：用原生工具调用 `<绝对Python路径> <安装目录>/feishu-workflow-confirmation-feedback-gate.py probe <标记>`，必须看到宿主拒绝，并确认普通本地命令和只读调用可用。已确认的批次必须在登记它的同一个会话里执行。

注意：闸门按命令文本静态判断，命令里出现飞书域名或相关调用但无法确定是否只读时按未知拒绝，包括把飞书相关文字写进 Bash 命令的情形；写本地文件请用 Write 工具，读飞书请用明确的接口和方法。
