# 管理组织模型配置和默认模型，提供连接测试及测试进度的流式接口。
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask

from app.api.deps import CTX, DB, require
from app.core.config import get_settings
from app.core.db import set_org
from app.core.errors import fail
from app.core.secrets import SecretConfigurationError, decrypt_api_key, encrypt_api_key
from app.integrations.models import ModelCallError, ModelConnection, test_connection
from app.models.entities import Conversation, ModelConfig, Organization
from app.schemas import ModelConfigIn
from app.services import definition_catalog, integration_access
from app.services.audit import audit
from app.services.authorization import fresh_actor
from app.services.model_tests import acquire_test, release_test, test_events

router = APIRouter(prefix="/model-configs", tags=["模型配置"])


class ModelEdit(ModelConfigIn):
    reapprove_feishu_revision: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


def feishu_scope(db, ctx):
    policy = integration_access.policy_row(db, ctx.org_id, 'feishu')
    if not policy or not policy.enabled:
        return None, None
    from app.integrations import work_apps
    return policy, work_apps.services().get('feishu')


# 输出模型配置的可展示字段及是否已配置密钥，永不回显密钥明文或密文。
def config_dict(item: ModelConfig):
    return {"id": item.id, "name": item.name, "model_type": item.model_type,
            "provider": item.provider, "temperature": item.temperature, "max_tokens": item.max_tokens,
            'context_window_tokens': item.context_window_tokens,
            "base_url": item.base_url, "model_name": item.model_name,
            "has_api_key": bool(item.api_key_encrypted), "is_enabled": item.is_enabled,
            "is_default": item.is_default, "created_at": item.created_at, "updated_at": item.updated_at}


# 锁定组织记录以串行维护默认模型，避免并发提交产生竞争。
def lock_configs(db, ctx):
    db.execute(text("select pg_advisory_xact_lock(hashtext(:scope))"), {"scope": f"model-config:{ctx.org_id}"})


# 按当前组织查找模型配置，必要时加锁供更新或删除使用。
def own_config(db, ctx, config_id):
    item = db.scalar(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
        ModelConfig.id == config_id).with_for_update())
    if not item:
        fail(404, "NOT_FOUND", "模型配置不存在")
    return item


# 应用经验证的连接参数并处理密钥保留、替换或清除，维护默认模型唯一性。
def apply_config(db, ctx, body, item):
    if db.scalar(select(ModelConfig.id).where(ModelConfig.org_id == ctx.org_id,
            ModelConfig.name == body.name, ModelConfig.id != item.id)):
        fail(409, "MODEL_NAME_EXISTS", "配置名称已存在，请使用其他名称")
    key = body.api_key.get_secret_value().strip() if body.api_key else ""
    if key:
        try:
            item.api_key_encrypted = encrypt_api_key(key, ctx.org_id, item.id)
        except SecretConfigurationError:
            fail(503, "MODEL_SECRET_NOT_CONFIGURED", "模型密钥加密未配置，请联系管理员")
    elif body.clear_api_key:
        item.api_key_encrypted = None
    if body.is_default:
        # 先解除其他默认模型，再更新当前行，避免唯一索引在中途被触发。
        db.execute(update(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
            ModelConfig.model_type == body.model_type, ModelConfig.id != item.id,
            ModelConfig.is_default.is_(True)).values(is_default=False))
    for field in ("name", "model_type", "provider", "base_url", "model_name", "temperature", "max_tokens", 'context_window_tokens', "is_enabled", "is_default"):
        setattr(item, field, getattr(body, field))


# 选取可写入审计的模型参数，排除服务凭据及敏感正文。
def audit_fields(body):
    return {"name": body.name, "model_type": body.model_type, "provider": body.provider, "model_name": body.model_name,
            "is_enabled": body.is_enabled, "is_default": body.is_default,
            "key_changed": bool(body.clear_api_key or (body.api_key and body.api_key.get_secret_value().strip()))}


# 按管理权限查询组织模型，可按模型用途和分页条件筛选。
@router.get("")
def list_configs(db: DB, ctx: CTX):
    require(ctx, "models:manage")
    rows = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id).order_by(
        ModelConfig.model_type, ModelConfig.is_default.desc(), ModelConfig.created_at))
    policy, service = None, None
    if ({'agents:manage', 'skills:manage', 'agents:use'}.issubset(ctx.permissions)
            and definition_catalog.is_admin(db, ctx.org_id, ctx.member.id)):
        policy, service = feishu_scope(db, ctx)
    items = []
    for item in rows:
        entry = config_dict(item)
        if renewal := integration_access.feishu_model_renewal(policy, service, item):
            entry['feishu_renewal'] = renewal
        items.append(entry)
    return {"items": items, "testing_available": True, "providers": ["ollama", "api"],
            "test_timeout_seconds": get_settings().model_request_timeout_seconds}


# 创建组织内模型配置，加密密钥并在同一事务写入安全审计。
@router.post("", status_code=201)
def create_config(body: ModelConfigIn, request: Request, db: DB, ctx: CTX):
    require(ctx, "models:manage")
    lock_configs(db, ctx)
    item = ModelConfig(id=uuid4(), org_id=ctx.org_id)
    apply_config(db, ctx, body, item)
    db.add(item)
    db.flush()
    audit(db, ctx, request, "model_config.create", "model_config", item.id, audit_fields(body))
    return config_dict(item)


# 锁定配置后应用修改和默认状态，保留历史运行引用。
@router.patch("/{config_id}")
def update_config(config_id: UUID, body: ModelEdit, request: Request, db: DB, ctx: CTX):
    require(ctx, "models:manage")
    if body.reapprove_feishu_revision:
        ctx = fresh_actor(db, ctx, 'models:manage')
        require(ctx, 'agents:use')
        for kind in ('agents', 'skills'):
            definition_catalog.require_admin(db, ctx, kind)
    lock_configs(db, ctx)
    item = own_config(db, ctx, config_id)
    if body.reapprove_feishu_revision:
        policy, service = feishu_scope(db, ctx)
        renewal = integration_access.feishu_model_renewal(policy, service, item)
        if not renewal or renewal['revision'] != body.reapprove_feishu_revision:
            fail(409, 'INTEGRATION_CHANGED', '模型或飞书开放范围已变化，请刷新并重新核对')
        if (not body.api_key or not body.api_key.get_secret_value().strip() or not body.is_enabled
                or (item.provider, item.model_type, item.base_url, item.model_name)
                != (body.provider, body.model_type, body.base_url, body.model_name)):
            fail(422, 'INTEGRATION_SCOPE', '仅可在更换同一模型的密钥时确认原飞书范围')
    apply_config(db, ctx, body, item)
    db.flush()
    if body.reapprove_feishu_revision:
        # 只更新此目标的模型版本。服务版本、个人连接、其他模型和历史任务都保持原样。
        policy.models = {**policy.models, str(item.id): integration_access.model_revision(item)}
        audit(db, ctx, request, 'integration.model_reapproved', 'integration', 'feishu', {
            'model_id': str(item.id), 'same_endpoint': True, 'connection_preserved': True,
            'actions_count': len(policy.actions),
        })
    audit(db, ctx, request, "model_config.update", "model_config", item.id, audit_fields(body))
    return config_dict(item)


# 在组织锁下为对应模型用途设置唯一默认项，禁止停用项成为默认。
@router.post("/{config_id}/default")
def set_default(config_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "models:manage")
    lock_configs(db, ctx)
    item = own_config(db, ctx, config_id)
    if not item.is_enabled:
        fail(409, "MODEL_DISABLED", "请先启用模型再设为默认")
    db.execute(update(ModelConfig).where(ModelConfig.org_id == ctx.org_id,
        ModelConfig.model_type == item.model_type, ModelConfig.id != item.id,
        ModelConfig.is_default.is_(True)).values(is_default=False))
    item.is_default = True
    db.flush()
    audit(db, ctx, request, "model_config.default", "model_config", item.id, {"model_type": item.model_type})
    return config_dict(item)


# 从已保存配置构造本次测试连接，服务端解密密钥，不依赖前端传回秘密。
def test_connection_for(db, ctx, config_id):
    require(ctx, "models:manage")
    item = db.scalar(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.id == config_id))
    if not item:
        fail(404, "NOT_FOUND", "模型配置不存在")
    if not item.is_enabled:
        fail(409, "MODEL_DISABLED", "请先启用模型再测试")
    try:
        key = decrypt_api_key(item.api_key_encrypted, item.org_id, item.id) if item.api_key_encrypted else ""
    except ValueError:
        fail(503, "MODEL_SECRET_UNAVAILABLE", "已保存的模型密钥无法读取，请检查加密配置或重新保存 API Key")
    return ModelConnection(provider=item.provider, model_type=item.model_type, base_url=item.base_url,
        model_name=item.model_name, temperature=item.temperature, max_tokens=item.max_tokens, api_key=key,
        context_window_tokens=item.context_window_tokens)


# 为指定模型建立受租约限制的真实测试流，客户端取消时释放资源。
@router.post("/{config_id}/test-stream")
def test_config_stream(config_id: UUID, request: Request, db: DB, ctx: CTX):
    connection = test_connection_for(db, ctx, config_id)
    if connection.model_type != "chat":
        fail(422, "MODEL_STREAM_UNSUPPORTED", "此测试流仅用于对话模型")
    org_id, actor_id = ctx.org_id, ctx.user.id
    db.commit()
    lease = acquire_test(org_id, config_id)
    return StreamingResponse(test_events(connection, org_id, actor_id, request.state.request_id, config_id, lease),
        media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        background=BackgroundTask(release_test, lease))  # 包括客户端在首帧之前关闭的情况；释放操作校验租约所有权。


# 执行非流式连通或生成测试，并记录经过脱敏的结果和耗时。
@router.post("/{config_id}/test")
def test_config(config_id: UUID, request: Request, db: DB, ctx: CTX):
    connection = test_connection_for(db, ctx, config_id)
    org_id, model_type, provider = ctx.org_id, connection.model_type, connection.provider
    # 外部推理期间释放数据库连接；不持有配置行锁或组织锁。
    db.commit()
    lease = acquire_test(org_id, config_id)
    try:
        result = test_connection(connection)
    except ModelCallError as error:
        set_org(db, org_id)
        audit(db, ctx, request, "model_config.test", "model_config", config_id,
              {"success": False, "provider": provider, "model_type": model_type, "error_code": error.code})
        db.commit()  # 上游失败也保留审计记录，正文和密钥均不记录。
        fail(error.status, error.code, error.message)
    finally:
        release_test(lease)
    set_org(db, org_id)
    audit(db, ctx, request, "model_config.test", "model_config", config_id,
          {"success": True, "provider": provider, "model_type": model_type, "latency_ms": result["latency_ms"],
           **({"diagnostics": result["diagnostics"]} if result.get("diagnostics") else {})})
    return result


# 解除允许清除的会话和组织配置引用后删除模型，保留必要历史约束。
@router.delete("/{config_id}")
def delete_config(config_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "models:manage")
    lock_configs(db, ctx)
    item = own_config(db, ctx, config_id)
    audit(db, ctx, request, "model_config.delete", "model_config", item.id, {"name": item.name})
    # 清除会话选择，保留个人会话及消息。
    db.execute(update(Conversation).where(Conversation.org_id == ctx.org_id,
        Conversation.model_config_id == config_id).values(model_config_id=None))
    db.execute(update(Organization).where(Organization.id == ctx.org_id, Organization.memory_summary_model_id == config_id).values(memory_summary_model_id=None))
    db.execute(update(Organization).where(Organization.id == ctx.org_id, Organization.memory_embedding_model_id == config_id).values(memory_embedding_model_id=None))
    try:
        db.execute(delete(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.id == config_id))
    except IntegrityError:
        fail(409, 'MODEL_IN_USE', '模型仍被知识库等业务配置使用，请先更换相关配置，或停用模型')
    return {"ok": True}
