"""备份数据库与对象文件，核验校验和并在隔离目标上演练恢复。

使用 backend/venv 中的 Python 执行。恢复时拒绝覆盖现有数据库或存储桶，密钥须单独备份；Milvus 使用恢复后的源文档重建。
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


# 分块读取备份文件并计算 SHA-256，以便恢复前检测损坏。
def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


# 检查备份清单、路径边界与各文件校验和，不完整或越界的归档不得恢复。
def verify(directory: Path) -> dict:
    directory = directory.resolve()
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('schema') != 1:
        raise ValueError('Unsupported backup schema')
    seen = set()
    for item in [manifest['database'], *manifest['objects']]:
        filename = item['file']
        if not re.fullmatch(r'(database\.dump|object-[0-9]{8}\.bin)', filename) or filename in seen:
            raise ValueError('Invalid or duplicate backup filename')
        seen.add(filename)
        path = (directory / filename).resolve()
        if path.parent != directory or not path.is_file() or path.stat().st_size != item['bytes'] or digest(path) != item['sha256']:
            raise ValueError(f'Backup checksum/size validation failed: {filename}')
    if manifest['database']['file'] != 'database.dump':
        raise ValueError('Database dump filename must be database.dump')
    object_keys = set()
    for item in manifest['objects']:
        if item['bucket'] not in manifest['buckets'] or not isinstance(item['key'], str) or not item['key']:
            raise ValueError('Invalid object metadata')
        identity = (item['bucket'], item['key'])
        if identity in object_keys:
            raise ValueError('Duplicate object identity')
        object_keys.add(identity)
    return manifest


# 通过项目使用的 Docker 命令执行数据库备份与恢复步骤，限制错误输出中的敏感信息。
def docker(arguments: list[str], *, stdout=None, stdin=None) -> None:
    result = subprocess.run(['docker', 'compose', 'exec', '-T', 'postgres', *arguments], cwd=ROOT,
                            stdout=stdout if stdout is not None else subprocess.PIPE,
                            stdin=stdin, stderr=subprocess.PIPE)
    if result.returncode:
        # 避免在输出中回显环境变量、连接地址或转储中的 SQL 数据。
        raise RuntimeError(f'Database backup/restore command failed: {arguments[0]} (exit {result.returncode})')


# 读取维护数据库地址并核对本机端口、库名和主机，避免备份操作指向非预期实例。
def local_database_url():
    from sqlalchemy.engine import make_url
    from app.core.config import get_settings
    url = make_url(get_settings().migration_database_url)
    if url.host not in {'localhost', '127.0.0.1'} or url.port != 15433 or url.database != 'haigong':
        raise ValueError('This tool supports only the project Compose database on localhost:15433/haigong')
    return url


# 构造用于备份和恢复演练的管理存储客户端，在工具进程内使用凭据。
def admin_storage():
    from minio import Minio
    import urllib3
    from app.core.config import get_settings
    settings = get_settings()
    if not settings.minio_root_user or not settings.minio_root_password:
        raise ValueError('Maintenance requires MinIO root credentials; application credentials are insufficient')
    return Minio(settings.minio_endpoint, access_key=settings.minio_root_user, secret_key=settings.minio_root_password,
                 secure=settings.minio_secure, http_client=urllib3.PoolManager(
                     timeout=urllib3.Timeout(connect=3, read=60), retries=False))


# 确认应用已停止写入后备份 SQL 和对象文件，校验完成后生成清单，供恢复时核对。
def backup(directory: Path) -> dict:
    from sqlalchemy import create_engine, text
    from app.core.config import get_settings
    from app.integrations.cache import cache
    settings = get_settings()
    # 备份需要应用停止写入；不得主动停止归属未经确认的进程。
    with socket.socket() as connection:
        connection.settimeout(.5)
        api_active = connection.connect_ex(('127.0.0.1', 18001)) == 0
    if api_active or any(cache.mget([f'hg:v1:{n}-worker:heartbeat' for n in ('agent', 'memory', 'rag', 'evaluation')])):
        raise RuntimeError('Stop application/API/workers and wait for heartbeat expiry before offline backup')
    engine = create_engine(local_database_url(), hide_parameters=True)
    try:
        with engine.connect() as db:
            db.execute(text('SET TRANSACTION READ ONLY'))
            buckets = sorted(set(db.scalars(text("select distinct bucket from files where status <> 'deleted'"))) | {settings.minio_bucket})
    finally:
        engine.dispose()
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    dump = directory / 'database.dump'
    with dump.open('wb') as output:
        docker(['pg_dump', '-U', 'haigong_owner', '-Fc', 'haigong'], stdout=output)
    manifest = {'schema': 1, 'database': {'file': dump.name, 'bytes': dump.stat().st_size, 'sha256': digest(dump)},
                'buckets': buckets, 'objects': [], 'vectors': 'rebuild', 'keys': 'external_backup_required'}
    storage = admin_storage()
    for bucket in buckets:
        for item in storage.list_objects(bucket, recursive=True):
            if item.is_dir:
                continue
            path = directory / f'object-{len(manifest["objects"]):08d}.bin'
            stream = storage.get_object(bucket, item.object_name)
            try:
                with path.open('wb') as output:
                    for chunk in stream.stream(1024 * 1024):
                        output.write(chunk)
            finally:
                stream.close()
                stream.release_conn()
            if path.stat().st_size != item.size:
                raise RuntimeError('Object changed during offline backup; snapshot is incomplete')
            manifest['objects'].append({'bucket': bucket, 'key': item.object_name,
                'content_type': storage.stat_object(bucket, item.object_name).content_type or 'application/octet-stream',
                'file': path.name, 'bytes': path.stat().st_size, 'sha256': digest(path)})
    # 缺少清单说明备份未完成，不能用于恢复。
    (directory / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    verify(directory)
    return {'objects': len(manifest['objects']), 'path': str(directory)}


# 先验证备份，再恢复到独立的新数据库和存储桶，拒绝覆盖已有目标。
def restore(directory: Path, database: str, bucket: str) -> dict:
    if not re.fullmatch(r'haigong_restore_[a-z0-9_]{1,40}', database):
        raise ValueError('Restore database must start with haigong_restore_ and contain only a-z, 0-9, _')
    if not re.fullmatch(r'haigong-restore-[a-z0-9-]{1,40}', bucket):
        raise ValueError('Restore bucket must start with haigong-restore- and contain only a-z, 0-9, -')
    manifest = verify(directory)
    from sqlalchemy import create_engine, text
    source_url = local_database_url()
    storage = admin_storage()
    if storage.bucket_exists(bucket):
        raise ValueError('Restore bucket already exists; refusing to overwrite')
    # 目标数据库已存在时由 createdb 拒绝，不删除、清理或覆盖原库。
    docker(['createdb', '-U', 'haigong_owner', '--template=template0', database])
    with (directory / 'database.dump').open('rb') as dump:
        docker(['pg_restore', '-U', 'haigong_owner', '--no-owner', '--exit-on-error', '-d', database], stdin=dump)
    storage.make_bucket(bucket)
    for item in manifest['objects']:
        with (directory / item['file']).open('rb') as stream:
            storage.put_object(bucket, item['bucket'] + '/' + item['key'], stream, item['bytes'], content_type=item.get('content_type') or 'application/octet-stream')
    url = source_url.set(database=database)
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.begin() as db:
            for source in manifest['buckets']:
                db.execute(text('UPDATE files SET object_key=:prefix || object_key, bucket=:target WHERE bucket=:source'),
                           {'prefix': source + '/', 'target': bucket, 'source': source})
    finally:
        engine.dispose()
    return {'database': database, 'bucket': bucket, 'objects': len(manifest['objects']),
            'next': 'Use an isolated application configuration, restore encryption keys separately, rebuild vectors, then run acceptance checks'}


# 解析备份、校验或恢复子命令，将各项参数交给对应操作。
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['backup', 'verify', 'restore'])
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--database', default='')
    parser.add_argument('--bucket', default='')
    args = parser.parse_args()
    try:
        if args.command == 'backup':
            result = backup(args.directory)
        elif args.command == 'verify':
            manifest = verify(args.directory)
            result = {'verified': True, 'objects': len(manifest['objects'])}
        else:
            result = restore(args.directory, args.database, args.bucket)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == '__main__':
    main()
