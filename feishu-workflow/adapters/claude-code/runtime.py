#!/usr/bin/env python3
"""Translate Claude Code native hooks into the portable gate event protocol."""
from pathlib import Path
import hashlib, json, os, sys, time
HERE = Path(__file__).resolve().parent
os.environ['FEISHU_PORTABLE_GATE_HOME'] = str(HERE if (HERE / 'gate_core.py').is_file() else Path.home() / '.feishu-doc-assistant-portable/hooks/claude-code')
source = HERE if (HERE / 'gate_core.py').is_file() else HERE.parents[1] / 'scripts'
sys.path.insert(0, str(source))
sys.path.insert(0, str(HERE))
if not os.environ.get('FEISHU_PORTABLE_HOOK_ID') and (HERE / 'installation.json').is_file():
    installation = json.loads((HERE / 'installation.json').read_text())
    if installation.get('runtime_path') == str(Path(__file__).resolve()):
        os.environ['FEISHU_PORTABLE_HOOK_ID'] = installation['hook_id']
        for key in ('FEISHU_PORTABLE_CONFIG_PATH', 'FEISHU_PORTABLE_SESSION_PATH'):
            if key in installation.get('binding_paths', {}):
                os.environ[key] = installation['binding_paths'][key]
import gate_core as core
import skill_update
core.ENTRYPOINT = Path(__file__).resolve()
EVENTS = {'SessionStart': 'session_start', 'UserPromptSubmit': 'user_message', 'PreToolUse': 'before_tool', 'PostToolUse': 'after_tool', 'Stop': 'session_end'}
# 宿主注入的后台通知和系统提示不是用户输入，不能登记确认。
INJECTED_MARKERS = ('[SYSTEM NOTIFICATION', '<task-notification', '<system-reminder>', '<ci-monitor-event>', '<side-sessions-event>')

def native_event(event):
    normalized = dict(event)
    normalized['event'] = EVENTS.get(event.get('hook_event_name'))
    normalized['stop_active'] = bool(event.get('stop_hook_active', False))
    if normalized['event'] == 'user_message':
        prompt = event.get('prompt', '')
        if not isinstance(prompt, str) or any(marker in prompt for marker in INJECTED_MARKERS):
            normalized['prompt'] = ''
        # Claude Code 的 UserPromptSubmit 不提供轮次编号：由本回调在收到真实用户消息事件的这一刻生成。
        digest = hashlib.sha256((str(event.get('session_id')) + '|' + str(event.get('prompt', '')) + '|' + str(time.time_ns())).encode()).hexdigest()[:16]
        normalized['turn_id'] = 'claude-code-' + digest
    return normalized

def native_result(event, result):
    if result.get('decision') == 'deny':
        if event == 'PreToolUse':
            return {'hookSpecificOutput': {'hookEventName': event, 'permissionDecision': 'deny', 'permissionDecisionReason': result['reason']}}
        if event in {'UserPromptSubmit', 'PostToolUse', 'Stop'}:
            return {'decision': 'block', 'reason': result['reason']}
        return {'systemMessage': result['reason']}
    message = result.get('message')
    if not message:
        return {}
    output = {'systemMessage': message}
    if event in {'SessionStart', 'UserPromptSubmit', 'PostToolUse'}:
        output['hookSpecificOutput'] = {'hookEventName': event, 'additionalContext': message}
    return output

if __name__ == '__main__':
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else 'hook'
        if action == 'hook':
            event = json.load(sys.stdin)
            normalized = native_event(event)
            result = core.process_event(normalized)
            if normalized['event'] == 'session_start' and normalized.get('session_id'):
                session = 'Feishu Workflow session_id: ' + normalized['session_id']
                result['message'] = '\n'.join(filter(None, (result.get('message'), session)))
                update = skill_update.check_public()
                if update['status'] in {'downloaded', 'failed'}:
                    result['message'] += '\nGitHub 版本检查 ' + json.dumps(update, ensure_ascii=False)
            print(json.dumps(native_result(event.get('hook_event_name'), result), ensure_ascii=False))
        else:
            core.main()
    except Exception as error:
        print(core.HOOK_ID + ': ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(2)
