"""Assemble two disjoint release archives. No service changes or network calls."""
import argparse
import ast
import gzip
import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LARK_CLI = 'backend/.lark-cli/bin/lark-cli'
INTEGRATIONS = 'backend/app/integrations/'
LARK_ASSETS = INTEGRATIONS + 'lark_skills/assets.zip'
RUNNER_FILES = ('app/__init__.py', *(f'app/sandbox/{name}.py' for name in
                  ('runner', 'container_io', 'credentials', 'csv_program', 'contract')))
COMMON_FILES = ('compose.yaml', 'Dockerfile', 'compose.env.example', '.dockerignore')
NODE_FILES = (*COMMON_FILES, 'requirements.lock', 'ledger_id.py')
BUSINESS_FILES = (*COMMON_FILES, 'web.Dockerfile', 'nginx.conf', 'install_deps.sh', 'runtime.env.example',
                  'dispatcher.env.example', 'memory.env.example', 'maintenance.env.example')
BINARY = {'.whl', '.pyz', '.ttf', '.woff', '.woff2'}
PRIVATE = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:postgres(?:ql)?(?:\+psycopg)?|redis|https?)://[^ /\s:@]+:[^ /\s@]+@', re.I)


def digest(data):
    if isinstance(data, Path):
        with data.open('rb') as src:
            return hashlib.file_digest(src, 'sha256').hexdigest()
    return hashlib.sha256(data).hexdigest()


def read(root, name):
    path = root / name
    if not path.is_file() or path.resolve() != root.resolve() / name:
        raise ValueError(f'Unsafe source path {name}')
    data = path.read_bytes()
    if path.suffix not in BINARY and name not in (LARK_CLI, LARK_ASSETS):
        if PRIVATE.search(data):
            raise ValueError(f'Potential credential in {name}')
        data = data.replace(b'\r\n', b'\n')
    return data


def lark_files(sources):
    """Verify the exact bytes the runtime will read, without importing the application."""
    def pinned(module, key):
        for node in ast.parse(sources[INTEGRATIONS + module]).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == key for t in node.targets):
                return ast.literal_eval(node.value)
        raise ValueError(f'No pinned digest in {module}')

    files = {}

    def checked(name, expected):
        data = read(ROOT, name)
        if digest(data) != expected:
            raise ValueError(f'Lark release digest mismatch {name}')
        files[name] = data
        return data

    checked(LARK_CLI, pinned('lark_runtime.py', '_SHA256'))
    checked(INTEGRATIONS + 'lark_commands.json', pinned('lark_tools.py', 'INDEX_HASH'))
    prefix = INTEGRATIONS + 'lark_skills/'
    index = json.loads(checked(prefix + 'manifest.json', pinned('lark_catalog.py', '_MANIFEST_SHA256')))
    checked(prefix + 'LICENSE', index['license_sha256'])
    checked(LARK_ASSETS, index['assets_sha256'])
    for key, spec in index['skills'].items():
        for path, expected in spec['files'].items():
            checked(prefix + key + '/' + path, expected)
    for name in ('README.zh-CN.md', '.gitattributes'):
        files[prefix + name] = read(ROOT, prefix + name)
    return files


def node_files(wheels):
    files = {name: read(ROOT / 'backend', name) for name in RUNNER_FILES}
    files.update({name: read(HERE / 'runner', name) for name in NODE_FILES})
    files['check_compose.py'] = read(HERE, 'check_compose.py')
    files['README.md'] = read(HERE, 'README.md')
    lock = files['requirements.lock'].decode()
    constraints = set((ROOT / 'backend/constraints.txt').read_text().splitlines())
    if any(line.split()[0] not in constraints for line in lock.splitlines() if line and not line.startswith('#')):
        raise ValueError('Runner dependency drift')
    hashes = set(re.findall(r'--hash=sha256:([a-f0-9]{64})', lock))
    for path in wheels.glob('*.whl'):
        data = read(wheels, path.name)
        if digest(data) not in hashes:
            raise ValueError('Unexpected Runner wheel')
        hashes.remove(digest(data))
        files['wheels/' + path.name] = data
    if hashes:
        raise ValueError('Incomplete Linux wheel set')
    return files


def business_files(frontend):
    required = ['backend/requirements.txt', 'backend/constraints.txt', 'backend/alembic.ini',
                'backend/alembic/script.py.mako', 'desktop/directory_files.py',
                'backend/app/modules/agents/research_experts.json']
    # The runtime registry loads these public connector templates from disk.
    required.extend(f'backend/app/integrations/catalog/{key}/manifest.json'
                    for key in ('github', 'feishu', 'remote-mcp'))
    for pattern in ('backend/app/**/*.py', 'backend/alembic/**/*.py', 'backend/app/modules/skills/builtin/**/*.md',
                    'backend/app/modules/agents/expert_catalog/plugins/**/*',
                    'backend/app/modules/evaluations/data/**/*'):
        for path in ROOT.glob(pattern):
            name = path.relative_to(ROOT).as_posix()
            if not path.is_file() or name in {'backend/app/sandbox/runner.py', 'backend/app/sandbox/container_io.py'}:
                continue
            if path.suffix not in ('.py', '.md', '.csv', '.json', '.jsonl') and path.name != 'mirror-LICENSE':
                raise ValueError(f'Unexpected runtime asset {name}')
            required.append(name)
    files = {name: read(ROOT, name) for name in required}
    files.update(lark_files(files))
    files.update({name: read(HERE / 'business', name) for name in BUSINESS_FILES})
    files['check_compose.py'] = read(HERE, 'check_compose.py')
    files['README.md'] = read(HERE, 'README.md')
    files['business.env.example'] = read(HERE, 'business.env.example')
    files['frontend/index.html'] = read(frontend, 'index.html')
    connector = 'downloads/haigong-directory-connector.pyz'
    files['frontend/' + connector] = read(frontend, connector)
    if files['frontend/' + connector] != read(ROOT / 'frontend/public', connector):
        raise ValueError('Stale directory connector')
    for asset in (frontend / 'assets').iterdir():
        if asset.suffix not in {'.css', '.js', '.woff', '.woff2', '.ttf'}:
            raise ValueError('Unexpected frontend asset')
        files['frontend/assets/' + asset.name] = read(frontend / 'assets', asset.name)
    scripts = re.findall(r'src="/(assets/[^"]+\.js)"', files['frontend/index.html'].decode())
    if not scripts or any('frontend/' + x not in files for x in scripts):
        raise ValueError('Incomplete web build')
    return files


def offline_files(root):
    files = {}
    lock = read(HERE / 'business', 'offline.lock')
    for line in lock.decode('ascii').splitlines():
        expected, name = line.split('  ')
        if not re.fullmatch(r'(?:debs/[\w.+%~-]+\.deb|wheels/[\w.+-]+\.whl)', name):
            raise ValueError('Unexpected package name')
        path = root / name
        if path.resolve() != root.resolve() / name or digest(path) != expected:
            raise ValueError(f'Offline dependency mismatch {name}')
        files['offline/' + name] = path
    files['offline/SHA256SUMS'] = lock
    return files


def manifest(files):
    for name in files:
        if not re.fullmatch(r'[\w./+@%~-]+', name) or name.startswith('/') or '..' in name.split('/'):
            raise ValueError('Unsafe archive name')
    return ''.join(f'{digest(data)}  {name}\n' for name, data in sorted(files.items())).encode()


def archive(output, group, files):
    path = output / f'haigong-{group}.tar.gz'
    contents = {**files, 'SHA256SUMS': manifest(files)}
    with path.open('xb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0, compresslevel=1) as compressed:
        with tarfile.open(mode='w', fileobj=compressed) as tf:
            for name, data in sorted(contents.items()):
                info = tarfile.TarInfo(f'{group}/{name}')
                info.size = data.stat().st_size if isinstance(data, Path) else len(data)
                info.mode = 0o555 if name == LARK_CLI else 0o644
                with data.open('rb') if isinstance(data, Path) else io.BytesIO(data) as src:
                    tf.addfile(info, src)
    with tarfile.open(path, mode='r|gz') as tf:
        pending = {f'{group}/{k}': digest(v) for k, v in contents.items()}
        for item in tf:
            if not item.isfile() or digest(tf.extractfile(item).read()) != pending.pop(item.name):
                raise ValueError('Archive verification failed')
        if pending:
            raise ValueError('Archive verification failed')
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--wheels', required=True, type=Path)
    parser.add_argument('--frontend', required=True, type=Path)
    parser.add_argument('--offline', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    node = node_files(args.wheels)
    business = {**business_files(args.frontend), **offline_files(args.offline)}
    for shared in ('credentials', 'csv_program', 'contract'):
        name = f'app/sandbox/{shared}.py'
        if node[name] != business['backend/' + name]:
            raise ValueError('Mismatched release sources')
    args.output.mkdir(parents=True, exist_ok=False)
    paths = [archive(args.output, 'runner', node), archive(args.output, 'business', business)]
    (args.output / 'SHA256SUMS').write_bytes(manifest({p.name: p for p in paths}))
    print('Verified release files:', len(node), 'Runner,', len(business), 'business')


if __name__ == '__main__':
    main()
