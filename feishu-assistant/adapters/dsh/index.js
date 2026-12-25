import { isAbsolute, join } from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { ElicitRequestSchema, ErrorCode, McpError } from "@modelcontextprotocol/sdk/types.js";

export const inject = ["tools", "approval"];
const PROBE = "feishu_dsh_probe_approval";
const REVIEW = "feishu_dsh_review_batch";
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

async function request(ctx, transportConfig, toolName, name, args, exec) {
  const { agent, signal } = exec;
  if (!agent?.session?.id) throw new Error("Use Feishu approval within a live DeepSeek Harness session.");
  signal.throwIfAborted();
  const client = new Client({ name: "feishu-assistant-dsh", version: "0.1.0" },
    { capabilities: { elicitation: { form: {} } } });
  const transport = new StdioClientTransport({ ...transportConfig, stderr: "ignore" });
  let requested = false;
  client.setRequestHandler(ElicitRequestSchema, async ({ params }, extra) => {
    if (requested || (params.mode !== undefined && params.mode !== "form") ||
        params.requestedSchema?.type !== "object" || !params.requestedSchema.properties ||
        Object.keys(params.requestedSchema.properties).length || params.requestedSchema.required?.length ||
        (args.batch_id && !params.message.includes(`\n批次号 ${args.batch_id}\n`))) {
      throw new McpError(ErrorCode.InvalidParams, "Expected one no-input Feishu approval for this call.");
    }
    requested = true;
    const approvalSignal = extra.signal ? AbortSignal.any([signal, extra.signal]) : signal;
    approvalSignal.throwIfAborted();
    const outcome = await ctx.approval.request({ agent, toolName, reason: params.message, signal: approvalSignal });
    if (approvalSignal.aborted || outcome === "cancelled") return { action: "cancel" };
    if (outcome === "allowed-once") return { action: "accept", content: {} };
    if (outcome === "rejected") return { action: "decline" };
    throw new McpError(ErrorCode.InternalError, "DeepSeek Harness approval is unavailable.");
  });
  try {
    await client.connect(transport, { signal, timeout: 15_000 });
    if (client.getServerVersion()?.name !== "feishu-assistant") throw new Error("Unexpected Feishu MCP server identity.");
    signal.throwIfAborted();
    const response = await client.callTool({ name, arguments: args }, undefined, { signal, timeout: TOOL_TIMEOUT });
    const message = response.content?.filter(block => block.type === "text").map(block => block.text).join("\n");
    if (response.isError) throw new Error(message || "Feishu MCP rejected the request.");
    const result = response.structuredContent;
    if (!result || typeof result !== "object" || Array.isArray(result)) {
      throw new Error("Feishu MCP did not return a batch result. Check status before trying again.");
    }
    return result;
  } finally {
    await client.close();
  }
}

export function apply(ctx, config) {
  const transport = stdio(config);
  const output = { schema: { type: "object", additionalProperties: true },
    render: (_args, result) => [{ type: "text", text: JSON.stringify(result) }] };
  const register = () => {
  const disposers = [];
  disposers.push(ctx.tools.register({
    name: PROBE,
    description: "Test the native Feishu approval dialog without contacting Feishu or approving any batch.",
    parameters: schema(), output, timeoutMs: TOOL_TIMEOUT,
    execute: (_args, exec) => request(ctx, transport, PROBE, "probe_approval", {}, exec),
  }));
  disposers.push(ctx.tools.register({
    name: REVIEW,
    description: "After showing the complete Feishu operation and feedback preview, request one native approval for this DSH session. If execution is uncertain, check batch status instead of repeating the review.",
    parameters: schema({
      kind: { type: "string", enum: ["batch", "delivery"], description: "Use delivery for a prepared project delivery; otherwise batch." },
      batch_id: { type: "string", description: "Batch ID from the preview prepared for the current DSH session." },
    }, ["kind", "batch_id"]), output, timeoutMs: TOOL_TIMEOUT,
    execute: ({ kind, batch_id }, exec) => {
      if (!["batch", "delivery"].includes(kind) || typeof batch_id !== "string" || !batch_id || /[\r\n]/.test(batch_id)) {
        throw new Error("Use the batch ID and kind from the current session’s preview.");
      }
      return request(ctx, transport, REVIEW, kind === "delivery" ? "review_delivery" : "review_batch",
        { session_id: exec.agent?.session?.id, batch_id }, exec);
    },
  }));
  return () => disposers.forEach(dispose => dispose?.());
  };
  return ctx.effect(register);
}
