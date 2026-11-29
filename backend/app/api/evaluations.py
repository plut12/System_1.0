"""提供私有评测题库、异步运行、人工复核及基线对比的 HTTP 接口。"""
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.api.deps import CTX, DB
from app.models.evaluations import (EvaluationDataset as Dataset, EvaluationRun as Run,
    EvaluationTrial as Trial, EvaluationEvent as Event, EvaluationReview as Review)
from app.modules.evaluations.contracts import DatasetInput, RunInput, ReviewInput
from app.modules.evaluations.paper_review import starter_dataset
from app.modules.evaluations.public_review import public_review_dataset
from app.services import evaluations as service
from app.services.audit import audit

router = APIRouter(prefix='/evaluations', tags=['专家评测'])


# 返回当前用户可评测的专家、模型、评分维度与评测队列在线状态。
@router.get('/options')
def options(db: DB, ctx: CTX):
    return service.options(db, ctx)


# 按来源选择合成样题或随应用发布的公开评审数据，作为建库起点。
@router.get('/starter')
def starter(ctx: CTX, source: Literal['synthetic', 'marine-public', 'rag-public'] = 'synthetic'):
    from app.api.deps import require
    require(ctx, 'evaluations:manage_datasets')
    return starter_dataset() if source == 'synthetic' else public_review_dataset(source)


# 在当前成员的私有评测题库中搜索和分页，返回与筛选条件一致的总数。
@router.get('/datasets')
def datasets(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
             q: str = Query('', max_length=160)):
    from app.api.deps import require
    require(ctx, 'evaluations:read')
    query = select(Dataset).where(Dataset.org_id == ctx.org_id, Dataset.owner_id == ctx.member.id)
    if q.strip():
        query = query.where(Dataset.name.icontains(q.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    return {'items': [service.dataset_public(d) for d in db.scalars(query.order_by(Dataset.created_at.desc(), Dataset.id.desc())
        .offset((page - 1) * page_size).limit(page_size))], 'total': total, 'page': page, 'page_size': page_size}


# 发布不可变的题库版本，记录题目数量和操作审计并返回版本详情。
@router.post('/datasets', status_code=201)
def publish(body: DatasetInput, request: Request, db: DB, ctx: CTX):
    row = service.publish_dataset(db, ctx, body)
    audit(db, ctx, request, 'evaluation.dataset.published', 'eval_dataset', row.id, {'version': row.version, 'cases': len(row.cases)})
    return service.dataset_public(row, True)


# 验证题库所有者后返回指定版本及其题目明细。
@router.get('/datasets/{ident}')
def dataset(ident: UUID, db: DB, ctx: CTX):
    return service.dataset_public(service.own(db, ctx, Dataset, ident), True)


# 按当前组织、所有者和搜索条件分页列出评测运行，支持筛选基线。
@router.get('/runs')
def runs(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
         q: str = Query('', max_length=160), baseline_only: bool = False):
    from app.api.deps import require
    require(ctx, 'evaluations:read')
    query = select(Run).where(Run.org_id == ctx.org_id, Run.owner_id == ctx.member.id)
    if q.strip():
        query = query.where(Run.title.icontains(q.strip(), autoescape=True))
    if baseline_only:
        query = query.where(Run.is_baseline.is_(True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    return {'items': [service.run_public(db, r) for r in db.scalars(query.order_by(Run.created_at.desc(), Run.id.desc())
        .offset((page - 1) * page_size).limit(page_size))], 'total': total, 'page': page, 'page_size': page_size}


# 提交评测服务创建运行及各试次任务，记录审计并返回运行详情。
@router.post('/runs', status_code=201)
def create(body: RunInput, request: Request, db: DB, ctx: CTX):
    row = service.create_run(db, ctx, body)
    audit(db, ctx, request, 'evaluation.run.created', 'eval_run', row.id)
    return service.run_public(db, row, True)


# 只读取当前成员拥有的运行，并附上试次信息供查看进度。
@router.get('/runs/{ident}')
def detail(ident: UUID, db: DB, ctx: CTX):
    return service.run_public(db, service.own(db, ctx, Run, ident), True)


# 取消指定评测运行及尚未完成的工作，审计后返回实际状态。
@router.post('/runs/{ident}/cancel')
def cancel(ident: UUID, request: Request, db: DB, ctx: CTX):
    row = service.cancel(db, ctx, ident)
    audit(db, ctx, request, 'evaluation.run.cancelled', 'eval_run', row.id)
    return service.run_public(db, row, True)


# 批准符合条件的评测运行为基线，保存审批记录并返回更新后的运行。
@router.post('/runs/{ident}/baseline')
def baseline(ident: UUID, request: Request, db: DB, ctx: CTX):
    row = service.set_baseline(db, ctx, ident)
    audit(db, ctx, request, 'evaluation.baseline.approved', 'eval_run', row.id)
    return service.run_public(db, row, True)


# 按服务端兼容性规则将当前运行与指定的私有基线进行比较。
@router.get('/runs/{ident}/compare')
def compare(ident: UUID, baseline_id: UUID, db: DB, ctx: CTX):
    return service.compare(db, ctx, ident, baseline_id)


# 汇总题库、运行、各试次结果和人工复核历史，组成可追溯的评测报告。
@router.get('/runs/{ident}/report')
def report(ident: UUID, db: DB, ctx: CTX):
    row = service.own(db, ctx, Run, ident)
    result = service.run_public(db, row, True)
    result['report_scope'] = '审稿沙箱代理断言与人工复核；不等同于生产端到端认证或专业录用概率。'
    result['dataset'] = service.dataset_public(service.own(db, ctx, Dataset, row.dataset_id), True)
    for item, trial in zip(result['trials'], service.trials_for(db, row), strict=True):
        item.update(service.trial_public(trial, title=item['title'], detail=True))
        item['reviews'] = [dict(revision=r.revision, decision=r.decision, scores=r.scores, comment=r.comment,
            created_at=r.created_at) for r in db.scalars(select(Review).where(Review.trial_id == trial.id).order_by(Review.revision))]
        item['events'] = [dict(sequence=e.sequence, type=e.type, data=e.data, created_at=e.created_at)
            for e in db.scalars(select(Event).where(Event.trial_id == trial.id).order_by(Event.sequence))]
    return result


# 核对试次所有权，补充对应题目及历次人工复核记录。
@router.get('/trials/{ident}')
def trial(ident: UUID, db: DB, ctx: CTX):
    row = service.own(db, ctx, Trial, ident)
    run = service.own(db, ctx, Run, row.run_id)
    case = next(c for c in service.own(db, ctx, Dataset, run.dataset_id).cases if c['id'] == row.case_id)
    result = service.trial_public(row, title=case['title'], detail=True)
    result['case'] = case
    result['reviews'] = [dict(revision=r.revision, decision=r.decision, scores=r.scores, comment=r.comment)
        for r in db.scalars(select(Review).where(Review.trial_id == row.id).order_by(Review.revision))]
    return result


# 按序号游标增量返回指定试次的事件，支持客户端续读执行轨迹。
@router.get('/trials/{ident}/events')
def events(ident: UUID, db: DB, ctx: CTX, after_sequence: int = Query(0, ge=0)):
    row = service.own(db, ctx, Trial, ident)
    items = list(db.scalars(select(Event).where(Event.trial_id == row.id, Event.sequence > after_sequence)
        .order_by(Event.sequence).limit(100)))
    return {'items': [dict(sequence=e.sequence, type=e.type, data=e.data, created_at=e.created_at) for e in items],
            'last_sequence': items[-1].sequence if items else after_sequence, 'event_sequence': row.event_sequence}


# 提交当前试次的人工复核并审计，返回含复核结果的试次详情。
@router.post('/trials/{ident}/reviews')
def review(ident: UUID, body: ReviewInput, request: Request, db: DB, ctx: CTX):
    row = service.review(db, ctx, ident, body)
    audit(db, ctx, request, 'evaluation.trial.reviewed', 'eval_trial', row.id,
          {'revision': row.review_revision, 'decision': body.decision})
    return service.trial_public(row, detail=True)
