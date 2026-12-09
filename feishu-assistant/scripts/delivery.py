"""Prepare and execute a confirmed update to a project's Feishu delivery block."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
import uuid

import gate_core as gate

SCRIPT = Path(__file__).resolve()


def object_id(value):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', value):
        raise ValueError('Use a Feishu object ID')
    return value


def api(method, path, token, body=None):
    response = gate.http(method, path, token, body)
    if response.get('code') != 0:
        code = response.get('code')
        raise ValueError('Feishu API rejected the request (code ' + str(code if isinstance(code, int) else 'unknown') + ')')
    return response['data']


def user_session():
    config, session = gate.credentials()
    local = session['identity']
    response = gate.http('GET', '/authen/v1/user_info', session['tokens']['access_token'])
    profile = response.get('data', {})
    if response.get('code') != 0 or any(
        not local.get(key) or profile.get(key) != local[key] for key in ('open_id', 'tenant_key')
    ) or not profile.get('name'):
        raise ValueError('Feishu user identity does not match the local binding')
    session = {**session, 'identity': {**local, 'name': profile['name']}}
    return config, session


def document_path(document_id):
    return '/docx/v1/documents/' + object_id(document_id)


def block_path(target, revision):
    return (document_path(target['document_id']) + '/blocks/' + object_id(target['block_id'])
            + '?document_revision_id=' + str(revision))


def snapshot(target, token):
    document = api('GET', document_path(target['document_id']), token)['document']
    revision = document['revision_id']
    if type(revision) is not int or revision < 0:
        raise ValueError('Feishu returned an invalid revision')
    block = api('GET', block_path(target, revision), token)['block']
    if block['block_id'] != target['block_id'] or block['block_type'] != 2:
        raise ValueError('The delivery target must be an existing plain text paragraph')
    runs = []
    for element in block['text']['elements']:
        run = element.get('text_run', {})
        if set(element) != {'text_run'} or set(run) - {'content', 'text_element_style'} or any(
            value is not False and value is not None for value in run.get('text_element_style', {}).values()
        ):
            raise ValueError('The delivery target must contain plain text without inline formatting')
        runs.append(run['content'])
    return document['title'], revision, ''.join(runs)


def project_path(project):
    path = Path(project).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError('Use the absolute path of an existing project folder')
    return path.resolve()


def binding_path(project):
    key = hashlib.sha256(os.fsencode(project_path(project))).hexdigest()
    return gate.CONFIG.parent / 'delivery-bindings' / (key + '.json')


def document_url(url, document_id):
    parsed = urlsplit(url)
    hostname = parsed.hostname or ''
    if (parsed.scheme != 'https' or not hostname.endswith('.feishu.cn') or parsed.netloc != hostname
            or parsed.path != '/docx/' + document_id):
        raise ValueError('Use the HTTPS link of the Feishu document, ending in /docx/<document ID>')
    return parsed._replace(query='', fragment='').geturl()


def target_for(project, config, session):
    path = binding_path(project)
    if not path.is_file():
        raise ValueError('This project has no delivery target. Run the local bind command first.')
    binding = json.loads(path.read_text())
    if binding['app_id'] != config['app_id'] or binding['tenant_key'] != session['identity']['tenant_key']:
        raise ValueError('The delivery target belongs to a different application or tenant')
    return binding['target']


def bind(project, url, block_id):
    project = project_path(project)
    document_id = object_id(urlsplit(url).path.rsplit('/', 1)[-1])
    target = {'document_id': document_id, 'block_id': object_id(block_id), 'url': document_url(url, document_id)}
    config, session = user_session()
    title, revision, _ = snapshot(target, session['tokens']['access_token'])
    gate.save(binding_path(project), {'app_id': config['app_id'], 'tenant_key': config['tenant_key'], 'target': target})
    return {'project': str(project), 'title': title, 'revision': revision, **target}


def status(project):
    config, session = user_session()
    target = target_for(project, config, session)
    title, revision, content = snapshot(target, session['tokens']['access_token'])
    return {'title': title, 'revision': revision, 'content': content, **target}


def file_snapshot(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def prepare(project, session_id, content, evidence):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', session_id):
        raise ValueError('Use the session ID from the current host')
    if not content.strip() or len(content) > 4000:
        raise ValueError('Supply 1 to 4000 characters of delivery text')
    if not 1 <= len(evidence) <= 10:
        raise ValueError('Supply 1 to 10 source links')
    for url in evidence:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                or len(url) > 2048 or any(char.isspace() for char in url)):
            raise ValueError('Supply HTTPS source links without embedded credentials')
    new = content.strip() + '\n\n依据\n' + '\n'.join(evidence)
    config, session = user_session()
    target = target_for(project, config, session)
    title, revision, old = snapshot(target, session['tokens']['access_token'])
    if old == new:
        return {'status': 'already_current', 'url': target['url'], 'revision': revision}

    batch_id = uuid.uuid4().hex
    folder = gate.RUNTIME / 'delivery' / batch_id
    payload_path = folder / 'payload.json'
    gate.save(payload_path, {'target': target, 'old': old, 'new': new, 'revision': revision})
    identity = {key: session['identity'][key] for key in ('open_id', 'tenant_key', 'name')}
    signature = '<at user_id="' + identity['open_id'] + '">' + identity['name'] + '</at>'
    plan = {
        'id': batch_id, 'session_id': session_id, 'expires_at': time.time() + 3600, 'approval': 'mcp',
        'preview': (f"项目交付同步\n{title}\n{target['url']}\n段落 {target['block_id']} · 修订 {revision}"
                    f"\n\n当前内容\n{old}\n\n替换为\n{new}"),
        'argv': [sys.executable, str(SCRIPT), 'execute', str(payload_path)],
        'files': [file_snapshot(path) for path in (SCRIPT, Path(gate.__file__).resolve(), payload_path)],
        'result_path': str(folder / 'result.json'),
        'identity': identity,
        'feedback': {
            'receive_id': identity['open_id'], 'uuid': str(uuid.uuid4()),
            'template': ('项目交付同步\n{result_status}\n{item_results}\n{actual_links}\n{failure_reason}'
                         '\n发起人：' + signature.replace('{', '{{').replace('}', '}}')),
        },
    }
    with gate.locked():
        return gate.prepare_plan(plan)


def load_batch(session_id, batch_id):
    path = gate.batch_path(batch_id)
    if not path.is_file():
        raise ValueError('No delivery workflow batch exists for this session')
    value = json.loads(path.read_text())
    plan = value['plan']
    payload = gate.RUNTIME / 'delivery' / batch_id / 'payload.json'
    if (plan['session_id'] != session_id or plan.get('argv', [])[1:] != [str(SCRIPT), 'execute', str(payload)]
            or value.get('digest') != gate.digest(plan)):
        raise ValueError('No delivery workflow batch exists for this session')
    if file_snapshot(payload) not in plan['files']:
        raise ValueError('The delivery preview file changed')
    return value, json.loads(payload.read_text())


def result(status, observation, target, reason=''):
    return {'result_status': status, 'item_results': observation, 'actual_links': target['url'], 'failure_reason': reason}


def update(payload, token):
    target = payload['target']
    _, revision, content = snapshot(target, token)
    if content == payload['new']:
        return result('成功', f'回读确认交付段落内容一致（修订 {revision}）。', target)
    if content != payload['old'] or revision != payload['revision']:
        return result('失败', '交付预览已过期。', target, '文档修订已变化，请重新生成预览。')
    try:
        api('PATCH', block_path(target, revision), token, {
            'update_text_elements': {'elements': [{'text_run': {'content': payload['new']}}]},
        })
        _, observed_revision, observed_text = snapshot(target, token)
    except (OSError, ValueError, KeyError, TypeError):
        return result('结果未知', '未能确认交付段落，需回读核实。', target)
    if observed_text != payload['new']:
        return result('结果未知', '回读内容与交付预览不一致。', target)
    return result('成功', f'回读确认已更新交付段落（修订 {observed_revision}）。', target)


def execute(payload_path):
    batch_id = os.environ.get('FEISHU_APPROVED_BATCH', '')
    expected = gate.RUNTIME / 'delivery' / batch_id / 'payload.json'
    result_path = expected.with_name('result.json')
    if (not batch_id or Path(payload_path) != expected or os.environ.get('FEISHU_RESULT_PATH') != str(result_path)
            or 'FEISHU_ASSISTANT_APPROVED_IDENTITY' not in os.environ):
        raise ValueError('Execution requires the approved batch environment')
    with gate.locked():
        value = json.loads(gate.batch_path(batch_id).read_text())
        _, payload = load_batch(value['plan']['session_id'], batch_id)
        if value['status'] != 'running' or value.get('execution_pid') != os.getppid() or not gate.feedback_authorized(value):
            raise ValueError('Only the approved gate can start the delivery worker')
    target = payload['target']
    lock_key = gate.digest([value['plan']['app_id'], target['document_id'], target['block_id']])
    lock_path = gate.RUNTIME / 'delivery' / (lock_key + '.lock')
    with lock_path.open('a') as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = json.loads(gate.batch_path(batch_id).read_text())
        if current.get('cancel_requested'):
            raise ValueError('The delivery was cancelled before execution started')
        _, session = gate.credentials(value['plan'])
        gate.save(result_path, update(payload, session['tokens']['access_token']))


def reconcile(session_id, batch_id, finalize=False):
    with gate.locked():
        value, payload = load_batch(session_id, batch_id)
        if value['status'] == 'running':
            gate.settle(gate.batch_path(batch_id), value)
    plan = value['plan']
    _, session = gate.verified_batch_credentials(plan)
    _, revision, content = snapshot(payload['target'], session['tokens']['access_token'])
    observed = 'matched' if content == payload['new'] else 'previous' if content == payload['old'] else 'changed'
    outcome = {'observation': observed, 'revision': revision, 'url': payload['target']['url'],
               'status': value['status'], 'feedback_status': value['feedback_status']}
    if not finalize or observed != 'matched':
        return outcome
    if value['status'] != gate.RECOVERY or not gate.feedback_authorized(value):
        raise ValueError('Only a confirmed delivery awaiting recovery can send a verified receipt')
    evidence_file = Path(plan['result_path']).with_name('readback-' + uuid.uuid4().hex + '.json')
    gate.save(evidence_file, {**outcome, 'content': content})
    evidence = {'target': payload['target']['block_id'], 'observation': f'Exact text at revision {revision}',
                'source': str(evidence_file), 'sha256': file_snapshot(evidence_file)['sha256']}
    report_path = evidence_file.with_suffix('.report.json')
    gate.save(report_path, {'result': result('成功', f'回读确认交付段落内容一致（修订 {revision}）。', payload['target']),
                            'evidence': [evidence]})
    return gate.resolve_recovery(batch_id, report_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    binding = commands.add_parser('bind', help='Bind a project to a dedicated text block')
    binding.add_argument('project')
    binding.add_argument('document_url')
    binding.add_argument('block_id')
    worker = commands.add_parser('execute', help=argparse.SUPPRESS)
    worker.add_argument('payload')
    args = parser.parse_args()
    if args.command == 'bind':
        print(json.dumps(bind(args.project, args.document_url, args.block_id), ensure_ascii=False))
    else:
        execute(args.payload)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(str(error) if type(error) is ValueError else 'Feishu delivery data or service is unavailable')
