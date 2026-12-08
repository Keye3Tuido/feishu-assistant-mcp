# 飞书文档助手通用版

为 Codex 或 Claude Code 绑定你自己的飞书企业自建应用。使用个人 OAuth 搜索聊天和文档、读取资料或管理云文档，通过同一个应用的机器人发送消息和操作回执。

## 安装与绑定

1. 从 GitHub Releases 下载 `feishu-doc-assistant-portable.zip`。解压后，将整个 `feishu-doc-assistant-portable` 目录放入宿主的技能目录，例如 Codex 的 `~/.codex/skills/` 或 Claude Code 的 `~/.claude/skills/`。脚本使用 Python 3.9 或更新版本，适用于 macOS 和 Linux。
2. 新开会话，调用 `feishu-doc-assistant-portable` 并请它协助首次绑定。按[应用与授权](feishu-doc-assistant-portable/references/auth.md)启用并发布机器人，把应用凭证填写到本机的 `~/.feishu-doc-assistant-portable/app-config.json`，再完成本人 OAuth。
3. 搜索和读取使用已授权的账号。需要写入飞书或用机器人发信时，安装并核验对应的原生确认 Hook。 [Codex 安装](feishu-doc-assistant-portable/adapters/codex/INSTALL.md) · [Claude Code 安装](feishu-doc-assistant-portable/adapters/claude-code/INSTALL.md)

可直接编辑 [SKILL.md 的本地约定](feishu-doc-assistant-portable/SKILL.md)来设置常用目录、机器人展示名和反馈样式。更新默认关闭，使用者可配置自己的飞书备份。
