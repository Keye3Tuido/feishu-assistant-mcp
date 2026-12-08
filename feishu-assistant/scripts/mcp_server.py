"""Feishu Assistant MCP server for local stdio clients."""
from contextlib import contextmanager
import json
from pathlib import Path
from urllib.parse import urlencode

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

import delivery
import gate_core as gate
import skill_update

VERSION = (Path(__file__).resolve().parents[1] / 'VERSION').read_text().strip()
mcp = MCPServer(name='feishu-assistant', version=VERSION)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
PREPARE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, open_world_hint=True)


@contextmanager
def report_error():
    try:
        yield
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ToolError('Feishu data or local binding is unavailable. Check the binding guide and connection.') from error
    except ValueError as error:
        raise ToolError(str(error)) from error


def batch_already_handled(value):
    return value['status'] in {'running', 'business_done', 'business_unknown', gate.RECOVERY} | gate.TERMINAL


@mcp.tool(annotations=READ)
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


@mcp.tool(annotations=PREPARE)
def check_updates() -> dict:
    """Check the current GitHub release and download a verified newer package to the local cache."""
    return skill_update.check_public()


@mcp.tool(annotations=READ)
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


@mcp.tool(annotations=READ)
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


@mcp.tool(annotations=READ)
def get_document(document_id: str) -> dict:
    """Read the plain text of a Feishu Docx document by its ID."""
    with report_error():
        path = delivery.document_path(document_id)
        _, session = delivery.user_session()
        token = session['tokens']['access_token']
        raw = delivery.api('GET', path + '/raw_content', token)
        return {'document_id': document_id, 'content': raw['content']}


@mcp.tool(annotations=READ)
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


@mcp.tool(annotations=READ)
def delivery_status(project: str) -> dict:
    """Read the project-bound Feishu delivery paragraph by absolute project folder."""
    with report_error():
        return delivery.status(project)


@mcp.tool(annotations=PREPARE)
def prepare_delivery(project: str, session_id: str, content: str, evidence: list[str]) -> dict:
    """Prepare a preview for the current host session. Present it and its confirmation verbatim to the user."""
    with report_error():
        return delivery.prepare(project, session_id, content, evidence)


@mcp.tool(annotations=WRITE)
def apply_delivery(session_id: str, batch_id: str) -> dict:
    """Apply a delivery only after the user's real host turn confirmed the preview."""
    with report_error():
        value, _ = delivery.load_batch(session_id, batch_id)
        if batch_already_handled(value):
            return gate.summary(value)
        if value['status'] != 'approved':
            raise ValueError('Batch is not approved. Copy the current preview confirmation into this host session.')
        try:
            return gate.run(batch_id)
        except ValueError:
            current, _ = delivery.load_batch(session_id, batch_id)
            if batch_already_handled(current):
                return gate.summary(current)
            raise


@mcp.tool(annotations=READ)
def reconcile_delivery(session_id: str, batch_id: str) -> dict:
    """Read back a delivery paragraph after an uncertain outcome without repeating the write."""
    with report_error():
        return delivery.reconcile(session_id, batch_id)


@mcp.tool(annotations=WRITE)
def finalize_delivery(session_id: str, batch_id: str) -> dict:
    """If independent readback matches a confirmed delivery awaiting recovery, issue its approved receipt."""
    with report_error():
        return delivery.reconcile(session_id, batch_id, finalize=True)


@mcp.tool(annotations=WRITE)
def retry_delivery_feedback(session_id: str, batch_id: str) -> dict:
    """Send a pending receipt or retry a definitively rejected send under the original approval."""
    with report_error():
        with gate.locked():
            delivery.load_batch(session_id, batch_id)
            return gate.retry_feedback(batch_id)


if __name__ == '__main__':
    mcp.run('stdio')
