<!-- feishu-assistant:start -->
## Feishu Assistant

- 新会话开工前及用户主动要求时调用 `feishu-assistant` MCP 的 `check_updates`，下载并校验新版。MCP 不可用或宿主要求审批时，按 `<FEISHU_SKILL_ROOT>/SKILL.md` 的版本检查步骤执行。
- 飞书任务按上述技能执行。只读直接做。写入和发信先预览并附批次参考供核对，由同会话无输入 MCP 表单取得批准。完成后回读，结果未知先核验。
<!-- feishu-assistant:end -->
