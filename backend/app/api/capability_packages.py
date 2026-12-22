"""为管理员提供能力包预览、导入、列表和原始归档下载接口。"""
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.api.deps import CTX, DB
from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage
from app.modules.workbuddy.packages import MAX_ARCHIVE_BYTES
from app.services import capability_packages as packages
from app.services import zip_folders
from app.services.audit import audit

router = APIRouter(prefix='/admin/capability-packages', tags=['外部专家与技能包'])


# 限量读取上传文件，超过归档大小限制时在解析前拒绝。
async def archive_bytes(file: UploadFile) -> bytes:
    content = await file.read(MAX_ARCHIVE_BYTES + 1)
    if not content or len(content) > MAX_ARCHIVE_BYTES:
        fail(413, 'CAPABILITY_PACKAGE_TOO_LARGE', '实现包不能为空或超过16MiB')
    return content


# 仅允许能力包管理员预览，在线程池中校验归档并返回定义清单。
@router.post('/preview')
async def preview(request: Request, db: DB, ctx: CTX, file: Annotated[UploadFile, File()],
                  namespace: Annotated[str | None, Form()] = None,
                  target_agent_id: Annotated[UUID | None, Form()] = None,
                  target_skill_id: Annotated[UUID | None, Form()] = None,
                  expected_version: Annotated[int | None, Form(ge=1)] = None):
    packages.require_management(db, ctx, skill_only=not target_agent_id)
    content = await archive_bytes(file)
    result = await run_in_threadpool(packages.preview, db, ctx, content, file.filename or 'package.zip', namespace,
                                     target_agent_id, expected_version, target_skill_id)
    if result['package']['kind'] != 'skill' and content.startswith(b'PK'):
        result['local_directory'] = zip_folders.display(ctx.org_id, result['package']['namespace']) if not target_agent_id else ''
    return result


# 将归档和预览时确认的摘要交给导入服务，成功后记录审计。
@router.post('', status_code=201)
async def import_package(request: Request, db: DB, ctx: CTX, file: Annotated[UploadFile, File()],
                         expected_sha256: Annotated[str, Form()],
                         namespace: Annotated[str | None, Form()] = None,
                         enable: Annotated[bool, Form()] = True,
                         target_agent_id: Annotated[UUID | None, Form()] = None,
                         target_skill_id: Annotated[UUID | None, Form()] = None,
                         expected_version: Annotated[int | None, Form(ge=1)] = None,
                         skill_draft: Annotated[bool, Form()] = False):
    packages.require_management(db, ctx, skill_only=not target_agent_id)
    content = await archive_bytes(file)
    result = await run_in_threadpool(packages.import_archive, db, ctx, content, file.filename or 'package.zip',
                                     namespace, expected_sha256, enable, target_agent_id, expected_version, target_skill_id, skill_draft)
    await run_in_threadpool(zip_folders.imported, db, ctx.org_id, result, content)
    audit(db, ctx, request, 'capability.package.imported', 'capability_package', UUID(result['package']['id']),
          {'namespace': result['package']['namespace'], 'sha256': result['package']['sha256'], 'reused': result['reused'],
           'target_agent_id': result['target_agent_id'], 'target_skill_id': result.get('target_skill_id')})
    return result


# 只列当前组织的能力包元数据，按导入时间返回最近的记录。
@router.get('')
def listing(db: DB, ctx: CTX):
    packages.require_management(db, ctx)
    rows = db.scalars(select(CapabilityPackage).where(CapabilityPackage.org_id == ctx.org_id)
                      .order_by(CapabilityPackage.created_at.desc()).limit(100))
    return {'items': [packages.public_package(row) for row in rows]}


# 核对管理员权限及包的组织归属，按附件形式返回留存的原始归档。
@router.get('/{ident}/archive')
def download(ident: UUID, db: DB, ctx: CTX):
    packages.require_management(db, ctx)
    row = packages.own(db, ctx.org_id, ident)
    return Response(content=row.archive_data, media_type='application/octet-stream',
        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row.filename, safe=''),
                 'X-Content-Type-Options': 'nosniff'})
