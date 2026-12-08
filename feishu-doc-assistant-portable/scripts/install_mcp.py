"""Install the stdio Feishu Workflow MCP in an isolated local Python environment."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
MCP_DEPENDENCY = 'mcp==2.3.0'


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
    env_args = [f'{key}={path.expanduser().resolve()}' for key, path in env.items()]
    if args.host == 'codex':
        command = [host, 'mcp', 'add', 'feishu-workflow']
        for entry in env_args:
            command.extend(['--env', entry])
    else:
        command = [host, 'mcp', 'add', '--scope', 'user', '--transport', 'stdio']
        for entry in env_args:
            command.extend(['-e', entry])
        command.append('feishu-workflow')
    subprocess.run([*command, '--', str(interpreter), str(SOURCE / 'scripts/mcp_server.py')], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.CalledProcessError):
        sys.exit('MCP setup failed. Check the preceding output and retry the installation.')
