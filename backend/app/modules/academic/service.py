"""管理个人写作项目、材料与版本，在启动写作时固定本次执行所用的数据。"""

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select

from app.core.errors import fail
from app.models.academic import (
    AcademicTemplate,
    AcademicTemplateVersion,
    WritingDocumentVersion,
    WritingEvidence,
    WritingExport,
    WritingProject,
    WritingSource,
)
from app.models.agents import AgentJob, AgentRun
from app.models.catalog import Agent
from app.models.entities import (
    Conversation,
    FileAsset,
    Membership,
    Message,
    MessageAttachment,
    ModelConfig,
)
from app.modules.academic import materials
from app.modules.academic.catalog import TASKS
from app.modules.academic.contracts import AcademicSection
from app.modules.academic.seeding import digest
from app.modules.agents.manuscript.contracts import Manuscript, markdown
from app.services import (
    agent_runs as runs,
    definition_catalog as definitions,
    execution_access as access,
)
from app.services.authorization import fresh_actor

CITATION = re.compile(r"\[\[evidence:([0-9a-fA-F-]{36})\]\]")


# 按当前组织和所有者读取项目并校验会话与知识依赖，写操作可要求同时取得行锁。
def own(db, ctx, ident: UUID, *, lock: bool = False) -> WritingProject:
    query = select(WritingProject).where(
        WritingProject.id == ident,
        WritingProject.org_id == ctx.org_id,
        WritingProject.owner_id == ctx.member.id,
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        fail(404, "ACADEMIC_PROJECT_NOT_FOUND", "写作项目不存在或无权访问")
    from app.services.knowledge_access import project_dependencies, guard_dependencies
    guard_dependencies(db, project_dependencies(db, row.id))
    if row.conversation_id:
        from app.api.chat import own_conversation

        own_conversation(db, ctx, row.conversation_id)
    return row


# 查找项目中仍处于活动状态的运行，用于阻止并行执行或冲突编辑。
def active_run(db, project: WritingProject):
    return db.scalar(
        select(AgentRun).where(
            AgentRun.project_id == project.id,
            AgentRun.org_id == project.org_id,
            AgentRun.owner_id == project.owner_id,
            AgentRun.status.in_(["queued", "running"]),
        )
    )


# 在锁内重查身份、项目版本和活动运行，只有客户端版本仍有效时才允许编辑。
def edit(db, ctx, ident: UUID, expected: int) -> WritingProject:
    fresh_actor(db, ctx, "agents:use", shared=True)
    db.scalar(
        select(Membership).where(Membership.id == ctx.member.id).with_for_update()
    )
    project = own(db, ctx, ident, lock=True)
    if project.revision != expected:
        fail(409, "ACADEMIC_REVISION_CONFLICT", "项目已更新，请刷新后再保存")
    if active_run(db, project):
        fail(409, "ACADEMIC_RUNNING", "请先停止或完成当前写作任务，再修改项目")
    return project


# 递增项目修订号并更新时间，按调用方要求同步设置新的业务状态。
def touch(project: WritingProject, state: str | None = None) -> None:
    project.revision += 1
    project.updated_at = datetime.now(UTC)
    if state:
        project.state = state


# 材料或输入有变化时使依赖旧输入的准备结果失效，并更新项目版本。
def invalidate(project: WritingProject) -> None:
    project.outline_confirmed = False
    project.synthesis = {}
    touch(project, "draft")


# 按组织读取模板及其指定版本，检查启用状态和定义摘要以防执行依据漂移。
def template(db, ctx, ident: UUID, *, enabled: bool = True) -> tuple:
    version = db.scalar(
        select(AcademicTemplateVersion).where(
            AcademicTemplateVersion.id == ident,
            AcademicTemplateVersion.org_id == ctx.org_id,
        )
    )
    row = db.get(AcademicTemplate, version.template_id) if version else None
    if (
        not version
        or not row
        or row.org_id != ctx.org_id
        or (enabled and not row.is_enabled)
    ):
        fail(404, "ACADEMIC_TEMPLATE_NOT_FOUND", "模板不存在或已停用")
    if digest(version.definition) != version.sha256:
        fail(409, "ACADEMIC_TEMPLATE_CHANGED", "模板内容校验失败，请联系管理员")
    return row, version


# 依据模板逐项检查字段名、值类型与长度，返回缺少的必填项；要求完整时拒绝提交。
def validate_fields(
    definition: dict, fields: dict, *, complete: bool = False
) -> list[str]:
    allowed = {item["key"]: item for item in definition["fields"]}
    if set(fields) - allowed.keys():
        fail(422, "ACADEMIC_UNKNOWN_FIELD", "填写信息包含模板未定义的字段")
    if any(
        not isinstance(v, str) or len(v) > allowed[k]["max_length"] or "\x00" in v
        for k, v in fields.items()
    ):
        fail(422, "ACADEMIC_FIELD_INVALID", "模板字段过长或含非法字符")
    missing = [
        item["label"]
        for key, item in allowed.items()
        if item["required"] and not fields.get(key, "").strip()
    ]
    if complete and missing:
        fail(422, "ACADEMIC_FIELDS_REQUIRED", "请补充：" + "、".join(missing))
    return missing


# 联查本组织可用模板和版本，并附上写作任务元数据，供客户端展示和选择。
def template_catalog(db, ctx) -> dict:
    rows = db.execute(
        select(AcademicTemplate, AcademicTemplateVersion)
        .join(
            AcademicTemplateVersion,
            (AcademicTemplateVersion.org_id == AcademicTemplate.org_id)
            & (AcademicTemplateVersion.template_id == AcademicTemplate.id),
        )
        .where(AcademicTemplate.org_id == ctx.org_id, AcademicTemplate.is_enabled)
        .order_by(AcademicTemplate.created_at, AcademicTemplateVersion.version.desc())
    )
    items, seen = [], set()
    for item, version in rows:
        if item.id in seen:
            continue
        seen.add(item.id)
        agent = db.scalar(
            select(Agent).where(
                Agent.org_id == ctx.org_id,
                Agent.key == TASKS[item.task]["executor"].replace("_", "-"),
            )
        )
        available = bool(
            agent
            and definitions.executable(
                agent, definitions.linked(db, agent), ctx.permissions
            )
        )
        items.append(
            {
                **version.definition,
                "id": str(item.id),
                "version_id": str(version.id),
                "sha256": version.sha256,
                "available": available,
                "agent_key": agent.key if agent else None,
            }
        )
    return {
        "items": items,
        "tasks": [{"key": key, **value} for key, value in TASKS.items()],
    }


# 核对模板、专家执行器及初始字段，创建私有项目并绑定兼容会话，防止跨成员或错误专家关联。
def create(db, ctx, body) -> WritingProject:
    fresh_actor(db, ctx, "agents:use", shared=True)
    row, version = template(db, ctx, body.template_version_id)
    validate_fields(version.definition, body.fields)
    agent = definitions.by_key(
        db, ctx.org_id, body.agent_key or TASKS[row.task]["executor"].replace("_", "-")
    )
    if agent.executor_key != TASKS[row.task]["executor"]:
        fail(422, "ACADEMIC_AGENT_MISMATCH", "所选专家与模板的写作类型不匹配")
    definitions.snapshot(db, agent, ctx.permissions)
    from app.api.deps import require
    from app.api.chat import own_conversation

    require(ctx, "chat:use")
    if body.conversation_id:
        conversation = own_conversation(db, ctx, body.conversation_id)
        db.refresh(conversation, with_for_update=True)
        if conversation.archived_at or conversation.agent_key != agent.key:
            fail(409, "ACADEMIC_CONVERSATION_MISMATCH", "模板与当前会话的专家不匹配")
        if db.scalar(
            select(WritingProject.id).where(
                WritingProject.conversation_id == conversation.id
            )
        ):
            fail(
                409,
                "ACADEMIC_CONVERSATION_BOUND",
                "此会话已选择模板，请刷新后继续原有写作",
            )
    else:
        conversation = Conversation(
            org_id=ctx.org_id,
            owner_id=ctx.member.id,
            title=body.title[:120],
            agent_key=agent.key,
        )
        db.add(conversation)
        db.flush()
    if "\x00" in body.title:
        fail(422, "ACADEMIC_FIELD_INVALID", "标题含非法字符")
    project = WritingProject(
        org_id=ctx.org_id,
        owner_id=ctx.member.id,
        template_version_id=version.id,
        agent_id=agent.id,
        conversation_id=conversation.id,
        title=body.title,
        task=row.task,
        fields=body.fields,
        target_length=body.target_length,
    )
    db.add(project)
    db.flush()
    return project


# 按预期版本编辑项目字段或模板选项，校验通过后使受变动影响的写作准备结果失效。
def update(db, ctx, ident, body) -> WritingProject:
    project = edit(db, ctx, ident, body.expected_revision)
    _, version = template(db, ctx, project.template_version_id, enabled=False)
    if body.fields is not None:
        validate_fields(version.definition, body.fields)
        project.fields = body.fields
    if body.title is not None:
        if "\x00" in body.title:
            fail(422, "ACADEMIC_FIELD_INVALID", "标题含非法字符")
        project.title = body.title
    if body.target_length is not None:
        project.target_length = body.target_length
    invalidate(project)
    return project


# 在项目归属范围内按稳定顺序列出材料，可选择仅返回已纳入写作的来源。
def sources(
    db, project: WritingProject, *, included: bool = False
) -> list[WritingSource]:
    query = select(WritingSource).where(
        WritingSource.org_id == project.org_id,
        WritingSource.owner_id == project.owner_id,
        WritingSource.project_id == project.id,
    )
    if included:
        query = query.where(WritingSource.included)
    return list(db.scalars(query.order_by(WritingSource.created_at, WritingSource.id)))


# 将来源转为公开的材料元数据，对选段来源补充范围信息，供项目页面使用。
def source_dict(source: WritingSource) -> dict:
    result = {
        key: getattr(source, key)
        for key in (
            "id",
            "title",
            "authors",
            "year",
            "doi",
            "evidence_level",
            "metadata_status",
            "included",
            "exclusion_reason",
            "file_id",
            "knowledge_document_id",
            "document_version",
        )
    }
    if materials.is_selected(source):
        result.update(scope='selected_excerpts', selected_count=len(source.passages))
    return result


# 区分文本、原件、知识文档与交接引文，核对来源权限、唯一标识和版本，再登记材料并使旧准备结果失效。
def add_source(db, ctx, ident, body, *, selected_refs=None, bound_file=None) -> WritingSource:
    project = edit(db, ctx, ident, body.expected_revision)
    if len(sources(db, project)) >= 30:
        fail(422, "ACADEMIC_SOURCE_LIMIT", "每项目最多30篇资料，请先调整资料范围")
    doi = re.sub(
        r"^https?://(?:dx\.)?doi\.org/", "", body.doi.strip(), flags=re.I
    ).lower()
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        fail(422, "ACADEMIC_DOI_FORMAT", "DOI格式不正确；元数据仍需人工核对")
    identity = (
        "doi:" + doi if doi else "title:" + re.sub(r"\W+", "", body.title.casefold())
    )
    if selected_refs is not None:
        identity = f"selected:{body.knowledge_document_id}:{selected_refs[0]['document_version']}"
    elif bound_file:
        identity = 'file:' + str(body.file_id)
    if body.knowledge_document_id and selected_refs is None and any(
            row.knowledge_document_id == body.knowledge_document_id and materials.is_selected(row)
            for row in sources(db, project, included=True)):
        fail(409, 'ACADEMIC_SCOPE_CHANGE', '项目已限定该文档的片段范围，请先显式排除片段来源再纳入全文')
    if db.scalar(
        select(WritingSource.id).where(
            WritingSource.project_id == project.id,
            WritingSource.identity_key == identity,
        )
    ):
        fail(
            409,
            "ACADEMIC_SOURCE_DUPLICATE",
            "项目已包含相同DOI或题名的资料，请检查重复项",
        )
    item = WritingSource(
        org_id=ctx.org_id,
        owner_id=ctx.member.id,
        project_id=project.id,
        identity_key=identity,
        title=body.title,
        authors=body.authors,
        year=body.year,
        doi=doi,
        evidence_level=body.evidence_level,
    )
    if body.file_id:
        from app.api.files import own_file

        file = own_file(db, ctx, body.file_id)
        if file.status != "ready":
            fail(409, "ACADEMIC_SOURCE_NOT_READY", "文件尚未可用")
        if file.custodian_kb_id or file.knowledge_dependencies:
            fail(422, 'ACADEMIC_PERSONAL_FILE_REQUIRED', '请选择个人原件，知识资料请通过知识来源入口添加')
        item.file_id, item.file_sha256 = file.id, file.sha256
    elif body.knowledge_document_id:
        from app.modules.rag.catalog import document

        doc = document(db, materials.scope(ctx), body.knowledge_document_id, action='doc.preview')
        file = db.get(FileAsset, doc.file_id)
        if not doc.active_version or not file or file.status != "ready":
            fail(409, "ACADEMIC_SOURCE_NOT_READY", "知识文档尚未完成索引")
        item.file_id, item.file_sha256 = file.id, file.sha256
        item.knowledge_base_id, item.knowledge_document_id, item.document_version = (
            doc.knowledge_base_id,
            doc.id,
            doc.active_version,
        )
        if selected_refs is not None:
            item.passages = selected_refs
    else:
        item.passages = [
            {
                "id": f"p{index}",
                "text": body.text[offset : offset + 5000],
                "page": None,
                "locator": f"用户材料段 {index + 1}",
            }
            for index, offset in enumerate(range(0, len(body.text), 5000))
        ]
    db.add(item)
    invalidate(project)
    db.flush()
    return item


# 批量绑定已授权的个人附件，跳过已登记的同一原件，在项目版本控制下更新材料集合。
def add_attachments(db, ctx, ident, body):
    from app.modules.agents import task_files
    from app.modules.academic.contracts import SourceIn
    project = edit(db, ctx, ident, body.expected_revision)
    files = task_files.bind(db, ctx, list(dict.fromkeys(body.attachment_ids)))
    existing = {str(item.file_id): item for item in sources(db, project) if item.file_id}
    for file in files:
        current = existing.get(file['id'])
        if current:
            if not current.included:
                current.included, current.exclusion_reason = True, ''
                invalidate(project)
            continue
        add_source(db, ctx, ident, SourceIn(expected_revision=project.revision, file_id=UUID(file['id']),
                   title=file['name']), bound_file=True)
    return project


# 按修订号更新项目内指定材料的纳入状态和排除原因，再标记旧准备结果失效。
def update_source(db, ctx, ident, source_id, body) -> WritingSource:
    project = edit(db, ctx, ident, body.expected_revision)
    source = db.scalar(
        select(WritingSource).where(
            WritingSource.project_id == project.id, WritingSource.id == source_id
        )
    )
    if not source:
        fail(404, "ACADEMIC_SOURCE_NOT_FOUND", "资料不存在")
    if not body.included and not body.exclusion_reason.strip():
        fail(422, "ACADEMIC_EXCLUSION_REASON", "请记录排除原因")
    source.included, source.exclusion_reason = body.included, body.exclusion_reason
    invalidate(project)
    return source


# 根据项目当前的文档修订号读取对应版本，作为编辑、审阅与导出的共同依据。
def current_document(db, project: WritingProject) -> WritingDocumentVersion | None:
    return (
        db.scalar(
            select(WritingDocumentVersion).where(
                WritingDocumentVersion.project_id == project.id,
                WritingDocumentVersion.org_id == project.org_id,
                WritingDocumentVersion.owner_id == project.owner_id,
                WritingDocumentVersion.revision == project.document_revision,
            )
        )
        if project.document_revision
        else None
    )


# 只读取当前项目的综合结果明确引用的证据，并按稳定顺序返回。
def evidence(db, project: WritingProject) -> list[WritingEvidence]:
    ids = [UUID(value) for value in project.synthesis.get("evidence_ids", [])]
    return (
        list(
            db.scalars(
                select(WritingEvidence)
                .where(
                    WritingEvidence.project_id == project.id,
                    WritingEvidence.id.in_(ids),
                )
                .order_by(WritingEvidence.created_at, WritingEvidence.id)
            )
        )
        if ids
        else []
    )


# 重新校验材料的访问条件，将可见证据与来源信息组合，供项目详情和引用展示使用。
def public_evidence(db, ctx, project: WritingProject) -> list[dict]:
    visible = {source.id: source for source in sources(db, project, included=True)}
    for source in visible.values():
        materials.validate_access(db, ctx, source)
    return [
        {
            "id": str(item.id),
            "source_id": str(item.source_id),
            **item.content,
            "source_title": visible[item.source_id].title,
        }
        for item in evidence(db, project)
        if item.source_id in visible
    ]


# 校验章节结构，逐项核对声明的证据标识和正文中的引用标记，拒绝越界或未声明的引文。
def validate_section(section: dict, allowed_evidence: set[str]) -> dict:
    value = AcademicSection.model_validate(section).model_dump(mode="json")
    rendered = json_text(value["blocks"])
    tokens = {match.lower() for match in CITATION.findall(rendered)}
    declared = set(value["evidence_ids"])
    if (
        tokens != declared
        or not declared.issubset(allowed_evidence)
        or rendered.count("[[evidence:") != len(CITATION.findall(rendered))
    ):
        fail(
            422,
            "ACADEMIC_CITATION_INVALID",
            "章节引用必须与提供的证据ID一致，不得引用缺失或已排除的证据",
        )
    return value


# 以保留中文字符的 JSON 表示序列化结构数据，用于引用检查及提示词组装。
def json_text(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


# 写入新的文档版本并推进项目的当前文档修订号，以便历史版本继续可查。
def save_document(
    db, project: WritingProject, document: dict, note: str
) -> WritingDocumentVersion:
    project.document_revision += 1
    row = WritingDocumentVersion(
        org_id=project.org_id,
        owner_id=project.owner_id,
        project_id=project.id,
        revision=project.document_revision,
        document=document,
        change_note=note,
    )
    db.add(row)
    db.flush()
    return row


# 核对项目版本和已有综合材料，保存用户调整的大纲并更新确认状态。
def save_outline(db, ctx, ident, body) -> WritingProject:
    project = edit(db, ctx, ident, body.expected_revision)
    _, version = template(db, ctx, project.template_version_id, enabled=False)
    if [item.id for item in body.outline.sections] != [
        item["id"] for item in version.definition["sections"]
    ]:
        fail(422, "ACADEMIC_OUTLINE_STRUCTURE", "提纲需保留模板要求的章节ID和顺序")
    if not project.synthesis.get("prepared"):
        fail(409, "ACADEMIC_PREPARE_REQUIRED", "请先完成材料与证据准备")
    project.outline, project.outline_confirmed = (
        body.outline.model_dump(mode="json"),
        body.confirmed,
    )
    project.outline_revision += 1
    touch(project, "outline_confirmed" if body.confirmed else "awaiting_outline")
    return project


# 定位要修改的章节，核验锁定条件和引用范围后生成新的文档版本，保留其他章节。
def update_section(db, ctx, ident, section_id, body) -> WritingProject:
    project = edit(db, ctx, ident, body.expected_revision)
    current = current_document(db, project)
    if not current or current.revision != body.document_revision:
        fail(409, "ACADEMIC_DOCUMENT_CONFLICT", "正文版本已更新，请刷新后编辑")
    if section_id != body.section.id:
        fail(422, "ACADEMIC_SECTION_INVALID", "章节标识不一致")
    validated = validate_section(
        body.section.model_dump(mode="json"),
        {str(item.id) for item in evidence(db, project)},
    )
    document = {
        **current.document,
        "sections": [dict(item) for item in current.document["sections"]],
    }
    position = next(
        (i for i, item in enumerate(document["sections"]) if item["id"] == section_id),
        None,
    )
    if position is None:
        fail(404, "ACADEMIC_SECTION_NOT_FOUND", "章节不存在")
    document["sections"][position] = validated
    save_document(db, project, document, "人工修改章节：" + validated["heading"])
    touch(project, "review_required")
    return project


# 检查文档仍对应当前准备结果、章节引用有效且材料可读后，记录该版本的人工验收。
def accept(db, ctx, ident, body) -> WritingProject:
    project = edit(db, ctx, ident, body.expected_revision)
    current = current_document(db, project)
    if (
        not current
        or current.revision != body.document_revision
        or not current.document.get("complete")
    ):
        fail(409, "ACADEMIC_DOCUMENT_CONFLICT", "请确认当前完整文档版本")
    assert_document_current(project, current)
    for item in current.document["sections"]:
        validate_section(item, {str(e.id) for e in evidence(db, project)})
    for source in sources(db, project, included=True):
        materials.validate_access(db, ctx, source)
    current.accepted_at = datetime.now(UTC)
    touch(project, "accepted")
    return project


# 比较当前文档和项目准备结果的版本信息，阻止对过期文稿执行验收或导出。
def assert_document_current(
    project: WritingProject, current: WritingDocumentVersion
) -> None:
    if (
        not project.outline_confirmed
        or not project.synthesis.get("prepared")
        or current.document.get("input_digest") != project.synthesis.get("input_digest")
        or current.document.get("outline_revision") != project.outline_revision
    ):
        fail(
            409,
            "ACADEMIC_DOCUMENT_STALE",
            "正文基于旧信息、材料或提纲，请重新生成全文后再接受或导出",
        )


# 逐项检查必填字段、材料数量与访问条件，返回阻塞原因、警告和可执行状态。
def preflight(db, ctx, project: WritingProject) -> dict:
    _, version = template(db, ctx, project.template_version_id)
    missing = validate_fields(version.definition, project.fields)
    selected = sources(db, project, included=True)
    issues = ["请补充：" + value for value in missing]
    if version.definition["requires_sources"] and not selected:
        issues.append("综述至少需要一篇纳入文献，请添加并确认文献范围")
    for source in selected:
        materials.validate_access(db, ctx, source)
    return {
        "ready": not issues,
        "issues": issues,
        "source_count": len(selected),
        "warnings": [
            "书目信息由用户提供，未联网核验；摘要或用户材料的证据范围会保留在产物中。"
        ],
        "layout": version.definition["layout"],
    }


# 先校验身份和幂等请求，重复提交只复用匹配的旧运行。锁定项目并检查阶段前置条件后，固定模型、专家、材料及权限快照，将运行与待领取任务一并写入事务。
def create_run(db, ctx, ident, body) -> AgentRun:
    fresh_actor(db, ctx, "agents:use", shared=True)
    access.retire_revoked(db, ctx.org_id, ctx.member.id, ctx.member.execution_epoch)
    db.scalar(
        select(Membership).where(Membership.id == ctx.member.id).with_for_update()
    )
    request_values = body.model_dump(mode='json')
    if body.expected_permission_revision is None:
        request_values.pop('expected_permission_revision', None)
    if body.expected_workspace_revision is None:
        request_values.pop('expected_workspace_revision', None)
    request_digest = digest({"project_id": str(ident), **request_values})
    previous = db.scalar(
        select(AgentRun).where(
            AgentRun.org_id == ctx.org_id,
            AgentRun.owner_id == ctx.member.id,
            AgentRun.client_request_id == body.client_request_id,
        )
    )
    if previous:
        if previous.request_digest != request_digest:
            fail(409, "AGENT_REQUEST_CONFLICT", "相同请求编号不能提交不同参数")
        return previous
    project = edit(db, ctx, ident, body.expected_revision)
    if body.command == "export":
        from app.services.knowledge_access import guard_dependencies, project_dependencies
        guard_dependencies(db, project_dependencies(db, project.id), 'doc.export')
    if db.scalar(
        select(AgentRun.id).where(
            AgentRun.org_id == ctx.org_id,
            AgentRun.owner_id == ctx.member.id,
            AgentRun.status.in_(["queued", "running"]),
        )
    ):
        fail(409, "AGENT_ALREADY_RUNNING", "你已有一个执行中的专家任务，请等待或停止")
    check = preflight(db, ctx, project)
    if not check["ready"]:
        fail(422, "ACADEMIC_PREFLIGHT_FAILED", "；".join(check["issues"]))
    _, version = template(db, ctx, project.template_version_id)
    definition = (
        db.get(Agent, project.agent_id)
        if project.agent_id
        else definitions.by_key(
            db, ctx.org_id, TASKS[project.task]["executor"].replace("_", "-")
        )
    )
    if (
        not definition
        or definition.org_id != ctx.org_id
        or definition.executor_key != TASKS[project.task]["executor"]
    ):
        fail(409, "ACADEMIC_AGENT_MISMATCH", "项目专家配置已改变，请联系管理员")
    profile = definitions.snapshot(db, definition, ctx.permissions)
    model = db.get(ModelConfig, body.model_config_id)
    if (
        not model
        or model.org_id != ctx.org_id
        or not model.is_enabled
        or model.model_type != "chat"
    ):
        fail(422, "AGENT_MODEL_UNAVAILABLE", "请选择本组织启用的对话模型")
    current = current_document(db, project)
    if (
        body.command in ("compose", "rewrite", "review")
        and not project.outline_confirmed
    ):
        fail(409, "ACADEMIC_OUTLINE_REQUIRED", "请先准备并确认提纲")
    if body.command in ("rewrite", "review", "export") and not current:
        fail(409, "ACADEMIC_DOCUMENT_REQUIRED", "请先生成正文")
    if body.command in ("rewrite", "review", "export"):
        assert_document_current(project, current)
        if not current.document.get("complete"):
            fail(409, "ACADEMIC_DOCUMENT_INCOMPLETE", "请先完成正文生成")
    if (
        body.command == "compose"
        and current
        and current.document.get("input_digest")
        != project.synthesis.get("input_digest")
    ):
        if any(section.get("locked") for section in current.document["sections"]):
            fail(
                409,
                "ACADEMIC_LOCKED_STALE",
                "材料或研究目标已改变，请先解除旧章节锁定，再重新生成全文",
            )
    if body.command == "rewrite":
        section = next(
            (
                item
                for item in current.document["sections"]
                if item["id"] == body.section_id
            ),
            None,
        )
        if not section or section["locked"]:
            fail(409, "ACADEMIC_SECTION_LOCKED", "章节不存在或已锁定，请先解锁")
    if body.command == "export" and (
        not current.accepted_at
        or not current.document.get("complete")
        or current.revision != project.document_revision
        or not project.synthesis.get("prepared")
    ):
        fail(
            409,
            "ACADEMIC_ACCEPTANCE_REQUIRED",
            "请先接受当前完整文档版本，资料变更后需重新准备",
        )
    material_query = materials.selection_query(project.title, project.fields, body.instructions or body.message)
    selected = [
        materials.snapshot(db, ctx, item, query=material_query, selection_version=2)
        for item in sources(db, project, included=True)
    ]
    if body.command == "prepare":
        project.outline_confirmed, project.synthesis = False, {}
    touch(project, "running")
    from app.services.knowledge_access import state as knowledge_state
    brief = {
        "academic": True,
        "_material_selection_version": 2,
        "knowledge_epoch": knowledge_state(db, ctx.org_id)['epoch'],
        "command": body.command,
        "instructions": body.instructions or body.message,
        "section_id": body.section_id,
        "project_revision": project.revision,
        "template": version.definition,
        "template_sha256": version.sha256,
        "title": project.title,
        "fields": project.fields,
        "target_length": project.target_length,
        "outline": project.outline,
        "outline_revision": project.outline_revision,
        "synthesis": project.synthesis,
        "sources": selected,
        "base_document_revision": project.document_revision,
        "base_document": current.document if current else None,
        "accepted_document_revision": current.revision
        if current and current.accepted_at
        else None,
        "evidence": [
            {"id": str(e.id), "source_id": str(e.source_id), **e.content}
            for e in evidence(db, project)
        ],
    }
    from app.services import execution_policy
    from app.services.project_workspaces import snapshot_for_conversation
    permission_conversation = db.get(Conversation, project.conversation_id) if project.conversation_id else None
    workspace = snapshot_for_conversation(db, permission_conversation, body.expected_workspace_revision) if permission_conversation else None
    # 将用户看到的会话权限修订与本次写作绑定；执行器会用该快照和届时有效的权限共同判断动作。
    permission_snapshot = execution_policy.resolve_run_policy(db, ctx, permission_conversation, body.expected_permission_revision)
    row = AgentRun(
        permission_snapshot=permission_snapshot,
        workspace_snapshot=workspace,
        org_id=ctx.org_id,
        owner_id=ctx.member.id,
        project_id=project.id,
        conversation_id=project.conversation_id,
        title=project.title,
        client_request_id=body.client_request_id,
        request_digest=request_digest,
        model_config_id=model.id,
        model_snapshot=runs.model_stamp(model),
        execution_epoch=ctx.member.execution_epoch,
        brief=brief,
        agent_id=definition.id,
        agent_key=definition.key,
        agent_version=definition.version,
        definition_snapshot=profile,
    )
    execution_policy.preflight_agent(db, row, 'personal_artifact' if body.command == 'export' else 'model', ctx.permissions)
    db.add(row)
    db.flush()
    if project.conversation_id:
        from app.api.deps import require
        from app.api.chat import own_conversation

        require(ctx, "chat:use")
        conversation = own_conversation(db, ctx, project.conversation_id)
        if conversation.agent_key != definition.key:
            fail(409, "ACADEMIC_CONVERSATION_MISMATCH", "会话专家与写作项目不匹配")
        now, user_id = datetime.now(UTC), uuid4()
        labels = {
            "prepare": "准备资料与写作提纲",
            "compose": "按提纲撰写正文",
            "rewrite": "修订所选章节",
            "review": "核查全文",
            "export": "导出已接受的文档版本",
        }
        db.add(
            Message(
                id=user_id,
                org_id=ctx.org_id,
                conversation_id=conversation.id,
                role="user",
                content=body.message.strip()
                or body.instructions.strip()
                or labels[body.command],
                client_request_id=body.client_request_id,
                created_at=now,
                run_details={
                    "agent_key": row.agent_key,
                    "agent_run_id": str(row.id),
                    "permission_snapshot": row.permission_snapshot or {"mode": "legacy", "policy_version": 0},
                    "academic_project_id": str(project.id),
                },
            )
        )
        db.flush()
        attached = set()
        for source in sources(db, project, included=True):
            if source.file_id and not source.knowledge_document_id:
                if source.file_id in attached:
                    continue
                db.add(
                    MessageAttachment(
                        org_id=ctx.org_id,
                        message_id=user_id,
                        file_id=source.file_id,
                        position=len(attached),
                    )
                )
                attached.add(source.file_id)
        db.add(
            Message(
                id=row.id,
                org_id=ctx.org_id,
                conversation_id=conversation.id,
                role="assistant",
                content="",
                status="streaming",
                reply_to_id=user_id,
                created_at=now + timedelta(microseconds=1),
                run_details={
                    "agent_key": row.agent_key,
                    "agent_run_id": str(row.id),
                    "permission_snapshot": row.permission_snapshot or {"mode": "legacy", "policy_version": 0},
                    "academic_project_id": str(project.id),
                    "academic_command": body.command,
                },
            )
        )
        conversation.model_config_id, conversation.updated_at = model.id, now
        if conversation.title == "新会话":
            conversation.title = project.title[:120]
    # 队列记录随运行和会话更新一起提交，避免客户端看到已创建的任务却没有后台工作可领取。
    db.add(AgentJob(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id))
    runs.event(
        db,
        row,
        "status",
        {
            "stage": "queued",
            "message": "学术写作任务已保存",
            "project_id": str(project.id),
            "command": body.command,
        },
    )
    return row


# 返回列表所需的项目标识、标题、状态及版本，避免在分页查询中装载全文。
def project_summary(project: WritingProject) -> dict:
    return {
        key: getattr(project, key)
        for key in (
            "id",
            "title",
            "task",
            "state",
            "revision",
            "document_revision",
            "outline_revision",
            "outline_confirmed",
            "template_version_id",
            "conversation_id",
            "target_length",
            "created_at",
            "updated_at",
        )
    }


# 按当前权限组合项目、模板、材料、证据、文档与最近执行记录，读取正文或导出信息前重新检查其来源依赖。
def project_detail(db, ctx, project: WritingProject) -> dict:
    from app.services.knowledge_access import project_dependencies, guard_dependencies
    from app.services.knowledge_access import dependencies_allowed
    dependencies = project_dependencies(db, project.id)
    guard_dependencies(db, dependencies)
    can_export = dependencies_allowed(db, dependencies, 'doc.export')
    _, version = template(db, ctx, project.template_version_id, enabled=False)
    current = current_document(db, project)
    latest = db.scalar(
        select(AgentRun)
        .where(AgentRun.project_id == project.id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
    exported = db.execute(
        select(WritingExport, FileAsset)
        .join(FileAsset, FileAsset.id == WritingExport.file_id)
        .where(WritingExport.project_id == project.id)
        .order_by(WritingExport.created_at.desc())
    )
    versions = db.scalars(
        select(WritingDocumentVersion)
        .where(WritingDocumentVersion.project_id == project.id)
        .order_by(WritingDocumentVersion.revision.desc())
        .limit(50)
    )
    return {
        **project_summary(project),
        "fields": project.fields,
        "template": version.definition,
        "agent_id": project.agent_id,
        "document_stale": bool(
            current
            and (
                not project.synthesis.get("prepared")
                or not project.outline_confirmed
                or current.document.get("input_digest")
                != project.synthesis.get("input_digest")
                or current.document.get("outline_revision") != project.outline_revision
            )
        ),
        "outline": project.outline,
        "synthesis": project.synthesis,
        "sources": [source_dict(item) for item in sources(db, project)],
        "document": current.document if current else None,
        "review": current.review if current else {},
        "accepted_revision": current.revision
        if current and current.accepted_at
        else None,
        "run": runs.public(db, latest) if latest else None,
        "versions": [
            {
                "revision": item.revision,
                "change_note": item.change_note,
                "created_at": item.created_at,
                "accepted_at": item.accepted_at,
            }
            for item in versions
        ],
        "exports": [
            {
                "format": item.format,
                "file_id": file.id,
                "name": file.name,
                "size_bytes": file.size_bytes,
                "available": file.status == "ready" and can_export,
                "document_id": item.document_id,
                "created_at": item.created_at,
            }
            for item, file in exported
        ],
    }


# 将学术文档中的证据标记映射为稳定编号，拼接来源信息并校验为供渲染与导出的标准文稿。
def rendered_document(
    document: dict, items: list[dict], source_items: list[dict], *, evidence_numbers=None
) -> Manuscript:
    evidence_map = {item["id"]: item for item in items}
    sources_map = {item["id"]: item for item in source_items}
    numbering = {}

    # 替换当前文本中的所有证据标记，保持段落内其余文字原样。
    def replace(value: str) -> str:
        # 为匹配的证据查找来源并复用或分配编号；找不到证据时拒绝生成悬空引用。
        def citation(match):
            key = match.group(1).lower()
            if key not in evidence_map:
                raise ValueError("引用证据不存在")
            source_id = evidence_map[key]["source_id"]
            if source_id not in sources_map:
                raise ValueError("引用来源不存在")
            item = evidence_map[key]
            reference = (source_id, item.get('chunk_id'), item.get('selected_number'))
            number = numbering.setdefault(reference, len(numbering) + 1)
            if evidence_numbers is not None:
                evidence_numbers[key] = number
            return f"[{number}]"

        return CITATION.sub(citation, value)

    import json

    sections = []
    for section in document["sections"]:
        blocks = json.loads(replace(json.dumps(section["blocks"], ensure_ascii=False)))
        sections.append({"heading": section["heading"], "blocks": blocks})
    references = []
    for (ident, chunk, selected_number), number in numbering.items():
        source = sources_map[ident]
        if chunk:
            item = next(e for e in items if e['source_id'] == ident and e.get('chunk_id') == chunk
                        and e.get('selected_number') == selected_number)
            page = f" · 第 {item['page']} 页" if item.get('page') else ''
            references.append(f"[{number}] {source['title']} · v{item['document_version']}{page} · {item['locator']} · 选定片段 {selected_number} · 切片 {chunk}")
            continue
        references.append(
            f"[{number}] {source.get('authors') or '作者待核对'}. {source['title']}. {source.get('year') or '年份待核对'}. "
            + (f"DOI: {source['doi']}. " if source.get("doi") else "")
            + f"证据范围：{source['evidence_level']}；书目未联网核验。"
        )
    if references:
        sections.append(
            {
                "heading": "参考文献与证据范围",
                "blocks": [{"type": "list", "items": references}],
            }
        )
    return Manuscript.model_validate(
        {
            "title": document["title"],
            "introduction": "基于用户指定材料的相关片段生成的学术草稿，不代表系统检索或全文逐句审阅。请核对事实、引用与机构格式要求。",
            "sections": sections,
        }
    )


# 使用与导出相同的引用编号和文稿结构生成 Markdown，供会话与页面预览。
def document_markdown(
    document: dict, items: list[dict], source_items: list[dict]
) -> str:
    return markdown(rendered_document(document, items, source_items))
