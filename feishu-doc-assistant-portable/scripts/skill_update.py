#!/usr/bin/env python3
"""Check and safely update this Skill from its Feishu ZIP backup."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pathlib
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

VERSION_RE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
ALLOWED_HOSTS = {'feishu.cn', 'larksuite.com'}
REQUIRED_FILES = {
    'SKILL.md', 'VERSION', 'assets/app-config.example.json',
    'scripts/gate.py', 'scripts/gate_core.py', 'scripts/skill_update.py',
    'references/api.md', 'references/auth.md', 'references/executor.md',
    'references/host-integration.md', 'references/operations.md',
    'references/recovery.md', 'references/search.md', 'references/update.md',
    'adapters/codex/install.py', 'adapters/codex/runtime.py', 'adapters/codex/INSTALL.md',
    'adapters/claude-code/install.py', 'adapters/claude-code/runtime.py',
    'adapters/claude-code/INSTALL.md',
}


def atomic_save(path: pathlib.Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.tmp-' + str(os.getpid()))
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o600)
    os.replace(temporary, path)


def version(value: str) -> tuple[int, int, int]:
    match = VERSION_RE.fullmatch(value.strip())
    if not match:
        raise ValueError('invalid semantic version')
    return tuple(int(x) for x in match.groups())


def safe_member(name: str) -> bool:
    path = pathlib.PurePosixPath(name)
    return bool(name) and not path.is_absolute() and '..' not in path.parts and not name.endswith('/')


def maintained_file(name: str) -> bool:
    return name in {'SKILL.md', 'VERSION', 'assets/app-config.example.json'} or bool(re.fullmatch(
        r'(?:references/[A-Za-z0-9_-]+\.md|scripts/[A-Za-z0-9_-]+\.py|adapters/(?:codex|claude-code)/(?:[A-Za-z0-9_-]+\.py|INSTALL\.md))', name))


def config() -> dict:
    path = pathlib.Path(os.environ.get('FEISHU_PORTABLE_CONFIG_PATH', '~/.feishu-doc-assistant-portable/app-config.json')).expanduser()
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def document_id_from_url(url: str, access: str, gate) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ''
    if not any(host == domain or host.endswith('.' + domain) for domain in ALLOWED_HOSTS):
        raise ValueError('backup_url must be a Feishu or Lark URL')
    parts = [x for x in parsed.path.split('/') if x]
    if len(parts) >= 2 and parts[-2] == 'docx':
        return parts[-1]
    if len(parts) >= 2 and parts[-2] == 'wiki':
        response = gate.http('GET', '/wiki/v2/spaces/get_node?token=' + urllib.parse.quote(parts[-1], safe=''), access)
        node = response.get('data', {}).get('node', {})
        if response.get('code') != 0 or node.get('obj_type') != 'docx' or not node.get('obj_token'):
            raise ValueError('backup wiki node is not a readable docx')
        return node['obj_token']
    raise ValueError('backup_url must contain /docx/ or /wiki/')


def pages(gate, access: str, path: str) -> list[dict]:
    items = []
    token = None
    while True:
        suffix = '&page_token=' + urllib.parse.quote(token, safe='') if token else ''
        response = gate.http('GET', path + ('&' if '?' in path else '?') + 'page_size=500' + suffix, access)
        if response.get('code') != 0:
            raise ValueError('Feishu page read failed: ' + str(response.get('code')))
        data = response.get('data', {})
        items.extend(data.get('items', []))
        if not data.get('has_more'):
            return items
        token = data.get('page_token')
        if not token:
            raise ValueError('Feishu response omitted page_token')


def download(access: str, token: str) -> bytes:
    request = urllib.request.Request(
        'https://open.feishu.cn/open-apis/drive/v1/medias/' + urllib.parse.quote(token, safe='') + '/download',
        headers={'Authorization': 'Bearer ' + access},
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        return response.read()


def extract_package(payload: bytes, root: pathlib.Path, app_secret: str) -> tuple[pathlib.Path, str, list[str]]:
    stage = pathlib.Path(tempfile.mkdtemp(prefix='.feishu-skill-update-', dir=str(root.parent)))
    archive_path = stage / 'package.zip'
    archive_path.write_bytes(payload)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            if archive.testzip() is not None:
                raise ValueError('backup ZIP integrity check failed')
            names = set(archive.namelist())
            if len(names) != len(archive.namelist()):
                raise ValueError('backup ZIP contains duplicate entries')
            prefix = 'feishu-doc-assistant-portable/'
            manifest_name = prefix + 'manifest.json'
            if manifest_name not in names:
                raise ValueError('backup ZIP has no manifest.json')
            if any(not safe_member(name) or not name.startswith(prefix) for name in names):
                raise ValueError('backup ZIP contains an unsafe path')
            manifest = json.loads(archive.read(manifest_name))
            files = manifest.get('files')
            if manifest.get('skill') != 'feishu-doc-assistant-portable' or manifest.get('layout_version') != 1 or not isinstance(files, dict):
                raise ValueError('backup manifest is invalid')
            missing = REQUIRED_FILES - files.keys()
            if missing:
                raise ValueError('backup is missing required files: ' + ', '.join(sorted(missing)))
            expected_names = {prefix + name for name in files} | {manifest_name}
            if names != expected_names:
                raise ValueError('backup manifest and ZIP file list differ')
            for name, expected in files.items():
                if not safe_member(name) or not maintained_file(name) or not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
                    raise ValueError('backup manifest contains an unsafe file entry')
                body = archive.read(prefix + name)
                if hashlib.sha256(body).hexdigest() != expected:
                    raise ValueError('backup file digest mismatch: ' + name)
                if app_secret and app_secret.encode() in body:
                    raise ValueError('backup contains app_secret')
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
            remote_version = (stage / 'VERSION').read_text().strip()
            version(remote_version)
            if (stage / 'SKILL.md').read_bytes() == b'':
                raise ValueError('backup SKILL.md is empty')
            # The archive is an input to extraction, not part of the installed
            # skill. Leaving it in the staged directory would make every
            # successful update silently install a second copy of the backup.
            archive_path.unlink(missing_ok=True)
            return stage, remote_version, sorted(files)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def run_once(session_id: str, skill_root: pathlib.Path | None = None) -> dict:
    """Run at most once for this host session and return a structured receipt."""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError('session_id is required')
    default_root = pathlib.Path(__file__).resolve().parents[1]
    root = (skill_root or pathlib.Path(os.environ.get('FEISHU_PORTABLE_SKILL_ROOT', default_root)).expanduser()).resolve()
    gate_home = pathlib.Path(os.environ.get('FEISHU_PORTABLE_GATE_HOME', '~/.feishu-doc-assistant-portable/hooks/generic')).expanduser()
    state = gate_home / 'state' / 'skill-update.json'
    lock_path = state.with_suffix('.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = json.loads(state.read_text()) if state.exists() else {}
        sessions = previous.setdefault('sessions', {})
        if session_id in sessions:
            return sessions[session_id]
        result = {'session_id': session_id, 'checked_at': time.time(), 'status': 'skipped'}
        try:
            cfg = config()
            update = cfg.get('skill_update', {})
            if not update.get('enabled'):
                result['reason'] = 'disabled'
            else:
                url = os.environ.get('FEISHU_PORTABLE_SKILL_BACKUP_URL') or update.get('backup_url')
                if not url:
                    result['reason'] = 'backup_url_missing'
                elif update.get('backup_mode') != 'attached_skill_zip':
                    raise ValueError('only attached_skill_zip is supported by the executable updater')
                else:
                    import gate_core
                    app_config, session = gate_core.credentials()
                    access = session['tokens']['access_token']
                    document_id = document_id_from_url(url, access, gate_core)
                    attachment_name = update.get('attachment_name', 'feishu-doc-assistant-portable.zip')
                    blocks = pages(gate_core, access, '/docx/v1/documents/' + document_id + '/blocks')
                    matches = [x for x in blocks if x.get('block_type') == 23 and x.get('file', {}).get('name') == attachment_name]
                    if len(matches) != 1 or not matches[0].get('file', {}).get('token'):
                        raise ValueError('backup attachment is missing or ambiguous')
                    payload = download(access, matches[0]['file']['token'])
                    local_version = (root / 'VERSION').read_text().strip()
                    stage, remote_version, files = extract_package(payload, root, app_config.get('app_secret', ''))
                    try:
                        if version(remote_version) <= version(local_version):
                            result.update(status='latest', local_version=local_version, remote_version=remote_version)
                        else:
                            backup = root.with_name(root.name + '.before-' + local_version + '-' + str(int(time.time())))
                            os.replace(root, backup)
                            try:
                                os.replace(stage, root)
                            except Exception:
                                os.replace(backup, root)
                                raise
                            result.update(status='updated', old_version=local_version, new_version=remote_version, files=files)
                            stage = None
                    finally:
                        if stage is not None:
                            shutil.rmtree(stage, ignore_errors=True)
        except Exception as error:
            result.update(status='failed', error=type(error).__name__, message=str(error), next_action='ai_check_backup_and_local_files')
        sessions[session_id] = result
        atomic_save(state, previous)
        return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--session-id', required=True)
    parser.add_argument('--skill-root', type=pathlib.Path)
    args = parser.parse_args()
    print(json.dumps(run_once(args.session_id, args.skill_root), ensure_ascii=False))
