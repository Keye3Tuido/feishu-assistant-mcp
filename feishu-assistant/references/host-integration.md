# 宿主接入

## 通用执行器

业务规则、批次和 API 逻辑位于 `scripts/gate_core.py`，命令入口为 `scripts/gate.py`。Python 3.9+，使用标准库；当前使用 POSIX 文件锁，适用于 macOS/Linux，其他系统须替换锁实现并验证。

| 环境变量 | 用途与默认值 |
| --- | --- |
| `FEISHU_ASSISTANT_GATE_HOME` | 宿主独立的安装和状态目录，默认 `~/.feishu-assistant/hooks/generic` |
| `FEISHU_ASSISTANT_CONFIG_PATH` | 私有应用配置，默认 `~/.feishu-assistant/app-config.json` |
| `FEISHU_ASSISTANT_SESSION_PATH` | 私有会话缓存，默认 `~/.feishu-assistant/session.json` |
| `FEISHU_ASSISTANT_GATE_ENTRY` | 宿主登记的绝对 CLI 入口；入口脚本会设置自身路径，不能指向任意命令 |

不同宿主使用各自状态目录，避免会话 ID 冲突。可共享同一私有会话文件及其系统锁，令牌保存在本机凭证目录。复制技能目录到宿主支持的位置即可加载规则。按宿主原生机制安装和信任 Hook。

## 规范化事件协议

宿主适配器从可信原生回调读取事件，通过 `gate_core.process_event(event)` 或通用 CLI 的 `hook` 子命令传递 JSON。模型不得自行生成可信用户消息事件来登记批准。

| `event` | 输入字段 | 用途 |
| --- | --- | --- |
| `user_message` | `session_id`、可信用户原文 `prompt`、宿主真实 `turn_id` | 登记准确确认或撤销 |
| `before_tool` | `session_id`、`tool_name`、原始参数对象 `tool_input` | 判断本地/只读/受保护动作；检查精确执行入口 |

输出 `{}` 表示放行/无附加内容，`{"message":"…"}` 表示给宿主的状态提示，`{"decision":"deny","reason":"…"}` 表示拒绝。适配器必须转换为宿主真实的阻断格式，不能把拒绝当作普通日志。协议接收端应只由受信任的宿主回调调用；该 JSON 格式本身不是事件真实性证明。

通用 CLI 支持 `prepare/read/run/resume/resolve-recovery/retry-feedback/status/probe`，参数见 [执行器契约](executor.md)。脚本异常时返回 `needs_ai_recovery`；助手检查执行器结果与本地批次状态，按 [异常接管](recovery.md) 回查。会话开始、结果核验和收尾按[宿主规则](AGENTS-template.md)执行。用户确认、完整输入摘要、权限回读和未知结果防重规则适用于所有适配器。通用入口不会自动安装任何宿主插件。

Python 只读请求支持在解释器前设置简单环境变量，例如 `PYTHONDONTWRITEBYTECODE=1` 和带引号的 `PYTHONPATH="$HOME/..."`。Hook 继续检查 Python 请求和后续命令。无法静态判断的飞书调用仍会被拒绝。读取消息与图片时优先使用[消息资源工具](workflow.md#读取聊天截图与附件)。

## 安装与核验

1. 确认宿主的官方回调接口、配置位置、原始用户事件、会话/轮次身份和拒绝语义。按实际接口适配，不照搬另一宿主的事件名或配置文件。
2. 备份相关配置；唯一注册 `feishu-assistant-confirmation-feedback-gate`，保留其他 Hook、启停设置及信任记录。安装包使用不可变版本和实现摘要，加载时核验所有依赖。
3. 用户按宿主要求审阅信任后，通过原生工具链调用无远端副作用的 `probe`。应被宿主拒绝；出现 `PROBE_RAN_WITHOUT_HOST_INTERCEPTION` 代表该次调用未被拦截，须检查解释器、入口路径、工具参数和宿主事件后再归因。也应确认普通本地命令和飞书只读操作能正常执行。
4. 记录宿主、适配器版本/摘要、启用/信任和真实探针结果。更换宿主或实现变化时重新核验；状态未知时暂停远端写入和发信。

探针未被拦截时保留“本次调用未被拦截”的结果，检查命令解析及外层/内层工具事件后再归因。配置已登记、用户已启用、分类器能识别请求和宿主执行了拒绝是分别需要证据的状态。Codex 包装调用的支持范围及限制见适配说明。

随包提供 [Codex 适配](../adapters/codex/INSTALL.md)和 [Claude Code 适配](../adapters/claude-code/INSTALL.md)。只读任务可直接使用官方 API。需要在同一台电脑使用原版和通用版的写入功能时，分别使用独立的宿主配置。每个生效配置只启用一个飞书确认 Hook，避免另一套 Hook 对非本套执行入口作出不同判定。

## DeepSeek Harness

DSH 使用[适配器](../adapters/dsh/README.md)绑定当前会话。表单到达时按 `permissionPresets.current(session)` 核对 `danger-full-access` 及其定义（`sandbox: danger-full-access`、`approval: never`），符合时由适配器接受本次无输入表单，并标明 `approval_source: dsh-full-access`。宿主的 `never` 单独只意味着不询问，显式请求会被拒绝。其他模式保留原生 `approval.request`；仅 `allowed-once` 接受，拒绝、撤销或不可用均停止。

适配器不拦截 Bash、终端、浏览器或绕过 MCP 的飞书 API 调用。若宿主未提供可用的审批回答器，调用失败并保持批次待确认，不得改用聊天文本、终端输入或重复执行。运行版本需满足 Bundle 的 `engines.dsh`；当前实现按 DSH `0.3.0-rc.5` 验证。
