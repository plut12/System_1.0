"""Workstation-only v3 overlay. No change to the independent production templates."""
import json
from uuid import UUID

import yaml

PREFIX = 'haigong-local-v3-'
SERVER = 'code.haigong.internal'
CLIENT = '/etc/haigong-code-client'
LOCAL_MODEL = 'http://host.docker.internal:11434'


def volume(key):
    return {'external':True, 'name':PREFIX+key}


def verify(local, config, pins):
    if config['engine'] != pins['engine'] or local.docker('info','--format','{{.OperatingSystem}}') != 'Docker Desktop':
        raise RuntimeError('Desktop engine mismatch')
    for key in ('client','server','state'):
        if local.docker('volume','inspect','--format','{{index .Labels "io.haigong.local"}}',PREFIX+key) != 'v3':
            raise RuntimeError('Incorrect Desktop volume')
    for key, tag in pins['images'].items():
        if local.docker('image','inspect','--format','{{.Id}}',tag) != pins['ids'][key]:
            raise RuntimeError('Desktop release image mismatch')
    for name in ('org','role','model','ledger'):
        if str(UUID(pins[name])) != pins[name]:
            raise RuntimeError('Invalid deployment pin')
    if tls := pins.get('web_tls'):
        if not tls.startswith('haigong-web-tls-') or local.docker(
            'volume', 'inspect', '--format', '{{index .Labels "io.haigong.local"}}', tls
        ) != 'web-tls':
            raise RuntimeError('Invalid desktop TLS volume')
    return pins


def project(local,config):
    pins=config['code']
    template=yaml.safe_load((local.HERE/'code_runner'/'compose.yaml').read_text(encoding='utf-8'))
    node=template['services']['code-runner']
    node.pop('ports')
    node.update(image=pins['ids']['runner'],group_add=[str(config['socket_gid'])],
                networks={'runner_net':{'aliases':[SERVER]}})
    node['environment'].update(ENVIRONMENT='desktop',SANDBOX_CODE_DESKTOP_ENGINE=config['engine'],
        SANDBOX_RUNNER_IMAGE=pins['ids']['compute'],RUNNER_HEALTH_SERVER_NAME=SERVER)
    node['volumes']=[node['volumes'][0],local.mount('state','/var/lib/haigong-code',False),
                     local.mount('server','/run/haigong-code')]
    template['volumes']={k:volume(k) for k in ('server','state')}
    template['networks']['runner_net'].update(name=PREFIX+'transport',internal=True)
    return template


def extend(local,project,config):
    pins=config['code']
    project['networks']['code_transport']=volume('transport')
    project['volumes']['code_client']=volume('client')
    for service,node in project['services'].items():
        node['image']=pins['images']['web' if service=='web' else 'business']
        # Service-specific patches expire when the shared business image is upgraded.
        base_pin = {'api': 'api_base_id', 'agent-worker': 'worker_base_id'}.get(service)
        if base_pin and service in pins['images'] and pins.get(base_pin) == pins['ids']['business']:
            node['image'] = pins['images'][service]
        if service not in ('api','agent-worker','preflight'):
            continue
        node['networks'].append('code_transport')
        node['volumes'].append(local.mount('code_client',CLIENT))
        node['environment'].update(ENVIRONMENT='desktop',
            SANDBOX_CODE_ACCEPT_NEW='true' if pins['enabled'] else 'false',
            SANDBOX_CODE_EMERGENCY_STOP='true' if pins.get('stop') else 'false',
            SANDBOX_CODE_DESKTOP_ENGINE=config['engine'],SANDBOX_CODE_DESKTOP_ORG=pins['org'],
            SANDBOX_CODE_DESKTOP_ROLE=pins['role'],SANDBOX_CODE_DESKTOP_MODEL=pins['model'],
            SANDBOX_CODE_MODEL_URLS=json.dumps([LOCAL_MODEL]),
            SANDBOX_CODE_URL='https://'+SERVER+':18186',SANDBOX_CODE_IMAGE=pins['ids']['compute'],
            SANDBOX_CODE_LEDGER_ID=pins['ledger'],SANDBOX_CODE_CA=CLIENT+'/server-ca.pem',
            SANDBOX_CODE_CLIENT_CERT=CLIENT+'/client.pem',SANDBOX_CODE_CLIENT_KEY=CLIENT+'/client.key',
            SANDBOX_CODE_TOKEN_FILE=CLIENT+'/runner.token')
    if pins.get('catalog_folders') is True:
        bind_catalog(local.ROOT, project['services']['api'], pins['org'])
    if pins.get('zip_folders') is True:
        bind_zip_folders(local.ROOT, project, pins)
    return project


def bind_zip_folders(workspace, project, pins):
    """The writer receives only a private socket and a single organization's editable subtree."""
    from app.services.local_desktop import directory_files

    org = str(UUID(pins['org']))
    source = workspace / 'catalog-folders' / 'zip-imports' / org
    for name in ('staging', 'plugins'):
        directory_files().directory_identity(source / name)
    target = f'/opt/haigong/zip-imports/{org}/plugins'
    ipc = '/run/haigong-zip'
    project['volumes']['zip_ipc'] = {}

    def bind(path, destination, readonly):
        return dict(type='bind', source=str(path).replace('$', '$$'), target=destination,
                    read_only=readonly, bind={'create_host_path': False})

    api = project['services']['api']
    api['volumes'].extend([bind(source / 'plugins', target, True),
                           dict(type='volume', source='zip_ipc', target=ipc, read_only=True)])
    api['environment'].update(ZIP_FOLDERS_ORG=org, ZIP_FOLDERS_PLUGINS=target,
                              ZIP_FOLDERS_HOST_PLUGINS=str(source / 'plugins').replace('$', '$$'),
                              ZIP_FOLDERS_SOCKET=ipc + '/writer.sock')
    project['services']['zip-writer'] = dict(
        image=pins['images']['business'], pull_policy='never', user='10001:10001', read_only=True,
        network_mode='none', restart='unless-stopped', cap_drop=['ALL'], security_opt=['no-new-privileges:true'],
        pids_limit=32, mem_limit='384m', command=['python', '-B', '-m', 'app.zip_writer'],
        environment={'ZIP_FOLDERS_ORG': org},
        volumes=[bind(source, '/var/lib/haigong-zip', False), dict(type='volume', source='zip_ipc', target=ipc)],
        healthcheck={'test': ['CMD', 'python', '-B', '-c',
                      "import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect('/run/haigong-zip/writer.sock'); s.close()"],
                     'interval': '15s', 'timeout': '6s', 'retries': 4, 'start_period': '10s'})


def bind_catalog(workspace, api, org_id):
    """Only the API reads the pinned organization's source directory, never the entire workspace."""
    from app.services.local_desktop import directory_files

    org = str(UUID(org_id))
    source = workspace / 'catalog-folders' / org
    directory_files().directory_identity(source)
    root = '/opt/haigong/catalog-folders'
    api['volumes'].append({
        'type': 'bind', 'source': str(source).replace('$', '$$'), 'target': f'{root}/{org}',
        'read_only': True, 'bind': {'create_host_path': False},
    })
    api['environment'].update(CATALOG_FOLDERS_ROOT=root,
                              CATALOG_FOLDERS_HOST_DIRECTORY=str(source).replace('$', '$$'))


def identity(local,config):
    return str(UUID(local.compose(config,'code','exec','-T','code-runner','/opt/venv/bin/python',
                                  '-I','-B','node_status.py','--ledger-id')))


def check(local,config):
    if identity(local,config)!=config['code']['ledger']:
        raise RuntimeError('Desktop ledger mismatch')
    script="""import asyncio
from sqlalchemy import func,select
from app.core.db import SessionFactory
from app.modules.agents import code_client as client
async def now():
    with SessionFactory.begin() as db:
        return db.scalar(select(func.clock_timestamp())).timestamp()
async def probe():
    settings=client.get_settings()
    assert client.desktop(settings) and client.configured()
    async with client.client(settings) as http:
        await client._negotiate(http,settings,now)
asyncio.run(probe())
print('verified')
"""
    result=local.compose(config,'business','run','--rm','--no-deps','-T','--entrypoint','python',
                         'preflight','-c',script,maintenance=True)
    if result != 'verified':
        raise RuntimeError('Desktop handshake failed')
    print('code v3 mTLS, runtime, image, clock and ledger verified')
