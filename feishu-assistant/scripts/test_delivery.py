"""Offline delivery workflow regression tests."""
from argparse import Namespace
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import delivery
import gate_core as gate
import authorize


class DeliveryTests(unittest.TestCase):
    def test_snapshot_preserves_revision_and_detects_rich_text(self):
        block = {'block_id': 'block1', 'block_type': 2, 'text': {'elements': [
            {'text_run': {'content': 'old'}},
        ]}}
        responses = [{'code': 0, 'data': {'document': {'title': 'Delivery', 'revision_id': 12}}},
                     {'code': 0, 'data': {'block': block}}]
        with patch.object(gate, 'http', side_effect=responses) as api:
            snapshot = delivery.snapshot({'document_id': 'doc1', 'block_id': 'block1'}, 'token')
            self.assertEqual(snapshot, ('Delivery', 12, 'old'))
            self.assertTrue(api.call_args.args[1].endswith('?document_revision_id=12'))
        block['text']['elements'][0]['text_run']['text_element_style'] = {'bold': True}
        with patch.object(gate, 'http', side_effect=responses):
            with self.assertRaisesRegex(ValueError, 'plain text'):
                delivery.snapshot({'document_id': 'doc1', 'block_id': 'block1'}, 'token')

    def test_prepared_workflow_requires_host_approval(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(gate, 'RUNTIME', Path(folder)):
            gate.save(gate.batch_path('example'), {'plan': {'session_id': 's'}})
            with self.assertRaisesRegex(ValueError, 'workflow'):
                delivery.load_batch('s', 'example')

    def test_first_oauth_saves_only_after_the_user_confirms(self):
        with tempfile.TemporaryDirectory() as folder:
            config, session = Path(folder) / 'app.json', Path(folder) / 'session.json'
            gate.save(config, {'app_id': 'cli_test', 'app_secret': 'fixture-secret',
                               'redirect_uri': authorize.REDIRECT, 'tenant_key': '<TENANT_KEY>'})
            tokens = {'code': 0, 'access_token': 'fixture-token', 'refresh_token': 'fixture-refresh',
                      'expires_in': 3600, 'scope': 'offline_access'}
            identity = {'open_id': 'fixture-user', 'name': 'Example User', 'tenant_key': 'test-tenant'}
            with patch.object(gate, 'CONFIG', config), patch.object(gate, 'SESSION', session), \
                    patch.object(authorize.argparse.ArgumentParser, 'parse_args', return_value=Namespace(scope=['offline_access'])), \
                    patch.object(authorize, 'authorization_code', return_value='fixture-code'), \
                    patch.object(gate, 'http', side_effect=[tokens, {'code': 0, 'data': identity}]), \
                    patch('builtins.print'), patch('builtins.input', return_value='绑定'):
                authorize.main()
            self.assertEqual(json.loads(config.read_text())['tenant_key'], 'test-tenant')
            self.assertEqual(json.loads(session.read_text())['identity'], identity)
            self.assertEqual(session.stat().st_mode & 0o777, 0o600)
