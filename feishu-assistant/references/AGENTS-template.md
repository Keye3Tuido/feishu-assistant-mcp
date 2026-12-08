<!-- feishu-assistant:start -->
## Feishu Assistant

- 新会话开工前及用户主动要求时调用 `feishu-assistant` MCP 的 `check_updates`，下载并校验新版。MCP 不可用或宿主要求审批时，按 `<FEISHU_SKILL_ROOT>/SKILL.md` 的版本检查步骤执行。
- 飞书任务按上述技能执行。只读直接做。写入和发信须预览并提供可复制确认行，凭同会话原文确认执行。完成后回读，结果未知先核验，禁止盲重试。
<!-- feishu-assistant:end -->
