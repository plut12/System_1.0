"""Dedicated, network-disabled ZIP installer. No database, general file API or publish capability."""
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
from uuid import UUID, uuid4

from app.modules import zip_folders as folders

SOCKET = '/run/haigong-zip/writer.sock'
ROOT = Path('/var/lib/haigong-zip')


def _rename_new(source, target):
    # os.rename on Linux could replace an existing empty user directory.
    if os.name == 'nt':
        os.rename(source, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _write_new(root, identity, folder, files):
    fs = folders.disk()
    with fs.protected_parent(root, identity, folder) as path:
        path.mkdir(mode=0o700)
    # Leave the manifest until last on filesystems that require the exclusive-create fallback.
    for name in sorted(files, key=lambda path: path in folders.packages.MANIFEST_PATHS):
        with fs.protected_parent(root, identity, folder + '/' + name, create=True) as path:
            with path.open('xb') as stream:
                stream.write(files[name])
    if not any(n == 'skills' or n.startswith('skills/') for n in files):
        with fs.protected_parent(root, identity, folder + '/skills') as path:
            path.mkdir(mode=0o700)


def install(root, key, job, data, expected):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{1,63}', key) or str(UUID(job)) != job:
        raise ValueError('invalid destination')
    fs = folders.disk()
    fs.parts(key)
    identity = fs.directory_identity(root)
    files = folders.contents(data)
    if folders.digest(files) != expected:
        raise ValueError('digest mismatch')
    # A durable receipt outside the editable tree distinguishes a replay from a pre-existing folder.
    receipt = f'staging/{job}.receipt'
    final = f'plugins/{key}'
    with fs.protected_parent(root, identity, receipt) as marker, fs.protected_parent(root, identity, final) as target:
        if os.path.lexists(target):
            if not os.path.lexists(marker):
                raise FileExistsError('unbound destination')
            with fs.regular_reader(marker) as (f, _):
                saved = f.read(512)
            if saved != (key + ':' + expected).encode():
                raise FileExistsError('receipt mismatch')
            current = folders.read(root / 'plugins', key)
            if folders.digest(folders.contents(current.plugin.archive)) != expected:
                raise FileExistsError('local edits')
            return
    staging = 'staging/z' + uuid4().hex
    _write_new(root, identity, staging, files)
    source = folders.read(root / 'staging', staging.split('/')[-1])
    if folders.digest(folders.contents(source.plugin.archive)) != expected:
        raise ValueError('readback mismatch')
    with (fs.protected_parent(root, identity, staging) as stage,
          fs.protected_parent(root, identity, final) as target,
          fs.protected_parent(root, identity, receipt) as marker):
        if fs._redirected(stage.lstat()) or not stat.S_ISDIR(stage.lstat().st_mode):
            raise ValueError('unsafe directory')
        if not os.path.lexists(marker):
            with marker.open('xb') as stream:
                stream.write((key + ':' + expected).encode())
        try:
            _rename_new(stage, target)
        except OSError as exc:
            # Some Docker Desktop Windows bind mounts reject RENAME_NOREPLACE.
            # Never fall back to a replacing rename. The API does not expose a
            # pending directory for publication until it verifies the entire tree.
            if exc.errno not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.EXDEV):
                raise
            _write_new(root, identity, final, files)


def serve():
    org = str(UUID(os.environ['ZIP_FOLDERS_ORG']))
    os.umask(0o077)
    folders.disk().directory_identity(ROOT / 'plugins')
    folders.disk().directory_identity(ROOT / 'staging')
    with socket.socket(socket.AF_UNIX) as server:
        if os.path.lexists(SOCKET) and stat.S_ISSOCK(os.lstat(SOCKET).st_mode):
            os.unlink(SOCKET)  # stale socket inside the private IPC volume only
        server.bind(SOCKET)
        server.listen(4)
        while True:
            peer, _ = server.accept()
            with peer:
                peer.settimeout(45)
                try:
                    with peer.makefile('rb') as stream:
                        size, = struct.unpack('!I', stream.read(4))
                        if size > 1024:
                            raise ValueError()
                        meta = json.loads(stream.read(size))
                        length = meta['length']
                        if meta['org'] != org or not 0 < length <= folders.packages.MAX_ARCHIVE_BYTES:
                            raise ValueError()
                        data = stream.read(length)
                        if len(data) != length or hashlib.sha256(data).hexdigest() != meta['sha256']:
                            raise ValueError()
                        install(ROOT, meta['key'], meta['job'], data, meta['tree'])
                    result = b'ready'
                except FileExistsError:
                    result = b'conflict'
                except Exception as exc:
                    if not isinstance(exc, struct.error):
                        print('Directory job failed', type(exc).__name__, getattr(exc, 'errno', None), flush=True)
                    result = b'failed'
                try:
                    peer.sendall(result)
                except OSError:
                    pass


if __name__ == '__main__':
    serve()
