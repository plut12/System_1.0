# 在数据库迁移后初始化组织、角色和内置能力，并配置对象存储与向量服务。
"""显式初始化：迁移后执行；无公开注册与默认密码。"""
import json
import tempfile
from pathlib import Path

import urllib3
from minio import Minio, MinioAdmin
from minio.credentials import StaticProvider
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.entities import Membership, MembershipRole, Organization, Permission, Role, RolePermission, User
from app.services.definition_catalog import seed_definitions
from app.modules.academic.seeding import seed_academic

PERMISSIONS = [
    ('evaluations:read', '查看自己的专家评测与证据', '专家评测'),
    ('evaluations:run', '执行和取消自己的专家评测', '专家评测'),
    ('evaluations:manage_datasets', '发布自己的评测题库版本', '专家评测'),
    ('evaluations:review', '复核自己的评测试次', '专家评测'),
    ('evaluations:manage_baselines', '批准自己的评测基线', '专家评测'),
    ('execution:full_access', '选择授权范围内完全访问', '智能体'),
    ('execution:sandbox_run', '执行组织已启用的隔离计算', '智能体'),
    ('rag:share', '管理获授权知识库共享', '知识库'),
    ('groups:manage', '管理项目组与成员', '知识库'),
    ('rag:govern', '知识资产治理', '知识库'),
    ('rag:read', '使用授权知识库', '知识库'),
    ('rag:write', '管理自己的知识库', '知识库'),
    ('agents:manage', '管理智能体定义与显示开关', '智能体'),
    ('skills:manage', '管理 Skill 定义与显示开关', '智能体'),
    ('skills:use', '查看和使用组织 Skill', '智能体'),
    ('agents:use', '使用自己的智能体任务', '智能体'),
    ("chat:use", "使用个人会话", "会话"),
    ('memory:use', '使用自己的长期记忆', '记忆'),
    ('memory:manage_self', '管理自己的记忆', '记忆'),
    ("files:read", "查看和下载文件", "文件"),
    ("files:write", "上传和删除自己的文件", "文件"),
    ("files:read_all", "查看组织全部文件", "文件"),
    ("users:manage", "管理组织成员", "管理"),
    ("roles:manage", "管理角色与权限", "管理"),
    ("logs:read", "查看组织日志", "运维"),
    ("stats:read", "查看组织统计", "运维"),
    ("system:read", "查看依赖状态", "运维"),
    ("models:manage", "管理组织模型配置", "模型"),
]
BUILTIN = {
    "admin": ("组织管理员", [p[0] for p in PERMISSIONS]),
    "member": ("普通成员", ["chat:use", 'agents:use', 'skills:use', 'memory:use', 'memory:manage_self', "files:read", "files:write", 'rag:read', 'rag:write', 'rag:share']),
    "auditor": ("审计员", ["logs:read", "stats:read", "system:read"]),
}


# 幂等补齐组织、权限、内置角色、管理员和能力定义；已有账号密码不会被重置。
def database():
    s = get_settings()
    if not s.bootstrap_admin_username.strip() or s.bootstrap_admin_username.strip() == "CHANGE_ME":
        raise RuntimeError("请在本机配置 BOOTSTRAP_ADMIN_USERNAME，或在首次部署时运行 scripts/init_env.py")
    if not s.migration_database_url or len(s.bootstrap_admin_password) < 12:
        raise ValueError("初始化需要单独的迁移连接和至少 12 位管理员密码")
    engine = create_engine(s.migration_database_url, hide_parameters=True)
    if s.agent_worker_database_url:
        from psycopg import sql
        agent_url = make_url(s.agent_worker_database_url)
        if agent_url.username != 'haigong_agent_dispatcher' or not agent_url.password:
            raise ValueError('Agent 队列需要独立 dispatcher 账号')
        with engine.begin() as connection:
            connection.connection.driver_connection.execute(sql.SQL('ALTER ROLE haigong_agent_dispatcher PASSWORD {}').format(sql.Literal(agent_url.password)))
    if s.memory_worker_database_url:
        from psycopg import sql
        worker_url = make_url(s.memory_worker_database_url)
        if worker_url.username != 'haigong_memory_dispatcher' or not worker_url.password:
            raise ValueError('记忆队列需要独立的 dispatcher 账号和密码')
        try:
            with engine.begin() as connection:
                connection.connection.driver_connection.execute(sql.SQL('ALTER ROLE haigong_memory_dispatcher PASSWORD {}').format(sql.Literal(worker_url.password)))
        except Exception:
            raise RuntimeError('记忆队列账号初始化失败，请先完成数据库迁移') from None
    with Session(engine) as db, db.begin():
        org = db.scalar(select(Organization).where(Organization.slug == "haigong"))
        if not org:
            org = Organization(slug="haigong", name="海工项目组")
            db.add(org)
            db.flush()
        for code, name, module in PERMISSIONS:
            if not db.get(Permission, code):
                db.add(Permission(code=code, name=name, module=module))
        db.flush()
        role_map = {}
        for code, (name, permissions) in BUILTIN.items():
            role = db.scalar(select(Role).where(Role.org_id == org.id, Role.code == code))
            if not role:
                role = Role(org_id=org.id, code=code, name=name, is_builtin=True)
                db.add(role)
                db.flush()
                db.add_all([RolePermission(org_id=org.id, role_id=role.id, permission_code=p) for p in permissions])
            role_map[code] = role
        user = db.scalar(select(User).where(User.username == s.bootstrap_admin_username))
        if not user:
            user = User(username=s.bootstrap_admin_username, display_name="工作台管理员",
                        password_hash=hash_password(s.bootstrap_admin_password))
            db.add(user)
            db.flush()
            member = Membership(org_id=org.id, user_id=user.id)
            db.add(member)
            db.flush()
            db.add(MembershipRole(org_id=org.id, membership_id=member.id, role_id=role_map["admin"].id))
        seed_definitions(db, org.id)
        seed_academic(db, org.id)
    engine.dispose()
    print("Database bootstrap complete; existing accounts unchanged.")


# 幂等建立私有文件桶及受限业务存储账号，避免 API 使用根存储权限。
def storage():
    s = get_settings()
    http = urllib3.PoolManager(timeout=urllib3.Timeout(connect=3, read=10), retries=False)
    client = Minio(s.minio_endpoint, access_key=s.minio_root_user, secret_key=s.minio_root_password,
                   secure=s.minio_secure, http_client=http)
    if not client.bucket_exists(s.minio_bucket):
        client.make_bucket(s.minio_bucket)
    admin = MinioAdmin(endpoint=s.minio_endpoint, credentials=StaticProvider(s.minio_root_user, s.minio_root_password),
                       secure=s.minio_secure, http_client=http)
    policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["s3:GetBucketLocation", "s3:ListBucket"], "Resource": [f"arn:aws:s3:::{s.minio_bucket}"]},
        {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": [f"arn:aws:s3:::{s.minio_bucket}/*"]}]}
    with tempfile.TemporaryDirectory(prefix="haigong-policy-") as directory:
        path = Path(directory) / "policy.json"
        path.write_text(json.dumps(policy), encoding="utf-8")
        admin.policy_add("haigong-files-only", str(path))
    admin.user_add(s.minio_access_key, s.minio_secret_key)
    admin.policy_set("haigong-files-only", user=s.minio_access_key)
    print("Private file bucket and restricted application storage account ready.")


# 初始化 Milvus 认证和基础访问条件；未选择嵌入模型前不提前创建业务集合。
def vector():
    from pymilvus import MilvusClient
    s = get_settings()
    client = None
    try:
        client = MilvusClient(uri=s.milvus_uri, token=s.milvus_token, timeout=5)
        client.list_collections(timeout=5)
    except Exception:
        if client:
            client.close()
        client = MilvusClient(uri=s.milvus_uri, token="root:Milvus", timeout=5)
        password = s.milvus_token.split(":", 1)[1]
        client.update_password(user_name="root", old_password="Milvus", new_password=password, timeout=5)
    finally:
        if client:
            client.close()
    print("Milvus authentication ready; no embedding collection created before model selection.")


if __name__ == "__main__":
    database()
    storage()
    vector()
