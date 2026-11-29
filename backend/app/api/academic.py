"""提供学术写作接口，管理个人项目、参考材料、执行过程和版本化写作成果。"""

from uuid import UUID

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.integrations.cache import cache
from app.integrations.document_export import export_ready
from app.models.academic import WritingDocumentVersion, WritingProject, WritingSource
from app.models.entities import ModelConfig
from app.modules.academic import materials, service
from app.modules.academic.contracts import (
    AcceptanceIn,
    AttachmentBatch,
    OutlineIn,
    ProjectIn,
    ProjectPatch,
    RunIn,
    SectionIn,
    SourceIn,
    SourcePatch,
)
from app.services import agent_runs
from app.services.audit import audit
from app.services.worker_status import executor_worker_online

router = APIRouter(prefix="/academic", tags=["学术创作"])


# 先校验会话归属，再返回其绑定的写作项目；尚未绑定时返回空项目。
@router.get('/conversations/{conversation_id}')
def conversation_project(conversation_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    require(ctx, 'chat:use')
    from app.modules.academic.conversations import project_for_conversation
    _, project = project_for_conversation(db, ctx, conversation_id)
    return {'project': service.project_detail(db, ctx, project) if project else None}


# 从私有写作项目定位绑定的会话，供旧项目入口恢复到对话页。
@router.get('/projects/{ident}/conversation')
def project_conversation(ident: UUID, db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    require(ctx, 'chat:use')
    from app.modules.academic.conversations import ensure_conversation
    conversation = ensure_conversation(db, ctx, service.own(db, ctx, ident))
    return {'conversation_id': conversation.id}


# 写作修改入口共用此权限检查，调用服务层前先确认成员有权使用写作能力。
def writer(ctx) -> None:
    for code in agent_runs.NEEDED:
        require(ctx, code)


# 校验访问权限后列出当前组织可用的学术任务及模板。
@router.get("/templates")
def templates(db: DB, ctx: CTX):
    require(ctx, "agents:use")
    return service.template_catalog(db, ctx)


# 返回可用于写作的聊天模型、执行队列和导出能力状态，供页面判断哪些操作可用。
@router.get("/options")
def options(db: DB, ctx: CTX):
    require(ctx, "agents:use")
    models = db.scalars(
        select(ModelConfig)
        .where(
            ModelConfig.org_id == ctx.org_id,
            ModelConfig.model_type == "chat",
            ModelConfig.is_enabled,
        )
        .order_by(ModelConfig.is_default.desc(), ModelConfig.name)
    )
    online = executor_worker_online(cache, 'academic')
    return {
        "models": [
            {"id": model.id, "name": model.name, "is_default": model.is_default}
            for model in models
        ],
        "worker_online": online,
        "export_ready": export_ready(),
        "can_write": agent_runs.NEEDED <= ctx.permissions,
    }


# 按当前组织和成员筛选项目，先统计总数，再按更新时间与标识稳定分页。
@router.get("/projects")
def projects(
    db: DB,
    ctx: CTX,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    require(ctx, "agents:use")
    query = select(WritingProject).where(
        WritingProject.org_id == ctx.org_id, WritingProject.owner_id == ctx.member.id
    )
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(WritingProject.updated_at.desc(), WritingProject.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        "items": [service.project_summary(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# 创建项目并审计本次操作；响应使用按当前权限组装的项目详情。
@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.create(db, ctx, body)
    audit(db, ctx, request, "academic.project.created", "writing_project", row.id)
    return service.project_detail(db, ctx, row)


# 检查读取权限和项目所有者，返回可见材料、版本与执行状态。
@router.get("/projects/{ident}")
def project(ident: UUID, db: DB, ctx: CTX):
    require(ctx, "agents:use")
    return service.project_detail(db, ctx, service.own(db, ctx, ident))


# 按请求中的修订号更新项目，并记录审计事件，防止旧页面覆盖新修改。
@router.patch("/projects/{ident}")
def update_project(ident: UUID, body: ProjectPatch, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.update(db, ctx, ident, body)
    audit(
        db,
        ctx,
        request,
        "academic.project.updated",
        "writing_project",
        ident,
        {"revision": row.revision},
    )
    return service.project_detail(db, ctx, row)


# 检查当前项目能否开始写作，返回缺少的必填内容或不可用的来源。
@router.post("/projects/{ident}/preflight")
def preflight(ident: UUID, db: DB, ctx: CTX):
    writer(ctx)
    return service.preflight(db, ctx, service.own(db, ctx, ident))


# 为指定项目登记参考来源并记录审计，再按更新后的项目状态生成响应。
@router.post("/projects/{ident}/sources", status_code=201)
def add_source(ident: UUID, body: SourceIn, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.add_source(db, ctx, ident, body)
    audit(
        db,
        ctx,
        request,
        "academic.source.added",
        "writing_project",
        ident,
        {"source_id": str(row.id)},
    )
    return service.project_detail(db, ctx, service.own(db, ctx, ident))


# 批量绑定用户选择的附件，审计记录保存数量，响应返回最新的项目详情。
@router.post("/projects/{ident}/attachments")
def add_attachments(ident: UUID, body: AttachmentBatch, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    project = service.add_attachments(db, ctx, ident, body)
    audit(db, ctx, request, "academic.attachments.added", "writing_project", ident, {"count": len(body.attachment_ids)})
    return service.project_detail(db, ctx, project)


# 更新项目内指定来源的纳入状态等信息，并记录此次修改。
@router.patch("/projects/{ident}/sources/{source_id}")
def update_source(
    ident: UUID, source_id: UUID, body: SourcePatch, request: Request, db: DB, ctx: CTX
):
    writer(ctx)
    service.update_source(db, ctx, ident, source_id, body)
    audit(
        db,
        ctx,
        request,
        "academic.source.selection",
        "writing_project",
        ident,
        {"source_id": str(source_id), "included": body.included},
    )
    return service.project_detail(db, ctx, service.own(db, ctx, ident))


# 读取单个来源前复核项目归属和原件权限；若来源是交接引文，只返回所选片段。
@router.get("/projects/{ident}/sources/{source_id}")
def source(ident: UUID, source_id: UUID, db: DB, ctx: CTX):
    require(ctx, "agents:use")
    project = service.own(db, ctx, ident)
    row = db.scalar(
        select(WritingSource).where(
            WritingSource.project_id == project.id, WritingSource.id == source_id
        )
    )
    if not row:
        fail(404, "ACADEMIC_SOURCE_NOT_FOUND", "资料不存在")
    materials.validate_access(db, ctx, row)
    passages = materials.selected_originals(db, ctx.org_id, row) if materials.is_selected(row) else row.passages
    return {**service.source_dict(row), "passages": passages}


# 返回当前项目可见的证据列表，交由服务层复核各来源的权限。
@router.get("/projects/{ident}/evidence")
def evidence(ident: UUID, db: DB, ctx: CTX):
    require(ctx, "agents:use")
    return {"items": service.public_evidence(db, ctx, service.own(db, ctx, ident))}


# 根据项目版本与操作类型提交写作运行，审计后返回可公开的运行视图。
@router.post("/projects/{ident}/runs", status_code=201)
def create_run(ident: UUID, body: RunIn, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.create_run(db, ctx, ident, body)
    audit(
        db,
        ctx,
        request,
        "academic.run.requested",
        "agent_run",
        row.id,
        {"project_id": str(ident), "command": body.command},
    )
    return agent_runs.public(db, row)


# 保存用户确认或编辑的大纲，写入审计记录并返回最新项目视图。
@router.patch("/projects/{ident}/outline")
def outline(ident: UUID, body: OutlineIn, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.save_outline(db, ctx, ident, body)
    audit(
        db,
        ctx,
        request,
        "academic.outline.saved",
        "writing_project",
        ident,
        {"confirmed": body.confirmed},
    )
    return service.project_detail(db, ctx, row)


# 将指定章节的手工修改提交到版本服务，审计操作并返回新版本对应的详情。
@router.patch("/projects/{ident}/sections/{section_id}")
def section(
    ident: UUID, section_id: str, body: SectionIn, request: Request, db: DB, ctx: CTX
):
    writer(ctx)
    row = service.update_section(db, ctx, ident, section_id, body)
    audit(
        db,
        ctx,
        request,
        "academic.section.saved",
        "writing_project",
        ident,
        {"document_revision": row.document_revision},
    )
    return service.project_detail(db, ctx, row)


# 记录用户对当前文档版本的验收结果，供后续导出检查使用。
@router.post("/projects/{ident}/acceptance")
def acceptance(ident: UUID, body: AcceptanceIn, request: Request, db: DB, ctx: CTX):
    writer(ctx)
    row = service.accept(db, ctx, ident, body)
    audit(
        db,
        ctx,
        request,
        "academic.document.accepted",
        "writing_project",
        ident,
        {"document_revision": row.document_revision},
    )
    return service.project_detail(db, ctx, row)


# 按项目、成员和修订号读取历史文档，返回该版本的审校和验收状态。
@router.get("/projects/{ident}/versions/{revision}")
def version(ident: UUID, revision: int, db: DB, ctx: CTX):
    require(ctx, "agents:use")
    project = service.own(db, ctx, ident)
    row = db.scalar(
        select(WritingDocumentVersion).where(
            WritingDocumentVersion.project_id == project.id,
            WritingDocumentVersion.revision == revision,
        )
    )
    if not row:
        fail(404, "ACADEMIC_DOCUMENT_NOT_FOUND", "文档版本不存在")
    return {
        "revision": row.revision,
        "document": row.document,
        "review": row.review,
        "accepted_at": row.accepted_at,
        "change_note": row.change_note,
        "created_at": row.created_at,
    }
