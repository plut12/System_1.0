"""本机工作台的目录绑定。根目录只在登录 Windows 的电脑上登记和打开。"""
from contextlib import ExitStack, closing, contextmanager
import ctypes
from functools import lru_cache
import hashlib
import importlib.util
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from app.api.deps import require
from app.core.config import ROOT, get_settings
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.models.connectors import ConnectorBinding
from app.models.workspaces import ProjectWorkspace
from app.services import workspace_connectors
from app.services.authorization import fresh_actor
from app.services.project_workspaces import create_space, key, lock_space, scoped


@lru_cache(maxsize=1)
def directory_files():
    # The API and the independently distributed connector use the same directory checks.
    spec = importlib.util.spec_from_file_location('haigong_directory_files', ROOT / 'desktop' / 'directory_files.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def interactive_desktop():
    if sys.platform != 'win32':
        return False
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetProcessWindowStation.restype = wintypes.HANDLE
    flags = (wintypes.DWORD * 3)()
    length = wintypes.DWORD()
    ok = user.GetUserObjectInformationW(wintypes.HANDLE(user.GetProcessWindowStation()), 1,
                                        ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(length))
    return bool(ok and flags[2] & 1)


def _local_host(host):
    if host == 'localhost':
        return True
    try:
        return ip_address(host or '').is_loopback
    except ValueError:
        return False


def available(request):
    settings = get_settings()
    if not settings.local_desktop_enabled or settings.environment == 'production' or not interactive_desktop():
        return False
    # A reverse proxy cannot delegate a remote user's desktop to this host.
    if any(name == 'forwarded' or name.startswith('x-forwarded-') or name == 'x-real-ip' for name in request.headers):
        return False
    if not request.headers.get('host') or '@' in request.headers['host']:
        return False
    if not request.client or not _local_host(request.client.host) or not _local_host(request.url.hostname):
        return False
    listener = request.scope.get('server')
    if not listener or not _local_host(listener[0]):
        return False
    if request.headers.get('sec-fetch-site') == 'cross-site':
        return False
    origin = request.headers.get('origin')
    if origin is None:
        # Same-origin browser GETs omit Origin. Local authenticated API clients
        # without browser headers remain subject to peer, Host and normal auth.
        return True
    allowed = {*settings.allowed_origins, str(request.base_url).rstrip('/')}
    return origin in allowed and _local_host(urlsplit(origin).hostname)


def managed_base():
    return ROOT / 'workspace-assets'


def registry_path():
    return Path(os.environ['LOCALAPPDATA']) / 'Haigong' / 'workspace-folders.sqlite3'


def connector_state_path():
    return Path(os.environ['LOCALAPPDATA']) / 'Haigong' / 'workspace-connector' / 'connector.sqlite3'


@contextmanager
def pinned_directory(path, *, create=False):
    """Pin each existing ancestor before using or creating its child on Windows."""
    path = Path(path)
    disk = directory_files()
    if not path.is_absolute() or '..' in path.parts or path.anchor.startswith('\\\\'):
        fail(409, 'LOCAL_FOLDER_CHANGED', '本机目录位置无效，请检查原目录')
    try:
        with ExitStack() as stack:
            for part in [*reversed(path.parents), path]:
                if create and part.parent != part:
                    part.mkdir(exist_ok=True)
                info = disk._pin_directory(stack, part)
            yield info
    except (OSError, disk.UnsafePath):
        fail(409, 'LOCAL_FOLDER_CHANGED', '本机目录不可访问、已移动或发生重定向，请检查原目录')


def _identity(info):
    if not info.st_ino:
        fail(409, 'LOCAL_FOLDER_CHANGED', '此文件系统无法核对目录身份，请选择本机目录')
    return json.dumps([info.st_dev, info.st_ino])


def choose_directory(name):
    # Tk's native dialog and event loop belong to the same isolated UI thread.
    script = (
        'import sys, tkinter as tk\nfrom tkinter import filedialog\n'
        'root=tk.Tk(); root.withdraw(); root.attributes("-topmost",True)\n'
        'title="关联项目原目录 · "+sys.argv[1] if sys.argv[1] else "选择工作空间文件夹"\n'
        'path=filedialog.askdirectory(parent=root, mustexist=True, title=title)\n'
        'root.destroy(); print(path)'
    )
    try:
        result = subprocess.run([sys.executable, '-I', '-X', 'utf8', '-c', script, name], capture_output=True,
                                encoding='utf-8', check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        fail(409, 'LOCAL_DIALOG_UNAVAILABLE', '当前桌面无法显示目录选择器')
    selected = result.stdout.rstrip('\r\n')
    return Path(selected) if selected else None


def reveal_directory(path):
    try:
        os.startfile(str(path), 'open')
    except OSError:
        fail(409, 'LOCAL_OPEN_FAILED', '资源管理器未能打开该目录')


@contextmanager
def _registry(*, write=False):
    path = registry_path()
    if not write and not path.exists():
        yield None
        return
    with pinned_directory(path.parent, create=write):
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            fail(409, 'LOCAL_REGISTRY_INVALID', '本机目录登记文件无效')
        uri = path.as_uri() + ('?mode=rwc' if write else '?mode=ro')
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn, conn:
                conn.row_factory = sqlite3.Row
                if write:
                    conn.execute('BEGIN IMMEDIATE')
                    conn.execute('''CREATE TABLE IF NOT EXISTS folders (
                        org TEXT NOT NULL, owner TEXT NOT NULL, workspace TEXT NOT NULL, request_id TEXT NOT NULL,
                        source TEXT NOT NULL, path TEXT, identity TEXT, PRIMARY KEY(org,owner,workspace),
                        UNIQUE(org,owner,request_id))''')
                    conn.execute('''CREATE TABLE IF NOT EXISTS folder_picks (
                        org TEXT NOT NULL, owner TEXT NOT NULL, request_id TEXT NOT NULL, workspace TEXT NOT NULL,
                        PRIMARY KEY(org,owner,request_id))''')
                yield conn
        except sqlite3.Error:
            fail(503, 'LOCAL_REGISTRY_UNAVAILABLE', '本机目录登记暂不可用，请重试')


def _scope(space):
    return str(space.org_id), str(space.owner_id), str(space.id)


def _binding(conn, space):
    if conn is None:
        return None
    return conn.execute('SELECT * FROM folders WHERE org=? AND owner=? AND workspace=?', _scope(space)).fetchone()


def _checked_root(row):
    if not row or not row['path']:
        return None
    path = Path(row['path'])
    with pinned_directory(path) as info:
        if _identity(info) != row['identity']:
            fail(409, 'LOCAL_FOLDER_CHANGED', '本机目录已被替换，请检查原目录')
    return path


def registered_root(space):
    with _registry() as conn:
        return _checked_root(_binding(conn, space))


def _new_managed_directory(space, conn):
    owner = hashlib.sha256(f'{space.org_id}/{space.owner_id}'.encode()).hexdigest()[:16]
    parent = managed_base() / ('成员-' + owner)
    name = space.creation_name
    # Keep display names with reserved Windows device stems usable on disk.
    if re.match(r'^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)', name, re.I):
        name = '空间-' + name
    name = name.encode('utf-16-le')[:440].decode('utf-16-le', errors='ignore').rstrip('. ')
    with pinned_directory(parent, create=True):
        number = 0
        while True:
            suffix = '' if number == 0 else ' · ' + str(space.client_request_id)[:8] + (f'-{number}' if number > 1 else '')
            path = parent / (name + suffix)
            try:
                path.mkdir()
                break
            except FileExistsError:
                number += 1
        with pinned_directory(path) as info:
            conn.execute('UPDATE folders SET path=?,identity=? WHERE org=? AND owner=? AND workspace=?',
                         (str(path), _identity(info), *_scope(space)))
    return path


def _record(conn, space, source):
    conn.execute('INSERT INTO folders(org,owner,workspace,request_id,source) VALUES(?,?,?,?,?)',
                 (*_scope(space), str(space.client_request_id), source))


def register_created(space, source):
    with _registry(write=True) as conn:
        # A DB commit may have been interrupted after the local transaction.
        # Its creation request identifies the same folder on the next attempt.
        conn.execute('UPDATE folders SET workspace=? WHERE org=? AND owner=? AND request_id=?',
                     (str(space.id), str(space.org_id), str(space.owner_id), str(space.client_request_id)))
        row = _binding(conn, space)
        if row and row['source'] != source:
            fail(409, 'REQUEST_CHANGED', '创建请求已用于另一种目录来源')
        if not row:
            _record(conn, space, source)
            if source == 'managed':
                _new_managed_directory(space, conn)
        elif row['path']:
            _checked_root(row)


def _open_checked(row):
    if not row or not row['path']:
        return False
    path = Path(row['path'])
    try:
        with pinned_directory(path) as info:
            if _identity(info) != row['identity']:
                return False
            reveal_directory(path)
            return True
    except HTTPException as exc:
        if exc.detail['code'] != 'LOCAL_FOLDER_CHANGED':
            raise
        return False


def _connector_path(binding, request, *, reveal=False):
    path = connector_state_path()
    if path.is_file():
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute('SELECT server,root_path,root_identity FROM bindings WHERE id=? AND revoked=0',
                                 (str(binding.id),)).fetchone()
                device = db.execute("SELECT value FROM settings WHERE key='device_id'").fetchone()
                root = db.execute('SELECT identity FROM local_roots WHERE root_id=?', (str(binding.root_id),)).fetchone()
            # Vite preserves the page's Host while its upstream socket ends at
            # the API's own port; the connector can have paired through either.
            endpoints = {request.url.port or (443 if request.url.scheme == 'https' else 80)}
            listener = request.scope.get('server')
            if listener and _local_host(listener[0]):
                endpoints.add(listener[1])
            for origin in get_settings().allowed_origins:
                url = urlsplit(origin)
                if _local_host(url.hostname) and url.scheme == request.url.scheme:
                    endpoints.add(url.port or (443 if url.scheme == 'https' else 80))
            server = urlsplit(row[0]) if row else None
            same_server = (server and _local_host(server.hostname) and server.scheme == request.url.scheme
                           and (server.port or (443 if server.scheme == 'https' else 80)) in endpoints
                           and not (server.username or server.password or server.path.strip('/') or server.query or server.fragment))
            if same_server and device == (str(binding.device_id),) and root:
                folder = Path(row[1])
                with pinned_directory(folder) as info:
                    identity = [info.st_dev, info.st_ino]
                    if info.st_ino and json.loads(row[2]) == json.loads(root[0]) == identity:
                        if reveal:
                            reveal_directory(folder)
                        return folder
        except (ValueError, sqlite3.Error):
            pass
    fail(409, 'LOCAL_CONNECTOR_UNAVAILABLE', '此空间已配对设备，请在原设备上打开已授权的目录')


def folder_status(db, space, request):
    binding = workspace_connectors.binding_for(db, space)
    if binding and binding.status == 'connected':
        try:
            path = _connector_path(binding, request)
        except HTTPException:
            return {'status': 'unavailable', 'source': 'connector'}
        return {'status': 'bound', 'source': 'connector', 'path': str(path)}
    with _registry() as conn:
        row = _binding(conn, space)
    if not row or not row['path']:
        return {'status': 'unbound', 'source': row['source'] if row else 'unknown'}
    try:
        path = _checked_root(row)
    except HTTPException as exc:
        if exc.detail['code'] != 'LOCAL_FOLDER_CHANGED':
            raise
        return {'status': 'missing', 'source': row['source']}
    return {'status': 'bound', 'source': row['source'], 'path': str(path)}


def _choose(db, ctx, name, *, creating=False):
    # The picker can stay open indefinitely. Release the transaction and any
    # row locks, then recheck the login and current permissions after selection.
    db.commit()
    selected = choose_directory(name)
    if selected is None:
        return None
    set_memory_scope(db, ctx.org_id, ctx.member.id)
    actor = fresh_actor(db, ctx, 'chat:use', shared=True)
    require(actor, 'files:read')
    if creating:
        require(actor, 'files:write')
    if not selected.name:
        fail(422, 'LOCAL_FOLDER_INVALID', '请选择项目文件夹')
    return selected


def _matching_folder(conn, ctx, identity):
    if conn is None:
        return None
    rows = conn.execute('SELECT * FROM folders WHERE org=? AND owner=? AND identity=?',
                        (str(ctx.org_id), str(ctx.member.id), identity)).fetchmany(2)
    if len(rows) > 1:
        fail(409, 'LOCAL_FOLDER_AMBIGUOUS', '此目录曾关联多个空间，请从对应空间打开')
    return rows[0] if rows else None


def _picked_before(db, ctx, request_id):
    # The same directory can be selected multiple times, including after a
    # rename. Each completed picker request must also replay without a dialog.
    with _registry() as conn:
        if conn is None or not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='folder_picks'").fetchone():
            return None
        previous = conn.execute('SELECT workspace FROM folder_picks WHERE org=? AND owner=? AND request_id=?',
                                (str(ctx.org_id), str(ctx.member.id), str(request_id))).fetchone()
    if previous:
        return db.scalar(scoped(ctx.org_id, ctx.member.id).where(ProjectWorkspace.id == UUID(previous['workspace'])))
    return None


def _existing_connector_space(db, ctx, request, path):
    bindings = db.scalars(select(ConnectorBinding).where(
        ConnectorBinding.org_id == ctx.org_id, ConnectorBinding.owner_id == ctx.member.id,
        ConnectorBinding.status == 'connected'))
    for binding in bindings:
        try:
            if _connector_path(binding, request) == path:
                return lock_space(db, ctx.org_id, ctx.member.id, binding.project_workspace_id)
        except HTTPException as exc:
            if exc.detail['code'] not in {'LOCAL_CONNECTOR_UNAVAILABLE', 'LOCAL_FOLDER_CHANGED'}:
                raise
    return None


def _create_picked_space(db, ctx, path, request_id):
    if db.scalar(scoped(ctx.org_id, ctx.member.id).where(ProjectWorkspace.client_request_id == request_id)):
        fail(409, 'REQUEST_CHANGED', '创建请求已用于另一工作空间')
    try:
        return create_space(db, ctx, path.name, request_id)
    except HTTPException as exc:
        if exc.detail['code'] != 'WORKSPACE_NAME_EXISTS':
            raise
    return create_space(db, ctx, path.name[:240] + ' · ' + str(request_id)[:8], request_id)


def pick_folder(db, ctx, request, request_id):
    previous = _picked_before(db, ctx, request_id)
    if previous:
        return previous
    selected = _choose(db, ctx, '', creating=True)
    if selected is None:
        return None
    # _choose rechecks the actor with SELECT FOR UPDATE on the user. The
    # second lookup runs under that lock until PostgreSQL commits the space.
    previous = _picked_before(db, ctx, request_id)
    if previous:
        return previous
    with pinned_directory(selected) as info:
        identity = _identity(info)
        with _registry() as conn:
            match = _matching_folder(conn, ctx, identity)
        space = _existing_connector_space(db, ctx, request, selected)
        connector = space is not None
        if match and not space:
            space = db.scalar(scoped(ctx.org_id, ctx.member.id).where(
                ProjectWorkspace.id == UUID(match['workspace'])).with_for_update())
            if space:
                binding = workspace_connectors.binding_for(db, space)
                if binding and binding.status == 'connected':
                    fail(409, 'LOCAL_CONNECTOR_CHANGED', '该空间已连接到其他目录，请先检查空间的设备连接')
        if not space:
            space = _create_picked_space(db, ctx, selected, request_id)
        with _registry(write=True) as conn:
            if not connector:
                # A separate desktop process can change the local registration
                # independently of PostgreSQL. Check again under BEGIN IMMEDIATE.
                if _matching_folder(conn, ctx, identity) != match:
                    fail(409, 'LOCAL_FOLDER_CHANGED', '目录关联已改变，请重新打开工作空间')
                # Recover an interrupted PostgreSQL commit without duplicating
                # the folder registration or changing the physical directory.
                if match:
                    conn.execute('UPDATE folders SET workspace=?,request_id=?,path=? WHERE org=? AND owner=? AND identity=?',
                                 (str(space.id), str(space.client_request_id), str(selected), str(ctx.org_id),
                                  str(ctx.member.id), identity))
                else:
                    _record(conn, space, 'chosen')
                    conn.execute('UPDATE folders SET path=?,identity=? WHERE org=? AND owner=? AND workspace=?',
                                 (str(selected), identity, *_scope(space)))
            conn.execute('INSERT OR REPLACE INTO folder_picks(org,owner,workspace,request_id) VALUES(?,?,?,?)',
                         (*_scope(space), str(request_id)))
        return space


def open_folder(db, ctx, space, request, body):
    binding = workspace_connectors.binding_for(db, space)
    if binding and binding.status == 'connected':
        _connector_path(binding, request, reveal=True)
        return {'status': 'opened'}
    with _registry() as conn:
        row = _binding(conn, space)
    if _open_checked(row):
        return {'status': 'opened'}
    source = row['source'] if row else 'unknown'
    if body.browser_folder:
        source = 'browser'
    if not body.action:
        return {'status': 'needs_binding', 'source': source, 'reason': 'missing' if row and row['path'] else 'unbound'}
    if body.action == 'create' and source in {'browser', 'chosen'}:
        fail(409, 'LOCAL_ORIGINAL_REQUIRED', '请关联此空间原来选择的目录')
    selected = None
    if body.action == 'choose':
        original = Path(row['path']).name if row and row['path'] else space.creation_name
        expected = body.browser_folder or original
        selected = _choose(db, ctx, expected)
        if selected is None:
            return {'status': 'cancelled'}
        space = lock_space(db, ctx.org_id, ctx.member.id, space.id, active=True)
        binding = workspace_connectors.binding_for(db, space)
        if binding and binding.status == 'connected':
            _connector_path(binding, request, reveal=True)
            return {'status': 'opened'}
        candidates = {expected}
        if not body.browser_folder and row and not row['path']:
            candidates.add(expected.removesuffix(' · ' + str(space.client_request_id)[:8]))
        if source in {'browser', 'chosen'} and key(selected.name) not in {key(value) for value in candidates}:
            # A registered folder may have been renamed in Explorer. Only its
            # previous disk identity can establish that a different name is valid.
            with pinned_directory(selected) as info:
                if not row or row['identity'] != _identity(info):
                    fail(409, 'LOCAL_FOLDER_NAME_MISMATCH', '所选文件夹名称与空间原目录不符')
        if _existing_connector_space(db, ctx, request, selected):
            fail(409, 'LOCAL_FOLDER_IN_USE', '所选目录已连接当前账号的其他工作空间')
    with _registry(write=True) as conn:
        row = _binding(conn, space)
        if _open_checked(row):
            return {'status': 'opened'}
        if not row:
            _record(conn, space, 'browser' if source == 'browser' else ('chosen' if selected else 'managed'))
        if selected:
            with pinned_directory(selected) as info:
                match = _matching_folder(conn, ctx, _identity(info))
                if match and match['workspace'] != str(space.id):
                    fail(409, 'LOCAL_FOLDER_IN_USE', '所选目录已关联当前账号的其他工作空间')
                conn.execute('UPDATE folders SET path=?,identity=? WHERE org=? AND owner=? AND workspace=?',
                             (str(selected), _identity(info), *_scope(space)))
        else:
            _new_managed_directory(space, conn)
        record = _binding(conn, space)
    if not _open_checked(record):
        fail(409, 'LOCAL_FOLDER_CHANGED', '本机目录在打开前已被移动，请重新关联')
    return {'status': 'opened'}
