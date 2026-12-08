# Feishu Assistant MCP · 飞书助手

为 Codex 或 Claude Code 绑定你自己的飞书企业自建应用。使用个人 OAuth 搜索聊天和文档、读取资料或管理云文档，通过同一个应用的机器人发送消息和操作回执。

## 安装与绑定

1. 从 [GitHub Releases](https://github.com/Keye3Tuido/feishu-assistant-mcp/releases/latest) 下载 `feishu-assistant.zip`。解压后，将其中的技能目录安装为 `~/.codex/skills/feishu-assistant` 或 `~/.claude/skills/feishu-assistant`。脚本使用 Python 3.9 或更新版本，适用于 macOS 和 Linux。
2. 新开会话，调用 `feishu-assistant` 并请它协助首次绑定。按[应用与授权](feishu-assistant/references/auth.md)启用并发布机器人，把应用凭证填写到本机的 `~/.feishu-assistant/app-config.json`，再完成本人 OAuth。
3. 搜索和读取使用已授权的账号。需要写入飞书或用机器人发信时，安装并核验对应的原生确认 Hook。 [Codex 安装](feishu-assistant/adapters/codex/INSTALL.md) · [Claude Code 安装](feishu-assistant/adapters/claude-code/INSTALL.md)

可直接编辑 [SKILL.md 的本地约定](feishu-assistant/SKILL.md)来设置常用目录、机器人展示名和反馈样式。安装 MCP 时会接入宿主常驻规则，指导每次新会话检查并下载 GitHub 新版。也可在 MCP 中主动检查并下载。自有飞书备份可单独配置。

企业内已有机器人时，可以[生成已绑定的私有 ZIP](feishu-assistant/references/update.md#生成已绑定的私有安装包)。接收者安装后用自己的飞书账号授权，无需另填 App Secret。

## 本地 MCP 和项目交付同步

用一条命令把 `feishu-assistant` 注册到 Codex 或 Claude Code，复用本机已授权的用户和机器人。可分页搜索文档及聊天、读取 Docx，并把有依据的交付结果同步到项目绑定的专用段落。每次写入和机器人回执使用同一批次的可复制确认。[MCP 安装和工作流指南](feishu-assistant/references/workflow.md)

安装 MCP 依赖后，可在仓库根目录运行模拟。测试连接真实 stdio MCP 客户端，覆盖宿主事件、批次写入与回读。

```bash
python -m unittest discover -s feishu-assistant/scripts -p 'test_*.py'
```
