"""真实受限数据库与 MinIO 下对配对、版本、回写与来源权限的接口验收。"""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from minio.error import S3Error
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.core.config import get_settings
from app.integrations.storage import object_storage
from app.models.tasks import TaskRun
from app.models.connectors import ConnectorBinding, ConnectorJob
from app.models.entities import FileAsset
from app.services.project_workspaces import publish_file
from app.services import project_workspaces, connector_transfers
from tests.test_project_workspace_storage import response_ok as ok

API = '/api/v1'
D = API + '/connectors'


def workspace(client, name):
    created = ok(client.post(API+'/workspaces', json={'name':name, 'client_request_id':str(uuid4())}))
    return API + '/workspaces/' + created['id']


def pair(client, space):
    code = ok(client.post(space+'/connector/pairing'))['pairing_code']
    claim = {'pairing_code':code,'device_name':'试验站','root_name':'项目材料','device_id':str(uuid4()),'root_id':str(uuid4())}
    result = ok(client.post(D+'/pair', json=claim))
    assert client.post(D+'/pair', json=claim).status_code == 401
    return {'Authorization':'Bearer '+result['token']}, result['binding_id']


def metadata(path, data):
    return {'relative_path':path, 'size_bytes':len(data),'sha256':sha256(data).hexdigest()}


def test_binding_is_single_use_scoped_revocable_and_has_no_local_absolute_path(environment, owner_engine):
    member, other, foreign = (environment.client(n) for n in ('one_member','one_admin','two_member'))
    space = workspace(member,'码与设备隔离')
    base = space+'/connector'
    old = ok(member.post(base+'/pairing'))
    with Session(owner_engine) as db, db.begin():
        db.get(ConnectorBinding, UUID(old['binding_id'])).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    body = {'pairing_code':old['pairing_code'],'device_name':'A','root_name':'材料','device_id':str(uuid4()),'root_id':str(uuid4())}
    assert member.post(D+'/pair', json=body).status_code == 401
    for intruder in (other,foreign):
        assert intruder.get(base).status_code == 404
        assert intruder.post(base+'/pairing').status_code == 404
    token, ident = pair(member,space)
    assert member.post(base+'/pairing').status_code == 409
    assert member.get(base, headers=token).status_code == 401
    assert member.post(D+'/poll').status_code == 401
    assert member.delete(base,params={'binding_id':str(uuid4())}).status_code == 409
    for invalid in ('../秘密.md','C:/绝对/报告.md','/other/data.md','a/CON.txt'):
        assert member.put(D+'/manifest',headers=token,json={'items':[metadata(invalid,b'test')]}).status_code == 422
    with Session(owner_engine) as db, db.begin():
        db.get(ConnectorBinding, UUID(ident)).last_seen_at = datetime.now(UTC)-timedelta(minutes=3)
    assert not ok(member.get(base))['binding']['online']
    ok(member.post(D+'/poll',headers=token))
    assert ok(member.get(base))['binding']['online']
    ok(member.patch(space,json={'archived':True,'expected_revision':1}))
    assert member.post(D+'/poll',headers=token).status_code == 409
    ok(member.delete(base, params={'binding_id':ident}))
    assert member.post(D+'/poll',headers=token).status_code == 401


def test_manifest_transfers_only_requested_version_and_keeps_historical_file(environment, owner_engine):
    c = environment.client('one_member')
    space = workspace(c,'原件按版本同步')
    base = space+'/connector'
    token, _ = pair(c,space)
    v1, v2 = '材料旧版'.encode(), '材料新版'.encode()
    meta1, meta2 = (metadata('设计/原件.md',v) for v in (v1,v2))
    unused = metadata('未选材料.md',b'not requested')
    def scan(meta):
        ok(c.put(D+'/manifest',headers=token,json={'items':[meta,unused]}))
    scan(meta1)
    with Session(owner_engine) as db:
        assert db.scalar(select(func.count()).select_from(FileAsset).where(FileAsset.org_id == environment.org_ids[0])) == 0
    n = ok(c.get(base+'/files',params={'q':'原件'}))['items'][0]
    assert not n['file_id']
    read = base+'/files/'+n['id']+'/read'
    first = ok(c.post(read,json={'sha256':meta1['sha256']}))
    assert first == ok(c.post(read,json={'sha256':meta1['sha256']}))
    job = D+'/jobs/'+first['job_id']+'/content'
    token2, _ = pair(c,workspace(c,'另一目录'))
    assert c.put(job,headers=token2,files={'file':('原件.md',v1)}).status_code == 404
    assert c.put(job,headers=token,files={'file':('原件.md',v2)}).status_code == 409
    original = ok(c.put(job,headers=token,files={'file':('原件.md',v1)}))
    assert original == ok(c.put(job,headers=token,files={'file':('原件.md',v1)}))
    assert original['file']['id'] == original['file_id']
    assert ok(c.post(read,json={'sha256':meta1['sha256']}))['file_id'] == original['file_id']
    scan(meta2)
    assert c.post(read,json={'sha256':meta1['sha256']}).status_code == 409
    node = ok(c.get(base+'/files',params={'q':'原件'}))['items'][0]
    assert node['id'] == n['id'] and not node['file_id']
    fresh = ok(c.post(read,json={'sha256':meta2['sha256']}))
    assert fresh['job_id'] != first['job_id']
    new = ok(c.put(D+'/jobs/'+fresh['job_id']+'/content',headers=token,files={'file':('原件.md',v2)}))
    assert ok(c.get(space+'/entries',params={'q':'原件'}))['items'][0]['file_id'] == new['file_id']
    for expected, ref in [(v1,original),(v2,new)]:
        assert c.get(API+'/files/'+ref['file_id']+'/download').content == expected
    assert ok(c.post(D+'/poll',headers=token))['jobs'] == []


def test_publication_outbox_rechecks_original_file_and_records_conflict_once(environment, owner_engine):
    c = environment.client('one_member')
    space = workspace(c,'交付回写')
    base = space+'/connector'
    token, _ = pair(c,space)
    member = environment.accounts['one_member']
    def publish(name,data):
        file = ok(c.post(API+'/files',files={'file':(name,data)}))
        with SessionFactory.begin() as db:
            set_memory_scope(db,member.org_id,member.member_id)
            asset = db.get(FileAsset,UUID(file['id']))
            ident = UUID(space.split('/')[-1])
            entry = publish_file(db,ident,asset,None,None,'delivery:'+file['id'])
            assert entry.id == publish_file(db,ident,asset,None,None,'delivery:'+file['id']).id
        return file
    file = publish('测试.md',b'results')
    assert ok(c.get(base))['binding']['pending_writes'] == 1
    writes = ok(c.get(base+'/writes'))['items']
    assert len(writes) == 1 and writes[0]['status'] == 'pending'
    job = ok(c.post(D+'/poll',headers=token))['jobs'][0]
    url = D+'/jobs/'+job['id']
    assert c.get(url+'/content',headers=token).content == b'results'
    receipt = {'relative_path':'测试（冲突副本）.md','sha256':job['sha256'],'status':'conflict'}
    assert ok(c.post(url+'/ack',headers=token,json=receipt))['status'] == 'conflict'
    assert ok(c.post(url+'/ack',headers=token,json=receipt))['status'] == 'conflict'
    assert c.post(url+'/ack',headers=token,json={**receipt,'relative_path':'另一.md'}).status_code == 409
    listing = ok(c.get(space+'/entries?artifacts=true'))['items']
    assert listing[0]['file_id'] == file['id'] and listing[0]['writeback']['actual_path'] == receipt['relative_path']
    assert ok(c.get(base))['binding']['conflicts'] == 1
    file2 = publish('撤回.md',b'private')
    other_job = ok(c.post(D+'/poll',headers=token))['jobs'][0]
    ok(c.delete(API+'/files/'+file2['id']))
    assert c.get(D+'/jobs/'+other_job['id']+'/content',headers=token).status_code == 404
    assert not ok(c.post(D+'/poll',headers=token))['jobs']
    assert ok(c.get(base+'/writes'))['total'] == 1
    ok(c.delete(base))
    assert c.get(url+'/content',headers=token).status_code == 401


def test_pending_source_recovery_and_orphan_cleanup_after_real_put(environment, owner_engine, monkeypatch):
    c = environment.client('one_member')
    base = workspace(c,'中断与恢复')+'/connector'
    token, _ = pair(c, base.removesuffix('/connector'))
    raw = b'physical local version'
    meta = metadata('材料.md', raw)
    def scan():
        ok(c.put(D+'/manifest',headers=token,json={'items':[meta]}))
    scan()
    node = ok(c.get(base+'/files'))['items'][0]
    def request():
        return ok(c.post(base+'/files/'+node['id']+'/read', json={'sha256':meta['sha256']}))['job_id']
    old = request()
    ok(c.post(D+'/jobs/'+old+'/fail',headers=token,json={'code':'SOURCE_MISSING'}))
    assert not ok(c.get(base+'/files'))['items']
    scan()
    before = request()
    assert before != old
    def upload():
        return c.put(D+'/jobs/'+before+'/content',headers=token,files={'file':('材料.md',raw)})
    bucket = get_settings().minio_bucket
    def key(ident):
        return f'{environment.org_ids[0]}/{ident}/local-source.md'
    def absent(ident):
        with pytest.raises(S3Error) as result:
            object_storage().stat_object(bucket,key(ident))
        assert result.value.code == 'NoSuchKey'
    add = project_workspaces.add_entry
    with monkeypatch.context() as m:
        def fail_after_upload(*args, **kw):
            if kw.get('asset'):
                assert object_storage().stat_object(bucket,key(before)).size == len(raw)
                raise RuntimeError('fault after MinIO put')
            return add(*args, **kw)
        m.setattr(project_workspaces,'add_entry', fail_after_upload)
        assert upload().status_code == 503
    absent(before)
    commit = Session.commit
    with monkeypatch.context() as m:
        def lose_commit_ack(db):
            commit(db)
            if any(isinstance(item, ConnectorJob) and str(item.id) == before and item.status == 'synced'
                   for item in db.identity_map.values()):
                m.setattr(Session,'commit',commit)
                raise ConnectionError('server committed but client lost confirmation')
        m.setattr(Session,'commit',lose_commit_ack)
        first = ok(upload())
    assert ok(upload()) == first and first['file_id'] == before
    # A process killed between PUT and COMMIT cannot run compensation. Its reserved
    # object can be found from the outstanding job even if this device never reconnects.
    ok(c.delete(base.removesuffix('/connector')+'/entries/'+first['entry_id']))
    abandoned = request()
    assert abandoned != before
    object_storage().put_object(bucket,key(abandoned),BytesIO(raw),len(raw))
    ok(c.delete(base))
    dispatch = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    try:
        assert connector_transfers.clean_objects(dispatch, org_id=environment.org_ids[0]) >= 1
        assert connector_transfers.clean_objects(dispatch, org_id=environment.org_ids[0]) == 0
    finally:
        dispatch.dispose()
    absent(abandoned)
    assert object_storage().stat_object(bucket,key(before)).size == len(raw)


def test_only_producing_run_may_authorize_replacing_nested_original(environment, owner_engine):
    from tests.test_autonomous_tasks import setup
    from tests.test_project_workspace_execution import launch, move
    _, c, _, conversation = setup(environment)
    space = workspace(c, '原任务的原始版本')
    wid = UUID(space.split('/')[-1])
    base = space+'/connector'
    token, _ = pair(c, space)
    path = '章节/记录.md'
    def read(raw):
        meta = metadata(path,raw)
        ok(c.put(D+'/manifest',headers=token,json={'items':[meta]}))
        node = ok(c.get(base+'/files'))['items'][0]
        job = ok(c.post(base+'/files/'+node['id']+'/read', json={'sha256':meta['sha256']}))
        return ok(c.put(D+'/jobs/'+job['job_id']+'/content',headers=token,files={'file':('记录.md',raw)}))
    first = read(b'A')
    revision = ok(move(c,conversation,str(wid),0))['workspace_revision']
    run = launch(c,conversation,revision,attachment_ids=[first['file_id']])
    current = read(b'B')
    assert current['file_id'] != first['file_id']
    artifact = ok(c.post(API+'/files',files={'file':('记录.md',b'report from A')}))
    member = environment.accounts['one_member']
    with SessionFactory.begin() as db:
        set_memory_scope(db,member.org_id,member.member_id)
        producer = db.get(TaskRun,UUID(run['id']))
        assert producer.request['attachments'][0]['sha256'] == sha256(b'A').hexdigest()
        asset = db.get(FileAsset,UUID(artifact['id']))
        publish_file(db,wid,asset,UUID(conversation),producer.id,'report:'+str(asset.id))
    queued, = ok(c.post(D+'/poll',headers=token))['jobs']
    assert queued['relative_path'] == path and queued['base_sha256'] == sha256(b'A').hexdigest()
    receipt = {'status':'conflict', 'relative_path':'章节/记录（冲突）.md','sha256':queued['sha256']}
    ok(c.post(D+'/jobs/'+queued['id']+'/ack',headers=token,json=receipt))
    ok(c.put(D+'/manifest',headers=token,json={'items':[metadata(path,b'B'),metadata(receipt['relative_path'],b'report from A')]}))
    assert ok(c.get(base+'/files'))['total'] == 1
    ok(c.put(D+'/manifest',headers=token,json={'items':[metadata(path,b'B'),metadata(receipt['relative_path'],b'edits after writeback')]}))
    assert ok(c.get(base+'/files'))['total'] == 2
