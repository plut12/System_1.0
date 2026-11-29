"""移植旧系统 Ollama Qwen3-Reranker 的 yes/no 概率协议。"""
import math
from dataclasses import replace
from time import monotonic

from app.integrations.models import ModelCallError, ModelConnection, post_json


# 按 Qwen3 专用 raw 模板在关闭思考的前缀后预测 yes/no。
def prompt(query: str, text: str) -> str:
    return ('<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct provided. '
        'Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
        '<Instruct>: Given a web search query, retrieve relevant passages that answer the query\n'
        f'<Query>: {query}\n<Document>: {text}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n')


# 计算 yes/no 归一化概率；top20 缺失一项时保留可验证的上下界。
def score(payload: dict) -> tuple[float, float, float]:
    try:
        first = payload['logprobs'][0]
        top = first.get('top_logprobs', [])
        values = {}
        for item in [first, *top]:
            if item.get('token') in ('yes', 'no'):
                value = float(item['logprob'])
                if not math.isfinite(value) or value > 0:
                    raise ValueError()
                values[item['token']] = value
        # 根据分数差计算正类概率，按符号选择指数计算方式以避免数值溢出。
        def probability(difference):
            return 1 / (1 + math.exp(-difference)) if difference >= 0 else math.exp(difference) / (1 + math.exp(difference))
        if 'yes' in values and 'no' in values:
            exact = probability(values['yes'] - values['no'])
            return exact, exact, exact
        # 不同 token 可以解码为相同文本；保留完整 top20，不能按文本去重判错。
        if not values or len(top) != 20:
            raise ValueError()
        floors = [float(item['logprob']) for item in top]
        if any(not math.isfinite(value) or value > 0 for value in floors):
            raise ValueError()
        floor = min(floors)
        lower, upper = (probability(values['yes'] - floor), 1.) if 'yes' in values else (0., probability(floor - values['no']))
        return (lower + upper) / 2, lower, upper
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        raise ModelCallError('RERANK_LOGPROBS_UNAVAILABLE', '重排响应中的 yes/no 概率数据不足或格式异常，请检查服务响应与协议兼容性') from None


# 在整个批次时间预算内逐片只生成一个 token，不伪造缺失分数。
def rerank(connection: ModelConnection, query: str, documents: list[str]) -> list[dict]:
    deadline = monotonic() + (connection.request_timeout_seconds or 30)
    rows = []
    for index, text in enumerate(documents):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ModelCallError('MODEL_TIMEOUT', 'Qwen3 重排超过本轮时间预算')
        payload = post_json(replace(connection, request_timeout_seconds=remaining), '/api/generate', {
            'model': connection.model_name, 'prompt': prompt(query, text), 'raw': True, 'stream': False,
            'logprobs': True, 'top_logprobs': 20, 'options': {'temperature': 0, 'num_predict': 1,
                'repeat_penalty': 1., 'top_k': 0, 'top_p': 1., 'min_p': 0,
                'num_ctx': connection.context_window_tokens}})
        value, lower, upper = score(payload)
        rows.append({'index': index, 'relevance_score': value, 'lower': lower, 'upper': upper})
    return sorted(rows, key=lambda item: item['relevance_score'], reverse=True)
