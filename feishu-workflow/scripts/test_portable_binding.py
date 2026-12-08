"""Offline tests for binding, approved batches, and backup completeness."""

from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
import zipfile

import gate_core as gate
import skill_update as update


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

    def prepare(self, *, checkpointed=False):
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
        path = self.root / 'plan.json'
        gate.save(path, plan)
        prepared = gate.prepare(path)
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


class BackupTests(unittest.TestCase):
    def test_public_download_is_verified_and_reused(self):
        from unittest.mock import patch
        files = {name: b'fixture' for name in update.REQUIRED_FILES}
        files['VERSION'] = b'99.0.0'
        manifest = {'skill': 'feishu-workflow', 'layout_version': 1, 'files': {
            name: hashlib.sha256(body).hexdigest() for name, body in files.items()
        }}
        prefix = 'feishu-workflow/'
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, 'w') as package:
            for name, body in files.items():
                package.writestr(prefix + name, body)
            package.writestr(prefix + 'manifest.json', json.dumps(manifest))
        payload = zipped.getvalue()
        expected = 'sha256:' + hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'VERSION').write_text('1.4.2')
            cache = root / 'cache'
            with patch.object(update, 'public_tag', return_value=('v99.0.0', expected)), \
                    patch.object(update, 'public_response', return_value=io.BytesIO(payload)) as download:
                result = update.check_public(root, cache)
                self.assertEqual(result['status'], 'downloaded')
                self.assertFalse(result['cached'])
                self.assertTrue(update.check_public(root, cache)['cached'])
                self.assertEqual(download.call_count, 1)
            self.assertEqual((root / 'VERSION').read_text(), '1.4.2')
            with patch.object(update, 'public_tag', return_value=('v99.0.1', expected)), \
                    patch.object(update, 'public_response', return_value=io.BytesIO(payload[:20])):
                self.assertEqual(update.check_public(root, cache)['status'], 'failed')
                self.assertEqual(list(cache.glob('v99.0.1*')), [])

    def test_incomplete_self_consistent_backup_is_rejected(self):
        files = {'SKILL.md': b'# Test', 'VERSION': b'99.0.0'}
        manifest = {'skill': 'feishu-doc-assistant-portable', 'layout_version': 1, 'files': {
            name: hashlib.sha256(body).hexdigest() for name, body in files.items()
        }}
        payload = io.BytesIO()
        prefix = 'feishu-doc-assistant-portable/'
        with zipfile.ZipFile(payload, 'w') as package:
            for name, body in files.items():
                package.writestr(prefix + name, body)
            package.writestr(prefix + 'manifest.json', json.dumps(manifest))
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'required'):
                update.extract_package(payload.getvalue(), Path(directory) / 'installed', '')
            with self.assertRaisesRegex(ValueError, 'no manifest'):
                update.extract_package(payload.getvalue(), Path(directory) / 'installed', '', allow_legacy=False)
