"""数据标准 v2 — 多格式导入/导出/模板 + 自动建表。"""

import csv
import io
import json
import logging
import os
import tempfile
import urllib.parse
import uuid as _uuid
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.session import get_db
from app.core.deps import authenticated
from app.models.api_key import ApiKey
from app.models.data_standard import DataStandard
from app.models.standard_layer_group import StandardLayerGroup
from app.models.standard_table import StandardTable
from app.models.standard_field import StandardField
from app.models.standard_dictionary import StandardDictionary
from app.models.dictionary_item import DictionaryItem
from app.models.standard_layer_group_table_link import StandardLayerGroupTableLink

from app.schemas.data_standard_v2 import ImportResult

from . import _common as C
from .versions import (
    _build_standard_snapshot, _get_previous_version, _compute_diff,
    _restore_from_snapshot,
)

router = APIRouter()
logger = logging.getLogger("vcs")

VALID_IMPORT_MODES = ("create", "update", "upsert")


# ══════════════════════════════════════════════════════════════════════════════
# 导入公共逻辑
# ══════════════════════════════════════════════════════════════════════════════

async def _resolve_import_target(
    db: AsyncSession, api_key: ApiKey, mode: str,
    code: str | None, name: str | None,
) -> DataStandard | None:
    """按 mode 解析导入目标标准。"""
    if mode not in VALID_IMPORT_MODES:
        raise HTTPException(400, f"mode 必须是 {'/'.join(VALID_IMPORT_MODES)} 之一")

    if mode == "create":
        return None

    base_q = select(DataStandard).where(api_key.scope_clause(DataStandard))
    target: DataStandard | None = None
    if code:
        r = await db.execute(base_q.where(DataStandard.code == code))
        target = r.scalar_one_or_none()
    if target is None and name:
        r = await db.execute(base_q.where(DataStandard.name == name))
        target = r.scalar_one_or_none()

    if mode == "update" and target is None:
        raise HTTPException(
            404,
            f"未找到可更新的标准（标准编码={code or '无'}，标准名称={name or '无'}）",
        )
    return target


async def _import_version_snapshot(
    db: AsyncSession, api_key: ApiKey, target: DataStandard,
    change_log: str, extra_diff: dict | None = None,
) -> int:
    """导入更新后：构建新快照 → 对比旧版本 → 写入 StandardVersion → 版本号 +1。"""
    from app.models.source_data import StandardVersion

    snapshot = await _build_standard_snapshot(db, target.id)
    prev = await _get_previous_version(db, target.id)
    diff = _compute_diff(prev.get("snapshot_data", {}) if prev else {}, snapshot)
    if extra_diff:
        diff = {k: {**diff.get(k, {}), **extra_diff.get(k, {})} for k in ("added", "removed", "modified")}

    version = StandardVersion(
        id=str(_uuid.uuid4()),
        standard_id=target.id,
        api_key_id=api_key.owner_id,
        version_number=target.version,
        version_label=f"v{target.version}",
        snapshot_data=snapshot,
        diff_data=diff,
        change_log=change_log,
    )
    db.add(version)
    target.version += 1
    return target.version


# ══════════════════════════════════════════════════════════════════════════════
# JSON 导入
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/import/json",
    response_model=ImportResult,
    status_code=201,
    summary="JSON 格式导入数据标准",
)
async def import_standard_json(
    body: dict,
    mode: str = Query("create", description="导入模式: create/update/upsert"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 JSON 数据导入数据标准。"""
    warnings = []

    code = (body.get("code") or None) and str(body.get("code")).strip() or None
    name = body.get("name", "未命名标准") or "未命名标准"
    category = body.get("category", "custom")
    description = body.get("description")

    target = await _resolve_import_target(db, api_key, mode, code, name)
    is_update = target is not None

    if is_update:
        std = target
        std.code = code if code is not None else std.code
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        await C._delete_standard_children(db, std.id)
        tables_count, fields_count, dicts_count = await _create_json_children(db, std.id, body, warnings, api_key.owner_id)
        await db.flush()
        version = await _import_version_snapshot(db, api_key, std, f"JSON 导入更新（{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            layer_groups_count=tables_count, tables_count=tables_count,
            fields_count=fields_count, dictionaries_count=dicts_count,
            warnings=warnings,
            message=f"更新成功：{tables_count} 个表，{fields_count} 个字段，{dicts_count} 个字典（版本 v{version}）",
        )

    std = DataStandard(
        id=str(_uuid.uuid4()),
        api_key_id=api_key.id,
        code=code,
        name=name,
        description=description,
        category=category,
    )
    db.add(std)

    try:
        tables_count, fields_count, dicts_count = await _create_json_children(db, std.id, body, warnings, api_key.owner_id)
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, f"标准名称 '{name}' 已存在（或标准编码 '{code}' 已被使用），导入失败")
    return ImportResult(
        standard_id=std.id, name=std.name, mode=mode, updated=False, version=None,
        layer_groups_count=tables_count, tables_count=tables_count,
        fields_count=fields_count, dictionaries_count=dicts_count,
        warnings=warnings,
        message=f"导入成功：{tables_count} 个表，{fields_count} 个字段，{dicts_count} 个字典",
    )


async def _create_json_children(
    db, standard_id: str, body: dict, warnings: list[str], api_key_id: str | None = None,
) -> tuple[int, int, int]:
    """在指定标准下按 JSON 结构创建层组/表/字段/字典。"""
    tables_count = 0
    fields_count = 0

    for lg_data in body.get("layer_groups", []):
        layer = await _create_layer_from_json(db, standard_id, lg_data, None)
        tables_count += _count_tables(lg_data)
        fields_count += _count_fields(lg_data)

    dicts_count = 0
    for d_data in body.get("dictionaries", []):
        dict_obj = StandardDictionary(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            api_key_id=api_key_id,
            dict_name=d_data.get("dict_name", "未命名字典"),
            dict_code=d_data.get("dict_code"),
            description=d_data.get("description"),
            scope=d_data.get("scope", "standard"),
        )
        db.add(dict_obj)

        for item_data in d_data.get("items", []):
            item = DictionaryItem(
                id=str(_uuid.uuid4()),
                dict_id=dict_obj.id,
                item_code=item_data.get("item_code", ""),
                item_name=item_data.get("item_name", ""),
                parent_code=item_data.get("parent_code"),
            )
            db.add(item)
        dicts_count += 1

    return tables_count, fields_count, dicts_count


async def _create_layer_from_json(
    db: AsyncSession, standard_id: str,
    lg_data: dict, parent_id: str | None
) -> StandardLayerGroup:
    """从 JSON 数据创建层组（递归）。"""
    layer = StandardLayerGroup(
        id=str(_uuid.uuid4()),
        standard_id=standard_id,
        parent_id=parent_id,
        group_name=lg_data.get("group_name", "未命名层组"),
        group_code=lg_data.get("group_code"),
        description=lg_data.get("description"),
    )
    db.add(layer)

    for t_data in lg_data.get("tables", []):
        table = StandardTable(
            id=str(_uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=t_data.get("table_name", "未命名表"),
            table_code=t_data.get("table_code"),
            table_type=t_data.get("table_type", "spatial"),
            geometry_type=t_data.get("geometry_type"),
        )
        db.add(table)
        db.add(C._primary_table_link(table))

        for f_data in t_data.get("fields", []):
            field = StandardField(
                id=str(_uuid.uuid4()),
                table_id=table.id,
                standard_id=standard_id,
                field_name=f_data.get("field_name", ""),
                field_alias=f_data.get("field_alias"),
                data_type=f_data.get("data_type", "string"),
                length=f_data.get("length"),
                precision=f_data.get("precision"),
                nullable=f_data.get("nullable", True),
                is_primary_key=f_data.get("is_primary_key", False),
                is_required=f_data.get("is_required", False),
            )
            db.add(field)

    for child_data in lg_data.get("children", []):
        await _create_layer_from_json(db, standard_id, child_data, layer.id)

    return layer


def _count_tables(lg_data: dict) -> int:
    """统计层组中的表数量。"""
    count = len(lg_data.get("tables", []))
    for child in lg_data.get("children", []):
        count += _count_tables(child)
    return count


def _count_fields(lg_data: dict) -> int:
    """统计层组中的字段数量。"""
    count = sum(len(t.get("fields", [])) for t in lg_data.get("tables", []))
    for child in lg_data.get("children", []):
        count += _count_fields(child)
    return count


# ══════════════════════════════════════════════════════════════════════════════
# Excel 导入
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/import/excel",
    response_model=ImportResult,
    status_code=201,
    summary="Excel 格式导入数据标准",
)
async def import_standard_excel(
    file: UploadFile = File(...),
    name: str = Form(...),
    description: str = Form(None),
    category: str = Form("custom"),
    mode: str = Form("create", description="导入模式: create/update/upsert"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 Excel 文件导入数据标准。"""
    if mode not in VALID_IMPORT_MODES:
        raise HTTPException(400, f"mode 必须是 {'/'.join(VALID_IMPORT_MODES)} 之一")
    if not file.filename or not file.filename.lower().endswith(('.xlsx', '.xls')):
        raise HTTPException(400, "请上传 .xlsx 或 .xls 文件")
    if file.filename.lower().endswith('.xls'):
        raise HTTPException(
            400,
            "旧版 .xls 格式暂不支持（解析器基于 openpyxl，仅支持 .xlsx），请在 Excel 中另存为 .xlsx 后重试",
        )

    content = await file.read()

    from app.services.data_standard_parser import (
        parse_standard_excel,
        parse_standard_excel_v2,
    )

    with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        v2_result = parse_standard_excel_v2(tmp_path)
        if v2_result.recognized:
            return await _import_from_v2(
                db, api_key, mode, name, description, category,
                file.filename, v2_result,
            )
        result = parse_standard_excel(tmp_path)
    finally:
        os.unlink(tmp_path)

    if not result.sheets:
        raise HTTPException(400, "Excel 文件中没有找到有效的工作表")

    # 旧扁平结构
    target = await _resolve_import_target(db, api_key, mode, None, name)
    is_update = target is not None

    if is_update:
        std = target
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        std.file_name = file.filename
        await C._delete_standard_children(db, std.id)
        tables_count, fields_count = await _create_flat_children(db, std.id, result.sheets)
        await db.flush()
        version = await _import_version_snapshot(db, api_key, std, f"Excel 导入更新（旧扁平结构，{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            layer_groups_count=len(result.sheets), tables_count=tables_count,
            fields_count=fields_count, warnings=result.warnings,
            message=f"更新成功：{tables_count} 个工作表，{fields_count} 个字段（版本 v{version}）",
        )

    std = DataStandard(
        id=str(_uuid.uuid4()),
        api_key_id=api_key.id,
        name=name,
        description=description,
        category=category,
        file_name=file.filename,
    )
    db.add(std)

    try:
        tables_count, fields_count = await _create_flat_children(db, std.id, result.sheets)
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, f"标准名称 '{name}' 已存在，导入失败")

    return ImportResult(
        standard_id=std.id,
        name=std.name,
        mode=mode,
        layer_groups_count=len(result.sheets),
        tables_count=tables_count,
        fields_count=fields_count,
        warnings=result.warnings,
        message=f"导入成功：{tables_count} 个工作表，{fields_count} 个字段",
    )


async def _create_flat_children(db, standard_id: str, sheets) -> tuple[int, int]:
    """旧扁平结构：为每个 Sheet 创建层组 + 表 + 字段。"""
    tables_count = 0
    fields_count = 0

    for sheet in sheets:
        layer = StandardLayerGroup(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            group_name=sheet.sheet_name,
            ordering=tables_count,
        )
        db.add(layer)

        table = StandardTable(
            id=str(_uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=sheet.sheet_name,
            table_type="attribute",
        )
        db.add(table)
        db.add(C._primary_table_link(table))

        for field_def in sheet.fields:
            field = StandardField(
                id=str(_uuid.uuid4()),
                table_id=table.id,
                standard_id=standard_id,
                field_name=field_def.field_name,
                data_type=field_def.field_type or "string",
                length=field_def.length,
                nullable=field_def.nullable if field_def.nullable is not None else True,
                description=field_def.description,
            )
            db.add(field)
            fields_count += 1

        tables_count += 1

    return tables_count, fields_count


async def _import_from_v2(db, api_key, mode, name, description, category, filename, v2_result):
    """按 v2 四 Sheet 模板导入。"""
    from app.services.data_standard_parser import V2GroupDef

    code = (v2_result.code or None) and str(v2_result.code).strip() or None
    import_name = name or v2_result.name or "未命名标准"

    target = await _resolve_import_target(db, api_key, mode, code, import_name)
    is_update = target is not None

    if is_update:
        std = target
        std.code = code if code is not None else std.code
        std.name = import_name
        std.description = description or v2_result.description or std.description
        std.category = category if category != "custom" else (v2_result.category or std.category)
        std.file_name = filename
        await C._delete_standard_children(db, std.id)
        counts = await _create_v2_children(db, std.id, v2_result, api_key.owner_id)
        await db.flush()
        version = await _import_version_snapshot(db, api_key, std, f"Excel 导入更新（{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            layer_groups_count=counts["groups"], tables_count=counts["tables"],
            fields_count=counts["fields"], dictionaries_count=counts["dicts"],
            warnings=v2_result.warnings,
            message=(
                f"更新成功：{counts['groups']} 个层组，{counts['tables']} 个表，"
                f"{counts['fields']} 个字段，{counts['dicts']} 个字典，{counts['items']} 个字典项（版本 v{version}）"
            ),
        )

    std = DataStandard(
        id=str(_uuid.uuid4()),
        api_key_id=api_key.id,
        code=code,
        name=import_name,
        description=description or v2_result.description,
        category=category if category != "custom" else (v2_result.category or "custom"),
        file_name=filename,
    )
    db.add(std)

    try:
        counts = await _create_v2_children(db, std.id, v2_result, api_key.owner_id)
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            409,
            f"标准名称 '{import_name}' 已存在" + (f"（或标准编码 '{code}' 已被使用）" if code else "") + "，导入失败",
        )

    return ImportResult(
        standard_id=std.id, name=std.name, mode=mode,
        layer_groups_count=counts["groups"], tables_count=counts["tables"],
        fields_count=counts["fields"], dictionaries_count=counts["dicts"],
        warnings=v2_result.warnings,
        message=(
            f"导入成功：{counts['groups']} 个层组，{counts['tables']} 个表，"
            f"{counts['fields']} 个字段，{counts['dicts']} 个字典，{counts['items']} 个字典项"
        ),
    )


async def _create_v2_children(db, standard_id: str, v2_result, api_key_id: str | None = None) -> dict:
    """按 v2 解析结果在指定标准下重建层组树/表/字段/字典。"""
    from app.services.data_standard_parser import V2GroupDef

    tables_count = 0
    fields_count = 0

    group_map: dict[str, StandardLayerGroup] = {}
    group_children: dict[str, list[V2GroupDef]] = {}

    for g_def in v2_result.groups:
        group = StandardLayerGroup(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            group_name=g_def.group_name,
            group_code=g_def.group_code or None,
            description=g_def.description,
        )
        db.add(group)
        group_map[g_def.group_code] = group
        if g_def.parent_code:
            group_children.setdefault(g_def.parent_code, []).append(g_def)

    for code, group in group_map.items():
        for child_def in group_children.get(code, []):
            child = group_map.get(child_def.group_code)
            if child:
                child.parent_id = group.id

    root_groups = [
        g for g_def, g in zip(v2_result.groups, group_map.values())
        if not g_def.parent_code or g_def.parent_code not in group_map
    ]
    for i, g in enumerate(root_groups):
        g.ordering = i

    table_map: dict[str, StandardTable] = {}
    fallback_group: StandardLayerGroup | None = None
    for t_def in v2_result.tables:
        layer = group_map.get(t_def.layer_code)
        if layer is None and fallback_group is None:
            fallback_group = StandardLayerGroup(
                id=str(_uuid.uuid4()),
                standard_id=standard_id,
                group_name="未分组",
                description="导入时层组编码未匹配的表自动归入此组",
            )
            db.add(fallback_group)
            v2_result.warnings.append(
                f"表 '{t_def.table_name}' 的层组编码 '{t_def.layer_code}' 未在「层组定义」中声明，已归入「未分组」"
            )
        table = StandardTable(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            layer_id=(layer or fallback_group).id,
            table_name=t_def.table_name,
            table_code=t_def.table_code or None,
            table_type=t_def.table_type if t_def.table_type in ("spatial", "attribute") else "attribute",
            geometry_type=t_def.geometry_type,
            description=t_def.description,
        )
        db.add(table)
        db.add(C._primary_table_link(table))
        table_map[t_def.table_code] = table
        tables_count += 1

    for f_def in v2_result.fields:
        table = table_map.get(f_def.table_code)
        if not table:
            v2_result.warnings.append(
                f"字段 '{f_def.field_name}' 的表编码 '{f_def.table_code}' 未在「数据表定义」中声明，已跳过"
            )
            continue
        field = StandardField(
            id=str(_uuid.uuid4()),
            table_id=table.id,
            standard_id=standard_id,
            field_name=f_def.field_name,
            field_alias=f_def.field_alias,
            data_type=f_def.data_type,
            length=f_def.length,
            precision=f_def.precision,
            nullable=not f_def.is_required,
            is_required=f_def.is_required,
            is_primary_key=f_def.is_primary_key,
            default_value=f_def.default_value,
            description=f_def.description,
            ordering=f_def.ordering,
        )
        db.add(field)
        fields_count += 1

    dict_count = 0
    item_count = 0
    for d_def in v2_result.dictionaries:
        dict_obj = StandardDictionary(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            api_key_id=api_key_id,
            dict_name=d_def.dict_name or d_def.dict_code or "未命名字典",
            dict_code=d_def.dict_code or None,
            description=d_def.description,
            scope=d_def.scope if d_def.scope in ("standard", "global") else "standard",
        )
        db.add(dict_obj)
        dict_count += 1
        for i, (item_code, item_name) in enumerate(d_def.items):
            db.add(DictionaryItem(
                id=str(_uuid.uuid4()),
                dict_id=dict_obj.id,
                item_code=item_code,
                item_name=item_name or item_code,
                ordering=i,
            ))
            item_count += 1

    return {"groups": len(v2_result.groups), "tables": tables_count,
            "fields": fields_count, "dicts": dict_count, "items": item_count}


# ══════════════════════════════════════════════════════════════════════════════
# CSV 导入
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/import/csv",
    response_model=ImportResult,
    status_code=201,
    summary="CSV 格式导入数据标准",
)
async def import_standard_csv(
    files: list[UploadFile] = File(...),
    name: str = Form(...),
    description: str = Form(None),
    category: str = Form("custom"),
    mode: str = Form("create", description="导入模式: create/update/upsert"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 CSV 文件导入数据标准。"""
    if mode not in VALID_IMPORT_MODES:
        raise HTTPException(400, f"mode 必须是 {'/'.join(VALID_IMPORT_MODES)} 之一")

    target = await _resolve_import_target(db, api_key, mode, None, name)
    is_update = target is not None

    if is_update:
        std = target
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        await C._delete_standard_children(db, std.id)
        tables_count, fields_count, warnings = await _create_csv_children(db, std.id, files)
        await db.flush()
        version = await _import_version_snapshot(db, api_key, std, f"CSV 导入更新（{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            tables_count=tables_count, fields_count=fields_count, warnings=warnings,
            message=f"更新成功：{tables_count} 个表，{fields_count} 个字段（版本 v{version}）",
        )

    std = DataStandard(
        id=str(_uuid.uuid4()),
        api_key_id=api_key.id,
        name=name,
        description=description,
        category=category,
    )
    db.add(std)

    try:
        tables_count, fields_count, warnings = await _create_csv_children(db, std.id, files)
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, f"标准名称 '{name}' 已存在，导入失败")

    return ImportResult(
        standard_id=std.id, name=std.name, mode=mode,
        tables_count=tables_count, fields_count=fields_count, warnings=warnings,
        message=f"导入成功：{tables_count} 个表，{fields_count} 个字段",
    )


async def _create_csv_children(db, standard_id: str, files) -> tuple[int, int, list[str]]:
    """CSV 导入：每个 CSV 文件 → 层组 + 表 + 字段。"""
    tables_count = 0
    fields_count = 0
    warnings = []

    for file in files:
        if not file.filename or not file.filename.endswith('.csv'):
            warnings.append(f"跳过非 CSV 文件: {file.filename}")
            continue

        content = await file.read()
        text = content.decode('utf-8-sig')
        reader = csv.reader(io.StringIO(text))
        rows = list(reader)

        if not rows:
            warnings.append(f"空文件: {file.filename}")
            continue

        table_name = file.filename.replace('.csv', '')
        field_names = rows[0] if rows else []

        layer = StandardLayerGroup(
            id=str(_uuid.uuid4()),
            standard_id=standard_id,
            group_name=f"导入层组 - {table_name}",
            ordering=tables_count,
        )
        db.add(layer)

        table = StandardTable(
            id=str(_uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=table_name,
            table_type="attribute",
        )
        db.add(table)
        db.add(C._primary_table_link(table))

        for idx, field_name in enumerate(field_names):
            field = StandardField(
                id=str(_uuid.uuid4()),
                table_id=table.id,
                standard_id=standard_id,
                field_name=field_name.strip(),
                data_type="string",
                ordering=idx,
            )
            db.add(field)
            fields_count += 1

        tables_count += 1

    return tables_count, fields_count, warnings


# ══════════════════════════════════════════════════════════════════════════════
# 模板下载
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/data-standards-v2/template/json",
    summary="下载 JSON 导入模板",
)
async def download_json_template():
    """下载 JSON 格式的导入模板。"""
    template = {
        "code": "STD_CODE",
        "name": "数据标准模板",
        "category": "custom",
        "description": "这是一个数据标准导入模板",
        "layer_groups": [
            {
                "group_name": "基础地理要素",
                "group_code": "BG",
                "description": "基础地理控制点",
                "tables": [
                    {
                        "table_name": "控制点",
                        "table_code": "CTRL_PT",
                        "table_type": "spatial",
                        "geometry_type": "Point",
                        "fields": [
                            {"field_name": "pt_id", "field_alias": "点号", "data_type": "string", "length": 20, "nullable": False, "is_primary_key": True},
                            {"field_name": "pt_name", "field_alias": "点名", "data_type": "string", "length": 50, "nullable": False},
                            {"field_name": "pt_type", "field_alias": "点类型", "data_type": "string", "length": 10, "nullable": False},
                        ]
                    }
                ],
                "children": []
            }
        ],
        "dictionaries": [
            {
                "dict_name": "控制点类型",
                "dict_code": "CTRL_TYPE",
                "scope": "standard",
                "items": [
                    {"item_code": "GPS", "item_name": "GPS控制点"},
                    {"item_code": "TRI", "item_name": "三角点"},
                    {"item_code": "LVL", "item_name": "水准点"},
                ]
            }
        ]
    }

    content = json.dumps(template, ensure_ascii=False, indent=2)
    return StreamingResponse(
        io.BytesIO(content.encode('utf-8')),
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=standard_template.json"},
    )


@router.get(
    "/data-standards-v2/template/excel",
    summary="下载 Excel 导入模板",
)
async def download_excel_template():
    """下载 Excel 格式的导入模板。"""
    import openpyxl
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = "标准信息"
    ws1.append(["字段名", "值"])
    ws1.append(["标准名称", "示例标准"])
    ws1.append(["标准编码", "STD_CODE"])
    ws1.append(["分类", "custom"])
    ws1.append(["描述", "标准描述"])

    ws2 = wb.create_sheet("层组定义")
    ws2.append(["层组名", "层组编码", "父级编码", "描述"])
    ws2.append(["基础地理要素", "BG", "", "基础地理控制点"])

    ws3 = wb.create_sheet("数据表定义")
    ws3.append(["层组编码", "表名", "表编码", "表类型", "几何类型", "描述"])
    ws3.append(["BG", "控制点", "CTRL_PT", "spatial", "Point", "各级控制点"])

    ws4 = wb.create_sheet("字段定义")
    ws4.append(["表编码", "字段名", "中文名", "数据类型", "长度", "精度", "必填", "主键", "描述"])
    ws4.append(["CTRL_PT", "pt_id", "点号", "string", "20", "", "是", "是", "唯一标识"])
    ws4.append(["CTRL_PT", "pt_name", "点名", "string", "50", "", "是", "", "控制点名称"])

    ws5 = wb.create_sheet("字典定义")
    ws5.append(["字典编码", "字典名称", "适用范围", "字典项编码", "字典项名称", "描述"])
    ws5.append(["PT_TYPE", "点类型", "standard", "A", "平面点", "点类型字典"])
    ws5.append(["PT_TYPE", "点类型", "standard", "B", "高程点", ""])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=standard_template.xlsx"},
    )


@router.get(
    "/data-standards-v2/template/csv",
    summary="下载 CSV 导入模板",
)
async def download_csv_template():
    """下载 CSV 格式的导入模板（ZIP 压缩包）。"""
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        ctrl_csv = io.StringIO()
        writer = csv.writer(ctrl_csv)
        writer.writerow(["pt_id", "pt_name", "pt_type", "x_coord", "y_coord"])
        writer.writerow(["001", "控制点1", "GPS", "123.456", "45.678"])
        zf.writestr("控制点.csv", ctrl_csv.getvalue())

        bm_csv = io.StringIO()
        writer = csv.writer(bm_csv)
        writer.writerow(["bm_id", "bm_name", "bm_level", "elevation"])
        writer.writerow(["001", "水准点1", "一等", "123.456"])
        zf.writestr("水准点.csv", bm_csv.getvalue())

    zip_buffer.seek(0)

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=standard_templates.zip"},
    )


# ══════════════════════════════════════════════════════════════════════════════
# 导出
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/{standard_id}/export",
    summary="导出数据标准",
)
async def export_standard(
    standard_id: str,
    format: str = Query("json", description="导出格式: json/excel/csv"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """导出数据标准为指定格式。"""
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.children),
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.tables)
            .selectinload(StandardTable.fields),
        selectinload(DataStandard.standard_dictionaries).selectinload(StandardDictionary.items),
    )
    result = await db.execute(q)
    std = result.scalar_one()

    if format == "json":
        export_data = {
            "code": std.code,
            "name": std.name,
            "category": std.category,
            "description": std.description,
            "layer_groups": [
                _export_layer(lg) for lg in std.layer_groups if lg.parent_id is None
            ],
            "dictionaries": [
                {
                    "dict_name": d.dict_name,
                    "dict_code": d.dict_code,
                    "scope": d.scope,
                    "items": [{"item_code": i.item_code, "item_name": i.item_name} for i in d.items],
                }
                for d in std.standard_dictionaries
            ],
        }
        content = json.dumps(export_data, ensure_ascii=False, indent=2)
        return StreamingResponse(
            io.BytesIO(content.encode('utf-8')),
            media_type="application/json",
            headers={"Content-Disposition": _content_disposition(f"{std.name}.json")},
        )

    elif format == "excel":
        import openpyxl
        wb = openpyxl.Workbook()

        ws = wb.active
        ws.title = "标准信息"
        ws.append(["字段名", "值"])
        ws.append(["标准名称", std.name])
        ws.append(["标准编码", std.code or ""])
        ws.append(["分类", std.category])
        ws.append(["描述", std.description or ""])

        group_code_by_id: dict[str, str] = {}
        for lg in std.layer_groups:
            group_code_by_id[lg.id] = lg.group_code or ""

        ws2 = wb.create_sheet("层组定义")
        ws2.append(["层组名", "层组编码", "父级编码", "描述"])
        for lg in std.layer_groups:
            parent_code = group_code_by_id.get(str(lg.parent_id), "") if lg.parent_id else ""
            ws2.append([lg.group_name, lg.group_code or "", parent_code, lg.description or ""])

        ws3 = wb.create_sheet("数据表定义")
        ws3.append(["层组编码", "表名", "表编码", "表类型", "几何类型", "描述"])
        for lg in std.layer_groups:
            for t in lg.tables:
                ws3.append([lg.group_code or "", t.table_name, t.table_code or "",
                            t.table_type, t.geometry_type or "", t.description or ""])

        ws4 = wb.create_sheet("字段定义")
        ws4.append(["表编码", "字段名", "中文名", "数据类型", "长度", "精度", "必填", "主键", "描述"])
        for lg in std.layer_groups:
            for t in lg.tables:
                for f in t.fields:
                    ws4.append([t.table_code or "", f.field_name, f.field_alias or "", f.data_type,
                               f.length or "", f.precision or "", "是" if f.is_required else "",
                               "是" if f.is_primary_key else "", f.description or ""])

        ws5 = wb.create_sheet("字典定义")
        ws5.append(["字典编码", "字典名称", "适用范围", "字典项编码", "字典项名称", "描述"])
        for d in std.standard_dictionaries:
            if d.items:
                for item in d.items:
                    ws5.append([d.dict_code or "", d.dict_name, d.scope or "standard",
                                item.item_code, item.item_name, d.description or ""])
            else:
                ws5.append([d.dict_code or "", d.dict_name, d.scope or "standard", "", "", d.description or ""])

        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        return StreamingResponse(
            buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": _content_disposition(f"{std.name}.xlsx")},
        )

    else:
        raise HTTPException(400, f"不支持的导出格式: {format}")


# ── 导出辅助函数 ──────────────────────────────────────────────────────────────

def _content_disposition(filename: str) -> str:
    """生成安全的 Content-Disposition 头（支持中文文件名）。"""
    ascii_name = filename.encode("ascii", errors="ignore").decode("ascii").strip()
    if not ascii_name:
        ascii_name = "standard_export"
    quoted = urllib.parse.quote(filename)
    return f"attachment; filename={ascii_name}; filename*=UTF-8''{quoted}"


def _export_layer(layer) -> dict:
    """递归导出层组。"""
    return {
        "group_name": layer.group_name,
        "group_code": layer.group_code,
        "description": layer.description,
        "tables": [
            {
                "table_name": t.table_name,
                "table_code": t.table_code,
                "table_type": t.table_type,
                "geometry_type": t.geometry_type,
                "fields": [
                    {
                        "field_name": f.field_name,
                        "field_alias": f.field_alias,
                        "data_type": f.data_type,
                        "length": f.length,
                        "precision": f.precision,
                        "nullable": f.nullable,
                        "is_primary_key": f.is_primary_key,
                        "is_required": f.is_required,
                    }
                    for f in t.fields
                ],
            }
            for t in layer.tables
        ],
        "children": [_export_layer(c) for c in layer.children],
    }


# ══════════════════════════════════════════════════════════════════════════════
# 自动创建标准表（从上传文件的 field_schema）
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/{standard_id}/auto-create-table",
    summary="根据文件结构自动创建标准表（Phase 3）",
)
async def auto_create_table_from_file(
    standard_id: str,
    file_id: str = Form(..., description="上传文件 ID（用于读取 field_schema）"),
    table_name: str = Form(..., description="标准表名称"),
    layer_group_name: Optional[str] = Form(None, description="层组名称（默认使用文件名）"),
    geometry_type: Optional[str] = Form(None, description="几何类型 Point/LineString/Polygon"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """根据上传文件的 field_schema 自动创建标准层组 + 标准表 + 标准字段。"""
    from app.models.stored_file import StoredFile
    from app.services.structure_analyzer import auto_create_standard_from_schema

    sf_result = await db.execute(
        select(StoredFile).where(
            StoredFile.id == file_id,
            api_key.scope_clause(StoredFile),
        )
    )
    sf = sf_result.scalar_one_or_none()
    if not sf:
        raise HTTPException(status_code=404, detail="文件不存在或无权限访问")

    if not sf.field_schema:
        raise HTTPException(
            status_code=400,
            detail="文件没有字段结构信息（field_schema），可能格式不支持自动检测",
        )

    try:
        result = await auto_create_standard_from_schema(
            db=db,
            standard_id=standard_id,
            layer_group_name=layer_group_name or Path(sf.original_name).stem,
            table_name=table_name,
            field_schema=sf.field_schema,
            geometry_type=geometry_type,
            description=f"从文件 {sf.original_name} 自动创建",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    await db.commit()

    return {
        "message": f"标准表创建成功",
        "layer_group_id": result["layer_group_id"],
        "layer_group_name": result["layer_group_name"],
        "table_id": result["table_id"],
        "table_name": result["table_name"],
        "field_count": result["field_count"],
        "file_id": file_id,
    }
