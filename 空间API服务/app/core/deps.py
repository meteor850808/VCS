"""FastAPI 依赖注入（鉴权等）。"""

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.api_key import ApiKey

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def authenticated(
    db: AsyncSession = Depends(get_db),
    api_key: str | None = Security(api_key_header),
) -> ApiKey:
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少 X-API-Key 请求头",
        )
    from app.core.security import verify_api_key
    result = await db.execute(
        select(ApiKey).where(ApiKey.is_active == True)
    )
    for key in result.scalars().all():
        if verify_api_key(api_key, key.key_hash):
            return key
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效的 API Key",
    )
