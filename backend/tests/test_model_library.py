# 验证模型地址和参数校验、服务协议调用，以及模型库配置的管理行为。
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations import models as gateway
from app.core.config import get_settings
from app.models.entities import AuditLog
from app.schemas import ModelConfigIn


# 构造当前测试模块的标准请求输入，各用例只覆盖相关差异字段。
def body(**overrides):
    return {"name": "模型库验收", "model_type": "chat", "provider": "api",
            "base_url": "http://model-service.test/v1", "model_name": "test-model",
            "temperature": 0.6, "max_tokens": 2048, **overrides}


# 验证Ollama/API 地址规范化后不会重复拼接版本或对话端点。
@pytest.mark.parametrize(("provider", "value", "expected"), [
    ("api", "https://example.com/v1/chat/completions", "https://example.com/v1"),
    ("api", "https://example.com/proxy/v1/embeddings/", "https://example.com/proxy/v1"),
    ("api", "https://example.com/v1/rerank", "https://example.com/v1"),
    ("ollama", "http://localhost:11434/api/chat", "http://localhost:11434"),
    ("ollama", "http://localhost:11434/api/", "http://localhost:11434"),
    ("ollama", "http://localhost:11434/v1", "http://localhost:11434"),
    ("api", "http://rerank", "http://rerank"),
    ("ollama", "http://api", "http://api"),
])
def test_model_base_url_normalization(provider, value, expected):
    assert ModelConfigIn(**body(provider=provider, base_url=value)).base_url == expected


# 验证模型温度、输出上限和用途等参数遵守输入与数据库边界。
@pytest.mark.parametrize("invalid", [{"provider": "xinference"}, {"model_type": "other"}, {"temperature": 2.1},
    {"temperature": float("nan")}, {"max_tokens": 0}, {"max_tokens": 131073}])
def test_model_parameters_are_bounded(invalid):
    with pytest.raises(ValidationError):
        ModelConfigIn(**body(**invalid))


# 验证实际本地 HTTP 服务可按适配器协议接收请求并返回有效结果。
@pytest.mark.parametrize("provider", ["ollama", "api"])
@pytest.mark.parametrize("purpose", ["chat", "embedding", "rerank"])
def test_local_http_adapter(provider, purpose):
    """真实本地 HTTP 往返，验证客户端序列化和三种响应解析；不需外部模型或密钥。"""
    requests = []
    class Handler(BaseHTTPRequestHandler):
        # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。 覆盖约束：实际本地 HTTP 服务可按适配器协议接收请求并返回有效结果。
        def log_message(self, *args):
            pass

        # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 覆盖约束：实际本地 HTTP 服务可按适配器协议接收请求并返回有效结果。
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, payload, self.headers.get("Authorization")))
            scores = {"results": [{"index": 0, "relevance_score": 0.9}, {"index": 1, "relevance_score": 0.1}]}
            if self.path.endswith("/embed"):
                result = {"embeddings": [[0.1, 0.2, 0.3]]}
            elif self.path.endswith("/embeddings"):
                result = {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}
            elif self.path.endswith("/rerank"):
                result = scores
            elif self.path.endswith("/api/chat"):
                result = {"message": {"content": json.dumps(scores) if "format" in payload else "模型已就绪"}}
            else:
                result = {"choices": [{"message": {"content": "模型已就绪"}}]}
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}" + ("/v1" if provider == "api" else "")
        result = gateway.test_connection(gateway.ModelConnection(provider, purpose, base, "test-model", api_key="synthetic-http-key"))
        assert result["ok"] and len(requests) == 1
        expected = {("ollama", "chat"): "/api/chat", ("ollama", "embedding"): "/api/embed", ("ollama", "rerank"): "/api/chat",
                    ("api", "chat"): "/v1/chat/completions", ("api", "embedding"): "/v1/embeddings", ("api", "rerank"): "/v1/rerank"}
        assert requests[0][0] == expected[(provider, purpose)] and requests[0][2] == "Bearer synthetic-http-key"
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


# 验证模型测试按提供方和用途调用真实协议，而非只探测端口。
@pytest.mark.parametrize("provider", ["ollama", "api"])
@pytest.mark.parametrize("purpose", ["chat", "embedding", "rerank"])
def test_model_probe_calls_provider_protocol(environment, owner_engine, monkeypatch, provider, purpose):
    admin = environment.client("one_admin")
    secret = "synthetic-library-secret"
    response = admin.post("/api/v1/model-configs", json=body(provider=provider, model_type=purpose, api_key=secret))
    assert response.status_code == 201, response.text
    config = response.json()
    assert (config["provider"], config["temperature"], config["max_tokens"]) == (provider, 0.6, 2048)
    called = []

    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：模型测试按提供方和用途调用真实协议，而非只探测端口。
    def handler(request):
        called.append(request)
        data = json.loads(request.content)
        assert data["model"] == "test-model"
        assert request.headers["authorization"] == "Bearer " + secret
        if purpose == "chat":
            assert data["stream"] is False
            if provider == "ollama":
                assert request.url.path == "/api/chat"
                assert data["options"] == {"temperature": 0.6, "num_predict": 32, "num_ctx": config["context_window_tokens"]}
                assert data["think"] is False
                return httpx.Response(200, json={"message": {"content": "模型已就绪"}})
            assert request.url.path == "/v1/chat/completions"
            assert data["temperature"] == 0.6 and data["max_tokens"] == 512
            return httpx.Response(200, json={"choices": [{"message": {"content": "模型已就绪"}}]})
        if purpose == "embedding":
            assert len(data["input"]) == 1
            if provider == "ollama":
                assert request.url.path == "/api/embed"
                return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3]]})
            assert request.url.path == "/v1/embeddings"
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})
        scores = {"results": [{"index": 1, "relevance_score": 0.1}, {"index": 0, "relevance_score": 0.9}]}
        if provider == "ollama":
            assert request.url.path == "/api/chat" and "format" in data
            assert data["options"]["temperature"] == 0
            return httpx.Response(200, json={"message": {"content": json.dumps(scores)}})
        assert request.url.path == "/v1/rerank" and data["top_n"] == 2
        return httpx.Response(200, json=scores)

    # 注入模型配置测试专用同步客户端，不向外部地址发送请求。
    monkeypatch.setattr(gateway, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    probe = admin.post(f"/api/v1/model-configs/{config['id']}/test")
    assert probe.status_code == 200, probe.text
    result = probe.json()
    assert result["ok"] and result["latency_ms"] >= 0 and len(called) == 1
    if purpose == "embedding":
        assert result["dimensions"] == 3 and "embeddings" not in result
    if purpose == "rerank":
        assert result["results"][0]["index"] == 0
        assert result["method"] == ("llm_scoring" if provider == "ollama" else "rerank_api")
    with Session(owner_engine) as db:
        log = db.scalar(select(AuditLog).where(AuditLog.resource_id == config["id"], AuditLog.action == "model_config.test"))
        assert log.details["success"] is True and secret not in json.dumps(log.details)


# 验证默认模型切换和配置测试均要求对应管理权限。
def test_model_library_default_and_test_permissions(environment):
    admin, other, member = [environment.client(key) for key in ("one_admin", "two_admin", "one_member")]
    configs = []
    for purpose in ("chat", "embedding", "rerank"):
        first = admin.post("/api/v1/model-configs", json=body(name=purpose + "1", model_type=purpose, is_default=True)).json()
        second = admin.post("/api/v1/model-configs", json=body(name=purpose + "2", model_type=purpose, provider="ollama")).json()
        configs.append(second)
        assert admin.post(f"/api/v1/model-configs/{second['id']}/default").status_code == 200
        rows = admin.get("/api/v1/model-configs").json()["items"]
        assert next(row for row in rows if row["id"] == first["id"])["is_default"] is False
    rows = admin.get("/api/v1/model-configs").json()["items"]
    assert sum(row["is_default"] for row in rows) == 3
    model_id = configs[-1]["id"]
    for action in ("test", "default"):
        assert member.post(f"/api/v1/model-configs/{model_id}/{action}").status_code == 403
        assert other.post(f"/api/v1/model-configs/{model_id}/{action}").status_code == 404
    disabled = admin.post("/api/v1/model-configs", json=body(name="停用配置", is_enabled=False)).json()
    for action in ("test", "default"):
        assert admin.post(f"/api/v1/model-configs/{disabled['id']}/{action}").status_code == 409


# 验证上游错误体、重定向地址和敏感信息不直接返回给用户。
@pytest.mark.parametrize(("status", "code"), [(401, "MODEL_AUTH_FAILED"), (404, "MODEL_NOT_FOUND"), (429, "MODEL_RATE_LIMITED"), (500, "MODEL_UPSTREAM_ERROR"), (302, "MODEL_UPSTREAM_ERROR")])
def test_model_upstream_error_body_is_not_exposed(environment, owner_engine, monkeypatch, status, code):
    admin = environment.client("one_admin")
    model = admin.post("/api/v1/model-configs", json=body()).json()
    # 提供含敏感错误体与重定向的受控传输，验证错误脱敏和禁止自动跳转。
    # 模拟目标错误状态和 Location，敏感原文不得出现在公开响应。
    monkeypatch.setattr(gateway, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, text="sensitive-key-and-internal-trace", headers={"Location": "http://other.invalid"}))))
    response = admin.post(f"/api/v1/model-configs/{model['id']}/test")
    assert response.status_code == 502 and response.json()["error"]["code"] == code
    assert "sensitive-key-and-internal-trace" not in response.text
    with Session(owner_engine) as db:
        log = db.scalar(select(AuditLog).where(AuditLog.resource_id == model["id"], AuditLog.action == "model_config.test"))
        assert log.details["success"] is False and log.details["error_code"] == code


# 验证向量数量、维度或数据形态无效时报告协议失败。
@pytest.mark.parametrize("result", [{"embeddings": [[]]}, {"embeddings": [[True]]}, {"embeddings": [[float("inf")]]}, {"embeddings": [["x"]]}, {"error": "secret"}])
def test_invalid_embedding_response_is_rejected(monkeypatch, result):
    # 固定返回受控测试结果，隔离接口审计行为与上游模型质量。
    monkeypatch.setattr(gateway, "post_json", lambda *args: result)
    connection = gateway.ModelConnection("ollama", "embedding", "http://localhost:11434", "embed")
    with pytest.raises(gateway.ModelCallError):
        gateway.embed(connection, ["test"])


# 验证超时与无效 JSON 生成安全错误，不回显原始上游正文。
def test_model_timeout_and_invalid_json_are_safe(monkeypatch):
    connection = gateway.ModelConnection("api", "chat", "http://service.test/v1", "test")
    # 在传输边界直接抛出超时，验证安全错误映射而不实际等待外部服务。 覆盖约束：超时与无效 JSON 生成安全错误，不回显原始上游正文。
    def timeout(request):
        raise httpx.ReadTimeout("sensitive-internal-url", request=request)
    # 使用抛出超时的传输验证超时错误映射，不实际等待远程服务。
    monkeypatch.setattr(gateway, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(timeout)))
    with pytest.raises(gateway.ModelCallError) as error:
        gateway.test_connection(connection)
    assert error.value.code == "MODEL_TIMEOUT" and error.value.status == 504
    # 模拟不能解析为 JSON 的敏感正文，验证协议失败不会泄露上游内容。
    monkeypatch.setattr(gateway, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="not-json-secret"))))
    with pytest.raises(gateway.ModelCallError) as error:
        gateway.test_connection(connection)
    assert error.value.code == "MODEL_INVALID_RESPONSE" and "not-json-secret" not in str(error.value)


# 验证轻量测试使用自己的思考参数，不能改变正常业务聊天设置。
def test_probe_does_not_change_normal_chat_thinking(monkeypatch):
    payloads = []
    # 按当前请求返回受控协议结果并捕获生成参数，覆盖测试与业务调用的差异。 覆盖约束：轻量测试使用自己的思考参数，不能改变正常业务聊天设置。
    def respond(connection, endpoint, payload):
        payloads.append(payload)
        return {"message": {"content": "OK"}}
    monkeypatch.setattr(gateway, "post_json", respond)
    connection = gateway.ModelConnection("ollama", "chat", "http://service.test", "test-model")
    assert gateway.chat(connection, [{"role": "user", "content": "normal chat"}]) == "OK"
    assert "think" not in payloads[-1] and payloads[-1]["options"]["num_predict"] == 4096
    assert gateway.test_connection(connection)["ok"]
    assert payloads[-1]["think"] is False and payloads[-1]["options"]["num_predict"] == 32


# 验证探测、问答和重排使用一致 Ollama 上下文，避免反复重载。
@pytest.mark.parametrize("context", [8192, 65536, 262144])
def test_ollama_context_is_consistent_for_probe_chat_and_scoring(monkeypatch, context):
    payloads = []
    monkeypatch.setattr(get_settings(), "ollama_num_ctx", 16384)
    # 按当前请求返回受控协议结果并捕获生成参数，覆盖测试与业务调用的差异。 覆盖约束：探测、问答和重排使用一致 Ollama 上下文，避免反复重载。
    def respond(connection, endpoint, payload):
        payloads.append(payload)
        content = json.dumps({"results": [{"index": 0, "relevance_score": 0.9}]}) if "format" in payload else "OK"
        return {"message": {"content": content}}
    monkeypatch.setattr(gateway, "post_json", respond)
    connection = gateway.ModelConnection("ollama", "chat", "http://service.test", "test-model",
                                         context_window_tokens=context)
    gateway.chat(connection, [{"role": "user", "content": "test"}])
    gateway.test_connection(connection)
    gateway.rerank(connection, "test", ["document"])
    assert len(payloads) == 3 and all(payload["options"]["num_ctx"] == context for payload in payloads)


# 验证只采集数值诊断字段，展示与审计均过滤额外上游秘密。
def test_ollama_timing_is_numeric_sanitized_and_audited(environment, owner_engine, monkeypatch):
    admin = environment.client("one_admin")
    model = admin.post("/api/v1/model-configs", json=body(provider="ollama")).json()
    # 提供包含额外秘密字段的 Ollama 指标，检查只输出白名单诊断。
    monkeypatch.setattr(gateway, "post_json", lambda *args: {"message": {"content": "OK"},
        "total_duration": 15_000_000_000, "load_duration": 10_000_000_000,
        "prompt_eval_duration": 100_000_000, "eval_duration": 200_000_000,
        "prompt_eval_count": 15, "eval_count": 3, "internal_secret": "sensitive-value"})
    response = admin.post(f"/api/v1/model-configs/{model['id']}/test")
    assert response.status_code == 200
    expected = {"requested_context": model["context_window_tokens"], "upstream_total_ms": 15000,
        "prepare_ms": 10000, "prompt_eval_ms": 100, "generation_ms": 200, "other_ms": 4700,
        "input_tokens": 15, "output_tokens": 3}
    assert response.json()["diagnostics"] == expected and "sensitive-value" not in response.text
    with Session(owner_engine) as db:
        log = db.scalar(select(AuditLog).where(AuditLog.resource_id == model["id"], AuditLog.action == "model_config.test"))
        assert log.details["diagnostics"] == expected and "OK" not in json.dumps(log.details)


# 验证缺失或不可信耗时不能显示为真实零耗时。
def test_ollama_missing_or_untrusted_metrics_are_not_reported_as_zero():
    assert gateway.ollama_diagnostics({}, 65536) == {"requested_context": 65536}
    data = {"total_duration": True, "load_duration": "secret", "prompt_eval_duration": float("inf"),
            "eval_duration": -1, "prompt_eval_count": True, "eval_count": 10**400}
    assert gateway.ollama_diagnostics(data, 65536) == {"requested_context": 65536}
    data["eval_duration"] = 10**400
    assert gateway.ollama_diagnostics(data, 65536) == {"requested_context": 65536}


# 验证服务延迟受配置的读取超时控制，而不是被短连接超时误判。
def test_configured_read_timeout_handles_delayed_service(monkeypatch):
    class SlowHandler(BaseHTTPRequestHandler):
        # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。 覆盖约束：服务延迟受配置的读取超时控制，而不是被短连接超时误判。
        def log_message(self, *args):
            pass
        # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 覆盖约束：服务延迟受配置的读取超时控制，而不是被短连接超时误判。
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            sleep(0.2)
            encoded = b'{"message":{"content":"OK"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            try:
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    connection = gateway.ModelConnection("ollama", "chat", f"http://127.0.0.1:{server.server_port}", "test-model")
    try:
        # 缩放等待时长，实际 HTTP 验证延长配置可等待服务、较短配置会触发超时。
        monkeypatch.setattr(get_settings(), "model_request_timeout_seconds", 5)
        assert gateway.test_connection(connection)["ok"]
        monkeypatch.setattr(get_settings(), "model_request_timeout_seconds", 0.05)
        with pytest.raises(gateway.ModelCallError) as error:
            gateway.test_connection(connection)
        assert error.value.code == "MODEL_TIMEOUT" and error.value.status == 504
        assert "0.05" in error.value.message
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


# 验证连接失败与生成读取超时具有可区分的安全诊断。
def test_connection_timeout_has_distinct_diagnostic(monkeypatch):
    # 模拟连接不可用的传输错误，验证连接诊断不会与正文协议错误混淆。 覆盖约束：连接失败与生成读取超时具有可区分的安全诊断。
    def unavailable(request):
        raise httpx.ConnectTimeout("sensitive-internal-host", request=request)
    # 模拟服务不可用，验证失败结果与用户提示的实际状态。
    monkeypatch.setattr(gateway, "make_client", lambda: httpx.Client(transport=httpx.MockTransport(unavailable)))
    with pytest.raises(gateway.ModelCallError) as error:
        gateway.test_connection(gateway.ModelConnection("api", "chat", "http://service.test/v1", "test"))
    assert error.value.code == "MODEL_CONNECT_TIMEOUT" and error.value.status == 504
    assert "sensitive-internal-host" not in error.value.message
