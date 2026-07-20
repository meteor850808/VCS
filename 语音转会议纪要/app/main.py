import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.transcribe import router as transcribe_router
from app.config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-5s %(name)s | %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger = logging.getLogger(__name__)
    logger.info("启动语音转会议纪要服务")
    logger.info(
        "ASR 后端: %s | Whisper 模型: %s | 设备: %s | 精度: %s",
        settings.asr_backend,
        settings.whisper_model_size,
        settings.whisper_device,
        settings.whisper_compute_type,
    )
    # 预先加载 ASR 后端
    try:
        from app.services.backends import get_backend
        backend = get_backend()
        logger.info("后端已就绪: %s", backend.name)
    except Exception as e:
        logger.warning("后端加载失败: %s", e)
    yield
    logger.info("服务关闭")


app = FastAPI(title="语音转会议纪要", version="0.1.0", lifespan=lifespan)
app.include_router(transcribe_router)


@app.middleware("http")
async def prevent_stale_spa_cache(request: Request, call_next):
    """单文件 SPA：禁止浏览器缓存 index.html，避免用户长期停留在修复前的旧客户端。

    根因：历史查看抛“读取历史失败”、保存并重启按钮失效等前端缺陷已在服务端修复，
    但浏览器仍可能缓存旧 index.html，导致症状“复发”。此处对 text/html 响应强制
    no-cache，使每次加载都向上游重新校验，从根源杜绝此类问题。
    """
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# 跨域中间件：仅放行配置白名单中的可信前端 Origin（默认 localhost:8010）。
# 不使用 "*"，避免任意站点跨域调用本服务 API。
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载前端静态文件
frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
