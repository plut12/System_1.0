"""Verify negotiated device deliveries without changing legacy connector handling."""
from uuid import UUID, uuid4
from pathlib import PurePosixPath

import pytest
from fastapi import HTTPException

from app.core.db import SessionFactory, set_memory_scope
from sqlalchemy import select

from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskJob, TaskRun
from app.services.connector_transfers import sandbox_target
from app.services.project_workspaces import publish_file
from tests.test_connector_service import API, D, ok, pair, workspace


def test_create_only_delivery_negotiation_and_receipt(environment):
    account = environment.accounts['one_member']
    client = environment.client('one_member')
    path = workspace(client, '单次统计交付')
    wid = UUID(path.split('/')[-1])
    legacy, binding = pair(client, path)
    capable = {**legacy, 'X-Haigong-Connector-Capabilities': 'create_only_v2'}
    original = ok(client.post(API+'/files', files={'file': ('统计摘要.csv', b'123')}))

    def publish(key, delivery):
        with SessionFactory.begin() as db:
            set_memory_scope(db, account.org_id, account.member_id)
            return publish_file(db, wid, db.get(FileAsset, UUID(original['id'])), None, None, key,
                                sandbox_delivery=delivery).id

    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        assert sandbox_target(db, wid) == {'id': binding, 'name': '试验站', 'create_only': False}
    publish('server-copy', {'mode':'server_only', 'binding_id':None})
    assert ok(client.get(path+'/connector/writes'))['total'] == 0
    ok(client.post(D+'/poll', headers=capable))
    assert ok(client.get(path+'/connector'))['binding']['create_only']
    delivery = {'mode':'create_only', 'binding_id':binding}
    assert publish('device-copy', delivery) == publish('device-copy', delivery)
    job, = ok(client.post(D+'/poll', headers=capable))['jobs']
    assert job['delivery_mode'] == 'create_only' and job['base_sha256'] is None
    assert not ok(client.post(D+'/poll', headers=legacy))['jobs']
    pending, = ok(client.get(path+'/connector/writes'))['items']
    assert pending['error_code'] == 'CONNECTOR_UPGRADE_REQUIRED'
    endpoint = D+'/jobs/'+job['id']
    assert client.get(endpoint+'/content', headers=legacy).status_code == 409
    assert ok(client.post(D+'/poll', headers=capable))['jobs'][0]['id'] == job['id']
    assert client.get(endpoint+'/content', headers=capable).content == b'123'
    meta = {k:job[k] for k in ('relative_path','size_bytes','sha256')}
    assert ok(client.put(D+'/manifest', headers=capable, json={'items':[meta]}))['count'] == 1
    intended = PurePosixPath(job['relative_path'])
    copy = str(intended.with_name(f"{intended.stem}（海工冲突 {job['id'][:8]}）{intended.suffix}"))
    receipt = {'relative_path':copy, 'status':'conflict', 'sha256':job['sha256'],
               'size_bytes':3, 'job_id':job['id']}
    for change in ({'job_id':str(uuid4())}, {'size_bytes':2}, {'relative_path':'陌生副本.csv', 'status':'conflict'}):
        assert client.post(endpoint+'/ack', headers=capable, json={**receipt, **change}).status_code == 409
    assert client.post(endpoint+'/ack', headers=legacy, json=receipt).status_code == 409
    assert ok(client.post(endpoint+'/ack', headers=capable, json=receipt))['status'] == 'conflict'
    assert ok(client.post(endpoint+'/ack', headers=capable, json=receipt))['actual_path'] == copy
    assert ok(client.put(D+'/manifest', headers=capable, json={'items':[meta, {**meta, 'relative_path':copy}]}))['count'] == 1
    assert not ok(client.post(D+'/poll', headers=capable))['jobs']

    ok(client.delete(path+'/connector', params={'binding_id':binding}))
    _, replacement = pair(client, path)
    assert replacement != binding
    with pytest.raises(HTTPException) as stale:
        publish('stale-device', delivery)
    assert stale.value.detail['code'] == 'SANDBOX_DELIVERY_CHANGED'


def test_failed_delivery_retries_single_original_job_without_recomputing(environment):
    from tests.test_autonomous_tasks import setup, create

    account = environment.accounts['one_member']
    _, client, _, conversation = setup(environment)
    path = workspace(client, '重复设备回执')
    wid = UUID(path.split('/')[-1])
    legacy, binding = pair(client, path)
    capable = {**legacy, 'X-Haigong-Connector-Capabilities': 'create_only_v2'}
    ok(client.post(D+'/poll', headers=capable))
    run_id = UUID(create(client, conversation)['id'])
    file = ok(client.post(API+'/files', files={'file': ('统计摘要.csv', b'counts')}))
    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        run = db.get(TaskRun, run_id)
        task = db.scalar(select(TaskJob).where(TaskJob.run_id == run.id))
        task.status = 'succeeded'
        run.status = run.stage = 'completed'
        run.request = {**run.request, '_selection':{'action':'csv_statistics'},
                       'workspace':{'project_workspace_id':str(wid)}}
        run.state = {**run.state, 'final_file_ids':[file['id']]}
        asset = db.get(FileAsset, UUID(file['id']))
        db.add(TaskAction(id=asset.id, org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
            position=1, kind='tool', name='csv_statistics', status='completed',
            arguments={'delivery_mode':'create_only', '_device_binding':binding},
            result={'file':{'id':file['id'], 'sha256':asset.sha256}}))
        publish_file(db, wid, asset, run.conversation_id, run.id, f'task:{run.id}:{asset.id}',
                     sandbox_delivery={'mode':'create_only', 'binding_id':binding})

    job, = ok(client.post(D+'/poll', headers=capable))['jobs']
    retry = f"{API}/task-runs/{run_id}/sandbox/delivery/{job['id']}/retry"
    failure = D+'/jobs/'+job['id']+'/fail'
    digest = {'sha256':job['sha256']}
    assert client.post(retry, json=digest).status_code == 409  # Pending work cannot be re-armed.
    ok(client.post(failure, headers=capable, json={'code':'DELIVERY_PREPARE_FAILED'}))
    assert environment.client('one_admin').post(retry, json=digest).status_code == 404
    assert client.post(retry, json={'sha256':'0'*64}).status_code == 409
    ok(client.post(D+'/poll', headers=legacy))
    assert client.post(retry, json=digest).status_code == 409
    assert not ok(client.post(D+'/poll', headers=capable))['jobs']
    result = ok(client.post(retry, json=digest))
    assert result['status'] == 'completed' and result['state']['final_file_ids'] == [file['id']]
    assert ok(client.post(D+'/poll', headers=capable))['jobs'] == [job]
    assert client.post(retry, json=digest).status_code == 409
    ok(client.post(failure, headers=capable, json={'code':'DELIVERY_UNCERTAIN'}))
    assert client.post(retry, json=digest).status_code == 409
    assert not ok(client.post(D+'/poll', headers=capable))['jobs']
    ok(client.delete(path+'/connector', params={'binding_id':binding}))
    new, _ = pair(client, path)
    assert not ok(client.post(D+'/poll', headers={**new, 'X-Haigong-Connector-Capabilities':'create_only_v2'}))['jobs']
    assert client.post(retry, json=digest).status_code == 409
