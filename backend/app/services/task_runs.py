"""自规划任务的事务边界；模型和网络调用全部发生在事务之外。"""
import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.core.secrets import decrypt_api_key
from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import (
    Conversation,
    FileAsset,
    Membership,
    Message,
    MessageAttachment,
    ModelConfig,
)
from app.models.tasks import TaskAction, TaskEvent, TaskJob, TaskRun
from app.modules.agents import execution_budget, funding_policy, research_budget, research_coverage, turn_capabilities
from app.modules.agents.loop_contracts import (
    INITIAL_ROUND_LIMIT,
    MAX_ROUND_LIMIT,
    round_limit,
)
from app.modules.agents.planning_runtime import refresh_runtime, upgrade_state
from app.modules.skills import guided
from app.services import execution_access as access
from app.services import execution_policy, skill_market, team_runs
from app.services.agent_runs import model_stamp, permissions
from app.services.authorization import fresh_actor, organization_lock

TERMINAL = {'completed', 'failed', 'cancelled'}
WAITING = {'waiting_input', 'waiting_plan', 'waiting_tool'}
REQUIRED = {'chat:use', 'agents:use'}


# 使用受控错误说明解释失败原因，不暴露上游响应或内部堆栈。
def failure_message(code, details=None):
    if code and code.startswith('CODE_'):
        from app.modules.agents.code_tasks import failure
        return failure(code)
    if code in {'AGENT_MODEL_TIMEOUT', 'MODEL_TIMEOUT'}:
        measured = (details or {}).get('stage_timeout_ms')
        limit = measured / 1000 if type(measured) in (int, float) else get_settings().agent_model_timeout_seconds
        if (details or {}).get('previous_finish_reason') in {'length', 'limit'}:
            return f'模型输出截断，自动重试仍未在本阶段 {limit:g} 秒内返回完整结果。已保留检查点，可继续重试。'
        return f'模型在 {limit:g} 秒内未返回完整结果，已保留检查点，可稍后重试。'
    return {
        **access.MESSAGES,
        'INTEGRATION_REVOKED': '外部来源授权已失效，或所选账号、仓库及模型的权限已变化，请重新选择。',
        'INTEGRATION_CHECK_FAILED': '外部服务暂时不可用，请稍后重试。',
        'LARK_DENIED': '飞书拒绝了本次操作。已停止继续尝试，请核对飞书应用权限、个人授权和目标访问范围。',
        'LARK_SEND_SCOPE_MISSING': '飞书尚未授予以本人身份发送消息的权限。请先补充发送权限，再核对正文并确认。',
        'LARK_OUTCOME_UNKNOWN': '飞书未返回可靠回执，请先在飞书核对操作结果。系统不会自动重发。',
        'INTEGRATION_EXPERT': '当前专家未获准使用所选外部动作。',
        'CAPABILITY_MATERIAL_LIMIT': '材料超过单次处理范围，请分段提交。',
        'CAPABILITY_SOURCE_UNAVAILABLE': '原回复或关联资料不可用，请重新选择。',
        'CAPABILITY_DENIED': '你已拒绝本次操作。',
        'EXECUTION_POLICY_DENIED': '当前执行能力或组织策略已收紧，已停止操作。请检查权限或以默认权限新建任务。',
        'EXECUTION_APPROVAL_REQUIRED': '组织策略已改变，需要重新确认当前操作；可从检查点重试。',
        'TASK_APPROVAL_REQUIRED': '当前操作需要重新确认许可；可从检查点重试。',
        'EXECUTION_POLICY_UNSUPPORTED': '执行权限协议不兼容，请更新执行器。',
        'TASK_TIMEOUT': '本段执行达到时间上限，已完成步骤保留，可从检查点继续。',
        'TASK_STORAGE_FAILED': '文件上传失败，已保留生成的正文检查点；可从检查点重试保存。',
        'TASK_PUBLICATION_FAILED': '文件发布入库失败，已保留正文检查点；可从检查点重试保存。',
        'TASK_ARTIFACT_FAILED': '文件处理失败，已保留正文检查点和安全阶段诊断；可从检查点重试。',
        'TASK_CONTEXT_TOO_LARGE': '必要任务输入超出模型上下文容量。已保存检索与文件，可整理已有资料后重试；若要求与计划本身过长，需缩小范围或使用更大上下文的模型新建任务。',
        'AGENT_CONTEXT_TOO_LARGE': '模型输入与结构纠正所需空间超过预算，已有成果已保存，可整理已有资料后重试。',
        'TASK_NO_PROGRESS': '连续操作未增加新证据或产物，已停止重复执行。请查看现有资料和缺口后再决定是否继续。',
        'HANDOFF_SOURCE_CHANGED': '引用来源的权限或版本已变化，请重新查证后创建报告。',
        'HANDOFF_CITATION_MISMATCH': '报告引用与所选材料不一致，未发布本次稿件，可重试生成。',
        'TASK_DOCUMENT_CHANGED': '待审查或交付的文稿文件已改变或不可用，旧审查不能用于当前版本。',
        'TASK_FILE_PARSE_FAILED': '指定文件未能解析，已停止本次规划。请更换文件或移除该项后重新提交。',
        'TASK_ATTACHMENT_UNAVAILABLE': '附件已删除、不可访问或版本改变，请重新选择文件启动任务；已有产物和检查点保留。',
        'TASK_FILE_UNAVAILABLE': '当前文件不在本任务可读取的范围内，请检查项目条目、文件状态与访问权限。',
        'WORKSPACE_ARCHIVED': '任务启动时的项目工作空间已归档。恢复该空间后可重试。',
        'TASK_STEP_LIMIT': '本段执行预算已用完，已完成步骤和检索记录已保留。',
        'TASK_REVIEW_NOT_CONVERGED': '定向修改后仍未通过原验收要求，已停止重复修订。请查看检查缺口和保留的草稿。',
        'TASK_CLOSING_ACTION': '收尾阶段未能按已有证据完成交付，已停止重复检索或审阅；任务文件已保留。',
        'TASK_RESEARCH_LIMIT': '检索预算已结束，已有资料已保留；请整理文稿或说明具体资料缺口。',
        'TASK_SYNTHESIS_REQUIRED': '检索已结束，下一步需要保存实际文稿或明确资料缺口，不能继续重复调度。',
        'TASK_MODEL_CHANGED': '任务使用的模型配置已改变或停用，请使用当前模型新建任务。',
        'AGENT_INVALID_OUTPUT': '模型输出未符合动作格式，经过一次纠正仍无法执行，可重试或更换模型。',
        'AGENT_OUTPUT_TRUNCATED': '模型输出达到本阶段长度上限，尚未形成完整结果；已有文件和检查点已保留，可从检查点重试。',
        'AGENT_RESPONSE_INCOMPLETE': '模型响应在完成前中断；已有文件和检查点已保留，可检查模型连接后从检查点重试。',
        'TASK_ACCESS_REVOKED': '当前执行权限或会话状态已改变，请检查权限后再继续。',
        'EXPERT_RELEASE_REVOKED': '此专家发布版本已撤回，请选择可用版本新建会话。',
        'SKILL_RELEASE_REVOKED': '此技能发布版本已撤回，请选择可用版本重新提交。',
        'SKILL_RELEASE_UNAVAILABLE': '此技能暂无可用发布版本。',
        'SKILL_DISABLED': '所选技能已停用或归档。',
        'SKILL_PERMISSION_REQUIRED': '当前账号的技能使用权限已变化。',
        'SKILL_OUTPUT_INVALID': '交付未通过技能版本规定的文件或结构校验。',
        'SKILL_REQUIRED_TOOL_UNAVAILABLE': '组织策略限制了技能必需的工具或交付审阅。',
        'SANDBOX_OUTCOME_UNKNOWN': 'Runner 尚未确认原执行结果，请先核查原尝试。',
        'SANDBOX_INVALID_RESULT': 'CSV 数据或产物未通过格式检查。',
        'SANDBOX_DEADLINE': '隔离计算已达到执行截止时间。',
        'SANDBOX_ISOLATION_UNAVAILABLE': 'Runner 无法建立规定的隔离执行环境。',
        'SANDBOX_UNAVAILABLE': 'Runner 暂不可用，请检查隔离执行服务。',
        'SANDBOX_BUSY': 'Runner 容量持续不足，可从检查点重试。',
        'SANDBOX_DELIVERY_CHANGED': '项目绑定的设备交付范围已变化。',
        'SANDBOX_SCOPE_DISABLED': '所选项目或设备范围尚未开放，请从个人会话选择附件。',
        'SANDBOX_PROFILE_CHANGED': '隔离执行环境已升级，请重新创建任务。',
        'SANDBOX_INPUT_INVALID': '所选 CSV 原件不可用或已变更，请重新选择。',
        'AGENT_DEFINITION_DISABLED': '专家已停用、归档或实现包不可用。',
        'AGENT_SKILL_DISABLED': '专家关联的技能已停用或其使用权限已变化。',
        'TEAM_REQUIRED_MEMBER_FAILED': '必要成员任务未完成。已保存完成项与失败原因。',
        'TASK_REFLECTION_ARGUMENTS': '模型未正确提交用于独立检查的候选正文，经过有限纠正仍未完成；请从检查点重试。',
        'TASK_TOOL_ARGUMENTS': '模型提交的能力名称或参数不符合执行约定，经过有限纠正仍未完成；请查看执行记录并从检查点重试。',
        'TASK_WORKER_LOST': '后台执行器多次中断，已完成步骤保留，请重试。',
        'MODEL_UPSTREAM_ERROR': '模型服务暂时不可用，已保存检查点，请稍后重试。',
        'MODEL_RATE_LIMITED': '模型服务正在限流，已保存检查点，请稍后重试。',
        'MODEL_AUTH_FAILED': '模型服务认证失败，请在模型库核对 API Key 并测试连接。',
        'MODEL_ACCESS_DENIED': '模型服务拒绝访问（HTTP 403），请核对该模型的使用权限和服务商访问限制。',
        'MODEL_SECRET_UNAVAILABLE': '当前模型密钥无法读取，请联系管理员在模型库重新配置。',
        'MODEL_CONNECTION_FAILED': '无法连接模型服务，请检查模型地址、网络和服务状态。',
        'MODEL_CONNECT_TIMEOUT': '连接模型服务超时，请检查模型地址和网络。',
    }.get(code, '任务执行未完成，已完成步骤已保存，可查看执行记录并从检查点重试。')


# 将“有预算可重试”和“仅能进行一次有限收尾”区分，前端不再展示必然被拒绝的重试入口。
def recovery_options(run):
    if '_code' in run.request:
        from app.modules.agents.code_tasks import can_resume
        retry = can_resume(run)
        return {'can_retry': retry, 'retry_mode': 'retry' if retry else None}
    if '_sandbox_input' in run.request:
        from app.modules.agents.sandbox_execution import accepting
        if not accepting():
            return {'can_retry': False, 'retry_mode': None}
    if '_sandbox_input' in run.request and (run.request['_sandbox_input'].get('protocol') != 2
            or run.last_error_code in {'SANDBOX_PROFILE_CHANGED', 'SANDBOX_DELIVERY_CHANGED', 'SANDBOX_INPUT_INVALID',
                                        'TASK_FILE_UNAVAILABLE', 'SANDBOX_INVALID_RESULT'}):
        return {'can_retry': False, 'retry_mode': None}
    if run.status != 'failed' or run.last_error_code in {'CAPABILITY_DENIED', 'HANDOFF_SOURCE_CHANGED', 'EXECUTION_REVOKED', 'LARK_OUTCOME_UNKNOWN', 'LARK_DENIED',
            'TASK_MODEL_CHANGED', 'TASK_ACCESS_REVOKED', 'TASK_REVIEW_NOT_CONVERGED', 'TASK_CLOSING_ACTION',
            'TASK_ATTACHMENT_UNAVAILABLE', 'EXPERT_RELEASE_REVOKED', 'SKILL_RELEASE_REVOKED', 'SKILL_VERSION_CHANGED'}:
        return {'can_retry': False, 'retry_mode': None}
    if run.rounds < round_limit(run.state):
        return {'can_retry': True, 'retry_mode': 'compact' if run.last_error_code in {'TASK_CONTEXT_TOO_LARGE', 'AGENT_CONTEXT_TOO_LARGE'} else 'retry'}
    if (run.rounds < MAX_ROUND_LIMIT and not run.state.get('closing_retry_used')
            and run.state.get('artifacts') and run.state.get('approved_version') == run.state.get('plan_version')):
        return {'can_retry': True, 'retry_mode': 'finish'}
    if (run.rounds < MAX_ROUND_LIMIT and run.last_error_code == 'TASK_STEP_LIMIT'
            and (research_budget.enabled(run.state) or run.request.get('attachments')) and not run.state.get('research_retry_used')
            and (run.state.get('_source_keys') or research_budget.progress(run.state).get('unique_sources')
                 or run.state.get('_has_material_evidence') or run.request.get('attachments'))
            and run.state.get('approved_version') == run.state.get('plan_version')):
        return {'can_retry': True, 'retry_mode': 'synthesize'}
    return {'can_retry': False, 'retry_mode': None}


# 检查通过且清单完成便直接提交已检查正文，不再花一轮让模型复制、改写或追加“可选”审阅。
def complete_reviewed(db, run, job, state):
    if (run.status == 'completed' or not state.get('reviewed') or not state.get('reviewed_content')
            or state.get('pending_action_id') or not state.get('tasks')
            or any(item['status'] != 'completed' for item in state['tasks'])
            or state.get('approved_version') != state.get('plan_version')):
        return False
    if run.request.get('require_attachment_reads'):
        required = {item['id'] for item in run.request['attachments']}
        if not required.issubset(state.get('_attachments_read', [])):
            raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '尚有指定附件未成功读取，请重新检查材料')
    checked = state.get('reviewed_file')
    if checked:
        artifact = db.get(FileAsset, UUID(checked['file_id']))
        if (not artifact or artifact.org_id != run.org_id or artifact.owner_id != run.owner_id
                or artifact.status != 'ready' or artifact.sha256 != checked['sha256']
                or artifact.custodian_kb_id or artifact.knowledge_dependencies != run.request.get('knowledge_dependencies', [])):
            raise ModelCallError('TASK_DOCUMENT_CHANGED', '通过检查的文件版本已不可用')
    publish_completion(db, run, job, state, state['reviewed_content'], '原任务清单完成且独立检查通过，已交付检查过的正文')
    return True


def close_reading_review_ready(request, state):
    """Only the initial, single report task may use the reviewed text as completion evidence."""
    from app.modules.agents import close_reading

    tasks = state.get('tasks') or []
    return (close_reading.enabled(request.get('_expert'))
            and request.get('_selection', {}).get('action') in {None, 'expert'}
            and not any(request.get(key) for key in ('handoff', '_connector_grant', '_integration',
                                                     '_sandbox_input', '_code', 'skill_workflow'))
            and state.get('protocol_version', 1) >= 2
            and state.get('approved_version') == state.get('plan_version') == 1
            and state.get('plan_approval') == 'automatic'
            and len(tasks) == 1 and tasks[0]['id'] == 'request'
            and tasks[0]['status'] in {'running', 'completed'}
            and state.get('reviewed') is True and bool(state.get('reviewed_content'))
            and not any(state.get(key) for key in ('pending_action_id', 'approved_action_id', 'pending',
                                                    'reviewed_file', 'artifacts', '_explicit_denied')))


def _complete_close_reading_review(db, run, job, state, allowed):
    from app.modules.agents import close_reading
    from app.modules.agents.loop_memory import durable_context
    from app.modules.agents.loop_tools import check_access

    if not close_reading_review_ready(run.request, state) or guided.bound(run.request):
        return False
    attachments = run.request.get('attachments') or []
    if not attachments:
        return False
    scope = (TaskAction.run_id == run.id, TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id)
    actions = list(db.scalars(select(TaskAction).where(*scope).order_by(TaskAction.position)))
    # This path delivers an in-chat report. Tasks with file outputs or other tools use the existing coordinator.
    if not actions or any(row.status not in {'completed', 'failed'}
            or (row.kind, row.name) not in {('tool', 'read_file'), ('tool', 'load_skill'),
                ('tool', 'read_package_resource'), ('tool', 'record_material_note'), ('reflect', 'reflect')}
            for row in actions):
        return False
    review = actions[-1]
    if (review.kind != 'reflect' or review.status != 'completed' or review.result.get('passed') is not True
            or review.arguments.get('task_id') != 'request'
            or review.arguments.get('candidate') != state['reviewed_content']
            or not state['reviewed_content'].strip()):
        return False
    events = (TaskEvent.run_id == run.id, TaskEvent.org_id == run.org_id, TaskEvent.owner_id == run.owner_id)
    reviewed_at = db.scalar(select(TaskEvent.sequence).where(*events, TaskEvent.type == 'action_finished',
        TaskEvent.data['action_id'].astext == str(review.id)).order_by(TaskEvent.sequence.desc()).limit(1))
    if reviewed_at is None or db.scalar(select(TaskEvent.sequence).where(*events,
            TaskEvent.sequence > reviewed_at, TaskEvent.type.in_(['plan', 'user_response'])).limit(1)) is not None:
        return False
    reads = [row for row in actions if row.name == 'read_file' and row.status == 'completed']
    versions = {(entry['id'], entry.get('sha256')) for entry in attachments}
    if (any((row.result.get('file_id'), row.result.get('sha256')) not in versions for row in reads)
            or not close_reading.fully_read(attachments, durable_context(reads)['file_read_progress'])):
        return False
    check_access(db, run, review, allowed)
    if execution_policy.authorize_task(db, run, review, allowed)['decision'] != 'allow':
        return False
    next_state = copy.deepcopy(state)
    item = next_state['tasks'][0]
    if item['status'] != 'completed':
        changes = [{'task_id': item['id'], 'before': item['status'], 'after': 'completed',
                    'evidence_action_ids': [str(review.id)]}]
        item.update(status='completed', evidence_action_ids=[str(review.id)])
        refresh_runtime(next_state)
        event(db, run, 'update_tasks', {'message': '已根据独立审阅结果完成论文精读清单',
            'stage': 'reviewing', 'changes': changes})
    return complete_reviewed(db, run, job, next_state)


def resume_close_reading_review(job):
    with SessionFactory.begin() as db:
        run, task, allowed = locked(db, job)
        return _complete_close_reading_review(db, run, task, run.state, allowed)


def register_deliveries(db, run, state, selected_action=None):
    """按已审阅版本和直接交付动作登记，章节检查点不会被批量当成成品。"""
    from app.modules.agents import workspace_scope
    if 'workspace' not in run.request:
        return  # 旧运行沿用历史产物格式。
    if '_code' in run.request:
        from app.modules.agents.code_tasks import verify_batch
        verify_batch(db, run, state)
        return
    workspace = run.request.get('workspace')
    checked = state.get('reviewed_file') or {}
    if not checked and selected_action is None:
        state['final_file_ids'] = []
        return
    query = select(TaskAction).where(TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
        TaskAction.run_id == run.id, TaskAction.status == 'completed', TaskAction.kind == 'tool',
        TaskAction.name.in_(['save_markdown', 'assemble_document', 'write_document_section', 'export_document', 'csv_statistics']))
    final, exports, delivered_exports = [], [], set()
    for action in db.scalars(query.order_by(TaskAction.position)):
        meta = action.result.get('file') or {}
        ident = str(action.id)
        reviewed = ident == checked.get('file_id')
        matching_export = (action.name == 'export_document' and checked.get('file_id') is not None
                           and action.arguments.get('file_id') == checked['file_id']
                           and action.result.get('source_file_id') == checked['file_id']
                           and action.result.get('source_sha256') == checked.get('sha256'))
        if not (reviewed or matching_export or action.id == selected_action):
            continue
        if matching_export:
            # 同一审核稿按实际导出参数去重，保留第一个文件及其原始来源动作。
            parameters = execution_policy.arguments_digest(action.arguments)
            if parameters in delivered_exports:
                continue
            delivered_exports.add(parameters)
        file = db.get(FileAsset, action.id)
        if (meta.get('id') != ident or not file or file.org_id != run.org_id or file.owner_id != run.owner_id
                or file.status != 'ready' or file.sha256 != meta.get('sha256') or file.custodian_kb_id
                or file.knowledge_dependencies != run.request.get('knowledge_dependencies', [])
                or (reviewed and checked.get('sha256') != file.sha256)):
            raise ModelCallError('TASK_DOCUMENT_CHANGED', '正式交付文件已改变，请重新生成')
        options = {}
        if action.name == 'csv_statistics':
            options['sandbox_delivery'] = {'mode': action.arguments.get('delivery_mode', 'server_only'),
                                           'binding_id': action.arguments.get('_device_binding')}
        workspace_scope.publish(db, run, workspace, file, f'task:{run.id}:{file.id}', **options)
        final.append(ident)
        if matching_export:
            exports.append(file.name)
    if checked and checked.get('file_id') not in final:
        raise ModelCallError('TASK_DOCUMENT_CHANGED', '未找到当前任务已核验的正式文稿')
    state['final_file_ids'] = final
    return exports


def publish_completion(db, run, job, state, content, summary, *, selected_action=None):
    # 交付核对中的查询可能触发 autoflush。始终用独立副本一次写入最终 JSON。
    state = copy.deepcopy(state)
    if run.request.get('_connector_grant') and not state.get('_github_list_read'):
        raise ModelCallError('TASK_REVIEW_REQUIRED', '请先实际读取所选仓库的 PR 列表，再依据查询结果交付')
    guided.check_delivery(db, run, state, content)
    exports = register_deliveries(db, run, state, selected_action)
    if exports and state.get('reviewed_file') and research_coverage.eligible(run.request):
        # 允许先审稿再导出。只补登记成功的同源文件，不能把导出件说成已参加之前的正文复核。
        from app.modules.agents.document_workspace import _reference_text
        labels = [f'《{_reference_text(name)}》' for name in exports]
        missing = [label for label in labels if label not in content]
        if missing:
            content += '\n\n另附同版导出文件' + '、'.join(missing) + '。'
    state['final'] = content
    run.state, run.status, run.stage, run.finished_at = state, 'completed', 'completed', datetime.now(UTC)
    run.last_error_code = None
    run.revision += 1
    job.status, job.lease_token, job.lease_until = 'succeeded', None, None
    conversation = db.get(Conversation, run.conversation_id)
    conversation.updated_at = datetime.now(UTC)
    sync_message(db, run, state['final'])
    from app.services.conversation_memory import after_complete
    if '_code' not in run.request:
        after_complete(db, conversation, db.get(Message, run.id))
    event(db, run, 'completed', {'message': summary})


# 所有运行查询显式限制组织和成员；写入调用方再申请行锁。
def own(db, org, owner, ident, lock=False):
    query = select(TaskRun).where(TaskRun.org_id == org, TaskRun.owner_id == owner, TaskRun.id == ident)
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        fail(404, 'TASK_NOT_FOUND', '任务不存在或无权访问')
    return row


# 在运行锁内递增序号，与状态和动作检查点一起提交，供浏览器恢复展示。
def event(db, run, kind, data):
    run.event_sequence += 1
    db.add(TaskEvent(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
                     sequence=run.event_sequence, type=kind, data=data))


# 将长期运行状态映射回会话助手消息；等待人工输入仍属于未结束的运行。
def sync_message(db, run, content=None, *, error_message=None):
    message = db.get(Message, run.id)
    if not message:
        return
    message.status = {'completed': 'complete', 'failed': 'failed', 'cancelled': 'cancelled'}.get(run.status, 'streaming')
    if content is not None:
        message.content = content
    message.run_details = {**message.run_details, 'task_status': run.status, 'task_stage': run.stage,
                           'error_code': run.last_error_code,
                           'error_message': (error_message or failure_message(run.last_error_code)) if run.status == 'failed' else None}


# 先锁成员再锁会话建立幂等运行，冻结模型及最近完整轮次，不重复创建消息。
def require_queue_capacity(db, org_id, owner_id):
    from app.services.evidence_handoffs import validate_run
    waiting = db.scalars(select(TaskRun).where(TaskRun.org_id == org_id, TaskRun.owner_id == owner_id,
        TaskRun.status.in_(WAITING), TaskRun.request.has_key('handoff')).order_by(TaskRun.id).with_for_update())
    for stale in waiting:
        try:
            validate_run(db, stale)
        except ModelCallError as error:
            # 处于等待状态的检查点没有后台执行者，需要在恢复时主动检查版本变化或授权过期。
            job = db.scalar(select(TaskJob).where(TaskJob.run_id == stale.id).with_for_update())
            stale.status, stale.stage, stale.finished_at = 'failed', 'failed', datetime.now(UTC)
            stale.last_error_code = error.code
            job.status, job.lease_token, job.lease_until = 'failed', None, None
            event(db, stale, 'failed', {'code': error.code, 'message': failure_message(error.code)})
            sync_message(db, stale)
    active = db.scalar(select(func.count()).select_from(TaskRun).where(TaskRun.org_id == org_id,
        TaskRun.owner_id == owner_id, TaskRun.status.in_(['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool'])))
    if active >= get_settings().member_task_queue_capacity:
        fail(429, 'TASK_QUEUE_FULL', '未完成任务数量已达上限，请先完成或停止部分任务')


# 锁定当前成员和会话后检查幂等签名、活动任务与权限版本，绑定附件并固定执行参数；任务、排队记录和对话消息在同一事务内创建。
def create(db, ctx, conversation_id, body):
    from app.modules.agents import task_files
    from app.services import chat_skills
    from app.services.project_workspaces import snapshot_for_conversation
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    access.retire_revoked(db, ctx.org_id, ctx.member.id, ctx.member.execution_epoch)
    if not REQUIRED.issubset(ctx.permissions):
        fail(403, 'FORBIDDEN', '自规划执行需要问答和智能体使用权限')
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    # 请求号只负责查找重试；还要比较内容、附件及权限修订，才能区分网络重发和沿用同一编号的新任务。
    attachment_digest = '\nattachments=' + ','.join(str(ident) for ident in body.attachment_ids) if body.attachment_ids else ''
    selection = getattr(body, 'selection', None)
    source_id = getattr(body, 'integration_source_id', None)
    connectors = getattr(body, 'connector_selections', [])
    if connectors:
        attachment_digest += '\nconnectors=' + json.dumps(
            [item.model_dump(mode='json') for item in connectors], sort_keys=True
        )
    if source_id:
        attachment_digest += f'\nintegration_source={source_id}'
        if (body.attachment_ids or getattr(body, 'code_mode', 'off') != 'off'
                or selection and selection.kind != 'expert'):
            fail(422, 'INTEGRATION_SCOPE', '一次只能读取一个外部来源，请移除其他附件、工具或编程任务')
    code_mode = getattr(body, 'code_mode', 'off')
    coding = code_mode != 'off'
    checks = [item.model_dump(exclude_none=True) for item in getattr(body, 'code_checks', [])]
    if coding:
        attachment_digest += '\ncode_mode=' + code_mode
        if checks:
            attachment_digest += '\ncode_checks=' + json.dumps(checks,sort_keys=True)
        if selection or body.skill_arguments or body.expected_skill_release_id or body.expected_expert_release_id:
            fail(422, 'CODE_SCOPE', '自主编程不能与专家、技能或其他工具同时提交')
    if selection:
        attachment_digest += '\nselection=' + selection.model_dump_json(exclude_none=True)
    if body.expected_workspace_revision is not None:
        attachment_digest += f'\nworkspace_revision={body.expected_workspace_revision}'
    if body.expected_expert_release_id:
        attachment_digest += f'\nexpert_release={body.expected_expert_release_id}'
    if body.expected_skill_release_id:
        attachment_digest += f'\nskill_release={body.expected_skill_release_id}'
    if body.skill_arguments:
        try:
            arguments_json = json.dumps(body.skill_arguments, sort_keys=True, ensure_ascii=False, allow_nan=False)
        except (ValueError, OverflowError, RecursionError):
            fail(422, 'SKILL_INPUT_INVALID', '技能参数无效')
        if len(arguments_json.encode()) > 16000:
            fail(422, 'SKILL_INPUT_INVALID', '技能参数超过 16 KB')
        attachment_digest += '\nskill_arguments=' + arguments_json
    digest = hashlib.sha256((str(conversation_id) + '\n' + body.content + attachment_digest +
        (f'\npermission_revision={body.expected_permission_revision}' if body.expected_permission_revision is not None else '')).encode()).hexdigest()
    previous = db.scalar(select(TaskRun).where(TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
                                               TaskRun.client_request_id == body.client_request_id))
    if previous:
        if previous.request_digest != digest:
            fail(409, 'TASK_REQUEST_CONFLICT', '相同请求编号不能提交不同任务')
        try:
            task_files.validate(db, previous, ctx.permissions, require_active=False)
        except ModelCallError as exc:
            fail(409, exc.code, exc.message)
        return previous
    conversation = db.scalar(select(Conversation).where(Conversation.id == conversation_id,
        Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id,
        Conversation.archived_at.is_(None)))
    if not conversation:
        fail(404, 'TASK_CONVERSATION_NOT_FOUND', '普通问答会话不存在')
    workspace = snapshot_for_conversation(db, conversation, body.expected_workspace_revision)
    if coding and (conversation.agent_key or conversation.skill_id or conversation.project_workspace_id):
        fail(409, 'CODE_SCOPE', '请在未绑定专家、项目和技能的个人会话中启动代码任务')
    expert = None
    selected = turn_capabilities.resolve(db, ctx, conversation, selection, body.content, body.attachment_ids) if selection else None
    if selected:
        if selected['action'] == 'expert':
            expert = selected['_definition']
    elif conversation.agent_key:
        from app.services import definition_catalog as definitions
        from app.services import expert_releases as releases
        definition = definitions.by_key(db, ctx.org_id, conversation.agent_key)
        if conversation.expert_release_id:
            release = releases.own(db, definition, conversation.expert_release_id)
            expert = releases.profile(db, definition, release, ctx.permissions)
        elif definition.executor_key != 'workbuddy' or not definition.is_visible:
            fail(409, 'TASK_EXPERT_UNSUPPORTED', '该专家使用独立工作流，不能通过通用任务接口运行')
        else:
            expert = definitions.snapshot(db, definition, ctx.permissions)
    elif conversation.chat_mode != 'plan' and not coding:
        fail(409, 'TASK_MODE_REQUIRED', '请先切换到规划执行模式')
    release_info = (expert or {}).get('expert_release')
    release_id = UUID(release_info['release_id']) if release_info else None
    if body.expected_expert_release_id and body.expected_expert_release_id != release_id:
        fail(409, 'EXPERT_RELEASE_CHANGED', '此任务的专家版本与预期不一致，请刷新后重试')
    if release_id and body.attachment_ids and 'read_file' not in expert['tool_keys']:
        fail(422, 'EXPERT_ATTACHMENT_UNSUPPORTED', '此专家版本未启用文档读取，请移除附件或选择支持附件的专家')
    if db.scalar(select(Message.id).where(Message.org_id == ctx.org_id, Message.conversation_id == conversation_id,
                                         Message.status == 'streaming')):
        fail(409, 'TASK_ALREADY_RUNNING', '本会话已有任务，请先处理或停止')
    require_queue_capacity(db, ctx.org_id, ctx.member.id)
    model = db.get(ModelConfig, conversation.model_config_id) if conversation.model_config_id else None
    if not model or model.org_id != ctx.org_id or not model.is_enabled or model.model_type != 'chat':
        fail(409, 'MODEL_UNAVAILABLE', '请选择当前组织可用的对话模型')
    # 提交时固定允许访问的文件集合，后台实际读取时仍会重新核对原件与权限。
    attachments = task_files.bind(db, ctx, body.attachment_ids)
    from app.services.conversation_memory import planning_history
    is_csv = selected and selected['action'] == 'csv_statistics'
    context = [] if is_csv or coding or source_id or connectors else planning_history(db, ctx.org_id, ctx.member.id, conversation_id)
    preference = default_method = None
    if conversation.skill_id and not selected:
        default_method = chat_skills.resolve(db, ctx, conversation.skill_id,
            release_id=conversation.skill_release_id, pinned=True, mode='plan')
        preference = chat_skills.public_snapshot(default_method)
    if body.expected_skill_release_id and (default_method or {}).get('release_id') != str(body.expected_skill_release_id):
        fail(409, 'SKILL_VERSION_CHANGED', '会话技能发布版本已变化，请重新确认后提交')
    if guided.is_guided(default_method):
        selected = {'kind': 'skill', 'key': default_method['key'], 'action': 'skill_workflow',
                    'name': default_method['name'], 'release_id': default_method['release_id'], '_skill': default_method}
    workflow = guided.bound({'_selection': selected or {}})
    if workflow:
        skill_arguments = guided.input_values(workflow, body.skill_arguments, body.attachment_ids, body.content)
    elif body.skill_arguments:
        fail(422, 'SKILL_INPUT_INVALID', '只有工具型技能可以接收结构化参数')
    else:
        skill_arguments = None
    ident, now = uuid4(), datetime.now(UTC)
    permission_snapshot = execution_policy.resolve_run_policy(db, ctx, conversation, body.expected_permission_revision)
    run = TaskRun(id=ident, org_id=ctx.org_id, owner_id=ctx.member.id, conversation_id=conversation_id,
        expert_release_id=release_id,
        permission_snapshot=permission_snapshot,
        execution_epoch=ctx.member.execution_epoch,
        model_config_id=model.id, model_snapshot=model_stamp(model), request_digest=digest,
        client_request_id=body.client_request_id, request={'content': body.content, 'history': context, 'preferred_skill': preference,
            'workspace': workspace,
            **({'attachments': attachments, 'require_attachment_reads': not expert} if attachments else {}), **({'_expert': expert} if expert else {})},
        state={'tasks': [], 'plan_version': 0, 'approved_version': None, 'observations': [],
               'grants': [], 'reviewed': False, 'artifacts': []})
    run.state['_restricted_context'] = bool(context or preference or expert or attachments or workflow)
    if default_method and not workflow:
        run.request['_default_skill'] = default_method
    if workflow:
        run.request['skill_arguments'] = skill_arguments
    if selected:
        run.request['_selection'] = selected
    integration = None
    if source_id or connectors:
        if (default_method or workflow or conversation.knowledge_base_ids
                or selected and selected['action'] != 'expert'):
            fail(422, 'INTEGRATION_SCOPE', '外部来源需要普通规划任务或已开放的单个专家，不能叠加知识库或技能')
        if connectors:
            from app.services import connector_tasks
            integration = connector_tasks.bind(db, ctx, run, connectors[0])
        else:
            from app.services.integration_access import bind
            integration = bind(db, ctx, run, source_id)
    if selected and selected['action'] == 'csv_statistics':
        from app.modules.agents.sandbox_execution import bind as bind_sandbox

        run.request['_sandbox_input'] = bind_sandbox(db, ctx, workspace, selected, attachments)
        run.request.pop('require_attachment_reads', None)
    if not coding and not expert and not selected and not default_method and not integration:
        from app.modules.skills.discovery import freeze

        run.request['_auto_skill_candidates'] = freeze(db, ctx, body.content)
    if workflow:
        try:
            guided.policy_tools(db, run.org_id, run.request, run.state)
        except ModelCallError as error:
            fail(409, error.code, error.message)
    if expert:
        run.state['_research_policy'] = 1
    if expert or selected:
        # 显式选择只确定任务，网络和文件动作仍走原有执行策略。
        run.state.update(tasks=[{'id': 'request', 'title': body.content[:240],
            'acceptance': '忠实回答本轮要求，保留证据和能力限制：' + body.content[:500], 'status': 'pending'}],
            plan_version=1, approved_version=1, plan_approval='automatic')
    run.state = upgrade_state(run.state)
    db.add(run)
    db.flush()
    job = TaskJob(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
                  execution_class='code_v3' if coding else 'standard')
    db.add(job)
    if coding:
        from app.modules.agents.code_tasks import initialize
        initialize(db, run, job, ctx, code_mode, checks)
    user_id = uuid4()
    meta = {'task_run_id': str(ident), 'model_label': model.name,
            **({'integration': integration} if integration else {}),
            'permission_snapshot': permission_snapshot,
            'mode': {'key': 'workbuddy' if expert else 'plan', 'name': expert['name'] if expert else '规划执行',
                     'version': expert['version'] if expert else 2,
                     'sha256': expert.get('package', {}).get('sha256', '') if expert else 'coordinator-artifact-v2'},
            **({'agent_key': expert['key'], 'agent_name': expert['name']} if expert else {}),
            **({'expert': release_info} if release_info else {}),
            **({'capability': {k: v for k, v in selected.items() if not k.startswith('_')}} if selected else {})}
    user_details = {'task_run_id': str(ident)}
    if method := (selected or {}).get('_skill') or default_method:
        user_details['skill'] = chat_skills.public_snapshot(method)
    db.add(Message(id=user_id, org_id=run.org_id, conversation_id=conversation_id, role='user', content=body.content,
                   client_request_id=body.client_request_id, created_at=now, run_details=user_details))
    db.flush()
    db.add_all([MessageAttachment(org_id=ctx.org_id, message_id=user_id, file_id=UUID(item['id']), position=index)
                for index, item in enumerate(attachments)])
    db.add(Message(id=ident, org_id=run.org_id, conversation_id=conversation_id, role='assistant',
                   content='', status='streaming', reply_to_id=user_id, run_details=meta, created_at=now + timedelta(microseconds=1)))
    if conversation.title == '新会话':
        conversation.title = body.content[:32]
    conversation.updated_at = now
    if not coding:
        event(db, run, 'status', {'message': '已接收任务，准备规划', 'stage': 'planning'})
    if selected and selected['action'] == 'workspace':
        child = Conversation(org_id=ctx.org_id, owner_id=ctx.member.id, title=body.content[:80],
            project_workspace_id=conversation.project_workspace_id, agent_key=selected['key'], model_config_id=model.id)
        db.add(child)
        db.flush()
        seed = Message(org_id=ctx.org_id, conversation_id=child.id, role='user', content=body.content,
            run_details={'source_conversation_id': str(conversation.id), 'workspace_request': True})
        db.add(seed)
        db.flush()
        db.add_all([MessageAttachment(org_id=ctx.org_id, message_id=seed.id, file_id=UUID(item['id']), position=i)
                    for i, item in enumerate(attachments)])
        selected = {**selected, 'workspace_id': str(child.id)}
        run.request = {**run.request, '_selection': selected}
        receipt = db.get(Message, ident)
        receipt.run_details = {**receipt.run_details, 'capability': selected}
        state = copy.deepcopy(run.state)
        for item in state['tasks']:
            item['status'] = 'completed'
        publish_completion(db, run, job, state, '已建立' + selected['name'] + '工作区。请在工作区选择模板并确认提纲。', '专家工作区已关联')
    if method := (selected or {}).get('_skill') or default_method:
        skill_market.count(db, ctx.org_id, UUID(method['id']), 'uses')
    return run


def _research_materials_available(db, run, member, release):
    """任务完成后也重新核对原发布版本、授权和显式附件，避免依据旧动作显示原文。"""
    from app.modules.agents import task_files, workspace_scope
    from app.services import definition_catalog as definitions

    if not release or release.revoked_at or not member or member.execution_epoch != run.execution_epoch:
        return False
    allowed = permissions(db, run.org_id, run.owner_id)
    if not (REQUIRED | {'files:read'}).issubset(allowed):
        return False
    try:
        definitions.check_snapshot(db, run.org_id, run.request['_expert'], allowed)
        workspace_scope.active(db, run.org_id, run.owner_id, run.request.get('workspace'))
        task_files.validate_bound_attachments(db, run)
    except ModelCallError:
        return False
    return True


# 返回渲染所需状态和真实动作，隐藏模型地址、密钥、系统指令和内部定义快照。
def public(db, run):
    source = None
    if run.request.get('_integration') or run.request.get('_connector_grant'):
        from app.services.integration_access import guard
        source = guard(db, run)
    if run.request.get('handoff'):
        from app.services.knowledge_access import guard_dependencies
        guard_dependencies(db, run.request['knowledge_dependencies'])
        guard_dependencies(db, run.request['knowledge_dependencies'], 'doc.export')
    actions = list(db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
        TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id).order_by(TaskAction.position)))
    events = list(db.scalars(select(TaskEvent).where(TaskEvent.run_id == run.id,
        TaskEvent.org_id == run.org_id, TaskEvent.owner_id == run.owner_id).order_by(TaskEvent.sequence.desc()).limit(60)))
    last_failure = next((item.data for item in events if item.type == 'failed'), {}) if run.status == 'failed' else {}
    data = {'id': run.id, 'conversation_id': run.conversation_id, 'status': run.status, 'stage': run.stage,
        'expert': run.request.get('_expert', {}).get('expert_release'),
        'capability': {k: v for k, v in run.request.get('_selection', {}).items() if not k.startswith('_')},
        'permission_snapshot': run.permission_snapshot or {'mode': 'legacy', 'policy_version': 0},
        'revision': run.revision, 'rounds': run.rounds, 'event_sequence': run.event_sequence,
        'last_error_code': run.last_error_code,
        'last_error_message': failure_message(run.last_error_code, last_failure.get('details')) if run.status == 'failed' else None,
        'last_error_details': last_failure.get('details'),
        'round_limit': round_limit(run.state), 'state': {key: value for key, value in run.state.items() if key != 'observations' and not key.startswith('_')},
        **recovery_options(run),
        'model_name': run.model_snapshot['name'], 'created_at': run.created_at,
        'events': [{'sequence': item.sequence, 'type': item.type, **item.data} for item in reversed(events)],
        'actions': [{'id': row.id, 'position': row.position, 'kind': row.kind, 'name': row.name,
            'status': row.status, 'summary': row.arguments.get('summary', ''),
            'authorization': row.authorization,
            'arguments': {k: v for k, v in row.arguments.items() if not k.startswith('_')},
            'result': {k: (v[:8000] if isinstance(v, str) else v) for k, v in row.result.items()
                       if not k.startswith('_') and k not in {'outline', 'draft', 'review', 'document'}
                       and not (row.arguments.get('_versioned_resource') and k == 'content')},
            'created_at': row.created_at} for row in actions]}
    if '_code' in run.request:
        from app.modules.agents.code_tasks import public_status
        public_status(db, run, data)
    if workflow := guided.bound(run.request):
        from app.services.chat_skills import public_snapshot
        data['skill_workflow'] = public_snapshot(workflow) | {
            'output': guided.config(workflow)['output'],
            'denied_tools': list(run.state.get('_skill_denied_tools', [])),
        }
    auto_loaded = {row.arguments['_skill']['release_id']: row.result['skill'] for row in actions
                   if row.status == 'completed' and row.arguments.get('_auto_skill') and row.result.get('skill')}
    if auto_loaded:
        data['auto_skills'] = list(auto_loaded.values())
    if run.request.get('handoff'):
        data['evidence_progress'] = {
            'selected': len(run.request['handoff']['refs']),
            'read': len(run.state.get('_handoff_reads', [])),
            'cited': len({ref for action in actions if action.name == 'write_document_section' and action.status == 'completed'
                          for ref in action.result.get('source_action_ids', [])}),
        }
    member = db.get(Membership, run.owner_id)
    if run.status != 'completed' and member and member.execution_epoch != run.execution_epoch:
        data.update(status='failed', last_error_code='EXECUTION_REVOKED',
                    last_error_message=access.MESSAGES['EXECUTION_REVOKED'], can_retry=False, retry_mode=None)
    if any(a.result.get('external_outcome') == 'external_outcome_unknown' for a in actions):
        data.update(can_retry=False, retry_mode=None)
    if source and run.request.get('_lark_skill') and data['status'] == 'waiting_tool':
        from app.services import lark_tasks
        pending = data['state'].get('pending', {})
        action = next((a for a in actions if str(a.id) == pending.get('action_id') and a.status == 'pending'), None)
        if action and (required := lark_tasks.send_grant_needed(db, run, action)):
            data['state']['pending'] = {**pending, 'send_grant': required, 'allowed_decisions': ['deny']}
    if '_sandbox_input' in run.request:
        from app.models.tasks import TaskSandboxAttempt
        from app.modules.agents import sandbox_execution as sandbox

        if run.status == 'waiting_tool' and run.request['_sandbox_input'].get('protocol') == 2:
            pending = data['state'].get('pending', {})
            row = next((a for a in actions if str(a.id) == pending.get('action_id') and a.name == 'csv_statistics'), None)
            if row:
                # The organization can change its policy independently of TaskRun.revision.
                org, _ = execution_policy.org_policy(db, run.org_id)
                decision = {**row.authorization, 'org_policy_revision': org.execution_policy_revision}
                data['state']['pending'] = {**pending, 'authorization': decision,
                    'confirmation_digest': sandbox.confirmation(run, row, decision)}

        attempt = db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.run_id == run.id)
                            .order_by(TaskSandboxAttempt.created_at.desc()).limit(1))
        if attempt:
            data['sandbox'] = sandbox.public_status(db, run, attempt)
            needs_check = attempt.phase in {'created', 'running', 'sealed', 'unknown'} or any(
                a.name == 'csv_statistics' and a.result.get('external_outcome') == 'external_outcome_unknown'
                for a in actions)
            if run.status in {'failed', 'cancelled'} and needs_check:
                data.update(sandbox_reconcile=True, can_retry=False, retry_mode=None)
    if run.expert_release_id:
        from app.models.catalog import ExpertRelease
        release = db.get(ExpertRelease, run.expert_release_id)
        if release and release.revoked_at and data['expert']:
            data['expert'] = {**data['expert'], 'revoked': True}
            data.update(can_retry=False, retry_mode=None)
        if research_coverage.eligible(run.request):
            if _research_materials_available(db, run, member, release):
                data['state']['research_coverage'] = research_coverage.report(run.request, run.state, actions=actions)
            else:
                # 保留操作顺序和结果状态。读件摘录、笔记和写稿参数均可能直接包含原件内容。
                for item in data['actions']:
                    if item['kind'] == 'tool':
                        item.update(arguments={}, result={}, authorization={}, summary='原件或专家已不可用')
    if team_runs.enabled(run.request.get('_expert')):
        data['team_members'] = team_runs.summaries(db, run)
        if not team_runs.retry_possible(data['team_members'], run.state.get('pending_action_id')):
            data.update(can_retry=False, retry_mode=None)
    # 仅允许尚未执行任何步骤的普通飞书任务重新起草。原任务、来源及操作许可均不迁移。
    if (data['status'] == 'failed' and data['last_error_code'] in {
            'MODEL_AUTH_FAILED', 'MODEL_ACCESS_DENIED', 'MODEL_SECRET_UNAVAILABLE',
            'MODEL_CONNECTION_FAILED', 'MODEL_CONNECT_TIMEOUT'}
            and run.request.get('_lark_skill') and source and source.service == 'feishu'
            and source.action == run.request['_lark_skill'] and not run.expert_release_id
            and not run.rounds and not actions and not run.state.get('pending_action_id')
            and not run.state.get('approved_version') and not run.request.get('attachments')):
        model = db.get(ModelConfig, run.model_config_id)
        changed = model_stamp(model) != run.model_snapshot
        data['feishu_redraft'] = {
            'skill': source.action, 'binding_id': str(source.binding), 'model_id': str(model.id),
            'model_changed': changed,
            'workspace_id': (run.request.get('workspace') or {}).get('project_workspace_id'),
        }
        if changed:
            # retry() 要求模型快照完全一致，旧版本的检查点不可继续执行。
            data.update(can_retry=False, retry_mode=None)
    return data


# 人工恢复必须匹配检查点版本；选择、补充和拒绝作为真实观察写回，不直接伪造模型结果。
def respond(db, ctx, ident, body):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    run = own(db, ctx.org_id, ctx.member.id, ident, True)
    execution_policy.require_run(db, run, ctx.permissions)
    access.assert_epoch(db, ctx, run)
    require_releases(db, run, ctx.permissions)
    if not REQUIRED.issubset(permissions(db, ctx.org_id, ctx.member.id)):
        fail(403, 'FORBIDDEN', '执行权限已失效')
    if run.revision != body.revision or run.status not in WAITING:
        fail(409, 'TASK_CHECKPOINT_CHANGED', '任务已继续或检查点已改变，请刷新后重试')
    if '_code' in run.request:
        from app.modules.agents.code_tasks import respond as respond_code
        return respond_code(db, run, ctx, body)
    state = copy.deepcopy(run.state)
    pending = state.get('pending', {})
    if run.status == 'waiting_input':
        if body.decision != 'answer':
            fail(422, 'TASK_RESPONSE_INVALID', '请回答当前问题')
        ids = {q['id'] for q in pending.get('questions', [])}
        if set(body.answers) - ids or (not body.text.strip() and any(not body.answers.get(ident) for ident in ids)):
            fail(422, 'TASK_RESPONSE_INVALID', '请回答问题或补充文字说明')
        if len(json.dumps(body.answers, ensure_ascii=False)) > 12000:
            fail(422, 'TASK_RESPONSE_INVALID', '补充内容过长')
    elif run.status == 'waiting_plan':
        if body.decision not in {'approve', 'revise'} or (body.decision == 'revise' and not body.text.strip()):
            fail(422, 'TASK_RESPONSE_INVALID', '请确认计划或填写调整意见')
        if body.decision == 'approve':
            state['approved_version'] = state['plan_version']
            if state['plan_version'] > 1:
                state['round_limit'] = min(MAX_ROUND_LIMIT, max(round_limit(state), run.rounds + INITIAL_ROUND_LIMIT))
        else:
            state['approved_version'] = None
    else:
        if body.decision not in {'allow_once', 'allow_run', 'deny'}:
            fail(422, 'TASK_RESPONSE_INVALID', '请选择允许或拒绝当前工具')
        if body.decision == 'allow_run' and not run.permission_snapshot:
            state['grants'] = list(set(state.get('grants', []) + [pending['name']]))
        action = db.get(TaskAction, UUID(pending['action_id']))
        if not action or action.run_id != run.id or action.status != 'pending':
            fail(409, 'TASK_CHECKPOINT_CHANGED', '待确认动作已改变')
        from app.services import lark_tasks
        if lark_tasks.requires_confirmation(run, action) and body.decision != 'deny':
            from app.modules.agents.loop_tools import check_access
            if body.decision != 'allow_once':
                fail(422, 'TASK_RESPONSE_INVALID', '飞书命令与公开检索只支持本次确认')
            try:
                check_access(db, run, action, ctx.permissions)
            except ModelCallError as error:
                fail(409, error.code, error.message)
            if lark_tasks.send_grant_needed(db, run, action):
                fail(409, 'LARK_SEND_SCOPE_MISSING', failure_message('LARK_SEND_SCOPE_MISSING'))
            decision = execution_policy.evaluate_action(db, run, action.name, action.arguments, action.id, state=state)
            if body.confirmation_digest != decision['arguments_sha256'] or decision != action.authorization:
                fail(409, 'LARK_CONFIRMATION_CHANGED', '账号、命令参数或组织策略已变化，请重新核对')
        if action.name == 'csv_statistics' and body.decision != 'deny':
            from app.modules.agents.loop_tools import check_access
            from app.modules.agents.sandbox_execution import accepting, confirmation

            if not accepting():
                fail(409, 'SANDBOX_UNAVAILABLE', '沙箱已暂停新尝试，当前仍可拒绝此请求')
            if body.decision != 'allow_once':
                fail(422, 'TASK_RESPONSE_INVALID', '隔离计算只支持仅允许这次或拒绝')
            try:
                check_access(db, run, action, ctx.permissions)
            except ModelCallError as error:
                fail(409, error.code, error.message)
            decision = execution_policy.evaluate_action(db, run, action.name, action.arguments, action.id, state=state)
            if decision['decision'] == 'deny':
                fail(403, 'EXECUTION_POLICY_DENIED', '组织策略禁止此操作')
            if body.confirmation_digest != confirmation(run, action, decision):
                fail(409, 'SANDBOX_CONFIRMATION_CHANGED', '确认范围或组织策略已更新，请刷新后重新确认')
            action.authorization = decision
        if body.decision == 'deny':
            if action.name == 'lark_cli':
                state['_explicit_denied'] = True
            if action.name == 'web_search' and run.request.get('_lark_skill'):
                state['_lark_search_denied'] = True
            workflow = guided.bound(run.request)
            if workflow and action.name in guided.config(workflow)['optional_tool_keys']:
                state['_skill_denied_tools'] = sorted(set(state.get('_skill_denied_tools', [])) | {action.name})
            elif run.request.get('_selection', {}).get('action') not in (None, 'expert'):
                state['_explicit_denied'] = True
            if run.request.get('handoff'):
                state['_handoff_denied'] = True
            action.status, action.result = 'denied', {'error': '用户拒绝本次工具，请改用其他方案或明确说明限制'}
            if action.name == team_runs.TOOL:
                team_runs.stop(db, run, 'cancelled', 'EXECUTION_POLICY_DENIED', action_id=action.id)
            state.pop('pending_action_id', None)
            state['observations'] = (state['observations'] + [{'action': action.name, 'result': action.result}])[-12:]
        else:
            state['approved_action_id'] = str(action.id)
            execution_policy.grant_action(db, run, action, state, body.decision == 'allow_once')
    state.pop('pending', None)
    state['observations'] = (state['observations'] + [{'user_response': body.model_dump(mode='json', exclude={'revision'})}])[-12:]
    if state.get('protocol_version', 1) >= 2:
        if body.decision in {'answer', 'revise'} or body.text.strip():
            state['clarifications'] = state.get('clarifications', []) + [body.model_dump(mode='json', exclude={'revision'})]
        refresh_runtime(state)
    run.state, run.status, run.stage = state, 'queued', 'executing' if state.get('approved_version') else 'planning'
    run.revision += 1
    job = db.scalar(select(TaskJob).where(TaskJob.run_id == run.id).with_for_update())
    # 调度和恢复一律采用数据库时钟，使跨容器的租约判断一致。
    job.status, job.available_at, job.lease_token, job.lease_until = 'queued', db.scalar(select(func.clock_timestamp())), None, None
    job.attempts = 0
    event(db, run, 'user_response', {'decision': body.decision, 'message': '已收到补充或确认，继续任务'})
    sync_message(db, run)
    return run


# 停止等待或执行中的任务并使租约失效，后台最多在下一次心跳时取消网络调用。
def cancel(db, ctx, ident):
    organization_lock(db, ctx.org_id, shared=True)
    run = own(db, ctx.org_id, ctx.member.id, ident, True)
    if run.status in TERMINAL:
        return run
    run.status, run.stage, run.finished_at = 'cancelled', 'cancelled', datetime.now(UTC)
    run.revision += 1
    job = db.scalar(select(TaskJob).where(TaskJob.run_id == run.id).with_for_update())
    job.status, job.lease_token, job.lease_until = 'cancelled', None, None
    team_runs.stop(db, run, 'cancelled', 'TASK_CANCELLED')
    for action in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.status == 'running')):
        action.status, action.result = 'failed', {'error': '用户停止了本次执行'}
    event(db, run, 'cancelled', {'message': '任务已停止，已完成步骤保留'})
    sync_message(db, run)
    return run


# Worker 的每次读写均重新检查租约、组织成员、会话状态和实时权限。
def locked(db, job, *, lock_rows=True):
    organization_lock(db, job['org_id'], shared=True)
    set_memory_scope(db, job['org_id'], job['owner_id'])
    run = own(db, job['org_id'], job['owner_id'], job['run_id'], lock_rows)
    query = select(TaskJob).where(TaskJob.id == job['id'])
    task = db.scalar(query.with_for_update() if lock_rows else query)
    if not task or task.lease_token != job['lease_token'] or task.status != 'running' or run.status not in {'queued', 'running'}:
        raise ModelCallError('TASK_LEASE_LOST', '任务已停止或由其他执行器接管')
    access.boundary(db, run.org_id, run.owner_id, run.execution_epoch)
    if task.lease_until is None or task.lease_until <= db.scalar(select(func.clock_timestamp())):
        raise ModelCallError('TASK_LEASE_LOST', '任务租约已经过期')
    allowed = permissions(db, run.org_id, run.owner_id)
    execution_policy.check_run(db, run, allowed)
    conversation = db.get(Conversation, run.conversation_id)
    if not REQUIRED.issubset(allowed) or not conversation or conversation.archived_at:
        raise ModelCallError('TASK_ACCESS_REVOKED', '任务使用权限已撤销或会话已归档')
    from app.modules.agents import task_files
    task_files.validate(db, run, allowed)
    if run.request.get('_integration') or run.request.get('_connector_grant'):
        from app.services.integration_access import validate
        validate(db, run, allowed)
    if '_code' in run.request:
        from app.modules.agents.code_tasks import require_active
        require_active(db, run, allowed)
    if run.request.get('handoff'):
        from app.services.evidence_handoffs import validate_run
        validate_run(db, run)
    selected = run.request.get('_selection', {})
    if skill := selected.get('_skill') or run.request.get('_default_skill'):
        from app.services.chat_skills import check_snapshot
        check_snapshot(db, run.org_id, skill, allowed)
    if selected.get('parent_id'):
        from app.models.catalog import Agent
        from app.services.definition_catalog import linked
        parent = db.get(Agent, UUID(selected['parent_id']))
        if (not parent or parent.org_id != run.org_id or not parent.is_enabled or parent.deleted_at or not parent.is_visible
                or not any(str(s.id) == selected['definition_id'] for s in linked(db, parent))):
            raise ModelCallError('TASK_ACCESS_REVOKED', '所属专家或指定操作已不可用')
    if run.request.get('_expert'):
        from app.services import definition_catalog as definitions
        definitions.check_snapshot(db, run.org_id, run.request['_expert'], allowed)
        if not run.request.get('_selection') and (conversation.agent_key != run.request['_expert']['key']
                or run.expert_release_id != conversation.expert_release_id):
            raise ModelCallError('TASK_ACCESS_REVOKED', '会话专家绑定已改变')
    return run, task, allowed


# 取得独立模型连接快照并关闭事务；后续模型等待不持有连接或行锁。
def snapshot(job):
    with SessionFactory.begin() as db:
        run, task, allowed = locked(db, job)
        if '_code' in run.request or task.execution_class != 'standard':
            raise ModelCallError('CODE_SCOPE', '代码任务不得进入普通任务循环')
        if run.request.get('_selection', {}).get('action') == 'csv_statistics':
            if run.request.get('_sandbox_input', {}).get('protocol') != 2 or not run.permission_snapshot:
                raise ModelCallError('SANDBOX_PROFILE_CHANGED', '旧任务缺少新版隔离配置，请新建任务')
            run.status = 'running'
            pending_id = run.state.get('pending_action_id')
            row = db.get(TaskAction, UUID(pending_id)) if pending_id else None
            if pending_id and (not row or row.run_id != run.id or row.name != 'csv_statistics'):
                raise ModelCallError('TASK_ACTION_CHANGED', '隔离计算动作已变化')
            return {'id': str(run.id), 'state': copy.deepcopy(run.state), 'request': run.request,
                    'rounds': run.rounds, 'round_limit': round_limit(run.state),
                    'pending': {'id': row.id, 'kind': row.kind, 'name': row.name, 'arguments': row.arguments,
                                'result': row.result, 'status': row.status} if row else None}
        model = db.get(ModelConfig, run.model_config_id)
        if not model or not model.is_enabled or model.model_type != 'chat' or model_stamp(model) != run.model_snapshot:
            raise ModelCallError('TASK_MODEL_CHANGED', '模型配置已修改或停用，请新建任务')
        try:
            secret = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
        except ValueError:
            raise ModelCallError('MODEL_SECRET_UNAVAILABLE', '模型密钥不可用，请联系管理员') from None
        run.status = 'running'
        if run.state.get('_research_policy') == 1:
            state = copy.deepcopy(run.state)
            research_budget.rebuild(state, db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                TaskAction.name == 'web_search').order_by(TaskAction.position)))
            run.state = state
        if run.state.get('protocol_version', 1) >= 2:
            state = copy.deepcopy(run.state)
            research_budget.rebuild(state, db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                TaskAction.name == 'web_search').order_by(TaskAction.position)))
            previous = state.get('runtime', {})
            runtime = refresh_runtime(state)
            if any(previous.get(key) != runtime.get(key) for key in ('phase', 'current_task_id')):
                event(db, run, 'phase_changed', {'phase': runtime['phase'], 'current_task_id': runtime['current_task_id'],
                    'message': {'planning': '准备并确认执行计划', 'executing': '按已确认计划推进当前任务', 'reviewing': '核对实际产物与验收要求'}[runtime['phase']]})
            run.state = state
        # 预留最后几轮用于收尾；重复检查失败时也停止无限扩展任务。
        if not run.state.get('closing') and (execution_budget.should_close(run.state, run.rounds, round_limit(run.state))
                or run.state.get('review_failures', 0) >= 2):
            run.state = {**run.state, 'closing': True, 'closing_reviews': 0, 'closing_saves': 0}
            event(db, run, 'closing', {'message': '进入收尾阶段，使用已有证据定向修订并检查，不再重复扩展检索'})
        from app.modules.agents.loop_tools import available, record_search_health
        # 老任务恢复时从真实历史重建来源健康度；旧 arXiv 结果不计入修复后来源的健康度。
        if 'search_health' not in run.state:
            state = copy.deepcopy(run.state)
            for previous in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                    TaskAction.kind == 'tool', TaskAction.name == 'web_search',
                    TaskAction.status.in_(['completed', 'failed'])).order_by(TaskAction.position)):
                if previous.arguments.get('source', 'arxiv') != 'arxiv' or previous.result.get('query_version') == 2:
                    record_search_health(state, previous.arguments, previous.result, previous.status == 'failed')
            state.setdefault('search_health', {})
            run.state = state
        from app.modules.agents import idea_mining
        from app.modules.agents.loop_memory import durable_context
        expert = run.request.get('_expert')
        durable = durable_context(db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
            TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
            TaskAction.status == 'completed', TaskAction.name.in_(['web_search', 'save_markdown', 'reflect', 'write_document_section', 'assemble_document', 'read_file', 'record_material_note']))
            .order_by(TaskAction.position)), literature=idea_mining.enabled(expert))
        if coverage := research_coverage.report(run.request, run.state, progress=durable['file_read_progress']):
            durable['research_coverage'] = research_coverage.for_model(coverage)
        if durable['material_sources']:
            run.state = {**run.state, '_has_material_evidence': True}
        scope, allowed_sources = guided.policy_tools(db, run.org_id, run.request, run.state)
        tools, agents, skills = available(db, run.org_id, allowed, profile=expert, tool_scope=scope,
                                          discover_catalog='_auto_skill_candidates' not in run.request)
        request_data = run.request
        if run.request.get('_lark_skill'):
            from app.services import integration_access, lark_tasks
            # 历史任务恢复时同样保留飞书交付路径。检索结束不要求另建本地文档。
            run.state = {**run.state, '_lark_delivery': True}
            tools, request_data = lark_tasks.capabilities(db, run, integration_access.validate(db, run, allowed))
            agents, skills = [], []
            if run.state.get('closing'):
                tools = []
        elif run.request.get('_integration'):
            from app.services.integration_access import model_request
            request_data = model_request(db, run, allowed)
            tools, agents, skills = [], [], []
        elif run.request.get('_connector_grant'):
            from app.services.connector_tasks import capabilities, validate_grant
            tools, connector = capabilities(validate_grant(db, run, allowed))
            agents, skills = [], []
            request_data = {'content': run.request['content'], 'history': [], 'connector': connector}
            if run.state.get('closing'):
                tools = []
        if '_auto_skill_candidates' in run.request:
            from app.modules.skills.discovery import allowed_candidate

            skills = []
            for candidate in run.request['_auto_skill_candidates']:
                try:
                    allowed_candidate(db, run, candidate, allowed)
                except ModelCallError:
                    continue
                skills.append({key: candidate[key] for key in ('key', 'name', 'description', 'release_id', 'release_no')})
            tools = [tool for tool in tools if tool['name'] not in {'execute_skill', 'read_package_resource'}
                     and (tool['name'] != 'load_skill' or skills)]
        tools = [tool for tool in tools if research_budget.allowed_tool(run.state, tool['name'])]
        if funding_policy.assisted(run.request, run.state):
            tools = [tool for tool in tools if tool['name'] in funding_policy.AUXILIARY_TOOLS]
            agents = []
        if research_budget.materialization_required(run.state):
            agents, skills = [], []
        if run.state.get('closing'):
            tools = [tool for tool in tools if tool['name'] not in {'web_search', 'execute_skill', team_runs.TOOL}
                     and (tool['name'] != 'save_markdown' or run.state.get('closing_saves', 0) < 1)]
            agents, skills = [], []
        for tool in tools:
            if tool['name'] == 'web_search':
                tool['parameters']['properties']['source']['enum'] = [source for source in
                    tool['parameters']['properties']['source']['enum']
                    if (allowed_sources is None or source in allowed_sources)
                    and not run.state.get('search_health', {}).get(source, {}).get('blocked')]
        pending = db.get(TaskAction, UUID(run.state['pending_action_id'])) if run.state.get('pending_action_id') else None
        if run.state.get('protocol_version', 1) >= 2:
            materials = durable['file_read_progress']
            run.state = {**run.state, 'runtime': {**run.state.get('runtime', {}), 'materials': {
                'files': len(materials), 'covered_characters': sum(item['covered_characters'] for item in materials),
                'total_characters': sum(item['total_characters'] for item in materials),
                'notes': len(durable['material_notes']), 'coverage_is_verification': False}}}
        if run.state.get('protocol_version', 1) >= 2 and '_source_keys' not in run.state:
            from app.modules.agents.loop_memory import source_key
            run.state = {**run.state, '_source_keys': sorted({source_key(entry['url']) for entry in durable['evidence']} - {''})}
        methods = []
        workflow = guided.bound(run.request)
        if method := workflow or run.request.get('_default_skill'):
            from app.modules.agents.loop_tools import check_skill_access
            check_skill_access(db, run, method, allowed)
            methods.append({**{key: method[key] for key in ('key', 'name', 'instructions')}, 'required': bool(workflow),
                            'release_no': method.get('release_no'), 'resources': [item['path'] for item in method.get('resource_index', [])]})
        for loaded in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                TaskAction.name == 'load_skill', TaskAction.status == 'completed').order_by(TaskAction.position.desc()).limit(4)):
            from app.modules.agents.loop_tools import check_access
            check_access(db, run, loaded, allowed)
            saved = loaded.arguments.get('_skill', {})
            if saved and saved.get('key') not in {item['key'] for item in methods}:
                methods.append({'key': saved['key'], 'name': saved['name'], 'instructions': saved['instructions'],
                                'release_no': saved.get('release_no'), 'resources': [item['path'] for item in saved.get('resource_index', [])]})
        resources = {}
        from app.modules.agents.loop_tools import check_access
        for read in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.org_id == run.org_id,
                TaskAction.owner_id == run.owner_id, TaskAction.name == 'read_package_resource',
                TaskAction.status == 'completed').order_by(TaskAction.position.desc()).limit(16)):
            if read.arguments.get('_versioned_resource'):
                check_access(db, run, read, allowed)
                entry = read.result
                resources.setdefault((entry['release_id'], entry['path']), {key: entry[key]
                    for key in ('release_id', 'path', 'sha256', 'content')})
        workflow_context = None
        if workflow:
            runtime = guided.config(workflow)
            workflow_context = {'release_no': workflow['release_no'], 'output': runtime['output'],
                'output_schema': runtime['output_schema'], 'denied_tools': run.state.get('_skill_denied_tools', []),
                'resource_paths': [item['path'] for item in workflow.get('resource_index', [])]}
        return {'id': str(run.id), 'org_id': run.org_id, 'owner_id': run.owner_id, 'state': copy.deepcopy(run.state),
            **durable,
            'expert': expert, 'loaded_skill_methods': list(reversed(methods)),
            'skill_workflow': workflow_context, 'loaded_skill_resources': list(reversed(list(resources.values())[:4])),
            'selected_material': turn_capabilities.material_context(db, run)
                if run.request.get('_selection', {}).get('action') in {'execute_skill', 'delegate'} else '',
            'request': request_data, 'rounds': run.rounds, 'round_limit': round_limit(run.state), 'permissions': allowed, 'tools': tools, 'agents': agents, 'skills': skills,
            'connection': ModelConnection(model.provider, 'chat', model.base_url, model.model_name,
                                          model.temperature, min(model.max_tokens, 8192), secret,
                                          context_window_tokens=model.context_window_tokens),
            'window': model.context_window_tokens,
            'pending': {'id': pending.id, 'kind': pending.kind, 'name': pending.name,
                        'arguments': pending.arguments, 'result': pending.result, 'status': pending.status} if pending else None}


# 持久化公开进度摘要；不保存或展示模型隐式思维链。
def progress(job, message, stage=None):
    with SessionFactory.begin() as db:
        run, _, _ = locked(db, job)
        if stage:
            run.stage = stage
        event(db, run, 'status', {'message': message, 'stage': run.stage})
        sync_message(db, run)


def record_context(job, metrics):
    """仅持久化可公开的计数，不保存上游提示词、密钥或原始响应。"""
    with SessionFactory.begin() as db:
        run, _, _ = locked(db, job)
        state = copy.deepcopy(run.state)
        runtime = refresh_runtime(state)
        previous = runtime.get('context', {})
        runtime['context'] = metrics
        run.state = state
        if metrics.get('compacted') and (not previous.get('compacted') or any(
                previous.get(key) != metrics.get(key) for key in ('omitted_observations', 'omitted_sources'))):
            event(db, run, 'context_compacted', {'message': '已按模型预算整理来源与动作摘要，完整结果仍保留在检查点',
                'phase': runtime['phase'], 'current_task_id': runtime['current_task_id'], 'context': metrics})


# 筛选模型实测指标并按调用标识去重，将本次计量合并进运行状态并追加事件。
def _record_model_metrics(db, run, metrics, role, call_key):
    from app.modules.agents.model_metrics import ROLES, safe_metrics
    metrics = safe_metrics(metrics)
    if role not in ROLES or not metrics:
        return
    state = copy.deepcopy(run.state)
    keys = state.get('_model_metric_keys', [])
    fingerprint = hashlib.sha256(str(call_key).encode()).hexdigest()
    if fingerprint in keys:
        return
    state['_model_metric_keys'] = (keys + [fingerprint])[-128:]
    state.setdefault('runtime', {}).setdefault('model_metrics', {})[role] = metrics
    run.state = state
    label = {
        'coordinator': '协调模型调用完成', 'planning': '规划模型调用完成', 'writing': '章节模型调用完成',
        'review': '独立检查调用完成', 'delegation': '子任务模型调用完成'}[role]
    if metrics.get('outcome') in {'truncated', 'incomplete', 'failed'}:
        label = {'truncated': '模型输出截断，已记录本次用量', 'incomplete': '模型响应未完整结束',
                 'failed': '模型调用未完成，已保留诊断'}[metrics['outcome']]
    event(db, run, 'model_measured', {'role': role, 'metrics': metrics, 'message': label})


# 在短事务中校验运行租约后写入模型计量，过期消费者不能更新当前运行。
def record_model_metrics(job, metrics, role, call_key):
    with SessionFactory.begin() as db:
        run, _, _ = locked(db, job)
        _record_model_metrics(db, run, metrics, role, call_key)


def reschedule(job):
    """只在一个动作完成后让出执行权，已有运行预算继续生效。"""
    with SessionFactory.begin() as db:
        run, task, _ = locked(db, job)
        if run.state.get('pending_action_id'):
            raise ModelCallError('TASK_ACTION_CHANGED', '动作尚未结束，不能分段移交')
        run.status = 'queued'
        task.status, task.attempts = 'queued', 0
        task.available_at = db.scalar(select(func.clock_timestamp()))
        task.lease_token, task.lease_until = None, None
        event(db, run, 'execution_rescheduled', {'message': '已保存本段进度，继续执行后续工作'})
        sync_message(db, run)


# 对所有状态变更使用一次短事务，并由行锁保护恢复版本及动作序号。
def advance_controlled_search(job):
    from app.modules.skills import controlled_search

    with SessionFactory.begin() as db:
        run, task, permissions = locked(db, job)
        require_releases(db, run, permissions)
        skill = guided.bound(run.request)
        if not guided.is_controlled_search(skill) or run.state.get('pending_action_id'):
            raise ModelCallError('TASK_ACTION_CHANGED', '受控搜索的发布版或动作检查点已改变')
        rows = db.scalars(select(TaskAction).where(TaskAction.org_id == run.org_id, TaskAction.run_id == run.id,
            TaskAction.owner_id == run.owner_id).order_by(TaskAction.position)).all()
        tools, sources = guided.policy_tools(db, run.org_id, run.request, run.state)
        arguments = run.request['skill_arguments']
        action = controlled_search.next_action(skill, arguments, rows, tools, sources)
        if action is None:
            state = copy.deepcopy(run.state)
            for item in state['tasks']:
                item['status'] = 'completed'
            publish_completion(db, run, task, state, controlled_search.report(arguments, rows), '受控搜索已完成')
            return run.status
    return apply_action(job, action)


def apply_action(job, action):
    with SessionFactory.begin() as db:
        run, task, allowed = locked(db, job)
        state = copy.deepcopy(run.state)
        previous_runtime = copy.deepcopy(state.get('runtime', {}))
        run.rounds += 1
        if run.rounds > round_limit(state):
            raise ModelCallError('TASK_STEP_LIMIT', '已达到当前执行轮数上限，请缩小任务后重新发起')
        data = action.model_dump(mode='json')
        research_budget.enforce(state, action)
        execution_budget.enforce(state, action)
        execution_budget.record(state, action, run.rounds, round_limit(state))
        if '\\u0000' in json.dumps(data):
            raise ModelCallError('TASK_INVALID_ACTION', '模型动作包含无效字符')
        if action.action == 'ask':
            if not action.questions or len({q.id for q in action.questions}) != len(action.questions):
                raise ModelCallError('TASK_INVALID_ACTION', '提问需要互不重复的问题标识')
            run.status, run.stage = 'waiting_input', 'clarifying'
            state['pending'] = {'summary': action.summary, 'questions': data['questions']}
        elif action.action == 'plan':
            if not action.tasks or len({t.id for t in action.tasks}) != len(action.tasks):
                raise ModelCallError('TASK_INVALID_ACTION', '计划需要互不重复的任务项')
            from app.modules.agents.runtime_policy import reconcile_plan
            state['tasks'] = reconcile_plan(state['tasks'], data['tasks'])
            state['plan_version'] += 1
            state['approved_version'] = None
            state['reviewed'] = False
            state['pending'] = {'summary': action.summary}
            run.status, run.stage = 'waiting_plan', 'planning'
            if state.get('plan_approval') == 'automatic':
                state['approved_version'] = state['plan_version']
                state.pop('pending', None)
                run.status, run.stage = 'running', 'executing'
        elif action.action == 'focus_tools':
            if run.request.get('_integration'):
                raise ModelCallError('TASK_INVALID_ACTION', '本任务仅使用所选外部材料，不可再选择工具')
            if (state.get('protocol_version', 1) < 2
                    or not state.get('approved_version') or state['approved_version'] != state['plan_version']):
                raise ModelCallError('TASK_PLAN_REQUIRED', '须先确认计划，再选择执行能力')
            from app.modules.agents.coordinator_capabilities import select_focus
            from app.modules.agents.loop_tools import available
            scope, _ = guided.policy_tools(db, run.org_id, run.request, state)
            if run.request.get('_connector_grant'):
                from app.services.connector_tasks import capabilities, validate_grant
                tools, _ = capabilities(validate_grant(db, run, allowed))
            else:
                tools, _, _ = available(db, run.org_id, allowed, profile=run.request.get('_expert'), tool_scope=scope)
            select_focus(state, action.arguments, tools)
        # 工具、委派和审阅先登记为持久动作；动作获准并领取后才会产生外部调用。
        elif action.action in {'tool', 'delegate', 'reflect'}:
            if run.request.get('_connector_grant') and action.action == 'reflect' and not state.get('_github_list_read'):
                raise ModelCallError('TASK_REVIEW_REQUIRED', '请先读取所选仓库的 PR 列表再审阅')
            if run.request.get('_integration') and not run.request.get('_lark_skill') and action.action != 'reflect':
                raise ModelCallError('TASK_INVALID_ACTION', '本任务只整理所选外部材料，禁止额外工具和委派，请直接审阅并在会话交付')
            if not state.get('approved_version') or state['approved_version'] != state['plan_version']:
                raise ModelCallError('TASK_PLAN_REQUIRED', '执行前必须先形成清单并由用户确认')
            if state.get('closing'):
                if action.action == 'delegate' or action.name in {'web_search', 'execute_skill', team_runs.TOOL}:
                    raise ModelCallError('TASK_CLOSING_ACTION', '收尾阶段请直接利用 evidence 和 working_draft 修订、更新清单并 reflect，不再检索或委派额外审阅')
                if action.name == 'save_markdown':
                    if state.get('closing_saves', 0) >= 1:
                        raise ModelCallError('TASK_CLOSING_ACTION', '收尾阶段只保存一次修订稿；请完成检查并交付，不要继续生成版本')
                    state['closing_saves'] = state.get('closing_saves', 0) + 1
                if action.action == 'reflect':
                    state['closing_reviews'] = state.get('closing_reviews', 0) + 1
            from app.modules.agents.loop_tools import validate_action
            arguments = validate_action(db, run, action, allowed)
            if (action.name == 'lark_cli' and (matched := arguments.get('_resolved_skill'))
                    and matched not in state.get('_lark_loaded', [])):
                state['_lark_loaded'] = sorted({*state.get('_lark_loaded', []), matched})
                event(db, run, 'feishu_skill_loaded', {'message': f'已按本次命令加载飞书技能 {matched}'})
            if action.action == 'reflect' and state.get('protocol_version', 1) >= 2:
                documents = list(db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
                    TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                    TaskAction.status == 'completed', TaskAction.name.in_(['write_document_section', 'assemble_document']))
                    .order_by(TaskAction.position)))
                if documents:
                    latest = documents[-1]
                    if ((latest.name != 'assemble_document' and len(documents) > 1)
                            or arguments.get('candidate_file_id') != str(latest.id)):
                        raise ModelCallError('TASK_REFLECTION_ARGUMENTS',
                            '已生成文稿必须先完成合并，再用 arguments.candidate_file_id 审查最新完整文件；短摘要不能代替文件审查')
            task_id = action.task_id
            if state.get('protocol_version', 1) >= 2:
                task_id = task_id or refresh_runtime(state).get('current_task_id') or ''
                if task_id and task_id not in {item['id'] for item in state['tasks']}:
                    raise ModelCallError('TASK_PLAN_CHANGED', '动作关联的任务不属于当前已确认计划')
            row = TaskAction(id=uuid4(), org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
                position=run.rounds, kind=action.action, name=action.name or action.action,
                arguments={**arguments, 'summary': action.summary, 'task_id': task_id})
            db.add(row)
            db.flush()
            if row.name == team_runs.TOOL and row.kind == 'tool':
                team_runs.register(db, run, row)
            state['pending_action_id'] = str(row.id)
            if action.action != 'reflect' and not (action.name == 'export_document' and state.get('reviewed_file')
                    and arguments.get('file_id') == state['reviewed_file']['file_id']):
                state['reviewed'] = False
            for item in state['tasks']:
                if item['id'] == task_id and item['status'] == 'pending':
                    item['status'] = 'running'
            from app.modules.agents.loop_tools import check_access
            check_access(db, run, row, allowed)
            row.authorization = execution_policy.authorize_task(db, run, row, allowed, state=state)
            if row.authorization['decision'] == 'ask':
                run.status, run.stage = 'waiting_tool', 'permission'
                state['pending'] = {'action_id': str(row.id), 'name': row.name,
                                    'summary': action.summary, 'arguments': action.arguments, 'reason': row.authorization['reason'], 'authorization': row.authorization}
                from app.services import lark_tasks
                if lark_tasks.requires_confirmation(run, row):
                    state['pending'].update(lark_tasks.approval_card(row))
                if row.name == 'csv_statistics':
                    from app.modules.agents.sandbox_execution import pending_card
                    state['pending'].update(pending_card(run, row))
            else:
                run.stage = 'reflecting' if action.action == 'reflect' else 'executing'
        elif action.action == 'update_tasks':
            if not state.get('approved_version') or state['approved_version'] != state['plan_version']:
                raise ModelCallError('TASK_PLAN_REQUIRED', '更新进度前必须确认当前计划')
            current = {item['id']: item for item in state['tasks']}
            if bool(data['tasks']) == bool(data['changes']) or action.arguments:
                raise ModelCallError('TASK_INVALID_ACTION', '进度更新必须提供非空changes（或旧顶层tasks），不能放在arguments中')
            updates = data['tasks'] or [{**current.get(change['task_id'], {}),
                'id': change['task_id'], 'status': change['status'], 'evidence_action_ids': change['evidence_action_ids']} for change in data['changes']]
            if len({item['id'] for item in updates}) != len(updates):
                raise ModelCallError('TASK_INVALID_ACTION', '同一任务不能重复更新')
            differences = []
            rank = {'pending': 0, 'running': 1, 'completed': 2}
            for item in updates:
                if item['id'] not in current or item['title'] != current[item['id']]['title'] or item['acceptance'] != current[item['id']]['acceptance']:
                    raise ModelCallError('TASK_PLAN_CHANGED', '变更任务内容需要重新提交计划确认')
                before = current[item['id']]['status']
                if rank[item['status']] < rank[before]:
                    raise ModelCallError('TASK_INVALID_ACTION', '已确认的完成进度不能倒退，范围变更请重新提交计划')
                references = item.get('evidence_action_ids', [])
                if references:
                    found = set(db.scalars(select(TaskAction.id).where(TaskAction.run_id == run.id,
                        TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
                        TaskAction.status == 'completed', TaskAction.id.in_([UUID(value) for value in references]))))
                    if found != {UUID(value) for value in references}:
                        raise ModelCallError('TASK_INVALID_ACTION', '进度引用必须来自本任务真实成功的动作')
                if before != item['status']:
                    differences.append({'task_id': item['id'], 'before': before, 'after': item['status'],
                        'evidence_action_ids': references})
                current[item['id']]['status'] = item['status']
                if references:
                    current[item['id']]['evidence_action_ids'] = references
            if not differences:
                raise ModelCallError('TASK_INVALID_ACTION', '本次更新未改变任何任务状态，请执行具体工作或提交真实进度变化')
            state['tasks'] = list(current.values())
            if state.get('protocol_version', 1) >= 2:
                # 编辑任务清单不会产生证据或文档，已用的检索预算
                # 与无进展计数也须跨这些状态变化保留。
                refresh_runtime(state)
        # 将完成请求与已保存的审阅结果和交付条件对照，防止模型只靠发送“完成”就结束任务。
        elif action.action == 'final':
            if not state['tasks'] or any(item['status'] != 'completed' for item in state['tasks']) or not state.get('reviewed'):
                raise ModelCallError('TASK_REVIEW_REQUIRED', '交付前需完成任务清单并通过独立反思检查。请先提交 action="reflect"，arguments={"candidate":"完整交付正文"}，不要直接final。')
            if action.content.strip() != state.get('reviewed_content', '').strip():
                raise ModelCallError('TASK_REVIEW_REQUIRED', '最终正文必须与已通过独立检查的 candidate 一致；修改后需再次反思检查')
            if not action.content.strip():
                raise ModelCallError('TASK_INVALID_ACTION', '最终交付内容不能为空')
            guided.check_delivery(db, run, state, action.content)
            register_deliveries(db, run, state)
            run.status, run.stage, run.finished_at = 'completed', 'completed', datetime.now(UTC)
            state['final'] = action.content
            conversation = db.get(Conversation, run.conversation_id)
            conversation.updated_at = datetime.now(UTC)
            sync_message(db, run, action.content)
            from app.services.conversation_memory import after_complete
            after_complete(db, conversation, db.get(Message, run.id))
        if run.status in WAITING:
            run.revision += 1
            task.status, task.lease_token, task.lease_until = 'waiting', None, None
        elif run.status == 'completed':
            task.status, task.lease_token, task.lease_until = 'succeeded', None, None
        run.state = state
        if state.get('protocol_version', 1) >= 2:
            runtime = refresh_runtime(state, phase='reviewing' if action.action == 'reflect' else None)
            if any(previous_runtime.get(key) != runtime.get(key) for key in ('phase', 'current_task_id')):
                event(db, run, 'phase_changed', {'phase': runtime['phase'], 'current_task_id': runtime['current_task_id'],
                    'message': {'planning': '进入计划准备阶段', 'executing': '继续已确认计划中的当前工作', 'reviewing': '进入交付核验阶段'}[runtime['phase']]})
        event(db, run, action.action, {'message': f'已更新 {len(differences)} 项任务状态' if action.action == 'update_tasks' else action.summary,
            'stage': run.stage, **({'changes': differences} if action.action == 'update_tasks' else {})})
        if run.status not in TERMINAL and complete_reviewed(db, run, task, state):
            return run.status
        sync_message(db, run)
        return run.status


# 动作开始前再做权限和审批复核，旧 Worker 不能执行新令牌下的动作。
def start_action(job):
    with SessionFactory.begin() as db:
        run, task, allowed = locked(db, job)
        row = db.get(TaskAction, UUID(run.state['pending_action_id']))
        if row.status not in {'pending', 'running'}:
            raise ModelCallError('TASK_ACTION_CHANGED', '动作状态已改变')
        from app.modules.agents.loop_tools import check_access
        check_access(db, run, row, allowed)
        row.authorization = execution_policy.authorize_task(db, run, row, allowed)
        if row.name == 'lark_cli' and row.authorization['decision'] == 'allow':
            from app.services import lark_tasks
            if lark_tasks.is_message(row):
                lark_tasks.recheck_sender(db, run, row)
                row.authorization = execution_policy.authorize_task(db, run, row, allowed)
        if row.authorization['decision'] == 'ask':
            row.status = 'pending'
            run.state = {**run.state, 'pending': {'action_id': str(row.id), 'name': row.name,
                'summary': row.arguments['summary'], 'arguments': {k:v for k,v in row.arguments.items() if not k.startswith('_')},
                'reason': row.authorization['reason'], 'authorization': row.authorization}}
            from app.services import lark_tasks
            if lark_tasks.requires_confirmation(run, row):
                run.state['pending'].update(lark_tasks.approval_card(row))
            if row.name == 'csv_statistics':
                from app.modules.agents.sandbox_execution import pending_card
                run.state['pending'].update(pending_card(run, row))
            run.status, run.stage, run.revision = 'waiting_tool', 'permission', run.revision + 1
            task.status, task.lease_token, task.lease_until = 'waiting', None, None
            event(db, run, 'permission_required', {'message': '当前动作需要确认授权范围', 'reason': row.authorization['reason'], 'authorization': row.authorization})
            return None
        if row.name in {'read_file', 'csv_statistics'} and row.arguments.get('local_node_id') and not row.result.get('_local_input'):
            from app.modules.agents.local_workspace_files import request_version
            result = request_version(db, run, row.arguments)
            if result['status'] != 'synced':
                # Keep the approved action pending without holding a worker slot or a DB transaction.
                if not row.result.get('_waiting_for_device'):
                    row.result = {**row.result, '_waiting_for_device': True}
                    event(db, run, 'status', {'message': '等待本地目录连接器提供所选文件，设备连接后继续'})
                run.status, task.status = 'queued', 'queued'
                task.available_at = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=10)
                task.attempts, task.lease_token, task.lease_until = 0, None, None
                return None
            # Keep the approved action arguments immutable; the resolved file is an execution checkpoint.
            row.result = {**row.result, '_local_input': {'file_id': str(result['file_id']),
                          '_workspace_entry_id': str(result['entry_id'])}}
        private_listing = row.name == 'list_files' and (run.request.get('workspace') or {}).get('project_workspace_id')
        if private_listing or row.name in {'read_file', 'load_skill', 'read_package_resource', 'execute_skill', team_runs.TOOL} or row.kind == 'delegate':
            run.state = {**run.state, '_restricted_context': True}
        now = datetime.now(UTC)
        row.result = {**row.result, '_started_at': now.isoformat()}
        row.status = 'running'
        event(db, run, 'action_started', {'action_id': str(row.id), 'name': row.name, 'message': row.arguments['summary']})
        return row.id


# 外部调用结束后保存真实观察；已完成动作通过 pending 检查点不会再次执行。
def finish_action(job, ident, result, error=False):
    with SessionFactory.begin() as db:
        run, task, allowed = locked(db, job)
        row = db.get(TaskAction, ident)
        from app.modules.agents.loop_tools import check_access
        check_access(db, run, row, allowed)
        if execution_policy.authorize_task(db, run, row, allowed)['decision'] != 'allow':
            raise ModelCallError('EXECUTION_APPROVAL_REQUIRED', '执行策略已改变，请重新确认当前动作')
        if row.name == 'csv_statistics' and not error:
            from app.modules.agents.sandbox_execution import publish as publish_sandbox

            result = publish_sandbox(db, run, row, job, result)
        started = row.result.get('_started_at')
        execution_ms = max(0, int((datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds() * 1000)) if started else None
        row.status, row.result, row.finished_at = 'failed' if error else 'completed', ({**row.result, **result} if error else result), datetime.now(UTC)
        state = copy.deepcopy(run.state)
        state.pop('pending_action_id', None)
        state.pop('approved_action_id', None)
        if run.request.get('handoff') and not error:
            if row.name == 'read_knowledge_excerpt':
                state['_handoff_reads'] = [*state.get('_handoff_reads', []), str(ident)]
            if row.name == 'export_document':
                state['_handoff_export'] = str(ident)
        if row.kind == 'tool' and row.name == 'read_file' and row.arguments.get('file_id') and row.arguments.get('offset', 0) == 0:
            state['_attachments_prepared'] = list(dict.fromkeys([
                *state.get('_attachments_prepared', []), str(row.arguments['file_id'])]))
        if row.kind == 'tool' and row.name == 'read_file' and not error:
            funding_policy.record_attachment_title(run.request, state, result)
            digest = result.get('sha256') or result.get('content_sha256')
            if result.get('entry_id') and digest:
                evidence = {'entry_id': result['entry_id'], 'file_id': result['file_id'], 'sha256': digest}
                sources = state.setdefault('_workspace_reads', [])
                if evidence not in sources:
                    sources.append(evidence)
            if result.get('content'):
                state['_attachments_read'] = list(dict.fromkeys([*state.get('_attachments_read', []), str(result['file_id'])]))
            state['_has_material_evidence'] = bool(result.get('content') and result.get('sha256')) or state.get('_has_material_evidence', False)
        if row.kind == 'tool' and row.name == 'web_search':
            from app.modules.agents.loop_tools import record_search_health
            record_search_health(state, row.arguments, result, error)
            if research_budget.enabled(state):
                was_closed = research_budget.progress(state).get('closed', False)
                result = {**result, 'research_progress': research_budget.record(state, row.arguments, result, error, ident)}
                row.result = {**row.result, **result}
                if not was_closed and research_budget.progress(state)['closed']:
                    event(db, run, 'research_closed', {'message': '本轮检索已结束，已保存来源将用于整理成稿；资料缺口需明确说明',
                        'research': research_budget.progress(state)})
        observation = {'id': str(ident), 'kind': row.kind, 'name': row.name,
                       'result': json.dumps(result, ensure_ascii=False)}
        if row.name in {'lark_reference', 'lark_cli'} and run.request.get('_lark_skill') and not error:
            if row.name == 'lark_reference' and result.get('path') == 'SKILL.md' and result.get('offset') == 0:
                state['_lark_loaded'] = sorted(set(state.get('_lark_loaded', [])) | {result['key']})
        elif row.name in {'github_list_open_prs', 'github_get_pr_summary'} and run.request.get('_connector_grant'):
            # Keep bounded PR results as valid JSON even with long titles.
            if row.name == 'github_list_open_prs' and not error:
                state['_github_list_read'] = True
                state['_github_pr_numbers'] = sorted(
                    set(state.get('_github_pr_numbers', [])) | {pr['number'] for pr in result['items']}
                )
        elif row.name == team_runs.TOOL:
            observation['result'] = team_runs.coordinator_result(result)
        elif row.kind == 'tool' and row.name in {'web_search', 'read_package_resource', 'read_file'}:
            from app.modules.agents.loop_model import observation_context
            observation = observation_context(observation)
        else:
            observation['result'] = observation['result'][:14000]
        state['observations'] = (state['observations'] + [observation])[-12:]
        if row.kind == 'reflect' and not error:
            state['reviewed'] = result.get('passed') is True
            state['reviewed_content'] = (row.arguments.get('candidate') or result.get('candidate', '')) if state['reviewed'] else ''
            if state['reviewed'] and result.get('reviewed_file'):
                state['reviewed_file'] = result['reviewed_file']
            else:
                state.pop('reviewed_file', None)
            state['review_failures'] = 0 if state['reviewed'] else state.get('review_failures', 0) + 1
        if result.get('file') and not (row.name == 'export_document' and any(
                item['id'] == result['file']['id'] for item in state['artifacts'])):
            state['artifacts'] = state['artifacts'] + [result['file']]
        if state.get('protocol_version', 1) >= 2:
            runtime = refresh_runtime(state)
            # 以结果指纹识别重复动作；调用成功但没有新增内容时，不能据此重置停滞计数。
            signatures = state.get('_progress_signatures', [])
            if row.name == 'web_search' and not error:
                from app.modules.agents.loop_memory import source_key
                keys = {source_key(str(item.get('url', ''))) for item in result.get('items', [])} - {''}
                old_keys = set(state.get('_source_keys', []))
                progressed = bool(keys - old_keys)
                state['_source_keys'] = sorted(old_keys | keys)
            elif row.name == 'read_file':
                from app.modules.agents.loop_memory import durable_context
                previous_reads = durable_context(db.scalars(select(TaskAction).where(
                    TaskAction.run_id == run.id, TaskAction.id != row.id, TaskAction.name == 'read_file',
                    TaskAction.status == 'completed').order_by(TaskAction.position)))['file_read_progress']
                old = next((item for item in previous_reads if item['file_id'] == result.get('file_id')
                    and item['sha256'] == result.get('sha256')), {})
                start = result.get('offset', 0)
                end = start + len(result.get('content', ''))
                progressed = not error and end > start and not any(a <= start and b >= end for a, b in old.get('ranges', []))
            else:
                signature = hashlib.sha256(json.dumps({'name': row.name, 'result': result}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                progressed = not error and signature not in signatures
                if progressed:
                    state['_progress_signatures'] = (signatures + [signature])[-96:]
            runtime['stagnant_rounds'] = 0 if progressed else runtime.get('stagnant_rounds', 0) + 1
            if runtime['stagnant_rounds'] == 2:
                event(db, run, 'progress_warning', {'phase': runtime['phase'], 'current_task_id': runtime['current_task_id'],
                    'message': '近期操作未增加新证据或产物，请利用已有结果推进或明确说明缺口'})
        run.state = state
        event(db, run, 'action_finished', {'action_id': str(ident), 'name': row.name, 'status': row.status,
            **({'execution_ms': min(execution_ms, 1_000_000_000)} if execution_ms is not None else {})})
        selected = run.request.get('_selection', {})
        if not error and (row.name == selected.get('action') or (row.kind == 'delegate' and selected.get('action') == 'delegate')):
            for item in state['tasks']:
                item['status'] = 'completed'
            publish_completion(db, run, task, state, turn_capabilities.delivery(row, result), '所选能力已完成', selected_action=row.id)
            return run.status
        if row.kind == 'reflect' and not error and _complete_close_reading_review(db, run, task, state, allowed):
            return run.status
        if complete_reviewed(db, run, task, state):
            return run.status
        if state.get('runtime', {}).get('stagnant_rounds', 0) >= 5:
            run.status, run.stage, run.last_error_code, run.finished_at = 'failed', 'failed', 'TASK_NO_PROGRESS', datetime.now(UTC)
            task.status, task.lease_token, task.lease_until = 'failed', None, None
            event(db, run, 'failed', {'code': run.last_error_code, 'message': failure_message(run.last_error_code)})
            sync_message(db, run)
            return run.status
        if row.kind == 'reflect' and state.get('closing') and not state.get('reviewed') and state.get('closing_reviews', 0) >= 2:
            run.status, run.stage, run.last_error_code, run.finished_at = 'failed', 'failed', 'TASK_REVIEW_NOT_CONVERGED', datetime.now(UTC)
            task.status, task.lease_token, task.lease_until = 'failed', None, None
            event(db, run, 'failed', {'code': run.last_error_code, 'message': failure_message(run.last_error_code)})
            sync_message(db, run)
        return run.status


# 文稿子 Agent 各阶段分别保存检查点，进程重启可复用已验证的提纲和正文。
def child_checkpoint(job, ident, key, value):
    with SessionFactory.begin() as db:
        run, _, _ = locked(db, job)
        row = db.get(TaskAction, ident)
        row.result = {**row.result, key: value}
        if key == 'document_section' and value.get('model_metrics'):
            _record_model_metrics(db, run, value['model_metrics'], 'writing', f'writing:{ident}')
        event(db, run, 'subagent_checkpoint', {'action_id': str(ident), 'stage': key, 'message': '子 Agent 已完成：' + key})


# 保存可见失败，不将服务堆栈或上游原始正文传到客户端；失去租约时不覆盖新任务。
def finish_error(job, code, details=None):
    if code == 'TASK_LEASE_LOST':
        return
    with SessionFactory.begin() as db:
        organization_lock(db, job['org_id'], shared=True)
        set_memory_scope(db, job['org_id'], job['owner_id'])
        run = own(db, job['org_id'], job['owner_id'], job['run_id'], True)
        task = db.scalar(select(TaskJob).where(TaskJob.id == job['id']).with_for_update())
        if task.lease_token != job['lease_token'] or run.status in TERMINAL:
            return
        run.status, run.stage, run.last_error_code, run.finished_at = 'failed', 'failed', code, datetime.now(UTC)
        if run.state.get('pending_action_id'):
            pending = db.get(TaskAction, UUID(run.state['pending_action_id']))
            if pending and pending.status == 'running':
                # A worker can stop after the CLI submitted a write but before its receipt was saved.
                if (pending.name == 'lark_cli' and pending.result.get('_lark_dispatched')
                        and code not in {'INTEGRATION_REVOKED', 'LARK_DENIED', 'INTEGRATION_CHECK_FAILED'}):
                    run.last_error_code = code = 'LARK_OUTCOME_UNKNOWN'
                    pending.result = {**pending.result, 'external_outcome': 'external_outcome_unknown'}
                pending.status = 'failed'
                pending.result = {**pending.result, 'code': code, 'error': '本步骤未完成，保留已有检查点'}
                if pending.name in {'csv_statistics', 'run_python', 'inspect_inputs'}:
                    from app.models.tasks import TaskSandboxAttempt

                    attempt = db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.action_id == pending.id,
                        TaskSandboxAttempt.phase.in_(['created', 'running', 'sealed', 'unknown'])).with_for_update())
                    if attempt:
                        attempt.phase = 'unknown'
                        pending.result = {**pending.result, 'external_outcome': 'external_outcome_unknown'}
                    run.state = {**run.state, '_permission_grants': [item for item in run.state.get('_permission_grants', [])
                        if item.get('action_id') != str(pending.id)]}
                elif pending.name != team_runs.TOOL and code in {'EXECUTION_REVOKED', 'AUTHZ_CHECK_UNAVAILABLE', 'EXECUTION_RECOVERY_REQUIRED'}:
                    pending.result = {**pending.result, 'external_outcome': 'external_outcome_unknown'}
        team_runs.stop(db, run, 'failed', code)
        task.status, task.lease_token, task.lease_until = 'failed', None, None
        from app.modules.agents.harness import safe_failure_details
        details = safe_failure_details(details)
        message = failure_message(code, details)
        event(db, run, 'failed', {'code': code, 'message': message, **({'details': details} if details else {})})
        sync_message(db, run, error_message=message)


# 显式重试保留已完成步骤与待执行动作，但重新检查模型、权限和预算上限。
def require_releases(db, run, allowed):
    if run.request.get('_integration') or run.request.get('_connector_grant'):
        from app.services.integration_access import guard
        guard(db,run)
    if skill := run.request.get('_selection', {}).get('_skill') or run.request.get('_default_skill'):
        from app.services.chat_skills import require_snapshot
        require_snapshot(db, run.org_id, skill, allowed)
    if run.expert_release_id:
        from app.services import definition_catalog
        try:
            definition_catalog.check_snapshot(db, run.org_id, run.request['_expert'], allowed)
        except ModelCallError as error:
            fail(409, error.code, error.message)


def retry(db, ctx, ident):
    from app.modules.agents import workspace_scope
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    run = own(db, ctx.org_id, ctx.member.id, ident, True)
    workspace_scope.active(db, run.org_id, run.owner_id, run.request.get('workspace'), retry=True)
    execution_policy.require_run(db, run, ctx.permissions)
    access.assert_epoch(db, ctx, run)
    require_releases(db, run, ctx.permissions)
    if '_sandbox_input' in run.request:
        from app.models.tasks import TaskSandboxAttempt

        if db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.run_id == run.id,
                TaskSandboxAttempt.phase.in_(['created', 'running', 'sealed', 'unknown'])).limit(1)):
            fail(409, 'SANDBOX_OUTCOME_UNKNOWN', '请先核查 Runner 是否已停止原尝试')
    if db.scalar(select(TaskAction.id).where(TaskAction.run_id == run.id,
            TaskAction.result['external_outcome'].astext == 'external_outcome_unknown').limit(1)):
        fail(409, 'EXTERNAL_OUTCOME_UNKNOWN', '请先核对外部执行结果，再新建明确的恢复任务')
    if not REQUIRED.issubset(permissions(db, ctx.org_id, ctx.member.id)) or run.status != 'failed':
        fail(409, 'TASK_RETRY_UNAVAILABLE', '当前任务不可重试')
    recovery = recovery_options(run)
    if not recovery['can_retry']:
        fail(409, 'TASK_RETRY_UNAVAILABLE', '当前任务不能继续自动尝试，请查看检查缺口并调整要求')
    if team_runs.enabled(run.request.get('_expert')) and not team_runs.retry_possible(
            team_runs.summaries(db, run), run.state.get('pending_action_id')):
        fail(409, 'TEAM_RETRY_EXHAUSTED', '必需成员或其依赖已达到尝试上限')
    require_queue_capacity(db, ctx.org_id, ctx.member.id)
    if '_sandbox_input' not in run.request:
        model = db.get(ModelConfig, run.model_config_id)
        if not model or not model.is_enabled or model_stamp(model) != run.model_snapshot:
            fail(409, 'TASK_MODEL_CHANGED', '模型已改变，请使用当前配置新建任务')
    elif run.request['_sandbox_input'].get('protocol') != 2:
        fail(409, 'SANDBOX_PROFILE_CHANGED', '旧任务仅可完成收尾，请新建任务')
    task = db.scalar(select(TaskJob).where(TaskJob.run_id == run.id).with_for_update())
    previous_protocol = run.state.get('protocol_version', 1)
    if '_code' in run.request:
        from app.modules.agents.code_tasks import resume
        return resume(db, run, task, ctx)
    run.state = upgrade_state(run.state)
    if previous_protocol < 2:
        event(db, run, 'protocol_upgraded', {'from_version': previous_protocol, 'to_version': 2, 'message': '已适配共享执行协议，保留原任务范围、检查点与工具许可'})
    run.state['runtime']['stagnant_rounds'] = 0
    if recovery['retry_mode'] == 'synthesize':
        state = copy.deepcopy(run.state)
        research_budget.rebuild(state, db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
            TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
            TaskAction.name == 'web_search').order_by(TaskAction.position)))
        research_budget.close_for_recovery(state)
        state.update(research_retry_used=True, round_limit=min(MAX_ROUND_LIMIT, run.rounds + INITIAL_ROUND_LIMIT))
        # 因步数上限结束时，后台进程在检查上限前已经完成待执行动作。
        # 遇到其他类型的检查点不能直接丢弃。
        run.state = state
    if recovery['retry_mode'] == 'finish':
        state = copy.deepcopy(run.state)
        state.update(closing=True, closing_retry_used=True, closing_reviews=0, closing_saves=0,
                     round_limit=min(MAX_ROUND_LIMIT, run.rounds + 16))
        if state.get('pending_action_id'):
            pending = db.get(TaskAction, UUID(state['pending_action_id']))
            if pending and pending.status in {'pending', 'failed'}:
                pending.status, pending.result = 'failed', {**pending.result, 'code': 'TASK_SUPERSEDED_CLOSING',
                    'error': '此未执行动作已由有限收尾流程替代，不再重复检索'}
            state.pop('pending_action_id', None)
            state.pop('approved_action_id', None)
        run.state = state
    task.status, task.attempts, task.available_at = 'queued', 0, db.scalar(select(func.clock_timestamp()))
    if run.state.get('pending_action_id'):
        pending = db.get(TaskAction, UUID(run.state['pending_action_id']))
        if pending and pending.name == team_runs.TOOL:
            team_runs.resume(db, run, pending.id)
        if pending and pending.name == 'csv_statistics':
            run.state = {**run.state, '_permission_grants': [grant for grant in run.state.get('_permission_grants', [])
                                                            if grant.get('action_id') != str(pending.id)]}
        if pending and pending.status == 'failed':
            pending.status = 'pending'
    run.status, run.stage, run.finished_at, run.last_error_code = 'queued', 'resuming', None, None
    run.revision += 1
    event(db, run, 'retry', {'message': {'compact': '已重建有界协调上下文，复用已保存的来源和产物',
        'synthesize': '复用已保存来源进入写作；本次恢复不再联网检索'}.get(recovery['retry_mode'], '从已保存检查点继续')})
    sync_message(db, run)
    return run
