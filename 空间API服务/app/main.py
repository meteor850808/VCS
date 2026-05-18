"""FastAPI 应用入口。"""

import logging
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.v1.router import router
from app.config import settings
from app.db.session import engine, AsyncSessionLocal
from app.schemas.conversion import HealthResponse

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

_redis_client: aioredis.Redis | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _redis_client
    try:
        _redis_client = aioredis.from_url(
            settings.redis_url, socket_timeout=2,
            max_connections=5, socket_keepalive=True,
        )
    except Exception:
        logger.warning("Redis 不可用，健康检查将报告 degraded")
    logger.info("数据库连接就绪")
    yield
    if _redis_client:
        await _redis_client.aclose()
    await engine.dispose()
    logger.info("数据库连接已关闭")


app = FastAPI(
    title="矢量转换服务 (Vector Conversion Service)",
    description="支持 SHP / GeoJSON / KML / DXF 等格式互转，自动 CRS 坐标变换、几何修复与 ogr2ogr 脚本生成。",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS（按需修改 origins）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else [],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(router)

# 挂载前端 SPA
import os
frontend_dir = settings.frontend_dir
if os.path.isdir(frontend_dir):
    app.mount("/app", StaticFiles(directory=frontend_dir, html=True), name="frontend")


# ── 健康检查 ──────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["system"])
async def health_check():
    """服务健康检查（无需鉴权）。"""
    pg_status = "ok"
    redis_status = "ok"

    try:
        async with AsyncSessionLocal() as s:
            await s.execute(text("SELECT 1"))
    except Exception as e:
        pg_status = f"error: {e}"

    if _redis_client:
        try:
            await _redis_client.ping()
        except Exception as e:
            redis_status = f"error: {e}"
    else:
        redis_status = "unavailable"

    overall = "ok" if pg_status == "ok" and redis_status == "ok" else "degraded"
    return HealthResponse(status=overall, postgres=pg_status, redis=redis_status)


@app.get("/", include_in_schema=False)
async def root():
    return {"service": "Vector Conversion Service", "docs": "/docs"}
