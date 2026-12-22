"""用户配对、按版本读取目录材料以及仅对单个绑定开放的设备协议。"""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.core.validation import DatabaseText
from app.services import connector_transfers as transfers, project_workspaces as spaces, workspace_connectors as service
from app.services.audit import audit

router = APIRouter(tags=['本地目录连接器'])
W = '/workspaces/{workspace_id}/connector'
D = '/connectors'


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Pair(Payload):
    pairing_code: str = Field(min_length=1, max_length=256)
    device_id: UUID
    root_id: UUID
    device_name: DatabaseText = Field(min_length=1, max_length=120)
    root_name: DatabaseText = Field(min_length=1, max_length=255)


class Version(Payload):
    sha256: str = Field(pattern='^[a-f0-9]{64}$')


class Metadata(Version):
    relative_path: DatabaseText = Field(min_length=1, max_length=2048)
    size_bytes: int = Field(gt=0, le=2**63-1)


class Manifest(Payload):
    items: list[Metadata] = Field(max_length=10000)


class Receipt(Version):
    relative_path: DatabaseText = Field(min_length=1, max_length=2048)
    status: Literal['synced', 'conflict']
    job_id: UUID | None = None
    size_bytes: int | None = Field(default=None, ge=0)


class Failure(Payload):
    code: Literal['SOURCE_CHANGED','SOURCE_MISSING','LOCAL_IO','UNSAFE_PATH','DELIVERY_UNCERTAIN','DELIVERY_PREPARE_FAILED']


def supports_create_only(request):
    return any(token.strip() == 'create_only_v2' for token in request.headers.get('X-Haigong-Connector-Capabilities', '').split(','))


def user_space(db, ctx, wid, *, write=False, lock=False, active=False):
    require(ctx, 'chat:use')
    require(ctx, 'files:read')
    if write:
        require(ctx, 'files:write')
    return spaces.get_space(db, ctx.org_id, ctx.member.id, wid, lock=lock, active=active)


@router.get(W)
def state(workspace_id: UUID, db: DB, ctx: CTX):
    return service.status(db, user_space(db, ctx, workspace_id), 'files:write' in ctx.permissions)


@router.post(W + '/pairing')
def pairing(workspace_id: UUID, request: Request, db: DB, ctx: CTX):
    space = user_space(db, ctx, workspace_id, write=True, lock=True, active=True)
    result = service.start_pairing(db, space)
    audit(db, ctx, request, 'workspace.connector.pairing', 'project_workspace', workspace_id)
    return result


@router.delete(W)
def disconnect(workspace_id: UUID, request: Request, db: DB, ctx: CTX, binding_id: UUID | None = None):
    result = service.disconnect(db, user_space(db, ctx, workspace_id, write=True, lock=True), binding_id)
    audit(db, ctx, request, 'workspace.connector.disconnect', 'project_workspace', workspace_id)
    return result


@router.get(W + '/files')
def files(workspace_id: UUID, db: DB, ctx: CTX, q: str = Query('', max_length=200),
          page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100)):
    return service.local_files(db, user_space(db, ctx, workspace_id), q, page, page_size)


@router.post(W + '/files/{node_id}/read')
def read(workspace_id: UUID, node_id: UUID, body: Version, db: DB, ctx: CTX):
    return service.request_read(db, user_space(db, ctx, workspace_id, lock=True), node_id, body.sha256)


@router.get(W + '/writes')
def writes(workspace_id: UUID, db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100)):
    return transfers.list_writes(db, user_space(db, ctx, workspace_id), page, page_size)


@router.post('/task-runs/{run_id}/sandbox/delivery/{job_id}/retry')
def retry_delivery(run_id: UUID, job_id: UUID, body: Version, request: Request, db: DB, ctx: CTX):
    from app.services import task_runs
    from app.services.authorization import fresh_actor

    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    require(ctx, 'files:read')
    require(ctx, 'files:write')
    run = task_runs.own(db, ctx.org_id, ctx.member.id, run_id)
    transfers.retry_delivery(db, run, job_id, body.sha256)
    audit(db, ctx, request, 'sandbox.delivery.retry', 'connector_job', job_id, {'run_id': str(run_id)})
    return task_runs.public(db, run)


def device(db, authorization):
    kind, _, token = (authorization or '').partition(' ')
    if kind.lower() != 'bearer':
        fail(401, 'CONNECTOR_CREDENTIAL', '请使用设备绑定凭据')
    return service.authenticated_binding(db, token)


@router.post(D + '/pair')
def pair(body: Pair, db: DB, request: Request):
    return service.pair(db, body, create_only=supports_create_only(request))


@router.put(D + '/manifest')
def manifest(body: Manifest, db: DB, authorization: str | None = Header(None)):
    return service.apply_manifest(db, device(db, authorization), body.items)


@router.post(D + '/poll')
def poll(db: DB, request: Request, authorization: str | None = Header(None)):
    return transfers.poll(db, device(db, authorization), create_only=supports_create_only(request))


@router.put(D + '/jobs/{job_id}/content')
def receive(job_id: UUID, file: UploadFile, db: DB, authorization: str | None = Header(None)):
    b = device(db, authorization)
    return transfers.accept_bytes(db, b, transfers.get_job(db, b, job_id, 'read'), file)


@router.get(D + '/jobs/{job_id}/content')
def download(job_id: UUID, db: DB, request: Request, authorization: str | None = Header(None)):
    b = device(db, authorization)
    content = transfers.read_output(db, b, transfers.get_job(db, b, job_id, 'write', create_only=supports_create_only(request)))
    return Response(content, media_type='application/octet-stream')


@router.post(D + '/jobs/{job_id}/ack')
def ack(job_id: UUID, body: Receipt, db: DB, request: Request, authorization: str | None = Header(None)):
    b = device(db, authorization)
    return transfers.confirm_write(db, b, transfers.get_job(db, b, job_id, 'write', create_only=supports_create_only(request)), body)


@router.post(D + '/jobs/{job_id}/fail')
def failed(job_id: UUID, body: Failure, db: DB, request: Request, authorization: str | None = Header(None)):
    b = device(db, authorization)
    return transfers.failed(db, b, transfers.get_job(db, b, job_id, create_only=supports_create_only(request)), body.code)
