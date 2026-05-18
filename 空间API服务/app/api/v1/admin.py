"""API Key 管理接口。"""

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.security import generate_api_key
from app.db.session import get_db
from app.models.api_key import ApiKey

router = APIRouter()


class ApiKeyCreateRequest(BaseModel):
    name: str
    description: str | None = None


class ApiKeyCreateResponse(BaseModel):
    id: str
    name: str
    api_key: str
    message: str


class ApiKeyBrief(BaseModel):
    id: str
    name: str
    description: str | None = None
    is_active: bool
    created_at: str

    class Config:
        from_attributes = True


async def _verify_admin(admin_init_key: str = Header(None, alias="X-Admin-Init-Key")):
    if not admin_init_key or admin_init_key != settings.admin_init_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无效的管理员密钥")
    return admin_init_key


@router.post("/admin/apikeys", response_model=ApiKeyCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: ApiKeyCreateRequest,
    db: AsyncSession = Depends(get_db),
    _: str = Depends(_verify_admin),
):
    raw_key, key_hash = generate_api_key()
    key = ApiKey(
        key_hash=key_hash,
        name=body.name,
        description=body.description,
        is_active=True,
    )
    db.add(key)
    await db.commit()
    return ApiKeyCreateResponse(
        id=key.id,
        name=key.name,
        api_key=raw_key,
        message="请保管好此密钥，仅显示一次",
    )


@router.get("/admin/apikeys", response_model=list[ApiKeyBrief])
async def list_api_keys(
    db: AsyncSession = Depends(get_db),
    _: str = Depends(_verify_admin),
):
    result = await db.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
    return result.scalars().all()


@router.delete("/admin/apikeys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    _: str = Depends(_verify_admin),
):
    result = await db.execute(select(ApiKey).where(ApiKey.id == key_id))
    key = result.scalar_one_or_none()
    if not key:
        raise HTTPException(status_code=404, detail="API Key 不存在")
    key.is_active = False
    await db.commit()
