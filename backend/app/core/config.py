# 从环境变量和配置文件读取并校验应用设置，缓存配置供各服务复用。
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_file_encoding="utf-8")
    app_name: str = "海工智能工作台"
    environment: str = "development"
    # 只由部署环境设置。管理接口始终在其下按已登录组织 UUID 取目录。
    catalog_folders_root: str = str(ROOT / 'catalog-folders')
    # 本机 Docker 可为单个组织配置可复制的 Windows 宿主路径。仅用于显示。
    catalog_folders_host_directory: str = ''
    # Only the API can read the organization-pinned plugins mount. Writing uses a private Unix socket.
    zip_folders_org: str = ''
    zip_folders_plugins: str = ''
    zip_folders_host_plugins: str = ''
    zip_folders_socket: str = ''
    database_url: str
    migration_database_url: str = ""
    jwt_secret: str = Field(min_length=32)
    model_encryption_key: SecretStr = SecretStr("")
    model_connect_timeout_seconds: float = Field(default=5, ge=0.1, le=30)
    model_request_timeout_seconds: float = Field(default=180, ge=1, le=600)
    chat_request_timeout_seconds: float = Field(default=300, ge=1, le=600)
    model_stream_max_bytes: int = Field(default=16 * 1024 * 1024, ge=2 * 1024 * 1024, le=64 * 1024 * 1024)
    model_stream_max_line_bytes: int = Field(default=512 * 1024, ge=65536, le=2 * 1024 * 1024)
    model_stream_max_event_bytes: int = Field(default=1024 * 1024, ge=65536, le=4 * 1024 * 1024)
    academic_evidence_max_output_tokens: int = Field(default=8192, ge=512, le=16384)
    # 旧环境变量仅供兼容；推理窗口与预算以每个模型保存的 context_window_tokens 为准。
    ollama_num_ctx: int = Field(default=32768, ge=512, le=1048576)
    memory_worker_database_url: str = ''
    agent_worker_database_url: str = ''
    ask_file_qa_enabled: bool = True
    knowledge_academic_handoff_enabled: bool = True
    knowledge_plan_handoff_enabled: bool = True
    agent_worker_concurrency: int = Field(default=1, ge=1, le=8)
    member_task_queue_capacity: int = Field(default=20, ge=1, le=200)
    evaluation_worker_concurrency: int = Field(default=1, ge=1, le=4)
    rag_retrieval_concurrency: int = Field(default=4, ge=1, le=16)
    rag_retrieval_timeout_seconds: float = Field(default=30, ge=1, le=180)
    rag_index_cache_bytes: int = Field(default=128 * 1024 * 1024, ge=1024 * 1024, le=1024 * 1024 * 1024)
    # 与会话上下文共用按 UTF-8 字节数计算的保守估算方式。
    rag_context_budget: int = Field(default=24000, ge=1024, le=96000)
    rag_answer_evidence_limit: int = Field(default=12, ge=1, le=50)
    rag_evidence_max_characters: int = Field(default=3000, ge=80, le=3000)
    rag_worker_database_url: str = ''
    rag_job_timeout_seconds: float = Field(default=900, ge=30, le=3600)
    rag_model_timeout_seconds: float = Field(default=30, ge=1, le=180)
    rag_max_pages: int = Field(default=500, ge=1, le=2000)
    rag_max_characters: int = Field(default=2000000, ge=10000, le=10000000)
    rag_max_chunks: int = Field(default=5000, ge=10, le=20000)
    rag_queue_capacity: int = Field(default=1000, ge=10, le=10000)
    agent_model_timeout_seconds: float = Field(default=180, ge=5, le=600)
    agent_run_timeout_seconds: float = Field(default=600, ge=30, le=1800)
    agent_synthesis_reserved_rounds: int = Field(default=8, ge=4, le=16)
    agent_control_round_limit: int = Field(default=8, ge=4, le=32)
    agent_coordinator_planning_tokens: int = Field(default=1536, ge=256, le=8192)
    agent_coordinator_execution_tokens: int = Field(default=1536, ge=256, le=8192)
    agent_coordinator_review_tokens: int = Field(default=2048, ge=256, le=8192)
    agent_coordinator_recovery_tokens: int = Field(default=4096, ge=256, le=8192)
    agent_novelty_coordinator_timeout_seconds: float = Field(default=270, ge=5, le=600)
    academic_run_timeout_seconds: float = Field(default=1800, ge=60, le=7200)
    document_cjk_font_path: str = ''
    sandbox_runner_url: str = ''
    sandbox_runner_token: str = Field(default='', repr=False)
    sandbox_runner_token_file: str = ''
    sandbox_runner_ledger_id: str = ''
    sandbox_production: bool = False
    sandbox_accept_new: bool | None = None
    sandbox_runner_image: str = ''
    sandbox_runner_ca: str = ''
    sandbox_runner_client_cert: str = ''
    sandbox_runner_client_key: str = ''
    # Additional rollout gates. The organization switch and role checks still apply.
    sandbox_allow_projects: bool = False
    sandbox_allow_devices: bool = False
    # Independent identity, endpoint and model allowlist for offline programming.
    sandbox_code_accept_new: bool = False
    sandbox_code_desktop_engine: str = ''
    sandbox_code_desktop_org: str = ''
    sandbox_code_desktop_role: str = ''
    sandbox_code_desktop_model: str = ''
    sandbox_code_emergency_stop: bool = False
    sandbox_code_model_urls: list[str] = []
    sandbox_code_url: str = ''
    sandbox_code_image: str = ''
    sandbox_code_ledger_id: str = ''
    sandbox_code_ca: str = ''
    sandbox_code_client_cert: str = ''
    sandbox_code_client_key: str = ''
    sandbox_code_token_file: str = ''
    sandbox_code_token: str = Field(default='', repr=False)
    memory_model_timeout_seconds: float = Field(default=30, ge=1, le=120)
    memory_retrieval_budget_seconds: float = Field(default=.8, ge=.05, le=3)
    memory_recent_turns: int = Field(default=10, ge=2, le=30)
    memory_summary_batch_tokens: int = Field(default=6000, ge=1000, le=16000)
    allowed_origins: list[str] = ["http://127.0.0.1:15173"]
    local_desktop_enabled: bool = False
    cookie_secure: bool = False
    redis_url: str
    minio_endpoint: str = "127.0.0.1:19000"
    minio_access_key: str
    minio_secret_key: str
    minio_root_user: str = ""
    minio_root_password: str = ""
    minio_bucket: str = "haigong-files"
    minio_secure: bool = False
    milvus_uri: str = "http://127.0.0.1:19531"
    milvus_token: str = ""
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""
    max_upload_bytes: int = 20 * 1024 * 1024

    # 在生产环境强制安全配置要求，防止开发用 Cookie 设置被带入部署。
    @model_validator(mode="after")
    def check_production(self):
        desktop = self.environment == 'desktop'
        pins = (self.sandbox_code_desktop_engine, self.sandbox_code_desktop_org,
                self.sandbox_code_desktop_role, self.sandbox_code_desktop_model)
        if desktop or any(pins):
            from uuid import UUID
            if (not desktop or not all(pins) or not self.sandbox_production or not self.cookie_secure
                    or self.local_desktop_enabled or any(str(UUID(x)) != x for x in pins[1:])
                    or self.sandbox_code_url != 'https://code.haigong.internal:18186'
                    or self.sandbox_code_model_urls != ['http://host.docker.internal:11434']):
                raise ValueError('Invalid workstation code deployment')
        if self.environment.strip().lower() in {"production", "prod"} and not self.cookie_secure:
            raise ValueError("生产环境必须启用 COOKIE_SECURE")
        return self


# 集中读取并缓存环境配置，调用方复用同一经过校验的设置实例。
@lru_cache
def get_settings() -> Settings:
    return Settings()
