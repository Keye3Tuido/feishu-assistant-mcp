"""Regression tests for upgrading existing host registrations."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import install_mcp


@unittest.skipUnless(importlib.util.find_spec('tomlkit'), 'Codex installer dependency not installed')
class CodexRegistrationTests(unittest.TestCase):
    def test_install_upgrade_and_override_preserve_host_settings(self):
        import tomlkit

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.toml'
            path.write_text('# user settings\n[mcp_servers.other]\ncommand = "true"\n')
            env = {'FEISHU_ASSISTANT_CONFIG_PATH': '/private/app.json',
                   'FEISHU_ASSISTANT_SESSION_PATH': '/private/session.json',
                   'FEISHU_ASSISTANT_GATE_HOME': '/private/hooks'}
            install_mcp.codex_registration(path, '/bin/python3', '/old/mcp_server.py', env, {})
            with path.open('a') as config:
                config.write('\n[mcp_servers.feishu-assistant.tools.review_batch]\n'
                             'approval_mode = "prompt" # keep the existing tool policy\n')
            saved = tomlkit.parse(path.read_text())
            entry = saved['mcp_servers'][install_mcp.NAME]
            entry['tool_timeout_sec'] = 450
            entry['enabled'] = False
            path.write_text(saved.as_string())
            override = {'FEISHU_ASSISTANT_SESSION_PATH': '/private/moved-session.json'}
            defaults = {key: '/default' + value for key, value in env.items()}
            install_mcp.codex_registration(path, '/bin/python3', '/new/mcp_server.py', defaults, override)
            body = path.read_text()
            current = tomlkit.parse(body)['mcp_servers']
            entry = current[install_mcp.NAME]
            self.assertEqual(entry['args'], ['/new/mcp_server.py'])
            self.assertEqual(dict(entry['env']), {**env, **override})
            self.assertEqual((entry['enabled'], entry['tool_timeout_sec']), (False, 450))
            self.assertEqual(entry['tools']['review_batch']['approval_mode'], 'prompt')
            self.assertEqual(current['other']['command'], 'true')
            self.assertIn('# keep the existing tool policy', body)
            self.assertIn('# user settings', body)
            install_mcp.codex_registration(path, '/bin/python3', '/new/mcp_server.py', defaults, {})
            self.assertEqual(path.read_text(), body)
            with patch.object(Path, 'replace', side_effect=OSError('interrupted install')):
                with self.assertRaises(OSError):
                    install_mcp.codex_registration(path, '/bin/python3', '/old/mcp_server.py', env, {})
            self.assertEqual(path.read_text(), body)

    def test_existing_remote_server_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.toml'
            original = '[mcp_servers.feishu-assistant]\nurl = "https://example.test/mcp"\n'
            path.write_text(original)
            with self.assertRaisesRegex(ValueError, 'stdio registration'):
                install_mcp.codex_registration(path, '/bin/python3', '/new/mcp_server.py', {}, {})
            self.assertEqual(path.read_text(), original)


class ClaudeRegistrationTests(unittest.TestCase):
    def test_upgrade_preserves_other_servers_and_previous_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / '.claude.json'
            old_script = root / 'old' / 'mcp_server.py'
            new_script = root / 'new' / 'mcp_server.py'
            unrelated = {'type': 'stdio', 'command': '/usr/bin/true'}
            config.write_text(json.dumps({'mcpServers': {'unrelated': unrelated}, 'theme': 'dark'}))
            env = {'FEISHU_ASSISTANT_CONFIG_PATH': '/private/bound-app.json'}
            install_mcp.claude_registration(config, '/usr/bin/python3', old_script, env, {})
            install_mcp.claude_registration(config, '/usr/bin/python3', new_script,
                                            {'FEISHU_ASSISTANT_CONFIG_PATH': '/default/app.json'}, {})
            state = json.loads(config.read_text())
            self.assertEqual(state['mcpServers']['unrelated'], unrelated)
            self.assertEqual(state['theme'], 'dark')
            entry = state['mcpServers']['feishu-assistant']
            self.assertEqual(entry['args'], [str(new_script)])
            self.assertEqual(entry['env'], env)

            original = config.read_bytes()
            with patch.object(Path, 'replace', side_effect=OSError('interrupted install')):
                with self.assertRaises(OSError):
                    install_mcp.claude_registration(config, '/usr/bin/python3', old_script, env, {})
            self.assertEqual(config.read_bytes(), original)

    def test_guidance_install_updates_only_the_managed_section(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'AGENTS.md'
            path.write_text('Existing instructions\n')
            install_mcp.install_guidance(path)
            path.write_text(path.read_text() + '\nMore instructions\n')
            original = path.read_text()
            install_mcp.install_guidance(path)
            self.assertEqual(path.read_text(), original)
            self.assertTrue(original.startswith('Existing instructions\n'))
            self.assertTrue(original.endswith('\nMore instructions\n'))
            self.assertEqual(original.count('<!-- feishu-assistant:start -->'), 1)
