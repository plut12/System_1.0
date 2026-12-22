"""Read and publish files relative to the directory selected on this device."""
from contextlib import ExitStack, contextmanager
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from uuid import UUID


class UnsafePath(ValueError):
    pass


class SourceChanged(ValueError):
    pass


class DeliveryUncertain(ValueError):
    """Installation may have succeeded but there is no committed device receipt."""


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not _redirected(info) and info.st_nlink == 1


def _redirected(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def parts(relative):
    if not isinstance(relative, str) or not relative or len(relative) > 2048:
        raise UnsafePath('目录项路径无效')
    segments = relative.split('/')
    if len(segments) > 64:
        raise UnsafePath('目录层级超出同步范围')
    for s in segments:
        if (not s or len(s) > 255 or s != unicodedata.normalize('NFC', s).strip() or s.endswith('.') or
                any(0xd800 <= ord(c) <= 0xdfff for c in s) or s.casefold().startswith('.haigong-') or
                re.search(r'[<>:"\\|?*\x00-\x1f]', s) or
                re.match(r'^(CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)', s, re.I)):
            raise UnsafePath('目录项含不可用的路径段')
    return segments


def _win_handle(path, *, directory):
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    # Directories remain unrenameable while a child is accessed. For files,
    # refuse writers while hashing and keep the link itself open for inspection.
    access, sharing = (0x80, 3) if directory else (0x80000000, 5)
    handle = kernel.CreateFileW(str(path), access, sharing, None, 3, 0x00200000 | 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _close_handle(handle):
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


def _pin_directory(stack, directory):
    if os.name == 'nt' and directory != Path(directory.anchor):
        stack.callback(_close_handle, _win_handle(directory, directory=True))
    info = directory.lstat()
    if _redirected(info) or not stat.S_ISDIR(info.st_mode):
        raise UnsafePath('绑定目录或子目录发生重定向')
    return info


def directory_stat(root):
    root = Path(os.path.abspath(root))
    with ExitStack() as stack:
        for directory in [*reversed(root.parents), root]:
            info = _pin_directory(stack, directory)
        return info


def directory_identity(root):
    info = directory_stat(root)
    return [info.st_dev, info.st_ino]


@contextmanager
def protected_parent(root, identity, relative, *, create=False):
    segments = parts(relative)
    root = Path(os.path.abspath(root))
    with ExitStack() as stack:
        if os.name != 'nt':
            descriptor = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, descriptor)
            def descend(name, make=False):
                nonlocal descriptor
                if make:
                    try:
                        os.mkdir(name, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                stack.callback(os.close, descriptor)
            for name in root.parts[1:]:
                descend(name)
            info = os.fstat(descriptor)
            if [info.st_dev, info.st_ino] != identity:
                raise UnsafePath('绑定目录已被替换，请重新配对')
            for name in segments[:-1]:
                descend(name, create)
            for mount in ('/proc/self/fd', '/dev/fd'):
                alias = Path(mount) / str(descriptor)
                if alias.is_dir():
                    yield alias / segments[-1]
                    return
            raise OSError('操作系统未提供已打开目录的安全访问路径')
        for directory in [*reversed(root.parents), root]:
            info = _pin_directory(stack, directory)
        if [info.st_dev, info.st_ino] != identity:
            raise UnsafePath('绑定目录已被替换，请重新配对')
        parent = root
        for s in segments[:-1]:
            parent = parent / s
            if create:
                try:
                    parent.mkdir()
                except FileExistsError:
                    pass
            _pin_directory(stack, parent)
        yield parent / segments[-1]


@contextmanager
def regular_reader(path):
    if not _regular(path.lstat()):
        raise UnsafePath('目录项不是独立的普通文件')
    if os.name == 'nt':
        import msvcrt
        handle = _win_handle(path, directory=False)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            _close_handle(handle)
            raise
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not _regular(info) or not os.path.samestat(path.lstat(), info):
            raise UnsafePath('读取时文件发生替换')
        yield stream, info


def _version(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_digest(path, limit=None, cache=None, *, cache_key=None):
    with regular_reader(path) as (stream, before):
        if limit is not None and before.st_size > limit:
            raise SourceChanged('文件超过同步大小限制')
        stamp = _version(before)
        key = cache_key or path
        if cache is not None and cache.get(key, ())[:1] == (stamp,):
            return cache[key][1]
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
        if stamp != _version(os.fstat(stream.fileno())):
            raise SourceChanged('读取期间文件已被修改')
        result = digest.hexdigest()
        if cache is not None:
            cache[key] = (stamp, result)
        return result


def manifest(root, identity, formats, limit, *, cache=None, exclude=None, delivered=()):
    root = Path(root)
    if directory_identity(root) != identity:
        raise UnsafePath('绑定目录已被替换')
    rows = []
    visited = set()
    def scan_error(exc):
        # Never publish a partial replacement manifest after a sharing or I/O error.
        raise exc
    for directory, children, files in os.walk(root, onerror=scan_error, followlinks=False):
        here = Path(directory)
        keep = []
        for name in children:
            child = here / name
            try:
                parts(child.relative_to(root).as_posix())
                info = child.lstat()
                if child != exclude and not _redirected(info) and stat.S_ISDIR(info.st_mode):
                    keep.append(name)
            except (UnsafePath, FileNotFoundError):
                continue
        children[:] = sorted(keep)
        for name in sorted(files):
            if Path(name).suffix.lower() not in formats:
                continue
            relative = (here / name).relative_to(root).as_posix()
            try:
                with protected_parent(root, identity, relative) as path:
                    info = path.lstat()
                    if not _regular(info) or not 0 < info.st_size <= limit:
                        continue
                    cache_key = root / relative
                    sha = file_digest(path, limit, cache, cache_key=cache_key)
                    if cache is not None:
                        visited.add(cache_key)
                    if (relative.casefold(),sha) in delivered:
                        continue
                    rows.append({'relative_path': relative, 'size_bytes': info.st_size, 'sha256': sha})
            except (FileNotFoundError, UnsafePath):
                continue
            if len(rows) > 10000:
                raise ValueError('所选目录超过 10000 个可同步文件，请选择较小的项目目录')
    if cache is not None:
        for deleted in cache.keys() - visited:
            del cache[deleted]
    return rows


def read_requested(root, identity, job, limit):
    with protected_parent(root, identity, job['relative_path']) as path, regular_reader(path) as (stream, info):
        if info.st_size != job['size_bytes'] or info.st_size > limit:
            raise SourceChanged('文件大小已经改变')
        data = stream.read(limit + 1)
        if len(data) != info.st_size or hashlib.sha256(data).hexdigest() != job['sha256']:
            raise SourceChanged('文件摘要已经改变')
        return data


def _install_new(staging, dest):
    # On Windows rename refuses an existing destination. On POSIX hard-link
    # first so another editor creating the name is never overwritten.
    if os.name == 'nt':
        os.rename(staging, dest)
    else:
        os.link(staging, dest)
        staging.unlink()


def _replace_known(path, staging, backup):
    if os.name == 'nt':
        fn = ctypes.WinDLL('kernel32', use_last_error=True).ReplaceFileW
        fn.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                       ctypes.c_void_p, ctypes.c_void_p]
        if not fn(str(path), str(staging), str(backup), 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        # Reserve a recovery copy of the previous inode before the atomic replacement.
        os.link(path, backup, follow_symlinks=False)
        if not os.path.samestat(path.lstat(), backup.lstat()):
            raise SourceChanged('目标文件已经改变')
        os.replace(staging, path)


def _existing_digest(path):
    try:
        return file_digest(path)
    except FileNotFoundError:
        return None


def _conflict_target(path, job_id, number):
    tag = f'（海工冲突 {job_id[:8]}' + (f'-{number}' if number > 1 else '') + '）'
    return path.with_name(path.stem[:max(1, 240 - len(path.suffix) - len(tag))] + tag + path.suffix)


def _relative_sibling(relative, path):
    segments = parts(relative)
    return '/'.join([*segments[:-1], path.name])


def _create_delivery(path, job, data, before_install):
    """Exclusively install a new file. Never inspect or adopt the bytes of another file."""
    job_id = str(UUID(str(job['id'])))
    fd, filename = tempfile.mkstemp(prefix='.haigong-', suffix='.part', dir=path.parent)
    staging = Path(filename)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for number in range(1000):
            candidate = _conflict_target(path, job_id, number) if number else path
            if os.path.lexists(candidate):
                continue
            relative = _relative_sibling(job['relative_path'], candidate)
            before_install(relative)
            try:
                if os.name == 'nt':
                    move = ctypes.WinDLL('kernel32', use_last_error=True).MoveFileExW
                    move.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
                    # MOVEFILE_WRITE_THROUGH without MOVEFILE_REPLACE_EXISTING.
                    if not move(str(staging), str(candidate), 8):
                        raise ctypes.WinError(ctypes.get_last_error())
                else:
                    os.link(staging, candidate)
            except OSError as exc:
                if isinstance(exc, FileExistsError) or (os.name == 'nt' and exc.winerror == 5 and os.path.lexists(candidate)):
                    continue
                raise
            if os.name != 'nt':
                staging.unlink()
                directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return ('conflict' if number else 'synced'), relative
        raise OSError('可用的独立交付文件名已用尽')
    finally:
        staging.unlink(missing_ok=True)


def write_delivery(root, identity, job, data, *, before_install=None):
    job_id = str(UUID(str(job['id'])))
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != job['size_bytes'] or digest != job['sha256']:
        raise SourceChanged('服务端交付文件与预期版本不一致')
    base = job.get('base_sha256')
    mode = job.get('delivery_mode', 'standard')
    if mode not in {'standard', 'create_only'} or mode == 'create_only' and (base is not None or before_install is None):
        raise UnsafePath('交付策略或写入基线无效')
    with protected_parent(root, identity, job['relative_path'], create=True) as path:
        if mode == 'create_only':
            return _create_delivery(path, job, data, before_install)
        backup = path.with_name('.haigong-' + job_id + '.previous')
        current = _existing_digest(path)
        # After an interruption, only discard the replaced version when it
        # matches the planned base. An unexpected displaced file stays on disk.
        if backup.exists() and current == digest and base and _existing_digest(backup) == base:
            backup.unlink()
        if current == digest:
            return 'synced', job['relative_path']
        fd, filename = tempfile.mkstemp(prefix='.haigong-', suffix='.part', dir=path.parent)
        staging = Path(filename)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if current is None and base is None:
                try:
                    _install_new(staging, path)
                    return 'synced', job['relative_path']
                except FileExistsError:
                    if _existing_digest(path) == digest:
                        return 'synced', job['relative_path']
            elif current == base and current is not None and not backup.exists():
                # This open handle excludes Windows writers while we recheck and replace.
                with regular_reader(path) as (old, _):
                    observed = hashlib.sha256()
                    for block in iter(lambda: old.read(1024 * 1024), b''):
                        observed.update(block)
                    if observed.hexdigest() == base:
                        _replace_known(path, staging, backup)
                if not staging.exists():
                    if _existing_digest(backup) == base:
                        backup.unlink()
                        return 'synced', job['relative_path']
                    # A concurrent rename displaced different bytes. Preserve the
                    # delivery as a conflict copy and restore the user's actual file.
                    for number in range(1, 1000):
                        conflict = _conflict_target(path, job_id, number)
                        try:
                            _install_new(path, conflict)
                            break
                        except FileExistsError:
                            continue
                    else:
                        raise OSError('冲突文件名均已被占用')
                    _install_new(backup, path)
                    return 'conflict', _relative_sibling(job['relative_path'], conflict)
            for number in range(1, 1000):
                conflict = _conflict_target(path, job_id, number)
                try:
                    _install_new(staging, conflict)
                except FileExistsError:
                    if _existing_digest(conflict) != digest:
                        continue
                return 'conflict', _relative_sibling(job['relative_path'], conflict)
            raise OSError('冲突文件名均已被占用')
        finally:
            staging.unlink(missing_ok=True)
