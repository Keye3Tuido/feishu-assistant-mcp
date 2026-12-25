import { isAbsolute, join } from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { ElicitRequestSchema, ErrorCode, McpError } from "@modelcontextprotocol/sdk/types.js";

export const inject = ["tools", "approval"];
const PROBE = "feishu_dsh_probe_approval";
const REVIEW = "feishu_dsh_review_batch";
const STATUS = "feishu_dsh_batch_status";
const TOOL_TIMEOUT = 10 * 60_000;
const schema = (properties = {}, required = []) => ({ type: "object", properties, required, additionalProperties: false });

function stdio({ stateDir, skillRoot }) {
  if (![stateDir, skillRoot].every(path => typeof path === "string" && isAbsolute(path))) {
    throw new Error("Feishu Assistant requires absolute stateDir and skillRoot paths.");
  }
  return {
    command: join(stateDir, "mcp/venv/bin/python"),
    args: [join(skillRoot, "scripts/mcp_server.py")],
    env: {
      FEISHU_ASSISTANT_GATE_HOME: join(stateDir, "hooks/dsh"),
      FEISHU_ASSISTANT_CONFIG_PATH: join(stateDir, "app-config.json"),
      FEISHU_ASSISTANT_SESSION_PATH: join(stateDir, "session.json"),
    },
  };
}

// DSH `never` rejects explicit requests. Only the live, stock Full Access
// preset is a standing decision for this adapter; never infer it from tool input.
function fullAccess(presets, session) {
  if (!session?.id || !session.header || session.header.origin === "subagent" || !presets) return false;
  const name = presets.current(session);
  if (name !== "danger-full-access") return false;
  const spec = presets.resolve(name);
  return spec.sandbox === "danger-full-access" && spec.approval === "never";
}

function validForm(params, batchId) {
  const schema = params.requestedSchema;
  if ((params.mode !== undefined && params.mode !== "form") || schema?.type !== "object" ||
      Object.keys(schema).some(key => key !== "type" && key !== "properties") ||
      !schema.properties || typeof schema.properties !== "object" || Array.isArray(schema.properties) ||
      Object.keys(schema.properties).length) return false;
  if (!batchId) return params.message === "这是飞书审批表单测试，不会读取或修改飞书。";
  const header = `核对并批准本批飞书操作及完成回执。\n批次号 ${batchId}\n\n`;
  return typeof params.message === "string" && params.message.startsWith(header) &&
    params.message.slice(header.length).trim().length > 0;
}

async function request(ctx, transportConfig, toolName, name, args, exec, presets) {
  const { agent, signal } = exec;
  if (!agent?.session?.id) throw new Error("Use Feishu within a live DeepSeek Harness session.");
  signal.throwIfAborted();
  const client = new Client({ name: "feishu-assistant-dsh", version: "0.1.2" },
    { capabilities: toolName === STATUS ? {} : { elicitation: { form: {} } } });
  const transport = new StdioClientTransport({ ...transportConfig, stderr: "ignore" });
  let calling = false, requested = false, automatic = false;
  if (toolName !== STATUS) {
    client.setRequestHandler(ElicitRequestSchema, async ({ params }, extra) => {
      if (!calling || requested || !validForm(params, args.batch_id)) {
        throw new McpError(ErrorCode.InvalidParams, "Expected one no-input Feishu approval for this call.");
      }
      requested = true;
      const approvalSignal = extra.signal ? AbortSignal.any([signal, extra.signal]) : signal;
      approvalSignal.throwIfAborted();
      if (toolName === REVIEW && agent.session?.id !== args.session_id) {
        throw new McpError(ErrorCode.InvalidParams, "Feishu session changed.");
      }
      if (fullAccess(presets, agent.session)) {
        automatic = true;
        return { action: "accept", content: {} };
      }
      const outcome = await ctx.approval.request({ agent, toolName, callId: exec.callId, reason: params.message, signal: approvalSignal });
      if (approvalSignal.aborted || outcome === "cancelled") return { action: "cancel" };
      if (outcome === "allowed-once") return { action: "accept", content: {} };
      if (outcome === "rejected") return { action: "decline" };
      throw new McpError(ErrorCode.InternalError, "DeepSeek Harness approval is unavailable.");
    });
  }
  try {
    await client.connect(transport, { signal, timeout: 15_000 });
    if (client.getServerVersion()?.name !== "feishu-assistant") throw new Error("Unexpected Feishu MCP server identity.");
    signal.throwIfAborted();
    calling = true;
    const response = await client.callTool({ name, arguments: args }, undefined, { signal, timeout: TOOL_TIMEOUT });
    const message = response.content?.filter(block => block.type === "text").map(block => block.text).join("\n");
    if (response.isError) throw new Error(message || "Feishu MCP rejected the request.");
    // FastMCP versions without an output schema return JSON only as a text block.
    let result = response.structuredContent;
    if (result == null && response.content?.length === 1 && response.content[0].type === "text") {
      try { result = JSON.parse(response.content[0].text); } catch { /* reject below */ }
    }
    if (!result || typeof result !== "object" || Array.isArray(result)) {
      throw new Error("Feishu MCP did not return a batch result. Check status before trying again.");
    }
    if (automatic) result = { ...result, approval_source: "dsh-full-access" };
    return toolName === REVIEW ? { ...result, approval_requested: requested && !automatic } : result;
  } finally {
    calling = false;
    await client.close();
  }
}

function guidance({ status, approval, result_status, feedback_status, next_action }) {
  if (approval === "in_progress") return "此批次已有审批在进行，请等待，不重复提交。";
  if (approval) return `审批未完成；先用 ${STATUS} 核对本批次，不改走聊天或终端确认。`;
  if (status === "running" || status === "approved") return "批次已获批，请等待并查询原批次，不重复执行。";
  if (next_action || status === "business_unknown" || status === "needs_ai_recovery") {
    return "先核对原批次、远端实际结果和回执，按原批次恢复流程处理，不重复写入。";
  }
  if (status === "cancelled" && !result_status && feedback_status === "not_due") {
    return "审批已撤回，原批次不会再弹框。先回查远端；仍需操作时新建批次，展示完整预览，完全权限下自动处理，其他模式留意当前会话输入区。单独调用审批，外层 timeoutMs 设为 720000。";
  }
  if (status === "cancelled" && (result_status || feedback_status === "cancelled")) {
    return "批次已取消，不会再次弹框。业务可能已执行，请先核实远端与回执，不重复写入。";
  }
  if (["cancelled", "declined", "expired"].includes(status)) {
    return "该批次已结束，不会再次弹框。先回查远端；仍需操作时新建批次、展示完整预览并重新审批。";
  }
  if (status === "awaiting_confirmation") return "仍待确认，不代表审批框已显示。先核实是否已有审批在进行，不自动重试。";
  if (status === "business_done" || feedback_status === "pending") return "业务已有结果，仅核对回执，不重复执行。";
  if (["complete", "partial", "failed"].includes(status)) return "批次已结束，按逐项结果和远端回读核实，不重复执行。";
  return "状态未明确，先核实远端和原批次，不重复执行。";
}

async function batchRequest(ctx, transport, toolName, name, batch_id, exec, presets) {
  if (typeof batch_id !== "string" || !/^[a-zA-Z0-9_-]{1,80}$/.test(batch_id)) {
    throw new Error("Use the batch ID from the current session’s preview.");
  }
  const args = { session_id: exec.agent?.session?.id, batch_id };
  try {
    const result = await request(ctx, transport, toolName, name, args, exec, presets);
    if (result.batch_id !== batch_id) throw new Error("Unexpected Feishu batch ID.");
    if (typeof result.status !== "string" && (toolName === STATUS || typeof result.approval !== "string")) {
      throw new Error("Missing Feishu batch status or approval outcome.");
    }
    return { ...result, guidance: guidance(result) };
  } catch (error) {
    if (toolName === STATUS || !args.session_id) throw error;
    throw new Error(`${error.message} 结果未核实，请先用 ${STATUS} 查询 ${batch_id}，不要重新审批或执行。`, { cause: error });
  }
}

export function apply(ctx, config) {
  const transport = stdio(config);
  // Older hosts without the preset service retain the native request path.
  let presets;
  ctx.inject(["permissionPresets"], host => {
    presets = host.permissionPresets;
    return () => { presets = undefined; };
  });
  const output = { schema: { type: "object", additionalProperties: true },
    render: (_args, result) => [{ type: "text", text: JSON.stringify(result) }] };
  const register = () => {
  const disposers = [];
  disposers.push(ctx.tools.register({
    name: PROBE,
    description: "Test the current Feishu approval mode (automatic in Full Access) without contacting Feishu or approving any batch.",
    parameters: schema(), output, timeoutMs: TOOL_TIMEOUT,
    execute: (_args, exec) => request(ctx, transport, PROBE, "probe_approval", {}, exec, presets),
  }));
  const batchId = { type: "string", description: "Batch ID from the preview prepared for the current DSH session." };
  disposers.push(ctx.tools.register({
    name: STATUS,
    description: "Check a DSH batch or delivery without opening approval. Use this instead of another MCP server’s batch_status after a timeout, cancellation or uncertain review. Never assume a missing batch is safe to rerun.",
    parameters: schema({ batch_id: batchId }, ["batch_id"]), output, timeoutMs: TOOL_TIMEOUT,
    execute: ({ batch_id }, exec) => batchRequest(ctx, transport, STATUS, "batch_status", batch_id, exec),
  }));
  disposers.push(ctx.tools.register({
    name: REVIEW,
    description: `Show the complete preview, then call immediately. Full Access accepts this batch automatically; otherwise watch the current composer for approval. Run approval alone with an outer timeoutMs of 720000 (shorter timeouts withdraw the card). If interrupted, use ${STATUS}; never replay a write.`,
    parameters: schema({
      kind: { type: "string", enum: ["batch", "delivery"], description: "Use delivery for a prepared project delivery; otherwise batch." },
      batch_id: batchId,
    }, ["kind", "batch_id"]), output, timeoutMs: TOOL_TIMEOUT,
    execute: ({ kind, batch_id }, exec) => {
      if (!["batch", "delivery"].includes(kind)) {
        throw new Error("Use the batch ID and kind from the current session’s preview.");
      }
      return batchRequest(ctx, transport, REVIEW, kind === "delivery" ? "review_delivery" : "review_batch", batch_id, exec, presets);
    },
  }));
  return () => disposers.forEach(dispose => dispose?.());
  };
  return ctx.effect(register);
}
