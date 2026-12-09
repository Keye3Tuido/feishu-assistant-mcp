"""Offline tests for binding, approved batches, and backup completeness."""

from contextlib import ExitStack
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
import zipfile

import authorize
import gate_core as gate
import skill_update as update


class PrivateAuthorizationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.multiple(
            gate, CONFIG=self.root / 'local' / 'app-config.json',
            SESSION=self.root / 'local' / 'session.json',
        ))
        self.binding = {'app_id': 'cli_fixture', 'app_secret': 'fixture-application-secret',
                        'tenant_key': 'fixture-tenant', 'redirect_uri': authorize.REDIRECT}
        self.identity = {'open_id': 'fixture-user', 'tenant_key': 'fixture-tenant', 'name': 'Test User'}
        binding_path = self.root / 'assets' / 'private-binding.json'
        binding_path.parent.mkdir()
        binding_path.write_text(json.dumps(self.binding))
        binding_path.chmod(0o600)
        self.code = stack.enter_context(patch.object(authorize, 'authorization_code', return_value='fixture-code'))
        self.token = {'code': 0, 'access_token': 'new-access', 'refresh_token': 'new-refresh',
                      'expires_in': 600, 'scope': 'offline_access docx:document'}
        self.http = stack.enter_context(patch.object(
            gate, 'http', side_effect=[self.token, {'code': 0, 'data': self.identity}],
        ))
        stack.enter_context(patch('builtins.input', side_effect=AssertionError('unexpected terminal prompt')))

    def test_private_oauth_installs_app_secret_and_only_new_user_tokens(self):
        authorize.main([], skill_root=self.root)
        config, session = gate.local_credentials()
        self.assertEqual(config, self.binding)
        self.assertEqual(session['identity'], self.identity)
        self.assertEqual(session['tokens']['refresh_token'], 'new-refresh')
        self.assertEqual(self.http.call_args_list[0].args[3]['client_secret'], self.binding['app_secret'])
        self.assertIn('offline_access', self.code.call_args.args[1])
        self.assertEqual(gate.CONFIG.stat().st_mode & 0o777, 0o600)
        self.assertEqual(gate.SESSION.stat().st_mode & 0o777, 0o600)

    def test_wrong_tenant_leaves_local_binding_unwritten(self):
        self.identity['tenant_key'] = 'other'
        with self.assertRaisesRegex(ValueError, '企业标识'):
            authorize.main([], skill_root=self.root)
        self.assertFalse(gate.CONFIG.exists())
        self.assertFalse(gate.SESSION.exists())

    def test_denied_oauth_leaves_local_binding_unwritten(self):
        self.code.side_effect = ValueError('授权已取消')
        with self.assertRaisesRegex(ValueError, '授权已取消'):
            authorize.main([], skill_root=self.root)
        self.http.assert_not_called()
        self.assertFalse(gate.CONFIG.exists())
        self.assertFalse(gate.SESSION.exists())

    def test_different_existing_app_is_preserved(self):
        config = dict(self.binding, app_id='cli_other')
        gate.save(gate.CONFIG, config)
        with self.assertRaisesRegex(ValueError, '现有配置'):
            authorize.main([], skill_root=self.root)
        self.assertEqual(json.loads(gate.CONFIG.read_text()), config)
        self.code.assert_not_called()

    def test_existing_user_session_is_preserved(self):
        session = {'identity': {'open_id': 'previous-user'}}
        gate.save(gate.SESSION, session)
        with self.assertRaisesRegex(ValueError, '会话文件已存在'):
            authorize.main([], skill_root=self.root)
        self.assertEqual(json.loads(gate.SESSION.read_text()), session)
        self.code.assert_not_called()

    def test_concurrent_config_creation_is_preserved(self):
        config = dict(self.binding, app_id='cli_other')

        def complete_code(*args):
            gate.save(gate.CONFIG, config)
            return 'fixture-code'

        self.code.side_effect = complete_code
        with self.assertRaisesRegex(ValueError, '授权期间'):
            authorize.main([], skill_root=self.root)
        self.assertEqual(json.loads(gate.CONFIG.read_text()), config)
        self.assertFalse(gate.SESSION.exists())

    def test_failed_session_save_rolls_back_new_config(self):
        save = authorize.save_private

        def save_config_only(path, value):
            if path == gate.SESSION:
                raise OSError('simulated disk failure')
            save(path, value)

        with patch.object(authorize, 'save_private', side_effect=save_config_only), self.assertRaises(OSError):
            authorize.main([], skill_root=self.root)
        self.assertFalse(gate.CONFIG.exists())
        self.assertFalse(gate.SESSION.exists())


class BindingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        stack.enter_context(patch.multiple(
            gate, RUNTIME=self.root / 'state',
            CONFIG=self.root / 'app-config.json', SESSION=self.root / 'session.json',
        ))
        self.identity = {'open_id': 'test-user', 'tenant_key': 'test-tenant', 'name': 'Test User'}
        self.bind('app-a')
        self.http = stack.enter_context(patch.object(gate, 'http', side_effect=self.reply))

    def bind(self, app_id, identity=None):
        identity = self.identity if identity is None else identity
        gate.save(gate.CONFIG, {'app_id': app_id, 'tenant_key': identity['tenant_key'], 'app_secret': 'placeholder'})
        gate.save(gate.SESSION, {'app_id': app_id, 'identity': identity, 'tokens': {
            'access_token': 'user-token', 'expires_at': time.time() + 600,
        }})

    def reply(self, method, path, token, body=None):
        if path == '/authen/v1/user_info':
            return {'code': 0, 'data': self.identity}
        if path == '/auth/v3/tenant_access_token/internal':
            self.assertEqual(body['app_id'], 'app-a')
            return {'code': 0, 'tenant_access_token': 'bot-token'}
        if path == '/im/v1/messages?receive_id_type=open_id':
            self.assertEqual(token, 'bot-token')
            self.assertEqual(body['receive_id'], self.identity['open_id'])
            return {'code': 0, 'data': {'message_id': 'test-message'}}
        return {'code': 0, 'data': {'title': 'Example'}}

    def prepare(self, *, checkpointed=False, form=False):
        script = self.root / 'writer.py'
        result = {'result_status': '成功', 'item_results': 'test', 'actual_links': '', 'failure_reason': ''}
        script.write_text("import os\nfrom pathlib import Path\n"
                          "Path(os.environ['FEISHU_RESULT_PATH']).write_text(" + repr(json.dumps(result)) + ")\n")
        plan = {
            'id': 'test-batch', 'session_id': 'test-session', 'expires_at': time.time() + 600,
            'preview': 'Offline fixture', 'argv': [sys.executable, str(script)],
            'files': [{'path': str(script), 'sha256': hashlib.sha256(script.read_bytes()).hexdigest()}],
            'result_path': str(self.root / 'result.json'), 'identity': self.identity,
            'feedback': {'receive_id': 'test-user', 'uuid': str(uuid.uuid4()),
                         'template': '{result_status} {item_results} {actual_links} {failure_reason}'
                                     '\n发起人：<at user_id="test-user">Test User</at>'},
        }
        if checkpointed:
            plan['checkpointed'] = True
        if form:
            plan['approval'] = 'mcp'
        path = self.root / 'plan.json'
        gate.save(path, plan)
        prepared = gate.prepare(path)
        if form:
            return prepared
        result = gate.process_event({
            'event': 'user_message', 'session_id': 'test-session', 'turn_id': 'offline-test',
            'prompt': prepared['confirmation'],
        })
        self.assertIn('message', result)
        return prepared

    def test_bound_app_can_read_execute_and_send_feedback(self):
        request = self.root / 'query.json'
        gate.save(request, {'path': '/docx/v1/documents/test/raw_content'})
        self.assertEqual(gate.read(request)['data']['title'], 'Example')
        prepared = self.prepare()
        self.assertIn('app-a', prepared['preview'])
        self.assertEqual(gate.run('test-batch')['feedback_status'], 'success')

    def test_app_switch_blocks_approved_execution(self):
        self.prepare()
        self.bind('app-b')
        with self.assertRaisesRegex(ValueError, 'binding'):
            gate.run('test-batch')
        self.assertFalse((self.root / 'result.json').exists())

    def test_app_switch_blocks_pending_feedback(self):
        self.prepare()
        path = gate.batch_path('test-batch')
        batch = json.loads(path.read_text())
        batch.update(status='business_done', feedback_status='pending')
        self.bind('app-b')
        self.http.reset_mock()
        with self.assertRaisesRegex(ValueError, 'binding'):
            gate.feedback(path, batch)
        self.http.assert_not_called()

    def test_user_switch_blocks_checkpoint_resume(self):
        self.prepare(checkpointed=True)
        path = gate.batch_path('test-batch')
        batch = json.loads(path.read_text())
        batch.update(status='partial')
        gate.save(path, batch)
        gate.save(path.with_suffix('.steps.json'), {'batch_digest': batch['digest'], 'steps': {'completed': {}}})
        self.bind('app-a', dict(self.identity, open_id='another-user'))
        with self.assertRaisesRegex(ValueError, 'binding'):
            gate.run('test-batch', resume=True)
        self.assertFalse((self.root / 'result.json').exists())

    def test_form_checkpoint_resume_requires_original_approval(self):
        self.prepare(checkpointed=True, form=True)
        path = gate.batch_path('test-batch')
        batch = json.loads(path.read_text())
        batch.update(status='partial')
        gate.save(path, batch)
        gate.save(path.with_suffix('.steps.json'), {'batch_digest': batch['digest'], 'steps': {'completed': {}}})
        with self.assertRaisesRegex(ValueError, 'approved'):
            gate.run('test-batch', resume=True)
        self.assertFalse((self.root / 'result.json').exists())

        batch['approval'] = {'source': 'mcp_form', 'digest': batch['digest']}
        gate.save(path, batch)
        self.assertEqual(gate.run('test-batch', resume=True)['feedback_status'], 'success')


class BackupTests(unittest.TestCase):
    def test_private_zip_contains_only_binding_and_public_extraction_rejects_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = Path(__file__).resolve().parents[1]
            config = {'app_id': 'cli_fixture', 'app_secret': uuid.uuid4().hex,
                      'tenant_key': 'fixture-tenant', 'redirect_uri': authorize.REDIRECT}
            output = root / update.PUBLIC_ASSET
            config_path = root / 'app-config.json'
            gate.save(config_path, dict(config, session='existing-session', skill_update={'enabled': True}))
            update.build_private_package(source, config_path, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            name = 'feishu-assistant/assets/private-binding.json'
            with zipfile.ZipFile(output) as package:
                self.assertEqual(json.loads(package.read(name)), config)
                self.assertEqual((package.getinfo(name).external_attr >> 16) & 0o777, 0o600)
                guide = package.read('feishu-assistant/' + update.FIRST_RUN).decode()
                self.assertIn('python3 scripts/authorize.py', guide)
                self.assertIn('浏览器', guide)
                self.assertNotIn(config['app_secret'], guide)
                self.assertFalse(any('/test_' in item for item in package.namelist()))
            with self.assertRaisesRegex(ValueError, 'private binding'):
                update.extract_package(output.read_bytes(), root / 'installed', '')
            with self.assertRaisesRegex(ValueError, 'does not match'):
                update.extract_package(output.read_bytes(), root / 'installed', config['app_secret'],
                                       expected_binding=dict(config, tenant_key='different'))
            with self.assertRaisesRegex(ValueError, 'does not match'):
                update.extract_package(output.read_bytes(), root / 'installed', config['app_secret'],
                                       expected_binding=dict(config, app_secret='different-secret'))
            stage, _, files = update.extract_package(
                output.read_bytes(), root / 'installed', config['app_secret'], expected_binding=config,
            )
            self.assertNotIn('assets/private-binding.json', files)
            self.assertNotIn(update.FIRST_RUN, files)
            self.assertFalse((stage / update.PRIVATE_BINDING).exists())
            self.assertFalse((stage / update.FIRST_RUN).exists())
            with self.assertRaises(FileExistsError):
                update.build_private_package(source, config_path, output)

    def test_private_packaging_rejects_secret_in_ordinary_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            for name in update.REQUIRED_FILES:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('2.0.1' if name == 'VERSION' else 'fixture')
            config = {'app_id': 'cli_fixture', 'app_secret': uuid.uuid4().hex,
                      'tenant_key': 'fixture-tenant', 'redirect_uri': authorize.REDIRECT}
            config_path = root / 'app-config.json'
            gate.save(config_path, config)
            (source / 'SKILL.md').write_text(config['app_secret'])
            output = root / update.PUBLIC_ASSET
            with self.assertRaisesRegex(ValueError, 'contains app_secret'):
                update.build_private_package(source, config_path, output)
            self.assertFalse(output.exists())

    def test_unpacked_private_package_uses_oauth_without_terminal_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = Path(__file__).resolve().parents[1]
            config = {'app_id': 'cli_fixture', 'app_secret': uuid.uuid4().hex,
                      'tenant_key': 'fixture-tenant', 'redirect_uri': authorize.REDIRECT}
            sender_config = root / 'sender.json'
            gate.save(sender_config, config)
            output = root / update.PUBLIC_ASSET
            update.build_private_package(source, sender_config, output)
            with zipfile.ZipFile(output) as package:
                package.extractall(root / 'unpacked')
            installed = root / 'unpacked' / 'feishu-assistant'
            (installed / 'assets/private-binding.json').chmod(0o600)
            code = """
from http.client import HTTPConnection
from http.server import HTTPServer
import threading
from urllib.parse import urlsplit, parse_qs, urlencode
from unittest.mock import patch
import authorize
import gate_core

tokens = {'code': 0, 'access_token': 'new-access', 'refresh_token': 'new-refresh', 'expires_in': 600}
identity = {'code': 0, 'data': {'name': 'Recipient', 'tenant_key': 'fixture-tenant', 'open_id': 'recipient'}}
def create_callback(address, handler):
    global server
    server = HTTPServer((address[0], 0), handler)
    return server

def authorize_in_browser(url):
    query = parse_qs(urlsplit(url).query)
    assert query['code_challenge_method'] == ['S256']
    callback = '/callback?' + urlencode({'state': query['state'][0], 'code': 'fixture-code'})
    def submit():
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        try:
            conn.request('GET', callback, headers={'Host': '127.0.0.1:8789'})
            assert conn.getresponse().status == 200
        finally:
            conn.close()
    threading.Thread(target=submit, daemon=True).start()
    return True

with patch.object(gate_core, 'http', side_effect=[tokens, identity]), \
     patch.object(authorize, 'HTTPServer', side_effect=create_callback), \
     patch('webbrowser.open', side_effect=authorize_in_browser):
    authorize.main([])
"""
            result = subprocess.run([sys.executable, '-c', code], cwd=installed, env={
                **os.environ, 'PYTHONPATH': str(installed / 'scripts'), 'PYTHONDONTWRITEBYTECODE': '1',
                'FEISHU_ASSISTANT_CONFIG_PATH': str(root / 'recipient/config.json'),
                'FEISHU_ASSISTANT_SESSION_PATH': str(root / 'recipient/session.json'),
            }, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(config['app_secret'], result.stdout)
            self.assertEqual(json.loads((root / 'recipient/config.json').read_text()), config)
            session = json.loads((root / 'recipient/session.json').read_text())
            self.assertEqual(session['identity']['open_id'], 'recipient')
            self.assertEqual(session['tokens']['access_token'], 'new-access')

    def test_private_update_archives_old_skill_outside_discovery_and_restores_on_failure(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            base = Path(directory).resolve()
            root = base / 'skills' / 'feishu-assistant'
            root.mkdir(parents=True)
            (root / 'SKILL.md').write_text('old skill')
            (root / 'VERSION').write_text('1.5.3')
            private = base / 'private'
            config_path = private / 'app-config.json'
            private.mkdir()
            config_path.write_text(json.dumps({'skill_update': {
                'enabled': True, 'backup_url': 'fixture', 'backup_mode': 'attached_skill_zip',
            }}))
            stack.enter_context(patch.dict(os.environ, {
                'FEISHU_ASSISTANT_CONFIG_PATH': str(config_path),
                'FEISHU_ASSISTANT_GATE_HOME': str(private / 'hooks'),
            }))
            stack.enter_context(patch.object(gate, 'credentials', return_value=({}, {'tokens': {'access_token': 'fixture'}})))
            stack.enter_context(patch.object(update, 'document_id_from_url', return_value='doc1'))
            stack.enter_context(patch.object(update, 'pages', return_value=[
                {'block_type': 23, 'file': {'name': update.PUBLIC_ASSET, 'token': 'fixture'}},
            ]))
            stack.enter_context(patch.object(update, 'download', return_value=b'fixture'))

            def extract(*args, **kwargs):
                stage = Path(tempfile.mkdtemp(dir=args[1].parent))
                (stage / 'SKILL.md').write_text('new skill')
                (stage / 'VERSION').write_text('1.5.4')
                return stage, '1.5.4', ['SKILL.md', 'VERSION']

            stack.enter_context(patch.object(update, 'extract_package', side_effect=extract))
            replace = os.replace

            def fail_install(source, destination):
                if destination == root and (source / 'VERSION').read_text() == '1.5.4':
                    raise OSError('simulated replacement failure')
                return replace(source, destination)

            with patch.object(update.os, 'replace', side_effect=fail_install):
                receipt = update.run_once('failed', root)
            self.assertEqual(receipt['status'], 'failed')
            self.assertEqual((root / 'SKILL.md').read_text(), 'old skill')
            receipt = update.run_once('retry', root)
            self.assertEqual(receipt['status'], 'updated')
            self.assertEqual((root / 'SKILL.md').read_text(), 'new skill')
            self.assertEqual(list(root.parent.rglob('SKILL.md')), [root / 'SKILL.md'])
            self.assertEqual((Path(receipt['backup']) / 'SKILL.md').read_text(), 'old skill')

    def test_public_download_is_verified_and_reused(self):
        source = Path(__file__).resolve().parents[1]
        files = {name: (source / name).read_bytes() for name in update.REQUIRED_FILES}
        current = files['VERSION'].decode().strip()
        self.assertGreater(update.version(current), update.version('2.0.1'))
        manifest = {'skill': 'feishu-assistant', 'layout_version': 1, 'files': {
            name: hashlib.sha256(body).hexdigest() for name, body in files.items()
        }}
        prefix = 'feishu-assistant/'
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, 'w') as package:
            for name, body in files.items():
                package.writestr(prefix + name, body)
            package.writestr(prefix + 'manifest.json', json.dumps(manifest))
        payload = zipped.getvalue()
        expected = 'sha256:' + hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed = root / 'skills' / 'feishu-assistant'
            installed.mkdir(parents=True)
            (installed / 'VERSION').write_text('2.0.1')
            cache = root / 'cache'
            with patch.object(update, 'public_tag', return_value=('v' + current, expected)), \
                    patch.object(update, 'public_response', return_value=io.BytesIO(payload)) as download:
                result = update.check_public(installed, cache)
                self.assertEqual(result['status'], 'downloaded')
                self.assertFalse(result['cached'])
                self.assertTrue(update.check_public(installed, cache)['cached'])
                self.assertEqual(download.call_count, 1)
            self.assertEqual((installed / 'VERSION').read_text(), '2.0.1')
            stage, remote, extracted = update.extract_package(Path(result['archive']).read_bytes(), installed, '')
            self.assertEqual(remote, current)
            self.assertEqual(set(extracted), files.keys())
            self.assertFalse((stage / update.FIRST_RUN).exists())
            self.assertFalse((stage / update.PRIVATE_BINDING).exists())
            with patch.object(update, 'public_tag', return_value=('v99.0.1', expected)), \
                    patch.object(update, 'public_response', return_value=io.BytesIO(payload[:20])):
                self.assertEqual(update.check_public(installed, cache)['status'], 'failed')
                self.assertEqual(list(cache.glob('v99.0.1*')), [])

    def test_private_update_from_2_0_1_preserves_local_credentials(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            installed = root / 'skills' / 'feishu-assistant'
            installed.mkdir(parents=True)
            (installed / 'VERSION').write_text('2.0.1')
            config = {'app_id': 'cli_fixture', 'app_secret': uuid.uuid4().hex,
                      'tenant_key': 'fixture-tenant', 'redirect_uri': authorize.REDIRECT}
            config_file = root / 'app-config.json'
            session_file = root / 'session.json'
            gate.save(config_file, dict(config, skill_update={
                'enabled': True, 'backup_url': 'fixture', 'backup_mode': 'attached_skill_zip',
            }))
            session = {'tokens': {'access_token': 'fixture'}}
            gate.save(session_file, session)
            before = (config_file.read_bytes(), session_file.read_bytes())
            output = root / update.PUBLIC_ASSET
            update.build_private_package(Path(__file__).resolve().parents[1], config_file, output)
            stack.enter_context(patch.dict(os.environ, {
                'FEISHU_ASSISTANT_CONFIG_PATH': str(config_file),
                'FEISHU_ASSISTANT_GATE_HOME': str(root / 'local'),
            }))
            stack.enter_context(patch.object(gate, 'credentials', return_value=(config, session)))
            stack.enter_context(patch.object(update, 'document_id_from_url', return_value='doc1'))
            stack.enter_context(patch.object(update, 'pages', return_value=[
                {'block_type': 23, 'file': {'name': update.PUBLIC_ASSET, 'token': 'fixture'}},
            ]))
            stack.enter_context(patch.object(update, 'download', return_value=output.read_bytes()))

            result = update.run_once('test-install', installed)
            self.assertEqual(result['status'], 'updated', result)
            self.assertEqual((installed / 'VERSION').read_text().strip(), result['new_version'])
            self.assertEqual((Path(result['backup']) / 'VERSION').read_text(), '2.0.1')
            self.assertFalse((installed / update.PRIVATE_BINDING).exists())
            self.assertFalse((installed / update.FIRST_RUN).exists())
            self.assertEqual(before, (config_file.read_bytes(), session_file.read_bytes()))
            self.assertEqual(update.run_once('test-installed', installed)['status'], 'latest')

    def test_incomplete_self_consistent_backup_is_rejected(self):
        files = {'SKILL.md': b'# Test', 'VERSION': b'99.0.0'}
        manifest = {'skill': 'feishu-assistant', 'layout_version': 1, 'files': {
            name: hashlib.sha256(body).hexdigest() for name, body in files.items()
        }}
        payload = io.BytesIO()
        prefix = 'feishu-assistant/'
        with zipfile.ZipFile(payload, 'w') as package:
            for name, body in files.items():
                package.writestr(prefix + name, body)
            package.writestr(prefix + 'manifest.json', json.dumps(manifest))
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'required'):
                update.extract_package(payload.getvalue(), Path(directory) / 'installed', '')
            old_package = io.BytesIO()
            with zipfile.ZipFile(old_package, 'w') as package:
                package.writestr('feishu-workflow/manifest.json', json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'no manifest'):
                update.extract_package(old_package.getvalue(), Path(directory) / 'installed', '')
