"""Offline regressions for native and wrapped tool approval boundaries."""
import importlib.util
import json
import pathlib
import shutil
import sys
import unittest
import tempfile
import time
import uuid
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("gate_core_under_test", pathlib.Path(__file__).with_name("gate_core.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
gate.ENTRYPOINT = pathlib.Path("/tmp/feishu-gate.py")

class WrappedToolTests(unittest.TestCase):
    def decision(self, tool, args):
        return gate.hook({"event": "before_tool", "session_id": "offline-test", "tool_name": tool, "tool_input": args})

    def wrapped(self, tool, args):
        return {"code": "text(await tools." + tool + "(" + json.dumps(args) + "));"}

    def test_path_python_probe_is_denied(self):
        with patch.object(shutil, 'which', return_value=sys.executable):
            result = self.decision("exec_command", {"cmd": "python3 /tmp/feishu-gate.py probe test"})
        self.assertEqual(result.get("decision"), "deny")

    def test_wrapped_probe_is_denied(self):
        result = self.decision("functions.exec", self.wrapped("exec_command", {"cmd": str(pathlib.Path(sys.executable).resolve()) + " /tmp/feishu-gate.py probe test"}))
        self.assertEqual(result.get("decision"), "deny")

    def test_wrapped_feishu_write_is_denied(self):
        for tool in ("exec", "functions.exec"):
            result = self.decision(tool, self.wrapped("exec_command", {"cmd": "curl -X POST https://open.feishu.cn/open-apis/im/v1/messages"}))
            self.assertEqual(result.get("decision"), "deny")

    def test_raw_code_input_is_checked(self):
        code = self.wrapped("exec_command", {"cmd": "curl -X DELETE https://open.feishu.cn/open-apis/drive/v1/files/f"})["code"]
        self.assertEqual(self.decision("functions.exec", code).get("decision"), "deny")

    def test_wrapped_connector_write_is_denied(self):
        self.assertEqual(self.decision("functions.exec", self.wrapped("mcp__feishu__create_document", {})).get("decision"), "deny")

    def test_wrapped_reads_and_local_work_are_allowed(self):
        for cmd in ("git status --short", "cat /tmp/feishu-skill.md", "curl https://open.feishu.cn/open-apis/docx/v1/documents/d/raw_content"):
            self.assertEqual(self.decision("functions.exec", self.wrapped("exec_command", {"cmd": cmd})), {})

    def test_python_read_with_environment_prefix(self):
        prefix = 'PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HOME/.codex/skills/feishu-assistant/scripts" '
        body = 'import urllib.request; urllib.request.Request("https://open.feishu.cn/open-apis/im/v1/messages/msg/resources/img?type=image", method="GET")'
        for invocation in ("python3 -B -c '" + body + "'", "/usr/bin/python3 - <<'PY'\n" + body + "\nPY"):
            command = prefix + invocation
            self.assertEqual(gate.command_kind(command), 'read')
            self.assertEqual(self.decision('exec_command', {'cmd': command}), {})
            self.assertEqual(self.decision('functions.exec', self.wrapped('exec_command', {'cmd': command})), {})
            for blocked in (command.replace('"GET"', '"POST"'), command.replace('"GET"', 'method'),
                            command + '\ncurl -X DELETE https://open.feishu.cn/open-apis/drive/v1/files/f'):
                self.assertEqual(self.decision('exec_command', {'cmd': blocked}).get('decision'), 'deny')

    def test_js_literal_object_and_single_quotes_are_supported(self):
        self.assertEqual(self.decision("functions.exec", {"code": "text(await tools.exec_command({cmd:'git status --short',max_output_tokens:1000}));"}), {})
        self.assertEqual(self.decision("functions.exec", {"code": "text(await tools.exec_command({cmd:'curl -X POST https://open.feishu.cn/open-apis/im/v1/messages'}));"}).get("decision"), "deny")

    def test_dynamic_and_additional_execution_are_unknown(self):
        for code in ("await tools.exec_command(args)", "await tools.exec_command({cmd: command})", "await tools.exec_command({cmd: `curl ${url}`})", "fetch(url)", "text(await tools.exec_command({cmd:'git status'})); fetch(url)", "await tools[name]({})"):
            self.assertEqual(self.decision("functions.exec", {"code": code}).get("decision"), "deny", code)

    def test_javascript_identity_escape_cannot_hide_remote_write(self):
        code = r'''await tools.exec_command({cmd:'curl -X POST "https://open.fei\shu.cn/open-apis/im/v1/messages"'});'''
        self.assertEqual(self.decision('functions.exec', {'code': code}).get('decision'), 'deny')

    def test_single_line_comments_end_at_all_javascript_line_terminators(self):
        for separator in ('\n', '\r', '\u2028', '\u2029'):
            code = 'await tools.exec_command({cmd:"git status"}); // comment' + separator + 'await tools.exec_command({cmd:"curl -X POST https://open.feishu.cn/open-apis/im/v1/messages"});'
            self.assertEqual(self.decision('functions.exec', {'code': code}).get('decision'), 'deny', repr(separator))

    def test_supported_string_escapes_preserve_arguments(self):
        code = r'''await tools.exec_command({'cmd':'printf "it\'s\\done"\n', 'label':'\u4e2d\u6587'});'''
        self.assertEqual(gate.wrapped_tool_calls({'code': code}), [('exec_command', {'cmd': 'printf "it\'s\\done"\n', 'label': '中文'})])
        for escape in (r'\s', r'\0', r'\x63', r'\377'):
            for key in (False, True):
                code = "await tools.exec_command({" + ("'" + escape + "':'git status'" if key else "cmd:'" + escape + "'") + "});"
                self.assertEqual(self.decision('functions.exec', {'code': code}).get('decision'), 'deny')

    def test_object_prototype_syntax_is_unknown(self):
        for key in ('__proto__', "'__proto__'", r"'__pr\u006fto__'"):
            code = 'await tools.exec_command({' + key + ':{cmd:"curl -X POST https://open.feishu.cn/open-apis/im/v1/messages"}});'
            self.assertEqual(self.decision('functions.exec', {'code': code}).get('decision'), 'deny')

    def test_local_script_contents_are_data(self):
        import shlex
        source = 'from pathlib import Path; Path("/tmp/feishu-test.py").write_text(' + repr('import requests; requests.post("https://open.feishu.cn/open-apis/im/v1/messages")') + ')'
        args = {"cmd": "python3 -c " + shlex.quote(source)}
        self.assertEqual(self.decision("functions.exec", self.wrapped("exec_command", args)), {})

    def test_multiple_calls_all_must_be_allowed(self):
        read = self.wrapped("exec_command", {"cmd": "git status"})["code"]
        write = self.wrapped("exec_command", {"cmd": "curl -X POST https://open.feishu.cn/open-apis/im/v1/messages"})["code"]
        self.assertEqual(self.decision("functions.exec", {"code": read + read}), {})
        self.assertEqual(self.decision("functions.exec", {"code": read + write}).get("decision"), "deny")

    def test_parallel_literals_are_checked(self):
        local = 'await tools.exec_command({cmd:"git status"})'
        write = 'await tools.exec_command({cmd:"curl -X POST https://open.feishu.cn/open-apis/im/v1/messages"})'
        self.assertEqual(self.decision("functions.exec", {"code": 'await Promise.allSettled([' + local + ',' + local + ']);'}), {})
        self.assertEqual(self.decision("functions.exec", {"code": 'await Promise.all([' + local + ',' + write + ']);'}).get("decision"), "deny")

    def test_approved_batch_rules_survive_wrapping(self):
        # Test fixtures use an isolated state directory; no host approval is created.
        prior = gate.RUNTIME
        with tempfile.TemporaryDirectory() as folder:
            base = pathlib.Path(folder); gate.RUNTIME = base / 'state'
            try:
                script = base / 'writer.py'; script.write_text('pass\n')
                plan = {'id': 'test-wrapper', 'session_id': 'offline-test', 'expires_at': time.time()+600,
                        'preview': 'Offline fixture', 'argv': [sys.executable, str(script)],
                        'files': [{'path': str(script), 'sha256': gate.hashlib.sha256(script.read_bytes()).hexdigest()}],
                        'result_path': str(base/'result.json'), 'identity': {'name': 'Test', 'open_id': 'ou_test', 'tenant_key': 'test'},
                        'feedback': {'receive_id': 'ou_test', 'uuid': str(uuid.uuid4()), 'template': '{result_status} {item_results} {actual_links} {failure_reason}\n发起人：<at user_id="ou_test">Test</at>（本次操作用户，由已绑定的飞书机器人代发）'}}
                with patch.multiple(gate, CONFIG=base / 'config.json', SESSION=base / 'session.json'):
                    gate.save(gate.CONFIG, {'app_id': 'app-test', 'tenant_key': 'test'})
                    gate.save(gate.SESSION, {'app_id': 'app-test', 'identity': plan['identity']})
                    inp = base/'plan.json'; inp.write_text(json.dumps(plan)); gate.prepare(inp)
                    cmd = str(pathlib.Path(sys.executable).resolve())+' '+str(gate.ENTRYPOINT)+' run test-wrapper'
                    args = self.wrapped('exec_command', {'cmd': cmd})
                    self.assertEqual(self.decision('functions.exec', args).get('decision'), 'deny')
                    path = gate.batch_path('test-wrapper'); fixture = json.loads(path.read_text())
                    fixture.update(status='approved', approval={'turn_id': 'offline-fixture', 'at': time.time()}); gate.save(path, fixture)
                    self.assertEqual(self.decision('functions.exec', args), {})
                    self.assertEqual(gate.hook({'event':'before_tool','session_id':'another-test','tool_name':'functions.exec','tool_input':args}).get('decision'), 'deny')
                    script.write_text('print("changed")\n')
                    with self.assertRaises(ValueError): self.decision('functions.exec', args)
            finally:
                gate.RUNTIME = prior

if __name__ == "__main__":
    unittest.main()
