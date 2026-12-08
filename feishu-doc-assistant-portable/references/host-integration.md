# 宿主接入

## 通用执行器

业务规则、批次和 API 逻辑位于 `scripts/gate_core.py`，命令入口为 `scripts/gate.py`。Python 3.9+，使用标准库；当前使用 POSIX 文件锁，适用于 macOS/Linux，其他系统须替换锁实现并验证。

| 环境变量 | 用途与默认值 |
| --- | --- |
| `FEISHU_PORTABLE_GATE_HOME` | 宿主独立的安装和状态目录，默认 `~/.feishu-doc-assistant-portable/hooks/generic` |
| `FEISHU_PORTABLE_CONFIG_PATH` | 私有应用配置，默认 `~/.feishu-doc-assistant-portable/app-config.json` |
| `FEISHU_PORTABLE_SESSION_PATH` | 私有会话缓存，默认 `~/.feishu-doc-assistant-portable/session.json` |
| `FEISHU_PORTABLE_GATE_ENTRY` | 宿主登记的绝对 CLI 入口；入口脚本会设置自身路径，不能指向任意命令 |

不同宿主使用各自状态目录，避免会话 ID 冲突。可共享同一私有会话文件及其系统锁；不得复制令牌到技能目录或备份包。复制技能目录到宿主支持的位置即可加载规则；Hook 的安装和信任仍按宿主原生机制办理。

## 规范化事件协议

宿主适配器从可信原生回调读取事件，通过 `gate_core.process_event(event)` 或通用 CLI 的 `hook` 子命令传递 JSON。模型不得自行生成可信用户消息事件来登记批准。

| `event` | 输入字段 | 用途 |
| --- | --- | --- |
| `session_start` | `session_id` | 恢复该会话的已批准业务结果与反馈 |
| `user_message` | `session_id`、可信用户原文 `prompt`、宿主真实 `turn_id` | 登记准确确认或撤销 |
| `before_tool` | `session_id`、`tool_name`、原始参数对象 `tool_input` | 判断本地/只读/受保护动作；检查精确执行入口 |
| `after_tool` | `session_id` | 核查执行结果和获批反馈 |
| `session_end` | `session_id`、可选布尔值 `stop_active` | 收尾并提示未核实状态；仅在宿主真实表示递归收尾时传 `stop_active=true` |

输出 `{}` 表示放行/无附加内容，`{"message":"…"}` 表示给宿主的状态提示，`{"decision":"deny","reason":"…"}` 表示拒绝。适配器必须转换为宿主真实的阻断格式，不能把拒绝当作普通日志。协议接收端应只由受信任的宿主回调调用；该 JSON 格式本身不是事件真实性证明。

通用 CLI 支持 `prepare/read/run/resume/resolve-recovery/retry-feedback/status/probe`，参数见 [执行器契约](executor.md)。脚本异常时返回 `needs_ai_recovery`；工具后、会话开始和收尾事件向当前助手提示待接管批次，AI 按 [异常接管](recovery.md) 回查。Hook 不能自行启动 AI；宿主没有活动助手时持久化待接管状态，待会话恢复后继续。用户确认、完整输入摘要、权限回读和未知结果防重规则适用于所有适配器。通用入口不会自动安装任何宿主插件。

## 安装与核验

1. 确认宿主的官方回调接口、配置位置、原始用户事件、会话/轮次身份和拒绝语义。按实际接口适配，不照搬另一宿主的事件名或配置文件。
2. 备份相关配置；唯一注册 `feishu-doc-assistant-portable-confirmation-feedback-gate`，保留其他 Hook、启停设置及信任记录。安装包使用不可变版本和实现摘要，加载时核验所有依赖。
3. 用户按宿主要求审阅信任后，通过原生工具链调用无远端副作用的 `probe`。应被宿主拒绝；出现 `PROBE_RAN_WITHOUT_HOST_INTERCEPTION` 代表该次调用未被拦截，须检查解释器、入口路径、工具参数和宿主事件后再归因。也应确认普通本地命令和飞书只读操作能正常执行。
4. 记录宿主、适配器版本/摘要、启用/信任和真实探针结果。更换宿主或实现变化时重新核验；状态未知时暂停远端写入和发信。

探针未被拦截时保留“本次调用未被拦截”的结果，检查命令解析及外层/内层工具事件后再归因。配置已登记、用户已启用、分类器能识别请求和宿主执行了拒绝是分别需要证据的状态。Codex 包装调用的支持范围及限制见适配说明。

随包提供 [Codex 适配](../adapters/codex/INSTALL.md)和 [Claude Code 适配](../adapters/claude-code/INSTALL.md)。只读任务可直接使用官方 API。需要在同一台电脑使用原版和通用版的写入功能时，分别使用独立的宿主配置。每个生效配置只启用一个飞书确认 Hook，避免另一套 Hook 对非本套执行入口作出不同判定。
