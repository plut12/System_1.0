# 验证会话输入区所用的模型选项、个人模型选择和附件提交接口。
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_org
from app.models.entities import Membership, MessageAttachment, RolePermission


# 创建用于输入区测试的组织模型，避免依赖真实默认配置。
def model(client, **extra):
    response = client.post('/api/v1/model-configs', json={
        'name': '会话模型-' + uuid4().hex[:8], 'provider': 'api', 'model_type': 'chat',
        'base_url': 'https://models.example.test/v1', 'model_name': 'chat-model',
        'api_key': 'never-expose-this-secret', **extra})
    assert response.status_code == 201, response.text
    return response.json()


# 经真实文件接口上传测试对象，后续断言校验 MinIO 内容与授权。
def upload(client, name='设计说明.txt'):
    response = client.post('/api/v1/files', files={'file': (name, b'engineering document', 'text/plain')})
    assert response.status_code == 201, response.text
    return response.json()


# 通过真实接口建立成员个人会话，测试不会绕过默认选择规则。
def conversation(client, **extra):
    response = client.post('/api/v1/conversations', json={'title': '新会话', **extra})
    assert response.status_code == 201, response.text
    return response.json()['id']


# 验证成员只能看到启用对话模型的安全选项，管理地址及密钥不暴露。
def test_member_model_options_filter_and_hide_management_fields(environment):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    available = model(admin, is_default=True)
    model(admin, model_type='embedding')
    model(admin, is_enabled=False)
    model(environment.client('two_admin'))
    response = member.get('/api/v1/conversations/options')
    assert response.status_code == 200
    body = response.json()
    assert [row['id'] for row in body['models']] == [available['id']]
    assert not {'base_url', 'api_key', 'has_api_key', 'api_key_encrypted'} & body['models'][0].keys()
    assert 'never-expose' not in response.text
    assert body['knowledge'] == {'available': True, 'items': []} and body['generation_available'] is True
    assert member.get('/api/v1/model-configs').status_code == 403
    assert environment.client('one_auditor').get('/api/v1/conversations/options').status_code == 403


# 验证个人模型选择可保存恢复，默认选择及非法模型拒绝符合会话语义。
def test_personal_model_selection_default_restore_and_rejections(environment):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    first, second = model(admin, is_default=True), model(admin)
    current = conversation(member)
    endpoint = f'/api/v1/conversations/{current}'
    assert member.get(endpoint).json()['model_config_id'] == first['id']
    assert member.patch(endpoint + '/model', json={'model_config_id': second['id']}).status_code == 200
    assert member.get(endpoint).json()['selected_model']['id'] == second['id']
    assert admin.get(endpoint).status_code == 404
    assert admin.patch(endpoint + '/model', json={'model_config_id': first['id']}).status_code == 404
    assert environment.client('two_member').get(endpoint).status_code == 404
    for invalid in [model(admin, is_enabled=False), model(admin, model_type='rerank')]:
        assert member.patch(endpoint + '/model', json={'model_config_id': invalid['id']}).status_code == 409
    foreign = model(environment.client('two_admin'))
    assert member.patch(endpoint + '/model', json={'model_config_id': foreign['id']}).status_code == 404
    assert member.patch(endpoint + '/model', json={'model_config_id': None}).status_code == 200
    assert member.get(endpoint).json()['selected_model'] is None
    assert member.post(endpoint + '/runs', json={'client_request_id': str(uuid4()), 'content': '你好'}).status_code == 409


# 验证删除模型保留会话，已归档会话不能继续修改选择。
def test_deleting_model_keeps_conversation_and_archived_selection_is_readonly(environment):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    chosen = model(admin)
    current = conversation(member, model_config_id=chosen['id'])
    endpoint = f'/api/v1/conversations/{current}'
    assert admin.delete('/api/v1/model-configs/' + chosen['id']).status_code == 200
    assert member.get(endpoint).json()['model_config_id'] is None
    assert member.delete(endpoint).status_code == 200
    assert member.get(endpoint).status_code == 404
    assert member.patch(endpoint + '/model', json={'model_config_id': None}).status_code == 404


# 验证真实 MinIO 附件往返、顺序、仅附件消息和删除状态均可恢复。
def test_real_attachments_roundtrip_order_file_only_and_deleted_state(environment):
    member = environment.client('one_member')
    one, two = upload(member), upload(member, '设备清单.txt')
    current = conversation(member)
    endpoint = f'/api/v1/conversations/{current}/messages'
    response = member.post(endpoint, json={'attachment_ids': [two['id'], one['id']]})
    assert response.status_code == 201
    assert [file['id'] for file in response.json()['attachments']] == [two['id'], one['id']]
    assert member.get('/api/v1/files/' + one['id'] + '/download').content == b'engineering document'
    history = member.get(endpoint).json()['items']
    assert history[0]['content'] == '' and history[0]['attachments'][0]['name'] == two['name']
    assert member.get(f'/api/v1/conversations/{current}').json()['title'] == two['name']
    assert member.delete('/api/v1/files/' + one['id']).status_code == 200
    assert member.get(endpoint).json()['items'][0]['attachments'][1]['status'] == 'deleted'


# 重试保留已保存的消息及附件顺序；新的保存意图仍可使用相同正文。
def test_note_retry_reuses_message_and_rejects_changed_payload(environment):
    member = environment.client('one_member')
    ident = conversation(member)
    endpoint = f'/api/v1/conversations/{ident}/messages'
    files = [upload(member, name)['id'] for name in ('甲.txt', '乙.txt')]
    body = {'client_request_id': str(uuid4()), 'content': '同一份备忘', 'attachment_ids': files}
    first = member.post(endpoint, json=body)
    retry = member.post(endpoint, json=body)
    assert first.status_code == retry.status_code == 201
    assert first.json()['id'] == retry.json()['id']
    assert [f['id'] for f in retry.json()['attachments']] == files
    for change in ({'content': '改过的备忘'}, {'attachment_ids': files[::-1]}):
        conflict = member.post(endpoint, json={**body, **change})
        assert conflict.status_code == 409
        assert conflict.json()['error']['code'] == 'MESSAGE_REQUEST_CONFLICT'
    assert member.get(endpoint).json()['total'] == 1
    separate = member.post(endpoint, json={**body, 'client_request_id': str(uuid4())})
    assert separate.status_code == 201 and separate.json()['id'] != first.json()['id']


# 验证跨组织、他人私有或未就绪附件导致整次保存原子失败。
def test_attachments_reject_foreign_private_and_unready_files_atomically(environment):
    member, admin = environment.client('one_member'), environment.client('one_admin')
    endpoint = f'/api/v1/conversations/{conversation(member)}/messages'
    owned = upload(member)
    private = upload(admin, '管理员资料.txt')
    foreign = upload(environment.client('two_member'))
    for forbidden in [private, foreign, {'id': str(uuid4())}]:
        response = member.post(endpoint, json={'content': '资料', 'attachment_ids': [owned['id'], forbidden['id']]})
        assert response.status_code == 404
        assert member.get(endpoint).json()['total'] == 0
    assert member.delete('/api/v1/files/' + owned['id']).status_code == 200
    assert member.post(endpoint, json={'attachment_ids': [owned['id']]}).status_code == 404
    for invalid in [{'content': '  '}, {'attachment_ids': [owned['id']] * 2},
                    {'attachment_ids': [str(uuid4()) for _ in range(11)]}]:
        assert member.post(endpoint, json=invalid).status_code == 422


# 验证历史附件名称和下载都按当前权限复核，撤权后不继续泄露。
def test_attachment_metadata_and_download_follow_current_permissions(environment, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    shared = upload(admin, '不应泄漏的文件名.txt')
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        db.add(RolePermission(org_id=account.org_id, role_id=account.role_id, permission_code='files:read_all'))
        db.get(Membership, account.member_id).authz_version += 1
    endpoint = f'/api/v1/conversations/{conversation(member)}/messages'
    assert member.post(endpoint, json={'attachment_ids': [shared['id']]}).status_code == 201
    with Session(owner_engine) as db, db.begin():
        db.execute(delete(RolePermission).where(RolePermission.role_id == account.role_id,
            RolePermission.permission_code == 'files:read_all'))
        db.get(Membership, account.member_id).authz_version += 1
    history = member.get(endpoint)
    assert shared['name'] not in history.text
    assert history.json()['items'][0]['attachments'][0]['status'] == 'unavailable'
    assert member.get('/api/v1/files/' + shared['id'] + '/download').status_code == 404


# 验证只有聊天权限的成员可保存文字，不能借消息接口关联文件。
def test_chat_only_member_can_save_text_but_not_attach(environment):
    from tests.authorization_helpers import member_body
    admin, member = environment.client('one_admin'), environment.client('one_member')
    file = upload(member)
    endpoint = f'/api/v1/conversations/{conversation(member)}/messages'
    role = admin.post('/api/v1/admin/roles', json={'code': 'chat-only', 'name': '仅会话', 'permissions': ['chat:use']})
    assert role.status_code == 201
    account = environment.accounts['one_member']
    assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin,
        account.member_id, [role.json()['id']], display_name='仅会话用户')).status_code == 200
    assert member.post(endpoint, json={'attachment_ids': [file['id']]}).status_code == 403
    assert member.post(endpoint, json={'content': '仍可以保存文本'}).status_code == 201


# 验证附件关联同时受组织 RLS 与跨组织组合外键限制。
def test_attachment_rls_and_database_cross_org_constraint(environment, owner_engine):
    member = environment.client('one_member')
    file = upload(member)
    current = conversation(member)
    response = member.post(f'/api/v1/conversations/{current}/messages', json={'attachment_ids': [file['id']]})
    message_id = UUID(response.json()['id'])
    foreign = upload(environment.client('two_member'))
    with SessionFactory() as db:
        assert list(db.scalars(select(MessageAttachment))) == []
        set_org(db, environment.accounts['two_member'].org_id)
        assert list(db.scalars(select(MessageAttachment).where(MessageAttachment.message_id == message_id))) == []
        db.rollback()
        set_org(db, environment.accounts['one_member'].org_id)
        assert len(list(db.scalars(select(MessageAttachment).where(MessageAttachment.message_id == message_id)))) == 1
    with Session(owner_engine) as db:
        db.add(MessageAttachment(org_id=environment.accounts['one_member'].org_id,
            message_id=message_id, file_id=UUID(foreign['id']), position=1))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
