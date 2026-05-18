"""格式检测服务 — Magic Bytes + 扩展名 + chardet 编码检测 + schema 解析。"""

import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import chardet


@dataclass
class FieldSchema:
    name: str
    field_type: str       # "string" | "integer" | "float" | "date" | "geometry"
    nullable: bool = True


@dataclass
class FormatResult:
    format_name: str
    encoding: str
    crs_info: Optional[str] = None
    confidence: float = 1.0
    magic_bytes: Optional[str] = None
    attribute_schema: list[FieldSchema] = field(default_factory=list)
    feature_count: Optional[int] = None
    bbox: Optional[tuple[float, float, float, float]] = None


# ── Magic Bytes / Header Signatures ──────────────────────────────────────────

MAGIC_PATTERNS: dict[str, tuple[Optional[bytes], Optional[str]]] = {
    # format: (header_bytes_or_offset_encoding, text_pattern_utf8)
    "SHP":     (b"\x00\x00\x27\x0a", None),       # SHP starts with file code 9994 big-endian
    "TIFF_LE": (b"II\x2a\x00", None),              # Little-endian TIFF
    "TIFF_BE": (b"MM\x00\x2a", None),              # Big-endian TIFF
    "DWG":     (None, None),                        # DWG: check version bytes AC10xx
    "DXF":     (None, "  0\nSECTION"),              # DXF text header
    "GeoJSON": (None, '{"type"'),                   # GeoJSON starts with {"type"
    "KML":     (None, '<?xml'),                     # KML is XML-based
    "GML":     (None, '<gml:'),                     # GML namespace
    "GPKG":    (b"SQLite format 3\x00", None),      # GeoPackage is SQLite
}

EXTENSION_MAP: dict[str, str] = {
    '.shp': 'SHP', '.shx': 'SHP', '.dbf': 'SHP',
    '.geojson': 'GeoJSON', '.json': 'GeoJSON',
    '.kml': 'KML', '.kmz': 'KMZ',
    '.gml': 'GML',
    '.dxf': 'DXF', '.dwg': 'DWG', '.dgn': 'DGN',
    '.tab': 'TAB', '.mif': 'TAB',
    '.gpkg': 'GPKG',
    '.tif': 'TIFF', '.tiff': 'TIFF', '.geotiff': 'TIFF',
    '.csv': 'CSV', '.xlsx': 'XLSX', '.xls': 'XLSX',
}


def detect_format(file_path: str) -> FormatResult:
    """检测矢量文件格式，返回完整的 FormatResult。"""
    if not os.path.exists(file_path):
        return FormatResult(format_name="Unknown", encoding="UTF-8", confidence=0.0)

    ext = Path(file_path).suffix.lower()
    ext_format = EXTENSION_MAP.get(ext, "Unknown")

    header = _read_header_bytes(file_path, 4096)
    magic_format = _detect_by_magic(header)

    encoding = _detect_encoding(file_path)
    crs_info = _extract_crs(file_path, magic_format or ext_format)
    schema, feature_count = _parse_schema(file_path, magic_format or ext_format)

    # 置信度计算
    confidence = 1.0
    if magic_format and ext_format and magic_format != ext_format:
        confidence = 0.85  # 扩展名与 magic bytes 不一致
    elif magic_format:
        confidence = 0.95
    elif ext_format != "Unknown":
        confidence = 0.6
    else:
        confidence = 0.1

    fmt = magic_format or ext_format
    magic_hex = header[:4].hex() if header else None

    return FormatResult(
        format_name=fmt,
        encoding=encoding,
        crs_info=crs_info,
        confidence=confidence,
        magic_bytes=magic_hex,
        attribute_schema=schema,
        feature_count=feature_count,
    )


def _read_header_bytes(file_path: str, size: int = 4096) -> bytes:
    try:
        with open(file_path, 'rb') as f:
            return f.read(size)
    except Exception:
        return b""


def _detect_by_magic(header: bytes) -> Optional[str]:
    if len(header) < 4:
        return None

    # SHP: file code 9994 (0x0000270A) at byte 0-3 (big-endian)
    code = struct.unpack('>i', header[0:4])[0]
    if code in (9994,):
        return "SHP"
    if code == 9993:
        return "SHP"  # .shx index file

    # DWG: "AC" + version at byte 0-5
    dwg_magic = header[0:6]
    if dwg_magic[:2] == b"AC" and dwg_magic[2:].isdigit():
        return "DWG"

    # TIFF
    if header[:4] in (b"II\x2a\x00", b"MM\x00\x2a"):
        return "TIFF"

    # GeoPackage (SQLite)
    if header[:16] == b"SQLite format 3\x00":
        return "GPKG"

    # Text-based detection
    text_start = header[:200].decode('utf-8', errors='replace')

    if text_start.startswith('{"type"'):
        return "GeoJSON"

    if '<?xml' in text_start[:100]:
        lower = text_start.lower()
        if '<kml' in lower:
            return "KML"
        if '<gml:' in lower:
            return "GML"

    if '  0\nSECTION' in text_start:
        return "DXF"

    return None


def _detect_encoding(file_path: str) -> str:
    """使用 chardet 检测文件编码。"""
    try:
        with open(file_path, 'rb') as f:
            raw = f.read(65536)
        result = chardet.detect(raw)
        return result['encoding'] or 'UTF-8'
    except Exception:
        return 'UTF-8'


def _extract_crs(file_path: str, fmt: str) -> Optional[str]:
    """根据格式提取 CRS 信息。"""
    p = Path(file_path)

    if fmt == 'SHP':
        prj_path = p.with_suffix('.prj')
        if prj_path.exists():
            try:
                return prj_path.read_text(encoding='utf-8').strip()
            except Exception:
                pass

    elif fmt == 'GeoJSON':
        try:
            with open(file_path, encoding='utf-8') as f:
                data = json.load(f)
            crs = data.get('crs', {})
            props = crs.get('properties', {})
            return props.get('name') or str(crs) if crs else None
        except Exception:
            pass

    elif fmt == 'KML':
        try:
            text = Path(file_path).read_text(encoding='utf-8', errors='replace')
            import re
            m = re.search(r'<kml[^>]*>', text[:500])
            return "WGS84 (KML default)" if m else None
        except Exception:
            pass

    return None


def _parse_schema(file_path: str, fmt: str) -> tuple[list[FieldSchema], Optional[int]]:
    """解析属性字段 schema 和要素数量。"""
    try:
        if fmt == 'GeoJSON':
            return _parse_geojson_schema(file_path)
        elif fmt == 'SHP':
            return _parse_shapefile_schema(file_path)
        elif fmt == 'KML':
            return _parse_kml_schema(file_path)
    except Exception:
        pass
    return [], None


def _parse_geojson_schema(file_path: str) -> tuple[list[FieldSchema], Optional[int]]:
    with open(file_path, encoding='utf-8') as f:
        data = json.load(f)

    features = data.get('features', [])
    feature_count = len(features)
    schema = []

    if features and 'properties' in features[0]:
        props = features[0]['properties'] or {}
        for key, val in props.items():
            ft = _infer_type(val)
            schema.append(FieldSchema(name=key, field_type=ft))

    return schema, feature_count


def _parse_shapefile_schema(file_path: str) -> tuple[list[FieldSchema], Optional[int]]:
    """读取 .dbf 文件头获取字段定义。"""
    p = Path(file_path)
    dbf_path = p.with_suffix('.dbf')
    if not dbf_path.exists():
        return [], None

    try:
        with open(dbf_path, 'rb') as f:
            header = f.read(32)
            if len(header) < 32:
                return [], None

            header_len = struct.unpack('<H', header[8:10])[0]
            num_bytes = struct.unpack('<H', header[10:12])[0]
            record_count = struct.unpack('<I', header[4:8])[0]

            f.seek(32)
            schema = []
            while f.tell() < header_len - 1:
                field_desc = f.read(32)
                if field_desc[0] == 0x0D or field_desc[0] == 0:
                    break
                name = field_desc[:11].split(b'\x00')[0].decode('ascii', errors='replace').strip()
                field_type_char = chr(field_desc[11])
                if name:
                    schema.append(FieldSchema(name=name, field_type=_dbf_type(field_type_char)))
            return schema, record_count
    except Exception:
        return [], None


def _parse_kml_schema(file_path: str) -> tuple[list[FieldSchema], Optional[int]]:
    """从 KML 的 ExtendedData/Schema 提取字段结构。"""
    try:
        text = Path(file_path).read_text(encoding='utf-8', errors='replace')
        import re
        # 从 Schema 定义中提取字段名
        simple_fields = re.findall(r'name="(\w+)"\s+type="(\w+)"', text[:10000])
        # 从第一个 Placemark 的 SimpleData 中提取
        simple_data = re.findall(r'<SimpleData name="(\w+)">', text[:20000])
        seen = set()
        schema = []
        for name in simple_data:
            if name not in seen:
                seen.add(name)
                schema.append(FieldSchema(name=name, field_type="string"))
        if not schema:
            for name, ftype in simple_fields:
                if name not in seen:
                    seen.add(name)
                    schema.append(FieldSchema(name=name, field_type=_kml_type(ftype)))
        # 粗略统计 Placemark 数量
        pm_count = len(re.findall(r'<Placemark>', text))
        return schema, pm_count if pm_count > 0 else None
    except Exception:
        return [], None


def _infer_type(val) -> str:
    if isinstance(val, bool):
        return "string"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "float"
    return "string"


def _dbf_type(c: str) -> str:
    return {
        'C': 'string', 'N': 'float', 'F': 'float',
        'I': 'integer', 'L': 'string', 'D': 'date',
        'T': 'date', 'M': 'string', 'G': 'string',
        'B': 'string',
    }.get(c, 'string')


def _kml_type(t: str) -> str:
    return {
        'string': 'string', 'int': 'integer', 'integer': 'integer',
        'float': 'float', 'double': 'float', 'bool': 'string',
    }.get(t.lower(), 'string')
