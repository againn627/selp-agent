"""On-demand, read-only access to desktop files for authenticated remote clients.

Uses the same filesystem permissions as /api/fs/list. Native media elements cannot
send Bearer headers, so a short-lived capability grants access to one exact file.
HTML previews can load relative resources inside the HTML file's own directory.
No file copies or persistent registration records are made.
"""
from __future__ import annotations

import hmac
import hashlib
import mimetypes
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

router = APIRouter()
_tickets: dict[str, tuple[Path, float, str]] = {}
_lock = threading.Lock()
_TTL = 30 * 60
_MAX_TICKETS = 512
_TEXT = {'.txt', '.md', '.json', '.jsonl', '.csv', '.tsv', '.log', '.py', '.js', '.jsx',
         '.ts', '.tsx', '.css', '.svg', '.xml', '.yml', '.yaml', '.toml', '.sh',
         '.ps1', '.java', '.go', '.rs', '.c', '.cpp', '.h', '.sql'}


class FileRequest(BaseModel):
    path: str


def _resolve(raw: str) -> Path:
    try:
        target = Path(raw).expanduser()
        if not target.is_absolute() or '\0' in raw:
            raise HTTPException(400, '请提供电脑上的绝对路径')
        target = target.resolve(strict=True)
        if not target.is_dir() and not target.is_file():
            raise HTTPException(400, '不支持此类文件')
        return target
    except (FileNotFoundError, NotADirectoryError):
        raise HTTPException(404, '文件不存在，可能已被移动或清理') from None
    except PermissionError:
        raise HTTPException(403, '没有权限读取此文件') from None
    except (OSError, ValueError, RuntimeError):
        raise HTTPException(400, '无效的文件路径') from None


def _kind(target: Path) -> tuple[str, str]:
    suffix = target.suffix.lower()
    if suffix in {'.html', '.htm'}:
        return 'html', 'text/html'
    if suffix in _TEXT:
        return 'text', 'text/plain'
    mime = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
    if suffix in {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.avif'}:
        return 'image', mime
    if mime.startswith('video/'):
        return 'video', mime
    if mime.startswith('audio/'):
        return 'audio', mime
    if suffix == '.pdf':
        return 'pdf', 'application/pdf'
    return 'unsupported', 'application/octet-stream'


def _authorized(authorization: str) -> bool:
    local = os.environ.get('SELPA_BROWSER_TOKEN', '')
    if local and hmac.compare_digest(authorization, f'Bearer {local}'):
        return True
    if authorization.startswith('Bearer '):
        from ..remote.auth import verify_token
        try:
            return verify_token(authorization[7:].strip())
        except Exception:
            return False
    return not local and not authorization  # existing local development mode


@router.post('/api/fs/open')
def open_file(body: FileRequest, request: Request) -> dict:
    target = _resolve(body.path)
    try:
        info = target.stat()
        if target.is_dir():
            return {'kind': 'directory', 'path': str(target), 'name': target.name or str(target)}
        with target.open('rb'):
            pass  # report access failures before showing a preview
        kind, _ = _kind(target)
        ticket = secrets.token_urlsafe(32)
        now = time.time()
        with _lock:
            for old in list(_tickets):
                if _tickets[old][1] <= now:
                    del _tickets[old]
            while len(_tickets) >= _MAX_TICKETS:
                del _tickets[next(iter(_tickets))]
            _tickets[ticket] = (target, now + _TTL, request.headers.get('authorization', ''))
        url = f'/api/fs/content/{ticket}'
        if kind == 'html':
            url += '/' + quote(target.name, safe='')
        return {'kind': kind, 'path': str(target), 'name': target.name, 'size': info.st_size,
                'cache_key': hashlib.sha256(os.path.normcase(str(target)).encode('utf-8')).hexdigest(),
                'version': f'{info.st_mtime_ns}:{info.st_size}',
                'url': url}
    except PermissionError:
        raise HTTPException(403, '没有权限读取此文件') from None
    except OSError:
        raise HTTPException(404, '文件不存在，可能已被移动或清理') from None


@router.api_route('/api/fs/content/{ticket}', methods=['GET', 'HEAD'])
@router.api_route('/api/fs/content/{ticket}/{asset_path:path}', methods=['GET', 'HEAD'])
def file_content(ticket: str, download: bool = False, asset_path: str = '') -> FileResponse:
    # This one route authenticates by capability; the main middleware bypasses
    # Bearer auth only here. Never accept a path supplied alongside a ticket.
    with _lock:
        entry = _tickets.get(ticket)
    if not entry or entry[1] <= time.time() or not _authorized(entry[2]):
        raise HTTPException(401, '文件访问已失效，请关闭后重新打开')
    original = entry[0]
    current = _resolve(str(original))
    if current != original or not current.is_file():
        raise HTTPException(404, '文件已移动或变为目录，请重新打开')
    target = current
    is_html_preview = _kind(original)[0] == 'html'
    if asset_path:
        if not is_html_preview:
            raise HTTPException(403, '此文件链接不允许访问其他文件')
        # Relative CSS/images/scripts may be served, but never a parent directory
        # or a symlink/junction pointing outside the HTML preview's folder.
        candidate = original.parent / asset_path.replace('\\', '/')
        try:
            candidate = candidate.resolve()
        except (OSError, ValueError, RuntimeError):
            raise HTTPException(400, '无效的资源路径') from None
        if not candidate.is_relative_to(original.parent):
            raise HTTPException(403, '资源超出了 HTML 所在目录')
        target = _resolve(str(candidate))
        if not target.is_file():
            raise HTTPException(404, '资源文件不存在')
    kind, mime = _kind(target)
    if kind == 'text' and not download and target.stat().st_size > 2 * 1024 * 1024:
        raise HTTPException(413, '文本超过 2 MB，请下载查看')
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
               'Referrer-Policy': 'no-referrer'}
    if is_html_preview and not download:
        # Both HTTP headers and the iframe enforce opaque-origin isolation.
        # No allow-same-origin: scripts cannot read the app's token/storage/DOM.
        headers['Content-Security-Policy'] = 'sandbox allow-scripts'
        headers['Access-Control-Allow-Origin'] = '*'
        if target != original:
            mime = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
            if target.suffix.lower() in {'.js', '.mjs'}:
                mime = 'text/javascript'
            if target.suffix.lower() == '.css':
                mime = 'text/css'
    return FileResponse(target, media_type=mime, filename=target.name,
                        content_disposition_type='attachment' if download or (kind == 'unsupported' and not is_html_preview) else 'inline',
                        headers=headers)
