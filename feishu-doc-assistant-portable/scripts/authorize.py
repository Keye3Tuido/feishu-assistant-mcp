"""Authorize a local Feishu account with a loopback callback and OAuth PKCE."""
import argparse
import base64
import hashlib
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import gate_core as gate

REDIRECT = 'http://127.0.0.1:8789/callback'


def authorization_code(config, scopes, verifier):
    state = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    params = {'client_id': config['app_id'], 'redirect_uri': REDIRECT, 'response_type': 'code',
              'scope': ' '.join(scopes), 'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256'}
    url = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize?' + urlencode(params)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if (self.headers.get('Host') != '127.0.0.1:8789' or parsed.path != '/callback'
                    or parsed.netloc or query.get('state') != [state]):
                self.send_error(400)
                return
            code = query.get('code', [])
            result['code'] = code[0] if len(code) == 1 and not query.get('error') else None
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write('已收到飞书授权结果。请返回终端核对登录身份。'.encode())

    with HTTPServer(('127.0.0.1', 8789), Callback) as callback:
        if not webbrowser.open(url):
            print('请在自己的浏览器打开以下授权链接：', url)
        deadline = time.monotonic() + 600
        while not result and (remaining := deadline - time.monotonic()) > 0:
            callback.timeout = remaining
            callback.handle_request()
    if not result.get('code'):
        raise ValueError('飞书授权已取消或等待超时。')
    return result['code']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', action='append', required=True, help='Repeat for each Feishu user scope')
    args = parser.parse_args()
    config = json.loads(gate.CONFIG.read_text())
    if gate.CONFIG.stat().st_mode & 0o077:
        raise ValueError('应用配置须仅本人可读写。请先将权限设为 600。')
    if config.get('redirect_uri') != REDIRECT:
        raise ValueError('请在配置和飞书后台使用 ' + REDIRECT)
    if not re.fullmatch(r'cli_[A-Za-z0-9]+', config['app_id']) or not config['app_secret'] or config['app_secret'].startswith('<'):
        raise ValueError('请先在私有配置中填写应用凭证。')
    if gate.SESSION.exists():
        raise ValueError('会话文件已存在。补授权或换绑时，请先读取绑定指南并选择单独的私有会话文件。')
    if any(not re.fullmatch(r'[a-zA-Z0-9_:.-]+', item) for item in args.scope):
        raise ValueError('请为每个官方用户权限分别传入一个 --scope。')
    scopes = list(dict.fromkeys([*args.scope, 'offline_access']))
    verifier = secrets.token_urlsafe(48)
    print('应用', config['app_id'], '。请在飞书授权页核对企业和账号。', flush=True)
    code = authorization_code(config, scopes, verifier)
    tokens = gate.http('POST', '/authen/v2/oauth/token', '', {
        'grant_type': 'authorization_code', 'client_id': config['app_id'], 'client_secret': config['app_secret'],
        'code': code, 'redirect_uri': REDIRECT, 'code_verifier': verifier,
    })
    if tokens.get('code') != 0 or not tokens.get('access_token') or not tokens.get('refresh_token'):
        error_code = tokens.get('code')
        raise ValueError('飞书未发放可续期的用户令牌。请核对权限和应用版本。错误码 ' +
                         str(error_code if isinstance(error_code, int) else '未知'))
    response = gate.http('GET', '/authen/v1/user_info', tokens['access_token'])
    if response.get('code') != 0:
        raise ValueError('飞书用户身份核验失败。')
    identity = {key: response['data'][key] for key in ('open_id', 'name', 'tenant_key')}
    tenant = config.get('tenant_key')
    if tenant not in ('', None, '<TENANT_KEY>', identity['tenant_key']):
        raise ValueError('授权账号的企业标识与配置不符。')
    print('登录账号', identity['name'], '，企业标识', identity['tenant_key'])
    if input('核对无误后输入“绑定”以保存到本机。 ').strip() != '绑定':
        raise ValueError('本次授权结果未保存。')
    gate.SESSION.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with gate.SESSION.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if gate.SESSION.exists() or json.loads(gate.CONFIG.read_text()) != config:
            raise ValueError('绑定配置在授权期间发生变化。请先核对本机配置。')
        config['tenant_key'] = identity['tenant_key']
        gate.save(gate.CONFIG, config)
        stored = {key: tokens[key] for key in ('access_token', 'refresh_token', 'scope') if key in tokens}
        stored['expires_at'] = time.time() + tokens['expires_in']
        gate.save(gate.SESSION, {'app_id': config['app_id'], 'identity': identity, 'tokens': stored, 'validated': True})
    print('飞书账号已绑定。')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, EOFError) as error:
        sys.exit(str(error) if type(error) is ValueError else '飞书授权未完成。请核对本机端口、配置和连接后重试。')
