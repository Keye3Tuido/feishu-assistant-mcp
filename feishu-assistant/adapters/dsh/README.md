# 飞书助手 · DeepSeek Harness 适配

在 DSH 的当前会话搜索和读取飞书资料、预览批次并申请原生审批。只有宿主的一次性批准才能通过本适配器接受飞书批次；飞书服务继续负责批次会话、有效期、输入摘要、执行、回读和回执。

## 安装

适用于 macOS/Linux、Python 3.10+ 和 DSH `0.3.0-rc.5` 兼容版本。适配 Bundle 在仓库中单独分发，普通飞书技能 ZIP 不包含它。

1. 将飞书技能安装到 `~/.dsh/skills/feishu-assistant`，如果已安装则保留其中的本地约定。完成应用绑定和本人 OAuth。已有绑定可继续使用。
2. 从仓库根目录运行 `python3 feishu-assistant/scripts/install_mcp.py --host dsh` 准备隔离 Python 环境。该命令不修改 DSH 配置。
3. 在 DSH 的「插件 → 添加插件」中，选择本仓库的 `feishu-assistant/adapters/dsh` 目录。打开新会话，先调用 `mcp__feishu-dsh__binding_status(verify=true)` 检查绑定，再用 `feishu_dsh_probe_approval` 确认原生对话框能够显示并接受或拒绝。探针不访问飞书。

默认使用 `~/.feishu-assistant/app-config.json`、`session.json` 和 `hooks/dsh`。自定义位置时，在启动 DSH 的宿主环境中设置绝对路径 `FEISHU_ASSISTANT_DSH_SKILL_ROOT`、`FEISHU_ASSISTANT_DSH_STATE_DIR`，并为安装命令传入匹配的 `--state-dir`。MCP 服务和原生审批使用同一套路径。

## 审批写入或发信

1. 使用真实的 `$DSH_SESSION_ID` 准备批次。项目交付使用 `mcp__feishu-dsh__prepare_delivery`；通用批次按执行器契约用 `approval: "mcp"`，并将 `FEISHU_ASSISTANT_GATE_HOME`、`FEISHU_ASSISTANT_CONFIG_PATH`、`FEISHU_ASSISTANT_SESSION_PATH` 指向上述同一组路径。
2. 在对话展示完整操作和回执预览。调用 `feishu_dsh_review_batch`，传入批次 ID 和 `kind`（项目交付为 `delivery`，通用批次为 `batch`）。审批工具从 DSH 读取实际会话 ID，不接受模型另传会话。
3. 在宿主审批中核对批次号、操作和回执，再决定是否批准。批准后由现有飞书服务执行和回读。拒绝、取消、宿主策略禁用或没有审批响应时，不执行写入。结果未知时用 `mcp__feishu-dsh__batch_status` 核对，不重新审批或执行。

不要用常驻 MCP 连接上的 `review_batch`、`review_delivery` 或 `probe_approval` 替代 DSH 原生工具：DSH 的常驻 MCP 客户端在所核对版本不处理标准 elicitation 表单。该适配器不检查或拦截任意 Bash、终端、浏览器或直接 API 调用。
