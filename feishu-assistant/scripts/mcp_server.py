"""Feishu Assistant MCP server for local stdio clients."""
import asyncio
from contextlib import contextmanager
import fcntl
from functools import partial, wraps
from http.client import HTTPException
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import anyio
from mcp import McpError
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

import delivery
import gate_core as gate
import skill_update

VERSION = (Path(__file__).resolve().parents[1] / 'VERSION').read_text().strip()
mcp = FastMCP('feishu-assistant', log_level='WARNING')
mcp._mcp_server.version = VERSION
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
PREPARE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, openWorldHint=True)


@contextmanager
def report_error():
    try:
        yield
    except (OSError, HTTPException, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ToolError('Feishu data or local binding is unavailable. Check the binding guide and connection.') from error
    except ValueError as error:
        raise ToolError(str(error)) from error


def batch_already_handled(value):
    return value['status'] in {'running', 'business_done', 'business_unknown', gate.RECOVERY} | gate.TERMINAL


def blocking_tool(annotations):
    def register(function):
        @wraps(function)
        async def run(**kwargs):
            return await anyio.to_thread.run_sync(partial(function, **kwargs))
        mcp.tool(annotations=annotations)(run)
        return function
    return register


@blocking_tool(READ)
def binding_status(verify: bool = False) -> dict:
    """Check local binding; verify also checks user identity and app token without sending a message."""
    result = {'version': VERSION, 'configured': gate.CONFIG.is_file(), 'authorized': gate.SESSION.is_file()}
    if not (result['configured'] and result['authorized']):
        return result
    with report_error():
        config, _ = delivery.user_session() if verify else gate.local_credentials()
        result['local_binding_matches'] = True
        if verify:
            response = gate.http('POST', '/auth/v3/tenant_access_token/internal', '', {
                'app_id': config['app_id'], 'app_secret': config['app_secret'],
            })
            result.update(user_verified=True, app_token_available=bool(
                response.get('code') == 0 and response.get('tenant_access_token')
            ))
    return result


@blocking_tool(PREPARE)
def check_updates() -> dict:
    """Check the current GitHub release and download a verified newer package to the local cache."""
    return skill_update.check_public()


@blocking_tool(READ)
def search_documents(query: str, page_token: str = '', page_size: int = 10) -> dict:
    """Search documents and wiki visible to the bound user. Follow the returned page token."""
    with report_error():
        if not query.strip() or len(query) > 50 or not 1 <= page_size <= 20:
            raise ValueError('Use a query of 1 to 50 characters and a page size of 1 to 20')
        _, session = delivery.user_session()
        body = {'query': query, 'doc_filter': {'only_title': False}, 'wiki_filter': {'only_title': False}, 'page_size': page_size}
        if page_token:
            body['page_token'] = page_token
        return delivery.api('POST', '/search/v2/doc_wiki/search', session['tokens']['access_token'], body)


@blocking_tool(READ)
def search_messages(query: str, page_token: str = '', page_size: int = 30) -> dict:
    """Search visible Feishu chat messages by keyword. Follow the returned page token."""
    with report_error():
        if not query.strip() or len(query) > 200 or not 1 <= page_size <= 50:
            raise ValueError('Use a query of 1 to 200 characters and a page size of 1 to 50')
        _, session = delivery.user_session()
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        return delivery.api('POST', '/im/v1/messages/search?' + urlencode(params),
                            session['tokens']['access_token'], {'query': query})


@blocking_tool(READ)
def get_message(message_id: str) -> dict:
    """Read a visible chat message by ID. Parse items[].body.content for image_key or file_key."""
    with report_error():
        path = '/im/v1/messages/' + delivery.object_id(message_id)
        _, session = delivery.user_session()
        return delivery.api('GET', path, session['tokens']['access_token'])


def save_resource(response, resource_type):
    mime = response.headers.get('Content-Type', '').split(';')[0].strip().lower()
    length = response.headers.get('Content-Length')
    if response.status != 200 or (mime == 'application/json' and not response.headers.get('Content-Disposition')):
        raise ValueError('Expected a message image or file, but Feishu returned no attachment')
    if resource_type == 'image' and not (mime.startswith('image/') or mime == 'application/octet-stream'):
        raise ValueError('Expected an image response from Feishu')
    suffix = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/gif': '.gif'}.get(mime, '.bin')
    output = tempfile.NamedTemporaryFile(prefix='feishu-resource-', suffix=suffix, delete=False)
    try:
        with output:
            while chunk := response.read(256 * 1024):
                output.write(chunk)
            size = output.tell()
            if not size or (length is not None and size != int(length)):
                raise ValueError('Feishu resource is empty or incomplete')
        return {'path': output.name, 'size_bytes': size, 'content_type': mime}
    except BaseException:
        Path(output.name).unlink(missing_ok=True)
        raise


@blocking_tool(READ)
def download_message_resource(message_id: str, file_key: str, resource_type: str) -> dict:
    """Download to a private local temporary file. Use image + image_key or file + file_key. Remove after use."""
    with report_error():
        if resource_type not in {'image', 'file'}:
            raise ValueError('Use resource_type image or file')
        path = '/im/v1/messages/' + delivery.object_id(message_id) + '/resources/' + delivery.object_id(file_key)
        _, session = delivery.user_session()
        request = Request('https://open.feishu.cn/open-apis' + path + '?type=' + resource_type, method='GET')
        request.add_unredirected_header('Authorization', 'Bearer ' + session['tokens']['access_token'])
        try:
            with urlopen(request, timeout=30) as response:
                return save_resource(response, resource_type)
        except HTTPError as error:
            raise ValueError(f'Feishu resource unavailable (HTTP {error.code}). Check message access and key.') from error


@blocking_tool(READ)
def get_document(document_id: str) -> dict:
    """Read the plain text of a Feishu Docx document by its ID."""
    with report_error():
        path = delivery.document_path(document_id)
        _, session = delivery.user_session()
        token = session['tokens']['access_token']
        raw = delivery.api('GET', path + '/raw_content', token)
        return {'document_id': document_id, 'content': raw['content']}


@blocking_tool(READ)
def list_document_blocks(document_id: str, page_token: str = '', page_size: int = 50) -> dict:
    """List Docx blocks, including block IDs for identifying a dedicated delivery paragraph."""
    with report_error():
        path = delivery.document_path(document_id)
        if not 1 <= page_size <= 100:
            raise ValueError('Use a page size of 1 to 100')
        _, session = delivery.user_session()
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        return delivery.api('GET', path + '/blocks?' + urlencode(params), session['tokens']['access_token'])


@blocking_tool(READ)
def delivery_status(project: str) -> dict:
    """Read the project-bound Feishu delivery paragraph by absolute project folder."""
    with report_error():
        return delivery.status(project)


@blocking_tool(PREPARE)
def prepare_delivery(project: str, session_id: str, content: str, evidence: list[str]) -> dict:
    """Prepare a complete preview. Show the operation and feedback preview in chat, then call review_delivery once."""
    with report_error():
        return delivery.prepare(project, session_id, content, evidence)


@blocking_tool(READ)
def batch_status(session_id: str, batch_id: str) -> dict:
    """Read a saved batch in this session without reopening approval."""
    with report_error():
        with gate.locked():
            value = load_session_batch(session_id, batch_id)
            gate.recover_interrupted_execution(gate.batch_path(batch_id), value)
            return gate.summary(value)


def load_session_batch(session_id, batch_id):
    path = gate.batch_path(batch_id)
    value = json.loads(path.read_text()) if path.is_file() else None
    if (not value or value['plan']['id'] != batch_id or value['plan']['session_id'] != session_id
            or value['digest'] != gate.digest(value['plan'])):
        raise ValueError('No batch exists for this session')
    gate.local_credentials(value['plan'])
    return value


async def request_approval(ctx, message, timeout):
    client = ctx.session.client_params
    form = client.capabilities.elicitation if client is not None else None
    if form is None or (form.form is None and form.url is not None):
        return 'unsupported'
    try:
        response = await asyncio.wait_for(ctx.session.elicit_form(
            message, {'type': 'object', 'properties': {}}, ctx.request_id,
        ), timeout=timeout)
    except asyncio.TimeoutError:
        return 'expired'
    except McpError:
        return 'host_error'
    if response.action != 'accept':
        return response.action
    return 'accept' if response.content in (None, {}) else 'invalid_response'


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
async def probe_approval(ctx: Context) -> dict:
    """Test the no-input MCP form without accessing Feishu or approving a batch."""
    return {'approval': await request_approval(ctx, '这是飞书审批表单测试，不会读取或修改飞书。', 120)}


def load_for_review(load_batch, session_id, batch_id):
    with gate.locked():
        value = load_batch(session_id, batch_id)
        if value['plan'].get('approval') != 'mcp':
            raise ValueError('Prepare a new preview for MCP form approval.')
        gate.recover_interrupted_execution(gate.batch_path(batch_id), value)
        if batch_already_handled(value):
            return value
        if value['status'] != 'awaiting_confirmation':
            raise ValueError('The batch is no longer awaiting approval.')
        if time.time() >= value['plan']['expires_at']:
            value['status'] = 'expired'
            gate.save(gate.batch_path(batch_id), value)
        else:
            gate.intact(value)
        return value


def finish_review(load_batch, session_id, batch_id, value, decision):
    status = {'decline': 'declined', 'cancel': 'cancelled', 'expired': 'expired'}.get(decision)
    if status:
        with gate.locked():
            current = load_batch(session_id, batch_id)
            if current['digest'] == value['digest'] and current['status'] == 'awaiting_confirmation':
                current['status'] = status
                gate.save(gate.batch_path(batch_id), current)
            return gate.summary(current)
    if decision != 'accept':
        return {'batch_id': batch_id, 'approval': decision}
    try:
        return gate.run(batch_id, form_approval=value['digest'])
    except ValueError:
        current = load_for_review(load_batch, session_id, batch_id)
        if batch_already_handled(current):
            return gate.summary(current)
        raise


async def review(ctx, load_batch, session_id, batch_id):
    with report_error():
        value = await asyncio.to_thread(load_for_review, load_batch, session_id, batch_id)
        if batch_already_handled(value):
            return gate.summary(value)
        # One open form per batch across stdio processes. Closing the file releases the lock.
        with gate.batch_path(batch_id).with_suffix('.review.lock').open('a') as handle:
            os.fchmod(handle.fileno(), 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'batch_id': batch_id, 'approval': 'in_progress'}
            value = await asyncio.to_thread(load_for_review, load_batch, session_id, batch_id)
            if batch_already_handled(value):
                return gate.summary(value)
            preview = gate.preview_for(value)
            message = (f'核对并批准本批飞书操作及完成回执。\n批次号 {batch_id}\n\n'
                       + '\n\n'.join(preview[key] for key in ('preview', 'feedback_preview')))
            try:
                decision = await request_approval(ctx, message, max(0, value['plan']['expires_at'] - time.time()))
            except asyncio.CancelledError:
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(finish_review, load_batch, session_id, batch_id, value, 'cancel')
                raise
            # Keep the form lock until the decision is saved, even if the caller stops waiting.
            return await anyio.to_thread.run_sync(finish_review, load_batch, session_id, batch_id, value, decision)


def load_delivery_for_review(session_id, batch_id):
    value, _ = delivery.load_batch(session_id, batch_id)
    gate.local_credentials(value['plan'])
    return value


@mcp.tool(annotations=WRITE)
async def review_delivery(ctx: Context, session_id: str, batch_id: str) -> dict:
    """After showing the project delivery preview in chat, present one no-input approval form."""
    return await review(ctx, load_delivery_for_review, session_id, batch_id)


@mcp.tool(annotations=WRITE)
async def review_batch(ctx: Context, session_id: str, batch_id: str) -> dict:
    """After showing the local batch preview in chat, approve and execute it with one no-input MCP form."""
    return await review(ctx, load_session_batch, session_id, batch_id)


@blocking_tool(READ)
def reconcile_delivery(session_id: str, batch_id: str) -> dict:
    """Read back a delivery paragraph after an uncertain outcome without repeating the write."""
    with report_error():
        return delivery.reconcile(session_id, batch_id)


@blocking_tool(WRITE)
def finalize_delivery(session_id: str, batch_id: str) -> dict:
    """If independent readback matches a confirmed delivery awaiting recovery, issue its approved receipt."""
    with report_error():
        return delivery.reconcile(session_id, batch_id, finalize=True)


@blocking_tool(WRITE)
def retry_delivery_feedback(session_id: str, batch_id: str) -> dict:
    """Send a pending receipt or retry a definitively rejected send under the original approval."""
    with report_error():
        with gate.locked():
            delivery.load_batch(session_id, batch_id)
            return gate.retry_feedback(batch_id)


if __name__ == '__main__':
    mcp.run('stdio')
