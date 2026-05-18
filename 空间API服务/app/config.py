"""应用配置（从环境变量加载）。"""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    debug: bool = os.getenv("DEBUG", "false").lower() == "true"
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    database_url_sync: str = os.getenv(
        "DATABASE_URL_SYNC",
        "sqlite:///./vcs_local.db",
    )
    database_url: str = os.getenv(
        "DATABASE_URL",
        "sqlite+aiosqlite:///./vcs_local.db",
    )
    max_upload_size_mb: int = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500"))
    upload_dir: str = os.getenv("UPLOAD_DIR", "/data/uploads")
    output_dir: str = os.getenv("OUTPUT_DIR", "/data/outputs")
    sandbox_limit: int = int(os.getenv("SANDBOX_LIMIT", "1000"))
    secret_key: str = os.getenv("SECRET_KEY", "change-me-in-production")
    admin_init_key: str = os.getenv("ADMIN_INIT_KEY", "admin-init-change-me")
    celery_broker_url: str = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    celery_result_backend: str = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
    quality_report_dir: str = os.getenv("QUALITY_REPORT_DIR", "./data/quality_reports")
    max_batch_size: int = int(os.getenv("MAX_BATCH_SIZE", "50"))
    frontend_dir: str = os.getenv("FRONTEND_DIR", "app/frontend")
    ws_heartbeat_interval: int = int(os.getenv("WS_HEARTBEAT_INTERVAL", "30"))


settings = Settings()
