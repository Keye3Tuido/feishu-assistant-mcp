"""Install the stdio Feishu Assistant MCP in an isolated local Python environment."""
import argparse
from collections.abc import MutableMapping
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
MCP_DEPENDENCY = 'mcp==1.26.0'
TOML_DEPENDENCY = 'tomlkit==0.14.0'
NAME = 'feishu-assistant'


def save_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as staged:
        temporary = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def claude_registration(path, interpreter, script, env, overrides):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_name('.feishu-assistant-mcp.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads(path.read_text()) if path.exists() else {}
        servers = config.setdefault('mcpServers', {})
        previous = servers.get(NAME, {})
        if NAME in servers and (not isinstance(previous, dict) or previous.get('type', 'stdio') != 'stdio'
                                or not any(Path(arg).name == 'mcp_server.py' for arg in previous.get('args', []))):
            raise ValueError('Existing user-scoped feishu-assistant server is not this project\'s stdio registration')
        binding = {**env, **previous.get('env', {}), **overrides}
        desired = {**previous, 'type': 'stdio', 'command': str(interpreter), 'args': [str(script)], 'env': binding}
        if desired != previous:
            servers[NAME] = desired
            save_text(path, json.dumps(config, ensure_ascii=False, indent=2) + '\n')


def codex_registration(path, interpreter, script, env, overrides):
    import tomlkit
    from tomlkit.exceptions import ParseError

    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_name('.feishu-assistant-mcp.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = path.read_text(encoding='utf-8') if path.exists() else ''
        try:
            config = tomlkit.parse(original)
        except ParseError as error:
            raise ValueError('Codex config.toml is invalid. Correct its TOML syntax and retry.') from error
        if 'mcp_servers' not in config:
            config['mcp_servers'] = tomlkit.table()
        servers = config['mcp_servers']
        if not isinstance(servers, MutableMapping):
            raise ValueError('Codex mcp_servers must be a table.')
        if NAME in servers:
            entry = servers[NAME]
            args = entry.get('args', []) if isinstance(entry, MutableMapping) else []
            if (not isinstance(entry, MutableMapping) or 'url' in entry or 'command' not in entry
                    or not isinstance(args, list)
                    or not any(isinstance(arg, str) and Path(arg).name == 'mcp_server.py'
                               for arg in args)):
                raise ValueError('Existing Codex feishu-assistant server is not this project\'s stdio registration.')
        else:
            servers[NAME] = tomlkit.table()
            entry = servers[NAME]
        entry['command'] = str(interpreter)
        entry['args'] = [str(script)]
        if 'env' not in entry:
            entry['env'] = tomlkit.table()
        binding = entry['env']
        if not isinstance(binding, MutableMapping):
            raise ValueError('Codex feishu-assistant env must be a table.')
        for key, value in env.items():
            if key not in binding:
                binding[key] = value
        for key, value in overrides.items():
            binding[key] = value
        desired = config.as_string()
        if desired != original:
            save_text(path, desired)


def install_guidance(path):
    start = '<!-- feishu-assistant:start -->'
    end = '<!-- feishu-assistant:end -->'
    template = (SOURCE / 'references/AGENTS-template.md').read_text()
    guidance = template.replace('<FEISHU_SKILL_ROOT>', str(SOURCE)).strip()
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_name('.feishu-assistant-guidance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = path.read_text() if path.exists() else ''
        if existing.count(start) != existing.count(end) or existing.count(start) > 1:
            raise ValueError('Feishu Assistant guidance markers are invalid in ' + str(path))
        if start in existing:
            prefix, remainder = existing.split(start, 1)
            if end in prefix:
                raise ValueError('Feishu Assistant guidance markers are out of order in ' + str(path))
            _, suffix = remainder.split(end, 1)
            desired = prefix + guidance + suffix
        else:
            separator = '\n' if existing.endswith('\n') else '\n\n'
            desired = (existing + separator if existing else '') + guidance + '\n'
        if desired != existing:
            save_text(path, desired)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, choices=('codex', 'claude-code', 'dsh'))
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.feishu-assistant')
    parser.add_argument('--gate-home', type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--session', type=Path)
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error('Use Python 3.10 or later')
    if args.host == 'dsh':
        if any((args.gate_home, args.config, args.session)):
            parser.error('DSH uses the binding paths under --state-dir; see the DSH adapter README')
    elif not shutil.which('codex' if args.host == 'codex' else 'claude'):
        parser.error('Install the selected host CLI first')
    root = args.state_dir.expanduser().resolve()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    env = {
        'FEISHU_ASSISTANT_GATE_HOME': args.gate_home or root / 'hooks' / args.host,
        'FEISHU_ASSISTANT_CONFIG_PATH': args.config or root / 'app-config.json',
        'FEISHU_ASSISTANT_SESSION_PATH': args.session or root / 'session.json',
    }
    venv = root / 'mcp' / 'venv'
    interpreter = venv / 'bin' / 'python'
    dependencies = [MCP_DEPENDENCY]
    if args.host == 'codex':
        dependencies.append(TOML_DEPENDENCY)
    if uv := shutil.which('uv'):
        if not interpreter.is_file():
            subprocess.run([uv, 'venv', '--python', sys.executable, str(venv)], check=True)
        subprocess.run([uv, 'pip', 'install', '--python', str(interpreter), *dependencies], check=True)
    else:
        if not interpreter.is_file():
            subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True)
        subprocess.run([str(interpreter), '-m', 'pip', 'install', *dependencies], check=True)
    subprocess.run([str(interpreter), '-c', 'from mcp.server.fastmcp import FastMCP'], check=True)
    if args.host == 'dsh':
        print('DSH MCP Python ready: ' + str(interpreter))
        print('Install the Feishu Assistant bundle from the DSH Plugins page; this installer does not modify DSH.')
        if root != (Path.home() / '.feishu-assistant').resolve():
            print('Set FEISHU_ASSISTANT_DSH_STATE_DIR in the DSH host environment to: ' + str(root))
        return
    env = {key: str(path.expanduser().resolve()) for key, path in env.items()}
    overrides = {key: env[key] for key, value in (
        ('FEISHU_ASSISTANT_GATE_HOME', args.gate_home), ('FEISHU_ASSISTANT_CONFIG_PATH', args.config),
        ('FEISHU_ASSISTANT_SESSION_PATH', args.session),
    ) if value is not None}
    script = SOURCE / 'scripts/mcp_server.py'
    if args.host == 'codex':
        host_home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).expanduser()
        registration = [str(host_home / 'config.toml'), str(interpreter), str(script), env, overrides]
        subprocess.run([
            str(interpreter), '-c',
            'import json, runpy, sys\n'
            'register = runpy.run_path(sys.argv[1])["codex_registration"]\n'
            'try:\n register(*json.load(sys.stdin))\nexcept ValueError as error:\n sys.exit(str(error))',
            str(Path(__file__).resolve()),
        ], input=json.dumps(registration), text=True, check=True)
        install_guidance(host_home / 'AGENTS.md')
    else:
        custom_home = os.environ.get('CLAUDE_CONFIG_DIR')
        host_home = Path(custom_home).expanduser() if custom_home else Path.home() / '.claude'
        settings = (host_home if custom_home else Path.home()) / '.claude.json'
        claude_registration(settings.resolve(), interpreter, script, env, overrides)
        install_guidance(host_home / 'CLAUDE.md')


if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))
    except (OSError, subprocess.CalledProcessError):
        sys.exit('MCP setup failed. Check the preceding output and retry the installation.')
