# 规范化模型服务的基础地址，使不同调用方使用一致的接口路径。
from urllib.parse import urlsplit, urlunsplit


# 规范化 Ollama/API 根地址，去除重复协议路径，避免调用时重复拼接端点。
def normalize_model_base_url(value: str, provider: str) -> str:
    parsed = urlsplit(value.rstrip("/"))
    suffixes = ("/chat/completions", "/embeddings", "/rerank") if provider == "api" else ("/api/chat", "/api/embed", "/api", "/v1")
    for suffix in suffixes:
        if parsed.path.endswith(suffix):
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path[:-len(suffix)], "", ""))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
