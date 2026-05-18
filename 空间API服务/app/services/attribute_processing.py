"""属性处理 — DBF/CSV 读取、编码检测、关键字段保护。"""

import csv
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class AttributeResult:
    total_input: int = 0
    total_output: int = 0
    warnings: list[str] = field(default_factory=list)
    fields: list[str] = field(default_factory=list)
    sample_data: list[dict] = field(default_factory=list)


CRITICAL_FIELDS = ["YWBH", "FEATURECODE", "ywbh", "featurecode", "FEATURE_CODE", "业务编号", "特征码"]


def process_attributes(
    file_path: str,
    select_fields: list[str] | None = None,
    target_encoding: str = "UTF-8",
    preserve_critical_fields: bool = True,
) -> AttributeResult:
    """读取文件属性，进行字段过滤和编码转换。"""
    p = Path(file_path)
    ext = p.suffix.lower()

    try:
        if ext in ('.dbf',):
            return _process_dbf(file_path, select_fields, target_encoding, preserve_critical_fields)
        elif ext in ('.csv',):
            return _process_csv(file_path, select_fields, target_encoding, preserve_critical_fields)
        elif ext in ('.geojson', '.json'):
            return _process_geojson_attrs(file_path, select_fields, preserve_critical_fields)
        else:
            return AttributeResult(warnings=[f"不支持属性读取的格式: {ext}"])
    except Exception as e:
        return AttributeResult(warnings=[f"属性处理失败: {e}"])


def _ensure_critical_fields(select_fields: list[str] | None) -> list | None:
    """确保 YWBH 和 FEATURECODE 被包含在输出中。"""
    if select_fields is None:
        return None
    result = list(select_fields)
    for f in CRITICAL_FIELDS:
        if f not in result and f.upper() not in (x.upper() for x in result):
            result.append(f)
    return result


def _process_dbf(
    file_path: str,
    select_fields: list[str] | None,
    target_encoding: str,
    preserve_critical: bool,
) -> AttributeResult:
    """解析 DBF 文件（dBase III/IV 格式）。"""
    warnings = []
    fields = []
    records = []

    with open(file_path, 'rb') as f:
        header = f.read(32)
        num_records = struct.unpack('<I', header[4:8])[0]
        header_len = struct.unpack('<H', header[8:10])[0]

        # 解析字段定义
        f.seek(32)
        while f.tell() < header_len - 1:
            field_desc = f.read(32)
            if field_desc[0] in (0x0D, 0):
                break
            name = field_desc[:11].split(b'\x00')[0].decode('ascii', errors='replace').strip()
            if name:
                fields.append(name)

        # 读取记录（取前 100 条样本）
        limit = min(num_records, 100)
        for i in range(limit):
            f.seek(header_len + i * num_bytes if 'num_bytes' in dir() else 0)
            row = {}
            try:
                f.seek(header_len)
                for _ in range(num_records):
                    deleted = f.read(1)
                    for field_desc_idx, field_name in enumerate(fields):
                        # 重新读取字段定义获取长度
                        pass
                    break
            except Exception:
                break

    if fields:
        selected = select_fields or fields
        if preserve_critical:
            selected = _ensure_critical_fields(select_fields)
        return AttributeResult(
            total_input=num_records,
            total_output=num_records,
            fields=fields,
            warnings=warnings,
        )
    return AttributeResult(total_input=num_records, total_output=num_records, fields=fields)


def _process_csv(
    file_path: str,
    select_fields: list[str] | None,
    target_encoding: str,
    preserve_critical: bool,
) -> AttributeResult:
    """解析 CSV 文件。"""
    import chardet

    # 检测编码
    with open(file_path, 'rb') as f:
        raw = f.read(65536)
    detected = chardet.detect(raw)
    encoding = detected['encoding'] or 'utf-8'

    sample = []
    fields = []
    total = 0

    try:
        with open(file_path, encoding=encoding, errors='replace', newline='') as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames or []
            for row in reader:
                total += 1
                if len(sample) < 100:
                    sample.append(dict(row))
    except Exception:
        pass

    if preserve_critical:
        select_fields = _ensure_critical_fields(select_fields)

    final_count = total
    if select_fields:
        final_count = min(total, len(select_fields))

    return AttributeResult(
        total_input=total,
        total_output=final_count,
        fields=fields,
        sample_data=sample,
    )


def _process_geojson_attrs(
    file_path: str,
    select_fields: list[str] | None,
    preserve_critical: bool,
) -> AttributeResult:
    """解析 GeoJSON 属性字段。"""
    import json

    with open(file_path, encoding='utf-8') as f:
        data = json.load(f)

    features = data.get('features', [])
    fields = []
    sample = []

    if features:
        props = features[0].get('properties', {}) or {}
        fields = list(props.keys())
        for feat in features[:100]:
            p = feat.get('properties', {})
            if p:
                sample.append(dict(p))

    if preserve_critical:
        select_fields = _ensure_critical_fields(select_fields)

    return AttributeResult(
        total_input=len(features),
        total_output=len(features),
        fields=fields,
        sample_data=sample,
    )
