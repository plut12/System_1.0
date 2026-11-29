"""为记忆任务提取模型连接配置，并在限定预算内异步调用模型。

一次生成调用遵循既定预算，失败不会隐式重发。
"""
import json
import httpx
from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.core.model_urls import normalize_model_base_url
from app.integrations.models import ModelCallError, check_status


# 冻结记忆处理所需模型配置，只携带内部执行所需连接身份和参数。
def model_snapshot(model):
    return {'id': str(model.id), 'provider': model.provider, 'base_url': model.base_url, 'model_name': model.model_name,
        'api_key': decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else '',
        'context_window_tokens': model.context_window_tokens, 'max_tokens': model.max_tokens}


# 按快照调用摘要或嵌入模型，限制超时、输入和响应格式，输出交回版本复核流程。
async def call(model, *, messages=None, texts=None, timeout=None, output_tokens=1000):
    settings = get_settings()
    output_tokens = min(output_tokens, model.get('max_tokens', output_tokens))
    ollama = model['provider'] == 'ollama'
    if messages is not None:
        from app.services.context_builder import estimate
        window = model['context_window_tokens']
        if estimate(messages) + output_tokens + 1024 > window:
            raise ModelCallError('MEMORY_CONTEXT_TOO_LARGE', '记忆任务输入超过所选模型的上下文预算')
    if texts is not None:
        route = '/api/embed' if ollama else '/embeddings'
        body = {'model': model['model_name'], 'input': texts}
    elif ollama:
        route = '/api/chat'
        body = {'model': model['model_name'], 'messages': messages, 'stream': False, 'think': False,
            'options': {'temperature': 0, 'num_predict': output_tokens, 'num_ctx': model['context_window_tokens']}}
    else:
        route = '/chat/completions'
        body = {'model': model['model_name'], 'messages': messages, 'stream': False, 'temperature': 0, 'max_tokens': output_tokens}
    budget = timeout or settings.memory_model_timeout_seconds
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(budget, connect=min(5, budget))) as client:
            async with client.stream('POST', normalize_model_base_url(model['base_url'], model['provider']) + route,
                    json=body, headers={'Authorization': 'Bearer ' + model['api_key']} if model['api_key'] else {}) as response:
                check_status(response.status_code)
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 2 * 1024 * 1024:
                        raise ModelCallError('MEMORY_RESPONSE_TOO_LARGE', '记忆模型响应过大')
        data = json.loads(raw)
        if texts is not None:
            import math
            # 按上游 index 恢复输入顺序，不能依赖批量嵌入响应的自然排列。
            if not ollama and [row['index'] for row in sorted(data['data'], key=lambda r: r['index'])] != list(range(len(texts))):
                raise ValueError()
            # 对另一协议分支同样按 index 排序，使向量与原文本一一对应。
            vectors = data['embeddings'] if ollama else [row['embedding'] for row in sorted(data['data'], key=lambda r: r['index'])]
            if len(vectors) != len(texts) or not vectors or not 2 <= len(vectors[0]) <= 32768:
                raise ValueError()
            if any(len(v) != len(vectors[0]) or any(type(n) not in (int, float) or not math.isfinite(n) for n in v) for v in vectors):
                raise ValueError()
            return vectors
        reason = data.get('done_reason') if ollama else data['choices'][0].get('finish_reason')
        if reason in ('length', 'limit') or ollama and data.get('done') is False:
            raise ModelCallError('MEMORY_GENERATION_TRUNCATED', '记忆模型输出未完整结束，请调整最大输出后重试')
        content = data['message']['content'] if ollama else data['choices'][0]['message']['content']
        if not isinstance(content, str) or not content.strip() or len(content) > 12000:
            raise ValueError()
        if model['api_key']:
            content = content.replace(model['api_key'], '[已隐藏]')
        return content.strip()
    except ModelCallError:
        raise
    except Exception:
        raise ModelCallError('MEMORY_MODEL_FAILED', '记忆模型调用未完成') from None
