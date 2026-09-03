"""结构化日志配置 — 基于 structlog，输出 JSON 行供 ELK/Loki 解析。

用法:
    from app.core.logging import logger
    logger.info("task_started", job_id=job_id, src_format="shp")

在请求处理中，log_ctx 会自动注入 trace_id。
"""

import logging
import structlog


def setup_logging():
    """初始化结构化日志。在应用启动时调用一次（lifespan 开头）。"""
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    # 抑制第三方库的 debug 噪音
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


def get_logger(name: str | None = None):
    return structlog.get_logger(name or __name__)


logger = structlog.get_logger("vcs")
