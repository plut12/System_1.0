# 创建 FastAPI 应用并注册业务路由、中间件、异常处理器及健康检查端点。
import json
import logging
from contextlib import asynccontextmanager
import asyncio
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text, create_engine, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from app.core.request_metrics import BatchLogWriter, RequestMetricsMiddleware
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware

from app.api import admin, agents, auth, chat, files, models, observability, memory, rag, skills, catalog_admin, tools, capability_library, skill_market
from app.api import tasks, academic, capability_packages, zip_folders
from app.api import connectors, knowledge_access, evaluations, workspaces
from app.api import native_workspace_files, integrations, catalog_layouts
from app.core.config import get_settings
from app.core.db import engine
from app.models.entities import RequestLog

settings = get_settings()


class JsonFormatter(logging.Formatter):
    # 把日志记录格式化为统一 JSON，并在服务端保留异常追踪信息。
    def format(self, record):
        value = {"level": record.levelname, "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            value["exception"] = self.formatException(record.exc_info)
        return json.dumps(value, ensure_ascii=False)


handler = logging.StreamHandler()
handler.setFormatter(JsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[handler])
logger = logging.getLogger("haigong")


# 应用启动时开启请求日志消费线程，退出时在线程中等待日志收尾。
@asynccontextmanager
async def lifespan(app):
    request_log_writer.start()
    pump = None
    if settings.zip_folders_org and settings.zip_folders_socket:
        from app.services.zip_folders import pump as run_queue
        pump = asyncio.create_task(run_queue())
    try:
        yield
    finally:
        if pump:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        await asyncio.to_thread(request_log_writer.stop)


_private_deployment = settings.environment.strip().lower() in {'production','prod','desktop'}
app = FastAPI(lifespan=lifespan, title=settings.app_name, version="0.1.0", docs_url=None if _private_deployment else "/docs",
              redoc_url=None, openapi_url=None if _private_deployment else "/openapi.json")
app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], allow_headers=["Authorization", "Content-Type"])


# 组装稳定错误结构并附带请求号，方便用户反馈而不泄露内部实现。
def error_response(request, status, code, message):
    return JSONResponse({"error": {"code": code, "message": message,
                         "request_id": getattr(request.state, "request_id", "")}}, status_code=status,
                        headers={'X-Request-ID': getattr(request.state, 'request_id', ''),
                                 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


# 统一转换 HTTP 与业务异常，保留状态码和安全错误信息。
@app.exception_handler(HTTPException)
async def http_error(request, exc):
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "HTTP_ERROR", "message": str(exc.detail)}
    return error_response(request, exc.status_code, detail.get("code", "HTTP_ERROR"), detail.get("message", "请求失败"))


# 把输入校验失败转换为安全 422，不在响应回显可能包含秘密的原始字段。
@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return error_response(request, 422, "VALIDATION_ERROR", "输入格式不正确，请检查字段及长度")


# 把数据库完整性冲突转换为可重试的 409，隐藏底层 SQL 和参数。
@app.exception_handler(IntegrityError)
async def conflict(request, exc):
    return error_response(request, 409, "DATA_CONFLICT", "数据已存在或关联状态发生变化，请刷新后重试")


# 在服务端记录未处理异常，客户端只收到通用错误及追踪号。
@app.exception_handler(Exception)
async def unexpected(request, exc):
    logger.error("Unhandled request error: %s", type(exc).__name__, exc_info=exc)
    return error_response(request, 500, "INTERNAL_ERROR", "服务暂时无法处理请求，请凭请求编号联系管理员")


# 请求指标使用独立且容量有限的连接池，安全审计沿用原有事务。
# 指标写入变慢时，业务 API 的连接池仍可处理请求。
log_engine = create_engine(settings.database_url, pool_size=1, max_overflow=0,
    pool_timeout=1, hide_parameters=True, pool_pre_ping=True,
    connect_args={'connect_timeout': 2, 'options': '-c statement_timeout=2000 -c lock_timeout=1000'})
LogSession = sessionmaker(log_engine)


# 使用独立日志会话批量插入请求记录，整批写入共用一个事务。
def persist_requests(records):
    with LogSession.begin() as db:
        db.execute(insert(RequestLog), records)


request_log_writer = BatchLogWriter(persist_requests)


# 把单个请求的运行指标提交给有容量限制的日志写入器。
def write_request(record):
    request_log_writer.submit(record)


app.add_middleware(RequestMetricsMiddleware, settings=settings, writer=lambda record: write_request(record))


# 提供不访问外部依赖的存活检查，表示 API 进程能够响应。
@app.get("/health/live", include_in_schema=False)
def live():
    return {"status": "alive"}


# 检查数据库连接后报告就绪状态，失败时返回 503 而非虚假健康。
@app.get("/health/ready", include_in_schema=False)
def ready():
    try:
        with engine.connect() as connection:
            connection.execute(text("select 1"))
        return {"status": "ready"}
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)


for router in [auth.router, chat.router, tasks.router, files.router, workspaces.router, connectors.router, integrations.router, admin.router, catalog_admin.router, catalog_layouts.router, observability.router, models.router, memory.router,
               rag.router, knowledge_access.router, skills.router, skill_market.router, agents.router, tools.router, capability_library.router, academic.router, capability_packages.router, zip_folders.router, evaluations.router, native_workspace_files.router]:
    app.include_router(router, prefix="/api/v1")
