"""Bounded ZIP-to-directory conversion shared by the read-only API and the isolated writer."""
import hashlib
import importlib.util
import io
import json
from functools import lru_cache
from pathlib import Path
import zipfile

from app.core.errors import fail
from app.modules import catalog_folders as catalog
from app.modules.workbuddy import packages


@lru_cache(maxsize=1)
def disk():
    # The writer runs without application settings, database drivers or secrets in its environment.
    path = Path(__file__).resolve().parents[3] / 'desktop' / 'directory_files.py'
    spec = importlib.util.spec_from_file_location('zip_directory_files', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def invalid():
    fail(422, 'ZIP_FOLDER_INCOMPATIBLE', '包内有不兼容的路径、隐藏项或本机配置，原包已保留')


def contents(data: bytes) -> dict[str, bytes]:
    if not zipfile.is_zipfile(io.BytesIO(data)):
        invalid()
    _, _, _, raw = packages._read_archive(data, collect_bytes=True)
    manifests = [n for n in raw if any(n == m or n.endswith('/'+m) for m in packages.MANIFEST_PATHS)]
    if len(manifests) != 1:
        invalid()
    prefix = packages._manifest_directory(manifests[0])
    files = {}
    for full, value in raw.items():
        if not full.startswith(prefix):
            invalid()
        name = full[len(prefix):]
        if name in catalog.RUNTIME_FILES or name.startswith('.in_use/') or name.split('/')[-1] == '.gitkeep':
            continue
        try:
            parts = disk().parts(name)
        except disk().UnsafePath:
            invalid()
        for index, part in enumerate(parts):
            if ((part.startswith('.') and (index or part not in catalog.PLUGIN_DIRS))
                    or packages.PRIVATE_FILE.search(part)):
                invalid()
        files[name] = value
    return files


def index(files):
    return {name: {'size': len(value), 'sha256': hashlib.sha256(value).hexdigest()}
            for name, value in sorted(files.items())}


def digest(files):
    return hashlib.sha256(json.dumps(index(files), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def read(plugins: Path, key: str):
    """Read exactly one bound plugin. A broken sibling never participates in this preview."""
    if not catalog.KEY.fullmatch(key) or not plugins.is_absolute():
        invalid()
    fs = disk()
    try:
        fs.parts(key)
        reader = catalog._Reader(fs, plugins, fs.directory_identity(plugins))
        source = reader.source(key, 'plugin', key)
        # source() runs plugin_archive against a subdirectory with no implicit wrapping folder.
        return source
    except (OSError, fs.UnsafePath):
        fail(422, 'ZIP_FOLDER_UNAVAILABLE', '目录缺失、不可访问或路径已重定向，请核对本地文件')
