"""API 集成测试（使用 httpx AsyncClient + SQLite in-memory）。"""

import io
import json
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import app
from app.db.session import Base, get_db
from app.core.security import generate_api_key
from app.models.api_key import ApiKey

# 测试用 SQLite（内存）
TEST_DB_URL = "sqlite+aiosqlite:///:memory:"

_test_engine = create_async_engine(TEST_DB_URL, echo=False)
_TestSession = async_sessionmaker(_test_engine, class_=AsyncSession, expire_on_commit=False)


async def override_get_db():
    async with _TestSession() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


app.dependency_overrides[get_db] = override_get_db


@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_db():
    from app.models import api_key, conversion_job  # noqa
    async with _test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with _test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def api_key_header():
    """创建测试用 API Key，返回 Header dict。"""
    raw, hashed = generate_api_key()
    async with _TestSession() as session:
        key = ApiKey(key_hash=hashed, name="test_key", is_active=True)
        session.add(key)
        await session.commit()
    return {"X-API-Key": raw}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


# ── 测试用例 ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("ok", "degraded")


@pytest.mark.asyncio
async def test_capabilities(client, api_key_header):
    resp = await client.get("/api/v1/capabilities", headers=api_key_header)
    assert resp.status_code == 200
    data = resp.json()
    assert "GeoJSON" in data["output_formats"]
    assert "SHP" in data["input_formats"]


@pytest.mark.asyncio
async def test_unauthorized_access(client):
    resp = await client.get("/api/v1/jobs")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_submit_conversion(client, api_key_header, monkeypatch):
    # Mock Celery task
    monkeypatch.setattr("app.api.v1.convert.run_conversion.apply_async", lambda *a, **k: None)

    geojson_content = json.dumps({
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [116.4, 39.9]},
            "properties": {"name": "北京"}
        }]
    }).encode()

    resp = await client.post(
        "/api/v1/convert",
        headers=api_key_header,
        data={"dst_crs": "EPSG:4490", "output_format": "GeoJSON"},
        files={"file": ("test.geojson", io.BytesIO(geojson_content), "application/json")},
    )
    assert resp.status_code == 202
    data = resp.json()
    assert "job_id" in data
    assert data["status"] == "pending"


@pytest.mark.asyncio
async def test_list_jobs(client, api_key_header):
    resp = await client.get("/api/v1/jobs", headers=api_key_header)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)
