# 验证组织模型配置的密钥保护、默认项约束，以及修改密码后的会话撤销。
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_org
from app.core.secrets import decrypt_api_key
from app.core.security import access_token, verify_password
from app.main import app
from app.models.entities import AuditLog, AuthSession, ModelConfig, User


# 构造模型管理输入的基础字段，测试按场景覆盖差异参数。
def model_body(**overrides):
    return {"name": "项目对话模型", "model_type": "chat", "base_url": "http://127.0.0.1:8000/v1/",
            "model_name": "test-chat", "is_enabled": True, "is_default": True, **overrides}


# 验证模型密钥加密保存、响应不回显及组织配置隔离。
def test_model_configuration_secret_storage_and_org_scope(environment, owner_engine):
    admin = environment.client("one_admin")
    other_org = environment.client("two_admin")
    member = environment.client("one_member")
    secret = "sk-integration-" + uuid4().hex
    assert member.get("/api/v1/model-configs").status_code == 403
    assert member.post("/api/v1/model-configs", json=model_body()).status_code == 403
    response = admin.post("/api/v1/model-configs", json=model_body(api_key=secret))
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["has_api_key"] is True and row["base_url"].endswith("/v1")
    assert secret not in response.text and "api_key_encrypted" not in response.text
    record_id = UUID(row["id"])
    duplicate = admin.post("/api/v1/model-configs", json=model_body())
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "MODEL_NAME_EXISTS"
    with Session(owner_engine) as db:
        record = db.get(ModelConfig, record_id)
        ciphertext = record.api_key_encrypted
        assert ciphertext != secret and decrypt_api_key(ciphertext, record.org_id, record.id) == secret
        with pytest.raises(ValueError):
            decrypt_api_key(ciphertext, environment.accounts["two_admin"].org_id, record.id)
    with SessionFactory() as db:
        set_org(db, environment.accounts["two_admin"].org_id)
        assert db.get(ModelConfig, record_id) is None
    assert other_org.get("/api/v1/model-configs").json()["items"] == []
    assert other_org.patch(f"/api/v1/model-configs/{record_id}", json=model_body()).status_code == 404
    assert other_org.delete(f"/api/v1/model-configs/{record_id}").status_code == 404
    updated = admin.patch(f"/api/v1/model-configs/{record_id}", json=model_body(api_key=None, model_name="updated-chat"))
    assert updated.status_code == 200 and updated.json()["has_api_key"] is True
    with Session(owner_engine) as db:
        assert db.get(ModelConfig, record_id).api_key_encrypted == ciphertext
    assert admin.patch(f"/api/v1/model-configs/{record_id}", json=model_body(clear_api_key=True)).status_code == 200
    with Session(owner_engine) as db:
        assert db.get(ModelConfig, record_id).api_key_encrypted is None
    logs = admin.get("/api/v1/logs/audit").json()["items"]
    assert any(item["action"] == "model_config.create" for item in logs)
    assert secret not in json.dumps(logs)
    assert admin.delete(f"/api/v1/model-configs/{record_id}").status_code == 200
    assert admin.get("/api/v1/model-configs").json()["items"] == []


# 验证并发设置默认模型时，每个组织和用途仍只有一个默认配置。
def test_model_defaults_are_unique_per_type_under_concurrent_writes(environment, owner_engine):
    clients = [environment.client("one_admin"), environment.client("one_admin")]
    # 经真实业务接口提交本场景运行，保留请求幂等和归属检查。
    def create(index):
        return clients[index].post("/api/v1/model-configs", json=model_body(name=f"模型 {index}"))
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(create, [0, 1]))
    assert all(result.status_code == 201 for result in responses)
    admin = clients[0]
    rows = admin.get("/api/v1/model-configs").json()["items"]
    assert len(rows) == 2 and sum(row["is_default"] for row in rows) == 1
    assert admin.post("/api/v1/model-configs", json=model_body(name="向量模型", model_type="embedding")).status_code == 201
    rows = admin.get("/api/v1/model-configs").json()["items"]
    assert sum(row["is_default"] for row in rows) == 2
    non_default = next(row for row in rows if row["model_type"] == "chat" and not row["is_default"])
    with Session(owner_engine) as db:
        with pytest.raises(IntegrityError):
            db.execute(update(ModelConfig).where(ModelConfig.id == UUID(non_default["id"])).values(is_default=True))
        db.rollback()


# 验证模型地址拒绝内嵌凭据、查询秘密及不支持的协议。
@pytest.mark.parametrize("url", ["file:///tmp/model", "https://name:secret@example.com/v1", "https://example.com/v1?api_key=secret", "http://example.com:invalid/v1", "http://exa mple.com/v1"])
def test_model_service_urls_reject_embedded_secrets_and_invalid_protocols(environment, url):
    client = environment.client("one_admin")
    assert client.post("/api/v1/model-configs", json=model_body(base_url=url)).status_code == 422
    assert client.get("/api/v1/model-configs").json()["items"] == []


# 验证缺少加密密钥时保存失败，不能退回明文凭据。
def test_missing_encryption_key_never_falls_back_to_plaintext(environment, monkeypatch):
    client = environment.client("one_admin")
    monkeypatch.setattr(get_settings(), "model_encryption_key", SecretStr(""))
    secret = "synthetic-sensitive-test-key"
    response = client.post("/api/v1/model-configs", json=model_body(api_key=secret))
    assert response.status_code == 503 and secret not in response.text
    assert client.get("/api/v1/model-configs").json()["items"] == []


# 验证改密校验旧密码，并使该账号所有既有登录会话失效。
def test_password_change_verifies_current_password_and_revokes_all_sessions(environment, owner_engine, password):
    first = environment.client("one_member")
    second = environment.client("one_member")
    account = environment.accounts["one_member"]
    replacement = "Changed-" + uuid4().hex
    assert first.post("/api/v1/auth/change-password", json={"current_password": "wrong", "new_password": replacement}).status_code == 400
    assert first.post("/api/v1/auth/change-password", json={"current_password": password, "new_password": "short"}).status_code == 422
    assert first.post("/api/v1/auth/change-password", json={"current_password": password, "new_password": password}).status_code == 422
    assert first.get("/api/v1/auth/me").status_code == 200
    response = first.post("/api/v1/auth/change-password", json={"current_password": password, "new_password": replacement})
    assert response.status_code == 200 and response.json()["reauthentication_required"] is True
    assert first.cookies.get("hg_refresh") is None
    assert first.get("/api/v1/auth/me").status_code == 401
    assert second.get("/api/v1/auth/me").status_code == 401
    assert second.post("/api/v1/auth/refresh").status_code == 401
    with TestClient(app, headers={"Origin": "http://127.0.0.1:15173"}) as client:
        base = {"username": account.username, "org_slug": account.org_slug}
        assert client.post("/api/v1/auth/login", json={**base, "password": password}).status_code == 401
        assert client.post("/api/v1/auth/login", json={**base, "password": replacement}).status_code == 200
    with Session(owner_engine) as db:
        user = db.get(User, account.user_id)
        assert user.auth_version == 2 and verify_password(replacement, user.password_hash)
        logs = list(db.scalars(select(AuditLog).where(AuditLog.org_id == account.org_id)))
        assert any(row.action == "account.password_change" for row in logs)
        assert replacement not in json.dumps([row.details for row in logs])
        # 模拟密码变更提交后才插入的旧凭据会话：凭据版本仍需将其拒绝。
        late = AuthSession(user_id=user.id, org_id=account.org_id, user_auth_version=1,
                           expires_at=datetime.now(UTC) + timedelta(hours=1))
        db.add(late); db.commit()
        token = access_token(user.id, late.id, account.org_id)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        assert client.get("/api/v1/auth/me").status_code == 401
