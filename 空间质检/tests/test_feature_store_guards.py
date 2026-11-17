# -*- coding: utf-8 -*-
"""load_file_features_geojson 守卫分支测试（P7 覆盖回跌收口，全库最后 2 miss）。

目标: app/services/feature_store.py 批量读取路径
- 计算列为空（NULL 几何 / ST_AsGeoJSON 返回 NULL）→ continue（feature 被跳过）
- 空几何 GeoJSON（coordinates=[]）→ continue（feature 被跳过）

批量化后首条查询即带计算列（每表 1 次 execute），不再有逐要素 ST_AsText 二次查询。
"""
import pytest


class _Row:
    """批量 SELECT 的结果行：携带计算列（两种格式都给，格式开关无关）。"""

    def __init__(self, fid, geojson, wkt, props=None, layer_name="L"):
        self.id = fid
        self.feature_index = 0
        self.geometry = None
        self.properties = props or {}
        self.layer_name = layer_name
        self._geojson = geojson
        self._wkt = wkt


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def scalar(self):
        return self._rows[0]._wkt if self._rows else None

    def scalars(self):
        return self


class _FakeDb:
    """3 张表各 1 次 execute；首行集由 rows 提供，其余表返回空。"""

    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def execute(self, stmt):
        batch = self.rows if self.calls == 0 else []
        self.calls += 1
        return _Result(batch)


class TestLoadFeaturesGuards:
    @pytest.mark.asyncio
    async def test_skip_null_wkt(self):
        """计算列为 NULL → feature 跳过。"""
        from app.services.feature_store import load_file_features_geojson

        row = _Row("f1", geojson=None, wkt=None)
        db = _FakeDb([row])
        result = await load_file_features_geojson(db, "file-1")
        assert result == []
        assert db.calls == 3  # 每表仅 1 次查询

    @pytest.mark.asyncio
    async def test_skip_empty_geometry(self):
        """空几何 GeoJSON（coordinates=[]）→ feature 跳过。"""
        from app.services.feature_store import load_file_features_geojson

        row = _Row("f2", geojson='{"type": "Polygon", "coordinates": []}',
                   wkt="POLYGON EMPTY")
        db = _FakeDb([row])
        result = await load_file_features_geojson(db, "file-2")
        assert result == []
        assert db.calls == 3

    @pytest.mark.asyncio
    async def test_happy_path_feature_included(self):
        """正常 feature → 组装 GeoJSON（含 layer_name 补全）。"""
        from app.services.feature_store import load_file_features_geojson

        row = _Row("f3", geojson='{"type": "Point", "coordinates": [1, 2]}',
                   wkt="POINT (1 2)", props={"name": "A"})
        db = _FakeDb([row])
        result = await load_file_features_geojson(db, "file-3")
        assert len(result) == 1
        f = result[0]
        assert f["type"] == "Feature"
        assert f["geometry"]["type"] == "Point"
        # ST_AsText + shapely.mapping 回退路径产出 tuple 坐标（与旧行为一致）
        assert tuple(f["geometry"]["coordinates"]) == (1.0, 2.0)
        assert f["properties"]["name"] == "A"
        assert f["properties"]["layer_name"] == "L"
        assert db.calls == 3
