# Codex 原生适配

本目录仅处理 Codex 的事件和配置。共用规则、批次、API 和反馈逻辑位于 `scripts/`，不依赖 Codex 技能目录。

解压后将包中的技能目录安装为 `~/.codex/skills/feishu-workflow`。新开会话加载 [SKILL.md](../../SKILL.md)，按其中的首次绑定说明配置应用和用户身份。只需搜索和读取时可直接使用已获授权的 API。

以绝对 Python 路径运行本目录的 `install.py --hook-config <Codex实际hooks.json绝对路径>`；可用 `--runtime-dir <绝对路径>` 指定安装目录，默认 `~/.feishu-doc-assistant-portable/hooks/codex`。安装器根据自身位置寻找技能文件，不要求技能安装在 `.codex/skills`。

从旧的企业绑定版迁移时，使用 `--replace-bound-hook`，同时指定该安装现有的 `--runtime-dir`、`--config` 和 `--session`。安装器沿用原 Hook ID 和批次目录，并启用 GitHub 更新检查。私有旧版备份如需继续使用，请保留在原位置，供回滚时读取。在 Codex 审阅新版 Hook 后，再停用原技能入口。

安装器将 `runtime.py`、`skill_update.py` 和通用核心复制到独立安装目录，并把完整代码的摘要固定到不可变版本目录。原生注册器核验全部文件后加载，保留旧版本以兼容宿主缓存；重复安装相同版本保留现有信任与探针记录。实现变化后重新请求宿主审阅，保留现有启停设置及其他配置。

| Codex 事件 | 通用事件 |
| --- | --- |
| `SessionStart` | `session_start` |
| `UserPromptSubmit` | `user_message` |
| `PreToolUse` | `before_tool` |
| `PostToolUse` | `after_tool` |
| `Stop` | `session_end` |

`PreToolUse` 的拒绝转换为 `hookSpecificOutput.permissionDecision=deny`，其他受控事件使用宿主的 `decision=block`；状态提示使用 `systemMessage`。会话、轮次和用户原文来自原生事件，不从业务资料中生成。

登记后，用户在 Codex 审阅并信任新实现。通过原生工具调用 `<绝对Python路径> <安装目录>/feishu-doc-assistant-portable-confirmation-feedback-gate.py probe <标记>`，必须看到宿主拒绝，随后核对普通本地/只读调用可用；在报告中区分登记完成和真实拦截通过。

解释器使用安装时记录的绝对路径；`python3` 等别名按当前 PATH 解析，解析结果必须与 Hook 的解释器一致。探针被执行只能证明该次调用未被拦截；先检查解释器、入口路径、工具参数形态和宿主事件，再判断是识别缺口还是宿主执行问题，不能据此直接要求重新启用 Hook。

代码模式的内层工具调用可独立触发 Hook，核验时同时区分外层与内层事件。若宿主传入 `exec` / `functions.exec` 外层调用，共用核心支持字面量参数的 `tools.<工具名>(...)`、`text/image/audio/generatedImage` 输出包装及 `Promise.all/allSettled` 组合，逐个沿用内层工具的判定与批次确认。字符串支持 JSON 转义，单引号字符串另支持转义单引号；单行注释按 JavaScript 的 LF、CR、U+2028、U+2029 截止。其他转义、`__proto__` 特殊属性、动态参数、模板表达式、计算工具名及额外可执行语句无法静态核实时返回未知并拒绝；这不代表任意 JavaScript 已完成行为分析。普通本地命令和已知只读请求仍按原规则放行。

日常使用安装目录中的 `feishu-doc-assistant-portable-confirmation-feedback-gate.py` 执行批次；不要把 `runtime.py` 当作所有宿主通用的 Hook。

业务脚本异常时，执行器保存 `needs_ai_recovery`，后续原生事件向当前助手发送接管提示。AI 按 `references/recovery.md` 独立回查后，用 `resolve-recovery` 提交证据和结果；Hook 只持久化和提示，不自行启动另一个 AI。自动版本检查失败同样提示 AI 接管，不使整场会话因更新器报错而退出。
