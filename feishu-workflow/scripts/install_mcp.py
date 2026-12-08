"""Install the stdio Feishu Workflow MCP in an isolated local Python environment."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
MCP_DEPENDENCY = 'mcp==2.3.0'
NAME = 'feishu-workflow'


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
    with path.with_name('.feishu-workflow-mcp.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads(path.read_text()) if path.exists() else {}
        servers = config.setdefault('mcpServers', {})
        previous = servers.get(NAME, {})
        if NAME in servers and (not isinstance(previous, dict) or previous.get('type', 'stdio') != 'stdio'
                                or not any(Path(arg).name == 'mcp_server.py' for arg in previous.get('args', []))):
            raise ValueError('Existing user-scoped feishu-workflow server is not this project\'s stdio registration')
        binding = {**env, **previous.get('env', {}), **overrides}
        desired = {**previous, 'type': 'stdio', 'command': str(interpreter), 'args': [str(script)], 'env': binding}
        if desired != previous:
            servers[NAME] = desired
            save_text(path, json.dumps(config, ensure_ascii=False, indent=2) + '\n')


def install_guidance(path):
    start = '<!-- feishu-workflow:start -->'
    end = '<!-- feishu-workflow:end -->'
    template = (SOURCE / 'references/AGENTS-template.md').read_text()
    guidance = template.replace('<FEISHU_SKILL_ROOT>', str(SOURCE)).strip()
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.with_name('.feishu-workflow-guidance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = path.read_text() if path.exists() else ''
        if existing.count(start) != existing.count(end) or existing.count(start) > 1:
            raise ValueError('Feishu Workflow guidance markers are invalid in ' + str(path))
        if start in existing:
            prefix, remainder = existing.split(start, 1)
            if end in prefix:
                raise ValueError('Feishu Workflow guidance markers are out of order in ' + str(path))
            _, suffix = remainder.split(end, 1)
            desired = prefix + guidance + suffix
        else:
            separator = '\n' if existing.endswith('\n') else '\n\n'
            desired = (existing + separator if existing else '') + guidance + '\n'
        if desired != existing:
            save_text(path, desired)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, choices=('codex', 'claude-code'))
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.feishu-doc-assistant-portable')
    parser.add_argument('--gate-home', type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--session', type=Path)
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error('Use Python 3.10 or later')
    host = shutil.which('codex' if args.host == 'codex' else 'claude')
    if not host:
        parser.error('Install the selected host CLI first')
    root = args.state_dir.expanduser().resolve()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    env = {
        'FEISHU_PORTABLE_GATE_HOME': args.gate_home or root / 'hooks' / args.host,
        'FEISHU_PORTABLE_CONFIG_PATH': args.config or root / 'app-config.json',
        'FEISHU_PORTABLE_SESSION_PATH': args.session or root / 'session.json',
    }
    venv = root / 'workflow-mcp' / 'venv'
    interpreter = venv / 'bin' / 'python'
    if uv := shutil.which('uv'):
        if not interpreter.is_file():
            subprocess.run([uv, 'venv', '--python', sys.executable, str(venv)], check=True)
        subprocess.run([uv, 'pip', 'install', '--python', str(interpreter), MCP_DEPENDENCY], check=True)
    else:
        if not interpreter.is_file():
            subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True)
        subprocess.run([str(interpreter), '-m', 'pip', 'install', MCP_DEPENDENCY], check=True)
    subprocess.run([str(interpreter), '-c', 'from mcp.server.mcpserver import MCPServer'], check=True)
    env = {key: str(path.expanduser().resolve()) for key, path in env.items()}
    script = SOURCE / 'scripts/mcp_server.py'
    if args.host == 'codex':
        host_home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).expanduser()
        host_home.mkdir(parents=True, exist_ok=True, mode=0o700)
        command = [host, 'mcp', 'add', NAME]
        for key, value in env.items():
            command.extend(['--env', f'{key}={value}'])
        subprocess.run([*command, '--', str(interpreter), str(script)], check=True)
        install_guidance(host_home / 'AGENTS.md')
    else:
        custom_home = os.environ.get('CLAUDE_CONFIG_DIR')
        host_home = Path(custom_home).expanduser() if custom_home else Path.home() / '.claude'
        settings = (host_home if custom_home else Path.home()) / '.claude.json'
        overrides = {key: env[key] for key, value in (
            ('FEISHU_PORTABLE_GATE_HOME', args.gate_home), ('FEISHU_PORTABLE_CONFIG_PATH', args.config),
            ('FEISHU_PORTABLE_SESSION_PATH', args.session),
        ) if value is not None}
        claude_registration(settings.resolve(), interpreter, script, env, overrides)
        install_guidance(host_home / 'CLAUDE.md')


if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))
    except (OSError, subprocess.CalledProcessError):
        sys.exit('MCP setup failed. Check the preceding output and retry the installation.')
