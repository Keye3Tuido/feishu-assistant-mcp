// Exercise the registered tools with an isolated SDK double, not a live profile.
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { after, before, test } from 'node:test';

// The bundle's SDK is installed by DSH, not by the Python test suite.
const mock = registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith('@modelcontextprotocol/sdk/')) return { url: import.meta.url, shortCircuit: true };
    return next(specifier, context);
  },
});
export const ElicitRequestSchema = {}, ErrorCode = {}, McpError = class extends Error {
  constructor(code, message) { super(message); this.code = code; }
};
export class StdioClientTransport { constructor(config) { this.env = config.env; } }
export class Client {
  constructor(_, options) { this.capabilities = options.capabilities; }
  setRequestHandler(_, handler) { this.handler = handler; }
  async connect(transport) { this.env = transport.env; }
  getServerVersion() { return { name: 'feishu-assistant' }; }
  async callTool(call) {
    const value = await answer(this, call);
    return value.content ? value : { structuredContent: value };
  }
  async close() {}
}
const tools = new Map();
let answer, dispose, prompts = 0;
const exec = { callId: 'review-id', agent: { session: { id: 'live', header: {} } }, signal: new AbortController().signal };
const review = (args, call) => tools.get('feishu_dsh_review_batch').execute(args, call);
const status = (args, call) => tools.get('feishu_dsh_batch_status').execute(args, call);

const probe = call => tools.get("feishu_dsh_probe_approval").execute({}, call);
const batchForm = id => ({ message: `核对并批准本批飞书操作及完成回执。\n批次号 ${id}\n\n预览与回执`,
  requestedSchema: { type: "object", properties: {} } });
const session = exec.agent.session;
const full = "danger-full-access";
const spec = { sandbox: full, approval: "never" };
let current = "workspace-write", preset = spec, manual = "cancelled", detach, attach;
const presets = {
  current(value) { assert.equal(value, session); return current; },
  resolve(name) { assert.equal(name, full); return preset; },
};

// Import after this fixture module has initialized the mock SDK exports.
before(async () => {
  const { apply } = await import('./index.js');
  mock.deregister();
  dispose = apply({
    inject(keys, fn) { assert.deepEqual(keys, ["permissionPresets"]); attach = () => { detach = fn({ permissionPresets: presets }); }; attach(); },
    tools: { register(tool) { tools.set(tool.name, tool); return () => tools.delete(tool.name); } },
    approval: { request({ callId }) { assert.equal(callId, exec.callId); prompts++; return manual; } },
    effect: fn => fn(),
  }, { stateDir: '/isolated', skillRoot: '/skill' });
});
after(() => { dispose(); assert.equal(tools.size, 0); });
const args = { batch_id: 'backup-230', kind: 'batch' };

test('cancel, query and replay all use the DSH session; no second form', async () => {
  const methods = [];
  answer = async (client, call) => {
    methods.push(call.name);
    assert.equal(client.env.FEISHU_ASSISTANT_GATE_HOME, '/isolated/hooks/dsh');
    assert.deepEqual(call.arguments, { session_id: 'live', batch_id: args.batch_id });
    if (call.name === 'batch_status') {
      assert.deepEqual(client.capabilities, {});
      assert.equal(client.handler, undefined);
    } else if (methods.length === 1) {
      const params = batchForm(args.batch_id);
      assert.equal((await client.handler({ params }, {})).action, 'cancel');
    }
    return { batch_id: args.batch_id, status: 'cancelled', feedback_status: 'not_due' };
  };
  assert.equal((await review(args, exec)).approval_requested, true);
  const saved = await status({ ...args, session_id: 'other' }, exec);
  assert.equal(saved.status, 'cancelled');
  assert.match(saved.guidance, /新建批次.*输入区.*720000/);
  assert.match(tools.get('feishu_dsh_review_batch').description, /720000/);
  assert.equal((await review(args, exec)).approval_requested, false);
  assert.equal(prompts, 1);
  assert.deepEqual(methods, ['review_batch', 'batch_status', 'review_batch']);
});

test('accept a single JSON text result, reject ambiguous or broken output', async () => {
  const record = { batch_id: args.batch_id, status: 'complete', feedback_status: 'success' };
  const block = { type: 'text', text: JSON.stringify(record) };
  answer = () => ({ content: [block] });
  assert.equal((await status(args, exec)).status, 'complete');
  answer = () => ({ content: [{ type: 'text', text: JSON.stringify({ batch_id: args.batch_id }) }] });
  await assert.rejects(status(args, exec), /Missing Feishu batch status/);
  for (const bad of [[block, block], [{ type: 'text', text: 'not JSON' }], [{ type: 'text', text: '[]' }]]) {
    answer = () => ({ content: bad });
    await assert.rejects(status(args, exec), /batch result/);
  }
  answer = () => ({ isError: true, content: [block] });
  await assert.rejects(status(args, exec), /complete/);
});

test('delivery timeout points to the native query, no fallback or re-execution', async () => {
  const calls = [];
  answer = async (_, call) => { calls.push(call.name); throw new Error('timeout'); };
  await assert.rejects(review({ ...args, kind: 'delivery' }, exec), /timeout.*feishu_dsh_batch_status.*backup-230/);
  await assert.rejects(status(args, exec), /timeout/);
  await assert.rejects(status(args, { ...exec, agent: {} }), /live/);
  await assert.rejects(status({ batch_id: '../other' }, exec), /batch ID/);
  assert.deepEqual(calls, ['review_delivery', 'batch_status']);
});

test('preserve recovery instructions and distinguish cancellation after a write', async () => {
  for (const result of [{ status: 'cancelled', result_status: '成功' },
    { status: 'business_done', next_action: 'ai_audit_feedback' }, { status: 'running' }]) {
    answer = () => ({ ...result, batch_id: args.batch_id });
    const saved = await status(args, exec);
    assert.equal(saved.next_action, result.next_action);
    assert.doesNotMatch(saved.guidance, /新建批次/);
  }
  answer = () => ({ batch_id: 'another', status: 'complete' });
  await assert.rejects(status(args, exec), /Unexpected Feishu batch ID/);
});
test("check live permission at form time; no prompt for batch or delivery in Full Access", async () => {
  const before = prompts;
  answer = async (client, call) => {
    assert.equal(call.arguments.session_id, session.id);
    const form = { params: batchForm(args.batch_id) };
    current = full;
    assert.deepEqual(await client.handler(form, {}), { action: "accept", content: {} });
    await assert.rejects(client.handler(form, {}), /no-input/);
    return { batch_id: args.batch_id, status: "complete" };
  };
  for (const kind of ["batch", "delivery"]) {
    current = "workspace-write";
    const result = await review({ ...args, kind }, exec);
    assert.equal(result.approval_source, "dsh-full-access");
    assert.equal(result.approval_requested, false);
  }
  assert.equal(prompts, before);
});

test("only the stock full preset qualifies; native decisions stay final", async () => {
  answer = async (client, call) => {
    const { action } = await client.handler({ params: batchForm(call.arguments.batch_id) }, {});
    return { batch_id: args.batch_id, approval: action };
  };
  for (const [key, knobs] of [["custom", spec], ["auto", spec], ["workspace-write", spec],
    [full, { ...spec, approval: "ask" }], [full, { ...spec, sandbox: "read-only" }]]) {
    current = key; preset = knobs; manual = "rejected";
    const r = await review({ ...args, full_access: true }, exec);
    assert.equal(r.approval, "decline");
    assert.equal(r.approval_source, undefined);
  }
  preset = spec; current = full;
  const child = { ...exec, agent: { session: { id: session.id, header: { origin: "subagent" } } } };
  assert.equal((await review(args, child)).approval, "decline");
  detach();
  assert.equal((await review(args, exec)).approval, "decline");
  manual = "unavailable";
  await assert.rejects(review(args, exec), /approval is unavailable/);
  manual = "allowed-once";
  assert.equal((await review(args, exec)).approval, "accept");
  attach(); manual = "cancelled";
});

test("reject wrong forms and abort before applying any standing decision", async () => {
  current = full; const before = prompts;
  const good = batchForm(args.batch_id);
  for (const form of [batchForm("other"), { ...good, mode: "url" },
    { ...good, requestedSchema: { ...good.requestedSchema, additionalProperties: true } }, { ...good, message: `other\n批次号 ${args.batch_id}\n` },
    { ...good, requestedSchema: { type: "object", properties: { text: {} } } }]) {
    answer = client => client.handler({ params: form }, {});
    await assert.rejects(review(args, exec), /no-input/);
  }
  answer = client => client.handler({ params: good }, { signal: AbortSignal.abort() });
  await assert.rejects(review(args, exec), /aborted/);
  answer = async client => {
    const params = { ...good, message: "这是飞书审批表单测试，不会读取或修改飞书。" };
    const { action } = await client.handler({ params }, {});
    return { approval: action };
  };
  assert.deepEqual(await probe(exec), { approval: "accept", approval_source: "dsh-full-access" });
  assert.equal(prompts, before);
  current = "workspace-write";
  assert.deepEqual(await probe(exec), { approval: "cancel" });
  assert.equal(prompts, before + 1);
});
test("mode revocation and cancellation never turn a pending host decision into acceptance", async () => {
  current = full; const before = prompts;
  answer = async (client, call) => {
    current = "workspace-write"; // Downgrade after connect, before the form arrives.
    const form = { params: batchForm(call.arguments.batch_id) };
    assert.equal((await client.handler(form, {})).action, "cancel");
    await assert.rejects(client.handler(form, {}), /no-input/);
    return { batch_id: args.batch_id, status: "cancelled" };
  };
  assert.equal((await review(args, exec)).approval_requested, true);
  assert.equal(prompts, before + 1);
});

test("an in-progress or completed review never opens another host request", async () => {
  const before = prompts;
  for (const outcome of [{ approval: "in_progress" }, { status: "complete" }]) {
    answer = () => ({ batch_id: args.batch_id, ...outcome });
    const saved = await review(args, exec);
    assert.equal(saved.approval_requested, false);
    assert.match(saved.guidance, /不重复/);
  }
  assert.equal(prompts, before);
});
