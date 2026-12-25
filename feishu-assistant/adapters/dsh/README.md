# 飞书助手 · DeepSeek Harness 适配

适配器在飞书表单到达时读取当前 DSH 会话的权限。**完全权限下自动接受，无须点击；其他模式仍交给宿主决定。** 飞书服务继续核对会话、有效期、输入摘要、执行、回读和回执。

## 安装

适用于 macOS/Linux、Python 3.10+ 和 DSH `0.3.0-rc.5` 兼容版本。官方 ZIP 包含 `adapters/dsh`，解压技能后仍需在 DSH 中加载适配器。

1. 将飞书技能安装到 `~/.dsh/skills/feishu-assistant`，如果已安装则保留其中的本地约定。完成应用绑定和本人 OAuth。已有绑定可继续使用。
2. 从仓库根目录运行 `python3 feishu-assistant/scripts/install_mcp.py --host dsh` 准备隔离 Python 环境。该命令不修改 DSH 配置。
3. 在 DSH 的「插件 → 添加插件」中，选择解压目录或本仓库的 `feishu-assistant/adapters/dsh` 目录。打开新会话，先调用 `mcp__feishu-dsh__binding_status(verify=true)` 检查绑定，再用 `feishu_dsh_probe_approval` 检查。完全权限应立即返回 `approval: "accept"` 和 `approval_source: "dsh-full-access"`，按需询问时应显示原生对话框。探针不访问飞书。 已在使用其他本地飞书审批插件时，先核对工具名和状态目录，避免同时向两套入口提交。

默认使用 `~/.feishu-assistant/app-config.json`、`session.json` 和 `hooks/dsh`。自定义位置时，在启动 DSH 的宿主环境中设置绝对路径 `FEISHU_ASSISTANT_DSH_SKILL_ROOT`、`FEISHU_ASSISTANT_DSH_STATE_DIR`，并为安装命令传入匹配的 `--state-dir`。MCP 服务和原生审批使用同一套路径。

## 审批写入或发信

1. 使用真实的 `$DSH_SESSION_ID` 准备批次。项目交付使用 `mcp__feishu-dsh__prepare_delivery`；通用批次按执行器契约用 `approval: "mcp"`，并将 `FEISHU_ASSISTANT_GATE_HOME`、`FEISHU_ASSISTANT_CONFIG_PATH`、`FEISHU_ASSISTANT_SESSION_PATH` 指向上述同一组路径。
2. 在对话展示完整操作和回执预览。调用 `feishu_dsh_review_batch`，传入批次 ID 和 `kind`（项目交付为 `delivery`，通用批次为 `batch`）。审批工具从 DSH 读取实际会话 ID，不接受模型另传会话。
3. DSH 先展示完整操作与回执，随后立即调用一次批次审批，不等聊天回复。当前会话为「完全权限」且适配器支持时，按预设自动接受；其他模式才提醒用户关注底部输入区，按宿主决定处理。审批单独调用，外层 `run_code` 设置 `timeoutMs: 720000`。这是等待上限，不是固定延迟。
4. 需要手动确认时在输入区核对批次号、操作和回执。聊天回复不能代替宿主批准。

完全权限适用于整个已预览批次，包含上传、发信、权限变更或项目交付及其回执，不限于上传。需要逐批核对时请切回按需询问。`never`、自定义预设、工具参数及环境变量不能单独触发自动通过。子代理不继承本适配器的免点击决定。

## 没看到审批框或等待超时

宿主的外层调用先超时时，会撤回仍在等待的卡片，即使批次还没过期。`approval_requested` 记录的是请求，不是界面可见性。如旧工具集没有查询入口，请先更新适配器并在新会话验证工具列表，不要在新会话重试旧会话的批次。

先用 `feishu_dsh_batch_status(batch_id)` 查原批次。它和 `feishu_dsh_review_batch` 共用 `hooks/dsh` 及当前会话，通用和项目交付批次都只传 `batch_id`。查询不弹框、不执行业务、不发回执。不要用其他宿主的 `batch_status` 判断 DSH 批次；同名批次可能独立存在。找不到时检查当前会话和准备目录，不要把查无记录当成未写入。

- `awaiting_confirmation` 表示仍在等决定，不代表弹框已显示。`in_progress` 表示同批已有表单在处理，等它结束再查。
- `cancelled`、`declined`、`expired` 不会再次弹框。先回查目标，确认仍需变更后，用新 ID 和当前快照重新预览、审批。`approval_requested` 只表示本次审批调用是否请求了宿主，不代表用户看到了弹框。
- 执行中、结果不明或回执异常时，先核实原批次状态、远端结果和回执，保留 `next_action` 指定的恢复步骤，不重复执行。

不要用常驻 MCP 连接上的 `review_batch`、`review_delivery` 或 `probe_approval` 替代 DSH 原生工具：DSH 的常驻 MCP 客户端在所核对版本不处理标准 elicitation 表单。该适配器不检查或拦截任意 Bash、终端、浏览器或直接 API 调用。
