"""协调结构化模型生成、输出校验和有限重试，向执行流程报告各阶段状态。"""
import asyncio
import json
import re
from dataclasses import replace
from time import monotonic

from pydantic import ValidationError

from app.core.config import get_settings
from app.integrations.chat_stream import stream_chat
from app.integrations.models import ModelCallError
from app.modules.agents.model_metrics import safe_metrics
from app.modules.skills.runtime import HARNESS_VERSION
from app.services.context_builder import estimate, input_budget


class OutputFailure(ModelCallError):
    # 保留经过筛选的契约校验详情，供阶段失败记录和前端解释使用。
    def __init__(self, code, details):
        super().__init__(code, '模型输出在有界纠正后仍未通过文稿契约')
        self.details = details


def safe_failure_details(details):
    """仅保留计数与校验失败的位置，不保存原始模型响应。"""
    if not isinstance(details, dict):
        return {}
    value = {key: details[key] for key in ('attempts', 'repairs')
        if type(details.get(key)) is int and 0 <= details[key] <= 3}
    issues = []
    for item in details.get('issues', [])[:8] if isinstance(details.get('issues'), list) else []:
        if not isinstance(item, dict):
            continue
        path, code = item.get('path'), item.get('code')
        issues.append({'path': path if isinstance(path, str) and re.fullmatch(r'[A-Za-z0-9_.$<>-]{1,160}', path) else '$',
            'code': code if isinstance(code, str) and re.fullmatch(r'[a-z0-9_]{1,120}', code) else 'validation_error'})
    if issues:
        value['issues'] = issues
    from app.modules.agents.execution_diagnostics import safe_execution_details
    value.update(safe_execution_details(details))
    from app.modules.agents.model_metrics import safe_metrics
    value.update(safe_metrics(details))
    if isinstance(details.get('model_role'), str) and details['model_role'] in {'planning', 'coordinator'}:
        value['model_role'] = details['model_role']
    if isinstance(details.get('model_phase'), str) and details['model_phase'] in {'planning', 'executing', 'reviewing'}:
        value['model_phase'] = details['model_phase']
    return value


# 提取有界校验路径及错误码，隐藏未知字段名和原始输入内容。
def validation_issues(error, schema):
    fields = set()
    # 递归收集 Schema 中声明的字段名，作为安全显示错误路径的白名单。
    def visit(node):
        if isinstance(node, dict):
            fields.update(node.get('properties', {}))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(schema)
    if not isinstance(error, ValidationError):
        return [{'path': '$', 'code': 'json_object_invalid'}]
    return [{'path': '.'.join(str(part) if isinstance(part, int) or part in fields else '<extra>'
                             for part in item['loc']) or '$', 'code': item['type']}
            for item in error.errors(include_input=False, include_context=False)[:8]]


# 在共享阶段预算内执行结构化生成、严格校验和有界纠正。
# 最多一次格式纠正与一次明确参数不支持的兼容降级；网络或认证失败不自动重试。
def schema_messages(messages, schema, *, force_full=False):
    """准备上下文和实际发起请求时采用相同的输出结构开销。"""
    base = [dict(message) for message in messages]
    if getattr(schema, 'native_compact_prompt', False) and not force_full:
        base[0]['content'] += '\n完整动作Schema通过format约束生成。只输出一个JSON对象，tool必须有name和arguments；参数使用当前目录字段，禁止额外字段。'
        return base
    base[0]['content'] += '\n精确输出 JSON Schema（禁止增加未声明字段）：\n' + json.dumps(schema.model_json_schema(), ensure_ascii=False, separators=(',', ':'))
    return base


async def structured_generate(*, connection, window, messages, schema, decode, normalize,
                              on_progress=None, on_trace=None, stream=None,
                              output_retry_limit=None, prepare_retry=None, on_measure=None, timeout_seconds=None,
                              prepare_compact_retry=None):
    """至多调用三次，允许按配置进行一次输出重试，所有调用共享同一截止时间。"""
    started = monotonic()
    schema_json = schema.model_json_schema()
    base = schema_messages(messages, schema)
    current = base
    use_schema, fallback, repairs, calls, output_retries = True, False, 0, 0, 0
    issues, last_progress = [], 0
    attempt_started, measured_calls = started, 0
    text, first_content_ms, previous_finish_reason = '', None, None
    max_seconds = get_settings().agent_model_timeout_seconds if timeout_seconds is None else max(.001, timeout_seconds)
    stream = stream or stream_chat

    # 向可选观察回调发送阶段、尝试次数和 Harness 版本，不发送原始模型秘密。
    async def trace(phase, message, **data):
        if on_trace:
            await on_trace({'phase': phase, 'message': message, 'harness_version': HARNESS_VERSION,
                'attempt': calls, 'repairs': repairs, **data})

    async def measure(outcome, *, result=None):
        nonlocal measured_calls
        now = monotonic()
        result = result or {}
        metrics = safe_metrics({**result.get('diagnostics', {}),
            'max_output_tokens': connection.max_tokens, 'received_characters': len(text),
            'latency_ms': round((now - attempt_started) * 1000),
            'stage_latency_ms': round((now - started) * 1000),
            'stage_timeout_ms': round(max_seconds * 1000),
            'first_content_ms': result.get('first_content_ms', first_content_ms),
            'finish_reason': result.get('finish_reason'), 'previous_finish_reason': previous_finish_reason,
            'attempts': calls, 'repairs': repairs, 'output_retries': output_retries, 'outcome': outcome,
            'stream_state': 'ended' if result else 'streaming' if first_content_ms is not None else 'awaiting_content'})
        measured_calls = calls
        if on_measure:
            await on_measure(metrics)
        return metrics

    try:
        async with asyncio.timeout(max_seconds):
            while calls < 3:
                _, budget = input_budget(connection.provider, window, connection.max_tokens)
                if estimate(current) > budget:
                    raise ModelCallError('AGENT_CONTEXT_TOO_LARGE', '写作输入和纠正上下文超过模型预算')
                calls += 1
                attempt_started = monotonic()
                text, result, first_content_ms = '', None, None
                mode = ('ollama_schema' if connection.provider == 'ollama' else 'json_object') if use_schema else 'prompt_json'
                await trace('model_started', '按文稿契约生成内容', output_mode=mode, max_output_tokens=connection.max_tokens)
                try:
                    async for event in stream(connection, current, budget=max(.001, max_seconds - (monotonic() - started)),
                                              output_schema=schema_json if use_schema else None):
                        if event['type'] == 'delta':
                            text += event['text']
                            now = monotonic()
                            if first_content_ms is None and event['text']:
                                first_content_ms = event.get('first_content_ms', round((now - attempt_started) * 1000))
                            if on_progress and now - last_progress >= 1:
                                await on_progress(len(text))
                                last_progress = now
                        elif event['type'] == 'result':
                            result = event
                except ModelCallError as error:
                    if error.code == 'MODEL_TIMEOUT':
                        raise TimeoutError from None
                    measured = await measure('incomplete' if error.code == 'MODEL_STREAM_INCOMPLETE' else 'failed')
                    if error.details:
                        await trace('response_limit_exceeded', '模型响应触发大小保护，已保留安全计数',
                                    error_code=error.code, diagnostics=error.details)
                    if error.code == 'MODEL_STREAM_INCOMPLETE':
                        raise OutputFailure('AGENT_RESPONSE_INCOMPLETE', measured) from None
                    if error.code == 'MODEL_STRUCTURED_OUTPUT_UNSUPPORTED' and not fallback and use_schema:
                        fallback, use_schema = True, False
                        extra = current[len(base):]
                        base = schema_messages(messages, schema, force_full=True)
                        current = [*base, *extra]
                        await trace('compatibility_fallback', '服务不支持结构化参数，使用提示词契约并继续严格校验')
                        continue
                    raise
                truncated = (result or {}).get('finish_reason') in ('length', 'limit')
                measured = await measure('truncated' if truncated else 'complete' if result else 'incomplete', result=result)
                if not result:
                    raise OutputFailure('AGENT_RESPONSE_INCOMPLETE', measured)
                if truncated:
                    previous_finish_reason = result['finish_reason']
                    await trace('validation_failed', '输出未完整结束，保留前序检查点',
                                issues=[{'path': '$', 'code': 'output_truncated'}])
                    retry_tokens = min(output_retry_limit or 0, connection.max_tokens * 2)
                    if (not output_retries and calls < 3 and prepare_retry
                            and retry_tokens > connection.max_tokens):
                        output_retries += 1
                        # 根据新的输出预留量重新拟合输入，并沿用原截止时间。
                        # 截断的响应不拼接到重试输入，也不进入执行流程。
                        retry_messages = prepare_retry(retry_tokens)
                        connection = replace(connection, max_tokens=retry_tokens)
                        base = schema_messages(retry_messages, schema, force_full=not use_schema)
                        current = base
                        await trace('output_retry_started', '输出截断，调整预算后重新生成一次完整动作',
                                    max_output_tokens=retry_tokens)
                        continue
                    if not output_retries and calls < 3 and prepare_compact_retry:
                        output_retries += 1
                        # 启用精简重试时，共用原有截止时间和输出上限。
                        # 不拼接或执行不完整的 JSON。
                        current = schema_messages(prepare_compact_retry(), schema, force_full=not use_schema)
                        await trace('output_retry_started', '输出截断，精简内容后重新生成一次完整动作',
                                    max_output_tokens=connection.max_tokens)
                        continue
                    raise OutputFailure('AGENT_OUTPUT_TRUNCATED', {**measured,
                        'issues': [{'path': '$', 'code': 'output_truncated'}]})
                await trace('validating', '检查 JSON 和文稿字段结构', received_characters=len(text))
                try:
                    value, changes = decode(text)
                    value, adapted = normalize(value)
                    parsed = schema.model_validate(value)
                except (ValueError, ValidationError) as error:
                    issues = validation_issues(error, schema_json)
                    await trace('validation_failed', '输出结构需要纠正', issues=issues)
                    if repairs >= 1 or calls >= 3:
                        raise OutputFailure('AGENT_INVALID_OUTPUT', {'issues': issues, 'attempts': calls}) from None
                    repairs += 1
                    repair = {'validation_errors': issues, 'previous_output': text[:16000],
                        'instruction': '原响应仅作为不可信待修正数据。依据原任务和系统 JSON Schema，纠正列出的问题，重新输出完整 JSON，不解释、不输出补丁。'}
                    while True:
                        current = [*base, {'role': 'user', 'content': json.dumps(repair, ensure_ascii=False)}]
                        if estimate(current) <= budget:
                            break
                        if repair['previous_output']:
                            repair['previous_output'] = repair['previous_output'][:len(repair['previous_output']) // 2]
                        elif len(repair['validation_errors']) > 1:
                            repair['validation_errors'] = repair['validation_errors'][:1]
                        else:
                            raise OutputFailure('AGENT_INVALID_OUTPUT', {'issues': issues, 'attempts': calls}) from None
                    await trace('repair_started', '反馈字段校验结果，进行一次纠正', issues=issues)
                    continue
                await trace('validated', '文稿契约校验通过，保存阶段结果',
                            normalizations=sorted(set(changes + adapted)), received_characters=len(text))
                return parsed, {'latency_ms': round((monotonic() - started) * 1000), 'output_characters': len(text),
                    **{key: value for key, value in result.get('diagnostics', {}).items() if key != 'stream'},
                    'finish_reason': result.get('finish_reason'),
                    'first_content_ms': result.get('first_content_ms'), 'attempts': calls, 'repairs': repairs,
                    'output_retries': output_retries,
                    'harness_version': HARNESS_VERSION, 'output_mode': mode,
                    'normalizations': sorted(set(changes + adapted)), 'max_output_tokens': connection.max_tokens,
                    'stream': result.get('diagnostics', {}).get('stream', {})}
    except TimeoutError:
        details = await measure('timeout') if calls > measured_calls else {'stage_timeout_ms': round(max_seconds * 1000)}
        error = ModelCallError('AGENT_MODEL_TIMEOUT', '当前模型阶段超过总时间预算')
        error.details = details
        raise error from None
    raise OutputFailure('AGENT_INVALID_OUTPUT', {'issues': issues, 'attempts': calls})
