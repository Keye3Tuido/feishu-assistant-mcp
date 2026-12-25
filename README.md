# Feishu Assistant MCP · 飞书助手

GitHub 发行包不预设应用或账号。为 Codex 或 Claude Code 绑定自己的飞书企业自建应用后，可使用个人 OAuth 搜索聊天和文档、读取资料或管理云文档，通过同一个应用的机器人发送消息和操作回执。

v2.3.2 的 [DSH 适配器](feishu-assistant/adapters/dsh/README.md) 0.1.2 会在当前主会话选择「完全权限」时自动接受已展示的整个飞书批次，包括上传、发信、权限变更和完成回执。需要逐批确认时切回按需询问。已安装用户请同步更新适配器，重载后在新会话中验证。

## 安装与绑定

1. 从 [GitHub Releases](https://github.com/Keye3Tuido/feishu-assistant-mcp/releases/latest) 下载 `feishu-assistant.zip`。解压后，将其中的技能目录安装为 `~/.codex/skills/feishu-assistant` 或 `~/.claude/skills/feishu-assistant`。脚本使用 Python 3.9 或更新版本，适用于 macOS 和 Linux。
2. 新开会话，调用 `feishu-assistant` 并请它协助首次绑定。按[应用与授权](feishu-assistant/references/auth.md)启用并发布机器人，把应用凭证填写到本机的 `~/.feishu-assistant/app-config.json`，再完成本人 OAuth。
3. 搜索和读取使用已授权的账号。通用飞书写入和机器人发信需安装原生 Hook，可在 MCP 客户端用无输入表单审批。 [Codex 安装](feishu-assistant/adapters/codex/INSTALL.md) · [Claude Code 安装](feishu-assistant/adapters/claude-code/INSTALL.md)

可直接编辑 [SKILL.md 的本地约定](feishu-assistant/SKILL.md)来设置常用目录、机器人展示名和反馈样式。安装 MCP 时会接入宿主常驻规则，指导每次新会话检查并下载 GitHub 新版。也可在 MCP 中主动检查并下载。

## 本地 MCP 和项目交付同步

用一条命令把 `feishu-assistant` 注册到本地 MCP 客户端，复用已授权的用户和机器人。可分页搜索文档及聊天、读取 Docx，并把交付结果同步到项目绑定的专用段落。交付通过一次 MCP 表单审批，覆盖段落更新和机器人回执。 [MCP 安装和工作流指南](feishu-assistant/references/workflow.md)

DeepSeek Harness 可从仓库安装 [DSH 适配器](feishu-assistant/adapters/dsh/README.md)，复用本机飞书绑定，展示完整预览后，按当前会话审批写入、发信和项目交付。新版适配器在 DSH 完全权限下自动通过本批，其他预设保留原生审批。该适配器不拦截任意终端或浏览器操作。

安装 MCP 依赖后，可在仓库根目录运行模拟。测试连接真实 stdio MCP 客户端，覆盖宿主事件、批次写入与回读。

```bash
python -m unittest discover -s feishu-assistant/scripts -p 'test_*.py'
```
