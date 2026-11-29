"""模型测试的异步流式调用。保持总预算，取消时关闭上游连接，不自动重试推理。"""
import asyncio
import json
from time import monotonic

import httpx

from app.core.config import get_settings
from app.core.model_urls import normalize_model_base_url
from app.integrations.models import (
    ModelCallError,
    ModelConnection,
    check_status,
    invalid_response,
    ollama_diagnostics,
    response_limit_error,
)

MAX_BYTES = 2 * 1024 * 1024


# 创建禁用环境代理和自动重定向的异步模型客户端，由上层统一管理生命周期。
def make_async_client():
    settings = get_settings()
    return httpx.AsyncClient(timeout=httpx.Timeout(settings.model_request_timeout_seconds,
        connect=settings.model_connect_timeout_seconds), trust_env=False, follow_redirects=False)


class StreamRedactor:
    """只暂存与密钥前缀重合的尾部，普通正文无需等待后续分片。"""
    # 准备秘密及其编码变体的流式过滤规则，并保留跨分片检测所需缓冲。
    def __init__(self, secret):
        self.secret, self.pending = secret, ""
        self.prefix = [0] * len(secret)
        matched = 0
        for index in range(1, len(secret)):
            while matched and secret[index] != secret[matched]:
                matched = self.prefix[matched - 1]
            if secret[index] == secret[matched]:
                matched += 1
            self.prefix[index] = matched

    # 过滤本次分片并保留可能属于秘密前缀的尾部；结束时冲刷安全剩余文本。
    def feed(self, text, final=False):
        if not self.secret:
            return text
        data, output, start, matched = self.pending + text, [], 0, 0
        for index, char in enumerate(data):
            while matched and char != self.secret[matched]:
                matched = self.prefix[matched - 1]
            if char == self.secret[matched]:
                matched += 1
            if matched == len(self.secret):
                output.extend((data[start:index + 1 - matched], "[已隐藏]"))
                start, matched = index + 1, 0
        cut = len(data) if final else len(data) - matched
        output.append(data[start:cut])
        self.pending = data[cut:]
        return "".join(output)


# 有界读取跨网络分片的文本行，防止异常上游无限堆积单行响应。
async def bounded_lines(response, *, counters=None):
    settings = get_settings()
    counters = counters if counters is not None else {}
    size, pending = 0, b""
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        counters['received_bytes'] = size
        if size > settings.model_stream_max_bytes:
            raise response_limit_error('transport_bytes', settings.model_stream_max_bytes, counters)
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for line in lines:
            counters['line_bytes'] = max(counters.get('line_bytes', 0), len(line))
            if len(line) > settings.model_stream_max_line_bytes:
                raise response_limit_error('line_bytes', settings.model_stream_max_line_bytes, counters)
            yield line.rstrip(b"\r").decode("utf-8")
        counters['line_bytes'] = max(counters.get('line_bytes', 0), len(pending))
        if len(pending) > settings.model_stream_max_line_bytes:
            raise response_limit_error('line_bytes', settings.model_stream_max_line_bytes, counters)
    if pending:
        yield pending.decode("utf-8")


# 执行受预算限制的流式测试，分别报告连接、首段输出和完整完成，不把 HTTP 200 当成功。
async def stream_chat_test(connection: ModelConnection):
    settings = get_settings()
    started, first_content_ms = monotonic(), None
    budget = settings.model_request_timeout_seconds
    reply, completed, online = "", False, False
    diagnostics = {}
    redactor = StreamRedactor(connection.api_key)
    base = normalize_model_base_url(connection.base_url, connection.provider)
    headers = {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    is_ollama = connection.provider == "ollama"
    if is_ollama:
        endpoint = "/api/chat"
        payload = {"model": connection.model_name, "messages": [{"role": "user", "content": "只回复 OK。"}],
            "stream": True, "think": False, "options": {"temperature": connection.temperature,
                "num_predict": min(connection.max_tokens, 32), "num_ctx": connection.context_window_tokens}}
    else:
        endpoint = "/chat/completions"
        payload = {"model": connection.model_name, "messages": [{"role": "user", "content": "请用一句话说明你已就绪。"}],
            "stream": True, "temperature": connection.temperature, "max_tokens": min(connection.max_tokens, 512)}
    yield {"type": "status", "phase": "checking", "message": "正在检查模型服务…"}
    try:
        async with asyncio.timeout(budget), make_async_client() as client:
            if is_ollama:
                # 安装列表可达不代表生成可用；探测失败仍允许直接调用，兼容仅开放推理接口的网关。
                try:
                    async with client.stream("GET", base + "/api/tags", headers=headers,
                                             timeout=min(5, budget)) as response:
                        if response.status_code == 200:
                            data = b""
                            async for chunk in response.aiter_bytes():
                                data += chunk
                                if len(data) > MAX_BYTES:
                                    raise ValueError()
                            tags = json.loads(data)
                            online = isinstance(tags, dict) and isinstance(tags.get("models"), list)
                except (httpx.RequestError, ValueError):
                    pass
            yield {"type": "status", "phase": "waiting", "service_online": online,
                "message": "模型服务已连通，正在等待生成首段输出…" if online else "正在请求模型，等待首段输出…"}
            async with client.stream("POST", base + endpoint, json=payload, headers=headers) as response:
                check_status(response.status_code)
                async for line in bounded_lines(response):
                    if not line.strip():
                        continue
                    if is_ollama:
                        data = json.loads(line)
                        if not isinstance(data, dict) or data.get("error"):
                            invalid_response()
                        message = data.get("message", {})
                        if not isinstance(message, dict):
                            invalid_response()
                        content = message.get("content", "")
                        if type(data.get("done", False)) is not bool:
                            invalid_response()
                        completed = data.get("done", False)
                        if completed:
                            diagnostics.update(ollama_diagnostics(data, connection.context_window_tokens))
                    else:
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            completed = True
                            break
                        data = json.loads(raw)
                        if not isinstance(data, dict) or data.get("error"):
                            invalid_response()
                        choices = data.get("choices", [])
                        if not choices:
                            continue  # 兼容 usage-only 分片。
                        content = choices[0].get("delta", {}).get("content") or ""
                    if not isinstance(content, str):
                        invalid_response()
                    if content:
                        if first_content_ms is None:
                            first_content_ms = round((monotonic() - started) * 1000)
                        safe = redactor.feed(content)
                        safe = safe[:max(0, 2000 - len(reply))]
                        if safe:
                            reply += safe
                            yield {"type": "delta", "text": safe, "first_content_ms": first_content_ms}
                    if completed:
                        break
            tail = redactor.feed("", final=True)[:max(0, 2000 - len(reply))]
            if tail:
                reply += tail
                yield {"type": "delta", "text": tail, "first_content_ms": first_content_ms}
            if not completed:
                raise ModelCallError("MODEL_STREAM_INCOMPLETE", "模型响应在完成前中断，本次测试未成功")
            if not reply.strip():
                invalid_response()
            yield {"type": "result", "result": {"ok": True, "summary": "对话调用成功", "reply": reply.strip(),
                "latency_ms": round((monotonic() - started) * 1000), "first_content_ms": first_content_ms,
                **({"diagnostics": diagnostics} if diagnostics else {})}}
    except httpx.ConnectTimeout:
        raise ModelCallError("MODEL_CONNECT_TIMEOUT", "无法及时建立模型服务连接，请检查地址、端口及网络", 504) from None
    except (httpx.TimeoutException, TimeoutError):
        stage = "已收到部分输出，但未等到完整响应" if first_content_ms is not None else "未收到模型首段输出"
        prefix = "模型服务已连通；" if online else ""
        raise ModelCallError("MODEL_TIMEOUT", f"{prefix}{budget:g} 秒内{stage}。本次等待已结束，请检查对应的对话请求日志。", 504) from None
    except httpx.RequestError:
        raise ModelCallError("MODEL_CONNECTION_FAILED", "模型服务连接中断，请检查网络和服务状态") from None
    except (ValueError, UnicodeError, KeyError, IndexError, TypeError, AttributeError):
        invalid_response()
