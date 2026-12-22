"""筛选模型服务实际返回的数值指标，供执行记录展示用量和性能。

输入量的本地估算与服务端实测计数分别记录。
"""
import math

FIELDS = {'requested_context', 'input_tokens', 'output_tokens', 'upstream_total_ms',
          'prepare_ms', 'prompt_eval_ms', 'generation_ms', 'other_ms', 'latency_ms',
          'first_content_ms', 'max_output_tokens', 'attempts', 'repairs',
          'output_retries', 'received_characters', 'stage_latency_ms', 'stage_timeout_ms'}
ROLES = {'coordinator', 'planning', 'writing', 'review', 'delegation'}


# 过滤非数值、非有限值及未知字段，只保留模型服务可公开的实测指标。
def safe_metrics(value: dict | None) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {key: number for key, number in value.items() if key in FIELDS
              and type(number) in (int, float) and math.isfinite(number) and 0 <= number <= 1_000_000_000}
    if isinstance(value.get('finish_reason'), str) and value['finish_reason'] in {'stop', 'length', 'limit'}:
        result['finish_reason'] = value['finish_reason']
    if value.get('outcome') in ('complete', 'truncated', 'incomplete', 'failed', 'timeout'):
        result['outcome'] = value['outcome']
    if value.get('previous_finish_reason') in ('length', 'limit'):
        result['previous_finish_reason'] = value['previous_finish_reason']
    if value.get('stream_state') in ('awaiting_content', 'streaming', 'ended'):
        result['stream_state'] = value['stream_state']
    for key, maximum in (('attempts', 3), ('repairs', 3), ('output_retries', 1)):
        if result.get(key, 0) > maximum:
            result.pop(key, None)
    return result
