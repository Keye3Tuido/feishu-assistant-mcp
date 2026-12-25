"""Run the real stdio protocol, native Hook and worker against a local Feishu fixture."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import uuid

try:
    from mcp import ClientSession, types
    from mcp.client.stdio import StdioServerParameters, stdio_client
except ImportError:
    ClientSession = None

SOURCE = Path(__file__).resolve().parents[1]
FAKE = """
import json
import os
from pathlib import Path
import time
import urllib.request

def reply(req, timeout):
    if req.full_url == 'https://api.github.com/repos/Keye3Tuido/feishu-assistant-mcp/releases/latest':
        control = Path(os.environ['WORKFLOW_TEST_STATE']).parent
        if (control / 'hold-update').exists():
            (control / 'update-started').touch()
            deadline = time.monotonic() + 3
            while not (control / 'release-update').exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError('approval did not respond while the update was held')
                time.sleep(0.01)
        return Reply({'tag_name': 'v2.0.0'})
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
    elif method == 'GET' and path == '/im/v1/messages/om_one':
        data = {'items': [{'message_id': 'om_one', 'body': {'content': json.dumps({'image_key': 'img_one'})}}]}
    elif method == 'GET' and path.startswith('/im/v1/messages/om_one/resources/'):
        assert req.get_header('Authorization') == 'Bearer fixture-user-token'
        state_file.write_text(json.dumps(state))
        return Resource(path.split('/resources/')[1])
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

class Resource:
    status = 200

    def __init__(self, resource):
        self.data, mime = {
            'img_one?type=image': (bytes.fromhex('ffd8ff00'), 'image/jpeg'),
            'file_one?type=file': (b'file', 'application/octet-stream'),
            'bad?type=image': (b'{}', 'application/json'),
            'short?type=file': (b'x', 'application/octet-stream'),
        }[resource]
        self.headers = {'Content-Type': mime, 'Content-Length': '4'}

    def read(self, size):
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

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
        env = {**os.environ, 'PYTHONPATH': str(scripts), 'WORKFLOW_TEST_STATE': str(state), 'TMPDIR': str(root),
               'FEISHU_ASSISTANT_CONFIG_PATH': str(config), 'FEISHU_ASSISTANT_SESSION_PATH': str(session)}
        setup = subprocess.run([sys.executable, str(scripts / 'delivery.py'), 'bind', str(root),
                                'https://example.feishu.cn/docx/doc1', 'block1'],
                               env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(setup.stdout)['revision'], 7)
        hook_home = root / 'hooks'
        hook_config = root / 'hooks.json'
        hook_id = 'feishu-assistant-confirmation-feedback-gate'
        hook_config.write_text(json.dumps({'hooks': {'UserPromptSubmit': [
            {'hooks': [{'type': 'command', 'command': 'configured-command', 'statusMessage': hook_id, 'enabled': False}]},
            {'hooks': [{'type': 'command', 'command': 'unrelated.py'}]},
        ], 'SessionStart': [{'hooks': [{'type': 'command', 'command': 'unrelated-start.py'}]}]}}))
        codex_install = [sys.executable, str(installed / 'adapters/codex/install.py'),
                         '--hook-config', str(hook_config), '--runtime-dir', str(hook_home)]
        state_dir = hook_home / 'state'
        state_dir.mkdir(parents=True)
        marker = state_dir / 'migration-marker'
        marker.write_text('preserve me')
        subprocess.run(codex_install + ['--config', str(config), '--session', str(session)],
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
        request = root / 'read.json'
        request.write_text(json.dumps({'path': '/docx/v1/documents/doc1/raw_content'}))
        cli_env = {key: value for key, value in env.items() if not key.startswith('FEISHU_ASSISTANT_')}
        cli_read = subprocess.run([sys.executable, str(hook_home / (hook_id + '.py')), 'read', str(request)],
                                  env=cli_env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(cli_read.stdout)['data']['content'], 'old')
        env['FEISHU_ASSISTANT_GATE_HOME'] = str(hook_home)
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

        image_read = """PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HOME/.codex/skills/feishu-assistant/scripts" python3 - <<'PY'
import urllib.request
urllib.request.Request("https://open.feishu.cn/open-apis/im/v1/messages/om_one/resources/img_one?type=image", method="GET")
PY"""
        self.assertEqual(native('PreToolUse', tool_name='exec_command', tool_input={'cmd': image_read}), {})
        denied = native('PreToolUse', tool_name='exec_command', tool_input={'cmd': image_read.replace('"GET"', '"POST"')})
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')

        claude_home = root / 'claude-hooks'
        claude_config = root / 'claude.json'
        claude_config.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [
            {'type': 'command', 'command': 'unrelated.py'},
        ]}]}}))
        claude_install = [sys.executable, str(installed / 'adapters/claude-code/install.py'),
                          '--hook-config', str(claude_config), '--runtime-dir', str(claude_home)]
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

        forms = []
        reply = types.ElicitResult(action='accept')
        form_ready = asyncio.Event()
        release_form = asyncio.Event()
        pause = False

        async def answer(_context, form):
            forms.append(form)
            if pause:
                form_ready.set()
                await release_form.wait()
            return reply

        async with stdio_client(params) as (read, write), ClientSession(
            read, write, elicitation_callback=answer,
        ) as client, stdio_client(params) as (other_read, other_write), ClientSession(
            other_read, other_write, elicitation_callback=answer,
        ) as other:
            hello = await client.initialize()
            await other.initialize()
            self.assertEqual(hello.serverInfo.name, 'feishu-assistant')
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertNotIn('apply_delivery', tools)
            self.assertTrue(tools['probe_approval'].annotations.readOnlyHint)
            self.assertNotIn('approval', tools['prepare_delivery'].inputSchema['properties'])
            self.assertTrue(tools['delivery_status'].annotations.readOnlyHint)
            self.assertTrue(tools['batch_status'].annotations.readOnlyHint)
            self.assertFalse(tools['review_delivery'].annotations.readOnlyHint)

            async def call(name, args=None, error=None, connection=client):
                response = await asyncio.wait_for(connection.call_tool(name, args or {}), timeout=10)
                if error:
                    self.assertTrue(response.isError, response)
                    self.assertIn(error, response.content[0].text)
                    return
                self.assertFalse(response.isError, response)
                return response.structuredContent or json.loads(response.content[0].text)

            async def prepare(content):
                return await call('prepare_delivery', {
                    'project': str(root), 'session_id': 'host-session', 'content': content,
                    'evidence': ['https://example.org/releases/1'],
                })

            def args_for(preview):
                return {'session_id': 'host-session', 'batch_id': preview['batch_id']}

            self.assertTrue((await call('binding_status', {'verify': True}))['app_token_available'])
            self.assertEqual((await call('check_updates'))['status'], 'latest')
            self.assertEqual((await call('get_document', {'document_id': 'doc1'}))['content'], 'old')
            for name in ('search_documents', 'search_messages'):
                first = await call(name, {'query': 'delivery'})
                self.assertTrue(first['has_more'])
                self.assertFalse((await call(name, {'query': 'delivery', 'page_token': first['page_token']}))['has_more'])

            self.assertTrue(tools['get_message'].annotations.readOnlyHint)
            self.assertTrue(tools['download_message_resource'].annotations.readOnlyHint)
            msg = await call('get_message', {'message_id': 'om_one'})
            key = json.loads(msg['items'][0]['body']['content'])['image_key']
            for kind, resource, expected in [('image', key, bytes.fromhex('ffd8ff00')), ('file', 'file_one', b'file')]:
                args = {'message_id': 'om_one', 'file_key': resource, 'resource_type': kind}
                result = await call('download_message_resource', args)
                path = Path(result['path'])
                self.assertEqual(path.read_bytes(), expected)
                self.assertEqual(path.stat().st_mode & 0o077, 0)
                path.unlink()
            await call('download_message_resource', dict(args, file_key='short'), error='incomplete')
            await call('download_message_resource', dict(args, file_key='bad', resource_type='image'), error='image')
            self.assertFalse(list(root.glob('feishu-resource-*')))
            before = read_state()['requests']
            await call('get_message', {'message_id': '../bad'}, error='object ID')
            await call('download_message_resource', dict(args, file_key='a/b'), error='object ID')
            await call('download_message_resource', dict(args, resource_type='other'), error='image or file')
            self.assertEqual(read_state()['requests'], before)
            self.assertEqual((await call('probe_approval'))['approval'], 'accept')
            self.assertEqual(len(forms), 1)
            self.assertEqual(forms[0].requestedSchema, {'type': 'object', 'properties': {}})
            self.assertEqual(read_state()['requests'], before)
            forms.clear()

            (root / 'hold-update').touch()
            pending_update = asyncio.create_task(call('check_updates'))
            try:
                async def wait_for_update():
                    while not (root / 'update-started').exists():
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_update(), timeout=3)
                self.assertEqual((await call('probe_approval'))['approval'], 'accept')
                self.assertFalse(pending_update.done())
            finally:
                (root / 'release-update').touch()
                self.assertEqual((await pending_update)['status'], 'latest')
            forms.clear()

            for tool in ('batch_status', 'review_delivery'):
                interrupted = args_for(await prepare(tool))
                batch_path = state_dir / ('batch-' + interrupted['batch_id'] + '.json')
                batch = json.loads(batch_path.read_text())
                batch.update(status='running', execution_pid=os.getpid())
                batch_path.write_text(json.dumps(batch))
                self.assertEqual((await call(tool, interrupted))['status'], 'running')
                process = subprocess.Popen([sys.executable, '-c', 'pass'])
                self.assertEqual(process.wait(), 0)
                batch.update(execution_pid=process.pid)
                batch_path.write_text(json.dumps(batch))
                before = read_state()['requests']
                recovered = await call(tool, interrupted)
                self.assertEqual(recovered['status'], 'needs_ai_recovery')
                self.assertEqual(json.loads(batch_path.read_text())['status'], 'needs_ai_recovery')
                self.assertEqual(await call('batch_status', interrupted, connection=other), recovered)
                self.assertEqual(read_state()['requests'], before)
                self.assertEqual(forms, [])

            preview = await prepare('ready')
            args = args_for(preview)
            wrong = {**args, 'session_id': 'other'}
            before = read_state()['requests']
            await call('review_delivery', wrong, error='this session')
            await call('batch_status', wrong, error='this session')
            self.assertEqual(native('PreToolUse', tool_name='mcp__feishu-assistant__review_delivery', tool_input=args), {})
            denied = native('PreToolUse', tool_name='mcp__feishu-assistant__review_delivery', tool_input=wrong)
            self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
            self.assertIn('MCP', native('UserPromptSubmit', prompt=preview['confirmation'], turn_id='fixture')['reason'])
            self.assertEqual((await call('batch_status', args))['status'], 'awaiting_confirmation')
            async with stdio_client(params) as (plain_read, plain_write), ClientSession(plain_read, plain_write) as plain:
                await plain.initialize()
                self.assertEqual((await call('probe_approval', connection=plain))['approval'], 'unsupported')
                self.assertEqual((await call('review_delivery', args, connection=plain))['approval'], 'unsupported')
            self.assertEqual(read_state()['requests'], before)
            self.assertEqual(forms, [])

            reply = types.ElicitResult(action='accept', content={}, meta={'approvals_reviewer': 'auto_review'})
            result = await call('review_delivery', args)
            self.assertEqual((result['status'], result['feedback_status']), ('complete', 'success'))
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (1, 1))
            before = read_state()['requests']
            self.assertEqual(await call('review_delivery', args, connection=other), result)
            self.assertEqual(await call('batch_status', args, connection=other), result)
            self.assertEqual(read_state()['requests'], before)
            self.assertEqual(len(forms), 1)
            self.assertEqual(forms[0].requestedSchema, {'type': 'object', 'properties': {}})
            self.assertIn(f"批次号 {preview['batch_id']}", forms[0].message)
            for field in ('preview', 'feedback_preview'):
                self.assertIn(preview[field], forms[0].message)
            self.assertNotIn(preview['confirmation'], forms[0].message)
            self.assertNotIn('可复制', forms[0].message)
            self.assertEqual((await prepare('ready'))['status'], 'already_current')

            reply = types.ElicitResult(action='accept')
            preview = await prepare('stale')
            update_state(revision=9)
            self.assertEqual((await call('review_delivery', args_for(preview)))['result_status'], '失败')
            self.assertEqual(read_state()['writes'], 1)

            preview = await prepare('recover this')
            args = args_for(preview)
            update_state(timeout=True, reject_receipt=True)
            self.assertEqual((await call('review_delivery', args))['status'], 'needs_ai_recovery')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (2, 2))
            self.assertEqual((await call('reconcile_delivery', args))['observation'], 'matched')
            self.assertEqual((await call('finalize_delivery', args))['feedback_status'], 'failed')
            self.assertEqual((await call('retry_delivery_feedback', args))['status'], 'complete')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (2, 4))
            self.assertEqual(sum(method == 'PATCH' for method, _ in read_state()['requests']), 2)
            self.assertEqual(json.loads(session.read_text())['identity'], cached_identity)

            args = args_for(await prepare('unknown receipt'))
            update_state(timeout=False, receipt_timeout=True)
            self.assertEqual((await call('review_delivery', args))['feedback_status'], 'unknown')
            await call('retry_delivery_feedback', args, error='definite failed send')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (3, 5))
            update_state(receipt_timeout=False)

            for decision, status in (('decline', 'declined'), ('cancel', 'cancelled')):
                args = args_for(await prepare(decision))
                reply = types.ElicitResult(action=decision)
                self.assertEqual((await call('review_delivery', args))['status'], status)
                shown = len(forms)
                self.assertEqual((await call('batch_status', args, connection=other))['status'], status)
                self.assertEqual((await call('review_delivery', args, connection=other))['status'], status)
                self.assertEqual(len(forms), shown)
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (3, 5))

            args = args_for(await prepare('bad response'))
            reply = types.ElicitResult(action='accept', content={'unexpected': 'value'})
            self.assertEqual((await call('review_delivery', args))['approval'], 'invalid_response')
            reply = types.ErrorData(code=types.INTERNAL_ERROR, message='fixture protocol error')
            self.assertEqual((await call('review_delivery', args))['approval'], 'host_error')

            args = args_for(await prepare('concurrent'))
            reply = types.ElicitResult(action='accept', content={})
            pause = True
            pending = asyncio.create_task(call('review_delivery', args))
            try:
                await asyncio.wait_for(form_ready.wait(), timeout=5)
                shown = len(forms)
                self.assertEqual((await call('review_delivery', args, connection=other))['approval'], 'in_progress')
                self.assertEqual(len(forms), shown)
                self.assertEqual((read_state()['writes'], read_state()['receipts']), (3, 5))
            finally:
                release_form.set()
            self.assertEqual((await pending)['status'], 'complete')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 6))

            form_ready.clear()
            release_form.clear()
            args = args_for(await prepare('revoked'))
            pending = asyncio.create_task(call('review_delivery', args))
            try:
                await asyncio.wait_for(form_ready.wait(), timeout=5)
                self.assertEqual(native('UserPromptSubmit', prompt='取消飞书', turn_id='fixture-cancel'), {})
            finally:
                release_form.set()
            self.assertEqual((await pending)['status'], 'cancelled')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 6))

            form_ready.clear()
            release_form.clear()
            args = args_for(await prepare('host interrupted review'))
            request_id = client._request_id
            reply = types.ElicitResult(action='cancel')
            pending = asyncio.create_task(call('review_delivery', args))
            try:
                await asyncio.wait_for(form_ready.wait(), timeout=5)
                await client.send_notification(types.ClientNotification(types.CancelledNotification(
                    params=types.CancelledNotificationParams(requestId=request_id, reason='fixture host interrupt'),
                )))
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                for _ in range(50):
                    result = await call('batch_status', args, connection=other)
                    if result['status'] == 'cancelled':
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(result['status'], 'cancelled')
                shown = len(forms)
                self.assertEqual(await call('review_delivery', args, connection=other), result)
                self.assertEqual(len(forms), shown)
            finally:
                release_form.set()
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 6))

            pause = False
            worker = root / 'test-batch-worker.py'
            work_log = root / 'test-batch-worker.log'
            worker.write_text(textwrap.dedent('''
                import json, os, sys
                from pathlib import Path
                with Path(sys.argv[1]).open('a') as log:
                    log.write('run\\n')
                Path(os.environ['FEISHU_RESULT_PATH']).write_text(json.dumps({
                    'result_status': '成功', 'item_results': 'fixture', 'actual_links': '', 'failure_reason': '',
                }))
            '''))

            def prepare_local(batch_id, *, form):
                plan = {'id': batch_id, 'session_id': 'host-session', 'expires_at': time.time() + 60,
                        'preview': 'Update exactly one fixture file', 'argv': [sys.executable, str(worker), str(work_log)],
                        'files': [{'path': str(worker), 'sha256': hashlib.sha256(worker.read_bytes()).hexdigest()}],
                        'result_path': str(root / (batch_id + '.result.json')), 'identity': identity,
                        'feedback': {'receive_id': identity['open_id'], 'uuid': str(uuid.uuid4()),
                                     'template': ('{result_status} {item_results} {actual_links} {failure_reason} '
                                                  '发起人：<at user_id="ou_fake">Example User</at>')}}
                if form:
                    plan['approval'] = 'mcp'
                request = root / (batch_id + '.plan.json')
                request.write_text(json.dumps(plan))
                command = shlex.split(handlers['PreToolUse'][0]['hooks'][0]['command'])
                prepared = subprocess.run([*command, 'prepare', str(request)], env=env,
                                          capture_output=True, text=True, check=True)
                return json.loads(prepared.stdout)

            old = args_for(prepare_local('older-local-batch', form=False))
            await call('review_batch', old, error='Prepare a new preview')
            for action, status in (('decline', 'declined'), ('cancel', 'cancelled'), ('accept', 'complete')):
                preview = prepare_local('local-' + action, form=True)
                args = args_for(preview)
                reply = types.ElicitResult(action=action)
                await call('review_batch', {**args, 'session_id': 'wrong'}, error='this session')
                allowed = native('PreToolUse', tool_name='mcp__feishu-assistant__review_batch', tool_input=args)
                self.assertEqual(allowed, {})
                denied = native('PreToolUse', tool_name='mcp__feishu-assistant__review_batch',
                                tool_input={**args, 'session_id': 'wrong'})
                self.assertEqual(denied['hookSpecificOutput']['permissionDecision'], 'deny')
                if action == 'accept':
                    self.assertIn('MCP', native('UserPromptSubmit', prompt=preview['confirmation'],
                                                turn_id='fixture-turn')['reason'])
                    self.assertEqual((await call('batch_status', args))['status'], 'awaiting_confirmation')
                    async with stdio_client(params) as (plain_read, plain_write), ClientSession(plain_read, plain_write) as plain:
                        await plain.initialize()
                        self.assertEqual((await call('review_batch', args, connection=plain))['approval'], 'unsupported')
                    self.assertFalse(work_log.exists())
                self.assertEqual((await call('review_batch', args))['status'], status)
                self.assertEqual(forms[-1].requestedSchema, {'type': 'object', 'properties': {}})
                self.assertIn(f"批次号 {preview['batch_id']}", forms[-1].message)
                for field in ('preview', 'feedback_preview'):
                    self.assertIn(preview[field], forms[-1].message)
                self.assertNotIn(preview['confirmation'], forms[-1].message)
                self.assertNotIn('可复制', forms[-1].message)
                shown = len(forms)
                # A saved terminal decision is not a new approval request, even in a fresh client.
                await call('batch_status', {**args, 'session_id': 'wrong'}, error='this session')
                self.assertEqual((await call('batch_status', args, connection=other))['status'], status)
                self.assertEqual((await call('review_batch', args, connection=other))['status'], status)
                self.assertEqual(len(forms), shown)
                self.assertEqual((await call('batch_status', args, connection=other))['status'], status)
            self.assertEqual(work_log.read_text(), 'run\n')
            self.assertEqual((read_state()['writes'], read_state()['receipts']), (4, 7))
