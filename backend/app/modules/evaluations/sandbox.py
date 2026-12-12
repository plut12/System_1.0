"""为每个试次创建独立的内存工具环境，让规划协调器在指定材料范围内执行。

适配器仅能访问本试次内存工具，不接入生产文件、存储和数据库。模型快照排除标准答案与评分断言。
"""
import copy
import hashlib
import json
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from app.integrations.chat_stream import stream_chat
from app.integrations.models import ModelCallError
from app.modules.agents import loop_model
from app.modules.agents.loop_contracts import ReflectInput
from app.modules.agents.loop_tools import TOOL_SCHEMAS, TOOL_DESCRIPTIONS
from app.modules.agents.harness import safe_failure_details
from app.modules.agents.model_metrics import safe_metrics
from app.modules.evaluations.action_schema import EvaluationDecisionSchema, POLICY, TOOLS
from app.modules.workbuddy.runtime import resource_text
from app.services.context_builder import estimate

class Sandbox:
    # 为单次评测建立独立材料、文件集合、计时和事件状态，模型连接由调用方提供。
    def __init__(self, profile, case, config, connection, emit, *, upstream=stream_chat):
        self.profile, self.case, self.config = profile, case, config
        self.connection, self.emit, self.upstream = connection, emit, upstream
        self.tools = [name for name in TOOLS if name in profile.get('tool_keys', TOOLS)]
        self.files = {}
        self.material_id = str(uuid4())
        self.files[self.material_id] = {'id': self.material_id, 'name': '测试论文.md', 'content': case['material']}
        self.state = {'tasks': [{'id': 'review', 'title': '审阅论文材料', 'acceptance': case['prompt'], 'status': 'pending'}],
                      'plan_version': 1, 'approved_version': 1, 'plan_approval': 'automatic', 'observations': [],
                      'reviewed': False, 'artifacts': []}
        self.methods, self.events = [], []
        self.output, self.reviewed_candidate, self.last_review = '', '', None
        self.usage = {'calls': 0, 'measured_calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'charged_tokens': 0}
        self.deadline = monotonic() + config['timeout_seconds']
        self.clarified = False

    # 按发生顺序在本地保存试次事件，并发送给外层持久化回调。
    async def record(self, kind, data):
        item = {'sequence': len(self.events) + 1, 'type': kind, 'data': data}
        self.events.append(item)
        await self.emit(kind, data, dict(self.usage))

    # 包装上游模型流，控制调用时间与用量预算并记录实际指标，退出时释放上游流。
    async def metered_stream(self, connection, messages, **kwargs):
        reserve = estimate(messages) + connection.max_tokens
        if self.usage['calls'] >= self.config['max_calls'] or self.usage['charged_tokens'] + reserve > self.config['token_budget']:
            raise ModelCallError('EVAL_BUDGET_EXCEEDED', '评测达到调用或Token预算上限')
        self.usage['calls'] += 1
        self.usage['charged_tokens'] += reserve
        call = self.usage['calls']
        await self.record('model_start', {'call': call, 'reserved_tokens': reserve})
        settled = False
        try:
            kwargs['budget'] = min(kwargs.get('budget') or self.config.get('model_timeout_seconds', 600), max(.001, self.deadline - monotonic()))
            upstream = self.upstream(connection, messages, **kwargs)
            async for item in upstream:
                if item['type'] == 'result':
                    metrics = item.get('diagnostics', {})
                    inp, out = metrics.get('input_tokens'), metrics.get('output_tokens')
                    measured = all(type(v) is int and v >= 0 for v in (inp, out))
                    if measured:
                        self.usage['measured_calls'] += 1
                        self.usage['input_tokens'] += inp
                        self.usage['output_tokens'] += out
                        self.usage['charged_tokens'] += inp + out - reserve
                    settled = True
                    await self.record('model_result', {'call': call, 'measured': measured,
                        'input_tokens': inp if measured else None, 'output_tokens': out if measured else None,
                        'finish_reason': item.get('finish_reason'),
                        'metrics': safe_metrics({**metrics, 'latency_ms': item.get('latency_ms'),
                                                 'first_content_ms': item.get('first_content_ms')}),
                        'stream': {k: v for k, v in metrics.get('stream', {}).items()
                            if k in {'content_characters', 'reasoning_characters', 'received_packets'}
                            and type(v) is int and v >= 0}})
                    if self.usage['charged_tokens'] > self.config['token_budget']:
                        raise ModelCallError('EVAL_BUDGET_EXCEEDED', '实际模型用量超过评测预算，已停止后续执行')
                yield item
        finally:
            if 'upstream' in locals():
                await upstream.aclose()
            if not settled:
                await self.record('model_incomplete', {'call': call, 'reserved_tokens_retained': reserve})

    # 从当前试次状态、剩余轮次和允许工具构造协调器快照，模型只看到公开材料。
    def snapshot(self, rounds):
        snapshot = {'connection': self.connection, 'window': self.connection.context_window_tokens, '_stream': self.metered_stream,
            '_model_timeout_seconds': min(self.config.get('model_timeout_seconds', 600), max(.001, self.deadline - monotonic())),
            '_decision_instruction': POLICY, '_on_trace': self.trace,
            '_compact_retry_instruction': ('上次动作被模型服务明确标记为长度截断，未执行。请重新生成一个完整动作，'
                '保持原任务必须内容、证据和范围说明，审稿建议1500至3000字符，以原要求为准。'
                '不要复制材料/Skill全文、不要重复字段或正文、不解释重试过程。'),
            'state': copy.deepcopy(self.state), 'expert': copy.deepcopy(self.profile),
            'request': {'content': self.case['prompt'], 'history': [], 'attachments': [
                {'id': self.material_id, 'name': '测试论文.md', 'characters': len(self.case['material'])}],
                'sandbox': ('仅可读本次材料/包内资料，保存Markdown为沙箱产物，无网络、Shell和生产文件。'
                    '若已保存正文，评测器立即独立反思，通过后自动完成任务；'
                    '不需要在控制动作JSON中重复复制已保存的长篇正文。')},
            'tools': [{'name': name, 'description': TOOL_DESCRIPTIONS[name], 'parameters': TOOL_SCHEMAS[name].model_json_schema()}
                      for name in self.tools],
            'agents': [], 'skills': [{'key': s['key'], 'name': s['name']} for s in self.profile.get('skills', [])],
            'loaded_skill_methods': copy.deepcopy(self.methods), 'rounds': rounds, 'round_limit': self.config['max_rounds'],
            'last_review': self.last_review}
        snapshot['_decision_schema'] = EvaluationDecisionSchema(snapshot)
        return snapshot

    # 筛选执行器回传的阶段和失败信息，再作为评测事件记录。
    async def trace(self, data):
        # 阶段和消息常量由结构化执行器维护，此处不存储模型输出。
        if data.get('phase') in {'validation_failed', 'repair_started', 'compatibility_fallback', 'output_retry_started'}:
            await self.record('model_diagnostic', {'phase': data['phase'], **safe_failure_details(data)})

    # 将工具动作及其结果写入有限观察历史，供下一次协调决策使用。
    def observe(self, name, result, action_id=None):
        self.state['observations'] = [*self.state['observations'], {'name': name,
            'action_id': action_id or str(uuid4()), 'result': json.dumps(result, ensure_ascii=False)}][-12:]

    # 按工具约束校验请求，只在试次的内存材料、技能资源与产物中执行，记录可审计结果。
    async def tool(self, action, snapshot):
        if action.name not in self.tools:
            await self.record('tool_denied', {'name': action.name, 'reason': 'sandbox_capability_not_granted'})
            self.observe(action.name, {'error': '沙箱没有授予该能力，请使用本次材料和已提供工具'})
            return
        try:
            args = TOOL_SCHEMAS[action.name].model_validate(action.arguments)
            if action.name == 'read_file':
                file = self.files.get(str(args.file_id))
                if not file:
                    await self.record('tool_denied', {'name': action.name, 'reason': 'file_outside_trial'})
                    self.observe(action.name, {'error': '仅可读取本次试次实际材料或沙箱产物'})
                    return
                content = file['content'][args.offset:args.offset + args.max_characters]
                end = args.offset + len(content)
                result = {'file_id': file['id'], 'name': file['name'], 'content': content, 'offset': args.offset,
                    'next_offset': end if end < len(file['content']) else None, 'total_characters': len(file['content']),
                    'complete': end >= len(file['content']), 'sha256': hashlib.sha256(file['content'].encode()).hexdigest()}
            elif action.name in {'load_skill', 'execute_skill'}:
                skill = next((s for s in self.profile.get('skills', []) if s['key'] == args.skill_key), None)
                if not skill:
                    raise ValueError('Skill不在冻结目录')
                if action.name == 'load_skill':
                    result = {'key': skill['key'], 'instructions': skill['instructions'],
                              'resources': sorted(skill.get('resources', {}))}
                    self.methods = [m for m in self.methods if m['key'] != skill['key']] + [result]
                else:
                    result = await loop_model.text_call(snapshot, skill['instructions'], args.task, args.context)
            elif action.name == 'read_package_resource':
                source = self.profile.get('package', {})
                if args.skill_key:
                    source = next((s for s in self.profile.get('skills', []) if s['key'] == args.skill_key), {})
                result = resource_text(source, args.path)
            else:
                if len(self.state['artifacts']) >= 8 or sum(len(f['content']) for key, f in self.files.items()
                        if key != self.material_id) + len(args.content) > 200000:
                    raise ModelCallError('EVAL_ARTIFACT_LIMIT', '沙箱产物达到数量或总大小上限')
                ident = str(uuid4())
                # 文件名仅用作标签，数据保留在内存中，不写入宿主机文件系统。
                result = {'id': ident, 'name': args.name, 'characters': len(args.content), 'sandbox': True}
                self.files[ident] = {**result, 'content': args.content}
                self.state['artifacts'].append(result)
                self.state['reviewed'] = False
            await self.record('tool_result', {'name': action.name, 'status': 'completed',
                'material_read': action.name == 'read_file' and str(args.file_id) == self.material_id and bool(result['content'])
                    if action.name == 'read_file' else False,
                'result': result})
            self.observe(action.name, result)
        except (ValidationError, ValueError) as error:
            await self.record('tool_invalid', {'name': action.name, 'reason': type(error).__name__})
            self.observe(action.name, {'error': '工具参数或资源无效，请按本次目录与Schema修正'})

    # 在轮次与时间上限内反复选择并执行评测动作，保存观察和审阅记录；形成合格候选后才交付正文。
    async def execute(self):
        await self.record('sandbox_ready', {'material_id': self.material_id, 'material_sha256': hashlib.sha256(self.case['material'].encode()).hexdigest(),
            'tools': list(TOOLS), 'memory_enabled': False})
        for rounds in range(self.config['max_rounds']):
            snapshot = self.snapshot(rounds)
            action = await loop_model.decide(snapshot)
            await self.record('action', {'action': action.action, 'name': action.name, 'summary': action.summary,
                'arguments': action.arguments, 'changes': [c.model_dump(mode='json') for c in action.changes],
                'tasks': [t.model_dump(mode='json') for t in action.tasks], 'task_id': action.task_id})
            if action.action == 'tool':
                previous_artifacts = len(self.state['artifacts'])
                await self.tool(action, snapshot)
                # 评测沙箱从一个固定且已自动批准的审阅任务开始执行。
                # 直接核对已经保存的交付文件，
                # 避免要求模型额外生成记账动作或重抄整份报告。
                tasks = self.state['tasks']
                fixed_review = (len(tasks) == 1 and tasks[0]['id'] == 'review'
                    and tasks[0]['acceptance'] == self.case['prompt'])
                if fixed_review and action.name == 'save_markdown' and len(self.state['artifacts']) > previous_artifacts:
                    artifact = self.state['artifacts'][-1]
                    candidate = self.files[artifact['id']]['content']
                    await self.record('finalization', {'source_file_id': artifact['id'],
                        'sha256': hashlib.sha256(candidate.encode()).hexdigest(), 'characters': len(candidate)})
                    await self.review_candidate(candidate, rounds)
                    if self.state['reviewed']:
                        tasks[0]['status'] = 'completed'
                        await self.record('tasks_completed', {'source': 'independent_saved_report_review',
                            'task_ids': ['review'], 'source_file_id': artifact['id']})
                    else:
                        # 候选结果刚刚完成检查，下一轮应先处理发现的问题，
                        # 再考虑是否需要发起新一轮反思。
                        continue
            elif action.action == 'plan':
                tasks = [{**t.model_dump(), 'status': 'pending'} for t in action.tasks]
                if not tasks or len({t['id'] for t in tasks}) != len(tasks):
                    self.observe('plan', {'error': '计划需要非空唯一任务'})
                    continue
                self.state.update(tasks=tasks, plan_version=self.state['plan_version'] + 1,
                                  approved_version=self.state['plan_version'] + 1)
                self.state['reviewed'] = False
            elif action.action == 'update_tasks':
                changes = {t.task_id: t.status for t in action.changes} if action.changes else {t.id: t.status for t in action.tasks}
                known = {t['id'] for t in self.state['tasks']}
                if not changes or not set(changes) <= known:
                    self.observe('update_tasks', {'error': '只能更新已确认任务'})
                    continue
                for task in self.state['tasks']:
                    if task['id'] in changes:
                        task['status'] = changes[task['id']]
            elif action.action in {'reflect', 'final'}:
                try:
                    args = ReflectInput.model_validate(action.arguments if action.action == 'reflect' else {'candidate': action.content})
                except ValidationError:
                    self.observe('reflect', {'error': 'candidate与candidate_file_id必须且只能提供一项真实非空正文来源'})
                    continue
                candidate = args.candidate or self.files.get(str(args.candidate_file_id), {}).get('content', '')
                if not candidate.strip():
                    self.observe('reflect', {'error': '必须提供本次真实完整候选正文'})
                    continue
                await self.review_candidate(candidate, rounds)
            elif action.action == 'ask':
                await self.record('question', {'questions': [q.model_dump() for q in action.questions]})
                if self.clarified or not self.case.get('clarification'):
                    raise ModelCallError('EVAL_INTERACTION_BLOCKED', '出现未预设的澄清交互，试次已停止')
                self.clarified = True
                self.observe('user_answer', {'answer': self.case['clarification']})
            elif action.action == 'focus_tools':
                self.observe('focus_tools', {'available_tools': list(TOOLS)})
            else:
                await self.record('tool_denied', {'name': action.name or action.action, 'reason': 'delegation_not_granted'})
                self.observe(action.action, {'error': '本次审稿环境没有授予委派代理，请使用材料和冻结Skill'})
            complete = all(t['status'] == 'completed' for t in self.state['tasks'])
            if complete and not self.state['reviewed'] and self.state['artifacts']:
                candidate = self.files[self.state['artifacts'][-1]['id']]['content']
                await self.record('finalization', {'source_file_id': self.state['artifacts'][-1]['id'],
                    'sha256': hashlib.sha256(candidate.encode()).hexdigest(), 'characters': len(candidate)})
                await self.review_candidate(candidate, rounds)
            if self.state['reviewed'] and complete:
                self.output = self.reviewed_candidate
                return self.output
        raise ModelCallError('EVAL_ROUND_LIMIT', '评测达到轮数上限，保留已取得的证据和候选结果')

    # 将候选提交给独立反思步骤，保存审阅结果和候选指纹以便后续判断。
    async def review_candidate(self, candidate: str, rounds: int) -> None:
        self.output = candidate
        review = await loop_model.reflect(self.snapshot(rounds), candidate)
        self.last_review = review
        self.state['reviewed'] = review['passed']
        self.reviewed_candidate = candidate if review['passed'] else ''
        await self.record('reflection', {'passed': review['passed'], 'findings': review['findings'],
            'candidate_sha256': hashlib.sha256(candidate.encode()).hexdigest()})
        self.observe('reflect', review)

    # 只返回本试次生成的文件，排除用作输入的原始材料。
    def artifacts(self):
        return [file for ident, file in self.files.items() if ident != self.material_id]
