"""坐标转换结果导出服务 — 支持 GeoJSON / Shapefile(zip 打包) / GeoPackage。

用 fiona(GDAL/OGR) 将 `transform_results.output_data`(GeoJSON FeatureCollection)
实时导出为不同 GIS 格式。核心动机：GeoJSON(RFC 7946) 的 `crs` 成员**无法原生表达
自定义投影坐标系**（如 shanghaicity=SRID 918984），导致"转换/转回自定系"的结果在
QGIS/ArcGIS 里无法按正确投影打开。而 Shapefile 自带 `.prj`(WKT)，GeoPackage 自带
CRS 定义，两者都能完整保留自定义投影。

设计约束（fiona 同步库）：
- 本模块为**同步**函数，由 FastAPI 同步线程池执行，不阻塞事件循环。
- Shapefile 不支持混合几何类型，schema 几何类型取第一个非空要素。
- SHAPE 属性字段(.dbf)只支持标量(str/int/float/bool)；非标量属性丢弃并备注。
- SHP 是多文件格式，统一打包为 `.zip` 交付，内含水 .shp/.shx/.dbf/.prj/.cpg。
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Shapefile geometry 类型 → fiona 允许值
_ALLOWED_GEOM = {
    "Point", "LineString", "Polygon",
    "MultiPoint", "MultiLineString", "MultiPolygon",
}


def _iter_features(output_data: bytes):
    """解析 output_data 为 GeoJSON FeatureCollection，产出一个 Feature dict。"""
    try:
        fc = json.loads(output_data)
    except Exception:
        fc = None
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        raise ValueError("output_data 不是有效的 GeoJSON FeatureCollection")
    feats = fc.get("features") or []
    if not isinstance(feats, list) or not feats:
        raise ValueError("output_data 无可导出要素")
    return feats


def _scalar_props(props: dict) -> tuple[dict, list[str]]:
    """保留标量属性用于 SHP/GPKG；返回 (精简属性, 被丢弃的非标量键)。"""
    keep: dict[str, Any] = {}
    dropped: list[str] = []
    for k, v in (props or {}).items():
        if v is None or isinstance(v, (str, int, float, bool)):
            keep[k] = v
        else:
            dropped.append(k)
    return keep, dropped


def _build_schema(feats: list[dict]) -> tuple[dict, int]:
    """推导 fiona schema。返回 (schema, geometry 类型 index)。"""
    geom_type = None
    props_schema: dict[str, str] = {}
    for feat in feats:
        g = (feat.get("geometry") or {}).get("type")
        if g in _ALLOWED_GEOM:
            geom_type = geom_type or g
        for k, v in _scalar_props(feat.get("properties") or {})[0].items():
            if k in props_schema:
                continue
            if isinstance(v, bool):
                props_schema[k] = "str"  # dbf bool 不稳定，统一按 str
            elif isinstance(v, int):
                props_schema[k] = "int"
            elif isinstance(v, float):
                props_schema[k] = "float"
            else:
                props_schema[k] = "str"
    if geom_type is None:
        raise ValueError("无法从转换结果推导几何类型")
    schema = {
        "geometry": geom_type,
        "properties": props_schema or {"fid": "int"},
    }
    return schema, len(props_schema)


def _fiona_records(feats: list[dict], schema_props: dict) -> list[dict]:
    """把 GeoJSON Feature 列表转成 fiona write 记录（含简化属性 + fid）。"""
    records = []
    for i, feat in enumerate(feats):
        props, _ = _scalar_props(feat.get("properties") or {})
        row = dict(props)
        if not schema_props:
            row = {"fid": i}
        else:
            # 补齐缺失属性键，避免 fiona 报缺字段
            for k in schema_props:
                row.setdefault(k, None)
        records.append({
            "type": "Feature",
            "id": str(i),
            "geometry": feat.get("geometry"),
            "properties": row,
        })
    return records


def export_geojson(output_data: bytes, *_args, **_kw) -> bytes:
    """GeoJSON：直接返回（调用方已负责 CRS 声明/纠正）。"""
    return output_data


def export_shapefile_zip(
    output_data: bytes, wkt: str | None, stem: str,
) -> bytes:
    """用 fiona 写 Shapefile(内存 .shp/.shx/.dbf/.prj/.cpg) 并打包为 zip。

    wkt: 目标坐标系 WKT；为空时 fiona 不写 .prj（默认 WGS84 语义）。
    stem: 主文件名前缀（会做文件名清洗）。
    """
    import fiona

    feats = _iter_features(output_data)
    schema, nprops = _build_schema(feats)
    records = _fiona_records(feats, schema.get("properties") or {})
    base = _safe_stem(stem)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # fiona 需要真实文件名以推断扩展名 → 写临时文件再读回打包
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            shp_path = os.path.join(td, base + ".shp")
            kwargs = {
                "driver": "ESRI Shapefile",
                "schema": schema,
                # 用 UTF-8 编码写 .dbf/.cpg，避免中文属性在 iso-8859-1 下变 '?'
                "encoding": "UTF-8",
            }
            if wkt:
                kwargs["crs_wkt"] = wkt
            with fiona.open(shp_path, "w", **kwargs) as dst:
                dst.writerecords(records)
            for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
                p = os.path.join(td, base + ext)
                if os.path.exists(p):
                    zf.writestr(base + ext, open(p, "rb").read())
    return buf.getvalue()


def export_gpkg(output_data: bytes, wkt: str | None, stem: str) -> bytes:
    """用 fiona 写 GeoPackage(.gpkg) 单文件。GPKG 内嵌 CRS 定义，兼容自定义投影。"""
    import fiona
    import tempfile, os

    feats = _iter_features(output_data)
    schema, _ = _build_schema(feats)
    records = _fiona_records(feats, schema.get("properties") or {})
    base = _safe_stem(stem)

    with tempfile.TemporaryDirectory() as td:
        gpkg_path = os.path.join(td, base + ".gpkg")
        kwargs = {"driver": "GPKG", "schema": schema}
        if wkt:
            kwargs["crs_wkt"] = wkt
        with fiona.open(gpkg_path, "w", **kwargs) as dst:
            dst.writerecords(records)
        with open(gpkg_path, "rb") as f:
            return f.read()


def _safe_stem(name: str) -> str:
    """清洗为合法文件名前缀（去扩展名 + 非法字符 + 控制字符，限定长度）。"""
    stem = Path(name).stem
    bad = ['<', '>', ':', '"', '/', '\\', '|', '?', '*', '\0', '\n', '\r']
    for b in bad:
        stem = stem.replace(b, "_")
    stem = stem.strip().strip(".")
    # 仅保留可打印 ASCII + 常见 CJK/BOM 安全字符，避免 dbf/文件名编码问题
    out = []
    for ch in stem:
        if 32 <= ord(ch) < 127 or 0x4E00 <= ord(ch) <= 0x9FFF:
            out.append(ch)
    stem = "".join(out) or "transform_result"
    return stem[:96]
