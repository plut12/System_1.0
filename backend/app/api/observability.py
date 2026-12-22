# 提供日志查询、使用统计和服务健康状态，供管理后台展示运行情况。
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from sqlalchemy import case, func, select, text

from app.api.deps import CTX, DB, require
from app.core.config import get_settings
from app.core.errors import fail
from app.integrations.cache import cache
from app.integrations.storage import object_storage
from app.models.entities import AuditLog, Conversation, FileAsset, LoginLog, Membership, RequestLog, User

router = APIRouter(tags=["日志与统计"])


# 按日志读取权限、组织和类型分页查询安全日志，不查询私有消息正文。
@router.get("/logs/{kind}")
def list_logs(kind: str, db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    require(ctx, "logs:read")
    model = {"audit": AuditLog, "login": LoginLog, "request": RequestLog}.get(kind)
    if model is None:
        fail(404, "NOT_FOUND", "日志分类不存在")
    query = select(model).where(model.org_id == ctx.org_id)
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(db.scalars(query.order_by(model.created_at.desc()).offset((page - 1) * page_size).limit(page_size)))
    actors = {r.actor_id for r in rows if hasattr(r, "actor_id") and r.actor_id}
    names = dict(db.execute(select(User.id, User.display_name).where(User.id.in_(actors))).all()) if actors else {}
    items = []
    for row in rows:
        item = {"id": row.id, "created_at": row.created_at}
        if kind == "audit":
            item.update(actor=names.get(row.actor_id, "系统"), action=row.action, resource_type=row.resource_type,
                        resource_id=row.resource_id, details=row.details, request_id=row.request_id)
        elif kind == "login":
            item.update(username=row.username, ip=row.ip, success=row.success, reason=row.reason)
        else:
            item.update(actor=names.get(row.actor_id, "匿名"), method=row.method, route=row.route,
                        status_code=row.status_code, duration_ms=row.duration_ms, request_id=row.request_id)
        items.append(item)
    return {"items": items, "total": count, "page": page, "page_size": page_size}


# 聚合本组织用量、请求及业务状态，为统计页提供汇总而非完整业务记录。
@router.get("/stats/overview")
def overview(db: DB, ctx: CTX):
    require(ctx, "stats:read")
    now = datetime.now(UTC)
    local_today = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    since = datetime.combine(local_today - timedelta(days=6), datetime.min.time(), tzinfo=ZoneInfo("Asia/Shanghai"))
    users = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == ctx.org_id, Membership.status == "active"))
    conversations = db.scalar(select(func.count()).select_from(Conversation).where(Conversation.org_id == ctx.org_id, Conversation.archived_at.is_(None)))
    file_count, file_bytes = db.execute(select(func.count(), func.coalesce(func.sum(FileAsset.size_bytes), 0)).where(
        FileAsset.org_id == ctx.org_id, FileAsset.status == "ready")).one()
    requests, errors, avg_ms = db.execute(select(func.count(), func.coalesce(func.sum(case((RequestLog.status_code >= 500, 1), else_=0)), 0),
        func.coalesce(func.avg(RequestLog.duration_ms), 0)).where(RequestLog.org_id == ctx.org_id, RequestLog.created_at >= since)).one()
    # 分组以业务日历时区为准，首尾日也展示明确的日历日期。
    day = func.date(func.timezone("Asia/Shanghai", RequestLog.created_at))
    daily = dict(db.execute(select(day, func.count()).where(RequestLog.org_id == ctx.org_id,
        RequestLog.created_at >= since).group_by(day)).all())
    trend = [{"day": str(local_today - timedelta(days=i)), "requests": daily.get(local_today - timedelta(days=i), 0)} for i in range(6, -1, -1)]
    return {"users": users, "conversations": conversations, "files": file_count, "storage_bytes": file_bytes,
            "requests_7d": requests, "error_rate": round(float(errors / requests * 100), 2) if requests else 0,
            "avg_latency_ms": round(float(avg_ms), 1), "trend": trend, "timezone": "Asia/Shanghai", "as_of": now}


# 在状态查看权限下检测各基础设施，独立报告故障，不向响应泄露连接口令。
@router.get("/system/health")
def system_health(db: DB, ctx: CTX):
    require(ctx, "system:read")
    checks = {}
    checks["postgresql"] = "healthy" if db.execute(text("select 1")).scalar() else "unavailable"
    # 在线程侧探测业务桶是否存在，避免同步 MinIO I/O 阻塞健康检查事件循环。
    for name, check in [("redis", cache.ping), ("minio", lambda: object_storage().bucket_exists(get_settings().minio_bucket))]:
        try:
            checks[name] = "healthy" if check() else "unavailable"
        except Exception:
            checks[name] = "unavailable"
    client = None
    try:
        from pymilvus import MilvusClient
        settings = get_settings()
        client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token, timeout=3)
        client.list_collections(timeout=3)
        checks["milvus"] = "healthy"
    except Exception:
        checks["milvus"] = "unavailable"
    finally:
        if client:
            client.close()
    from app.services.worker_status import EXECUTION_WORKERS, combined_execution_online
    workers = ('memory-worker', *EXECUTION_WORKERS, 'rag-worker', 'evaluation-worker')
    try:
        heartbeats = dict(zip(workers, (bool(value) for value in cache.mget([f'hg:v1:{name}:heartbeat' for name in workers])), strict=True))
    except Exception:
        heartbeats = {name: False for name in workers}
    # 保留旧版汇总状态字段，同时提供各独立队列的状态。
    heartbeats['agent-worker'] = combined_execution_online(heartbeats)
    from app.models.agents import AgentJob
    from app.models.tasks import TaskJob
    from app.models.knowledge import KnowledgeJob
    from app.models.memory import MemoryJob
    from app.models.evaluations import EvaluationJob
    from app.models.entities import ModelConfig
    queues = {}
    now = datetime.now(UTC)
    for name, model in [('manuscript', AgentJob), ('plan', TaskJob), ('knowledge', KnowledgeJob),
                        ('memory', MemoryJob), ('evaluation', EvaluationJob)]:
        queued, running, oldest = db.execute(select(
            func.count().filter(model.status == 'queued'), func.count().filter(model.status == 'running'),
            func.min(model.available_at).filter(model.status == 'queued')).where(model.org_id == ctx.org_id)).one()
        queues[name] = {'queued': queued, 'running': running,
                        'oldest_queued_seconds': max(0, int((now - oldest).total_seconds())) if oldest else None}
    models = dict(db.execute(select(ModelConfig.model_type, func.count()).where(
        ModelConfig.org_id == ctx.org_id, ModelConfig.is_enabled).group_by(ModelConfig.model_type)).all())
    capability_health = {
        'chat': 'unavailable' if checks['redis'] != 'healthy' else 'not_probed' if models.get('chat') else 'not_configured',
        'retrieval': 'ready' if checks['milvus'] == 'healthy' else 'degraded',
        'indexing': 'not_probed' if heartbeats['rag-worker'] and models.get('embedding') else 'unavailable',
        'agent': 'not_probed' if heartbeats['agent-worker'] and models.get('chat') else 'unavailable',
        'evaluation': 'not_probed' if heartbeats['evaluation-worker'] and models.get('chat') else 'unavailable',
    }
    from app.main import request_log_writer
    from app.modules.rag.ranking import cache_info
    return {"dependencies": checks, "worker_heartbeats": heartbeats,
            'queues': queues, 'configured_models': models, 'capability_health': capability_health,
            'queue_scope': 'visible_to_current_member',
            'request_metrics': request_log_writer.snapshot(), 'keyword_cache': cache_info(),
            "features": {"model": True, "rag": True, "agent": True, "skill": True}, "version": "0.1.0"}
