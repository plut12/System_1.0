"""管理评测数据集和运行快照，记录试次复核、基线批准及对比结果。"""
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update

from app.api.deps import require
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.catalog import Agent, ExpertRelease
from app.models.entities import Membership, ModelConfig
from app.models.evaluations import (EvaluationDataset as Dataset, EvaluationRun as Run, EvaluationTrial as Trial,
    EvaluationJob as Job, EvaluationReview as Review)
from app.modules.evaluations.contracts import ADAPTER_VERSION, GRADER_VERSION, DIMENSIONS
from app.modules.evaluations.grading import aggregate
from app.services import definition_catalog as definitions
from app.services import expert_releases
from app.services.agent_runs import model_stamp
from app.services.authorization import fresh_actor

REQUIRED = {'evaluations:run', 'evaluations:read', 'agents:use', 'skills:use'}
TERMINAL = {'completed', 'failed', 'cancelled'}


# 将排序后的 JSON 内容计算为 SHA-256，使题库与执行快照可以按相同规则核对。
def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


# 直接对评测执行路径上列出的源码字节求哈希，再合成运行摘要；这些文件的注释变化也会改变评测版本标识。
def runtime_digest():
    root = Path(__file__).resolve().parents[1]
    files = ['modules/evaluations/sandbox.py', 'modules/evaluations/action_schema.py',
             'modules/evaluations/grading.py', 'modules/evaluations/contracts.py',
             'modules/agents/loop_model.py', 'modules/agents/harness.py', 'modules/agents/loop_contracts.py',
             'modules/agents/decision_schema.py', 'modules/agents/loop_tools.py', 'modules/workbuddy/runtime.py',
             'integrations/chat_stream.py', 'integrations/models.py', 'services/evaluations.py',
             'workers/evaluation_worker.py']
    return digest({name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files})


# 导入模块时固定执行代码摘要，避免旧进程用新磁盘文件的摘要为自身背书。
# 仅描述来源的类型独立存放，不参与执行摘要计算。
LOADED_RUNTIME_DIGEST = runtime_digest()


# 校验读取权限后按组织、成员和标识定位私有资产；更新路径可同时加行锁。
def own(db, ctx, model, ident, *, lock=False):
    require(ctx, 'evaluations:read')
    query = select(model).where(model.id == ident, model.org_id == ctx.org_id, model.owner_id == ctx.member.id)
    item = db.scalar(query.with_for_update() if lock else query)
    if item is None:
        fail(404, 'EVALUATION_NOT_FOUND', '评测资产不存在或无权访问')
    return item


# 返回当前身份确实可执行的专家、可用聊天模型、评分维度及评测进程心跳。
def options(db, ctx):
    require(ctx, 'evaluations:read')
    agents = db.scalars(select(Agent).where(Agent.org_id == ctx.org_id, Agent.executor_key == 'workbuddy',
        Agent.is_enabled, Agent.is_visible, Agent.deleted_at.is_(None)).order_by(Agent.name))
    models = db.scalars(select(ModelConfig).where(ModelConfig.org_id == ctx.org_id, ModelConfig.model_type == 'chat',
        ModelConfig.is_enabled).order_by(ModelConfig.name))
    from app.integrations.cache import cache
    try:
        online = bool(cache.get('hg:v1:evaluation-worker:heartbeat'))
    except Exception:
        online = False
    entries = []
    for row in agents:
        versions = []
        for released in db.scalars(select(ExpertRelease).where(
                ExpertRelease.org_id == ctx.org_id, ExpertRelease.agent_id == row.id, ExpertRelease.revoked_at.is_(None))
                .order_by(ExpertRelease.release_no.desc())):
            if released.snapshot['card']['expert_type'] != 'agent':
                continue
            try:
                expert_releases.checked_profile(db, row, released, ctx.permissions)
            except ModelCallError:
                continue
            versions.append(expert_releases.summary(released))
        if row.published_release_id and not versions:
            continue
        if not row.published_release_id and not definitions.executable(row, definitions.linked(db, row), ctx.permissions):
            continue
        current = next((item for item in versions if item['release_id'] == str(row.published_release_id)), None)
        entries.append({'id': str(row.id), 'key': row.key, 'name': current['display_name'] if current else row.name,
                        'version': row.version, 'current_release_id': current['release_id'] if current else None,
                        'releases': versions})
    return {'agents': entries,
        'models': [{'id': str(m.id), 'name': m.name} for m in models], 'worker_online': online,
        'adapter_version': ADAPTER_VERSION, 'grader_version': GRADER_VERSION, 'dimensions': list(DIMENSIONS),
        'scope': '审稿沙箱：仅本次论文材料、冻结Skill和包内资料，无生产文件、记忆或联网权限。'}


# 锁定成员行以串行分配系列版本，将题目快照和摘要写入新记录，已有版本保持只读。
def publish_dataset(db, ctx, body):
    ctx = fresh_actor(db, ctx, 'evaluations:manage_datasets', shared=True)
    require(ctx, 'evaluations:read')
    # 串行分配题库版本号，已发布的清单保持原值。
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    version, series = 1, body.series_id or uuid4()
    if body.series_id:
        previous = db.scalar(select(Dataset).where(Dataset.org_id == ctx.org_id, Dataset.owner_id == ctx.member.id,
            Dataset.series_id == series).order_by(Dataset.version.desc()).limit(1))
        if not previous:
            fail(404, 'EVALUATION_NOT_FOUND', '题库系列不存在或无权访问')
        version = previous.version + 1
    cases = [case.model_dump(mode='json') for case in body.cases]
    row = Dataset(org_id=ctx.org_id, owner_id=ctx.member.id, series_id=series, version=version, name=body.name,
        description=body.description, cases=cases, manifest_hash=digest(cases), grader_version=GRADER_VERSION)
    db.add(row)
    db.flush()
    return row


# 组装题库版本和题量等公开字段，仅在详情请求时附加题目内容。
def dataset_public(row, detail=False):
    result = {key: getattr(row, key) for key in ('id', 'series_id', 'version', 'name', 'description', 'manifest_hash', 'grader_version', 'created_at')}
    result['case_count'] = len(row.cases)
    if detail:
        result['cases'] = row.cases
    return result


# 对照题库摘要、适配器、评分规则及执行代码摘要，判断两次运行能否作为同口径对比。
def compatible(left, right):
    return all(left.snapshot.get(key) == right.snapshot.get(key) for key in
               ('dataset_hash', 'adapter_version', 'grader_version', 'runtime_digest'))


# 在成员锁下核对权限与请求幂等性，固定题库、模型和专家快照，再按用例和重复次数创建试次与队列记录。
def create_run(db, ctx, body):
    ctx = fresh_actor(db, ctx, 'evaluations:run', shared=True)
    if not REQUIRED.issubset(ctx.permissions):
        fail(403, 'FORBIDDEN', '需要评测、专家与Skill使用权限')
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    exclude = {'client_request_id'}
    if body.expert_release_id is None:
        exclude.add('expert_release_id')
    stamp = digest(body.model_dump(mode='json', exclude=exclude))
    previous = db.scalar(select(Run).where(Run.org_id == ctx.org_id, Run.owner_id == ctx.member.id,
        Run.client_request_id == body.client_request_id))
    if previous:
        if previous.request_digest != stamp:
            fail(409, 'EVALUATION_REQUEST_CONFLICT', '相同请求编号不能创建不同评测')
        return previous
    dataset = own(db, ctx, Dataset, body.dataset_id)
    if runtime_digest() != LOADED_RUNTIME_DIGEST:
        fail(409, 'EVALUATION_RUNTIME_RESTART_REQUIRED', '执行代码已更新，请重启API和评测Worker后创建新批次')
    if dataset.grader_version != GRADER_VERSION:
        fail(409, 'EVALUATION_GRADER_CHANGED', '请以当前评分规则发布新题库版本')
    agent = db.scalar(select(Agent).where(Agent.id == body.agent_id, Agent.org_id == ctx.org_id))
    model = db.scalar(select(ModelConfig).where(ModelConfig.id == body.model_id, ModelConfig.org_id == ctx.org_id))
    if not agent or agent.executor_key != 'workbuddy' or agent.deleted_at or not agent.is_visible or not agent.is_enabled:
        fail(409, 'EVALUATION_ADAPTER_UNSUPPORTED', '审稿沙箱目前支持已导入的WorkBuddy专家')
    expert_releases.lock_agent(db, ctx.org_id, agent.id, shared=True)
    db.refresh(agent)
    if agent.deleted_at or not agent.is_visible or not agent.is_enabled or agent.executor_key != 'workbuddy':
        fail(409, 'AGENT_UNAVAILABLE', '专家已隐藏、停用或不可用')
    release_id = body.expert_release_id or agent.published_release_id
    if release_id:
        release = expert_releases.own(db, agent, release_id)
        if release.snapshot['card']['expert_type'] != 'agent':
            fail(409, 'EVALUATION_ADAPTER_UNSUPPORTED', '当前评测沙箱支持单专家发布版，团队请通过会话任务验收')
        profile = expert_releases.profile(db, agent, release, ctx.permissions)
    else:
        profile = definitions.snapshot(db, agent, ctx.permissions)
    if not model or not model.is_enabled or model.model_type != 'chat':
        fail(409, 'MODEL_UNAVAILABLE', '请选择本组织已启用的对话模型')
    snapshot = {'adapter_version': ADAPTER_VERSION, 'grader_version': GRADER_VERSION, 'runtime_digest': runtime_digest(),
        'dataset_hash': dataset.manifest_hash, 'dataset_name': dataset.name, 'dataset_version': dataset.version,
        'profile': profile, 'model': model_stamp(model), 'model_id': str(model.id),
        'environment': 'per-trial-memory-sandbox', 'seed_supported': False, 'model_artifact_pinned': False}
    snapshot['hash'] = digest(snapshot)
    config = body.model_dump(mode='json', exclude={'client_request_id', 'dataset_id', 'agent_id', 'model_id', 'title', 'baseline_id', 'expert_release_id'})
    row = Run(org_id=ctx.org_id, owner_id=ctx.member.id, client_request_id=body.client_request_id,
        request_digest=stamp, dataset_id=dataset.id, baseline_id=body.baseline_id, agent_id=agent.id, model_id=model.id,
        execution_epoch=ctx.member.execution_epoch, title=body.title, snapshot=snapshot, config=config)
    if body.baseline_id:
        baseline = own(db, ctx, Run, body.baseline_id)
        if baseline.status != 'completed' or not baseline.is_baseline or not compatible(row, baseline):
            fail(409, 'EVALUATION_BASELINE_INCOMPATIBLE', '基线须已批准且使用相同题库清单、评分规则和执行环境')
    db.add(row)
    db.flush()
    for case in dataset.cases:
        for index in range(1, body.trials + 1):
            trial = Trial(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, case_id=case['id'], trial_index=index)
            db.add(trial)
            db.flush()
            db.add(Job(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, trial_id=trial.id))
    db.flush()
    refresh(db, row)
    return row


# 按运行的组织与所有者取回其全部试次，使用稳定顺序以便报告与基线逐项比对。
def trials_for(db, row):
    return list(db.scalars(select(Trial).where(Trial.run_id == row.id, Trial.org_id == row.org_id,
        Trial.owner_id == row.owner_id).order_by(Trial.case_id, Trial.trial_index)))


# 汇总试次终态及各试次的最新人工复核，更新整次运行的指标、结论和结束时间。
def refresh(db, row):
    trials = trials_for(db, row)
    latest = {r.trial_id: r for r in db.scalars(select(Review).where(Review.run_id == row.id).order_by(Review.revision))}
    reviews = {key: value.decision for key, value in latest.items()}
    row.metrics, row.verdict = aggregate(trials, row.config['trials'], reviews)
    row.metrics['quality_score'] = sum(sum(r.scores.values()) / 25 * 100 for r in latest.values()) / len(latest) if latest else None
    if row.metrics['finished'] == row.metrics['planned']:
        if row.status != 'cancelled':
            row.status = 'completed'
        row.finished_at = row.finished_at or datetime.now(UTC)


# 整理运行摘要和可公开的快照字段；详情模式补充试次、题目标题与复核信息。
def run_public(db, row, detail=False):
    result = {key: getattr(row, key) for key in ('id', 'title', 'dataset_id', 'agent_id', 'model_id', 'baseline_id',
        'status', 'verdict', 'metrics', 'is_baseline', 'config', 'created_at', 'started_at', 'finished_at')}
    stamp = row.snapshot
    result['snapshot'] = {**{k: v for k, v in stamp.items() if k != 'profile'},
        'agent': {k: stamp['profile'].get(k) for k in ('id', 'key', 'name', 'version', 'executor_key')},
        'expert_release': stamp['profile'].get('expert_release'),
        'skills': [{k: s.get(k) for k in ('key', 'name', 'version', 'sha256')} for s in stamp['profile'].get('skills', [])],
        'package_sha256': stamp['profile'].get('package', {}).get('sha256')}
    if detail:
        titles = {c['id']: c['title'] for c in db.get(Dataset, row.dataset_id).cases}
        trials = trials_for(db, row)
        result['trials'] = [trial_public(t, title=titles.get(t.case_id)) for t in trials]
        if row.status not in TERMINAL:
            latest = {r.trial_id: r.decision for r in db.scalars(select(Review).where(Review.run_id == row.id).order_by(Review.revision))}
            result['metrics'], _ = aggregate(trials, row.config['trials'], latest)
    return result


# 返回试次的状态、评分和用量，详情模式才附加正文、规则结果等较大的字段。
def trial_public(row, *, title=None, detail=False):
    result = {key: getattr(row, key) for key in ('id', 'run_id', 'case_id', 'trial_index', 'status', 'outcome', 'error_code',
        'grades', 'usage', 'review_revision', 'event_sequence', 'started_at', 'finished_at')}
    result['title'] = title
    if detail:
        result.update(output=row.output, artifacts=row.artifacts)
    return result


# 在锁内取消仍在等待或执行的任务和试次，再重新汇总运行状态；终态运行可直接返回。
def cancel(db, ctx, ident):
    ctx = fresh_actor(db, ctx, 'evaluations:run', shared=True)
    row = own(db, ctx, Run, ident, lock=True)
    if row.status in TERMINAL:
        return row
    now = datetime.now(UTC)
    row.status, row.finished_at = 'cancelled', now
    db.execute(update(Job).where(Job.run_id == row.id, Job.status.in_(['queued', 'running']))
        .values(status='cancelled', lease_token=None, lease_until=None))
    db.execute(update(Trial).where(Trial.run_id == row.id, Trial.status.in_(['queued', 'running']))
        .values(status='cancelled', outcome='cancelled', finished_at=now))
    db.flush()
    refresh(db, row)
    return row


# 检查修订、试次状态和基线保护后追加人工复核，随后按最新复核重新计算结果。
def review(db, ctx, ident, body):
    ctx = fresh_actor(db, ctx, 'evaluations:review', shared=True)
    trial = own(db, ctx, Trial, ident)
    run = own(db, ctx, Run, trial.run_id, lock=True)
    trial = own(db, ctx, Trial, ident, lock=True)
    if trial.status != 'completed':
        fail(409, 'EVALUATION_NOT_REVIEWABLE', '只有完成执行的试次可进行质量复核')
    if trial.review_revision != body.expected_revision:
        fail(409, 'EVALUATION_REVIEW_CONFLICT', '复核记录已变化，请刷新后重试')
    if body.decision == 'pass' and any(not g['passed'] for g in trial.grades if g['required']):
        fail(409, 'EVALUATION_ASSERTIONS_FAILED', '必需自动断言未通过，不能直接授予通过结论')
    trial.review_revision += 1
    trial.outcome = 'pass' if body.decision == 'pass' else 'quality_fail'
    db.add(Review(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, trial_id=trial.id,
        revision=trial.review_revision, decision=body.decision, scores=body.scores, comment=body.comment))
    db.flush()
    # 基线获批后，后续复核不能更改已批准的记录。
    if run.is_baseline:
        fail(409, 'EVALUATION_BASELINE_LOCKED', '已批准基线不可改写复核；请创建新批次')
    refresh(db, run)
    return trial


# 在成员锁内复核批准条件并将运行标为基线，保留已批准的历史记录。
def set_baseline(db, ctx, ident):
    ctx = fresh_actor(db, ctx, 'evaluations:manage_baselines', shared=True)
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    row = own(db, ctx, Run, ident, lock=True)
    refresh(db, row)
    if row.status != 'completed' or row.verdict != 'pass':
        fail(409, 'EVALUATION_BASELINE_NOT_READY', '基线必须完整执行、通过必需断言并完成全部人工复核')
    # 审批永久保留，新增基线不会解锁此前已批准的复核结果。
    row.is_baseline = True
    return row


# 核对题库、评分器和执行代码兼容后，以用例和重复序号配对候选与基线试次，连同两次运行摘要返回。
def compare(db, ctx, ident, baseline_id):
    row, baseline = own(db, ctx, Run, ident), own(db, ctx, Run, baseline_id)
    if not baseline.is_baseline or not compatible(row, baseline) or row.config['trials'] != baseline.config['trials']:
        fail(409, 'EVALUATION_COMPARISON_INCOMPATIBLE', '比较需要相同题库、执行环境、评分规则及每题试次数')
    pairs = []
    left = {(t.case_id, t.trial_index): t for t in trials_for(db, baseline)}
    for trial in trials_for(db, row):
        previous = left.get((trial.case_id, trial.trial_index))
        pairs.append({'case_id': trial.case_id, 'trial_index': trial.trial_index,
            'baseline': trial_public(previous) if previous else None, 'candidate': trial_public(trial)})
    return {'baseline': run_public(db, baseline), 'candidate': run_public(db, row), 'pairs': pairs,
            'note': '小样本逐任务对比，不作统计显著性或生产安全认证。'}
