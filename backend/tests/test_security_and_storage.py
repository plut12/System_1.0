# 验证权限缓存、会话隐私、跨组织数据隔离和凭据刷新等安全与存储约束。
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_org
from app.integrations.cache import cache
from app.integrations.storage import object_storage
from app.models.entities import Conversation, MembershipRole
from tests.authorization_helpers import member_body, create_body


# 验证角色权限与私有会话归属同时限制业务访问。
def test_permissions_and_private_conversations(environment):
    member = environment.client("one_member")
    admin = environment.client("one_admin")
    other_org = environment.client("two_admin")
    auditor = environment.client("one_auditor")
    assert member.get("/api/v1/admin/users").status_code == 403
    assert member.get("/api/v1/stats/overview").status_code == 403
    assert auditor.get("/api/v1/logs/audit").status_code == 200
    assert auditor.post("/api/v1/conversations", json={"title": "无权限"}).status_code == 403
    response = member.post("/api/v1/conversations", json={"title": "个人项目记录"})
    assert response.status_code == 201
    conversation_id = response.json()["id"]
    for client in [admin, other_org]:
        assert client.get(f"/api/v1/conversations/{conversation_id}/messages").status_code == 404
    assert member.post(f"/api/v1/conversations/{conversation_id}/messages", json={"content": "私有内容"}).status_code == 201
    assert member.get(f"/api/v1/conversations/{conversation_id}/messages").json()["items"][0]["content"] == "私有内容"
    assert member.post(f"/api/v1/conversations/{conversation_id}/runs", json={"client_request_id": str(uuid.uuid4()), "content": "你好"}).status_code == 409
    assert member.post(f"/api/v1/conversations/{conversation_id}/messages", json={"content": "  "}).status_code == 422


# 验证受限数据库连接的组织 RLS 和跨组织外键都真实生效。
def test_database_rls_and_cross_organization_foreign_keys(environment, owner_engine):
    client = environment.client("one_member")
    result = client.post("/api/v1/conversations", json={"title": "RLS verification"}).json()
    with SessionFactory() as db:
        assert db.execute(text("select rolsuper, rolbypassrls from pg_roles where rolname=current_user")).one() == (False, False)
        assert db.get(Conversation, uuid.UUID(result["id"])) is None
        set_org(db, environment.accounts["two_admin"].org_id)
        assert db.get(Conversation, uuid.UUID(result["id"])) is None
        db.rollback()
        set_org(db, environment.accounts["one_member"].org_id)
        assert db.get(Conversation, uuid.UUID(result["id"])) is not None
    with Session(owner_engine) as db:
        db.add(MembershipRole(org_id=environment.accounts["one_admin"].org_id,
               membership_id=environment.accounts["one_member"].member_id,
               role_id=environment.accounts["two_admin"].role_id))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    with SessionFactory() as db:
        with pytest.raises(ProgrammingError):
            db.execute(text("delete from audit_logs"))
        db.rollback()


# 验证成员角色修改递增授权版本，使已有权限缓存立即失效。
def test_role_change_invalidates_cached_authorization(environment):
    admin = environment.client("one_admin")
    member = environment.client("one_member")
    assert member.get("/api/v1/files").status_code == 200
    account = environment.accounts["one_member"]
    changed = admin.patch(f"/api/v1/admin/users/{account.member_id}", json=member_body(admin,
        account.member_id, [account.roles['auditor'].id], display_name='测试审计员'))
    assert changed.status_code == 200
    assert member.get("/api/v1/files").status_code == 403
    assert member.get("/api/v1/logs/audit").status_code == 200
    assert list(cache.scan_iter(f"hg:v1:perms:{account.member_id}:*"))
    own_admin = environment.accounts["one_admin"]
    result = admin.patch(f"/api/v1/admin/users/{own_admin.member_id}", json=member_body(admin,
        own_admin.member_id, [own_admin.role_id], display_name='管理员', is_active=False))
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "LAST_ADMIN"


# 验证刷新令牌重放撤销会话，退出后旧访问令牌立即失效。
def test_refresh_replay_revokes_session_and_logout_is_immediate(environment):
    client = environment.client("one_member")
    original = client.cookies["hg_refresh"]
    response = client.post("/api/v1/auth/refresh")
    assert response.status_code == 200
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    client.cookies.set("hg_refresh", original, domain="testserver.local", path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").json()["error"]["code"] == "REFRESH_REUSED"
    assert client.get("/api/v1/auth/me").status_code == 401
    other = environment.client("two_member")
    assert other.post("/api/v1/auth/logout").status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 401


# 验证私有 MinIO 文件真实上传下载，文件权限阻止越权访问。
def test_minio_roundtrip_and_authorization(environment):
    member = environment.client("one_member")
    unrelated = environment.client("one_auditor")
    other_org = environment.client("two_admin")
    payload = "海工资料：真实对象存储测试。".encode()
    response = member.post("/api/v1/files", files={"file": ("项目记录.txt", payload, "text/plain")})
    assert response.status_code == 201, response.text
    file_id = response.json()["id"]
    downloaded = member.get(f"/api/v1/files/{file_id}/download")
    assert downloaded.status_code == 200 and downloaded.content == payload
    assert "attachment" in downloaded.headers["content-disposition"]
    assert other_org.get(f"/api/v1/files/{file_id}/download").status_code == 404
    assert unrelated.get(f"/api/v1/files/{file_id}/download").status_code == 403
    assert member.post("/api/v1/files", files={"file": ("unsafe.html", b"<script/>", "text/html")}).status_code == 422
    assert member.delete(f"/api/v1/files/{file_id}").status_code == 200
    assert member.get(f"/api/v1/files/{file_id}/download").status_code == 404
    # 应用凭证无法读取 Milvus 的内部桶。
    from minio.error import S3Error
    with pytest.raises(S3Error) as denied:
        object_storage().bucket_exists("haigong-milvus")
    assert denied.value.code == "AccessDenied"


# 验证业务审计、HTTP 日志和统计来自真实持久记录。
def test_audit_request_logs_and_actual_stats(environment):
    admin = environment.client("one_admin")
    conversation = admin.post("/api/v1/conversations", json={"title": "记录审计"})
    assert conversation.status_code == 201
    logs = admin.get("/api/v1/logs/audit").json()["items"]
    assert any(row["action"] == "conversation.create" for row in logs)
    requests = admin.get("/api/v1/logs/request").json()["items"]
    assert all("password" not in str(row).lower() and "Bearer" not in str(row) for row in requests)
    stats = admin.get("/api/v1/stats/overview").json()
    assert stats["conversations"] == 1 and stats["users"] == 3 and stats["requests_7d"] >= 3
    assert sum(day["requests"] for day in stats["trend"]) == stats["requests_7d"]
    assert admin.get("/api/v1/logs/request?page_size=101").status_code == 422
    assert admin.post("/api/v1/auth/refresh", headers={"Origin": "https://untrusted.example"}).status_code == 403


# 验证向量检索强制组织及已授权知识库过滤。
def test_vector_store_filters_organizations_and_knowledge_bases():
    from app.integrations.vector import MilvusVectorStore
    store = MilvusVectorStore("test-" + uuid.uuid4().hex, 8)
    org_one, org_two, kb_one, kb_two = [uuid.uuid4() for _ in range(4)]
    try:
        store.ensure_collection()
        for org, kb in [(org_one, kb_one), (org_two, kb_two)]:
            store.upsert(org, kb, [{"chunk_id": uuid.uuid4(), "document_id": uuid.uuid4(),
                "document_version": 1, "embedding": [1.0] + [0.0] * 7}])
        result = store.search(org_one, [kb_one, kb_two], [1.0] + [0.0] * 7)
        assert len(result) == 1 and result[0]["entity"]["kb_id"] == str(kb_one)
        assert store.search(org_one, [], [1.0] + [0.0] * 7) == []
    finally:
        if store.client.has_collection(store.collection):
            store.client.drop_collection(store.collection)
        store.close()


# 验证委派管理员不能升级到自身没有的权限，角色编辑后缓存失效。
def test_delegated_admin_cannot_escalate_and_role_edits_refresh_cache(environment, password):
    admin = environment.client("one_admin")
    delegated = environment.client("one_member")
    response = admin.post("/api/v1/admin/roles", json={"code": "limited_manager", "name": "有限管理员",
        "permissions": ["users:manage", "roles:manage", "chat:use"]})
    assert response.status_code == 201
    role_id = response.json()["id"]
    member = environment.accounts["one_member"]
    assert admin.patch(f"/api/v1/admin/users/{member.member_id}", json=member_body(admin,
        member.member_id, [role_id], display_name='有限管理员')).status_code == 200
    assert delegated.get("/api/v1/files").status_code == 403
    assert delegated.post("/api/v1/admin/roles", json={"code": "elevated", "name": "不应允许", "permissions": ["files:read"]}).status_code == 403
    assert delegated.patch(f"/api/v1/admin/users/{member.member_id}", json=member_body(admin,
        member.member_id, [member.roles['admin'].id], display_name='越权')).status_code == 403
    admin_member = environment.accounts["one_admin"]
    assert delegated.patch(f"/api/v1/admin/users/{admin_member.member_id}", json=member_body(admin,
        admin_member.member_id, [role_id], display_name='不应被修改', is_active=False)).status_code == 403
    assert admin.patch(f"/api/v1/admin/roles/{role_id}", json={"code": "limited_manager", "name": "有限管理员",
        "permissions": ["users:manage", "roles:manage", "chat:use", "files:read"], 'expected_revision': 1}).status_code == 200
    assert delegated.get("/api/v1/files").status_code == 200
    assert admin.patch(f"/api/v1/admin/users/{member.member_id}", json=member_body(admin,
        member.member_id, [role_id], display_name='停用成员', is_active=False)).status_code == 200
    assert delegated.get("/api/v1/auth/me").status_code == 401
    # 账号创建走实际 API，不依赖测试夹具直接写入的初始化路径。
    username = "test_created_" + uuid.uuid4().hex[:12]
    created = admin.post("/api/v1/admin/users", json=create_body(admin, [member.roles['member'].id],
        username=username, display_name='新建账号验证', password=password))
    assert created.status_code == 201, created.text
    environment.cleanup_user_ids.append(uuid.UUID(created.json()["user_id"]))
    assert created.json()["roles"][0]["code"] == "member"
    duplicate = admin.post("/api/v1/admin/users", json=create_body(admin, [member.roles['member'].id],
        username=username, display_name='重复账号', password=password))
    assert duplicate.status_code == 409
