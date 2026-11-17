# -*- coding: utf-8 -*-
"""Task 2 — 只读路径 N+1 批量化回归测试。

- roundtrip：fake db 计数证明「每表 1 条 SELECT、与要素数无关」（N+1 → 1）。
- equivalence：真实 PostGIS 裁决 ST_AsGeoJSON vs 旧 ST_AsText→shapely 管线。
  结论：普通几何等价，但 ST_AsGeoJSON 对未知 SRID 报错 → 采用 ST_AsText 回退。
"""
import json
import uuid

import pytest
from sqlalchemy import text

from app.services.transform_engine import ResolvedCRS

WGS = ResolvedCRS(srid=4326, pyproj_crs="EPSG:4326", epsg=4326,
                  is_custom=False, source="epsg", display="EPSG:4326")

ROWS_PER_TABLE = 2
TABLE_COUNT = 3


class _Row:
    """同时具备新路径（计算列）与旧路径（ORM 属性 / scalar）所需字段。"""

    def __init__(self, fid, feature_index, geojson, wkt, props, layer_name):
        self.id = fid
        self.feature_index = feature_index
        self.layer_name = layer_name
        self.properties = props
        self._geojson = geojson
        self._wkt = wkt
        # 旧路径 select(tbl).scalars() 会用到
        self.geometry = None


class _Result:
    def __init__(self, rows, scalar_val=None):
        self._rows = rows
        self._scalar_val = scalar_val

    def all(self):
        return self._rows

    def scalar(self):
        return self._scalar_val

    def scalars(self):
        return self


class _CountingDb:
    """按调用序轮换三张表的结果；记录 execute 次数与语句文本。"""

    def __init__(self, batches):
        self.batches = batches
        self.calls = 0
        self.statements: list[str] = []

    async def execute(self, stmt, params=None):
        s = str(stmt)
        self.statements.append(s)
        idx = self.calls % TABLE_COUNT
        self.calls += 1
        batch = self.batches[idx]
        return _Result(batch, scalar_val=batch[0]._wkt if batch else None)


def _batches():
    batches = []
    for t in range(TABLE_COUNT):
        rows = []
        for i in range(ROWS_PER_TABLE):
            x = t * 10 + i
            rows.append(_Row(
                fid=f"f{t}{i}",
                feature_index=i,
                geojson=json.dumps({"type": "Point", "coordinates": [x, x + 1]}),
                wkt=f"POINT ({x} {x + 1})",
                props={"n": x},
                layer_name=f"L{t}",
            ))
        batches.append(rows)
    return batches


def _canon(geoms):
    """归一化 GeoJSON 数值（int→float）/ 序列（tuple→list）后做结构比较。"""

    def norm(o):
        if isinstance(o, bool):
            return o
        if isinstance(o, (int, float)):
            return float(o)
        if isinstance(o, (list, tuple)):
            return [norm(v) for v in o]
        if isinstance(o, dict):
            return {k: norm(v) for k, v in o.items()}
        return o

    return sorted(json.dumps(norm(g), sort_keys=True) for g in geoms)


# ── Step 1/2：往返计数（RED：当前实现每要素多一次 execute）──────────────────

class TestRoundtripCount:

    async def test_roundtrip_load_file_features_geojson_one_query_per_table(self):
        from app.services.feature_store import load_file_features_geojson

        db = _CountingDb(_batches())
        feats = await load_file_features_geojson(db, "file-1")

        # 6 要素 / 3 表 → 仅 3 次 execute；旧实现为 3 + 6 = 9 次
        assert db.calls == TABLE_COUNT, (db.calls, db.statements)
        assert len(feats) == ROWS_PER_TABLE * TABLE_COUNT
        assert all(f["type"] == "Feature" for f in feats)
        assert all(f["geometry"]["type"] == "Point" for f in feats)
        assert all(len(f["geometry"]["coordinates"]) == 2 for f in feats)
        # 逐表 SELECT 必须带几何计算列（当前裁决为 ST_AsText），且不得含 ST_Transform
        assert all("ST_AsText" in s for s in db.statements)
        assert not any("ST_Transform" in s for s in db.statements)

    async def test_roundtrip_transform_db_features_one_query_per_table(self):
        from app.services.transform_engine import transform_db_features

        db = _CountingDb(_batches())
        feats, stats = await transform_db_features(db, "file-2", WGS, WGS)

        assert db.calls == TABLE_COUNT, (db.calls, db.statements)
        assert stats.total == ROWS_PER_TABLE * TABLE_COUNT
        assert stats.transformed == ROWS_PER_TABLE * TABLE_COUNT
        assert stats.skipped == 0 and stats.failed == 0
        assert len(feats) == ROWS_PER_TABLE * TABLE_COUNT
        assert not any("ST_Transform" in s for s in db.statements)

    def test_helper_is_importable(self):
        """批量 helper 必须存在且为 async generator。"""
        import inspect

        from app.services.feature_store import _iter_geometry_rows

        assert inspect.isasyncgenfunction(_iter_geometry_rows)


# ── Task 3 / Step 1-2：写回路径往返计数（RED：当前每要素多一次 execute）──────

class _WbFeature:
    """写回的 ORM 实体替身（只需 id / 可变 geometry）。"""

    def __init__(self, fid):
        self.id = fid
        self.geometry = None


class _WbRow:
    """写回首查询的结果行：row[0]=实体，row._wkt / row._srid 为计算列。

    新形状 `select(tbl, ST_AsText(tbl.geometry).label("_wkt"),
    ST_SRID(tbl.geometry).label("_srid"))`；同时暴露 id/geometry 让旧 N+1
    实现也能跑完（便于 RED 时清晰暴露 execute 次数，而非 AttributeError）。
    """

    def __init__(self, feat, wkt, srid=4326):
        self.feat = feat
        self._wkt = wkt
        self._srid = srid

    @property
    def id(self):
        return self.feat.id

    @property
    def geometry(self):
        return self.feat.geometry

    @geometry.setter
    def geometry(self, value):
        self.feat.geometry = value

    def __getitem__(self, i):
        return (self.feat, self._wkt, self._srid)[i]


class _WbResult:
    """同时支持新路径 .all() 与旧路径 .scalars()/.scalar()/.one()。"""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def scalars(self):
        return self

    def scalar(self):
        return self._rows[0]._wkt if self._rows else None

    def one(self):
        return (self._rows[0]._wkt, self._rows[0]._srid) if self._rows else (None, None)


class _WbCountingDb:
    """按三表轮换结果；记录 execute 次数与语句文本。"""

    def __init__(self, batches):
        self.batches = batches
        self.calls = 0
        self.statements: list[str] = []

    async def execute(self, stmt, params=None):
        self.statements.append(str(stmt))
        idx = self.calls % TABLE_COUNT
        self.calls += 1
        return _WbResult(self.batches[idx])


_BOWTIE = "POLYGON ((0 0, 2 2, 0 2, 2 0, 0 0))"


class TestWritebackRoundtripCount:

    async def test_transform_features_by_file_one_query_per_table(self):
        from unittest.mock import AsyncMock, patch

        from geoalchemy2 import WKTElement

        from app.services.feature_store import transform_features_by_file

        f00, f01 = _WbFeature("f00"), _WbFeature("f01")
        f10, f11 = _WbFeature("f10"), _WbFeature("f11")
        f20, f21 = _WbFeature("f20"), _WbFeature("f21")
        db = _WbCountingDb([
            [_WbRow(f00, "POINT (1 2)"), _WbRow(f01, None)],
            [_WbRow(f10, "POLYGON EMPTY"), _WbRow(f11, "POINT (5 6)")],
            [_WbRow(f20, "POINT (7 8)"), _WbRow(f21, "POINT (9 10)")],
        ])

        geojson_out = {"type": "Point", "coordinates": [2.0, 3.0]}
        calls = iter([geojson_out, None, ValueError("boom"), geojson_out])

        def fake_transform(geojson, src, dst, warnings=None):
            r = next(calls)
            if isinstance(r, Exception):
                raise r
            return r

        with patch("app.services.transform_engine.resolve_transform_crs",
                   new=AsyncMock(side_effect=[WGS, WGS])), \
             patch("app.services.transform_engine.transform_geometry",
                   side_effect=fake_transform):
            out = await transform_features_by_file(
                db, "sf", "ak", "EPSG:4326", "EPSG:4490", target_srid=4490)

        # 6 要素 / 3 表 → 仅 3 次 execute；旧实现为 3 + 6 = 9 次
        assert db.calls == TABLE_COUNT, (db.calls, db.statements)
        assert out == {"transformed": 2, "total": 6, "failed": 2}
        assert isinstance(f00.geometry, WKTElement) and f00.geometry.srid == 4490
        assert isinstance(f21.geometry, WKTElement) and f21.geometry.srid == 4490
        # NULL / 空 wkt 跳过；变换失败计 failed 且不写回
        assert all(f.geometry is None for f in (f01, f10, f11, f20))
        assert all("ST_AsText" in s for s in db.statements)
        assert not any("ST_Transform" in s for s in db.statements)

    async def test_repair_features_by_file_one_query_per_table(self):
        from geoalchemy2 import WKTElement

        from app.services.feature_store import repair_features_by_file

        p00, p01 = _WbFeature("p00"), _WbFeature("p01")
        p10, p11 = _WbFeature("p10"), _WbFeature("p11")
        p20, p21 = _WbFeature("p20"), _WbFeature("p21")
        db = _WbCountingDb([
            [_WbRow(p00, "POINT (1 2)", 4326), _WbRow(p01, _BOWTIE, 4326)],
            [_WbRow(p10, None, 4326), _WbRow(p11, _BOWTIE, 4326)],
            [_WbRow(p20, "POINT (7 8)", 4326), _WbRow(p21, _BOWTIE, 4490)],
        ])

        out = await repair_features_by_file(db, "sf", "ak")

        # 6 要素 / 3 表 → 仅 3 次 execute；旧实现为 3 + 6 = 9 次
        assert db.calls == TABLE_COUNT, (db.calls, db.statements)
        assert out == {"repaired": 3, "total": 6}
        for fixed in (p01, p11, p21):
            assert isinstance(fixed.geometry, WKTElement)
        assert p01.geometry.srid == 4326   # 显式 srid
        assert p11.geometry.srid == 4326   # srid or 4326 默认
        assert p21.geometry.srid == 4490   # 逐行 SRID，不假设统一
        # 有效几何 / NULL wkt → 跳过
        assert all(f.geometry is None for f in (p00, p10, p20))
        assert all("ST_AsText" in s and "ST_SRID" in s for s in db.statements)
        assert not any("ST_Transform" in s for s in db.statements)


# ── Step 5：真实 PostGIS 等价性裁决 ─────────────────────────────────────────

class TestGeojsonWktEquivalence:

    @pytest.fixture(autouse=True)
    def _partition_name(self):
        self.fid = f"n1-eq-{uuid.uuid4().hex[:12]}"
        self.part = f"point_features_p_{self.fid.replace('-', '_')}"

    async def test_batched_path_matches_legacy_st_astext_pipeline(self, db_session):
        from shapely import wkt as shp_wkt
        from shapely.geometry import mapping

        from app.services.feature_store import load_file_features_geojson

        await db_session.execute(text(
            f"CREATE TABLE IF NOT EXISTS {self.part} PARTITION OF point_features "
            f"FOR VALUES IN ('{self.fid}')"
        ))
        # 注：point_features.geometry 的 typmod 不允许 Z（实测 PG 报
        # "Geometry has Z dimension but column does not"），故分区内落 2D 三类型；
        # Z 维等价性在同库直接对计算列求值验证（见下方 zrow）。
        await db_session.execute(text(
            "INSERT INTO point_features (id, stored_file_id, layer_name, source_name, "
            "feature_index, geometry_type, geometry, created_at) VALUES "
            "(gen_random_uuid(), :fid, 'L', 'src', 1, 'Point', "
            " ST_GeomFromText('POINT (1 2)', 4326), now()), "
            "(gen_random_uuid(), :fid, 'L', 'src', 2, 'LineString', "
            " ST_GeomFromText('LINESTRING (10 20, 30 40)', 4326), now()), "
            "(gen_random_uuid(), :fid, 'L', 'src', 3, 'MultiPolygon', "
            " ST_GeomFromText('MULTIPOLYGON(((0 0, 2 0, 2 2, 0 2, 0 0)),"
            "((10 10, 12 10, 12 12, 10 12, 10 10)))', 4326), now())"
        ), {"fid": self.fid})
        await db_session.commit()

        try:
            new_feats = await load_file_features_geojson(db_session, self.fid)
            legacy_rows = (await db_session.execute(text(
                "SELECT ST_AsText(geometry) AS wkt FROM point_features "
                "WHERE stored_file_id = :fid ORDER BY feature_index"
            ), {"fid": self.fid})).all()
            legacy_geoms = [mapping(shp_wkt.loads(r.wkt)) for r in legacy_rows if r.wkt]

            assert len(new_feats) == 3
            # 决策证据：ST_AsGeoJSON 直出 == 旧 ST_AsText→mapping（嵌套结构一致）
            assert _canon(f["geometry"] for f in new_feats) == _canon(legacy_geoms)

            # Z 维直测：两种计算列都保留 Z（schema 的 2D typmod 不接受 Z 落库）。
            # 裁决决定性因素不是 Z，而是下方未知 SRID 用例。
            zrow = (await db_session.execute(text(
                "SELECT ST_AsGeoJSON(ST_GeomFromText('POINT Z (1 2 3)', 4326)) AS gj, "
                "ST_AsText(ST_GeomFromText('POINT Z (1 2 3)', 4326)) AS wkt"
            ))).one()
            z_new = json.loads(zrow.gj)
            z_old = mapping(shp_wkt.loads(zrow.wkt))
            assert z_new["coordinates"] == [1, 2, 3]
            assert _canon([z_new]) == _canon([z_old])
        finally:
            await db_session.commit()  # 结束只读事务
            await db_session.execute(text(f"DROP TABLE IF EXISTS {self.part}"))
            await db_session.commit()

    async def test_unknown_srid_forces_st_astext_fallback(self, db_session):
        """ST_AsGeoJSON 对未知 SRID 报错 → 必须走 ST_AsText 回退（仍单查询）。"""
        from app.services.feature_store import (
            _GEOM_COLUMN_AS_GEOJSON,
            load_file_features_geojson,
        )

        assert _GEOM_COLUMN_AS_GEOJSON is False  # 决策锁定
        await db_session.execute(text(
            f"CREATE TABLE IF NOT EXISTS {self.part} PARTITION OF point_features "
            f"FOR VALUES IN ('{self.fid}')"
        ))
        await db_session.execute(text(
            "INSERT INTO point_features (id, stored_file_id, layer_name, source_name, "
            "feature_index, geometry_type, geometry, created_at) VALUES "
            "('n1-unknown-srid', :fid, 'L', 'src', 1, 'Point', "
            " ST_SetSRID(ST_MakePoint(5, 6), 9999), now())"
        ), {"fid": self.fid})
        await db_session.commit()

        try:
            # 决策证据：同一几何 ST_AsGeoJSON 报错，ST_AsText 正常
            with pytest.raises(Exception):
                await db_session.execute(text(
                    "SELECT ST_AsGeoJSON(ST_SetSRID(ST_MakePoint(1, 2), 9999))"
                ))
            await db_session.rollback()

            feats = await load_file_features_geojson(db_session, self.fid)
            assert len(feats) == 1
            assert _canon([feats[0]["geometry"]]) == _canon(
                [{"type": "Point", "coordinates": [5, 6]}]
            )
        finally:
            await db_session.commit()
            await db_session.execute(text(f"DROP TABLE IF EXISTS {self.part}"))
            await db_session.commit()
