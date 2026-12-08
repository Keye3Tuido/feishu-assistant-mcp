#!/usr/bin/env python3
"""Install only the Codex adapter; preserve native enable and trust settings."""
from pathlib import Path
import argparse, datetime, hashlib, json, os, shlex, sys

HOOK_ID = 'feishu-workflow-confirmation-feedback-gate'
OLD_BOUND_ID = 'feishu-doc-assistant-confirmation-feedback-gate'
MANAGED_IDS = (HOOK_ID, OLD_BOUND_ID, 'feishu-doc-assistant-portable-confirmation-feedback-gate')

def matches_hook(handler, ids=MANAGED_IDS):
    return handler.get('statusMessage') in ids or any(
        hook_id + '.py' in handler.get('command', '') for hook_id in ids
    )

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.tmp-' + str(os.getpid()))
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o600)
    os.replace(temporary, path)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hook-config', type=Path, required=True, help='Native Codex hooks JSON path')
    parser.add_argument('--runtime-dir', type=Path, default=Path.home() / '.feishu-doc-assistant-portable/hooks/codex')
    parser.add_argument('--config', type=Path, help='Private application configuration shared with MCP')
    parser.add_argument('--session', type=Path, help='Private OAuth session shared with MCP')
    parser.add_argument('--replace-bound-hook', action='store_true',
                        help='Migrate a locally bound Hook in place, retaining its private binding and runtime state')
    args = parser.parse_args()
    root = args.runtime_dir.expanduser().resolve(); config = args.hook_config.expanduser().resolve()
    source = Path(__file__).resolve().parents[2]
    prior = json.loads(config.read_text()) if config.exists() else {'hooks': {}}
    report_path = root / 'installation.json'
    report = json.loads(report_path.read_text()) if report_path.exists() else {}
    if report.get('registration_path') != str(config):
        report = {}
    prior_handlers = [h for groups in prior.get('hooks', {}).values()
                      for group in groups for h in group.get('hooks', [])]
    legacy_bound = any(matches_hook(h, (OLD_BOUND_ID,)) for h in prior_handlers)
    if legacy_bound and not args.replace_bound_hook:
        parser.error('Use --replace-bound-hook with both private binding paths and the existing runtime directory')
    if args.replace_bound_hook:
        if not (args.config and args.session and any(matches_hook(h, (HOOK_ID, OLD_BOUND_ID)) for h in prior_handlers)):
            parser.error('Replacing the bound Hook requires its existing registration and both private binding paths')
    binding_paths = dict(report.get('binding_paths', {}))
    binding_paths.update({key: str(path.expanduser().resolve())
                          for key, path in [('FEISHU_PORTABLE_CONFIG_PATH', args.config), ('FEISHU_PORTABLE_SESSION_PATH', args.session)]
                          if path is not None})
    public_only = args.replace_bound_hook or report.get('public_only', False)
    files = {HOOK_ID + '.py': (source / 'adapters/codex/runtime.py').read_bytes(), 'gate_core.py': (source / 'scripts/gate_core.py').read_bytes(), 'skill_update.py': (source / 'scripts/skill_update.py').read_bytes()}
    for name, body in files.items(): compile(body, name, 'exec')
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
    bundle = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    pin = root / 'versions' / bundle
    pin.mkdir(parents=True, exist_ok=True, mode=0o700)
    events = ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop']
    def registration_fingerprint(value):
        relevant = {}
        for event in events:
            relevant[event] = []
            for group in value.get('hooks', {}).get(event, []):
                selected = [handler for handler in group.get('hooks', []) if matches_hook(handler)]
                if selected:
                    relevant[event].append(dict({key: item for key, item in group.items() if key != 'hooks'}, hooks=selected))
        payload = {'config_path': str(config), 'runtime_dir': str(root), 'interpreter': str(Path(sys.executable).resolve()), 'events': relevant}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    before_registration = registration_fingerprint(prior)
    # Reject duplicates before changing runtime or registration.
    for event in events:
        matches = [h for g in prior.get('hooks', {}).get(event, []) for h in g.get('hooks', []) if matches_hook(h)]
        if len(matches) > 1: raise ValueError('Duplicate registration: ' + event)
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
        ' os.environ["FEISHU_PORTABLE_SKILL_ROOT"]='+repr(str(source)),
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
    for event in events:
        groups = prior.setdefault('hooks', {}).setdefault(event, [])
        matches = [h for g in groups for h in g.get('hooks', []) if matches_hook(h)]
        if matches: handler = matches[0]
        else:
            handler = {}; group = {'hooks': [handler]}
            if event in {'PreToolUse', 'PostToolUse'}: group['matcher'] = '.*'
            groups.append(group)
        handler.update(type='command', command=command, statusMessage=HOOK_ID, timeout=90 if event in {'SessionStart', 'PostToolUse', 'Stop'} else 5)
    actual_registration = registration_fingerprint(prior)
    changed = report.get('bundle_sha256') != bundle or report.get('registration_fingerprint') != actual_registration or before_registration != actual_registration
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    if config.exists() and json.loads(config.read_text()) != prior:
        backup = root / ('hooks.before-' + stamp + '.json');backup.write_bytes(config.read_bytes());backup.chmod(0o600)
    for name, body in files.items():
        target = root / name
        if not target.exists() or target.read_bytes() != body:
            temporary = target.with_name(name + '.tmp');temporary.write_bytes(body);temporary.chmod(0o600);os.replace(temporary, target)
    save(config, prior)
    report.update(registration_fingerprint=actual_registration, hook_id=HOOK_ID, policy_version=3, host_id='codex', registration_path=str(config), runtime_path=str(root / (HOOK_ID + '.py')), runtime_sha256=hashes[HOOK_ID + '.py'], bundle_sha256=bundle, implementation_files=hashes, pinned_runtime_path=str(pin / (HOOK_ID + '.py')), skill_path=str(source / 'SKILL.md'), events=events, registration='updated_preserving_enable_settings', runtime_update_policy='immutable_bundle_with_logical_runtime_paths')
    report['binding_paths'] = binding_paths
    report['public_only'] = public_only
    if changed:
        report.update(trust='requires_user_review_after_change', host_probe='pending_after_reenable_and_trust', full_hard_gate_verified=False, registered_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        for key in ['host_probe_evidence', 'user_review_evidence', 'host_probe_verified_at']: report.pop(key, None)
    save(report_path, report)
    print(json.dumps({'hook_id': HOOK_ID, 'bundle_sha256': bundle, 'files': hashes, 'changed': changed, 'registration_path': str(config)}, ensure_ascii=False))

if __name__ == '__main__': main()
