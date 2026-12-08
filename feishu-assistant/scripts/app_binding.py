"""Validate the application credentials shared by OAuth and private packages."""
import json
import os
from pathlib import Path
import re

REDIRECT = 'http://127.0.0.1:8789/callback'
PRIVATE_BINDING = 'assets/private-binding.json'
BINDING_KEYS = ('app_id', 'app_secret', 'tenant_key', 'redirect_uri')
PRIVATE_SCOPES = (
    'contact:user:search', 'docs:document.media:download', 'docs:document.media:upload',
    'docx:document', 'docx:document.block:convert', 'docx:document:readonly', 'drive:drive',
    'im:chat:read', 'im:message.group_msg:get_as_user', 'im:message.p2p_msg:get_as_user',
    'im:message:readonly', 'search:docs:read', 'search:message', 'wiki:node:create',
    'wiki:node:read', 'wiki:node:retrieve', 'wiki:space:read', 'wiki:wiki:readonly',
)


def private_binding(config):
    if not isinstance(config, dict):
        raise ValueError('应用配置须为 JSON 对象。')
    binding = {key: config.get(key) for key in BINDING_KEYS}
    if (not re.fullmatch(r'cli_[A-Za-z0-9]+', str(binding['app_id']))
            or not all(isinstance(binding[key], str) and binding[key]
                       and not binding[key].startswith('<')
                       and not any(character.isspace() for character in binding[key])
                       for key in ('app_secret', 'tenant_key'))
            or binding['redirect_uri'] != REDIRECT):
        raise ValueError('私有绑定须包含有效的 App ID、App Secret、企业标识和本机回调地址。')
    return binding


def parse_private_binding(payload):
    value = json.loads(payload)
    binding = private_binding(value)
    if binding != value:
        raise ValueError('私有绑定文件只能包含应用凭证、企业标识和本机回调地址。')
    return binding


def read_private_json(path: Path) -> bytes:
    with path.open('rb') as source:
        if os.fstat(source.fileno()).st_mode & 0o077:
            raise ValueError('凭证文件须仅本人可读写。请先将权限设为 600。')
        return source.read()
