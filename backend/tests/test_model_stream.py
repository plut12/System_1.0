# 模拟分片和超时的模型响应，验证流式解码、密钥遮蔽及上游连接释放。
import asyncio
import json

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations import model_stream as streaming
from app.integrations.cache import cache
from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import AuditLog
from app.services import model_tests


class ByteStream(httpx.AsyncByteStream):
    # 保存本场景的字节分片和关闭标记，后续迭代不访问外部网络。
    def __init__(self, chunks, delay=0):
        self.chunks, self.delay, self.closed = chunks, delay, False

    # 按受控顺序产生分片；可通过门控等待确保上游尚未结束时已交付首段。
    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield chunk

    # 记录上游流被关闭，供取消、失败与超时资源回收断言使用。
    async def aclose(self):
        self.closed = True


# 为本场景建立受控或已认证客户端，作用域和传输边界由调用参数明确指定。
def client_for(monkeypatch, handler):
    # 注入受控异步客户端，测试真实 SSE/NDJSON 解析而不调用外部模型。
    monkeypatch.setattr(streaming, "make_async_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False))


# 收集异步模型事件直到终态，便于检查分片正文和清理行为。
async def collect(connection):
    return [event async for event in streaming.stream_chat_test(connection)]


# 构造受控模型连接参数，不读取真实已保存的模型凭据。
def connection(provider="ollama", **kwargs):
    return ModelConnection(provider, "chat", "http://model.test" + ("/v1" if provider == "api" else ""), "test-model", **kwargs)


# 验证分片 UTF-8、跨包脱敏和完成事件在两类流协议中正确处理。
@pytest.mark.parametrize("provider", ["ollama", "api"])
def test_stream_protocol_fragmented_utf8_redaction_and_terminal(monkeypatch, provider):
    requests = []
    monkeypatch.setattr(get_settings(), "ollama_num_ctx", 16384)
    secret = "synthetic-stream-secret"
    if provider == "ollama":
        frames = [{"message": {"content": text}, "done": False} for text in ["你好 ", secret[:8], secret[8:], " OK"]]
        frames.append({"done": True, "message": {"content": ""}, "total_duration": 200000000,
                       "load_duration": 10000000, "prompt_eval_duration": 20000000, "eval_duration": 50000000})
        encoded = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames)
    else:
        frames = [{"choices": [{"delta": {"content": text}}]} for text in ["你好 ", secret[:8], secret[8:], " OK"]]
        encoded = b"".join(b"data: " + json.dumps(frame, ensure_ascii=False).encode() + b"\r\n\r\n" for frame in frames) + b"data: [DONE]\n\n"
    upstream = ByteStream([encoded[i:i+5] for i in range(0, len(encoded), 5)])
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：分片 UTF-8、跨包脱敏和完成事件在两类流协议中正确处理。
    def handler(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": "test-model"}]})
        body = json.loads(request.content)
        assert body["stream"] is True and request.headers["Authorization"] == "Bearer " + secret
        if provider == "ollama":
            assert body["think"] is False and body["options"]["num_predict"] == 32
            assert body["options"]["num_ctx"] == 65536
        else:
            assert body["max_tokens"] == 512
        return httpx.Response(200, stream=upstream)
    client_for(monkeypatch, handler)
    events = asyncio.run(collect(connection(provider, api_key=secret, context_window_tokens=65536)))
    result = events[-1]["result"]
    assert result["ok"] and result["reply"] == "你好 [已隐藏] OK"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == result["reply"]
    assert secret not in json.dumps(events) and upstream.closed
    assert len([r for r in requests if r.method == "POST"]) == 1
    assert result["first_content_ms"] <= result["latency_ms"]
    if provider == "api":
        assert "diagnostics" not in result
    else:
        assert result["diagnostics"]["requested_context"] == 65536


# 验证持续输出也不能绕过总预算，超时后上游被关闭。
@pytest.mark.parametrize("partial", [False, True])
def test_stream_has_hard_total_deadline_and_closes_upstream(monkeypatch, partial):
    monkeypatch.setattr(get_settings(), "model_request_timeout_seconds", 0.06)
    frames = [b'{"message":{"content":"OK"},"done":false}\n'] if partial else []
    upstream = ByteStream(frames + [b"\n"] * 100, delay=0.01)
    # 区分服务探测 GET 与生成 POST，验证可连通不等于已完成生成。
    client_for(monkeypatch, lambda request: httpx.Response(200, json={"models": []}) if request.method == "GET"
               else httpx.Response(200, stream=upstream))
    events = []
    # 在独立异步循环中执行并收尾本场景，避免测试驱动与事件循环状态相互干扰。 覆盖约束：持续输出也不能绕过总预算，超时后上游被关闭。
    async def run():
        with pytest.raises(ModelCallError) as failure:
            async for event in streaming.stream_chat_test(connection()):
                events.append(event)
        assert failure.value.code == "MODEL_TIMEOUT" and "模型服务已连通" in failure.value.message
        assert ("部分输出" in failure.value.message) is partial
    asyncio.run(run())
    assert upstream.closed and not any(e["type"] == "result" for e in events)


# 验证只有部分增量而没有完成标记的连接不能算测试成功。
@pytest.mark.parametrize("provider", ["ollama", "api"])
def test_partial_stream_without_completion_is_not_success(monkeypatch, provider):
    raw = b'{"message":{"content":"OK"},"done":false}\n' if provider == "ollama" else b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
    # 让探测端点返回 404 而生成端点返回有效流，检查兼容服务的调用路径。
    client_for(monkeypatch, lambda request: httpx.Response(404) if request.method == "GET" else httpx.Response(200, content=raw))
    with pytest.raises(ModelCallError) as failure:
        asyncio.run(collect(connection(provider)))
    assert failure.value.code == "MODEL_STREAM_INCOMPLETE"


# 验证流错误转换为稳定安全码，不泄露服务商原始错误正文。
@pytest.mark.parametrize("status,code", [(401, "MODEL_AUTH_FAILED"), (404, "MODEL_NOT_FOUND"), (500, "MODEL_UPSTREAM_ERROR")])
def test_stream_errors_do_not_expose_provider_body(monkeypatch, status, code):
    # 模拟探测成功但生成失败的响应，确保敏感错误体不会被当成回答。
    client_for(monkeypatch, lambda request: httpx.Response(200, json={"models": []}) if request.method == "GET"
               else httpx.Response(status, text="internal-provider-secret"))
    with pytest.raises(ModelCallError) as failure:
        asyncio.run(collect(connection()))
    assert failure.value.code == code and "internal-provider-secret" not in failure.value.message


# 构造用于流式配置测试的受限模型输入，保持协议和用途明确。
def config_body(**kwargs):
    return {"name": "流式模型验收", "model_type": "chat", "provider": "ollama", "model_name": "test-model",
            "base_url": "http://model.test", **kwargs}


# 验证测试流检查权限及租约，失败审计后释放所有权。
def test_stream_route_permissions_lease_failure_audit_and_release(environment, owner_engine, monkeypatch):
    admin, member, other = [environment.client(key) for key in ("one_admin", "one_member", "two_admin")]
    model = admin.post("/api/v1/model-configs", json=config_body()).json()
    path = f"/api/v1/model-configs/{model['id']}/test-stream"
    assert member.post(path).status_code == 403
    assert other.post(path).status_code == 404
    lease = model_tests.acquire_test(environment.accounts["one_admin"].org_id, model["id"])
    try:
        assert admin.post(path).status_code == 409
        assert admin.post(path.removesuffix('-stream')).status_code == 409
    finally:
        model_tests.release_test(lease)
    # 在模型测试生产阶段注入失败，检查 SSE 错误、审计及租约收尾。 覆盖约束：测试流检查权限及租约，失败审计后释放所有权。
    async def failing(conn):
        yield {"type": "status", "phase": "waiting", "message": "waiting"}
        raise ModelCallError("MODEL_TIMEOUT", "安全的超时说明", 504)
    monkeypatch.setattr(model_tests, "stream_chat_test", failing)
    response = admin.post(path)
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1] == {"type": "error", "code": "MODEL_TIMEOUT", "message": "安全的超时说明"}
    assert cache.get(lease[0]) is None
    with Session(owner_engine) as db:
        audit = db.scalar(select(AuditLog).where(AuditLog.resource_id == model["id"], AuditLog.action == "model_config.test"))
        assert audit.details["error_code"] == "MODEL_TIMEOUT" and not audit.details["cancelled"]


# 验证客户端取消使生产协程停止，测试租约释放并记录取消审计。
def test_stream_cancellation_stops_worker_releases_lease_and_audits(environment, owner_engine, monkeypatch):
    admin = environment.client("one_admin")
    account = environment.accounts["one_admin"]
    model = admin.post("/api/v1/model-configs", json=config_body()).json()
    upstream_closed = []
    # 让上游保持未完成状态，便于验证取消会关闭生产协程。 覆盖约束：客户端取消使生产协程停止，测试租约释放并记录取消审计。
    async def stalled(conn):
        try:
            yield {"type": "status", "phase": "waiting", "message": "waiting"}
            await asyncio.sleep(3600)
        finally:
            upstream_closed.append(True)
    monkeypatch.setattr(model_tests, "stream_chat_test", stalled)
    lease = model_tests.acquire_test(account.org_id, model["id"])
    # 在独立异步循环中执行并收尾本场景，避免测试驱动与事件循环状态相互干扰。 覆盖约束：客户端取消使生产协程停止，测试租约释放并记录取消审计。
    async def run():
        events = model_tests.test_events(connection(), account.org_id, account.user_id, "cancel-test", model["id"], lease)
        assert "waiting" in await anext(events)
        await events.aclose()
    asyncio.run(run())
    assert upstream_closed and cache.get(lease[0]) is None
    with Session(owner_engine) as db:
        audit = db.scalar(select(AuditLog).where(AuditLog.resource_id == model["id"], AuditLog.action == "model_config.test"))
        assert audit.details["cancelled"] and not audit.details["success"]


# 验证旧响应的 finally 不能释放另一轮新测试租约。
def test_old_response_cleanup_cannot_release_a_new_test_lease(environment):
    account = environment.accounts["one_admin"]
    config_id = "lease-ownership-check"
    first = model_tests.acquire_test(account.org_id, config_id)
    model_tests.release_test(first)
    second = model_tests.acquire_test(account.org_id, config_id)
    try:
        model_tests.release_test(first)
        assert cache.get(second[0]) == second[1]
    finally:
        model_tests.release_test(second)
