"""预留接口的授权、服务端身份绑定、输入边界及无业务写入约束。"""
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.main import app
from app.models.entities import Conversation, FileAsset, Message
from app.models.memory import MemoryJob
from app.modules.rag import service as rag_module
from app.modules.rag.contracts import RetrievalResult


# 从已注册路由提取扩展操作供契约检查，不自行拼造不存在的接口。
def operations():
    ident = str(uuid4())
    return [
        ('GET', '/rag/capabilities', None), ('GET', '/skills/capabilities', None),
        ('GET', '/agents/capabilities', None),
        ('GET', '/tools', None),
        ('POST', '/rag/query', {'query': '资料问答', 'knowledge_base_ids': [ident]}),
        ('POST', '/rag/index-jobs', {'knowledge_base_id': ident, 'file_ids': [ident], 'client_request_id': ident}),
        ('GET', '/skills', None),
        ('POST', f'/skills/{ident}/invoke', {'version': 1, 'client_request_id': ident, 'arguments': {}}),
        ('POST', '/agents/runs', {'agent_version_id': ident, 'client_request_id': ident, 'prompt': '完成任务'}),
        ('GET', f'/agents/runs/{ident}/events', None),
        ('POST', f'/agents/runs/{ident}/cancel', None),
    ]


# 验证预留扩展路由仍需认证授权，拒绝时不会写入虚假业务结果。
def test_reserved_routes_auth_permissions_and_no_business_writes(environment, owner_engine):
    member, auditor = environment.client('one_member'), environment.client('one_auditor')
    with TestClient(app) as anonymous:
        for method, path, body in operations():
            for client, status in ((anonymous, 401), (auditor, 403)):
                assert client.request(method, '/api/v1' + path, json=body).status_code == status
            response = member.request(method, '/api/v1' + path, json=body)
            if path.endswith('/capabilities'):
                assert response.status_code == 200
                enabled = path.startswith(('/rag', '/agents', '/skills'))
                assert response.json()['available'] is enabled
                assert response.json()['status'] == ('available' if enabled else 'reserved')
            elif path == '/skills':
                assert response.status_code == 200 and len(response.json()) == 3
            elif path == '/tools':
                assert response.status_code == 200
                tools = response.json()
                keys = [tool['key'] for tool in tools]
                assert {'export-docx', 'export-pdf', 'web_search', 'read_file', 'save_markdown'}.issubset(keys)
                assert len(keys) == len(set(keys))
                assert all(isinstance(tool['available'], bool) and
                           (tool['available'] or tool['unavailable_reason']) for tool in tools)
            elif path.startswith(('/agents', '/skills')):
                assert response.status_code == 404
            else:
                assert response.status_code == 404
                assert response.json()['error']['code'] == 'KNOWLEDGE_NOT_FOUND'
                assert response.json()['error']['request_id'] == response.headers['x-request-id']
    with Session(owner_engine) as db:
        for model in (Conversation, FileAsset, Message, MemoryJob):
            assert db.scalar(select(func.count()).select_from(model).where(model.org_id.in_(environment.org_ids))) == 0


# 验证RAG 作用域来自已认证身份，知识库请求参数不能伪造组织或成员。
def test_rag_scope_is_server_identity_not_requested_knowledge_ids(environment, monkeypatch):
    scopes = []

    # 捕获服务实际收到的授权作用域，断言其来自认证身份而非请求伪造字段。 覆盖约束：RAG 作用域来自已认证身份，知识库请求参数不能伪造组织或成员。
    async def capture(scope, body):
        scopes.append(scope)
        return RetrievalResult(hits=[], citations=[], retrieval_id=uuid4())

    monkeypatch.setattr(rag_module.service, 'retrieve', capture)
    for key in ('one_member', 'two_member'):
        client, account = environment.client(key), environment.accounts[key]
        body = {'query': '材料', 'knowledge_base_ids': [str(uuid4())]}
        assert client.post('/api/v1/rag/query', json=body).status_code == 200
        scope = scopes[-1]
        assert (scope.org_id, scope.member_id, scope.user_id) == (account.org_id, account.member_id, account.user_id)
        assert isinstance(scope.permissions, frozenset) and 'chat:use' in scope.permissions
        assert scope.request_id
        for injected in ('org_id', 'owner_id', 'member_id', 'authorized_kb_ids'):
            response = client.post('/api/v1/rag/query', json={**body, injected: str(uuid4())})
            assert response.status_code == 422
    assert scopes[0].org_id != scopes[1].org_id


# 验证预留扩展请求也遵守契约大小和格式限制。
def test_reserved_contract_input_limits(environment):
    client = environment.client('one_member')
    ident = str(uuid4())
    bad = [
        ('/rag/query', {'query': ' ', 'knowledge_base_ids': [ident]}),
        ('/rag/query', {'query': '材料', 'knowledge_base_ids': [], 'limit': 0}),
        ('/rag/index-jobs', {'knowledge_base_id': ident, 'file_ids': [], 'client_request_id': ident}),
        (f'/skills/{ident}/invoke', {'version': 0, 'client_request_id': ident}),
        (f'/skills/{ident}/invoke', {'version': 1, 'client_request_id': ident, 'org_id': ident}),
        ('/agents/runs', {'agent_version_id': ident, 'client_request_id': ident, 'prompt': ' '}),
        ('/agents/runs', {'agent_version_id': ident, 'client_request_id': ident, 'prompt': '任务', 'owner_id': ident}),
    ]
    for path, body in bad:
        assert client.post('/api/v1' + path, json=body).status_code == 422
    assert client.get(f'/api/v1/agents/runs/{ident}/events?after_sequence=-1').status_code == 422


# 验证扩展路由和输入输出契约已注册到实际 OpenAPI。
def test_extension_openapi_contracts_registered():
    schema = app.openapi()
    assert len([p for p in schema['paths'] if p.startswith(('/api/v1/rag', '/api/v1/skills', '/api/v1/agents'))]) >= 10
    assert schema['paths']['/api/v1/rag/query']['post']['responses']['200']
    assert '/api/v1/rag/knowledge-bases/{ident}/documents' in schema['paths']
    assert schema['components']['schemas']['AgentRunRequest']['additionalProperties'] is False
