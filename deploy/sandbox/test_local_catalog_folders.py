"""The desktop compose overlay mounts exactly one organization's definitions on the API."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

import local_code


def test_desktop_catalog_overlay(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / 'backend'))
    org = str(uuid4())
    pins = dict(org=org, role=str(uuid4()), model=str(uuid4()), ledger=str(uuid4()), enabled=False,
                images=dict(business='business', web='web'), ids={'compute': 'local-compute'})
    cfg = dict(code=pins, engine='local')
    local = SimpleNamespace(ROOT=tmp_path, mount=lambda *args: {'type': 'volume'})
    services = ('api', 'agent-worker', 'evaluation-worker', 'memory-worker', 'rag-worker', 'web', 'preflight')

    def project():
        return dict(networks={}, volumes={}, services={name: dict(volumes=[], networks=[], environment={})
                                                       for name in services})

    def mounts(body):
        return [(name, entry) for name, service in body['services'].items()
                for entry in service['volumes'] if entry['type'] == 'bind']

    assert not mounts(local_code.extend(local, project(), cfg))
    pins['images']['agent-worker'] = 'worker-patch'
    pins['ids']['business'] = pins['worker_base_id'] = 'base-id'
    patched = local_code.extend(local, project(), cfg)['services']
    assert patched['agent-worker']['image'] == 'worker-patch'
    assert all(patched[k]['image'] == ('web' if k == 'web' else 'business')
               for k in services if k != 'agent-worker')
    pins['images']['api'] = 'api-patch'
    pins['api_base_id'] = 'base-id'
    api_only = local_code.extend(local, project(), cfg)['services']
    assert api_only['api']['image'] == 'api-patch'
    assert all(api_only[k]['image'] == patched[k]['image'] for k in services if k != 'api')
    pins['ids']['business'] = 'next-id'
    upgraded = local_code.extend(local, project(), cfg)['services']
    assert upgraded['agent-worker']['image'] == upgraded['api']['image'] == 'business'
    pins['catalog_folders'] = True
    src = tmp_path / 'catalog-folders' / org
    with pytest.raises(FileNotFoundError):
        local_code.extend(local, project(), cfg)
    assert not src.exists()
    src.mkdir(parents=True)
    result = local_code.extend(local, project(), cfg)
    assert mounts(result) == [('api', {'type': 'bind', 'source': str(src), 'read_only': True,
        'target': '/opt/haigong/catalog-folders/' + org, 'bind': {'create_host_path': False}})]
    for name, service in result['services'].items():
        assert ('CATALOG_FOLDERS_HOST_DIRECTORY' in service['environment']) == (name == 'api')
    assert result['services']['api']['environment']['CATALOG_FOLDERS_HOST_DIRECTORY'] == str(src)
    pins['org'] = '../invalid'
    with pytest.raises(ValueError):
        local_code.extend(local, project(), cfg)


def test_zip_bind_is_private_and_networkless(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'backend'))
    org = str(uuid4())
    project = dict(volumes={}, services={'api': dict(volumes=[], environment={}), 'agent-worker': {}})
    pins = {'org': org, 'images': {'business': 'unit'}}
    with pytest.raises(FileNotFoundError):
        local_code.bind_zip_folders(tmp_path, project, pins)
    base = tmp_path/'catalog-folders'/'zip-imports'/org
    for name in ('plugins', 'staging'):
        (base/name).mkdir(parents=True)
    local_code.bind_zip_folders(tmp_path, project, pins)
    writer = project['services']['zip-writer']
    assert writer['network_mode'] == 'none' and writer['environment'] == {'ZIP_FOLDERS_ORG': org}
    assert writer['volumes'][0]['source'] == str(base) and not writer['volumes'][0]['read_only']
    assert all(v['read_only'] for v in project['services']['api']['volumes'])
    assert project['services']['api']['volumes'][0]['source'] == str(base/'plugins')
    assert not project['services']['agent-worker']

