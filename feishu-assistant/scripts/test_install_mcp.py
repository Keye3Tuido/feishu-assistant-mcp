"""Regression tests for upgrading an existing Claude Code installation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import install_mcp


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
