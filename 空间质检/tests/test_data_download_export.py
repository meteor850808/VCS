# -*- coding: utf-8 -*-
"""数据下载 → 导出（geojson/shp/gpkg/csv/mdb）的 TDD 测试。

设计语义（v2.19.0）：
- format 缺省且 file_data 非空 → 返回原始字节（向后兼容历史下载）
- 其余情况走导出管线：按 stored_file_id 从三张特征分区表聚合成
  FeatureCollection → geojson/shp/gpkg/csv/mdb 实时导出
- 无原始字节且无特征 → 410；ZIP 壳（is_archive）→ 400 提示展开导出
"""
import json
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.models.stored_file import StoredFile
from app.models.spatial_feature import PointFeature

# 同步单元测试（TestExportMdb/TestExportCsv）不标 asyncio；
# 异步端点测试类 TestDownloadExportEndpoint 单独标记。


# ── 单元：export_service.mdb / csv ──────────────────────────────────────────

def _fc(features):
    return {
        "type": "FeatureCollection",
        "features": features,
    }


def _feat(geom, layer, **props):
    return {
        "type": "Feature",
        "geometry": geom,
        "properties": {"layer_name": layer, **props},
    }


class TestExportMdb:
    """export_mdb：按 layer_name 拆分多表（MEMO 存几何 JSON），pyodbc 往返可读。"""

    def test_export_mdb_layered_tables(self):
        from app.services.export_service import export_mdb
        fc = _fc([
            _feat({"type": "Point", "coordinates": [121.47, 31.23]}, "道路", kind="Q"),
            _feat({"type": "Polygon",
                   "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}, "用地", kind="A"),
        ])
        data = export_mdb(bytes(__import__("json").dumps(fc), "utf-8"), "测试")
        assert data[:1] == b"\x00"  # Access/Jet 文件头
        assert len(data) > 100_000
        self._assert_mdb_layers(data, {"lyr_道路", "lyr_用地"})

    def test_export_mdb_no_layer_single_table(self):
        from app.services.export_service import export_mdb
        import json
        fc = _fc([
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]},
             "properties": {}},
        ])
        data = export_mdb(json.dumps(fc).encode(), "a")
        self._assert_mdb_layers(data, {"features"})

    @staticmethod
    def _assert_mdb_layers(data: bytes, expected_tables: set):
        import pyodbc
        import tempfile
        path = os.path.join(tempfile.gettempdir(), f"vcs_export_{uuid.uuid4().hex}.mdb")
        try:
            with open(path, "wb") as f:
                f.write(data)
            conn = pyodbc.connect(
                r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=" + path,
                autocommit=True,
            )
            try:
                cur = conn.cursor()
                for t in expected_tables:
                    cur.execute(f"SELECT COUNT(*) FROM [{t}]")
                    assert cur.fetchone()[0] >= 1
            finally:
                conn.close()
        finally:
            if os.path.exists(path):
                os.remove(path)


class TestExportCsv:
    """export_csv：CSV 文本含表头与要素行（几何 → WKT）。"""

    def test_export_csv_basic(self):
        from app.services.export_service import export_csv
        fc = _fc([
            _feat({"type": "Point", "coordinates": [121.47, 31.23]}, "道路", name="甲"),
        ])
        import json
        csv_bytes = export_csv(json.dumps(fc).encode(), "t")
        csv_text = csv_bytes.decode("utf-8")
        lines = csv_text.strip().splitlines()
        header = lines[0]
        assert "geometry" in header and "layer_name" in header and "name" in header
        assert "POINT (121.47 31.23)" in csv_text
        assert "道路" in csv_text


# ── v2.19.1：混合几何类型分组导出 ──────────────────────────────────────────

class TestMixedGeometryExport:
    """DWG/GDB 真实数据常混合 Point+LineString+Polygon；SHP/GPKG 单层限一种类型。"""

    def test_shapefile_zip_split_by_geom_type(self):
        from app.services.export_service import export_shapefile_zip
        import zipfile, io
        fc = _fc([
            _feat({"type": "Point", "coordinates": [1, 2]}, "L1"),
            _feat({"type": "Point", "coordinates": [3, 4]}, "L2"),
            _feat({"type": "LineString", "coordinates": [[0, 0], [5, 5]]}, "L3"),
            _feat({"type": "MultiPolygon", "coordinates": [[[[0, 0], [0, 1], [1, 1], [0, 0]]]]}, "L4"),
        ])
        z = zipfile.ZipFile(io.BytesIO(export_shapefile_zip(json.dumps(fc).encode(), None, "混")))
        shps = sorted(n for n in z.namelist() if n.endswith(".shp"))
        assert set(shps) == {"混_Point.shp", "混_LineString.shp", "混_MultiPolygon.shp"}, shps
        for n in shps:
            assert ("混_" + n.split(".")[0].split("_")[-1] + ".prj" in z.namelist()) is False  # 无 wkt 不写 prj

    def test_gpkg_layers_per_geom_type(self):
        from app.services.export_service import export_gpkg
        import zipfile, io
        fc = _fc([
            _feat({"type": "Point", "coordinates": [1, 2]}, "L1"),
            _feat({"type": "LineString", "coordinates": [[0, 0], [5, 5]]}, "L2"),
        ])
        z = zipfile.ZipFile(io.BytesIO(export_gpkg(json.dumps(fc).encode(), None, "mix_geom")))
        names = z.namelist()
        assert set(names) == {"mix_geom_Point.gpkg", "mix_geom_LineString.gpkg"}, names
        for n in names:
            with z.open(n) as fh:
                assert fh.read()[:4] == b"SQLi"  # sqlite magic
            # 读回要素数
            import tempfile, os
            import fiona
            p = os.path.join(tempfile.gettempdir(), n)
            with open(p, "wb") as f:
                f.write(z.read(n))
            try:
                with fiona.open(p) as src:
                    assert len(src) == 1
            finally:
                os.remove(p)

    def test_single_geom_keeps_legacy_name(self):
        from app.services.export_service import export_shapefile_zip
        import zipfile, io
        fc = _fc([_feat({"type": "Point", "coordinates": [1, 2]}, "L1")])
        z = zipfile.ZipFile(io.BytesIO(export_shapefile_zip(json.dumps(fc).encode(), None, "单")))
        assert any(n == "单.shp" for n in z.namelist())


# ── 端点：/data/{file_id}/download?format=... ───────────────────────────────

@pytest_asyncio.fixture
async def _file_with_point_feature(db_session):
    """造一个无原始字节、带 1 条 Point 特征的文件。"""
    from app.core.security import generate_api_key
    from app.models.api_key import ApiKey

    raw, hashed = generate_api_key()
    key = ApiKey(key_hash=hashed, name="exp_a", is_active=True)
    db_session.add(key)
    await db_session.flush()

    sf = StoredFile(
        id=str(uuid.uuid4()),
        original_name="测试点.geojson",
        api_key_id=key.id,
        data_type="geometry",
        geometry_type="Point",
        file_format="geojson",
        feature_count=1,
        content_type="application/geo+json",
        file_size=0,
        file_data=None,
        detected_crs="EPSG:4326",
        detected_crs_srid=4326,
        crs_is_custom=False,
        layer_count=1,
        point_count=1,
        line_count=0,
        polygon_count=0,
        field_schema=[{"name": "name", "field_type": "string"}],
    )
    db_session.add(sf)
    await db_session.flush()
    sid = sf.id
    safe = sid.replace("-", "_")
    await db_session.execute(text(
        f'CREATE TABLE IF NOT EXISTS point_features_p_{safe} '
        f"PARTITION OF point_features FOR VALUES IN ('{sid}')"
    ))
    await db_session.execute(text(
        f'CREATE INDEX IF NOT EXISTS ix_pt_p_{safe}_idx '
        f'ON point_features_p_{safe} (stored_file_id)'
    ))
    db_session.add(PointFeature(
        id=str(uuid.uuid4()), stored_file_id=sid, api_key_id=key.id,
        layer_name="测试点", source_name="测试点.geojson",
        feature_index=0, geometry_type="Point",
        properties={"name": "A点"},
        geometry=text("ST_GeomFromText('POINT(121.47 31.23)', 4326)"),
    ))
    await db_session.commit()
    return {"id": sid, "key": raw, "object": sf}


@pytest_asyncio.fixture
async def _file_with_point_feature_custom_crs(db_session):
    """带自定义坐标系(918984 / PROJCS) + 1 条 Point 特征的文件。"""
    from app.core.security import generate_api_key
    from app.models.api_key import ApiKey

    raw, hashed = generate_api_key()
    key = ApiKey(key_hash=hashed, name="exp_crs", is_active=True)
    db_session.add(key)
    await db_session.flush()

    projcs_wkt = (
        'PROJCS["Pseudo-Mercator",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Mercator_1SP"],'
        'PARAMETER["central_meridian",0],PARAMETER["scale_factor",1],'
        'PARAMETER["false_easting",0],PARAMETER["false_northing",0],'
        'UNIT["metre",1],AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
    )
    sf = StoredFile(
        id=str(uuid.uuid4()),
        original_name="自定义系.shp",
        api_key_id=key.id,
        data_type="geometry",
        geometry_type="Point",
        file_format="shp",
        feature_count=1,
        content_type="application/octet-stream",
        file_size=0,
        file_data=None,
        detected_crs=projcs_wkt,
        detected_crs_srid=918984,
        crs_is_custom=True,
        layer_count=1,
        point_count=1,
    )
    db_session.add(sf)
    await db_session.flush()
    sid = sf.id
    safe = sid.replace("-", "_")
    await db_session.execute(text(
        f'CREATE TABLE IF NOT EXISTS point_features_p_{safe} '
        f"PARTITION OF point_features FOR VALUES IN ('{sid}')"
    ))
    db_session.add(PointFeature(
        id=str(uuid.uuid4()), stored_file_id=sid, api_key_id=key.id,
        layer_name="图层A", source_name="自定义系.shp",
        feature_index=0, geometry_type="Point",
        properties={"name": "A点"},
        geometry=text("ST_GeomFromText('POINT(121.47 31.23)', 918984)"),
    ))
    await db_session.commit()
    return {"id": sid, "key": raw}


class TestDownloadExportEndpoint:
    pytestmark = pytest.mark.asyncio

    async def test_export_geojson_from_features(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=geojson",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) == 1
        assert body["features"][0]["properties"]["name"] == "A点"
        assert body["crs"]["properties"]["name"] == "urn:ogc:def:crs:EPSG::4326"

    async def test_export_shp_zip(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=shp",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        import zipfile, io
        zf = zipfile.ZipFile(io.BytesIO(resp.content))
        names = zf.namelist()
        assert any(n.endswith(".shp") for n in names)
        assert any(n.endswith(".prj") for n in names)

    async def test_export_gpkg(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=gpkg",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        assert resp.content[:4] == b"SQLi"  # sqlite magic

    async def test_export_mdb(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=mdb",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        assert resp.content[:1] == b"\x00"
        assert "application/msaccess" in resp.headers.get("content-type", "")

    async def test_export_csv(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=csv",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers.get("content-type", "")
        assert "POINT" in resp.text

    async def test_raw_download_when_file_data_and_no_format(
        self, client, db_session
    ):
        """向后兼容：有原始字节且省略 format → 原样返回原始字节。"""
        from app.core.security import generate_api_key
        from app.models.api_key import ApiKey

        raw, hashed = generate_api_key()
        key = ApiKey(key_hash=hashed, name="exp_raw", is_active=True)
        db_session.add(key)
        await db_session.flush()
        sf = StoredFile(
            id=str(uuid.uuid4()), original_name="raw.geojson", api_key_id=key.id,
            file_data=b'{"type":"FeatureCollection"}', file_size=34,
            content_type="application/geo+json", data_type="geometry",
            geometry_type="Point", file_format="geojson", feature_count=0,
            detected_crs_srid=4326, crs_is_custom=False,
        )
        db_session.add(sf)
        await db_session.commit()

        resp = await client.get(
            f"/api/v1/data/{sf.id}/download", headers={"X-API-Key": raw}
        )
        assert resp.status_code == 200, resp.text
        assert resp.content == b'{"type":"FeatureCollection"}'

    async def test_410_no_data_no_features(self, client, db_session):
        from app.core.security import generate_api_key
        from app.models.api_key import ApiKey

        raw, hashed = generate_api_key()
        key = ApiKey(key_hash=hashed, name="exp_410", is_active=True)
        db_session.add(key)
        await db_session.flush()
        sf = StoredFile(
            id=str(uuid.uuid4()), original_name="empty.geojson", api_key_id=key.id,
            file_data=None, data_type="geometry", geometry_type="Point",
            file_format="geojson", feature_count=0, detected_crs_srid=4326,
            crs_is_custom=False,
        )
        db_session.add(sf)
        await db_session.commit()
        resp = await client.get(
            f"/api/v1/data/{sf.id}/download?format=geojson",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 410, resp.text

    async def test_zip_archive_400(self, client, db_session):
        from app.core.security import generate_api_key
        from app.models.api_key import ApiKey

        raw, hashed = generate_api_key()
        key = ApiKey(key_hash=hashed, name="exp_zip", is_active=True)
        db_session.add(key)
        await db_session.flush()
        sf = StoredFile(
            id=str(uuid.uuid4()), original_name="a.zip", api_key_id=key.id,
            file_data=None, is_archive=True, data_type="archive",
            file_format="zip", feature_count=0, detected_crs_srid=4326,
            crs_is_custom=False,
        )
        db_session.add(sf)
        await db_session.commit()
        resp = await client.get(
            f"/api/v1/data/{sf.id}/download?format=geojson",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 400, resp.text
        assert "压缩包" in resp.json()["detail"]

    async def test_invalid_format_400(self, client, _file_with_point_feature):
        fid, raw = _file_with_point_feature["id"], _file_with_point_feature["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=kmz",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 400, resp.text

    async def test_not_found_404(self, client, _file_with_point_feature):
        raw = _file_with_point_feature["key"]
        resp = await client.get(
            "/api/v1/data/deadbeef-dead-beef-dead-beefdeadbeef/download?format=geojson",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 404, resp.text

    async def test_export_shp_custom_crs_projcs(self, client, _file_with_point_feature_custom_crs):
        """自定义 SRID(≥910000) + PROJCS → srtext 无行时回落 detected_crs(WKT)。"""
        fid = _file_with_point_feature_custom_crs["id"]
        raw = _file_with_point_feature_custom_crs["key"]
        resp = await client.get(
            f"/api/v1/data/{fid}/download?format=shp",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        import zipfile, io
        names = zipfile.ZipFile(io.BytesIO(resp.content)).namelist()
        assert any(n.endswith(".prj") for n in names)

    async def test_export_shp_custom_crs_no_projcs(self, client, db_session):
        """自定义 SRID 且 detected_crs 非 PROJCS → 返回 None，shp 无 .prj。"""
        from app.core.security import generate_api_key
        from app.models.api_key import ApiKey

        raw, hashed = generate_api_key()
        key = ApiKey(key_hash=hashed, name="exp_nop", is_active=True)
        db_session.add(key)
        await db_session.flush()
        sf = StoredFile(
            id=str(uuid.uuid4()), original_name="noprj.geojson", api_key_id=key.id,
            data_type="geometry", geometry_type="Point", file_format="geojson",
            feature_count=1, file_data=None, content_type="application/geo+json",
            file_size=0, detected_crs="未知坐标系", detected_crs_srid=918985,
            crs_is_custom=True, point_count=1, layer_count=1,
        )
        db_session.add(sf)
        await db_session.flush()
        sid = sf.id
        safe = sid.replace("-", "_")
        await db_session.execute(text(
            f'CREATE TABLE IF NOT EXISTS point_features_p_{safe} '
            f"PARTITION OF point_features FOR VALUES IN ('{sid}')"
        ))
        db_session.add(PointFeature(
            id=str(uuid.uuid4()), stored_file_id=sid, api_key_id=key.id,
            layer_name="L", source_name="noprj.geojson",
            feature_index=0, geometry_type="Point", properties={},
            geometry=text("ST_GeomFromText('POINT(121.47 31.23)', 918985)"),
        ))
        await db_session.commit()
        resp = await client.get(
            f"/api/v1/data/{sid}/download?format=shp",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        import zipfile, io
        names = zipfile.ZipFile(io.BytesIO(resp.content)).namelist()
        assert not any(n.endswith(".prj") for n in names)

    async def test_export_gpkg_pyproj_fallback(self, client, db_session):
        """标准 SRID 但 spatial_ref_sys 无行 → pyproj CRS 兜底（异常则回落 None）。"""
        from app.core.security import generate_api_key
        from app.models.api_key import ApiKey

        raw, hashed = generate_api_key()
        key = ApiKey(key_hash=hashed, name="exp_pyr", is_active=True)
        db_session.add(key)
        await db_session.flush()
        sf = StoredFile(
            id=str(uuid.uuid4()), original_name="pyr.gpkg", api_key_id=key.id,
            data_type="geometry", geometry_type="Point", file_format="geojson",
            feature_count=1, file_data=None, content_type="application/geo+json",
            file_size=0, detected_crs="EPSG:9999", detected_crs_srid=9999,
            crs_is_custom=False, point_count=1, layer_count=1,
        )
        db_session.add(sf)
        await db_session.flush()
        sid = sf.id
        safe = sid.replace("-", "_")
        await db_session.execute(text(
            f'CREATE TABLE IF NOT EXISTS point_features_p_{safe} '
            f"PARTITION OF point_features FOR VALUES IN ('{sid}')"
        ))
        db_session.add(PointFeature(
            id=str(uuid.uuid4()), stored_file_id=sid, api_key_id=key.id,
            layer_name="L", source_name="pyr.gpkg",
            feature_index=0, geometry_type="Point", properties={},
            geometry=text("ST_GeomFromText('POINT(1 1)', 9999)"),
        ))
        await db_session.commit()
        resp = await client.get(
            f"/api/v1/data/{sid}/download?format=gpkg",
            headers={"X-API-Key": raw},
        )
        assert resp.status_code == 200, resp.text
        assert resp.content[:4] == b"SQLi"  # sqlite magic