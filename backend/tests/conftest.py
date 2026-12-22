# 为后端测试创建隔离组织、用户、数据库连接和队列领取范围，供 pytest 用例复用。
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select, update
from sqlalchemy.orm import Session

from app.bootstrap import BUILTIN
from app.core.config import get_settings
from app.core.security import hash_password
from app.main import app
from app.models.entities import (AuditLog, AuthSession, Conversation, FileAsset, LoginLog, Membership,
                                MembershipRole, Message, MessageAttachment, ModelConfig, Organization, RefreshToken, RequestLog, Role,
                                RolePermission, User)
from app.models.memory import ConversationMemory, MemoryPreferences, MemorySource, MemoryItem, MemoryJob
from app.models.agents import AgentArtifact, AgentEvent, AgentStep, AgentJob, AgentRun
from app.models.catalog import Agent, AgentSkill, ExpertRelease, Skill, SkillRelease, CapabilityLibrary
from app.models.capability_packages import CapabilityPackage
from app.models.tasks import TaskRun, TaskJob, TaskAction, TaskEvent
from app.models.workspaces import ProjectWorkspace, WorkspaceEntry, WorkspaceImportBatch, WorkspaceImportItem
from app.models.connectors import ConnectorBinding, ConnectorNode, ConnectorJob
from app.models.knowledge import KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeJob
from app.models.access import AccessGroup, AccessGroupMember, KnowledgeGrant, DocumentCap
from app.models.academic import (AcademicTemplate, AcademicTemplateVersion, WritingDocumentVersion,
    WritingEvidence, WritingExport, WritingNodeRun, WritingProject, WritingSource)
from app.services.definition_catalog import seed_definitions
from tests.legacy_experts import seed_manuscript_expert


# 创建维护侧数据库连接用于隔离夹具与约束检查，业务请求仍使用受限应用账号。
@pytest.fixture(scope="session")
def owner_engine():
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    yield engine
    engine.dispose()


# 生成当前测试会话独立密码，避免依赖或修改已有工作台账号。
@pytest.fixture(scope="session")
def password():
    return "Integration-" + uuid4().hex


# 为隔离账号生成 Argon2id 哈希，夹具不以明文写入密码字段。
@pytest.fixture(scope="session")
def password_digest(password):
    return hash_password(password)


@pytest.fixture(autouse=True)
def isolated_worker_claims(request, monkeypatch):
    """集成测试只领取当前夹具组织的 Job，避免碰到真实工作台待执行任务。"""
    if 'environment' not in request.fixturenames:
        return
    env = request.getfixturevalue('environment')
    from app.workers import agent_worker, task_worker
    for worker in (agent_worker, task_worker):
        original = worker.claim
        # 只允许在夹具创建的组织范围内执行查询，避免影响其他测试数据。
        def scoped(engine, *, org_id=None, _original=original):
            target = org_id if org_id is not None else env.org_ids[0]
            assert target in env.org_ids, '测试 Worker 不得领取夹具组织之外的任务'
            return _original(engine, org_id=target)
        monkeypatch.setattr(worker, 'claim', scoped)
        # 部分既有测试在模块顶层直接导入 claim；为其保留同样的隔离边界。
        if getattr(request.module, 'claim', None) is original:
            monkeypatch.setattr(request.module, 'claim', scoped)


# 创建隔离组织、账号与角色并在 yield 后定向清理，不触碰真实业务组织。
@pytest.fixture
def environment(owner_engine, password, password_digest, request):
    suffix = uuid4().hex[:10]
    org_ids, user_ids, accounts = [], [], {}
    with Session(owner_engine, expire_on_commit=False) as db, db.begin():
        for scope in ["one", "two"]:
            org = Organization(slug=f"test-{scope}-{suffix}", name="集成测试组织")
            db.add(org)
            db.flush()
            org_ids.append(org.id)
            seed_definitions(db, org.id)
            if not request.node.get_closest_marker('current_experts'):
                seed_manuscript_expert(db, org.id)
            role_map = {}
            for code, (name, permissions) in BUILTIN.items():
                role = Role(org_id=org.id, code=code, name=name, is_builtin=True)
                db.add(role)
                db.flush()
                role_map[code] = role
                db.add_all([RolePermission(org_id=org.id, role_id=role.id, permission_code=p) for p in permissions])
            for kind in ["admin", "member", "auditor"]:
                user = User(username=f"test_{scope}_{kind}_{suffix}", display_name=f"测试{kind}", password_hash=password_digest)
                db.add(user)
                db.flush()
                user_ids.append(user.id)
                member = Membership(org_id=org.id, user_id=user.id)
                db.add(member)
                db.flush()
                db.add(MembershipRole(org_id=org.id, membership_id=member.id, role_id=role_map[kind].id))
                accounts[f"{scope}_{kind}"] = SimpleNamespace(user_id=user.id, member_id=member.id, username=user.username,
                    org_slug=org.slug, org_id=org.id, role_id=role_map[kind].id, roles=role_map)
    clients = []

    # 为本场景建立受控或已认证客户端，作用域和传输边界由调用参数明确指定。
    def client_for(name):
        account = accounts[name]
        client = TestClient(app, headers={"Origin": "http://127.0.0.1:15173"})
        response = client.post("/api/v1/auth/login", json={"username": account.username, "password": password, "org_slug": account.org_slug})
        assert response.status_code == 200, response.text
        client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        clients.append(client)
        return client

    yield SimpleNamespace(accounts=accounts, client=client_for, org_ids=org_ids, cleanup_user_ids=user_ids)
    for client in clients:
        client.close()
    # 模型配置属于本隔离组织时，profile 也属于本用例；清理测试集合，保留用户集合。
    from app.integrations.vector import MilvusVectorStore
    with Session(owner_engine) as db:
        model_ids = {str(ident) for ident in db.scalars(select(ModelConfig.id).where(ModelConfig.org_id.in_(org_ids)))}
        profiles = {}
        for doc in db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.org_id.in_(org_ids))):
            for snapshot in (doc.embedding_snapshot, doc.pending_snapshot):
                if snapshot.get('id') in model_ids and snapshot.get('dimension') and snapshot.get('profile'):
                    profiles[snapshot['profile']] = snapshot['dimension']
    for profile, dimension in profiles.items():
        store = MilvusVectorStore(profile, dimension)
        try:
            if store.client.has_collection(store.collection):
                store.client.drop_collection(store.collection)
        finally:
            store.close()
    # 仅清理本用例创建的隔离组织，不触碰工作台组织或其他项目数据。
    from app.integrations.storage import object_storage
    from app.models.evaluations import TABLES as EVALUATION_TABLES
    with Session(owner_engine) as db, db.begin():
        for item in db.scalars(select(FileAsset).where(FileAsset.org_id.in_(org_ids))):
            object_storage().remove_object(item.bucket, item.object_key)
        session_ids = select(AuthSession.id).where(AuthSession.org_id.in_(org_ids))
        db.execute(delete(RefreshToken).where(RefreshToken.session_id.in_(session_ids)))
        db.execute(update(Organization).where(Organization.id.in_(org_ids)).values(memory_summary_model_id=None, memory_embedding_model_id=None))
        for model in reversed(EVALUATION_TABLES):
            db.execute(delete(model).where(model.org_id.in_(org_ids)))
        db.execute(update(Agent).where(Agent.org_id.in_(org_ids)).values(published_release_id=None))
        db.execute(update(Skill).where(Skill.org_id.in_(org_ids)).values(active_release_id=None))
        for model in [ConnectorJob, ConnectorNode, ConnectorBinding, WorkspaceImportItem, WorkspaceImportBatch, WorkspaceEntry,
                      WritingExport, WritingNodeRun, WritingEvidence, WritingSource, WritingDocumentVersion,
                      TaskEvent, TaskAction, TaskJob, TaskRun, CapabilityLibrary, AgentArtifact, AgentEvent, AgentStep, AgentJob, AgentRun,
                      WritingProject, AcademicTemplateVersion, AcademicTemplate,
                      DocumentCap, KnowledgeGrant, AccessGroupMember, AccessGroup,
                      KnowledgeJob, KnowledgeChunk, KnowledgeDocument,
                      MemorySource, MemoryItem, MemoryJob, ConversationMemory, MemoryPreferences, MessageAttachment, Message, FileAsset, KnowledgeBase, Conversation, ProjectWorkspace, AgentSkill, ExpertRelease, Agent, SkillRelease, Skill, CapabilityPackage, ModelConfig, AuditLog, LoginLog, RequestLog, AuthSession, MembershipRole, RolePermission, Membership, Role]:
            db.execute(delete(model).where(model.org_id.in_(org_ids)))
        db.execute(delete(Organization).where(Organization.id.in_(org_ids)))
        db.execute(delete(User).where(User.id.in_(user_ids)))
