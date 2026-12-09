# 批次执行器

使用原生适配时，以绝对 Python 路径运行该适配登记的入口，保持状态目录及会话一致。`scripts/gate.py` 仅用于已将它登记为入口的通用宿主接入，不能与另一适配入口混用。批准来自宿主对 MCP 表单的有效回包或原生可信用户事件。宿主接入见 [host-integration.md](host-integration.md)。

- `prepare <plan.json>` 在本地核对已绑定的应用和用户，输出完整预览、摘要及原生文本确认所用的 `confirmation`。计划设 `approval: "mcp"` 时，展示预览后调用同会话 `review_batch`，由客户端处理无输入表单。未指定审批方式时使用宿主真实用户事件。
- `read <request.json>`：可选的只读 API 辅助入口，输入为 `method/path/body`；支持 GET 查询及明确识别的只读 POST。读取也可以直接使用官方 API，无需安装或验证此入口、登记确认批次。凭证与身份校验仍按正文执行。
- `run <批次ID>`：只执行已确认的不可变脚本与输入快照；成功运行且结果明确时发送获批反馈。脚本异常、结果缺失或非法、进程中断和脚本自报未知时，保存现场为 `needs_ai_recovery`，由 AI 接管；不会自动发送未知反馈或重跑。
- `resume <批次ID>`：仅用于预先启用 `checkpointed=true` 且已有逐步回执的未成功批次。先校验原确认、有效期和全部文件摘要，再运行原脚本；已完成步骤经回读核验后跳过。脚本、输入或影响范围变化时重新确认，不能手改批准状态或回执。
- `retry-feedback <批次ID>`：AI 先核查原反馈。明确失败且未产生消息时，沿用原 UUID、收信人和正文重试；已知消息 ID 时，仅按原确认更新同一消息。首次发送结果未知时禁用该入口，不能改为发送新消息。报告结果不要求业务脚本仍存在或写入确认仍在有效期内。
- `resolve-recovery <批次ID> <核验JSON>`：AI 按 [异常接管](recovery.md) 完成独立回查后提交证据和结果。入口沿用原确认发送反馈，不执行业务脚本；取消的批次拒绝，重复提交拒绝。报告已经执行的结果不受原写入有效期和原脚本文件是否仍存在的限制。
- `status`：读取本机批次状态。`probe <任意标记>` 仅用于无副作用的宿主拦截验证；正常结果必须是宿主拒绝调用，不能出现 `PROBE_RAN_WITHOUT_HOST_INTERCEPTION`。

`plan.json` 包含 `id/session_id/expires_at/preview/argv/files/result_path/identity/feedback`，可增加 `approval:"mcp"` 或 `checkpointed:true`。`approval` 选择审批入口。有效期最长 24 小时；`preview` 必须包含前文要求的位置、权限、完整内容及回馈预览，展示 `prepare` 返回的完整内容，包括自动附加的续做/原反馈更新策略。`argv` 是不经 shell 解释的参数数组，执行脚本、运行实现、依赖代码、输入和附件全部列入 `files`，每项为绝对 `path` 及 `sha256`。`identity` 为已核实的 `open_id/tenant_key/name`。`feedback` 为本人 `receive_id`、固定 `uuid` 和带真实 @ 署名的 `template`；模板仅使用 `{result_status}`、`{item_results}`、`{actual_links}`、`{failure_reason}` 四个结果占位符。执行器会把锁定的绝对 `result_path` 通过 `FEISHU_RESULT_PATH` 注入业务脚本；业务脚本必须使用该值写入四个结果字段，不能另行拼接文件名。该输出与不可变输入分开，首次执行前不得存在，续做前自动归档旧结果。结果状态只允许“成功／部分成功／失败／结果未知”；脚本负责回读内容、位置和权限以支持这些结论。`status` 分别输出 `lifecycle/result_status/feedback_status/attempt`，历史批次也按实际业务结果展示。结果为“结果未知”时批次暂停，`resume` 不得重新执行原业务脚本；必须先完成独立回查并在原确认范围内形成新的、可核验的续做步骤。

执行器会将私有配置中的 `app_id` 与已核实的 `identity` 一并写入批次摘要，输入计划无需填写 `app_id`。执行、续做和反馈使用同一绑定。业务脚本从 `gate_core.credentials()` 获取该次绑定的凭证，或使用同一应用下经核实的 OAuth 凭证。换绑后，旧批次的记录仍可核查。旧版缺少应用绑定的未执行批次需重新准备和确认，已执行批次按原应用查询结果。

### 逐步执行契约

复杂操作由 AI 分步规划和核验；脚本用于固定请求、摘要及回执等基础动作。AI 规划的请求仍须在确认清单和不可变输入中具体列明。脚本失败交由 AI 只读回查，不要求 AI 反复修复原脚本才能判断业务结果；需要改变待执行实现或影响范围时，按确认规则准备新批次。

脚本通过 `steps = Checkpoints()` 读取执行器提供的当前批次，并用 `steps.step(key, request, inspect, mutate)` 包裹每个远端变更；依赖前一步的 ID 从返回结果取得。`key` 在批次内唯一，`request` 包含实际方法、目标、完整参数及输入摘要，不得遗漏会改变副作用的参数；执行器保存其摘要和逐步回执。所有回读、写入及参数生成代码均在原确认的文件快照中，不能临时替换回调或修改回执。

- `inspect(receipt)` 只读核查，返回 `{'state':'done','result':核实结果}`、`{'state':'absent'}`、`{'state':'conflict'}` 或 `{'state':'unknown'}`。已完成且仍符合原目标时返回 `done`，执行器跳过写入；核查失败、分页不全、权限不足、内容或位置冲突返回 `unknown/conflict` 并停止。
- `absent` 必须来自具体对象或接口的权威核查；搜索未命中不证明没有副作用。已有请求回执时，只有证明该请求已经结束且效果不存在，才能额外返回 `retry_safe:true`；超时后可能仍在执行时保持 `unknown`。已获成功 API 回执但回读不见结果时停止核查，不重做该步骤。
- `mutate()` 执行该步的一次固定请求并返回飞书响应。调用前落盘 `sending`，随后保存明确响应；响应丢失保持 `unknown`，不能直接重试。已有 `verified` 步骤回读不符时视为冲突。每次续做保存历史业务结果、执行输出和反馈回执，旧版无逐步回执批次保持单次执行。
