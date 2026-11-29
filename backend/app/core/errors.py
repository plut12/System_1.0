# 将业务错误码和提示封装为 HTTP 异常，交由应用统一生成错误响应。
from fastapi import HTTPException


# 抛出带稳定业务错误码的 HTTP 异常，由统一异常处理器补齐请求追踪号。
def fail(status: int, code: str, message: str):
    raise HTTPException(status, detail={"code": code, "message": message})
