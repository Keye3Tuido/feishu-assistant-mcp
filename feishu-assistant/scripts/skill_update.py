#!/usr/bin/env python3
"""Check and safely update this Skill from its Feishu ZIP backup."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.error
import urllib.request
import zipfile

from app_binding import PRIVATE_BINDING, parse_private_binding, private_binding, read_private_json

VERSION_RE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
ALLOWED_HOSTS = {'feishu.cn', 'larksuite.com'}
PUBLIC_RELEASES = 'https://github.com/Keye3Tuido/feishu-assistant-mcp/releases'
PUBLIC_API = 'https://api.github.com/repos/Keye3Tuido/feishu-assistant-mcp/releases/latest'
PACKAGE_SKILL = 'feishu-assistant'
PUBLIC_ASSET = PACKAGE_SKILL + '.zip'
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
FIRST_RUN = 'references/first-run.md'
FIRST_RUN_GUIDE = '''# 首次授权

1. 解压后，把整个 `feishu-assistant` 目录放入宿主的技能目录。Codex 的默认位置为 `~/.codex/skills/`，Claude Code 为 `~/.claude/skills/`。
2. 在助手中说「帮我启用飞书助手并打开浏览器授权」。在浏览器里用本企业的飞书账号登录并同意授权。应用绑定已随包配置。
3. 授权完成后，助手安装 MCP、按需安装写入 Hook，重启宿主后核验当前绑定。

给助手的安装步骤

- 如果技能目录没有 `assets/private-binding.json`，先核验当前本机绑定，按[应用与授权](auth.md)处理尚未绑定的安装。
- 将技能目录下的 `assets/private-binding.json` 权限设为 `600`，避免读取或回显文件内容。
- 运行 `python3 scripts/authorize.py`，等待浏览器回调。
- 如果本机已经绑定另一套应用或用户，为本次授权选择独立的应用配置和会话路径，并在安装 MCP、Hook 时沿用这两个路径。
- 按[工作流指南](workflow.md)安装 MCP。需要写入或发信时按[宿主接入](host-integration.md)安装 Hook。宿主重启后运行 `binding_status(verify=true)`。
'''
REQUIRED_FILES = {
    'SKILL.md', 'VERSION', 'assets/app-config.example.json',
    'scripts/gate.py', 'scripts/gate_core.py', 'scripts/skill_update.py', 'scripts/delivery.py', 'scripts/mcp_server.py', 'scripts/install_mcp.py', 'scripts/authorize.py', 'scripts/app_binding.py',
    'references/api.md', 'references/auth.md', 'references/executor.md',
    'references/AGENTS-template.md', 'references/host-integration.md', 'references/operations.md',
    'references/recovery.md', 'references/search.md', 'references/update.md', 'references/workflow.md',
    'adapters/codex/install.py', 'adapters/codex/runtime.py', 'adapters/codex/INSTALL.md',
    'adapters/claude-code/install.py', 'adapters/claude-code/runtime.py',
    'adapters/claude-code/INSTALL.md',
    'adapters/dsh/package.json', 'adapters/dsh/index.js', 'adapters/dsh/cordis.patch.yml', 'adapters/dsh/README.md',
    'adapters/dsh/icon.svg', 'adapters/dsh/locale/en.json', 'adapters/dsh/locale/zh.json',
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
        r'(?:references/[A-Za-z0-9_-]+\.md|scripts/[A-Za-z0-9_-]+\.py|adapters/(?:codex|claude-code)/(?:[A-Za-z0-9_-]+\.py|INSTALL\.md)|adapters/dsh/(?:package\.json|index\.js|cordis\.patch\.yml|README\.md|icon\.svg|locale/(?:en|zh)\.json))', name))


def config_path():
    return pathlib.Path(os.environ.get('FEISHU_ASSISTANT_CONFIG_PATH', '~/.feishu-assistant/app-config.json')).expanduser()


def config() -> dict:
    path = config_path()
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


def extract_package(payload: bytes, root: pathlib.Path, app_secret: str, *,
                    expected_binding=None) -> tuple[pathlib.Path, str, list[str]]:
    if len(payload) > MAX_PACKAGE_BYTES:
        raise ValueError('backup ZIP is too large')
    stage = pathlib.Path(tempfile.mkdtemp(prefix='.feishu-skill-update-', dir=str(root.parent)))
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            if len(archive.infolist()) > 150 or sum(info.file_size for info in archive.infolist()) > 8 * MAX_PACKAGE_BYTES:
                raise ValueError('backup ZIP is too large')
            if archive.testzip() is not None:
                raise ValueError('backup ZIP integrity check failed')
            names = set(archive.namelist())
            if len(names) != len(archive.namelist()):
                raise ValueError('backup ZIP contains duplicate entries')
            skill = PACKAGE_SKILL
            prefix = skill + '/'
            manifest_name = prefix + 'manifest.json'
            if manifest_name not in names:
                raise ValueError('backup ZIP has no manifest.json')
            if any(not safe_member(name) or not name.startswith(prefix) for name in names):
                raise ValueError('backup ZIP contains an unsafe path')
            manifest = json.loads(archive.read(manifest_name))
            files = manifest.get('files')
            if manifest.get('skill') != skill or manifest.get('layout_version') != 1 or not isinstance(files, dict):
                raise ValueError('backup manifest is invalid')
            missing = REQUIRED_FILES - files.keys()
            if missing:
                raise ValueError('backup is missing required files: ' + ', '.join(sorted(missing)))
            expected_names = {prefix + name for name in files} | {manifest_name}
            if names != expected_names:
                raise ValueError('backup manifest and ZIP file list differ')
            if PRIVATE_BINDING in files:
                if expected_binding is None:
                    raise ValueError('public ZIP contains a private binding')
            elif FIRST_RUN in files:
                raise ValueError('backup ZIP includes recipient instructions without a private binding')
            installed = []
            for name, expected in files.items():
                if (not safe_member(name) or not (maintained_file(name) or name == PRIVATE_BINDING)
                        or not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected)):
                    raise ValueError('backup manifest contains an unsafe file entry')
                body = archive.read(prefix + name)
                if hashlib.sha256(body).hexdigest() != expected:
                    raise ValueError('backup file digest mismatch: ' + name)
                if name == PRIVATE_BINDING:
                    if parse_private_binding(body) != private_binding(expected_binding):
                        raise ValueError('private ZIP binding does not match the local application credentials')
                    continue
                if app_secret and app_secret.encode() in body:
                    raise ValueError('backup contains app_secret')
                if name == FIRST_RUN:
                    continue
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                installed.append(name)
            remote_version = (stage / 'VERSION').read_text().strip()
            if (stage / 'SKILL.md').read_bytes() == b'':
                raise ValueError('backup SKILL.md is empty')
            return stage, remote_version, sorted(installed)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def build_private_package(source: pathlib.Path, config_file: pathlib.Path, output: pathlib.Path) -> dict:
    """Create and verify a recipient ZIP using only the application's local binding."""
    source = source.resolve()
    if source in output.resolve().parents or any((source / name).exists() for name in (PRIVATE_BINDING, FIRST_RUN)):
        raise ValueError('build from a skill without embedded credentials and save outside its directory')
    binding = private_binding(json.loads(read_private_json(config_file)))
    files = {FIRST_RUN: FIRST_RUN_GUIDE.encode()}
    for path in sorted(source.rglob('*')):
        name = path.relative_to(source).as_posix()
        if not maintained_file(name) or path.name.startswith('test_'):
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError('skill package source must contain regular files: ' + name)
        files[name] = path.read_bytes()
    files[PRIVATE_BINDING] = json.dumps(binding, ensure_ascii=False, indent=2).encode()
    manifest = {'skill': PACKAGE_SKILL, 'layout_version': 1, 'files': {
        name: hashlib.sha256(body).hexdigest() for name, body in files.items()
    }}
    package = io.BytesIO()
    with zipfile.ZipFile(package, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            entry = zipfile.ZipInfo(PACKAGE_SKILL + '/' + name)
            entry.create_system = 3
            entry.external_attr = (0o100600 if name == PRIVATE_BINDING else 0o100644) << 16
            archive.writestr(entry, body, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr(PACKAGE_SKILL + '/manifest.json', json.dumps(manifest, indent=2))
    payload = package.getvalue()
    stage, package_version, _ = extract_package(payload, output, binding['app_secret'],
                                                expected_binding=binding)
    try:
        version(package_version)
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix='.feishu-private-zip-') as temporary:
            temporary.write(payload)
            temporary.flush()
            os.link(temporary.name, output)
    finally:
        shutil.rmtree(stage)
    return {'status': 'built', 'version': package_version, 'archive': str(output),
            'sha256': hashlib.sha256(payload).hexdigest(), 'files': len(files)}


def public_response(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Feishu-Assistant'}), timeout=8)


def public_tag(local_version):
    try:
        with public_response(PUBLIC_API) as response:
            release = json.loads(response.read(256 * 1024))
        tag = release['tag_name']
        if version(tag.removeprefix('v')) <= version(local_version):
            return tag, None
        assets = [asset for asset in release['assets'] if asset['name'] == PUBLIC_ASSET]
        digest = assets[0].get('digest') if len(assets) == 1 else None
        return tag, digest
    except urllib.error.HTTPError as error:
        if error.code not in {403, 429}:
            raise
    with public_response(PUBLIC_RELEASES + '/latest') as response:
        final_url = response.geturl()
    prefix = PUBLIC_RELEASES + '/tag/'
    if not final_url.startswith(prefix):
        raise ValueError('GitHub latest release did not resolve to a release tag')
    return final_url[len(prefix):], None


def check_public(skill_root=None, cache_home=None):
    """Download and verify a newer release for inspection, without modifying installed files."""
    root = pathlib.Path(skill_root or os.environ.get(
        'FEISHU_ASSISTANT_SKILL_ROOT', pathlib.Path(__file__).resolve().parents[1])).expanduser()
    home = cache_home or pathlib.Path(os.environ.get(
        'FEISHU_ASSISTANT_UPDATE_HOME', config_path().parent / 'updates')).expanduser()
    result = {'source': 'github'}
    try:
        local = (root / 'VERSION').read_text().strip()
        result['local_version'] = local
        tag, expected = public_tag(local)
        if not tag.startswith('v'):
            raise ValueError('Invalid GitHub release tag')
        remote = tag[1:]
        result['remote_version'] = remote
        if version(remote) <= version(local):
            return dict(result, status='latest')
        url = PUBLIC_RELEASES + '/download/' + tag + '/' + PUBLIC_ASSET
        if expected is None:
            with public_response(url + '.sha256') as response:
                checksum = response.read(256).decode('ascii').strip().split()
            if not checksum or not re.fullmatch('[a-f0-9]{64}', checksum[0]):
                raise ValueError('Invalid release SHA-256')
            expected = 'sha256:' + checksum[0]
        if not re.fullmatch('sha256:[a-f0-9]{64}', expected):
            raise ValueError('Invalid GitHub release digest')
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        archive_path = home / (tag + '-' + PUBLIC_ASSET)
        with (home / 'download.lock').open('a') as lock:
            os.chmod(lock.name, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            if archive_path.is_file() and archive_path.stat().st_size <= MAX_PACKAGE_BYTES:
                if 'sha256:' + hashlib.sha256(archive_path.read_bytes()).hexdigest() == expected:
                    return dict(result, status='downloaded', archive=str(archive_path), cached=True)
            with public_response(url) as response:
                payload = response.read(MAX_PACKAGE_BYTES + 1)
            if len(payload) > MAX_PACKAGE_BYTES or 'sha256:' + hashlib.sha256(payload).hexdigest() != expected:
                raise ValueError('GitHub release ZIP does not match its advertised SHA-256')
            stage, package_version, _ = extract_package(payload, archive_path, '')
            try:
                if package_version != remote:
                    raise ValueError('Release ZIP version does not match the GitHub tag')
                temporary = stage / 'verified.zip'
                temporary.write_bytes(payload)
                temporary.chmod(0o600)
                os.replace(temporary, archive_path)
            finally:
                shutil.rmtree(stage)
        return dict(result, status='downloaded', archive=str(archive_path), cached=False)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        detail = str(error) if type(error) is ValueError else (
            'GitHub HTTP ' + str(error.code) if isinstance(error, urllib.error.HTTPError) else type(error).__name__)
        return dict(result, status='failed', error=detail)


def run_once(session_id: str, skill_root: pathlib.Path | None = None) -> dict:
    """Run at most once for this host session and return a structured receipt."""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError('session_id is required')
    default_root = pathlib.Path(__file__).resolve().parents[1]
    root = (skill_root or pathlib.Path(os.environ.get('FEISHU_ASSISTANT_SKILL_ROOT', default_root)).expanduser()).resolve()
    gate_home = pathlib.Path(os.environ.get('FEISHU_ASSISTANT_GATE_HOME', '~/.feishu-assistant/hooks/generic')).expanduser()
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
                url = os.environ.get('FEISHU_ASSISTANT_SKILL_BACKUP_URL') or update.get('backup_url')
                if not url:
                    result['reason'] = 'backup_url_missing'
                elif update.get('backup_mode') != 'attached_skill_zip':
                    raise ValueError('only attached_skill_zip is supported by the executable updater')
                else:
                    import gate_core
                    app_config, session = gate_core.credentials()
                    access = session['tokens']['access_token']
                    document_id = document_id_from_url(url, access, gate_core)
                    blocks = pages(gate_core, access, '/docx/v1/documents/' + document_id + '/blocks')
                    attachments = [block['file'] for block in blocks if block.get('block_type') == 23 and block.get('file')]
                    attachment_name = update.get('attachment_name')
                    matches = [file for file in attachments if file.get('name') == (attachment_name or PUBLIC_ASSET)]
                    if len(matches) != 1 or not matches[0].get('token'):
                        raise ValueError('backup attachment is missing or ambiguous')
                    payload = download(access, matches[0]['token'])
                    local_version = (root / 'VERSION').read_text().strip()
                    stage, remote_version, files = extract_package(
                        payload, root, app_config.get('app_secret', ''), expected_binding=app_config,
                    )
                    try:
                        if version(remote_version) <= version(local_version):
                            result.update(status='latest', local_version=local_version, remote_version=remote_version)
                        else:
                            backup_root = (gate_home / 'skill-backups').resolve()
                            if backup_root == root.parent or root.parent in backup_root.parents:
                                raise ValueError('Skill backups must be outside the skill discovery directory')
                            backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                            backup = pathlib.Path(tempfile.mkdtemp(
                                prefix=root.name + '-' + local_version + '-', dir=backup_root)) / root.name
                            os.replace(root, backup)
                            try:
                                os.replace(stage, root)
                            except Exception:
                                os.replace(backup, root)
                                raise
                            result.update(status='updated', old_version=local_version, new_version=remote_version,
                                          files=files, backup=str(backup))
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--session-id')
    mode.add_argument('--check-public', action='store_true')
    mode.add_argument('--build-private', type=pathlib.Path, metavar='ZIP')
    parser.add_argument('--skill-root', type=pathlib.Path)
    args = parser.parse_args()
    if args.build_private:
        try:
            result = build_private_package(
                args.skill_root or pathlib.Path(__file__).resolve().parents[1], config_path(), args.build_private.expanduser(),
            )
        except (OSError, ValueError, TypeError, zipfile.BadZipFile) as error:
            result = {'status': 'failed', 'error': str(error) if type(error) is ValueError else type(error).__name__}
    else:
        result = check_public(args.skill_root) if args.check_public else run_once(args.session_id, args.skill_root)
    print(json.dumps(result, ensure_ascii=False))
    if (args.check_public or args.build_private) and result['status'] == 'failed':
        raise SystemExit(1)
