"""ZIP imports, disk safety, role preservation and explicit releases in isolated organizations."""
import io
import json
from pathlib import Path
from uuid import uuid4
import zipfile

import pytest

from app.core.config import get_settings
from app.modules import zip_folders as files
from app.services import zip_folders as service
from app.zip_writer import install
from tests.test_workbuddy_packages import bundle, import_package
from tests.test_catalog_plugin_publish import plugin

pytestmark = pytest.mark.current_experts
BASE = '/api/v1/admin/imported-expert-folders'


def ok(r):
    assert r.is_success, r.text[:350]
    return r.json()


@pytest.fixture
def setup(environment, tmp_path, monkeypatch):
    org = str(environment.org_ids[0])
    root = tmp_path / org
    (root/'plugins').mkdir(parents=True)
    (root/'staging').mkdir()
    settings = get_settings()
    monkeypatch.setattr(settings, 'zip_folders_org', org)
    monkeypatch.setattr(settings, 'zip_folders_plugins', str(root/'plugins'))
    monkeypatch.setattr(settings, 'zip_folders_host_plugins', '')
    monkeypatch.setattr(settings, 'zip_folders_socket', '')
    return environment.client('one_admin'), root


def write_job(root):
    def send(folder, package):
        install(root, folder.folder_key, str(folder.job_id), bytes(package.archive_data), folder.tree_digest)
        return 'ready'
    assert service.dispatch(send)
    assert not service.dispatch(send)


def bind(admin, root, data=None):
    result = ok(import_package(admin, data or bundle()))
    item = result['local_folder']
    assert item['state'] == 'queued'
    write_job(root)
    path = Path(item['directory'])
    url = BASE+'/'+item['agent_id']
    assert not ok(admin.get(url+'/preview'))['changes']
    return path, url, item


def publish(admin, url, plan, **extra):
    return admin.post(url+'/publish', json={'request_id': str(uuid4()), 'expected_digest': plan['digest'], **extra})


def test_zip_first_release_and_private_skill(setup, environment):
    admin, root = setup
    path, url, item = bind(admin, root)
    member = environment.client('one_member')
    assert member.get(BASE).status_code == 403
    assert environment.client('two_admin').get(url+'/preview').status_code == 404
    assert ok(admin.get(BASE))['total'] == 1
    md = path/'agents/writer.md'
    md.write_text(md.read_text('utf8')+'\n改为逐章诊断', encoding='utf8')
    raw = path/'.codebuddy-plugin/plugin.json'
    raw.write_text(json.dumps({**json.loads(raw.read_bytes()),'quickPrompts':['论文开题']}),encoding='utf8')
    plan = ok(admin.get(url+'/preview'))
    assert plan['can_publish'] and len(plan['changes']) == 2 and not plan['published']
    assert not ok(admin.get(BASE))['items'][0]['published']
    ref = path/'skills/research/references/rules.md'
    ref.write_text('新版资料',encoding='utf8')
    assert publish(admin, url, plan).status_code == 409
    plan = ok(admin.get(url+'/preview'))
    body = {'request_id': str(uuid4()), 'expected_digest': plan['digest']}
    release = ok(admin.post(url+'/publish', json=body))
    assert release['agent_id'] == item['agent_id']
    assert ok(admin.post(url+'/publish', json=body)) == release
    after = ok(admin.get(url+'/preview'))
    assert not after['changes'] and after['published']
    assert after['proposed']['examples'] == ['论文开题']
    assert '改为逐章诊断' in after['proposed']['instructions']
    assert after['private_skills'] == ['research'] and after['original_id'] == item['package_id']
    assert not any(s.get('source_name') == 'research' for s in ok(admin.get('/api/v1/admin/skills'))['items'])
    raw_zip = admin.get('/api/v1/admin/capability-packages/'+after['original_id']+'/archive')
    assert zipfile.ZipFile(io.BytesIO(raw_zip.content)).read('agents/writer.md') != md.read_bytes()
    ref.write_text('第三版',encoding='utf8')
    second = ok(admin.get(url+'/preview'))
    assert len(second['changes']) == 1
    assert ok(publish(admin,url,second))['release_no'] == 2
    restore = ok(admin.get(url+'/preview?restore=true'))
    assert ok(publish(admin,url,restore,restore=True))['release_no'] == 3
    assert ref.read_text('utf8') == '第三版'


def test_existing_duplicate_and_missing(setup, monkeypatch):
    admin, root = setup
    data = bundle(skill=False)
    with monkeypatch.context() as m:
        m.setattr(get_settings(),'zip_folders_org','')
        result = ok(import_package(admin, data))
        assert result['local_folder']['state'] == 'off'
    ident = result['agents'][0]['id']
    body = {'agent_ids':[ident]}
    first = ok(admin.post(BASE+'/prepare',json=body))
    assert not list((root/'plugins').iterdir())
    assert ok(admin.post(BASE+'/prepare',json={**body,'expected_digest':first['digest']}))['queued']==1
    write_job(root)
    item = ok(admin.get(BASE))['items'][0]
    assert item['state']=='ready' and not item['published'] and item['revision']==1
    assert ok(admin.post(BASE+'/prepare',json=body))['items'][0]['action']=='skip'
    path = Path(item['directory'])
    md = path/'agents/writer.md'
    md.write_text('本地草稿',encoding='utf8')
    assert ok(import_package(admin,data))['reused']
    assert not service.dispatch() and md.read_text('utf8')=='本地草稿'
    (path/'skills/method').mkdir()
    (path/'skills/method/SKILL.md').write_text('---\nname: method\n---\n检查证据',encoding='utf8')
    url = BASE+'/'+ident
    plan = ok(admin.get(url+'/preview'))
    assert plan['private_skills']==['method']
    assert ok(publish(admin, url, plan))['agent_id']==ident
    path.rename(root/'saved')
    assert admin.get(url+'/preview').status_code==422
    assert ok(admin.get(BASE))['items'][0]['published']


def test_zip_team_wrapper_and_stale_role(setup,tmp_path):
    admin, root = setup
    folder = plugin(tmp_path/'demo','team',team=True)
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as z:
        for f in folder.rglob('*'):
            if f.is_file():
                z.write(f,'outer/'+f.relative_to(folder).as_posix())
    path,url,item=bind(admin,root,out.getvalue())
    assert (path/'avatars/expert.png').read_bytes()==(folder/'avatars/expert.png').read_bytes()
    raw = path/'.codebuddy-plugin/plugin.json'
    original=raw.read_bytes()
    raw.write_text(json.dumps({**json.loads(original),'name':'changed'}), encoding='utf8')
    plan=ok(admin.get(url+'/preview'))
    assert not plan['can_publish'] and publish(admin,url,plan).status_code==409
    raw.write_bytes(original)
    (path/'agents/reviewer.md').write_text('---\nname: reviewer\n---\n修改审稿',encoding='utf8')
    assert ok(publish(admin,url,ok(admin.get(url+'/preview'))))['release_no']==1


def test_no_clobber_and_receipt(setup):
    _,root=setup
    data=bundle()
    job=str(uuid4())
    digest=files.digest(files.contents(data))
    for _ in range(2):
        install(root,'original',job,data,digest)
    path=root/'plugins/original/agents/writer.md'
    path.write_text('未保存',encoding='utf8')
    with pytest.raises(FileExistsError):
        install(root,'original',job,data,digest)
    with pytest.raises(FileExistsError):
        install(root,'original',str(uuid4()),data,digest)
    assert path.read_text('utf8')=='未保存'
    with pytest.raises(ValueError):
        install(root,'../outside',job,data,digest)


def test_windows_mount_exclusive_fallback_and_local_conflict(setup, monkeypatch):
    import errno
    from app import zip_writer
    admin, root = setup

    def unsupported(*args):
        raise OSError(errno.EINVAL, 'unsupported rename flags')

    monkeypatch.setattr(zip_writer, '_rename_new', unsupported)
    path, url, item = bind(admin, root)
    original = (path/'agents/writer.md').read_bytes()
    assert original and (path/'.codebuddy-plugin/plugin.json').is_file()
    altered = b'---\nname: writer\n---\nnew draft'
    (path/'agents/writer.md').write_bytes(altered)
    body = {'agent_ids':[item['agent_id']], 'new_copy': True}
    plan = ok(admin.post(BASE+'/prepare', json=body))
    assert ok(admin.post(BASE+'/prepare', json={**body, 'expected_digest':plan['digest']}))['queued']==1
    write_job(root)
    new_path=Path(ok(admin.get(url+'/preview'))['directory'])
    assert path != new_path and (new_path/'agents/writer.md').read_bytes()==original
    assert (path/'agents/writer.md').read_bytes()==altered


def test_local_backend_field_resolution_and_rollback_on_stale_preview(setup):
    admin, root = setup
    path, url, item = bind(admin, root)
    raw = path/'.codebuddy-plugin/plugin.json'
    raw.write_text(json.dumps({**json.loads(raw.read_bytes()), 'profession': {'zh': '本地名称'}}), encoding='utf8')
    old = ok(admin.get(url+'/preview'))
    update = admin.patch('/api/v1/admin/agents/'+item['agent_id'],json={'expected_version':1,'name':'后台名称'})
    assert update.is_success
    assert publish(admin,url,old).status_code == 409
    current = ok(admin.get(url+'/preview'))
    assert current['conflicts'] == ['name']
    assert publish(admin,url,current).status_code == 409
    assert ok(publish(admin,url,current,resolve={'name':'current'}))['release_no']==1
    assert ok(admin.get(url+'/preview'))['name']=='后台名称'


def test_retry_failed_job_and_unsafe_path(setup):
    admin, root = setup
    item=ok(import_package(admin,bundle()))['local_folder']
    assert service.dispatch(lambda *_:'failed')
    url=BASE+'/'+item['agent_id']
    assert ok(admin.get(BASE))['items'][0]['state']=='failed'
    assert ok(admin.post(url+'/retry'))['state']=='queued'
    write_job(root)
    assert admin.post(url+'/retry').status_code==409
    md=Path(item['directory'])/'agents/writer.md'
    md.write_text('---\nname: missing\n---\n失配',encoding='utf8')
    assert admin.get(url+'/preview').status_code==422
    assert not ok(admin.get(BASE))['items'][0]['published']
    for path in ('../external', 'C:/root', 'assets/.config', 'skills/secret.json'):
        data=io.BytesIO(bundle())
        with zipfile.ZipFile(data,'a') as z:
            z.writestr(path,'text')
        from starlette.exceptions import HTTPException
        with pytest.raises(HTTPException):
            files.contents(data.getvalue())



def test_legacy_private_visibility_is_not_a_public_skill(setup, owner_engine):
    from uuid import UUID
    from sqlalchemy.orm import Session
    from sqlalchemy import select
    from app.models.catalog import Skill
    admin, root = setup
    path, url, item = bind(admin, root)
    with Session(owner_engine) as db, db.begin():
        row = db.scalar(select(Skill).where(Skill.package_id == UUID(item['package_id'])))
        row.is_visible = True
        skill_id = row.id
    ref = path/'skills/research/references/rules.md'
    ref.write_text('验证历史技能关联', encoding='utf8')
    plan = ok(admin.get(url+'/preview'))
    assert not plan['blockers'] and plan['can_publish']
    assert str(skill_id) not in {r['id'] for r in ok(admin.get('/api/v1/admin/skills'))['items']}
    with Session(owner_engine) as db, db.begin():
        db.get(Skill, skill_id).instructions = '后台有真实修改'
    assert not ok(admin.get(url+'/preview'))['can_publish']
    assert publish(admin, url, plan).status_code == 409

