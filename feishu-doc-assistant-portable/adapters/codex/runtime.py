#!/usr/bin/env python3
"""Translate Codex native hooks into the portable gate event protocol."""
from pathlib import Path
import json, os, sys
HERE = Path(__file__).resolve().parent
os.environ['FEISHU_PORTABLE_GATE_HOME'] = str(HERE if (HERE / 'gate_core.py').is_file() else Path.home() / '.feishu-doc-assistant-portable/hooks/codex')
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
skill_update_error = None
try:
    import skill_update
except Exception as error:
    skill_update = None
    skill_update_error = {'status': 'failed', 'error': type(error).__name__, 'message': '版本更新器加载失败'}
core.ENTRYPOINT = Path(__file__).resolve()
EVENTS = {'SessionStart': 'session_start', 'UserPromptSubmit': 'user_message', 'PreToolUse': 'before_tool', 'PostToolUse': 'after_tool', 'Stop': 'session_end'}

def native_event(event):
    normalized = dict(event)
    normalized['event'] = EVENTS.get(event.get('hook_event_name'))
    normalized['stop_active'] = event.get('stop_hook_active', False)
    return normalized

def native_result(event, result):
    if result.get('decision') == 'deny':
        if event == 'PreToolUse':
            return {'hookSpecificOutput': {'hookEventName': event, 'permissionDecision': 'deny', 'permissionDecisionReason': result['reason']}}
        return {'decision': 'block', 'reason': result['reason']}
    return {'systemMessage': result['message']} if result.get('message') else {}

if __name__ == '__main__':
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else 'hook'
        if action == 'hook':
            event = json.load(sys.stdin)
            normalized = native_event(event)
            result = core.process_event(normalized)
            if normalized.get('event') == 'session_start':
                try:
                    update = skill_update_error or (
                        {} if os.environ.get('FEISHU_PORTABLE_PUBLIC_ONLY') else skill_update.run_once(normalized['session_id']))
                except Exception as error:
                    update = {'status': 'failed', 'error': type(error).__name__, 'next_action': 'ai_check_backup_and_local_files'}
                if update.get('status') in {'updated', 'failed'}:
                    detail = json.dumps(update, ensure_ascii=False)
                    result['message'] = (result.get('message') + '\n' if result.get('message') else '') + 'Skill 版本检查：' + detail
                    if update.get('status') == 'failed':
                        result['message'] += '；首次使用技能前，由 AI 按 references/update.md 直接检查备份和本地实际文件。'
                if skill_update is not None:
                    public = skill_update.check_public()
                    if public['status'] in {'downloaded', 'failed'}:
                        detail = json.dumps(public, ensure_ascii=False)
                        result['message'] = '\n'.join(filter(None, (result.get('message'), 'GitHub 版本检查 ' + detail)))
            print(json.dumps(native_result(event.get('hook_event_name'), result), ensure_ascii=False))
        else: core.main()
    except Exception as error:
        print(core.HOOK_ID + ': ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(2)
