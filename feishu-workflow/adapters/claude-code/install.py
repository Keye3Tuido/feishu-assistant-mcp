#!/usr/bin/env python3
"""Install the Claude Code adapter; preserve every other setting and hook."""
from pathlib import Path
import argparse, datetime, hashlib, json, os, shlex, sys

HOOK_ID = 'feishu-workflow-confirmation-feedback-gate'
OLD_BOUND_ID = 'feishu-doc-assistant-confirmation-feedback-gate'
MANAGED_IDS = (HOOK_ID, 'feishu-doc-assistant-portable-confirmation-feedback-gate', OLD_BOUND_ID)
EVENTS = ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop']

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.tmp-' + str(os.getpid()))
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    os.replace(temporary, path)

def mine(handler, ids=MANAGED_IDS):
    return any(hook_id + '.py' in handler.get('command', '') for hook_id in ids)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hook-config', type=Path, required=True, help='Claude Code settings.json path')
    parser.add_argument('--runtime-dir', type=Path, default=Path.home() / '.feishu-doc-assistant-portable/hooks/claude-code')
    parser.add_argument('--config', type=Path, help='Private application configuration shared with MCP')
    parser.add_argument('--session', type=Path, help='Private OAuth session shared with MCP')
    parser.add_argument('--remove', action='store_true', help='Remove only this gate registration from the settings file')
    args = parser.parse_args()
    root = args.runtime_dir.expanduser().resolve(); config = args.hook_config.expanduser().resolve()
    source = Path(__file__).resolve().parents[2]
    prior = json.loads(config.read_text()) if config.exists() else {}
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.remove:
        for event in EVENTS:
            groups = prior.get('hooks', {}).get(event, [])
            for group in groups:
                group['hooks'] = [h for h in group.get('hooks', []) if not mine(h)]
            prior.get('hooks', {})[event] = [g for g in groups if g.get('hooks')]
            if event in prior.get('hooks', {}) and not prior['hooks'][event]: del prior['hooks'][event]
        if 'hooks' in prior and not prior['hooks']: del prior['hooks']
        backup = root / ('settings.before-remove-' + stamp + '.json'); backup.write_bytes(config.read_bytes()); backup.chmod(0o600)
        save(config, prior)
        print(json.dumps({'removed': True, 'backup': str(backup)}, ensure_ascii=False)); return
    report_path = root / 'installation.json'
    previous = json.loads(report_path.read_text()) if report_path.exists() else {}
    if previous.get('registration_path') != str(config):
        previous = {}
    legacy_bound = any(mine(handler, (OLD_BOUND_ID,))
                       for event in EVENTS for group in prior.get('hooks', {}).get(event, [])
                       for handler in group.get('hooks', []))
    if legacy_bound and not (args.config and args.session):
        parser.error('Migrating a bound Hook requires both private binding paths and the existing runtime directory')
    binding_paths = dict(previous.get('binding_paths', {}))
    binding_paths.update({key: str(path.expanduser().resolve())
                          for key, path in [('FEISHU_PORTABLE_CONFIG_PATH', args.config), ('FEISHU_PORTABLE_SESSION_PATH', args.session)]
                          if path is not None})
    public_only = legacy_bound or previous.get('public_only', False)
    files = {HOOK_ID + '.py': (source / 'adapters/claude-code/runtime.py').read_bytes(), 'gate_core.py': (source / 'scripts/gate_core.py').read_bytes(), 'skill_update.py': (source / 'scripts/skill_update.py').read_bytes()}
    for name, body in files.items(): compile(body, name, 'exec')
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
    bundle = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    pin = root / 'versions' / bundle
    pin.mkdir(parents=True, exist_ok=True, mode=0o700)
    for event in EVENTS:
        if len([h for g in prior.get('hooks', {}).get(event, []) for h in g.get('hooks', []) if mine(h)]) > 1:
            raise ValueError('Duplicate registration: ' + event)
    for name, body in files.items():
        target = pin / name
        if target.exists():
            if target.read_bytes() != body: raise ValueError('Pinned implementation checksum mismatch')
        else:
            with target.open('xb') as stream: stream.write(body)
            target.chmod(0o600)
    save(pin / 'manifest.json', {'hook_id': HOOK_ID, 'files': hashes, 'bundle_sha256': bundle})
    loader = '\n'.join([
        'import pathlib,hashlib,json,sys,types,os',
        'root=pathlib.Path(' + repr(str(root)) + ')',
        'pin=pathlib.Path(' + repr(str(pin)) + ')',
        'expected=' + repr(hashes),
        'try:',
        ' code={name:(pin/name).read_bytes() for name in expected}',
        ' if any(hashlib.sha256(code[name]).hexdigest()!=expected[name] for name in expected): raise ValueError("Hook implementation checksum mismatch")',
        ' os.environ["FEISHU_PORTABLE_GATE_HOME"]=str(root)',
        ' os.environ["FEISHU_PORTABLE_SKILL_ROOT"]=' + repr(str(source)),
        ' os.environ["FEISHU_PORTABLE_HOOK_ID"]=' + repr(HOOK_ID),
        *(' os.environ[' + repr(key) + ']=' + repr(path) for key, path in binding_paths.items()),
        *([' os.environ["FEISHU_PORTABLE_PUBLIC_ONLY"]="1"'] if public_only else []),
        ' sys.path.insert(0,str(root))',
        ' core=types.ModuleType("gate_core");core.__file__=str(root/"gate_core.py");sys.modules["gate_core"]=core',
        ' exec(compile(code["gate_core.py"],core.__file__,"exec"),core.__dict__)',
        ' updater=types.ModuleType("skill_update");updater.__file__=str(root/"skill_update.py");sys.modules["skill_update"]=updater',
        ' exec(compile(code["skill_update.py"],updater.__file__,"exec"),updater.__dict__)',
        ' logical=str(root/' + repr(HOOK_ID + '.py') + ')',
        ' exec(compile(code[' + repr(HOOK_ID + '.py') + '],logical,"exec"),{"__name__":"__main__","__file__":logical})',
        'except SystemExit: raise',
        'except Exception as error:',
        ' trace=error.__traceback__',
        ' while trace.tb_next: trace=trace.tb_next',
        ' detail="implementation checksum mismatch" if str(error)=="Hook implementation checksum mismatch" else type(error).__name__',
        ' location=pathlib.Path(getattr(error,"filename",None) or trace.tb_frame.f_code.co_filename).name+":"+str(getattr(error,"lineno",None) or trace.tb_lineno)',
        ' print(' + repr(HOOK_ID + ': policy failed; operation blocked: ') + '+detail+" at "+location,file=sys.stderr)',
        ' sys.exit(2)',
    ])
    command = shlex.quote(sys.executable) + ' -c ' + shlex.quote(loader)
    changed = False
    for event in EVENTS:
        groups = prior.setdefault('hooks', {}).setdefault(event, [])
        matches = [h for g in groups for h in g.get('hooks', []) if mine(h)]
        if matches: handler = matches[0]
        else:
            handler = {}; group = {'hooks': [handler]}
            if event in {'PreToolUse', 'PostToolUse'}: group['matcher'] = '.*'
            groups.append(group)
        desired = dict(type='command', command=command, timeout=5 if event in {'UserPromptSubmit', 'PreToolUse'} else 30)
        if any(handler.get(k) != v for k, v in desired.items()): changed = True
        handler.update(desired)
    if config.exists() and changed:
        backup = root / ('settings.before-' + stamp + '.json'); backup.write_bytes(config.read_bytes()); backup.chmod(0o600)
    for name, body in files.items():
        target = root / name
        if not target.exists() or target.read_bytes() != body:
            temporary = target.with_name(name + '.tmp'); temporary.write_bytes(body); temporary.chmod(0o600); os.replace(temporary, target)
    save(config, prior)
    report = {'hook_id': HOOK_ID, 'policy_version': 3, 'host_id': 'claude-code', 'registration_path': str(config), 'runtime_path': str(root / (HOOK_ID + '.py')),
              'bundle_sha256': bundle, 'implementation_files': hashes, 'pinned_runtime_path': str(pin / (HOOK_ID + '.py')), 'skill_path': str(source / 'SKILL.md'),
              'events': EVENTS, 'interpreter': str(Path(sys.executable).resolve()), 'registered_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'trust': 'requires_user_review_in_new_session', 'host_probe': 'pending_new_session', 'full_hard_gate_verified': False,
              'binding_paths': binding_paths, 'public_only': public_only}
    save(report_path, report)
    print(json.dumps({'hook_id': HOOK_ID, 'bundle_sha256': bundle, 'changed': changed, 'registration_path': str(config), 'entry': str(root / (HOOK_ID + '.py'))}, ensure_ascii=False))

if __name__ == '__main__': main()
