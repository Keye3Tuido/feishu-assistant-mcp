#!/usr/bin/env python3
"""Host-independent Feishu approval, execution, and feedback engine."""
import ast, contextlib, datetime, fcntl, hashlib, json, os, pathlib, re, shlex, shutil, string, subprocess, sys, time, urllib.error, urllib.parse, urllib.request, uuid

HOOK_ID = os.environ.get('FEISHU_ASSISTANT_HOOK_ID', 'feishu-assistant-confirmation-feedback-gate')
VERSION = 3
ROOT = pathlib.Path(os.environ.get('FEISHU_ASSISTANT_GATE_HOME', pathlib.Path.home() / '.feishu-assistant/hooks/generic')).expanduser().resolve()
CONFIG = pathlib.Path(os.environ.get('FEISHU_ASSISTANT_CONFIG_PATH', pathlib.Path.home() / '.feishu-assistant/app-config.json')).expanduser()
SESSION = pathlib.Path(os.environ.get('FEISHU_ASSISTANT_SESSION_PATH', pathlib.Path.home() / '.feishu-assistant/session.json')).expanduser()
ENTRYPOINT = pathlib.Path(os.environ.get('FEISHU_ASSISTANT_GATE_ENTRY', pathlib.Path(__file__).with_name('gate.py'))).expanduser().resolve()
RUNTIME = ROOT / 'state'
TERMINAL = {'complete', 'partial', 'failed', 'declined', 'cancelled', 'expired'}
RECOVERY = 'needs_ai_recovery'
RESULT_STATUSES = {'成功', '部分成功', '失败', '结果未知'}
READ_POST = {'/search/v2/doc_wiki/search', '/suite/docs-api/search/object',
             '/contact/v3/users/search', '/im/v1/messages/search',
             '/docx/v1/documents/blocks/convert', '/drive/v1/metas/batch_query'}
TOKEN_POST = {'/authen/v2/oauth/token', '/auth/v3/tenant_access_token/internal'}


def request_kind(method, endpoint):
    """Classify official API semantics, not POST alone or words in payloads."""
    method = str(method).upper()
    path = urllib.parse.urlsplit(str(endpoint)).path
    if path.startswith('/open-apis/'):
        path = path[len('/open-apis'):]
    if method in {'GET', 'HEAD', 'OPTIONS'}:
        return 'read'
    if method == 'POST' and (path in READ_POST or path in TOKEN_POST or
            re.fullmatch(r'/bitable/v1/apps/[^/]+/tables/[^/]+/records/search', path)):
        return 'read'
    if method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        return 'write'
    return 'unknown'


def is_feishu(value):
    return bool(re.search(r'feishu|larksuite|飞书|/open-apis/', str(value), re.I))


def python_requests(source, inherited_scope=False, depth=0):
    """Inspect visible HTTP calls; local read/write calls never require this gate."""
    if depth > 20:
        return 'unknown'
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 'unknown' if inherited_scope or is_feishu(source) else 'local'
    bindings, aliases = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names: aliases[item.asname or item.name] = item.name
        elif isinstance(node, ast.ImportFrom):
            for item in node.names: aliases[item.asname or item.name] = (node.module or "") + "." + item.name
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = node.value

    def literal(node, depth=0):
        if depth > 8:
            return None
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [literal(x, depth + 1) for x in node.elts]
        if isinstance(node, ast.Name) and node.id in bindings:
            return literal(bindings[node.id], depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = literal(node.left, depth + 1), literal(node.right, depth + 1)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
        return None

    kinds = []
    network = {'request', 'Request', 'urlopen', 'http', 'get', 'head', 'options', 'post', 'put', 'patch', 'delete'}
    scope = inherited_scope or is_feishu(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
        receiver = ast.unparse(node.func.value) if isinstance(node.func, ast.Attribute) else ''
        receiver = aliases.get(receiver, receiver)
        qualified = aliases.get(name, '') if not receiver else receiver + '.' + name
        if '.' in qualified: receiver, name = qualified.rsplit('.', 1)
        if (receiver == 'subprocess' and name in {'run', 'call', 'check_call', 'check_output', 'Popen'}) or (receiver == 'os' and name in {'system', 'popen'}):
            child = literal(node.args[0]) if node.args else None
            if isinstance(child, list) and all(isinstance(x, str) for x in child):
                kinds.append(command_kind(shlex.join(child), depth + 1))
            elif isinstance(child, str):
                kinds.append(command_kind(child, depth + 1))
            elif scope:
                kinds.append('unknown')
            continue
        if name not in network:
            continue
        positional = [literal(x) for x in node.args]
        keywords = {x.arg: literal(x.value) for x in node.keywords}
        endpoint = keywords.get('url')
        if name in {'http', 'request'}:
            method = keywords.get('method', positional[0] if positional else None)
            endpoint = endpoint or (positional[1] if len(positional) > 1 else None)
        elif name == 'Request':
            endpoint = endpoint or (positional[0] if positional else None)
            has_data = any(x.arg == 'data' and not (isinstance(x.value, ast.Constant) and x.value.value is None) for x in node.keywords) or len(positional) > 1
            method = keywords.get('method', 'POST' if has_data else 'GET')
        elif name == 'urlopen':
            endpoint = endpoint or (positional[0] if positional else None)
            if not isinstance(endpoint, str):
                continue  # The Request constructor is inspected separately.
            method = 'POST' if len(positional) > 1 or 'data' in keywords else 'GET'
        else:
            # dict.get and similar local methods are not network calls.
            receiver = ast.unparse(node.func.value) if isinstance(node.func, ast.Attribute) else ''
            endpoint = endpoint or (positional[0] if positional else None)
            if not (is_feishu(endpoint) or (scope and re.search(r'requests|httpx|session|client', receiver, re.I))):
                continue
            method = name.upper()
        if is_feishu(endpoint) or (scope and (endpoint is None or str(endpoint).startswith('/'))):
            kinds.append(request_kind(method, endpoint))
    if 'write' in kinds:
        return 'write'
    if 'unknown' in kinds:
        return 'unknown'
    return 'read' if kinds else 'local'


def shell_substitutions(command):
    """Find executable substitutions while preserving shell quote boundaries."""
    output, quote, index = [], '', 0
    while index < len(command):
        ch = command[index]
        if ch == '\\' and quote != "'":
            index += 2;continue
        if ch == "'" and quote != '"':
            quote = '' if quote == "'" else "'";index += 1;continue
        if ch == '"' and quote != "'":
            quote = '' if quote == '"' else '"';index += 1;continue
        if quote != "'" and ch == '`':
            end = command.find('`', index + 1)
            if end < 0:return None
            output.append(command[index + 1:end]);index = end + 1;continue
        if (quote != "'" and command.startswith('$(', index)) or (not quote and command[index:index + 2] in {'<(', '>('}):
            start, end, depth = index + 2, index + 2, 1
            while end < len(command) and depth:
                if command[end] == '(' :depth += 1
                elif command[end] == ')':depth -= 1
                end += 1
            if depth:return None
            output.append(command[start:end - 1]);index = end;continue
        index += 1
    return output


# Only peel simple leading assignments. Never evaluate shell expressions or
# tokenize the Python source inside a here-document as shell arguments.
PYTHON_ENV = re.compile(
    r"""[ \t]*[A-Za-z_][A-Za-z0-9_]*=(?:[A-Za-z0-9_./:+~-]*|'[^'\r\n]*'|"""
    r'''"(?:\$(?:HOME|\{HOME\})/)?[^"$\\\x60\r\n]*")[ \t]+'''
)


def python_invocation(command):
    start = 0
    while (assignment := PYTHON_ENV.match(command, start)):
        start = assignment.end()
    if start and re.match(r'(?:[A-Za-z0-9_./+-]+/)?python[\d.]*[ \t]', command[start:]):
        return command[start:]
    return command


def command_kind(command, depth=0):
    """Inspect ordinary shell/HTTP/Python invocations without executing them."""
    if depth > 20:
        return 'unknown'
    invocation = python_invocation(command)
    if invocation != command:
        kind = command_kind(invocation, depth + 1)
        if kind != 'local':
            return kind
    # Parse heredoc bodies as Python before shell tokenization: Python string
    # quoting has different rules and must not be interpreted as shell quoting.
    heredoc = re.match(r"\s*(\S*python[\d.]*)\s+(?:-B\s+)?-?\s*<<\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2\s*\n(.*?)\n\3[ \t]*(?:\n|$)", command, re.S)
    if heredoc:
        body = heredoc[4]
        if not heredoc[2] and ('$' in body or '`' in body):
            return 'unknown' if is_feishu(command) else 'local'
        kinds = [python_requests(body, depth=depth + 1), command_kind(command[heredoc.end():], depth + 1)]
        return next((x for x in ['write', 'unknown', 'read'] if x in kinds), 'local')
    # Command substitution executes even inside double quotes. Never treat it
    # as printed file content merely because the outer command is local.
    substitutions = shell_substitutions(command)
    if substitutions is None:
        return 'unknown' if is_feishu(command) else 'local'
    if substitutions:
        kinds = [command_kind(x, depth + 1) for x in substitutions]
        if 'write' in kinds or 'unknown' in kinds:
            return 'write' if 'write' in kinds else 'unknown'
        if is_feishu(command):
            return 'unknown'  # Complex shell expansion requires explicit inspection.
    try:
        words = shlex.split(command)
        if '<<' not in command:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n')
            lexer.whitespace = ' \t\r'
            lexer.whitespace_split = True
            segments, current = [], []
            for token in lexer:
                if token and set(token) <= set(';&|\n'):
                    if current:
                        segments.append(shlex.join(current)); current = []
                else:
                    current.append(token)
            if current:
                segments.append(shlex.join(current))
            if len(segments) > 1:
                kinds = [command_kind(x, depth + 1) for x in segments]
                return next((x for x in ['write', 'unknown', 'read'] if x in kinds), 'local')
    except ValueError:
        return 'unknown' if is_feishu(command) else 'local'
    if not words:
        return 'local'
    executable = pathlib.Path(words[0]).name
    if re.fullmatch(r'python[\d.]*', executable):
        if '-c' in words:
            index = words.index('-c') + 1
            return python_requests(words[index], depth=depth + 1) if index < len(words) else 'local'
        if '<<' in command:
            lines = command.splitlines()
            return python_requests('\n'.join(lines[1:-1]), depth=depth + 1)
        script = next((x for x in words[1:] if x.endswith('.py')), None)
        if script and pathlib.Path(script).is_file():
            return python_requests(pathlib.Path(script).read_text(), is_feishu(script), depth + 1)
    # Built-in GitHub release commands operate on GitHub; asset paths and
    # release notes containing Feishu names are data, not Feishu API calls.
    # Shell substitutions and compound commands have already been inspected.
    if executable == 'gh' and len(words) >= 3 and words[1] == 'release' and words[2] in {
            'create', 'edit', 'delete', 'download', 'list', 'upload', 'view',
            'verify', 'verify-asset'}:
        return 'local'
    if executable == 'gh' and words[1:3] == ['extension', 'exec'] and len(words) > 3 and is_feishu(words[3]):
        return 'unknown'
    # Data read from a file or printed by a local command is not a remote mutation.
    if executable in {'cat', 'nl', 'head', 'tail', 'less', 'more', 'rg', 'grep', 'ls', 'stat', 'wc', 'diff', 'cp', 'mv', 'rm', 'mkdir', 'touch', 'chmod', 'tee', 'printf', 'echo'}:
        return 'local'
    # awk/sed/find can launch commands; only their non-executing forms are local.
    if executable == 'sed':
        # Only program operands are sed code. File names may themselves match
        # substitution syntax and must never be scanned as executable programs.
        programs, index, explicit = [], 1, False
        while index < len(words):
            arg = words[index]
            if arg in {'-e', '--expression', '-f', '--file'} and index + 1 < len(words):
                value = words[index + 1];index += 2;explicit = True
                if arg in {'-f', '--file'}:
                    try: value = pathlib.Path(value).read_text()
                    except OSError: return 'unknown' if is_feishu(command) else 'local'
                programs.append(value);continue
            if arg.startswith(('-e', '--expression=')) and arg != '-e':
                programs.append(arg[2:] if arg.startswith('-e') else arg.split('=', 1)[1]);explicit = True
            elif arg.startswith(('-f', '--file=')) and arg != '-f':
                try: programs.append(pathlib.Path(arg[2:] if arg.startswith('-f') else arg.split('=', 1)[1]).read_text())
                except OSError: return 'unknown' if is_feishu(command) else 'local'
                explicit = True
            elif arg == '--':
                if not explicit and index + 1 < len(words): programs.append(words[index + 1])
                break
            elif not arg.startswith('-'):
                if not explicit: programs.append(arg)
                break
            index += 1
        executable_programs = [p for p in programs if re.search(r'(?:^|[;{}\n])\s*(?:[\d,$]+\s*)?e(?:\s|$)|s(.).*\1.*\1[a-z]*e', p)]
        return 'unknown' if executable_programs and is_feishu(command + '\n'.join(executable_programs)) else 'local'
    if executable == 'awk' and not re.search(r'\bsystem\s*\(|\|\s*getline', command):
        return 'local'
    if executable == 'find' and not any(x in words for x in ['-exec', '-execdir', '-ok', '-okdir']):
        return 'local'
    if executable in {'curl', 'wget'}:
        return transfer_kind(words[1:], depth + 1)
    # Unrecognised executables do not acquire Feishu scope from output paths
    # or prose arguments. Visible remote targets and Feishu CLI names do.
    remote_targets = re.findall(r"https?://[^\s'\"]+", command)
    script_scope = False
    for arg in words[1:]:
        if pathlib.Path(arg).suffix in {'.js', '.ts', '.sh', '.rb', '.pl'}:
            try:
                if pathlib.Path(arg).is_file() and is_feishu(pathlib.Path(arg).read_text()): script_scope = True
            except OSError:
                pass
    return 'unknown' if is_feishu(executable) or any(is_feishu_url(u) for u in remote_targets) or script_scope else 'local'


def transfer_kind(args, depth=0):
    """Consume option arguments before interpreting methods or transfer boundaries."""
    if depth > 20:
        return 'unknown'
    args = list(args)
    kinds, urls = [], []
    method, explicit_method, get_data = 'GET', None, False
    data_options = {'-d', '--data', '--data-raw', '--data-binary', '--data-urlencode', '--json', '-F', '--form', '--form-string', '--post-data', '--post-file', '--body-data', '--body-file'}
    value_options = {'-H', '--header', '-u', '--user', '-o', '--output', '-D', '--dump-header', '-A', '--user-agent', '-e', '--referer', '-b', '--cookie', '-c', '--cookie-jar', '--connect-timeout', '--max-time', '--retry', '--proxy', '-x', '--cert', '--key', '--cacert', '--resolve', '--write-out', '-w'}
    index = 0
    while index < len(args):
        arg = args[index];index += 1
        if arg in {'--next', '-:'}:
            kinds.extend(request_kind(explicit_method or ('GET' if get_data else method), u) for u in urls if is_feishu_url(u))
            urls, method, explicit_method, get_data = [], 'GET', None, False
            continue
        option, equal, value = arg.partition('=')
        if not arg.startswith('--'):
            for prefix in ['-X', '-T', '-d', '-F', '-K', '-H', '-u', '-o', '-D', '-A', '-e', '-b', '-c', '-x', '-w']:
                if arg.startswith(prefix) and len(arg) > 2:
                    option, value, equal = prefix, arg[2:], True
                    break
        needs_value = option in data_options | value_options | {'-X', '--request', '--method', '-T', '--upload-file', '--url', '-K', '--config'}
        if needs_value and not equal:
            if index >= len(args):
                return 'unknown' if is_feishu(' '.join(args)) else 'local'
            value = args[index];index += 1
        if option in {'-K', '--config'}:
            try:
                source = pathlib.Path(value).read_text()
                converted = []
                for line in source.splitlines():
                    line = line.strip()
                    if not line or line.startswith('#'): continue
                    match = re.fullmatch(r'([\w-]+)\s*(?:[=:]\s*)?(.*)', line)
                    if not match: raise ValueError('Unknown curl config syntax')
                    key, val = match.groups()
                    key = key if key.startswith('-') else '--' + key
                    converted.append(key)
                    if val: converted.extend(shlex.split(val))
                if depth > 19: return 'unknown'
                # Insert in place: later command-line options retain curl precedence.
                return transfer_kind(args[:index - (1 if equal else 2)] + converted + args[index:], depth + 1)
            except (OSError, ValueError):
                return 'unknown' if is_feishu(' '.join(args)) else 'local'
        elif option in {'-X', '--request', '--method'}:
            explicit_method = value
        elif option in data_options:
            method = 'POST'
        elif option in {'-T', '--upload-file'}:
            method = 'PUT'
        elif option == '--url':
            urls.append(value)
        elif option in {'-G', '--get'}:
            get_data = True
        elif option in {'-I', '--head', '--spider'}:
            method = 'HEAD'
        elif option in value_options:
            continue
        elif arg.startswith(('https://', 'http://')):
            urls.append(arg)
    kinds.extend(request_kind(explicit_method or ('GET' if get_data else method), u) for u in urls if is_feishu_url(u))
    return next((x for x in ['write', 'unknown', 'read'] if x in kinds), 'local')


def is_feishu_url(value):
    host = urllib.parse.urlsplit(str(value)).hostname or ''
    return any(host == domain or host.endswith('.' + domain) for domain in ('feishu.cn', 'larksuite.com'))


def wrapped_tool_calls(args):
    """Read a restricted, literal-only orchestration grammar without executing JS.

    Unsupported expressions remain unknown. String payloads are data and are
    passed intact to the existing per-tool classifier.
    """
    source = args.get('code', '') if isinstance(args, dict) else args
    if not isinstance(source, str) or not source.strip() or len(source) > 200000:
        raise ValueError('Missing or oversized wrapper source')
    tokens = []
    pattern = re.compile(r'\s+|//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[A-Za-z_$][\w$]*|[{}\[\]():,;.]+')
    pos = 0
    while pos < len(source):
        match = pattern.match(source, pos)
        if not match:
            raise ValueError('Unsupported wrapper syntax')
        token = match.group(); pos = match.end()
        if token.isspace() or token.startswith(('//', '/*')):
            continue
        if token[0] in '{}[]():,;.': tokens.extend(token)
        else: tokens.append(token)
    index = 0; calls = []
    def take(expected=None):
        nonlocal index
        if index >= len(tokens) or (expected is not None and tokens[index] != expected):
            raise ValueError('Unexpected wrapper token')
        token = tokens[index]; index += 1; return token
    def peek(): return tokens[index] if index < len(tokens) else None
    def string_literal(token):
        # Accept JSON escapes plus escaped apostrophes in single-quoted JS.
        # Python literal decoding differs for JS identity and octal escapes.
        if any(char in token for char in '\r\n\u2028\u2029'):
            raise ValueError('Unsupported string line terminator')
        if token[0] == '"': return json.loads(token)
        body = token[1:-1]; normalized = []; offset = 0
        while offset < len(body):
            char = body[offset]; offset += 1
            if char == '\\':
                if offset >= len(body): raise ValueError('Incomplete string escape')
                escaped = body[offset]; offset += 1
                if escaped == "'": normalized.append("'")
                elif escaped in '\\"/bfnrtu': normalized.append('\\' + escaped)
                else: raise ValueError('Unsupported JavaScript escape')
            elif char == '"': normalized.append('\\"')
            else: normalized.append(char)
        return json.loads('"' + ''.join(normalized) + '"')
    def literal(depth=0):
        if depth > 30: raise ValueError('Wrapper nesting limit')
        token = take()
        if token == '{':
            result = {}
            while peek() != '}':
                key = take()
                if key.startswith(('"', "'")): key = string_literal(key)
                elif not re.fullmatch(r'[A-Za-z_$][\w$]*', key): raise ValueError('Invalid literal key')
                if key == '__proto__': raise ValueError('Object prototype syntax is unknown')
                if key in result: raise ValueError('Duplicate literal key')
                take(':'); result[key] = literal(depth + 1)
                if peek() != ',': break
                take(',')
            take('}'); return result
        if token == '[':
            result = []
            while peek() != ']':
                result.append(literal(depth + 1))
                if peek() != ',': break
                take(',')
            take(']'); return result
        if token.startswith(('"', "'")):
            return string_literal(token)
        if token in {'true', 'false', 'null'}: return json.loads(token)
        if re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', token): return json.loads(token)
        raise ValueError('Dynamic tool arguments are unknown')
    def expression(depth=0):
        if depth > 20: raise ValueError('Wrapper expression limit')
        if peek() == 'await': take('await')
        name = take()
        if name in {'text', 'image', 'audio', 'generatedImage'}:
            take('('); expression(depth + 1); take(')'); return
        if name == 'Promise':
            take('.'); method = take()
            if method not in {'all', 'allSettled'}: raise ValueError('Unknown Promise operation')
            take('('); take('[')
            while peek() != ']':
                expression(depth + 1)
                if peek() != ',': break
                take(',')
            take(']'); take(')'); return
        if name != 'tools': raise ValueError('Unknown wrapper operation')
        take('.'); tool = take()
        if not re.fullmatch(r'[A-Za-z_$][\w$]*', tool): raise ValueError('Unknown tool name')
        take('('); payload = literal(); take(')')
        if not isinstance(payload, (dict, str)): raise ValueError('Invalid tool payload')
        calls.append((tool, payload))
    while peek() is not None:
        expression()
        if peek() is not None: take(';')
    if not calls: raise ValueError('No known wrapped calls')
    return calls


def operation_kind(tool, args):
    """The gate protects Feishu only. Local filesystem operations are exempt."""
    name = tool.lower()
    if name in {'apply_patch', 'edit', 'write', 'read', 'read_file', 'write_file', 'list_directory', 'search_files'}:
        return 'local'
    command = args.get('command', args.get('cmd', '')) if isinstance(args, dict) else ''
    if command:
        return command_kind(command)
    endpoint = args.get('url', args.get('path', args.get('endpoint', ''))) if isinstance(args, dict) else ''
    if not endpoint and isinstance(args, dict) and isinstance(args.get('target'), dict):
        endpoint = args['target'].get('url', '')
    browser_scope = any(x in name for x in ('cua', 'browser', 'playwright')) and isinstance(args, dict) and is_feishu(args.get('code', ''))
    if not is_feishu(tool) and not is_feishu_url(endpoint) and not browser_scope:
        return 'local'
    parts = re.split(r'[^a-z0-9]+|_', re.sub(r'([a-z])([A-Z])', r'\1_\2', tool).lower())
    if any(x in parts for x in {'create', 'update', 'patch', 'delete', 'remove', 'send', 'reply', 'forward', 'upload', 'move', 'copy', 'invite', 'grant', 'revoke', 'rename', 'append', 'write', 'publish'}):
        return 'write'
    if isinstance(args, dict) and args.get('method'):
        return request_kind(args['method'], endpoint)
    if any(x in parts for x in {'read', 'get', 'list', 'search', 'fetch', 'download', 'query', 'convert', 'snapshot', 'status'}):
        return 'read'
    if 'cua' in name or 'browser' in name or 'playwright' in name:
        code = args.get('code', '') if isinstance(args, dict) else ''
        if re.search(r'\.(click|fill|type|press|submit|check|selectOption|setInputFiles)\s*\(', code):
            return 'unknown'
        if re.search(r'\.(getState|getSnapshot|snapshot|screenshot|getText|innerText|textContent|count|isVisible)\s*\(', code):
            return 'read'
    return 'unknown'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def permission_snapshot(response):
    """Project member permissions without conflating display metadata with access.

    Missing security fields remain distinct from explicit false values. Public
    permission settings and wiki inheritance must be checked separately.
    """
    data = response.get('data', response)
    if data.get('has_more') or data.get('page_token'):
        raise ValueError('Collect every permission page before comparison')
    fields = ('member_id', 'member_type', 'perm', 'perm_type', 'external_label', 'is_external', 'inherit_id', 'inherit_type')
    return sorted(canonical({k: x[k] for k in fields if k in x}) for x in data['items'])


def confirmation_from_prompt(prompt):
    """Accept an independent confirmation line, optionally with a pure question."""
    text = prompt.strip()
    text = re.sub(r'^```(?:text)?[ \t]*\n([^\n]+)\n```(?=\n|$)', r'\1', text)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    candidates, other = [], []
    for line in lines:
        normalized = line[1:-1].strip() if line.startswith('`') and line.endswith('`') and not line.startswith('``') else line
        match = re.fullmatch(r'确认飞书\s+([a-zA-Z0-9_-]{1,80})\s+([a-f0-9]{12})', normalized)
        (candidates if match else other).append(match if match else line)
    if len(candidates) != 1:
        return None
    # Additional prose is accepted only as a question. Scope changes, negation,
    # cancellation, quoted examples and competing instructions stay unapproved.
    conflicts = r'取消|撤销|别|不要|不执行|暂缓|暂停|暂时|先不|稍后|改|换|增加|删除|移动|覆盖|收件|收信|仅|只发|范围|示例|引用|假设|如果|能否|能不能|是否可以'
    questions = [re.sub(r'^请问[，,\s]*', '', line) for line in other]
    if any(not re.match(r'^(为什么|为何|怎么|如何|什么|哪|谁|何时|多久|这|为啥|执行需要)', line) or not line.endswith(('？', '?')) or re.search(conflicts, line) for line in questions):
        return None
    return candidates[0]


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + '.tmp-' + uuid.uuid4().hex)
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    tmp.chmod(0o600)
    os.replace(tmp, path)


@contextlib.contextmanager
def locked():
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUNTIME / 'gate.lock').open('a') as handle:
        os.chmod(handle.name, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def batches(session_id=None):
    for path in sorted(RUNTIME.glob('batch-*.json')):
        if len(path.suffixes) != 1:
            continue
        try:
            value = json.loads(path.read_text())
            if not isinstance(value, dict) or not isinstance(value.get('plan'), dict):
                raise ValueError('Invalid batch schema')
            if session_id is not None and value['plan'].get('session_id') != session_id:
                continue
            if value.get('digest') != digest(value['plan']) or value['status'] not in TERMINAL | {'approved', 'awaiting_confirmation', 'running', 'business_done', 'business_unknown', RECOVERY} or not isinstance(value['feedback_status'], str):
                raise ValueError('Invalid batch schema or digest')
            if not isinstance(value['plan'].get('expires_at'), (int, float)) or not isinstance(value['plan'].get('session_id'), str):
                raise ValueError('Invalid expiration or session')
        except (ValueError, KeyError, TypeError, OSError) as error:
            record_issue('invalid_batch', path, error)
            continue
        if value['status'] in {'approved', 'awaiting_confirmation'} and time.time() >= value['plan']['expires_at']:
            value['status'] = 'expired'
            save(path, value)
        if session_id is None or value['plan']['session_id'] == session_id:
            yield path, value


def record_issue(code, path=None, error=None):
    # Store only diagnostic metadata: never exception text, requests, or tokens.
    record = {'code': code, 'file': path.name if path else None,
              'error_type': type(error).__name__ if error else None}
    trace = error.__traceback__ if error else None
    while trace and trace.tb_next: trace = trace.tb_next
    if trace: record['line'] = trace.tb_lineno
    save(RUNTIME / ('diagnostic-' + (path.stem if path else 'hook') + '.json'), record)


def validate_template(template):
    allowed = {'result_status', 'item_results', 'actual_links', 'failure_reason'}
    if not isinstance(template, str):
        raise ValueError('Feedback template must be text')
    for _, field, spec, conversion in string.Formatter().parse(template):
        if field is not None and (field not in allowed or spec or conversion):
            raise ValueError('Feedback template accepts only the four plain result placeholders')


def same_account(expected, actual):
    return all(expected.get(key) and expected[key] == actual.get(key) for key in ('open_id', 'tenant_key'))


def approval_granted(value):
    approval = value.get('approval', {})
    mode = value['plan'].get('approval', 'session')
    if mode == 'mcp':
        return approval.get('source') == 'mcp_form' and approval.get('digest') == value['digest']
    return mode == 'session' and bool(approval.get('turn_id'))


def feedback_authorized(value):
    # Result delivery uses the original approval even after execution expires;
    # scripts need not remain on disk to report a completed operation.
    plan = value.get('plan', {})
    try:
        validate_template(plan['feedback']['template'])
        identity = plan['identity']
        signature = '<at user_id="' + identity['open_id'] + '">' + identity['name'] + '</at>'
        return (bool(plan.get('app_id')) and approval_granted(value) and not value.get('cancel_requested') and
                value.get('digest') == digest(plan) and
                plan['feedback']['receive_id'] == identity['open_id'] and
                signature.replace('{', '{{').replace('}', '}}') in plan['feedback']['template'] and
                '发起人：' in plan['feedback']['template'])
    except (KeyError, TypeError, ValueError):
        return False


def batch_path(batch_id):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', batch_id):
        raise ValueError('Invalid batch id')
    return RUNTIME / ('batch-' + batch_id + '.json')


def intact(value):
    plan = value['plan']
    if digest(plan) != value['digest'] or time.time() >= plan['expires_at']:
        raise ValueError('Batch changed or expired; request a new confirmation')
    for item in plan['files']:
        if hashlib.sha256(pathlib.Path(item['path']).read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Approved file changed: ' + item['path'])


def prepare(path):
    return prepare_plan(json.loads(pathlib.Path(path).read_text()))


def preview_for(value):
    plan = value['plan']
    policy = '\n续做策略：仅对已锁定脚本使用逐步回执核查续做；已完成步骤跳过，未知结果暂停。已发出的完成反馈仅更新原消息，不另发一条。' if plan.get('checkpointed') else ''
    binding = '\n飞书应用 App ID：' + plan['app_id'] + '\n企业标识：' + plan['identity']['tenant_key']
    return {'batch_id': plan['id'], 'sha256': value['digest'], 'preview': plan['preview'] + binding + policy,
            'feedback_preview': plan['feedback']['template'],
            'confirmation': '确认飞书 ' + plan['id'] + ' ' + value['digest'][:12]}


def prepare_plan(plan):
    required = {'id', 'session_id', 'expires_at', 'preview', 'argv', 'files', 'result_path', 'identity', 'feedback'}
    if set(plan) - {'checkpointed', 'approval'} != required or not plan['session_id'] or not plan['preview'].strip():
        raise ValueError('Plan requires these fields plus optional checkpointed and approval: ' + ', '.join(sorted(required)))
    if plan.get('approval', 'session') not in ('session', 'mcp'):
        raise ValueError('Approval must be session or mcp')
    if 'checkpointed' in plan and plan['checkpointed'] is not True:
        raise ValueError('checkpointed must be true when present')
    if not isinstance(plan['argv'], list) or not plan['argv'] or not all(isinstance(x, str) for x in plan['argv']):
        raise ValueError('argv must be a nonempty string array; no shell command interpretation')
    if not plan['files'] or not all(pathlib.Path(x['path']).is_absolute() for x in plan['files']):
        raise ValueError('Snapshot all execution scripts, inputs and attachments as absolute files')
    if not any(x['path'] in plan['argv'] for x in plan['files']):
        raise ValueError('Execution script must be included in approved file snapshots')
    result_path = pathlib.Path(plan['result_path'])
    if not result_path.is_absolute() or any(pathlib.Path(x['path']) == result_path for x in plan['files']):
        raise ValueError('Result must be an absolute output path, separate from immutable inputs')
    if not time.time() < plan['expires_at'] <= time.time() + 86400:
        raise ValueError('Confirmation must expire within 24 hours')
    feedback = plan['feedback']
    validate_template(feedback['template'])
    identity = plan['identity']
    config, session = local_credentials()
    if not same_account(identity, session['identity']):
        raise ValueError('Batch identity does not match the local binding')
    plan['app_id'] = config['app_id']
    if feedback['receive_id'] != identity['open_id'] or feedback.get('status') is not None:
        raise ValueError('Feedback recipient must be the verified initiator')
    signature = '<at user_id="' + identity['open_id'] + '">' + identity['name'] + '</at>'
    if signature.replace('{', '{{').replace('}', '}}') not in feedback['template'] or '发起人：' not in feedback['template']:
        raise ValueError('Approved feedback must include the real initiator mention and signature')
    uuid.UUID(feedback['uuid'])
    value = {'plan': plan, 'digest': digest(plan), 'status': 'awaiting_confirmation', 'feedback_status': 'not_due'}
    intact(value)
    target = batch_path(plan['id'])
    if target.exists():
        raise ValueError('Batch id already exists; do not overwrite approvals or receipts')
    save(target, value)
    return preview_for(value)


class CheckpointError(RuntimeError):
    pass


class Checkpoints:
    """Reusable per-step receipts for an immutable, approved writer.

    inspect(receipt) is read-only and returns state done/absent/conflict/unknown.
    done includes the verified result; absent requires authoritative evidence
    that this particular effect has not occurred (not a missing search hit).
    """
    def __init__(self, batch_id=None):
        self.batch_id = batch_id or os.environ['FEISHU_APPROVED_BATCH']
        self.batch_file = batch_path(self.batch_id)
        self.path = self.batch_file.with_suffix('.steps.json')

    def step(self, key, request, inspect, mutate):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', key):
            raise ValueError('Invalid checkpoint key')
        with locked():
            value = json.loads(self.batch_file.read_text()); intact(value)
            if not value['plan'].get('checkpointed') or value['status'] != 'running' or not approval_granted(value):
                raise ValueError('Checkpoint requires a running, approved checkpointed batch')
            if value.get('cancel_requested'):
                raise CheckpointError('User cancelled; stop before the next remote mutation')
            local_credentials(value['plan'])
            journal = json.loads(self.path.read_text()) if self.path.exists() else {'batch_digest': value['digest'], 'steps': {}}
            if journal['batch_digest'] != value['digest']:
                raise ValueError('Checkpoint belongs to a different plan')
            signature = digest(request)
            receipt = journal['steps'].get(key)
            if receipt and receipt['request_digest'] != signature:
                raise CheckpointError('Step changed; new scope requires confirmation')
            observed = inspect(receipt)
            state = observed.get('state')
            if state == 'done':
                journal['steps'][key] = {**(receipt or {}), 'request_digest': signature, 'status': 'verified', 'result': observed['result'], 'verified_at': time.time()}
                save(self.path, journal)
                return observed['result']
            if state != 'absent' or (receipt and receipt['status'] == 'verified'):
                raise CheckpointError('Remote effect is unknown or conflicts; audit without repeating')
            if receipt and (receipt['status'] == 'acknowledged' or observed.get('retry_safe') is not True):
                raise CheckpointError('Previous request may still take effect; prove completion and absence before retry')
            local_credentials(value['plan'])
            receipt = {'request_digest': signature, 'status': 'sending', 'at': time.time()}
            journal['steps'][key] = receipt; save(self.path, journal)
            try:
                response = mutate()
            except Exception as error:
                receipt.update(status='unknown', error=type(error).__name__);save(self.path, journal)
                raise CheckpointError('Write response unknown; read back before resuming') from error
            receipt.update(status='acknowledged' if response.get('code') == 0 else 'failed', response=response)
            save(self.path, journal)
            if response.get('code') != 0:
                raise CheckpointError('Write failed with API code ' + str(response.get('code')))
            observed = inspect(receipt)
            if observed.get('state') != 'done':
                raise CheckpointError('Write receipt saved; remote result still requires verification')
            receipt.update(status='verified', result=observed['result'], verified_at=time.time());save(self.path, journal)
            return observed['result']


def http(method, path, token, body=None):
    if not path.startswith('/') or path.startswith('//') or '://' in path or '#' in path:
        raise ValueError('Only official relative API paths are accepted')
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request('https://open.feishu.cn/open-apis' + path, method=method, data=data,
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        return json.load(error)


def local_credentials(plan=None):
    config = json.loads(CONFIG.read_text())
    session = json.loads(SESSION.read_text())
    identity = session['identity']
    if session['app_id'] != config['app_id'] or identity['tenant_key'] != config['tenant_key']:
        raise ValueError('Application or tenant mismatch')
    if plan is not None and (plan.get('app_id') != config['app_id'] or not same_account(plan['identity'], identity)):
        raise ValueError('Approved batch does not match the current application or user binding')
    return config, session


def credentials(plan=None):
    if plan is None and 'FEISHU_ASSISTANT_APPROVED_IDENTITY' in os.environ:
        plan = json.loads(os.environ['FEISHU_ASSISTANT_APPROVED_IDENTITY'])
    lock = SESSION.with_suffix('.lock')
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        config, session = local_credentials(plan)
        if session['tokens'].get('expires_at', 0) < time.time() + 90:
            result = http('POST', '/authen/v2/oauth/token', '', {
                'grant_type': 'refresh_token', 'refresh_token': session['tokens']['refresh_token'],
                'client_id': config['app_id'], 'client_secret': config['app_secret']})
            if result.get('code') != 0 or not result.get('access_token'):
                raise ValueError('Credential refresh failed')
            session['tokens'].update(result)
            session['tokens']['expires_at'] = time.time() + result['expires_in']
            save(SESSION, session)
    return config, session


def verified_batch_credentials(plan):
    config, session = credentials(plan)
    response = http('GET', '/authen/v1/user_info', session['tokens']['access_token'])
    user = response.get('data', {})
    if response.get('code') != 0 or any(user.get(key) != plan['identity'][key] for key in ('open_id', 'tenant_key', 'name')):
        raise ValueError('Feishu user identity does not match the approved binding')
    return config, session


def read(path):
    query = json.loads(pathlib.Path(path).read_text())
    if set(query) - {'method', 'path', 'body'}:
        raise ValueError('Read request accepts only method, path and body')
    method, endpoint = query.get('method', 'GET'), query['path']
    if request_kind(method, endpoint) != 'read' or endpoint.split('?')[0] in TOKEN_POST:
        raise ValueError('Endpoint is not in the read-only allowlist')
    config, session = credentials()
    identity = http('GET', '/authen/v1/user_info', session['tokens']['access_token'])
    if identity.get('code') != 0 or identity.get('data', {}).get('open_id') != session['identity']['open_id'] or identity['data'].get('tenant_key') != config['tenant_key']:
        raise ValueError('Read identity verification failed')
    return http(method, endpoint, session['tokens']['access_token'], query.get('body'))


def finalize_result(value):
    if value['feedback_status'] == 'success':
        value['status'] = {'成功': 'complete', '部分成功': 'partial', '失败': 'failed', '结果未知': 'business_unknown'}[value['result']['result_status']]


def validate_result(result):
    if not isinstance(result, dict) or set(result) != {'result_status', 'item_results', 'actual_links', 'failure_reason'} or not all(isinstance(x, str) for x in result.values()):
        raise ValueError('Business result has an invalid schema')
    if result['result_status'] not in RESULT_STATUSES:
        raise ValueError('Business result status is invalid')
    return result


def summary(value):
    display = dict(value)
    if value['status'] in {'approved', 'awaiting_confirmation'} and time.time() >= value['plan']['expires_at']:
        display['status'] = 'expired'
    elif value['status'] not in {'declined', 'cancelled', 'expired'}:
        finalize_result(display)
    result = {'batch_id': value['plan']['id'], 'status': display['status'],
            'lifecycle': 'settled' if value['feedback_status'] == 'success' else display['status'],
            'result_status': value.get('result', {}).get('result_status'),
            'feedback_status': value['feedback_status'], 'attempt': value.get('attempt', 1)}
    if value['status'] == RECOVERY:
        result.update(next_action='ai_readback_then_resolve', recovery=value.get('recovery', {}))
    elif value['feedback_status'] in {'failed', 'unknown', 'sending'}:
        result['next_action'] = 'ai_audit_feedback'
    return result


def feedback(path, value):
    if value['feedback_status'] in {'success', 'unknown', 'sending'}:
        return
    if not feedback_authorized(value):
        record_issue('feedback_not_authorized', path)
        return
    value['feedback_retry_safe'] = True  # No sending request has started yet.
    config, _ = verified_batch_credentials(value['plan'])
    payload = value['plan']['feedback']
    text = payload['template'].format_map(value['result'])
    response = http('POST', '/auth/v3/tenant_access_token/internal', '', {
        'app_id': config['app_id'], 'app_secret': config['app_secret']})
    if response.get('code') != 0 or not response.get('tenant_access_token'):
        raise ValueError('Unable to obtain bot token')
    value['feedback_status'] = 'sending'
    existing_message = value.get('feedback_message_id')
    if existing_message and not value['plan'].get('checkpointed'):
        raise ValueError('Editing feedback was not authorized by this plan')
    value['feedback_operation'] = 'edit' if existing_message else 'send'
    value['feedback_retry_safe'] = False
    save(path, value)
    try:
        if existing_message:
            response = http('PUT', '/im/v1/messages/' + existing_message, response['tenant_access_token'], {
                'msg_type': 'text', 'content': json.dumps({'text': text}, ensure_ascii=False)})
        else:
            response = http('POST', '/im/v1/messages?receive_id_type=open_id', response['tenant_access_token'], {
                'receive_id': payload['receive_id'], 'msg_type': 'text',
                'content': json.dumps({'text': text}, ensure_ascii=False), 'uuid': payload['uuid']})
    except Exception:
        value['feedback_status'] = 'unknown'
        save(path, value)
        return
    if response.get('code') == 0 and (existing_message or response.get('data', {}).get('message_id')):
        value['feedback_status'] = 'success'
        value['feedback_message_id'] = existing_message or response['data']['message_id']
        finalize_result(value)
    else:
        value['feedback_status'] = 'failed' if response.get('code') != 0 else 'unknown'
        value['feedback_retry_safe'] = response.get('code') not in {None, 0}
    # Retain the returned message ID before any local persistence can fail.
    save(path.with_suffix('.feedback-attempt-' + str(value.get('attempt', 1)) + '.json'), response)
    save(path, value)


def reconcile_feedback(path, value):
    """An interrupted edit can be verified by reading the one existing message."""
    if value.get('feedback_operation') != 'edit' or not value.get('feedback_message_id'):
        return
    if not feedback_authorized(value):
        record_issue('feedback_not_authorized', path)
        return
    config, _ = verified_batch_credentials(value['plan'])
    token = http('POST', '/auth/v3/tenant_access_token/internal', '', {'app_id': config['app_id'], 'app_secret': config['app_secret']})
    if token.get('code') != 0 or not token.get('tenant_access_token'):
        raise ValueError('Unable to obtain feedback audit token')
    response = http('GET', '/im/v1/messages/' + value['feedback_message_id'], token['tenant_access_token'])
    items = response.get('data', {}).get('items', [])
    if response.get('code') == 0 and len(items) == 1 and items[0].get('message_id') == value['feedback_message_id']:
        text = json.loads(items[0].get('body', {}).get('content', '{}')).get('text')
        if text == value['plan']['feedback']['template'].format_map(value['result']):
            value['feedback_status'] = 'success';finalize_result(value);save(path, value)


def recover_interrupted_execution(path, value):
    if value['status'] != 'running':
        return
    pid = value.get('execution_pid', 0)
    if pid > 0:
        try:
            os.kill(pid, 0)
            return
        except PermissionError:
            return
        except ProcessLookupError:
            pass
    # An interrupted writer must be audited. Recovery never launches it again.
    value['status'] = RECOVERY
    value['result'] = {'result_status': '结果未知', 'item_results': '执行进程中断，已交由 AI 回查。', 'actual_links': '', 'failure_reason': '执行进程未正常完成'}
    value['recovery'] = {'reason': 'process_interrupted', 'attempt': value.get('attempt', 1)}
    if value.get('cancel_requested'):
        value.update(status='cancelled', feedback_status='cancelled')
    else:
        value['feedback_status'] = 'not_due'
    save(path, value)


def settle(path, value):
    if value['status'] == RECOVERY:
        return
    if value['status'] in {'cancelled', 'expired'}:
        return
    if value['feedback_status'] in {'pending', 'failed', 'sending', 'unknown'} and not feedback_authorized(value):
        record_issue('feedback_not_authorized', path)
        return
    if value['feedback_status'] in {'sending', 'unknown'}:
        receipt_path = path.with_suffix('.feedback-attempt-' + str(value.get('attempt', 1)) + '.json')
        if not receipt_path.exists() and value.get('attempt', 1) == 1:
            receipt_path = path.with_suffix('.feedback.json')
        if receipt_path.exists():
            response = json.loads(receipt_path.read_text())
            message_id = response.get('data', {}).get('message_id') or (value.get('feedback_message_id') if value.get('feedback_operation') == 'edit' else None)
            if response.get('code') == 0 and message_id:
                value.update(feedback_message_id=message_id, feedback_status='success');finalize_result(value);save(path, value)
    if value['status'] == 'running':
        recover_interrupted_execution(path, value)
        return
    if value['feedback_status'] == 'pending':
        try:
            feedback(path, value)
        except Exception as error:
            if value['feedback_status'] == 'sending':
                value['feedback_status'] = 'unknown'
            elif value['feedback_status'] not in {'success', 'unknown'}:
                value['feedback_status'] = 'failed'
            value['feedback_error'] = type(error).__name__
            save(path, value)
    elif value['feedback_status'] in {'unknown', 'sending'} and value.get('feedback_operation') == 'edit':
        try:
            reconcile_feedback(path, value)
        except Exception as error:
            value['feedback_error'] = type(error).__name__;save(path, value)


def execution_allowed(value, resume=False):
    if not approval_granted(value) or value.get('cancel_requested'):
        return False
    if not resume:
        return value['status'] == 'approved'
    path = batch_path(value['plan']['id']).with_suffix('.steps.json')
    if not path.exists():
        return False
    journal = json.loads(path.read_text())
    if journal.get('batch_digest') != value['digest'] or not journal.get('steps'):
        return False
    return (value['plan'].get('checkpointed') is True and
            value['status'] in {'partial', 'failed', 'business_done', 'business_unknown'} and
            value['feedback_status'] not in {'unknown', 'sending'} and
            value['status'] != 'business_unknown' and
            (value['feedback_status'] != 'success' or bool(value.get('feedback_message_id'))))


def feedback_retry_allowed(value):
    if not feedback_authorized(value) or value['status'] in {'cancelled', 'expired', 'running', RECOVERY}:
        return False
    if value['feedback_status'] == 'pending':
        return value['status'] in {'business_done', 'business_unknown'} and not value.get('feedback_message_id')
    if value['feedback_status'] == 'failed' and value.get('feedback_retry_safe') is True and not value.get('feedback_message_id'):
        # A definite API rejection or failed preflight created no message.
        # Transport ambiguity is recorded as unknown and cannot use this path.
        return True
    return (value['plan'].get('checkpointed') is True and
            value.get('feedback_operation') == 'edit' and value.get('feedback_message_id') and
            value['feedback_status'] in {'failed', 'unknown', 'sending'})


def retry_feedback(batch_id):
    path = batch_path(batch_id);value = json.loads(path.read_text())
    if not feedback_retry_allowed(value):
        raise ValueError('Only a definite failed send or approved original-message edit can be retried')
    local_credentials(value['plan'])
    reconcile_feedback(path, value)
    if value['feedback_status'] != 'success':
        # PUT repeats the same approved text on the same message; it cannot
        # create another feedback message or change the recipient.
        value['feedback_status'] = 'pending';save(path, value);feedback(path, value)
    return summary(value)


def resolve_recovery(batch_id, result_file):
    """Finalize a script failure after AI independently verifies the effect."""
    report = json.loads(pathlib.Path(result_file).read_text())
    if not isinstance(report, dict) or set(report) != {'result', 'evidence'}:
        raise ValueError('Recovery requires result and readback evidence')
    result = validate_result(report['result'])
    evidence = report['evidence']
    if not isinstance(evidence, list) or not evidence:
        raise ValueError('Recovery requires readback evidence')
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {'target', 'observation', 'source', 'sha256'} or not all(isinstance(x, str) and x.strip() for x in item.values()):
            raise ValueError('Recovery evidence is invalid')
        source = pathlib.Path(item['source'])
        if not source.is_absolute() or hashlib.sha256(source.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Recovery evidence checksum mismatch')
    path = batch_path(batch_id)
    with locked():
        value = json.loads(path.read_text())
        # Reporting an already executed operation remains authorized after its
        # write approval expires. This entry cannot execute the old writer.
        if value['status'] != RECOVERY or not feedback_authorized(value):
            raise ValueError('Batch is not authorized for AI recovery')
        local_credentials(value['plan'])
        if value.get('feedback_message_id') and not value['plan'].get('checkpointed'):
            raise ValueError('Editing an existing feedback was not approved')
        value['result'] = result
        value['status'] = 'business_unknown' if result['result_status'] == '结果未知' else 'business_done'
        value['feedback_status'] = 'pending'
        value.setdefault('recovery', {}).update(resolved_by='ai', report=report, resolved_at=time.time())
        save(path, value)
        settle(path, value)
        return summary(value)


def run(batch_id, resume=False, *, form_approval=None):
    path = batch_path(batch_id)
    initial = json.loads(path.read_text())
    with locked():
        value = json.loads(path.read_text())
        intact(value)
        if value.get('attempt', 0) != initial.get('attempt', 0):
            raise ValueError('Batch was already consumed or revoked')
        approval_mode = value['plan'].get('approval')
        if approval_mode == 'mcp' and not resume:
            if (form_approval != value['digest'] or value['status'] != 'awaiting_confirmation'
                    or value.get('cancel_requested')):
                raise ValueError('This batch requires a current MCP form approval')
            value['approval'] = {'source': 'mcp_form', 'digest': value['digest'], 'at': time.time()}
            value['status'] = 'approved'
        if not execution_allowed(value, resume):
            raise ValueError('Batch is not approved for this execution or safe checkpoint resume')
        result_path = pathlib.Path(value['plan']['result_path'])
        if result_path.exists() and not resume:
            raise ValueError('Result file already exists; audit before executing')
        verified_batch_credentials(value['plan'])
        if resume:
            save(path.with_suffix('.attempt-' + str(value.get('attempt', 1)) + '.json'), value)
            if result_path.exists():
                save(path.with_suffix('.result-attempt-' + str(value.get('attempt', 1)) + '.json'), json.loads(result_path.read_text()))
                result_path.unlink()
        value['attempt'] = value.get('attempt', 0) + 1
        value['status'] = 'running'
        value['execution_pid'] = os.getpid()
        value['feedback_status'] = 'not_due'
        save(path, value)
    try:
        plan = value['plan']
        binding = {'app_id': plan['app_id'], 'identity': plan['identity']}
        completed = subprocess.run(value['plan']['argv'], shell=False, capture_output=True, timeout=300,
                                   env={**os.environ, 'FEISHU_APPROVED_BATCH': batch_id,
                                        'FEISHU_ASSISTANT_APPROVED_IDENTITY': canonical(binding),
                                        'FEISHU_RESULT_PATH': str(result_path)})
        output = {'returncode': completed.returncode, 'stdout': completed.stdout.decode(errors='replace'), 'stderr': completed.stderr.decode(errors='replace')}
        save(path.with_suffix('.execution-attempt-' + str(value['attempt']) + '.json'), output)
        result = validate_result(json.loads(result_path.read_text()))
        if completed.returncode != 0:
            raise ValueError('Failed process requires AI readback')
        value['result'] = result
        if result['result_status'] == '结果未知':
            value['status'] = RECOVERY
            value['feedback_status'] = 'not_due'
            value['recovery'] = {'reason': 'script_reported_unknown', 'result_path': str(result_path), 'attempt': value.get('attempt', 1)}
        else:
            value['status'] = 'business_done'
            value['feedback_status'] = 'pending'
    except Exception as error:
        if isinstance(error, subprocess.TimeoutExpired):
            def captured(data):
                return data.decode(errors='replace') if isinstance(data, bytes) else (data or '')
            save(path.with_suffix('.execution-attempt-' + str(value['attempt']) + '.json'),
                 {'returncode': None, 'error_type': 'TimeoutExpired',
                  'stdout': captured(error.stdout), 'stderr': captured(error.stderr)})
        value['status'] = RECOVERY
        value['feedback_status'] = 'not_due'
        value['result'] = {'result_status': '结果未知', 'item_results': '业务脚本未能提供可核验结果，已交由 AI 回查。', 'actual_links': '', 'failure_reason': type(error).__name__}
        value['recovery'] = {'reason': 'script_result_unavailable', 'error_type': type(error).__name__, 'result_path': str(result_path), 'attempt': value.get('attempt', 1)}
    with locked():
        current = json.loads(path.read_text())
        if current.get('cancel_requested'):
            value.update(cancel_requested=True, status='cancelled', feedback_status='cancelled')
        save(path, value)
        settle(path, value)
    return summary(value)


def decision(event, reason):
    return {'decision': 'deny', 'reason': HOOK_ID + ': ' + reason}


def hook(event):
    name = event['event']
    sid = event['session_id']
    if name == 'user_message':
        prompt = event.get('prompt', '').strip()
        match = confirmation_from_prompt(prompt)
        if match:
            path = batch_path(match[1]); value = json.loads(path.read_text()); intact(value)
            if value['plan'].get('approval', 'session') != 'session':
                return decision(name, '请通过当前会话的 MCP 表单审核本批飞书操作。')
            if value['plan']['session_id'] != sid or value['digest'][:12] != match[2] or value['status'] not in {'awaiting_confirmation', 'approved'}:
                raise ValueError('Wrong session, batch, digest or state')
            local_credentials(value['plan'])
            if not event.get('turn_id'):
                raise ValueError('A real host turn id is required')
            if value['status'] == 'approved':
                return {'message': HOOK_ID + ': 已有本批次有效确认，无需重复确认。'}
            value['status'] = 'approved'
            value['approval'] = {'turn_id': event['turn_id'], 'at': time.time()}
            save(path, value)
            return {'message': HOOK_ID + ': 本批次已登记确认。'}
        if any(x.strip() in {'取消飞书', '撤销飞书确认'} for x in prompt.splitlines()):
            for path, value in batches(sid):
                if value['status'] == 'running':
                    value['cancel_requested'] = True;save(path, value)
                if value['status'] in {'approved', 'awaiting_confirmation', 'partial', 'failed', 'business_done', 'business_unknown', RECOVERY}:
                    value['status'] = 'cancelled'; save(path, value)
        return {}
    if name == 'before_tool':
        tool = event.get('tool_name', '')
        args = event.get('tool_input', {})
        workflow_tool = re.fullmatch(r'mcp__feishu[-_]assistant__([a-z_]+)', tool)
        if workflow_tool and workflow_tool[1] in {
            'binding_status', 'check_updates', 'search_documents', 'search_messages', 'get_document',
            'get_message', 'download_message_resource',
            'list_document_blocks', 'delivery_status', 'batch_status', 'prepare_delivery', 'probe_approval',
            'review_delivery', 'review_batch',
            'reconcile_delivery', 'finalize_delivery', 'retry_delivery_feedback',
        }:
            if workflow_tool[1] in {
                'prepare_delivery', 'batch_status', 'review_delivery', 'review_batch', 'reconcile_delivery',
                'finalize_delivery', 'retry_delivery_feedback',
            } and (not isinstance(args, dict) or args.get('session_id') != sid):
                return decision(name, '飞书助手只能使用当前宿主会话。')
            # The registered stdio server verifies approval before any remote mutation.
            return {}
        if tool.lower() in {'exec', 'functions.exec'}:
            try:
                calls = wrapped_tool_calls(args)
            except (ValueError, SyntaxError, TypeError, RecursionError):
                return decision(name, '无法静态核实包装调用；请使用字面量参数调用已知工具，动态调用需由宿主对内层工具独立核验。')
            for inner_tool, inner_args in calls:
                if inner_tool.lower() in {'exec', 'functions.exec'}:
                    return decision(name, '嵌套执行包装无法核实。')
                result = hook(dict(event, tool_name=inner_tool, tool_input=inner_args))
                if result.get('decision') == 'deny': return result
            return {}
        command = args.get('command', args.get('cmd', '')) if isinstance(args, dict) else ''
        try:
            words = shlex.split(command)
            simple = shlex.shlex(command, posix=True, punctuation_chars=';&|<>()')
            simple.whitespace_split = True
            simple.commenters = ''
            single_command = list(simple) == words
        except ValueError:
            words = []
            single_command = False
        # Only these exact local CLI entrypoints are exempt; no shell separators or arbitrary extra arguments.
        interpreter = shutil.which(words[0]) if words else None
        if single_command and shell_substitutions(command) == [] and len(words) in {3, 4, 5} and interpreter and pathlib.Path(interpreter).resolve() == pathlib.Path(sys.executable).resolve() and words[1] == str(ENTRYPOINT):
            action = words[2]
            if len(words) in {3, 4} and action == 'status':
                return {}
            if len(words) == 4 and action in {'prepare', 'read'}:
                return {}
            if len(words) == 4 and action == 'probe':
                return decision(name, '无副作用拦截探针已拒绝（通用核心协议 v1）。')
            if len(words) == 4 and action in {'run', 'resume'}:
                value = json.loads(batch_path(words[3]).read_text()); intact(value)
                if ((action == 'resume' or value['plan'].get('approval', 'session') == 'session')
                        and value['plan']['session_id'] == sid
                        and execution_allowed(value, resume=action == 'resume')):
                    local_credentials(value['plan'])
                    return {}
                return decision(name, '该批次尚未获得本次会话的用户确认。')
            if len(words) == 4 and action == 'retry-feedback':
                value = json.loads(batch_path(words[3]).read_text())
                if value['plan']['session_id'] == sid and feedback_retry_allowed(value):
                    local_credentials(value['plan'])
                    return {}
                return decision(name, '仅允许发送原确认中尚未发出的回执、重试明确失败的发送，或更新同一条已批准的反馈。')
            if len(words) == 5 and action == 'resolve-recovery':
                value = json.loads(batch_path(words[3]).read_text())
                if value['plan']['session_id'] == sid and value['status'] == RECOVERY and feedback_authorized(value):
                    local_credentials(value['plan'])
                    return {}
                return decision(name, '仅允许已确认且等待 AI 回查的批次提交核验结果。')
        kind = operation_kind(tool, args)
        if kind in {'local', 'read'}:
            return {}
        if kind == 'write':
            return decision(name, '飞书上的写入和发信必须通过已确认批次的 run 入口；本地读写和飞书读取不需确认。')
        return decision(name, '无法确定此飞书调用是否只读；请明确接口和请求方法。只读调用免确认，远端写入或发信使用已确认批次。')
    if name in {'after_tool', 'session_end', 'session_start'}:
        for path, value in batches(sid):
            if value['status'] not in TERMINAL:
                try:
                    settle(path, value)
                except Exception as error:
                    record_issue('settle_failed', path, error)
        pending = [v['plan']['id'] for _, v in batches(sid) if v['status'] == RECOVERY or (v['status'] not in TERMINAL and v['feedback_status'] in {'pending', 'failed', 'unknown', 'sending'})]
        recovery = [v['plan']['id'] for _, v in batches(sid) if v['status'] == RECOVERY]
        if name == 'session_end' and pending and not event.get('stop_active'):
            return decision(name, '回馈或业务结果尚未核实：' + ', '.join(pending) + '；需由 AI 回查后才能给出反馈。')
        if recovery:
            return {'message': 'AI 接管批次：' + ', '.join(recovery) + '。读取批次和执行回执，按 references/recovery.md 独立回查，再用 resolve-recovery 提交证据和结果；禁止重跑或抢先发送反馈。'}
        if pending:
            return {'message': 'AI 核查反馈：' + ', '.join(pending) + '。分别核对业务结果和反馈消息回执，保留原 UUID、收信人及消息 ID，不重做业务操作。'}
    return {}


def process_event(event):
    if not isinstance(event, dict) or event.get('event') not in {'user_message', 'before_tool', 'after_tool', 'session_end', 'session_start'} or not isinstance(event.get('session_id'), str) or not event['session_id']:
        return decision('before_tool', '宿主事件缺少有效类型或会话身份。')
    guard = contextlib.nullcontext() if event['event'] == 'before_tool' else locked()
    try:
        with guard:
            return hook(event)
    except Exception as error:
        record_issue('hook_failed', error=error)
        return decision(event['event'], '校验失败，拒绝该操作：' + type(error).__name__ + '；请检查本机 state/diagnostic-hook.json。')


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'hook'
    if action in {'run', 'resume'}:
        print(json.dumps(run(sys.argv[2], resume=action == 'resume'), ensure_ascii=False))
        return
    if action == 'resolve-recovery':
        print(json.dumps(resolve_recovery(sys.argv[2], sys.argv[3]), ensure_ascii=False))
        return
    if action == 'hook':
        print(json.dumps(process_event(json.load(sys.stdin)), ensure_ascii=False))
        return
    with locked():
        if action == 'prepare':
            print(json.dumps(prepare(sys.argv[2]), ensure_ascii=False))
        elif action == 'read':
            print(json.dumps(read(sys.argv[2]), ensure_ascii=False))
        elif action == 'retry-feedback':
            print(json.dumps(retry_feedback(sys.argv[2]), ensure_ascii=False))
        elif action == 'probe':
            print('PROBE_RAN_WITHOUT_HOST_INTERCEPTION')
        elif action == 'status':
            if len(sys.argv) == 3:
                path = batch_path(sys.argv[2])
                value = json.loads(path.read_text())
                if value['status'] == 'running':
                    settle(path, value)
                print(json.dumps(summary(value), ensure_ascii=False))
                return
            print(json.dumps({'hook_id': HOOK_ID, 'policy_version': VERSION,
                              'batches': [summary(v) for _, v in batches()]}, ensure_ascii=False))
        else:
            raise ValueError('Unknown action')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(HOOK_ID + ': ' + type(error).__name__, file=sys.stderr)
        sys.exit(2)
