"""MDB (ESRI Personal Geodatabase) 处理器。

读取 .mdb 文件中的空间表和属性表，提取为 GeoJSON features。

设计说明：
- MDB 是 ESRI Personal Geodatabase 格式（.mdb），基于 Microsoft Access。
- 使用 pyodbc + Microsoft Access Driver (ODBC) 连接读取。
- 空间数据存储在 'Shape' / 'Geom' / 'Geometry' 列中（WKB 格式）。
- 每个空间表提取为一组 GeoJSON features，用于后续入库 PostGIS。
"""

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def extract_mdb_features(mdb_path: str) -> list[dict[str, Any]]:
    """从 MDB 文件中提取所有空间表的要素。

    Args:
        mdb_path: MDB 文件路径

    Returns:
        [{"table_name": str, "geometry_type": str, "features": [...], "fields": [...]}]
    """
    import pyodbc

    results = []

    try:
        conn_str = f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={mdb_path};"
        conn = pyodbc.connect(conn_str)
        cursor = conn.cursor()

        tables = [row.table_name for row in cursor.tables(tableType='TABLE')]
        logger.info(f"Found {len(tables)} tables in MDB: {tables}")

        for table_name in tables:
            if table_name.startswith('MSys'):
                continue

            try:
                cursor.execute(f"SELECT * FROM [{table_name}]")
                columns = [desc[0] for desc in cursor.description]

                has_shape = any(col.lower() in ('shape', 'geom', 'geometry') for col in columns)
                if not has_shape:
                    logger.debug(f"Table {table_name} has no geometry column, skipping")
                    continue

                rows = cursor.fetchall()
                features = []

                for row in rows:
                    row_dict = dict(zip(columns, row))

                    shape_data = None
                    for col in columns:
                        if col.lower() in ('shape', 'geom', 'geometry'):
                            shape_data = row_dict[col]
                            break

                    if shape_data is None:
                        continue

                    geometry = _convert_shape_to_geojson(shape_data)
                    if geometry is None:
                        continue

                    properties = {k: v for k, v in row_dict.items()
                                 if k.lower() not in ('shape', 'geom', 'geometry')}

                    features.append({
                        "type": "Feature",
                        "geometry": geometry,
                        "properties": properties
                    })

                if features:
                    geometry_type = _detect_geometry_type(features)

                    results.append({
                        "table_name": table_name,
                        "geometry_type": geometry_type,
                        "features": features,
                        "fields": columns
                    })
                    logger.info(f"Extracted {len(features)} features from table {table_name}")

            except Exception as e:
                logger.warning(f"Failed to extract table {table_name}: {e}")
                continue

        conn.close()

    except pyodbc.Error as e:
        logger.error(f"Failed to connect to MDB: {e}")
        raise

    return results


def extract_mdb_to_stored_files(
    content: bytes,
    filename: str,
    api_key_id: str,
    max_bytes: int
    ) -> list[dict[str, Any]]:
    """将 MDB 转换为 StoredFile 字典列表（每个空间表一个）。

    Args:
        content: MDB 文件二进制内容
        filename: 原始文件名
        api_key_id: API Key ID
        max_bytes: 最大文件大小限制

    Returns:
        [{"stored_file": dict, "features": list}]
        stored_file 字典包含 StoredFile 构造所需的全部字段
    """
    import hashlib
    import tempfile
    import uuid
    from pathlib import Path

    with tempfile.NamedTemporaryFile(suffix='.mdb', delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        tables = extract_mdb_features(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    results = []
    for table_data in tables:
        table_name = table_data["table_name"]
        features = table_data["features"]
        geometry_type = table_data.get("geometry_type", "Unknown")
        fields = table_data.get("fields", [])

        geojson_dict = {
            "type": "FeatureCollection",
            "features": features
        }
        geojson_bytes = json.dumps(geojson_dict, ensure_ascii=False).encode('utf-8')

        if len(geojson_bytes) > max_bytes:
            logger.warning(f"Table {table_name} GeoJSON ({len(geojson_bytes)} bytes) exceeds limit ({max_bytes})")
            continue

        # 计算 file_hash 用于去重
        file_hash = hashlib.sha256(geojson_bytes).hexdigest()

        # 返回字典而非 StoredFile 对象，让调用方构造
        stored_file_dict = {
            "id": str(uuid.uuid4()),
            "api_key_id": api_key_id,
            "original_name": f"{filename}/{table_name}.geojson",
            "content_type": "application/geo+json",
            "file_size": len(geojson_bytes),
            "file_data": geojson_bytes,
            "file_hash": file_hash,
            "source_archive": filename,
            "is_archive": False,
            "data_type": "spatial",
            "geometry_type": geometry_type,
            "file_format": "GeoJSON",
            "field_schema": {"fields": [{"name": f, "type": "string"} for f in fields]},
        }
        results.append({"stored_file": stored_file_dict, "features": features})

    return results


def _convert_shape_to_geojson(shape_data: Any) -> dict | None:
    """将 Shape 列数据转换为 GeoJSON geometry。

    Args:
        shape_data: Shape 列数据（WKB bytes, WKT string, or Shapely geometry object）

    Returns:
        GeoJSON geometry dict or None
    """
    try:
        import shapely

        if isinstance(shape_data, bytes):
            from shapely import wkb
            geom = wkb.loads(shape_data)
        elif isinstance(shape_data, str):
            from shapely import wkt
            geom = wkt.loads(shape_data)
        else:
            from shapely import wkb
            geom = wkb.loads(bytes(shape_data))

        return json.loads(shapely.to_geojson(geom))
    except Exception as e:
        logger.debug(f"Failed to convert shape data: {e}")
        return None


def _detect_geometry_type(features: list[dict]) -> str:
    """检测几何类型。

    Args:
        features: GeoJSON Feature 列表

    Returns:
        几何类型字符串
    """
    from collections import Counter

    type_counter = Counter()
    for feature in features:
        geom = feature.get("geometry", {})
        geom_type = geom.get("type", "Unknown")
        type_counter[geom_type] += 1

    if not type_counter:
        return "Unknown"

    return type_counter.most_common(1)[0][0]
