# 会话版本检查与更新

## GitHub 公开版本

宿主加载[会话规则](AGENTS-template.md)后，按规则在每次新会话开始检查 GitHub 最新发布并下载新版 ZIP。用户主动要求检查时，直接调用 `check_updates` 或运行 `python3 scripts/skill_update.py --check-public`。下载校验发布 SHA-256、ZIP 清单、文件摘要和版本号后写入本机缓存，默认目录为 `~/.feishu-assistant/updates`。已有同版且校验通过的缓存可直接复用。公开包保留为 ZIP，可在核对本地约定后安装；检查和下载不覆盖已安装的技能。

若 Codex 要求批准 MCP 调用，可在允许访问 GitHub 的宿主中运行本地更新器，或在 Codex 配置中为这一项工具单独设置 `mcp_servers.feishu-assistant.tools.check_updates.approval_mode = "approve"`。这项配置针对公开版本检查和本地缓存。项目交付和通用写入的审批见[执行规则](../SKILL.md#执行规则)。

## 校验和安装

发布附件的所有文件位于 `feishu-assistant/`。`manifest.json` 中的 `skill` 为 `feishu-assistant`，`layout_version` 为 `1`，`files` 将相对路径映射到 SHA-256。版本来自 `VERSION`。校验失败时保留当前版本，报告失败阶段及已核实的版本。

发行包包含技能入口、配置模板、参考文档、执行器、更新脚本和宿主适配器。安装前核对并保留本地约定、应用配置和授权会话。更新后的技能从下一次会话生效。涉及 Hook 实现变化时重新安装并按[宿主接入](host-integration.md)核验。
