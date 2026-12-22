"""海工项目目录连接器。无参数打开桌面窗口，--help 查看命令行用法。"""
import argparse
import ctypes
from contextlib import closing, contextmanager
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import time
from urllib import error, parse, request
from uuid import UUID, uuid4

if __package__:
    from . import directory_files as disk
else:
    import directory_files as disk


def default_state_dir():
    root = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'share'))
    return root / 'Haigong' / 'workspace-connector'


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def _credential(value, decrypt=False):
    if os.name != 'nt':
        # State directory and database are private to the Unix login.
        return value
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    buffer = ctypes.create_string_buffer(value)
    source = _Blob(len(value), ctypes.cast(buffer, ctypes.c_void_p))
    result = _Blob()
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


class State:
    def __init__(self, directory):
        self.dir = Path(directory).absolute()
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.dir / 'connector.sqlite3'
        with closing(self.open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS local_roots (
                    identity TEXT PRIMARY KEY, root_id TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS bindings (
                    id TEXT PRIMARY KEY, server TEXT NOT NULL, root_path TEXT NOT NULL, root_identity TEXT NOT NULL,
                    credential BLOB, formats TEXT NOT NULL, byte_limit INTEGER NOT NULL,
                    message TEXT NOT NULL DEFAULT '', updated REAL, revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS receipts (
                    binding TEXT NOT NULL, job TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(binding,job));
                CREATE TABLE IF NOT EXISTS local_deliveries (
                    binding TEXT NOT NULL, path_key TEXT NOT NULL, sha256 TEXT, PRIMARY KEY(binding,path_key));
            """)
            db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)', ('device_id', str(uuid4())))
            if 'sha256' not in {r['name'] for r in db.execute('PRAGMA table_info(local_deliveries)')}:
                db.execute('ALTER TABLE local_deliveries ADD COLUMN sha256 TEXT')
        if os.name != 'nt':
            os.chmod(self.dir, 0o700)
            os.chmod(self.path, 0o600)

    def open(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def rows(self, sql, params=()):
        with closing(self.open()) as db:
            return list(db.execute(sql, params))

    def execute(self, sql, params=()):
        with closing(self.open()) as db, db:
            db.execute(sql, params)

    def device_id(self):
        return self.rows("SELECT value FROM settings WHERE key='device_id'")[0][0]

    def root_id(self, identity):
        key = json.dumps(identity)
        with closing(self.open()) as db, db:
            db.execute('INSERT OR IGNORE INTO local_roots(identity,root_id) VALUES (?,?)', (key,str(uuid4())))
            return db.execute('SELECT root_id FROM local_roots WHERE identity=?', (key,)).fetchone()[0]

    def status(self, binding, message):
        self.execute('UPDATE bindings SET message=?,updated=? WHERE id=?', (message, time.time(), binding))

    def revoke(self, binding):
        with closing(self.open()) as db, db:
            db.execute("UPDATE bindings SET credential=NULL,revoked=1,message='设备授权已解除',updated=? WHERE id=?",
                       (time.time(), binding))
            db.execute('DELETE FROM receipts WHERE binding=?', (binding,))
            db.execute('DELETE FROM local_deliveries WHERE binding=?', (binding,))


def base_url(value):
    url = parse.urlsplit(value.strip())
    if not url.hostname or url.username or url.password or url.query or url.fragment or url.scheme not in ('https','http'):
        raise ValueError('请输入有效的工作台服务器地址')
    if url.scheme == 'http' and url.hostname.lower() != 'localhost':
        try:
            loopback = ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError('远程服务器请使用 HTTPS，本机可使用 http://127.0.0.1')
    origin = value.strip().rstrip('/')
    return origin.removesuffix('/api/v1').rstrip('/')


class NetworkError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, server, token=None):
        self.base = base_url(server) + '/api/v1/connectors'
        self.token = token
        self.transport = request.build_opener(_NoRedirect)

    def send(self, method, path, *, body=None, data=None, mime=None, size=None):
        headers = {'User-Agent': 'Haigong-Directory-Connector/2',
                   'X-Haigong-Connector-Capabilities': 'create_only_v2'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
            mime = 'application/json'
        if mime:
            headers['Content-Type'] = mime
        req = request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.transport.open(req, timeout=25) as res:
                if size is not None:
                    result = res.read(size + 1)
                    if len(result) != size:
                        raise disk.SourceChanged('交付文件长度不符')
                    return result
                return json.load(res)
        except error.HTTPError as exc:
            try:
                raw = json.loads(exc.read(16384))
                details = raw.get('error') or raw.get('detail') or {}
                message = details.get('message') if isinstance(details, dict) else None
            except (UnicodeError, ValueError):
                message = None
            finally:
                exc.close()
            raise NetworkError(exc.code, message or f'服务器返回 HTTP {exc.code}') from exc

    def upload(self, path, data):
        boundary = uuid4().hex
        preamble = ('--' + boundary + '\r\nContent-Disposition: form-data; name="file"; filename="source"'
                    '\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        content = preamble + data + ('\r\n--' + boundary + '--\r\n').encode()
        return self.send('PUT', path, data=content, mime='multipart/form-data; boundary=' + boundary)


def _state_instance(directory):
    return directory if isinstance(directory, State) else State(directory)


def pair_directory(state_dir, server, code, folder, device_name=''):
    state = _state_instance(state_dir)
    server = base_url(server)
    root = Path(os.path.abspath(folder))
    stat = disk.directory_stat(root)
    identity = [stat.st_dev,stat.st_ino]
    # NTFS file references include their generation and survive directory renames.
    # Where the filesystem cannot supply an inode, scope the fallback to local
    # path and creation time so unrelated directories never share a grant ID.
    root_key = identity if stat.st_ino else [*identity,os.path.normcase(str(root)),
        getattr(stat,'st_birthtime_ns',stat.st_ctime_ns)]
    if root == state.dir or state.dir in root.parents:
        raise ValueError('请选择项目资料目录')
    if not code.strip():
        raise ValueError('请输入网页提供的一次性配对码')
    client = Client(server)
    info = client.send('POST','/pair', body={'pairing_code': code.strip(), 'device_id': state.device_id(),
        'root_id': state.root_id(root_key), 'device_name': (device_name.strip() or socket.gethostname())[:100],
        'root_name': root.name or '本地项目'})
    ident = str(UUID(info['binding_id']))
    token = _credential(info['token'].encode())
    state.execute('INSERT INTO bindings(id,server,root_path,root_identity,credential,formats,byte_limit,message) '
                  'VALUES (?,?,?,?,?,?,?,?)', (ident, server, str(root), json.dumps(identity), token,
                   json.dumps(info['formats']), info['max_upload_bytes'], '已配对，等待同步'))
    return ident


def _sync_job(state, row, client, job, formats, limit):
    job_id = str(UUID(job['id']))
    endpoint = '/jobs/' + job_id
    root, identity = Path(row['root_path']), json.loads(row['root_identity'])
    create_only = job.get('delivery_mode') == 'create_only' and job['kind'] == 'write'
    installation_started = False
    try:
        relative = job['relative_path']
        disk.parts(relative)
        if (Path(relative).suffix.lower() not in formats or
                not 0 <= job['size_bytes'] <= limit or not isinstance(job['sha256'], str)):
            raise disk.UnsafePath('同步任务的文件类型或大小不受支持')
        if job['kind'] == 'read':
            data = disk.read_requested(root, identity, job, limit)
            client.upload(endpoint + '/content', data)
            return
        if job['kind'] != 'write':
            raise ValueError('服务器返回了未知任务类型')
        mode = job.get('delivery_mode', 'standard')
        if mode not in {'standard', 'create_only'} or (mode == 'create_only' and job.get('base_sha256') is not None):
            raise disk.UnsafePath('设备拒绝不兼容的交付策略')
        receipt = state.rows('SELECT result FROM receipts WHERE binding=? AND job=?', (row['id'], job_id))
        if receipt:
            result = json.loads(receipt[0]['result'])
            installation_started = True
            if result.get('status') == 'installing':
                raise disk.DeliveryUncertain('本地写入未留下完整回执，需核查实际文件')
            if mode == 'create_only' and (result.get('job_id') != job_id or result.get('sha256') != job['sha256']
                                         or result.get('size_bytes') != job['size_bytes']):
                raise disk.DeliveryUncertain('本地回执与作业不一致')
        else:
            data = client.send('GET', endpoint + '/content', size=job['size_bytes'])
            reserved = False
            def before_install(actual_path):
                nonlocal reserved, installation_started
                intent = {'status': 'installing', 'relative_path': actual_path, 'job_id': job_id,
                          'size_bytes': job['size_bytes'], 'sha256': job['sha256']}
                with closing(state.open()) as db, db:
                    if not reserved:
                        inserted = db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?,?)',
                                              (row['id'], job_id, json.dumps(intent)))
                        if not inserted.rowcount:
                            raise BlockingIOError('该作业已由本机同步进程领取')
                    else:
                        db.execute('UPDATE receipts SET result=? WHERE binding=? AND job=?',
                                   (json.dumps(intent), row['id'], job_id))
                reserved = True
                installation_started = True
            status, written = disk.write_delivery(root, identity, job, data,
                                                 before_install=before_install if mode == 'create_only' else None)
            result = {'status': status, 'relative_path': written, 'sha256': job['sha256']}
            if mode == 'create_only':
                result.update(job_id=job_id, size_bytes=job['size_bytes'])
            with closing(state.open()) as db, db:
                db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?,?)', (row['id'],job_id,json.dumps(result)))
                db.execute('INSERT OR REPLACE INTO local_deliveries(binding,path_key,sha256) VALUES (?,?,?)',
                           (row['id'],written.casefold(),job['sha256']))
        client.send('POST', endpoint + '/ack', body=result)
        if mode != 'create_only':
            state.execute('DELETE FROM receipts WHERE binding=? AND job=?', (row['id'],job_id))
        return
    except disk.UnsafePath:
        code = 'UNSAFE_PATH'
    except disk.SourceChanged:
        code = 'DELIVERY_PREPARE_FAILED' if create_only and not installation_started else 'SOURCE_CHANGED'
    except disk.DeliveryUncertain:
        code = 'DELIVERY_UNCERTAIN'
    except FileNotFoundError:
        if create_only:
            code = 'DELIVERY_UNCERTAIN' if installation_started else 'DELIVERY_PREPARE_FAILED'
        else:
            code = 'SOURCE_MISSING' if job['kind'] == 'read' else 'LOCAL_IO'
    except (error.URLError, TimeoutError, ConnectionError):
        raise
    except BlockingIOError:
        code = 'LOCAL_IO'
    except (OSError, sqlite3.Error):
        code = ('DELIVERY_UNCERTAIN' if installation_started else 'DELIVERY_PREPARE_FAILED') if create_only else 'LOCAL_IO'
    client.send('POST', endpoint + '/fail', body={'code':code})


def sync_once(state_dir, binding_id, *, cache=None):
    state = _state_instance(state_dir)
    rows = state.rows('SELECT * FROM bindings WHERE id=? AND revoked=0', (str(binding_id),))
    if not rows:
        return 0
    row = rows[0]
    client = Client(row['server'], _credential(row['credential'], decrypt=True).decode())
    local = {} if cache is None else cache
    try:
        # Poll first so a revoked grant is detected before inspecting the directory.
        pending = client.send('POST', '/poll')
        formats = {f.lower() if f.startswith('.') else '.' + f.lower() for f in pending['formats']}
        limit = pending['max_upload_bytes']
        root = Path(row['root_path'])
        for job in pending['jobs']:
            _sync_job(state, row, client, job, formats, limit)
            local['next_scan'] = 0
        if time.monotonic() >= local.get('next_scan',0):
            delivered = {(r['path_key'],r['sha256']) for r in state.rows(
                'SELECT path_key,sha256 FROM local_deliveries WHERE binding=?',(row['id'],))}
            manifest = disk.manifest(root, json.loads(row['root_identity']), formats, limit,
                                     cache=local.setdefault('files', {}), exclude=state.dir, delivered=delivered)
            signature = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).digest()
            if signature != local.get('manifest'):
                client.send('PUT', '/manifest', body={'items': manifest})
                local['manifest'] = signature
            local['next_scan'] = time.monotonic() + 10
        state.status(row['id'], '已连接，最近一次轮询成功')
        return len(pending['jobs'])
    except NetworkError as exc:
        if exc.status in (401,403):
            # A role can be temporarily suspended; only a revoked token is permanent.
            if exc.status == 401:
                state.revoke(row['id'])
                return 0
        state.status(row['id'], str(exc))
        raise
    except Exception as exc:
        state.status(row['id'], str(exc))
        raise


@contextmanager
def run_lock(directory):
    path = directory / 'worker.lock'
    with path.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def run(state_dir, once=False, interval=3):
    state = State(state_dir)
    stop = state.dir / 'stop.request'
    caches = {}
    with run_lock(state.dir) as acquired:
        if not acquired:
            return 0
        stop.unlink(missing_ok=True)
        while not stop.exists():
            errors = 0
            for row in state.rows('SELECT id FROM bindings WHERE revoked=0'):
                if stop.exists():
                    break
                try:
                    sync_once(state, row['id'], cache=caches.setdefault(row['id'], {}))
                except Exception as exc:
                    errors += 1
                    if sys.stderr is not None:
                        print('同步暂未完成：', exc, file=sys.stderr)
            if once:
                return int(bool(errors))
            for _ in range(max(1, int(interval * 4))):
                if stop.exists():
                    break
                time.sleep(.25)
    return 0


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--state-dir', type=Path, default=default_state_dir(), help='本机状态目录')
    sub = cli.add_subparsers(dest='command')
    pair = sub.add_parser('pair', help='输入网页配对码，选择本地目录')
    pair.add_argument('--server', required=True)
    pair.add_argument('--code', required=True)
    pair.add_argument('--folder', type=Path)
    pair.add_argument('--device-name', default='')
    worker = sub.add_parser('run', help='持续后台同步，Ctrl+C 停止')
    worker.add_argument('--once', action='store_true', help='同步一次并退出')
    sub.add_parser('status', help='查看已配对目录与最近状态')
    sub.add_parser('stop', help='停止这台电脑的后台同步进程')
    args = cli.parse_args(argv)
    try:
        if not args.command:
            if __package__:
                from .connector_gui import show
            else:
                from connector_gui import show
            show(args.state_dir)
        elif args.command == 'pair':
            folder = args.folder
            if not folder:
                from tkinter import filedialog
                folder = filedialog.askdirectory(title='选择项目根目录', mustexist=True)
                if not folder:
                    return 1
            print('已配对', pair_directory(args.state_dir, args.server, args.code, folder, args.device_name))
        elif args.command == 'run':
            return run(args.state_dir,args.once)
        elif args.command == 'stop':
            (State(args.state_dir).dir / 'stop.request').touch()
        elif args.command == 'status':
            for row in State(args.state_dir).rows('SELECT root_path,message FROM bindings'):
                print(row['root_path'], row['message'])
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
