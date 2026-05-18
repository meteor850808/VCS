"""API v1 路由聚合。"""

from fastapi import APIRouter
from app.api.v1.convert import router as convert_router
from app.api.v1.admin import router as admin_router
from app.api.v1.batch import router as batch_router
from app.api.v1.quality import router as quality_router
from app.api.v1.ws import router as ws_router

router = APIRouter(prefix="/api/v1")
router.include_router(convert_router)
router.include_router(admin_router)
router.include_router(batch_router)
router.include_router(quality_router)
router.include_router(ws_router)
