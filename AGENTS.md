# Feishu Assistant MCP

- 新会话和用户要求更新时按[技能](feishu-assistant/SKILL.md#会话启动时的版本检查与更新)检查、下载并校验新版。
- 真实飞书写入和发信须预览，附可复制的批次参考。MCP 交由同会话无输入表单审批，收到接受回包后执行并回读。通用写入按[执行规则](feishu-assistant/SKILL.md#执行规则)核验 Hook。发布前通过[验收清单](feishu-assistant/references/workflow.md#发布验收)。
