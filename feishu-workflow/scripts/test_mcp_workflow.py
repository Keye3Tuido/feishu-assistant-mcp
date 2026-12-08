"""Run the real stdio protocol, native Hook and worker against a local Feishu fixture."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest

try:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
except ImportError:
    ClientSession = None

SOURCE = Path(__file__).resolve().parents[1]
FAKE = """
import json
import os
from pathlib import Path
import urllib.request

def reply(req, timeout):
    if req.full_url == 'https://api.github.com/repos/Keye3Tuido/feishu-workflow-mcp/releases/latest':
        return Reply({'tag_name': 'v1.5.4'})
    path = req.full_url.split('/open-apis', 1)[1]
    method = req.get_method()
    state_file = Path(os.environ['WORKFLOW_TEST_STATE'])
    state = json.loads(state_file.read_text())
    state['requests'].append([method, path])
    data = {}
    code = 0
    fail = False
    payload = json.loads(req.data) if req.data else {}
    if path == '/authen/v1/user_info':
        data = state['identity']
    elif path == '/auth/v3/tenant_access_token/internal':
        state_file.write_text(json.dumps(state))
        return Reply({'code': 0, 'tenant_access_token': 'fixture-token'})
    elif path.startswith(('/search/v2/', '/im/v1/messages/search')):
        if 'page_token' in payload or 'page_token=' in path:
            data = {'items': [{'id': 'last'}], 'has_more': False}
        else:
            data = {'items': [{'id': 'first'}], 'has_more': True, 'page_token': 'next'}
    elif path.endswith('/raw_content'):
        data = {'content': state['text']}
    elif path == '/docx/v1/documents/doc1':
        data = {'document': {'title': 'Delivery', 'revision_id': state['revision']}}
    elif '/blocks/block1?' in path:
        received_revision = int(path.split('=')[-1])
        if received_revision != state['revision']:
            code = 999
        elif method == 'PATCH':
            state['writes'] += 1
            state['revision'] += 1
            state['text'] = payload['update_text_elements']['elements'][0]['text_run']['content']
            fail = state.get('timeout', False)
        else:
            data = {'block': {'block_id': 'block1', 'block_type': 2,
                              'text': {'elements': [{'text_run': {'content': state['text']}}]}}}
    elif method == 'POST' and path.startswith('/im/v1/messages?'):
        state['receipts'] += 1
        fail = state.get('receipt_timeout', False)
        if state.get('reject_receipt'):
            code = 12345
            state['reject_receipt'] = False
        else:
            data = {'message_id': 'fixture-message'}
    else:
        raise AssertionError((method, path))
    state_file.write_text(json.dumps(state))
    if fail:
        raise TimeoutError('simulated loss after patch')
    return Reply({'code': code, 'data': data})

class Reply:
    def __init__(self, value):
        self.value = value

    def read(self, size=-1):
        return json.dumps(self.value).encode()[:size] if size >= 0 else json.dumps(self.value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

urllib.request.urlopen = reply
"""


@unittest.skipUnless(ClientSession, 'MCP dependency not installed')
class MCPWorkflowTests(unittest.TestCase):
    def test_real_stdio_host_approval_conflict_and_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            asyncio.run(self.simulate(Path(temporary)))

    async def simulate(self, root):
        installed = root / 'skill'
        shutil.copytree(SOURCE, installed, ignore=shutil.ignore_patterns('__pycache__'))
        scripts = installed / 'scripts'
        (scripts / 'sitecustomize.py').write_text(textwrap.dedent(FAKE))
        config = root / 'app.json'
        session = root / 'session.json'
        state = root / 'remote.json'
        identity = {'open_id': 'ou_fake', 'name': 'Example User', 'tenant_key': 'fixture-tenant'}
        config.write_text(json.dumps({'app_id': 'fixture-app', 'app_secret': 'fixture-secret', 'tenant_key': 'fixture-tenant'}))
        cached_identity = {key: identity[key] for key in ('open_id', 'tenant_key')}
        session.write_text(json.dumps({'app_id': 'fixture-app', 'identity': cached_identity, 'tokens': {
            'access_token': 'fixture-user-token', 'expires_at': 4_000_000_000,
        }}))
        state.write_text(json.dumps({'identity': identity, 'revision': 7, 'text': 'old', 'writes': 0,
                                     'receipts': 0, 'requests': []}))
        env = {**os.environ, 'PYTHONPATH': str(scripts), 'WORKFLOW_TEST_STATE': str(state),
               'FEISHU_PORTABLE_CONFIG_PATH': str(config), 'FEISHU_PORTABLE_SESSION_PATH': str(session)}
        setup = subprocess.run([sys.executable, str(scripts / 'delivery.py'), 'bind', str(root),
                                'https://example.feishu.cn/docx/doc1', 'block1'],
                               env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(setup.stdout)['revision'], 7)
        hook_home = root / 'hooks'
        hook_config = root / 'hooks.json'
        hook_id = 'feishu-workflow-confirmation-feedback-gate'
        old_hook_id = 'feishu-doc-assistant-confirmation-feedback-gate'
        hook_config.write_text(json.dumps({'hooks': {'UserPromptSubmit': [
            {'hooks': [{'type': 'command', 'command': 'old-command', 'statusMessage': old_hook_id, 'enabled': False}]},
            {'hooks': [{'type': 'command', 'command': 'unrelated.py'}]},
        ], 'SessionStart': [{'hooks': [
            {'type': 'command', 'command': 'old-command', 'statusMessage': old_hook_id},
            {'type': 'command', 'command': 'unrelated-start.py'},
        ]}], 'Stop': [{'hooks': [{'type': 'command', 'command': 'old-command', 'statusMessage': old_hook_id}]}],
            'PostToolUse': [{'matcher': '.*', 'hooks': [
                {'type': 'command', 'command': 'old-command', 'statusMessage': old_hook_id},
            ]}]}}))
        codex_install = [sys.executable, str(installed / 'adapters/codex/install.py'),
                         '--hook-config', str(hook_config), '--runtime-dir', str(hook_home)]
        refused = subprocess.run(codex_install, env=env, capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(old_hook_id, hook_config.read_text())
        state_dir = hook_home / 'state'
        state_dir.mkdir(parents=True)
        marker = state_dir / 'migration-marker'
        marker.write_text('preserve me')
        subprocess.run(codex_install + ['--replace-bound-hook', '--config', str(config), '--session', str(session)],
                       env=env, capture_output=True, check=True)
        repeat = subprocess.run(codex_install, env=env, capture_output=True, text=True, check=True)
        self.assertFalse(json.loads(repeat.stdout)['changed'])
        self.assertEqual(marker.read_text(), 'preserve me')
        handlers = json.loads(hook_config.read_text())['hooks']
        self.assertEqual(len(handlers['UserPromptSubmit']), 2)
        self.assertFalse(handlers['UserPromptSubmit'][0]['hooks'][0]['enabled'])
        self.assertEqual(handlers['UserPromptSubmit'][1]['hooks'][0]['command'], 'unrelated.py')
        self.assertEqual(handlers['SessionStart'], [{'hooks': [{'type': 'command', 'command': 'unrelated-start.py'}]}])
        self.assertNotIn('Stop', handlers)
        self.assertNotIn('PostToolUse', handlers)
        for event in ('UserPromptSubmit', 'PreToolUse'):
            groups = handlers[event]
            self.assertEqual(groups[0]['hooks'][0]['statusMessage'], hook_id)
            self.assertNotIn(old_hook_id, groups[0]['hooks'][0]['command'])
        request = root / 'read.json'
        request.write_text(json.dumps({'path': '/docx/v1/documents/doc1/raw_content'}))
        cli_env = {key: value for key, value in env.items() if not key.startswith('FEISHU_PORTABLE_')}
        cli_read = subprocess.run([sys.executable, str(hook_home / (hook_id + '.py')), 'read', str(request)],
                                  env=cli_env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(cli_read.stdout)['data']['content'], 'old')
        env['FEISHU_PORTABLE_GATE_HOME'] = str(hook_home)
        params = StdioServerParameters(command=sys.executable, args=[str(scripts / 'mcp_server.py')], env=env)

        def read_state():
            return json.loads(state.read_text())

        def update_state(**values):
            state.write_text(json.dumps({**read_state(), **values}))

        def native(event, **data):
            raw = json.dumps({'hook_event_name': event, 'session_id': 'host-session', **data})
            command = handlers[event][0]['hooks'][0]['command']
            completed = subprocess.run(shlex.split(command), input=raw, env=env,
                                       capture_output=True, text=True, check=True)
            return json.loads(completed.stdout)

        claude_home = root / 'claude-hooks'
        claude_config = root / 'claude.json'
        claude_config.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
            {'type': 'command', 'command': 'python /tmp/' + old_hook_id + '.py'},
            {'type': 'command', 'command': 'unrelated.py'},
        ]}]}}))
        claude_install = [sys.executable, str(installed / 'adapters/claude-code/install.py'),
                          '--hook-config', str(claude_config), '--runtime-dir', str(claude_home)]
        self.assertNotEqual(subprocess.run(claude_install, env=env, capture_output=True).returncode, 0)
        subprocess.run(claude_install + ['--config', str(config), '--session', str(session)],
                       env=env, capture_output=True, check=True)
        repeat = subprocess.run(claude_install, env=env, capture_output=True, text=True, check=True)
        self.assertFalse(json.loads(repeat.stdout)['changed'])
        claude_handlers = json.loads(claude_config.read_text())['hooks']
        command = claude_handlers['UserPromptSubmit'][0]['hooks'][0]['command']
        self.assertIn(hook_id + '.py', command)
        self.assertEqual(claude_handlers['SessionStart'][0]['hooks'], [{'type': 'command', 'command': 'unrelated.py'}])
        self.assertEqual(set(claude_handlers), {'SessionStart', 'UserPromptSubmit', 'PreToolUse'})
        self.assertTrue((claude_home / (hook_id + '.py')).is_file())
        claude_read = subprocess.run([sys.executable, str(claude_home / (hook_id + '.py')), 'read', str(request)],
                                     env=cli_env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(claude_read.stdout)['data']['content'], 'old')
        claude_prompt = subprocess.run(shlex.split(command), input=json.dumps({
            'hook_event_name': 'UserPromptSubmit', 'session_id': 'claude-session', 'prompt': 'hello',
        }), env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(claude_prompt.stdout), {})

        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            hello = await client.initialize()
            self.assertEqual(hello.server_info.name, 'feishu-workflow')
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertEqual(len(tools), 12)
            self.assertTrue(tools['delivery_status'].annotations.read_only_hint)
            self.assertFalse(tools['apply_delivery'].annotations.read_only_hint)
            self.assertEqual(native('UserPromptSubmit', prompt='hello'), {})

            async def call(name, args=None, error=None):
                reply = await asyncio.wait_for(client.call_tool(name, args or {}), timeout=10)
                if error:
                    self.assertTrue(reply.is_error, reply)
                    self.assertIn(error, reply.content[0].text)
                    return
                self.assertFalse(reply.is_error, reply)
                return reply.structured_content or json.loads(reply.content[0].text)

            self.assertTrue((await call('binding_status', {'verify': True}))['app_token_available'])
            self.assertEqual((await call('check_updates'))['status'], 'latest')
            self.assertEqual((await call('get_document', {'document_id': 'doc1'}))['content'], 'old')
            for name in ('search_documents', 'search_messages'):
                first = await call(name, {'query': 'delivery'})
                self.assertTrue(first['has_more'])
                self.assertFalse((await call(name, {'query': 'delivery', 'page_token': first['page_token']}))['has_more'])

            async def prepare(content):
                next_args = {'project': str(root), 'session_id': 'host-session', 'content': content,
                             'evidence': ['https://example.org/releases/1']}
                return await call('prepare_delivery', next_args)

            def approval(preview):
                return native('UserPromptSubmit', prompt=preview['confirmation'], turn_id='host-turn')

            def apply_args(preview):
                return {'session_id': 'host-session', 'batch_id': preview['batch_id']}

            preview = await prepare('ready')
            self.assertIn('old', preview['preview'])
            self.assertEqual(native('PreToolUse', tool_name='mcp__feishu-workflow__prepare_delivery',
                                    tool_input={'session_id': 'host-session'}), {})
            denied = native('PreToolUse', tool_name='mcp__feishu-workflow__apply_delivery',
                            tool_input={'session_id': 'other'})
            self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
            before = read_state()['requests']
            await call('apply_delivery', apply_args(preview), error='not approved')
            await call('apply_delivery', {**apply_args(preview), 'session_id': 'other'}, error='this session')
            self.assertEqual(read_state()['requests'], before)
            self.assertRegex(preview['confirmation'], r'^确认飞书 [a-f0-9]{32} [a-f0-9]{12}$')
            self.assertIn('已登记确认', native('UserPromptSubmit', prompt='\x60\x60\x60\n' +
                                               preview['confirmation'] + '\n\x60\x60\x60',
                                               turn_id='host-turn')['systemMessage'])
            result = await call('apply_delivery', apply_args(preview))
            self.assertEqual((result['status'], result['feedback_status']), ('complete', 'success'))
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (1, 1))
            before = read_state()['requests']
            self.assertEqual(await call('apply_delivery', apply_args(preview)), result)
            self.assertEqual(read_state()['requests'], before)
            self.assertEqual((await prepare('ready'))['status'], 'already_current')

            preview = await prepare('stale')
            update_state(revision=9)
            approval(preview)
            self.assertEqual((await call('apply_delivery', apply_args(preview)))['result_status'], '失败')
            self.assertEqual(read_state()['writes'], 1)

            preview = await prepare('recover this')
            update_state(timeout=True, reject_receipt=True)
            approval(preview)
            self.assertEqual((await call('apply_delivery', apply_args(preview)))['status'], 'needs_ai_recovery')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (2, 2))
            self.assertEqual((await call('reconcile_delivery', apply_args(preview)))['observation'], 'matched')
            self.assertEqual((await call('finalize_delivery', apply_args(preview)))['feedback_status'], 'failed')
            self.assertEqual((await call('retry_delivery_feedback', apply_args(preview)))['status'], 'complete')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (2, 4))
            self.assertEqual(sum(method == 'PATCH' for method, _ in read_state()['requests']), 2)
            self.assertEqual(json.loads(session.read_text())['identity'], cached_identity)

            preview = await prepare('unknown receipt')
            update_state(timeout=False, receipt_timeout=True)
            approval(preview)
            self.assertEqual((await call('apply_delivery', apply_args(preview)))['feedback_status'], 'unknown')
            await call('retry_delivery_feedback', apply_args(preview), error='definite failed send')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (3, 5))

            preview = await prepare('concurrent')
            update_state(receipt_timeout=False)
            approval(preview)
            same_batch = await asyncio.gather(*(call('apply_delivery', apply_args(preview)) for _ in range(2)))
            self.assertTrue(all(entry['status'] in {'running', 'complete'} for entry in same_batch))
            self.assertEqual((await call('apply_delivery', apply_args(preview)))['status'], 'complete')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 6))

            preview = await prepare('cancelled')
            approval(preview)
            native('UserPromptSubmit', prompt='取消飞书', turn_id='cancel-turn')
            self.assertEqual((await call('apply_delivery', apply_args(preview)))['status'], 'cancelled')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 6))

            preview = await prepare('receipt interruption')
            approval(preview)
            batch = hook_home / 'state' / ('batch-' + preview['batch_id'] + '.json')
            pending = json.loads(batch.read_text())
            pending.update(status='business_done', feedback_status='pending', result={
                'result_status': '成功', 'item_results': 'Fixture verified',
                'actual_links': '', 'failure_reason': '',
            })
            batch.write_text(json.dumps(pending))
            self.assertEqual((await call('retry_delivery_feedback', apply_args(preview)))['status'], 'complete')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 7))
