"""数据标准 v2.2 API 路由 — 完整 CRUD + 层组/表/字段/字典管理。"""

import logging
import urllib.parse
import uuid
import json
import zipfile
import io
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func, delete as sa_delete, and_, or_, text as sa_text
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
from app.models.standard_field_dict_link import StandardFieldDictLink
from app.models.standard_layer_group_table_link import StandardLayerGroupTableLink

from app.schemas.data_standard_v2 import (
    DataStandardCreate, DataStandardUpdate, DataStandardBrief, DataStandardDetail,
    LayerGroupCreate, LayerGroupUpdate, LayerGroupMove, LayerGroupResponse,
    TableCreate, TableUpdate, TableBrief, TableDetail,
    TableAttachRequest, LayerGroupBrief, TableLayerLink,
    FieldCreate, FieldUpdate, FieldResponse, FieldReorder,
    DictionaryCreate, DictionaryUpdate, DictionaryBrief, DictionaryDetail,
    DictionaryItemCreate, DictionaryItemUpdate, DictionaryItemResponse,
    FieldDictLinkCreate, FieldDictLinkUpdate, FieldDictLinkResponse,
    VersionResponse, VersionDetail, VersionDiff, PublishRequest,
    ImportResult, PaginatedResponse, DataStandardV2Stats,
)

router = APIRouter()

MAX_LAYER_DEPTH = 5  # 最大嵌套深度


# ── 辅助函数 ──────────────────────────────────────────────────────────────────

def _primary_table_link(table: StandardTable) -> StandardLayerGroupTableLink:
    """为新建表生成主归属关联行（S9 表多分类：每表唯一主归属）。"""
    return StandardLayerGroupTableLink(
        id=str(uuid.uuid4()),
        layer_group_id=table.layer_id,
        table_id=table.id,
        is_primary=True,
        ordering=table.ordering if table.ordering is not None else 0,
    )


# ── 辅助函数 ──────────────────────────────────────────────────────────────────

def _layer_tree_options(depth: int = MAX_LAYER_DEPTH):
    """构造层组树深载 options：children 逐层 selectinload 至最大深度（async 下懒加载不可用）。

    tables/table_links 的 selectinload 会对本次查询加载到的所有层组实例生效
    （含嵌套子层组），因此只需声明一次。
    """
    opts = [
        selectinload(StandardLayerGroup.tables).selectinload(StandardTable.fields),
        selectinload(StandardLayerGroup.table_links).selectinload(StandardLayerGroupTableLink.table),
    ]
    child_chain = selectinload(StandardLayerGroup.children)
    for _ in range(depth):
        opts.append(child_chain)
        child_chain = child_chain.selectinload(StandardLayerGroup.children)
    return opts


async def _reload_layer(db: AsyncSession, layer_id: str) -> StandardLayerGroup:
    """重新加载层组（含子层组和表），解决 async 场景下 selectin 未加载的问题。"""
    q = select(StandardLayerGroup).where(StandardLayerGroup.id == layer_id).options(
        *_layer_tree_options()
    )
    result = await db.execute(q)
    return result.scalar_one()


async def _reload_table(db: AsyncSession, table_id: str) -> StandardTable:
    """重新加载数据表（含字段和字段-字典关联）。"""
    q = select(StandardTable).where(StandardTable.id == table_id).options(
        selectinload(StandardTable.fields).selectinload(StandardField.dict_links),
    )
    result = await db.execute(q)
    return result.scalar_one()


async def _reload_field(db: AsyncSession, field_id: str) -> StandardField:
    """重新加载字段（含字典关联）。"""
    q = select(StandardField).where(StandardField.id == field_id).options(
        selectinload(StandardField.dict_links).selectinload(StandardFieldDictLink.dictionary),
    )
    result = await db.execute(q)
    return result.scalar_one()


# ══════════════════════════════════════════════════════════════════════════════
# 数据标准 CRUD
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/data-standards-v2",
    response_model=PaginatedResponse,
    summary="数据标准列表",
)
async def list_standards(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    category: Optional[str] = Query(None, description="分类筛选"),
    status: Optional[str] = Query(None, description="状态筛选"),
    keyword: Optional[str] = Query(None, description="搜索关键词"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    q = select(DataStandard).where(api_key.scope_clause(DataStandard))

    if category:
        q = q.where(DataStandard.category == category)
    if status:
        q = q.where(DataStandard.status == status)
    if keyword:
        q = q.where(DataStandard.name.ilike(f"%{keyword}%"))

    # 总数
    count_q = select(func.count()).select_from(q.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    # 分页
    q = q.order_by(DataStandard.created_at.desc())
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)
    items = result.scalars().all()

    return PaginatedResponse(
        items=[DataStandardBrief.model_validate(s) for s in items],
        total=total, page=page, page_size=page_size,
    )


@router.get(
    "/data-standards-v2/stats",
    response_model=DataStandardV2Stats,
    summary="数据标准统计（任务看板汇总）",
)
async def standard_v2_stats(
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """一次请求返回数据标准 v2 的汇总统计（scope 隔离）。

    分类/状态/规模（层组/表/字段/版本）仅统计当前 Key 可见的标准；
    全局字典（scope='global'）为共享维度单独统计。
    """
    # 当前 Key 可见的标准 id（子表通过 standard_id IN 关联，避免逐条 loading）
    std_ids = select(DataStandard.id).where(api_key.scope_clause(DataStandard))

    # 标准数 + 分类/状态分布
    total = (await db.execute(
        select(func.count()).select_from(DataStandard).where(api_key.scope_clause(DataStandard))
    )).scalar() or 0

    async def _dist(col):
        q = (
            select(col, func.count())
            .where(api_key.scope_clause(DataStandard))
            .group_by(col)
        )
        rows = (await db.execute(q)).all()
        return {r[0]: r[1] for r in rows if r[0] is not None}

    by_category = await _dist(DataStandard.category)
    by_status = await _dist(DataStandard.status)

    # 层组 / 表 / 字段
    async def _count(model, col):
        return (await db.execute(
            select(func.count()).select_from(model).where(col.in_(std_ids))
        )).scalar() or 0

    layers_total = await _count(StandardLayerGroup, StandardLayerGroup.standard_id)
    tables_total = await _count(StandardTable, StandardTable.standard_id)
    fields_total = await _count(StandardField, StandardField.standard_id)

    # 字典：全局（共享，scope='global' 且不绑定标准）+ 标准级（绑定可见标准）
    global_q = and_(
        StandardDictionary.scope == "global",
        StandardDictionary.standard_id.is_(None),
    )
    global_dicts = (await db.execute(
        select(func.count()).select_from(StandardDictionary).where(global_q)
    )).scalar() or 0
    standard_dicts = (await db.execute(
        select(func.count()).select_from(StandardDictionary)
        .where(StandardDictionary.standard_id.in_(std_ids))
    )).scalar() or 0

    # 字典项：属于（全局字典 ∪ 可见标准的标准级字典）
    dict_ids = select(StandardDictionary.id).where(or_(global_q, StandardDictionary.standard_id.in_(std_ids)))
    dict_items_total = (await db.execute(
        select(func.count()).select_from(DictionaryItem).where(DictionaryItem.dict_id.in_(dict_ids))
    )).scalar() or 0

    # 版本快照（StandardVersion 定义于 app.models.source_data）
    from app.models.source_data import StandardVersion
    versions_total = (await db.execute(
        select(func.count()).select_from(StandardVersion)
        .where(StandardVersion.standard_id.in_(std_ids))
    )).scalar() or 0

    return DataStandardV2Stats(
        standards_total=total,
        by_category=by_category,
        by_status=by_status,
        layers_total=layers_total,
        tables_total=tables_total,
        fields_total=fields_total,
        global_dicts=global_dicts,
        standard_dicts=standard_dicts,
        dict_items_total=dict_items_total,
        versions_total=versions_total,
    )


@router.post(
    "/data-standards-v2",
    response_model=DataStandardBrief,
    status_code=201,
    summary="创建数据标准",
)
async def create_standard(
    body: DataStandardCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = DataStandard(
        id=str(uuid.uuid4()),
        api_key_id=api_key.id,
        code=body.code,
        name=body.name,
        description=body.description,
        category=body.category,
    )
    db.add(std)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, f"标准名称 '{body.name}' 已存在" + (f"（或标准编码 '{body.code}' 已被使用）" if body.code else "") + "，创建失败")

    return DataStandardBrief.model_validate(std)


@router.get(
    "/data-standards-v2/{standard_id}",
    response_model=DataStandardDetail,
    summary="数据标准详情",
)
async def get_standard(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # 加载完整层级结构
    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.children),
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.tables)
            .selectinload(StandardTable.fields),
        selectinload(DataStandard.standard_dictionaries).selectinload(StandardDictionary.items),
    )
    result = await db.execute(q)
    std = result.scalar_one()

    return DataStandardDetail.model_validate(std)


@router.put(
    "/data-standards-v2/{standard_id}",
    response_model=DataStandardBrief,
    summary="更新数据标准",
)
async def update_standard(
    standard_id: str,
    body: DataStandardUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(std, field, value)

    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "标准名称或标准编码与现有标准冲突，更新失败")
    return DataStandardBrief.model_validate(std)


@router.delete(
    "/data-standards-v2/{standard_id}",
    status_code=204,
    summary="删除数据标准",
)
async def delete_standard(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    await db.delete(std)
    await db.flush()


# ══════════════════════════════════════════════════════════════════════════════
# 层组管理（支持嵌套）
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/data-standards-v2/{standard_id}/tables",
    response_model=list[TableBrief],
    summary="标准下所有表（扁平列表，跨层组）",
)
async def list_standard_tables(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """返回标准下所有标准表的扁平列表，用于质检配置下拉。"""
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # 加载层组及其下的表
    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.tables),
    )
    result = await db.execute(q)
    std = result.scalar_one()

    tables = []
    for lg in (std.layer_groups or []):
        for t in (lg.tables or []):
            tables.append(t)
    return [TableBrief.model_validate(t) for t in tables]


@router.get(
    "/data-standards-v2/{standard_id}/layers",
    response_model=list[LayerGroupResponse],
    summary="层组树",
)
async def list_layers(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # 递归加载层组树（深载至 MAX_LAYER_DEPTH，避免响应序列化触发懒加载）
    q = select(StandardLayerGroup).where(
        StandardLayerGroup.standard_id == standard_id,
        StandardLayerGroup.parent_id.is_(None),
    ).options(
        *_layer_tree_options()
    ).order_by(StandardLayerGroup.ordering)

    result = await db.execute(q)
    return result.scalars().all()


@router.post(
    "/data-standards-v2/{standard_id}/layers",
    response_model=LayerGroupResponse,
    status_code=201,
    summary="创建层组",
)
async def create_layer(
    standard_id: str,
    body: LayerGroupCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # 检查嵌套深度
    if body.parent_id:
        depth = await _get_layer_depth(db, body.parent_id)
        if depth >= MAX_LAYER_DEPTH:
            raise HTTPException(400, f"层组嵌套深度不能超过 {MAX_LAYER_DEPTH} 层")

    layer = StandardLayerGroup(
        id=str(uuid.uuid4()),
        standard_id=standard_id,
        parent_id=body.parent_id,
        group_name=body.group_name,
        group_code=body.group_code,
        description=body.description,
        ordering=body.ordering,
    )
    db.add(layer)
    await db.flush()

    return await _reload_layer(db, layer.id)


@router.put(
    "/layers/{layer_id}",
    response_model=LayerGroupResponse,
    summary="更新层组",
)
async def update_layer(
    layer_id: str,
    body: LayerGroupUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    # 权限检查
    std = await db.get(DataStandard, layer.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(layer, field, value)

    await db.flush()
    return await _reload_layer(db, layer.id)


@router.delete(
    "/layers/{layer_id}",
    status_code=204,
    summary="删除层组",
)
async def delete_layer(
    layer_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    std = await db.get(DataStandard, layer.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")

    # B5 删除守卫：子树内主归属表若被子树外层组共享引用，须先摘挂
    shared = await _find_shared_primary_tables(db, layer_id)
    if shared:
        names = "、".join(dict.fromkeys(shared))
        raise HTTPException(
            400,
            f"以下表仍被其他层组引用，请先摘挂（移除次归属）再删除层组：{names}",
        )

    await db.delete(layer)
    await db.flush()


@router.post(
    "/layers/{layer_id}/move",
    response_model=LayerGroupResponse,
    summary="移动层组",
)
async def move_layer(
    layer_id: str,
    body: LayerGroupMove,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    std = await db.get(DataStandard, layer.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")

    # 检查不能移动到自身或子节点
    if body.new_parent_id == layer_id:
        raise HTTPException(400, "不能移动到自身")

    if body.new_parent_id:
        new_parent = await db.get(StandardLayerGroup, body.new_parent_id)
        if not new_parent:
            raise HTTPException(404, "目标父层组不存在")
        # B3 同标准校验：层组树保持单标准，禁止跨标准移动
        if new_parent.standard_id != layer.standard_id:
            raise HTTPException(400, "不能跨标准移动层组（如需跨标准请使用复制到其他标准）")
        # B2 防环：沿目标祖先链向上，遇自身即环
        cur = new_parent
        while cur:
            if cur.id == layer_id:
                raise HTTPException(400, "不能移动到自身或子孙节点下")
            cur = await db.get(StandardLayerGroup, cur.parent_id) if cur.parent_id else None
        # 深度校验（含被移动子树高度）
        depth = await _get_layer_depth(db, new_parent.id)
        subtree_h = await _layer_subtree_height(db, layer_id)
        if depth + subtree_h > MAX_LAYER_DEPTH:
            raise HTTPException(400, f"目标层级深度不能超过 {MAX_LAYER_DEPTH} 层")
    else:
        # 移动到根：校验被移动子树自身高度
        subtree_h = await _layer_subtree_height(db, layer_id)
        if subtree_h > MAX_LAYER_DEPTH:
            raise HTTPException(400, f"层组嵌套深度不能超过 {MAX_LAYER_DEPTH} 层")

    layer.parent_id = body.new_parent_id
    await db.flush()

    return await _reload_layer(db, layer.id)


@router.post(
    "/layers/{layer_id}/copy",
    response_model=LayerGroupResponse,
    status_code=201,
    summary="复制层组",
)
async def copy_layer(
    layer_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    std = await db.get(DataStandard, layer.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")

    # S9：跨标准复制（B1）—— new_standard_id 指定目标标准
    target_standard_id = layer.standard_id
    new_standard_id = body.get("new_standard_id")
    if new_standard_id:
        target_std = await db.get(DataStandard, new_standard_id)
        if not target_std or not api_key.owns(target_std):
            raise HTTPException(404, "目标标准不存在")
        target_standard_id = new_standard_id

    new_parent_id = body.get("new_parent_id") or layer.parent_id
    if new_parent_id:
        new_parent = await db.get(StandardLayerGroup, new_parent_id)
        if not new_parent:
            raise HTTPException(404, "目标父层组不存在")
        # 目标父层组必须属于目标标准
        if new_parent.standard_id != target_standard_id:
            raise HTTPException(400, "目标父层组不属于目标标准")
        depth = await _get_layer_depth(db, new_parent.id)
        subtree_h = await _layer_subtree_height(db, layer_id)
        if depth + subtree_h > MAX_LAYER_DEPTH:
            raise HTTPException(400, f"目标层级深度不能超过 {MAX_LAYER_DEPTH} 层")

    new_name = body.get("new_name", f"{layer.group_name} (副本)")
    new_layer = await _copy_layer_recursive(
        db, layer, new_name, new_parent_id, target_standard_id
    )
    await db.flush()

    return await _reload_layer(db, new_layer.id)


# ══════════════════════════════════════════════════════════════════════════════
# 数据表管理
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/layers/{layer_id}/tables",
    response_model=list[TableBrief],
    summary="层组下表列表",
)
async def list_tables(
    layer_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    # 子查询计算字段数
    field_count_subq = (
        select(func.count()).select_from(StandardField)
        .where(StandardField.table_id == StandardTable.id)
        .correlate(StandardTable)
        .scalar_subquery()
    )

    # S9 表多分类：经关联表取本层组下所有表（含次归属），并携带 is_primary
    q = select(StandardTable, StandardLayerGroupTableLink.is_primary, field_count_subq.label("fc")).join(
        StandardLayerGroupTableLink,
        StandardLayerGroupTableLink.table_id == StandardTable.id,
    ).where(
        StandardLayerGroupTableLink.layer_group_id == layer_id
    ).order_by(
        StandardLayerGroupTableLink.ordering,
        StandardTable.ordering,
    )

    result = await db.execute(q)
    rows = result.all()

    return [
        TableBrief(
            id=t.id, layer_id=t.layer_id, table_name=t.table_name,
            table_code=t.table_code, table_type=t.table_type,
            geometry_type=t.geometry_type, description=t.description,
            ordering=t.ordering, field_count=fc or 0, created_at=t.created_at,
            is_primary=is_primary,
        )
        for t, is_primary, fc in rows
    ]


@router.post(
    "/layers/{layer_id}/tables",
    response_model=TableDetail,
    status_code=201,
    summary="创建数据表",
)
async def create_table(
    layer_id: str,
    body: TableCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")

    table = StandardTable(
        id=str(uuid.uuid4()),
        layer_id=layer_id,
        standard_id=layer.standard_id,
        table_name=body.table_name,
        table_code=body.table_code,
        table_type=body.table_type,
        geometry_type=body.geometry_type,
        description=body.description,
        ordering=body.ordering,
    )
    db.add(table)
    # S9 表多分类：创建表即挂主归属
    db.add(_primary_table_link(table))

    # 创建字段
    for fd in body.fields or []:
        field = StandardField(
            id=str(uuid.uuid4()),
            table_id=table.id,
            standard_id=layer.standard_id,
            field_name=fd.field_name,
            field_alias=fd.field_alias,
            data_type=fd.data_type,
            length=fd.length,
            precision=fd.precision,
            nullable=fd.nullable,
            is_primary_key=fd.is_primary_key,
            is_required=fd.is_required,
            default_value=fd.default_value,
            description=fd.description,
            ordering=fd.ordering,
        )
        db.add(field)

    await db.flush()

    # 重新加载
    q = select(StandardTable).where(StandardTable.id == table.id).options(
        selectinload(StandardTable.fields).selectinload(StandardField.dict_links)
    )
    return (await db.execute(q)).scalar_one()


@router.get(
    "/tables/{table_id}",
    response_model=TableDetail,
    summary="数据表详情",
)
async def get_table(
    table_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    table = await db.get(StandardTable, table_id)
    if not table:
        raise HTTPException(404, "数据表不存在")

    q = select(StandardTable).where(StandardTable.id == table_id).options(
        selectinload(StandardTable.fields).selectinload(StandardField.dict_links)
            .selectinload(StandardFieldDictLink.dictionary)
    )
    result = await db.execute(q)
    return result.scalar_one()


# ══════════════════════════════════════════════════════════════════════════════
# S9 表多分类：挂载/摘挂/归属查询
# ══════════════════════════════════════════════════════════════════════════════


async def _get_layer_ctx(db: AsyncSession, api_key: ApiKey, layer_id: str) -> StandardLayerGroup:
    """层组存在 + 权限校验，返回层组。"""
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        raise HTTPException(404, "层组不存在")
    std = await db.get(DataStandard, layer.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")
    return layer


async def _get_table_ctx(db: AsyncSession, api_key: ApiKey, table_id: str) -> StandardTable:
    """表存在 + 权限校验，返回表。"""
    table = await db.get(StandardTable, table_id)
    if not table:
        raise HTTPException(404, "数据表不存在")
    std = await db.get(DataStandard, table.standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(403, "无权限")
    return table


def _to_table_layer_link(layer: StandardLayerGroup, is_primary: bool, ordering: int | None) -> TableLayerLink:
    return TableLayerLink(
        layer_group=LayerGroupBrief(
            id=layer.id, group_name=layer.group_name, group_code=layer.group_code,
            standard_id=layer.standard_id,
        ),
        is_primary=is_primary,
        ordering=ordering,
    )


@router.post(
    "/layers/{layer_id}/tables/{table_id}/attach",
    response_model=TableLayerLink,
    status_code=201,
    summary="挂载数据表到层组（次归属/主归属转移）",
)
async def attach_table(
    layer_id: str,
    table_id: str,
    body: TableAttachRequest,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    layer = await _get_layer_ctx(db, api_key, layer_id)
    table = await _get_table_ctx(db, api_key, table_id)

    if layer.standard_id != table.standard_id:
        raise HTTPException(400, "层组与表不属于同一标准，不能挂载")

    # 已存在关联
    existing = (await db.execute(
        select(StandardLayerGroupTableLink).where(
            StandardLayerGroupTableLink.layer_group_id == layer_id,
            StandardLayerGroupTableLink.table_id == table_id,
        )
    )).scalars().first()

    if body.is_primary:
        # 主归属转移：旧主 link 降级，standard_tables.layer_id 同步改指（唯一真源）
        old_primary = (await db.execute(
            select(StandardLayerGroupTableLink).where(
                StandardLayerGroupTableLink.table_id == table_id,
                StandardLayerGroupTableLink.is_primary.is_(True),
            )
        )).scalars().first()

        if existing:
            if existing.is_primary:
                raise HTTPException(409, "该表已以主归属挂载到此层组")
            # 次归属原位升级为主归属
            if old_primary:
                old_primary.is_primary = False
            table.layer_id = layer_id
            existing.is_primary = True
            if body.ordering is not None:
                existing.ordering = body.ordering
            await db.flush()
            return _to_table_layer_link(layer, True, existing.ordering)

        if old_primary:
            old_primary.is_primary = False
        table.layer_id = layer_id

        ordering = body.ordering if body.ordering is not None else 0
        link = StandardLayerGroupTableLink(
            id=str(uuid.uuid4()),
            layer_group_id=layer_id,
            table_id=table_id,
            is_primary=True,
            ordering=ordering,
        )
        db.add(link)
        await db.flush()
        return _to_table_layer_link(layer, True, ordering)

    # 次归属挂载
    if existing:
        raise HTTPException(409, "该表已挂载到此层组")

    ordering = body.ordering if body.ordering is not None else 0
    link = StandardLayerGroupTableLink(
        id=str(uuid.uuid4()),
        layer_group_id=layer_id,
        table_id=table_id,
        is_primary=False,
        ordering=ordering,
    )
    db.add(link)
    await db.flush()

    return _to_table_layer_link(layer, False, ordering)


@router.delete(
    "/layers/{layer_id}/tables/{table_id}/attach",
    status_code=204,
    summary="摘挂数据表（移除次归属）",
)
async def detach_table(
    layer_id: str,
    table_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    await _get_layer_ctx(db, api_key, layer_id)
    await _get_table_ctx(db, api_key, table_id)

    link = (await db.execute(
        select(StandardLayerGroupTableLink).where(
            StandardLayerGroupTableLink.layer_group_id == layer_id,
            StandardLayerGroupTableLink.table_id == table_id,
        )
    )).scalars().first()
    if not link:
        raise HTTPException(404, "该表未挂载到此层组")

    if link.is_primary:
        raise HTTPException(400, "主归属层组不能摘挂（请先将主归属转移到其他层组，或删除整表）")

    await db.delete(link)
    await db.flush()


@router.get(
    "/tables/{table_id}/layers",
    response_model=list[TableLayerLink],
    summary="数据表归属列表（主归属 + 次归属）",
)
async def list_table_layers(
    table_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    await _get_table_ctx(db, api_key, table_id)

    q = select(StandardLayerGroupTableLink, StandardLayerGroup).join(
        StandardLayerGroup,
        StandardLayerGroup.id == StandardLayerGroupTableLink.layer_group_id,
    ).where(
        StandardLayerGroupTableLink.table_id == table_id
    ).order_by(
        StandardLayerGroupTableLink.is_primary.desc(),
        StandardLayerGroupTableLink.ordering,
    )
    rows = (await db.execute(q)).all()
    return [
        _to_table_layer_link(layer, link.is_primary, link.ordering)
        for link, layer in rows
    ]


@router.put(
    "/tables/{table_id}",
    response_model=TableDetail,
    summary="更新数据表",
)
async def update_table(
    table_id: str,
    body: TableUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    table = await db.get(StandardTable, table_id)
    if not table:
        raise HTTPException(404, "数据表不存在")

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(table, field, value)

    await db.flush()

    q = select(StandardTable).where(StandardTable.id == table_id).options(
        selectinload(StandardTable.fields).selectinload(StandardField.dict_links)
    )
    return (await db.execute(q)).scalar_one()


@router.delete(
    "/tables/{table_id}",
    status_code=204,
    summary="删除数据表",
)
async def delete_table(
    table_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    table = await db.get(StandardTable, table_id)
    if not table:
        raise HTTPException(404, "数据表不存在")

    await db.delete(table)
    await db.flush()


# ══════════════════════════════════════════════════════════════════════════════
# 字段管理
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/tables/{table_id}/fields",
    response_model=list[FieldResponse],
    summary="表字段列表",
)
async def list_fields(
    table_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    q = select(StandardField).where(
        StandardField.table_id == table_id
    ).options(
        selectinload(StandardField.dict_links).selectinload(StandardFieldDictLink.dictionary)
    ).order_by(StandardField.ordering)

    result = await db.execute(q)
    return result.scalars().all()


@router.post(
    "/tables/{table_id}/fields",
    response_model=FieldResponse,
    status_code=201,
    summary="添加字段",
)
async def create_field(
    table_id: str,
    body: FieldCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    table = await db.get(StandardTable, table_id)
    if not table:
        raise HTTPException(404, "数据表不存在")

    field = StandardField(
        id=str(uuid.uuid4()),
        table_id=table_id,
        standard_id=table.standard_id,
        field_name=body.field_name,
        field_alias=body.field_alias,
        data_type=body.data_type,
        length=body.length,
        precision=body.precision,
        nullable=body.nullable,
        is_primary_key=body.is_primary_key,
        is_required=body.is_required,
        default_value=body.default_value,
        description=body.description,
        ordering=body.ordering,
    )
    db.add(field)
    await db.flush()

    return await _reload_field(db, field.id)


@router.put(
    "/fields/{field_id}",
    response_model=FieldResponse,
    summary="更新字段",
)
async def update_field(
    field_id: str,
    body: FieldUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    field = await db.get(StandardField, field_id)
    if not field:
        raise HTTPException(404, "字段不存在")

    for f, value in body.model_dump(exclude_unset=True).items():
        setattr(field, f, value)

    await db.flush()
    return await _reload_field(db, field.id)


@router.delete(
    "/fields/{field_id}",
    status_code=204,
    summary="删除字段",
)
async def delete_field(
    field_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    field = await db.get(StandardField, field_id)
    if not field:
        raise HTTPException(404, "字段不存在")

    await db.delete(field)
    await db.flush()


@router.post(
    "/tables/{table_id}/fields/reorder",
    status_code=204,
    summary="字段排序",
)
async def reorder_fields(
    table_id: str,
    body: FieldReorder,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    for idx, field_id in enumerate(body.field_ids):
        field = await db.get(StandardField, field_id)
        if field and field.table_id == table_id:
            field.ordering = idx

    await db.flush()


# ══════════════════════════════════════════════════════════════════════════════
# 数据字典管理
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/data-standards-v2/{standard_id}/dictionaries",
    response_model=list[DictionaryBrief],
    summary="标准下字典列表",
)
async def list_dictionaries(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    # 数据标准字典：只返回该标准下的标准级字典。
    # 全局字典（scope='global'）是独立维度，走 GET /api/v1/dictionaries，不与标准绑定。
    q = select(StandardDictionary).where(
        StandardDictionary.standard_id == standard_id,
        StandardDictionary.scope == "standard",
    )

    result = await db.execute(q)
    dicts = result.scalars().all()

    return [
        DictionaryBrief(
            id=d.id, standard_id=d.standard_id, dict_name=d.dict_name,
            dict_code=d.dict_code, description=d.description,
            scope=d.scope, is_system=d.is_system,
            item_count=len(d.items), created_at=d.created_at,
        )
        for d in dicts
    ]


@router.post(
    "/data-standards-v2/{standard_id}/dictionaries",
    response_model=DictionaryDetail,
    status_code=201,
    summary="创建字典",
)
async def create_dictionary(
    standard_id: str,
    body: DictionaryCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # scope 必须为 standard：全局字典通过 POST /api/v1/dictionaries 创建，
    # 保证「全局字典 standard_id 恒为 NULL」的模型约束不被破坏。
    if body.scope not in (None, "standard"):
        raise HTTPException(
            400, "标准级字典 scope 必须为 standard；创建全局字典请调用 POST /api/v1/dictionaries"
        )

    # 预查重：同标准下字典名唯一（与 uq_sd_standard_name 唯一约束对齐，避免 500）
    dup = await db.execute(
        select(StandardDictionary).where(
            StandardDictionary.standard_id == standard_id,
            StandardDictionary.dict_name == body.dict_name,
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(
            status_code=409,
            detail=f"字典名称「{body.dict_name}」在当前标准下已存在，请换一个名称",
        )

    dict_obj = StandardDictionary(
        id=str(uuid.uuid4()),
        standard_id=standard_id,
        api_key_id=api_key.owner_id,
        dict_name=body.dict_name,
        dict_code=body.dict_code,
        description=body.description,
        scope="standard",
    )
    db.add(dict_obj)

    # 创建条目
    for item in body.items or []:
        dict_item = DictionaryItem(
            id=str(uuid.uuid4()),
            dict_id=dict_obj.id,
            item_code=item.item_code,
            item_name=item.item_name,
            parent_code=item.parent_code,
            description=item.description,
            ordering=item.ordering,
        )
        db.add(dict_item)

    try:
        await db.flush()
    except IntegrityError as e:
        # 记录真实约束错误（可能是并发重名或外键等），避免把真实原因掩盖成"名称已存在"
        logging.getLogger("vcs").warning(
            "创建字典失败 standard_id=%s dict_name=%s: %s",
            standard_id, body.dict_name, e.orig,
        )
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"字典名称「{body.dict_name}」在当前标准下已存在，请换一个名称",
        )

    # 重新加载
    q = select(StandardDictionary).where(StandardDictionary.id == dict_obj.id).options(
        selectinload(StandardDictionary.items)
    )
    return (await db.execute(q)).scalar_one()


@router.get(
    "/dictionaries",
    response_model=list[DictionaryBrief],
    summary="全局字典列表",
)
async def list_global_dictionaries(
    keyword: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    # 全局字典是独立维度：只返回 scope='global'，不与任何数据标准绑定。
    q = select(StandardDictionary).where(
        StandardDictionary.scope == "global",
        StandardDictionary.standard_id.is_(None),
    )
    if keyword:
        q = q.where(StandardDictionary.dict_name.ilike(f"%{keyword}%"))

    result = await db.execute(q)
    dicts = result.scalars().all()

    return [
        DictionaryBrief(
            id=d.id, standard_id=d.standard_id, dict_name=d.dict_name,
            dict_code=d.dict_code, description=d.description,
            scope=d.scope, is_system=d.is_system,
            item_count=len(d.items), created_at=d.created_at,
        )
        for d in dicts
    ]


@router.post(
    "/dictionaries",
    response_model=DictionaryDetail,
    status_code=201,
    summary="创建全局字典",
)
async def create_global_dictionary(
    body: DictionaryCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """创建全局共享字典（scope='global'，standard_id 恒为 NULL）。"""
    if body.scope not in (None, "global"):
        raise HTTPException(400, "全局字典 scope 必须为 global")

    # 全局字典重名预查（唯一约束 uq_sd_standard_name 对 NULL standard_id 不生效，须应用层保证）
    dup = await db.execute(
        select(StandardDictionary).where(
            StandardDictionary.standard_id.is_(None),
            StandardDictionary.dict_name == body.dict_name,
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(409, f"全局字典名称「{body.dict_name}」已存在，请换一个名称")

    dict_obj = StandardDictionary(
        id=str(uuid.uuid4()),
        standard_id=None,
        api_key_id=api_key.owner_id,
        dict_name=body.dict_name,
        dict_code=body.dict_code,
        description=body.description,
        scope="global",
    )
    db.add(dict_obj)

    # 创建条目
    for item in body.items or []:
        dict_item = DictionaryItem(
            id=str(uuid.uuid4()),
            dict_id=dict_obj.id,
            item_code=item.item_code,
            item_name=item.item_name,
            parent_code=item.parent_code,
            description=item.description,
            ordering=item.ordering,
        )
        db.add(dict_item)

    try:
        await db.flush()
    except IntegrityError as e:
        logging.getLogger("vcs").warning(
            "创建全局字典失败 dict_name=%s: %s", body.dict_name, e.orig,
        )
        await db.rollback()
        raise HTTPException(409, f"全局字典名称「{body.dict_name}」已存在，请换一个名称")

    # 重新加载
    q = select(StandardDictionary).where(StandardDictionary.id == dict_obj.id).options(
        selectinload(StandardDictionary.items)
    )
    return (await db.execute(q)).scalar_one()


@router.get(
    "/dictionaries/{dict_id}",
    response_model=DictionaryDetail,
    summary="字典详情",
)
async def get_dictionary(
    dict_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    q = select(StandardDictionary).where(StandardDictionary.id == dict_id).options(
        selectinload(StandardDictionary.items)
    )
    result = await db.execute(q)
    dict_obj = result.scalar_one_or_none()

    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    return dict_obj


@router.put(
    "/dictionaries/{dict_id}",
    response_model=DictionaryDetail,
    summary="更新字典",
)
async def update_dictionary(
    dict_id: str,
    body: DictionaryUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    dict_obj = await db.get(StandardDictionary, dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    data = body.model_dump(exclude_unset=True)
    # scope 变更一致性：转全局则脱离标准归属；转标准必须先归属标准
    if "scope" in data:
        if data["scope"] == "global":
            dict_obj.standard_id = None
        elif data["scope"] == "standard" and dict_obj.standard_id is None:
            raise HTTPException(
                400, "标准级字典必须先归属某个数据标准，无法从全局字典直接转换"
            )
    for field, value in data.items():
        setattr(dict_obj, field, value)

    await db.flush()

    q = select(StandardDictionary).where(StandardDictionary.id == dict_id).options(
        selectinload(StandardDictionary.items)
    )
    return (await db.execute(q)).scalar_one()


@router.delete(
    "/dictionaries/{dict_id}",
    status_code=204,
    summary="删除字典",
)
async def delete_dictionary(
    dict_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    dict_obj = await db.get(StandardDictionary, dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    if dict_obj.is_system:
        raise HTTPException(400, "系统预置字典不可删除")

    await db.delete(dict_obj)
    await db.flush()


@router.post(
    "/dictionaries/{dict_id}/items",
    response_model=list[DictionaryItemResponse],
    status_code=201,
    summary="批量添加字典条目",
)
async def add_dict_items(
    dict_id: str,
    body: list[DictionaryItemCreate],
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    dict_obj = await db.get(StandardDictionary, dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    items = []
    for item in body:
        dict_item = DictionaryItem(
            id=str(uuid.uuid4()),
            dict_id=dict_id,
            item_code=item.item_code,
            item_name=item.item_name,
            parent_code=item.parent_code,
            description=item.description,
            ordering=item.ordering,
        )
        db.add(dict_item)
        items.append(dict_item)

    await db.flush()
    return items


@router.put(
    "/dictionaries/{dict_id}/items",
    response_model=list[DictionaryItemResponse],
    summary="批量更新字典条目",
)
async def update_dict_items(
    dict_id: str,
    body: list[dict],
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    dict_obj = await db.get(StandardDictionary, dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    items = []
    for item_data in body:
        item_id = item_data.get("id")
        if item_id:
            item = await db.get(DictionaryItem, item_id)
            if item and item.dict_id == dict_id:
                for field, value in item_data.items():
                    if field != "id":
                        setattr(item, field, value)
                items.append(item)

    await db.flush()
    return items


@router.delete(
    "/dictionaries/{dict_id}/items/{item_id}",
    status_code=204,
    summary="删除字典条目",
)
async def delete_dict_item(
    dict_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    item = await db.get(DictionaryItem, item_id)
    if not item or item.dict_id != dict_id:
        raise HTTPException(404, "条目不存在")

    await db.delete(item)
    await db.flush()


@router.post(
    "/dictionaries/{dict_id}/share",
    response_model=DictionaryBrief,
    summary="设为全局共享",
)
async def share_dictionary(
    dict_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    dict_obj = await db.get(StandardDictionary, dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    dict_obj.scope = "global"
    dict_obj.standard_id = None  # 全局字典脱离标准归属，保证数据模型一致
    await db.flush()

    return dict_obj


# ══════════════════════════════════════════════════════════════════════════════
# 字段-字典关联（值域控制）
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/fields/{field_id}/dict-links",
    response_model=list[FieldDictLinkResponse],
    summary="查看字段的字典关联",
)
async def list_field_dict_links(
    field_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    q = select(StandardFieldDictLink).where(
        StandardFieldDictLink.field_id == field_id
    ).options(
        selectinload(StandardFieldDictLink.dictionary)
    )

    result = await db.execute(q)
    links = result.scalars().all()

    return [
        FieldDictLinkResponse(
            id=link.id, field_id=link.field_id, dict_id=link.dict_id,
            dict_name=link.dictionary.dict_name if link.dictionary else None,
            filter_condition=link.filter_condition,
            is_primary=link.is_primary, ordering=link.ordering,
            created_at=link.created_at,
        )
        for link in links
    ]


@router.post(
    "/fields/{field_id}/dict-links",
    response_model=FieldDictLinkResponse,
    status_code=201,
    summary="关联字典",
)
async def create_field_dict_link(
    field_id: str,
    body: FieldDictLinkCreate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    field = await db.get(StandardField, field_id)
    if not field:
        raise HTTPException(404, "字段不存在")

    dict_obj = await db.get(StandardDictionary, body.dict_id)
    if not dict_obj:
        raise HTTPException(404, "字典不存在")

    link = StandardFieldDictLink(
        id=str(uuid.uuid4()),
        field_id=field_id,
        dict_id=body.dict_id,
        filter_condition=body.filter_condition,
        is_primary=body.is_primary,
    )
    db.add(link)
    await db.flush()

    return FieldDictLinkResponse(
        id=link.id, field_id=link.field_id, dict_id=link.dict_id,
        dict_name=dict_obj.dict_name,
        filter_condition=link.filter_condition,
        is_primary=link.is_primary, ordering=link.ordering,
        created_at=link.created_at,
    )


@router.put(
    "/field-dict-links/{link_id}",
    response_model=FieldDictLinkResponse,
    summary="更新关联",
)
async def update_field_dict_link(
    link_id: str,
    body: FieldDictLinkUpdate,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    link = await db.get(StandardFieldDictLink, link_id)
    if not link:
        raise HTTPException(404, "关联不存在")

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(link, field, value)

    await db.flush()

    q = select(StandardFieldDictLink).where(StandardFieldDictLink.id == link_id).options(
        selectinload(StandardFieldDictLink.dictionary)
    )
    result = await db.execute(q)
    updated_link = result.scalar_one()

    return FieldDictLinkResponse(
        id=updated_link.id, field_id=updated_link.field_id,
        dict_id=updated_link.dict_id,
        dict_name=updated_link.dictionary.dict_name if updated_link.dictionary else None,
        filter_condition=updated_link.filter_condition,
        is_primary=updated_link.is_primary, ordering=updated_link.ordering,
        created_at=updated_link.created_at,
    )


@router.delete(
    "/field-dict-links/{link_id}",
    status_code=204,
    summary="解除关联",
)
async def delete_field_dict_link(
    link_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    # 使用原生 SQL 验证存在性 — 避免 ORM selectin 级联加载导致崩溃
    result = await db.execute(
        sa_text("SELECT id FROM standard_field_dict_links WHERE id = :lid"),
        {"lid": link_id},
    )
    if not result.scalar_one_or_none():
        raise HTTPException(404, "关联不存在")

    # 原生 SQL 删除 — 彻底绕过 ORM identity map 与 cascade 冲突
    await db.execute(
        sa_text("DELETE FROM standard_field_dict_links WHERE id = :lid"),
        {"lid": link_id},
    )
    await db.flush()


# ══════════════════════════════════════════════════════════════════════════════
# 标准概览摘要（给质检页面用）
# ══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/data-standards-v2/{standard_id}/qc-summary",
    summary="标准概览摘要（含字段/字典/关联）",
)
async def qc_summary(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """返回标准的表→字段→字典关联 + 可用字典列表，供质检页面展示。"""
    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups)
            .selectinload(StandardLayerGroup.children),
        selectinload(DataStandard.layer_groups)
            .selectinload(StandardLayerGroup.tables)
            .selectinload(StandardTable.fields)
            .selectinload(StandardField.dict_links)
            .selectinload(StandardFieldDictLink.dictionary),
        selectinload(DataStandard.standard_dictionaries)
            .selectinload(StandardDictionary.items),
    )
    result = await db.execute(q)
    std = result.scalar_one_or_none()
    if not std:
        raise HTTPException(404, "标准不存在")

    # 收集表→字段
    tables = []
    def _collect(layer):
        for t in layer.tables:
            fields = []
            for f in t.fields:
                dicts = []
                for link in (f.dict_links or []):
                    if link.dictionary:
                        dicts.append({
                            "link_id": link.id,
                            "dict_id": link.dictionary.id,
                            "dict_name": link.dictionary.dict_name,
                            "dict_code": link.dictionary.dict_code,
                            "item_count": len(link.dictionary.items or []),
                            "items": [
                                {"code": it.item_code, "label": it.item_name}
                                for it in (link.dictionary.items or [])[:20]
                            ],
                        })
                fields.append({
                    "field_id": str(f.id),
                    "field_name": f.field_name,
                    "data_type": f.data_type,
                    "length": f.length,
                    "nullable": f.nullable,
                    "is_required": f.is_required,
                    "dict_links": dicts,
                })
            tables.append({
                "table_id": str(t.id),
                "table_name": t.table_name,
                "table_code": t.table_code,
                "geometry_type": t.geometry_type,
                "field_count": len(fields),
                "fields": fields,
            })
        for child in (layer.children or []):
            _collect(child)
    for lg in (std.layer_groups or []):
        _collect(lg)

    # 标准级字典
    std_dicts = []
    for d in (std.standard_dictionaries or []):
        std_dicts.append({
            "dict_id": str(d.id),
            "dict_name": d.dict_name,
            "dict_code": d.dict_code,
            "scope": d.scope,
            "item_count": len(d.items or []),
        })

    # 全局字典（跨标准共享）
    gq = select(StandardDictionary).where(
        StandardDictionary.scope == "global",
        StandardDictionary.standard_id.is_(None),
    ).options(selectinload(StandardDictionary.items))
    gresult = await db.execute(gq)
    global_dicts = []
    for d in gresult.scalars().all():
        global_dicts.append({
            "dict_id": str(d.id),
            "dict_name": d.dict_name,
            "dict_code": d.dict_code,
            "scope": "global",
            "item_count": len(d.items or []),
        })

    # 统计
    total_fields = sum(t["field_count"] for t in tables)
    linked_fields = sum(
        1 for t in tables for f in t["fields"] if f["dict_links"]
    )

    return {
        "standard_id": str(std.id),
        "standard_name": std.name,
        "tables": tables,
        "standard_dictionaries": std_dicts,
        "global_dictionaries": global_dicts,
        "stats": {
            "table_count": len(tables),
            "field_count": total_fields,
            "linked_field_count": linked_fields,
            "dict_count": len(std_dicts) + len(global_dicts),
        },
    }


# ══════════════════════════════════════════════════════════════════════════════
# 版本管理
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/{standard_id}/publish",
    response_model=VersionResponse,
    status_code=201,
    summary="发布标准（创建版本快照）",
)
async def publish_standard(
    standard_id: str,
    body: PublishRequest,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    # 构建快照
    snapshot = await _build_standard_snapshot(db, standard_id)

    # 计算 diff
    prev_version = await _get_previous_version(db, standard_id)
    diff = _compute_diff(prev_version.get("snapshot_data", {}) if prev_version else {}, snapshot)

    # 创建版本记录
    from app.models.source_data import StandardVersion
    version = StandardVersion(
        id=str(uuid.uuid4()),
        standard_id=standard_id,
        api_key_id=api_key.id,
        version_number=std.version,
        version_label=f"v{std.version}",
        snapshot_data=snapshot,
        diff_data=diff,
        change_log=body.change_log,
    )
    db.add(version)

    # 更新标准版本号和状态
    std.version += 1
    std.status = "published"

    await db.flush()

    return version


@router.get(
    "/data-standards-v2/{standard_id}/versions",
    response_model=list[VersionResponse],
    summary="版本历史",
)
async def list_versions(
    standard_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    from app.models.source_data import StandardVersion
    q = select(StandardVersion).where(
        StandardVersion.standard_id == standard_id
    ).order_by(StandardVersion.version_number.desc())

    result = await db.execute(q)
    return result.scalars().all()


@router.get(
    "/data-standards-v2/{standard_id}/versions/{v1}/diff/{v2}",
    response_model=VersionDiff,
    summary="版本对比",
)
async def diff_versions(
    standard_id: str,
    v1: int,
    v2: int,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """对比两个版本的差异。"""
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    from app.models.source_data import StandardVersion
    q1 = select(StandardVersion).where(
        StandardVersion.standard_id == standard_id,
        StandardVersion.version_number == v1,
    ).order_by(StandardVersion.created_at.desc()).limit(1)
    q2 = select(StandardVersion).where(
        StandardVersion.standard_id == standard_id,
        StandardVersion.version_number == v2,
    ).order_by(StandardVersion.created_at.desc()).limit(1)
    r1 = await db.execute(q1)
    r2 = await db.execute(q2)
    ver1 = r1.scalar_one_or_none()
    ver2 = r2.scalar_one_or_none()

    if not ver1:
        raise HTTPException(404, f"版本 {v1} 不存在")
    if not ver2:
        raise HTTPException(404, f"版本 {v2} 不存在")

    snap1 = ver1.snapshot_data or {}
    snap2 = ver2.snapshot_data or {}

    # 深度对比（【S8】自然键对齐 + 版本号噪音剔除）
    diff = _compute_diff(snap1, snap2)
    stats = _diff_entity_stats(diff)
    return VersionDiff(
        from_version=v1, to_version=v2, **diff,
        summary=_diff_summary(stats), stats=stats,
        labels=_collect_diff_labels(snap1, snap2),
    )


def _deep_diff(old, new, path: str = "") -> dict:
    """递归对比两个数据结构（dict/list/值），返回 added/removed/modified。

    【S8】列表分支按自然键对齐而非下标：
      layer_groups/children → group_code（回退 id）
      tables                → table_code（回退 id）
      fields                → field_name（回退 id）
      dictionaries          → dict_name（回退 id）
      items                 → item_code
    路径使用自然键（如 `layer_groups/BG/tables/CTRL_PT/fields/pt_id`），
    中间插入元素不再产生级联 modified 漂移噪音。
    """
    added = {}
    removed = {}
    modified = {}

    # None 处理
    if old is None and new is None:
        return {"added": added, "removed": removed, "modified": modified}
    if old is None:
        return {"added": {path or "(root)": new}, "removed": {}, "modified": {}}
    if new is None:
        return {"added": {}, "removed": {path or "(root)": old}, "modified": {}}

    # 两个都是列表
    if isinstance(old, list) and isinstance(new, list):
        keys = _LIST_KEY_CHAIN.get(path.rsplit("/", 1)[-1])
        if keys:
            # 【S8】按自然键对齐：键相同的元素配对对比，键只在单侧 → added/removed
            def _key(item):
                if not isinstance(item, dict):
                    return None
                for k in keys:
                    v = item.get(k)
                    if v is not None:
                        return str(v)
                return None

            old_map = {k: v for k, v in ((_key(x), x) for x in old) if k}
            new_map = {k: v for k, v in ((_key(x), x) for x in new) if k}
            for key in set(list(old_map) + list(new_map)):
                full_path = f"{path}/{key}" if path else key
                if key not in old_map:
                    added[full_path] = new_map[key]
                elif key not in new_map:
                    removed[full_path] = old_map[key]
                else:
                    sub = _deep_diff(old_map[key], new_map[key], full_path)
                    added.update(sub["added"])
                    removed.update(sub["removed"])
                    modified.update(sub["modified"])
            return {"added": added, "removed": removed, "modified": modified}

        # 通用列表（无自然键）→ 按下标对比（保持旧行为）
        max_len = max(len(old), len(new))
        for i in range(max_len):
            idx_path = f"{path}[{i}]"
            if i >= len(old):
                added[idx_path] = new[i]
            elif i >= len(new):
                removed[idx_path] = old[i]
            else:
                sub = _deep_diff(old[i], new[i], idx_path)
                added.update(sub["added"])
                removed.update(sub["removed"])
                modified.update(sub["modified"])
        return {"added": added, "removed": removed, "modified": modified}

    # 两个都是 dict — 递归键对比
    if isinstance(old, dict) and isinstance(new, dict):
        all_keys = set(list(old.keys()) + list(new.keys()))
        for key in all_keys:
            # 【S8】id/ordering 为派生数据，不参与内容对比
            if key in _IGNORED_KEYS:
                continue
            full_path = f"{path}/{key}" if path else key
            if key not in old:
                added[full_path] = new[key]
            elif key not in new:
                removed[full_path] = old[key]
            else:
                sub = _deep_diff(old[key], new[key], full_path)
                added.update(sub["added"])
                removed.update(sub["removed"])
                modified.update(sub["modified"])
        return {"added": added, "removed": removed, "modified": modified}

    # 类型不同或值不同
    if type(old) != type(new) or old != new:
        modified[path or "(value)"] = {"old": old, "new": new}

    return {"added": added, "removed": removed, "modified": modified}


# 【S8】快照 list 字段 → 自然键链（用于对齐消除漂移）
_LIST_KEY_CHAIN = {
    "layer_groups": ("group_code", "id"),
    "children": ("group_code", "id"),
    "tables": ("table_code", "id"),
    "fields": ("field_name", "id"),
    "dictionaries": ("dict_name", "id"),
    "items": ("item_code",),
}

# 【S8】不参与内容对比的键：id（重建时 UUID 重新生成）、ordering（由位置推导）
_IGNORED_KEYS = {"id", "ordering"}

# 【S8】实体类型（用于实体级统计）
_ENTITY_TYPES = ("layer_groups", "tables", "fields", "dictionaries", "items")
_ENTITY_LABELS = {
    "layer_groups": "层组",
    "tables": "表",
    "fields": "字段",
    "dictionaries": "字典",
    "items": "字典项",
}


def _innermost_entity(path: str):
    """返回路径最内层命中的实体 (type, key)；standard 元信息等返回 (None, None)。"""
    segs = path.split("/")
    last_type, last_key = None, None
    for i, seg in enumerate(segs):
        if seg in _ENTITY_TYPES and i + 1 < len(segs):
            last_type, last_key = seg, segs[i + 1]
    return last_type, last_key


def _diff_entity_stats(diff: dict) -> dict:
    """按实体统计变更数（同实体多条路径去重）：{类型: {added/removed/modified: 数}}。"""
    stats = {t: {"added": 0, "removed": 0, "modified": 0} for t in _ENTITY_TYPES}
    for op in ("added", "removed", "modified"):
        seen = set()
        for path in diff.get(op, {}):
            t, key = _innermost_entity(path)
            if t and key and (t, key) not in seen:
                seen.add((t, key))
                stats[t][op] += 1
    return stats


def _diff_summary(stats: dict) -> list[str]:
    """由实体统计生成中文摘要行，如「新增：表 1、字段 2」。"""
    parts = []
    for op, label in (("added", "新增"), ("modified", "修改"), ("removed", "删除")):
        names = [f"{_ENTITY_LABELS[t]} {stats[t][op]}" for t in _ENTITY_TYPES if stats[t][op]]
        if names:
            parts.append(f"{label}：{'、'.join(names)}")
    return parts if parts else ["无变更"]


# 【S8】实体类型 → 中文名收集（供前端 diff 层级树显示中文名）
def _collect_diff_labels(old_snapshot: dict, new_snapshot: dict) -> dict:
    """收集实体自然键 → 中文名映射。

    返回 {"layer_groups": {group_code: group_name}, "tables": {table_code: table_name},
          "fields": {field_name: field_alias}, "dictionaries": {dict_name: dict_name},
          "items": {item_code: item_name}}。前后快照合并，保证 diff 涉及的
         新实体（仅出现在新快照）也能拿到中文名。
    """
    labels = {"layer_groups": {}, "tables": {}, "fields": {}, "dictionaries": {}, "items": {}}

    def _walk_layer(lg):
        if not isinstance(lg, dict):
            return
        code = lg.get("group_code")
        if code:
            labels["layer_groups"][str(code)] = lg.get("group_name") or str(code)
        for t in lg.get("tables") or []:
            if not isinstance(t, dict):
                continue
            tcode = t.get("table_code")
            if tcode:
                labels["tables"][str(tcode)] = t.get("table_name") or str(tcode)
            for f in t.get("fields") or []:
                if isinstance(f, dict) and f.get("field_name"):
                    labels["fields"][str(f["field_name"])] = f.get("field_alias") or str(f["field_name"])
        for c in lg.get("children") or []:
            _walk_layer(c)

    for snap in (old_snapshot, new_snapshot):
        if not isinstance(snap, dict):
            continue
        for lg in snap.get("layer_groups") or []:
            _walk_layer(lg)
        for d in snap.get("dictionaries") or []:
            if not isinstance(d, dict):
                continue
            dname = d.get("dict_name")
            if dname:
                labels["dictionaries"][str(dname)] = str(dname)
            for it in d.get("items") or []:
                if isinstance(it, dict) and it.get("item_code"):
                    labels["items"][str(it["item_code"])] = it.get("item_name") or str(it["item_code"])
    return labels


@router.post(
    "/data-standards-v2/{standard_id}/rollback/{version_number}",
    response_model=VersionResponse,
    status_code=201,
    summary="回滚到指定版本",
)
async def rollback_version(
    standard_id: str,
    version_number: int,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    std = await db.get(DataStandard, standard_id)
    if not std or not api_key.owns(std):
        raise HTTPException(404, "标准不存在")

    from app.models.source_data import StandardVersion
    q = select(StandardVersion).where(
        StandardVersion.standard_id == standard_id,
        StandardVersion.version_number == version_number,
    ).order_by(StandardVersion.created_at.desc()).limit(1)
    result = await db.execute(q)
    target_version = result.scalar_one_or_none()

    if not target_version:
        raise HTTPException(404, f"版本 {version_number} 不存在")

    # 删除当前标准的所有子记录
    await _delete_standard_children(db, standard_id)

    # 从快照恢复
    if target_version.snapshot_data:
        try:
            await _restore_from_snapshot(db, standard_id, target_version.snapshot_data)
        except Exception as ex:
            # 恢复失败时回滚整个事务
            raise HTTPException(500, f"快照恢复失败: {ex}")

    # 创建回滚版本记录
    new_version_number = std.version
    rollback_version_rec = StandardVersion(
        id=str(uuid.uuid4()),
        standard_id=standard_id,
        api_key_id=api_key.id,
        version_number=new_version_number,
        version_label=f"v{new_version_number}",
        snapshot_data=target_version.snapshot_data,
        diff_data={"rollback_from": std.version, "rollback_to": version_number},
        change_log=f"回滚到 v{version_number}",
        is_rollback=True,
    )
    db.add(rollback_version_rec)

    # 更新标准版本号和状态
    std.version = new_version_number + 1

    await db.flush()

    return rollback_version_rec


# ══════════════════════════════════════════════════════════════════════════════
# 辅助函数
# ══════════════════════════════════════════════════════════════════════════════

async def _get_layer_depth(db: AsyncSession, layer_id: str) -> int:
    """获取层组的当前嵌套深度。"""
    layer = await db.get(StandardLayerGroup, layer_id)
    if not layer:
        return 0

    depth = 0
    current = layer
    while current.parent_id:
        depth += 1
        current = await db.get(StandardLayerGroup, current.parent_id)
        if not current:
            break
    return depth


async def _layer_subtree_height(db: AsyncSession, layer_id: str) -> int:
    """计算以 layer_id 为根的子树高度（层组数）。"""
    children = (await db.execute(
        select(StandardLayerGroup).where(StandardLayerGroup.parent_id == layer_id)
    )).scalars().all()
    if not children:
        return 1
    heights = [await _layer_subtree_height(db, c.id) for c in children]
    return 1 + max(heights)


async def _collect_subtree_ids(db: AsyncSession, layer_id: str) -> set[str]:
    """收集层组子树的所有 id（含自身）——用显式查询逐层展开，避免 async 下懒加载。"""
    ids: set[str] = {layer_id}
    frontier = [layer_id]
    while frontier:
        kids = (await db.execute(
            select(StandardLayerGroup.id).where(
                StandardLayerGroup.parent_id.in_(frontier)
            )
        )).scalars().all()
        kids = [k for k in kids if k not in ids]
        ids.update(kids)
        frontier = kids
    return ids


async def _find_shared_primary_tables(
    db: AsyncSession, layer_id: str
) -> list[str]:
    """B5 删除守卫：查找子树内主归属表中被子树外层组共享引用的表名。"""
    subtree_ids = await _collect_subtree_ids(db, layer_id)
    subtree_tables = (await db.execute(
        select(StandardTable).where(StandardTable.layer_id.in_(subtree_ids))
    )).scalars().all()

    shared: list[str] = []
    for table in subtree_tables:
        other_links = (await db.execute(
            select(StandardLayerGroupTableLink).where(
                StandardLayerGroupTableLink.table_id == table.id,
                StandardLayerGroupTableLink.layer_group_id.notin_(subtree_ids),
            )
        )).scalars().all()
        if other_links:
            shared.append(table.table_name)
    return shared


async def _copy_layer_recursive(
    db: AsyncSession, layer: StandardLayerGroup,
    new_name: str, new_parent_id: str | None,
    target_standard_id: str | None = None, layer_map: dict | None = None,
) -> StandardLayerGroup:
    """递归复制层组。

    S9：target_standard_id 支持跨标准复制（默认同标准）；
    layer_map 记录 源层组 id → 新层组 id，用于将源表的次归属映射到新层组。
    同标准复制保留子树外次归属；跨标准复制仅保留子树内次归属。
    注意：async 下 db.get 不触发 selectin 懒加载，本函数一律用显式查询取关系数据。
    """
    target_standard_id = target_standard_id or layer.standard_id
    layer_map = layer_map or {}
    is_cross_standard = target_standard_id != layer.standard_id

    # 显式加载本层子层组与表（含字段、多挂关联）
    children = (await db.execute(
        select(StandardLayerGroup).where(
            StandardLayerGroup.parent_id == layer.id
        ).order_by(StandardLayerGroup.ordering)
    )).scalars().all()
    tables = (await db.execute(
        select(StandardTable).where(StandardTable.layer_id == layer.id).options(
            selectinload(StandardTable.fields),
            selectinload(StandardTable.table_links),
        ).order_by(StandardTable.ordering)
    )).scalars().all()

    new_layer = StandardLayerGroup(
        id=str(uuid.uuid4()),
        standard_id=target_standard_id,
        parent_id=new_parent_id,
        group_name=new_name,
        group_code=layer.group_code,
        description=layer.description,
        ordering=layer.ordering,
    )
    db.add(new_layer)
    layer_map[layer.id] = new_layer.id

    # 复制子层组
    for child in children:
        await _copy_layer_recursive(
            db, child, child.group_name, new_layer.id, target_standard_id, layer_map
        )

    # 复制表和字段
    for table in tables:
        new_table = StandardTable(
            id=str(uuid.uuid4()),
            layer_id=new_layer.id,
            standard_id=target_standard_id,
            table_name=table.table_name,
            table_code=table.table_code,
            table_type=table.table_type,
            geometry_type=table.geometry_type,
            description=table.description,
            ordering=table.ordering,
        )
        db.add(new_table)
        # 主归属（新层组）
        db.add(_primary_table_link(new_table))

        # S9 复制次归属：跳过主归属，其余按映射/同标准规则保留
        for link in table.table_links:
            if link.is_primary:
                continue
            mapped_id = layer_map.get(link.layer_group_id)
            if mapped_id:
                target_layer_id = mapped_id
            elif not is_cross_standard:
                target_layer_id = link.layer_group_id
            else:
                continue  # 跨标准复制：子树外次归属无法映射，丢弃
            db.add(StandardLayerGroupTableLink(
                id=str(uuid.uuid4()),
                layer_group_id=target_layer_id,
                table_id=new_table.id,
                is_primary=False,
                ordering=link.ordering,
            ))

        for field in table.fields:
            new_field = StandardField(
                id=str(uuid.uuid4()),
                table_id=new_table.id,
                standard_id=target_standard_id,
                field_name=field.field_name,
                field_alias=field.field_alias,
                data_type=field.data_type,
                length=field.length,
                precision=field.precision,
                nullable=field.nullable,
                is_primary_key=field.is_primary_key,
                is_required=field.is_required,
                default_value=field.default_value,
                description=field.description,
                ordering=field.ordering,
            )
            db.add(new_field)

    return new_layer


async def _build_standard_snapshot(db: AsyncSession, standard_id: str) -> dict:
    """构建标准的完整快照。

    使用 populate_existing：导入回传（update/upsert）删除重建后，
    同会话内旧子记录仍驻留 identity map，须让查询结果覆盖之，
    否则快照会读到已被 bulk 删除的旧层组/表/字段。
    """
    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.children),
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.tables)
            .selectinload(StandardTable.fields),
        selectinload(DataStandard.standard_dictionaries).selectinload(StandardDictionary.items),
    ).execution_options(populate_existing=True)
    result = await db.execute(q)
    std = result.scalar_one()

    def layer_to_dict(layer):
        return {
            "id": layer.id,
            "group_name": layer.group_name,
            "group_code": layer.group_code,
            "parent_id": layer.parent_id,
            "tables": [
                {
                    "id": t.id,
                    "table_name": t.table_name,
                    "table_code": t.table_code,
                    "table_type": t.table_type,
                    "geometry_type": t.geometry_type,
                    "table_type_ext": None,
                    "fields": [
                        {
                            "id": f.id,
                            "field_name": f.field_name,
                            "field_alias": getattr(f, "field_alias", None),
                            "field_code": getattr(f, "field_code", None),
                            "data_type": f.data_type,
                            "length": getattr(f, "length", None),
                            "precision": getattr(f, "precision", None),
                            "nullable": getattr(f, "nullable", True),
                            "is_primary_key": getattr(f, "is_primary_key", False),
                            "is_required": getattr(f, "is_required", False),
                            "default_value": getattr(f, "default_value", None),
                            "description": getattr(f, "description", None),
                            "ordering": getattr(f, "ordering", None),
                        }
                        for f in t.fields
                    ],
                }
                for t in layer.tables
            ],
            "children": [layer_to_dict(c) for c in layer.children],
        }

    return {
        "standard": {
            "name": std.name, "code": std.code,
            "category": std.category, "version": std.version,
        },
        "layer_groups": [
            layer_to_dict(lg) for lg in std.layer_groups if lg.parent_id is None
        ],
        "dictionaries": [
            {
                "id": d.id, "dict_name": d.dict_name, "scope": d.scope,
                "items": [{"item_code": i.item_code, "item_name": i.item_name} for i in d.items],
            }
            for d in std.standard_dictionaries
        ],
    }


async def _get_previous_version(db: AsyncSession, standard_id: str) -> dict | None:
    """获取上一版本。"""
    from app.models.source_data import StandardVersion
    q = select(StandardVersion).where(
        StandardVersion.standard_id == standard_id
    ).order_by(StandardVersion.version_number.desc()).limit(1)

    result = await db.execute(q)
    version = result.scalar_one_or_none()
    return {"snapshot_data": version.snapshot_data} if version else None


def _compute_diff(old_snapshot: dict, new_snapshot: dict) -> dict:
    """计算两个快照之间的差异 — 使用深度递归对比（【S8】自然键对齐）。"""
    if not old_snapshot:
        return {"added": new_snapshot, "removed": {}, "modified": {}}
    if not new_snapshot:
        return {"added": {}, "removed": old_snapshot, "modified": {}}
    diff = _deep_diff(old_snapshot, new_snapshot)
    # 【S8】版本号递增是版本记录本身而非内容变更，剔除该噪音
    if "standard/version" in diff.get("modified", {}):
        del diff["modified"]["standard/version"]
    return diff


async def _delete_standard_children(db: AsyncSession, standard_id: str):
    """删除标准的所有子记录（用于回滚）。"""
    # 删除字段-字典关联
    await db.execute(sa_delete(StandardFieldDictLink).where(
        StandardFieldDictLink.field_id.in_(
            select(StandardField.id).where(StandardField.standard_id == standard_id)
        )
    ))

    # 删除字段
    await db.execute(sa_delete(StandardField).where(StandardField.standard_id == standard_id))

    # 删除表
    await db.execute(sa_delete(StandardTable).where(StandardTable.standard_id == standard_id))

    # 删除层组
    await db.execute(sa_delete(StandardLayerGroup).where(StandardLayerGroup.standard_id == standard_id))

    # 删除字典条目
    await db.execute(sa_delete(DictionaryItem).where(
        DictionaryItem.dict_id.in_(
            select(StandardDictionary.id).where(StandardDictionary.standard_id == standard_id)
        )
    ))

    # 删除字典
    await db.execute(sa_delete(StandardDictionary).where(StandardDictionary.standard_id == standard_id))


async def _restore_from_snapshot(db: AsyncSession, standard_id: str, snapshot: dict):
    """从快照恢复标准数据。"""

    def _restore_layer(lg_data: dict, parent_id: str | None = None):
        layer = StandardLayerGroup(
            id=lg_data["id"],
            standard_id=standard_id,
            parent_id=parent_id or lg_data.get("parent_id"),
            group_name=lg_data["group_name"],
            group_code=lg_data.get("group_code"),
        )
        db.add(layer)

        # 恢复表
        for t_data in lg_data.get("tables", []):
            table = StandardTable(
                id=t_data["id"],
                layer_id=layer.id,
                standard_id=standard_id,
                table_name=t_data["table_name"],
                table_code=t_data.get("table_code"),
                table_type=t_data.get("table_type", "spatial"),
                geometry_type=t_data.get("geometry_type"),
            )
            db.add(table)
            # S9 表多分类：快照回滚重建主归属（次归属不进快照，按设计取舍）
            db.add(_primary_table_link(table))

            # 恢复字段
            for f_data in t_data.get("fields", []):
                field = StandardField(
                    id=f_data["id"],
                    table_id=table.id,
                    standard_id=standard_id,
                    field_name=f_data["field_name"],
                    data_type=f_data.get("data_type", "string"),
                    length=f_data.get("length"),
                    precision=f_data.get("precision"),
                    nullable=f_data.get("nullable", True),
                    is_primary_key=f_data.get("is_primary_key", False),
                    is_required=f_data.get("is_required", False),
                    default_value=f_data.get("default_value"),
                    description=f_data.get("description"),
                    ordering=f_data.get("ordering"),
                )
                db.add(field)

        # 恢复子层组（递归）
        for child_data in lg_data.get("children", []):
            _restore_layer(child_data, parent_id=layer.id)

    # 恢复层组树
    for lg_data in snapshot.get("layer_groups", []):
        _restore_layer(lg_data)

    # 恢复字典
    for d_data in snapshot.get("dictionaries", []):
        dict_obj = StandardDictionary(
            id=d_data["id"],
            standard_id=standard_id,
            dict_name=d_data["dict_name"],
            scope=d_data.get("scope", "standard"),
        )
        db.add(dict_obj)

        for i_data in d_data.get("items", []):
            item = DictionaryItem(
                dict_id=dict_obj.id,
                item_code=i_data["item_code"],
                item_name=i_data["item_name"],
            )
            db.add(item)


# ══════════════════════════════════════════════════════════════════════════════
# 导入回传（S7）：mode=create|update|upsert 公共逻辑
# ══════════════════════════════════════════════════════════════════════════════

VALID_IMPORT_MODES = ("create", "update", "upsert")


async def _resolve_import_target(
    db: AsyncSession, api_key: ApiKey, mode: str,
    code: str | None, name: str | None,
) -> DataStandard | None:
    """按 mode 解析导入目标标准。

    - create：恒返回 None（新建）
    - update：按 code（优先）→ name 匹配目标；未命中抛 404
    - upsert：同上；未命中返回 None（新建）

    匹配遵循 api_key 数据范围（scope_clause/owns），超级管理员可匹配任意标准。
    """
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
    """导入更新后：构建新快照 → 对比旧版本 → 写入 StandardVersion → 版本号 +1。

    返回更新后的版本号。整个流程在导入事务内，失败随事务回滚。
    """
    from app.models.source_data import StandardVersion

    # 先做新快照（此时子记录已是导入后的新数据）
    snapshot = await _build_standard_snapshot(db, target.id)
    prev = await _get_previous_version(db, target.id)
    diff = _compute_diff(prev.get("snapshot_data", {}) if prev else {}, snapshot)
    if extra_diff:
        diff = {k: {**diff.get(k, {}), **extra_diff.get(k, {})} for k in ("added", "removed", "modified")}

    version = StandardVersion(
        id=str(uuid.uuid4()),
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
# 多格式导入
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/data-standards-v2/import/json",
    response_model=ImportResult,
    status_code=201,
    summary="JSON 格式导入数据标准",
)
async def import_standard_json(
    body: dict,
    mode: str = Query("create", description="导入模式: create/update/upsert（update/upsert 按 code→name 匹配目标标准并重建）"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 JSON 数据导入数据标准。

    mode 说明:
      - create（默认）: 新建标准；同 (api_key_id, name) 冲突时 409
      - update: 按标准编码/名称匹配目标标准并整体重建；未命中 404
      - upsert: 命中则更新重建，未命中则新建

    JSON 结构:
    {
        "code": "STD_CODE",      # 标准编码（回传匹配键，可选）
        "name": "标准名称",
        "category": "national/industry/custom",
        "description": "...",
        "layer_groups": [
            {
                "group_name": "层组名",
                "group_code": "CODE",
                "tables": [
                    {
                        "table_name": "表名",
                        "table_code": "T_CODE",
                        "table_type": "spatial",
                        "geometry_type": "Point",
                        "fields": [
                            {"field_name": "字段名", "data_type": "string", ...}
                        ]
                    }
                ],
                "children": [...]
            }
        ],
        "dictionaries": [
            {
                "dict_name": "字典名",
                "dict_code": "D_CODE",
                "items": [{"item_code": "A", "item_name": "名称"}]
            }
        ]
    }
    """
    warnings = []

    code = (body.get("code") or None) and str(body.get("code")).strip() or None
    name = body.get("name", "未命名标准") or "未命名标准"
    category = body.get("category", "custom")
    description = body.get("description")

    target = await _resolve_import_target(db, api_key, mode, code, name)
    is_update = target is not None

    if is_update:
        # 更新模式：整体重建（删子记录 → 按新定义重建）→ 版本快照 +1
        std = target
        std.code = code if code is not None else std.code
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        await _delete_standard_children(db, std.id)
        tables_count, fields_count, dicts_count = await _create_json_children(db, std.id, body, warnings, api_key.owner_id)
        await db.flush()
        # 快照查询用 populate_existing 覆盖 identity map 中已删除的旧子记录
        version = await _import_version_snapshot(db, api_key, std, f"JSON 导入更新（{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            layer_groups_count=tables_count, tables_count=tables_count,
            fields_count=fields_count, dictionaries_count=dicts_count,
            warnings=warnings,
            message=f"更新成功：{tables_count} 个表，{fields_count} 个字段，{dicts_count} 个字典（版本 v{version}）",
        )

    # 创建模式
    std = DataStandard(
        id=str(uuid.uuid4()),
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
    """在指定标准下按 JSON 结构创建层组/表/字段/字典，返回 (tables, fields, dicts)。"""
    tables_count = 0
    fields_count = 0

    for lg_data in body.get("layer_groups", []):
        layer = await _create_layer_from_json(db, standard_id, lg_data, None)
        tables_count += _count_tables(lg_data)
        fields_count += _count_fields(lg_data)

    dicts_count = 0
    for d_data in body.get("dictionaries", []):
        dict_obj = StandardDictionary(
            id=str(uuid.uuid4()),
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
                id=str(uuid.uuid4()),
                dict_id=dict_obj.id,
                item_code=item_data.get("item_code", ""),
                item_name=item_data.get("item_name", ""),
                parent_code=item_data.get("parent_code"),
            )
            db.add(item)
        dicts_count += 1

    return tables_count, fields_count, dicts_count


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
    mode: str = Form("create", description="导入模式: create/update/upsert（update/upsert 按 code→name 匹配目标标准并重建）"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 Excel 文件导入数据标准。

    mode 说明:
      - create（默认）: 新建标准；同 (api_key_id, name) 冲突时 409
      - update: 按标准编码/名称匹配目标标准并整体重建；未命中 404
      - upsert: 命中则更新重建，未命中则新建

    支持两种结构（自动识别）：
      1. v2 四 Sheet 模板：标准信息 / 层组定义 / 数据表定义 / 字段定义（完整导入层组/表/几何类型）
      2. 旧扁平结构：每个 Sheet 一张字段表（兼容导入）
    """
    if mode not in VALID_IMPORT_MODES:
        raise HTTPException(400, f"mode 必须是 {'/'.join(VALID_IMPORT_MODES)} 之一")
    if not file.filename or not file.filename.lower().endswith(('.xlsx', '.xls')):
        raise HTTPException(400, "请上传 .xlsx 或 .xls 文件")
    if file.filename.lower().endswith('.xls'):
        # openpyxl 不支持 .xls（旧版二进制格式），明确提示而非静默失败
        raise HTTPException(
            400,
            "旧版 .xls 格式暂不支持（解析器基于 openpyxl，仅支持 .xlsx），请在 Excel 中另存为 .xlsx 后重试",
        )

    # 读取文件内容
    content = await file.read()

    # 解析 Excel（优先 v2 四 Sheet 模板，其次旧扁平结构）
    from app.services.data_standard_parser import (
        parse_standard_excel,
        parse_standard_excel_v2,
    )
    import tempfile
    import os

    # 写入临时文件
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

    # 旧扁平结构：每个 Sheet 一张字段表
    target = await _resolve_import_target(db, api_key, mode, None, name)
    is_update = target is not None

    if is_update:
        std = target
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        std.file_name = file.filename
        await _delete_standard_children(db, std.id)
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

    # 创建模式
    std = DataStandard(
        id=str(uuid.uuid4()),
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
    """旧扁平结构：为每个 Sheet 创建层组 + 表 + 字段。返回 (tables, fields)。"""
    tables_count = 0
    fields_count = 0

    for sheet in sheets:
        layer = StandardLayerGroup(
            id=str(uuid.uuid4()),
            standard_id=standard_id,
            group_name=sheet.sheet_name,
            ordering=tables_count,
        )
        db.add(layer)

        table = StandardTable(
            id=str(uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=sheet.sheet_name,
            table_type="attribute",
        )
        db.add(table)
        # S9 表多分类：主归属
        db.add(_primary_table_link(table))

        for field_def in sheet.fields:
            field = StandardField(
                id=str(uuid.uuid4()),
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
    """按 v2 四 Sheet 模板导入：标准 → 层组树 → 表 → 字段 → 字典。

    mode=create 新建；mode=update/upsert 按 code→name 匹配目标标准并整体重建（删子→重建→版本快照+1）。
    """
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
        await _delete_standard_children(db, std.id)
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

    # 创建模式
    std = DataStandard(
        id=str(uuid.uuid4()),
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
        standard_id=std.id,
        name=std.name,
        mode=mode,
        layer_groups_count=counts["groups"],
        tables_count=counts["tables"],
        fields_count=counts["fields"],
        dictionaries_count=counts["dicts"],
        warnings=v2_result.warnings,
        message=(
            f"导入成功：{counts['groups']} 个层组，{counts['tables']} 个表，"
            f"{counts['fields']} 个字段，{counts['dicts']} 个字典，{counts['items']} 个字典项"
        ),
    )


async def _create_v2_children(db, standard_id: str, v2_result, api_key_id: str | None = None) -> dict:
    """按 v2 解析结果在指定标准下重建层组树/表/字段/字典。

    返回 {"groups", "tables", "fields", "dicts", "items"} 计数。
    """
    tables_count = 0
    fields_count = 0

    # 层组编码 → 对象 映射，用于表归属与父子层级
    group_map: dict[str, StandardLayerGroup] = {}
    group_children: dict[str, list[V2GroupDef]] = {}

    for g_def in v2_result.groups:
        group = StandardLayerGroup(
            id=str(uuid.uuid4()),
            standard_id=standard_id,
            group_name=g_def.group_name,
            group_code=g_def.group_code or None,
            description=g_def.description,
        )
        db.add(group)
        group_map[g_def.group_code] = group
        if g_def.parent_code:
            group_children.setdefault(g_def.parent_code, []).append(g_def)

    # 建立父子关系（编码匹配，最多一层；找不到父级则挂根）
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

    # 表与字段
    table_map: dict[str, StandardTable] = {}
    fallback_group: StandardLayerGroup | None = None  # 层组编码未匹配时的兜底组
    for t_def in v2_result.tables:
        layer = group_map.get(t_def.layer_code)
        if layer is None and fallback_group is None:
            fallback_group = StandardLayerGroup(
                id=str(uuid.uuid4()),
                standard_id=standard_id,
                group_name="未分组",
                description="导入时层组编码未匹配的表自动归入此组",
            )
            db.add(fallback_group)
            v2_result.warnings.append(
                f"表 '{t_def.table_name}' 的层组编码 '{t_def.layer_code}' 未在「层组定义」中声明，已归入「未分组」"
            )
        table = StandardTable(
            id=str(uuid.uuid4()),
            standard_id=standard_id,
            layer_id=(layer or fallback_group).id,
            table_name=t_def.table_name,
            table_code=t_def.table_code or None,
            table_type=t_def.table_type if t_def.table_type in ("spatial", "attribute") else "attribute",
            geometry_type=t_def.geometry_type,
            description=t_def.description,
        )
        db.add(table)
        # S9 表多分类：主归属
        db.add(_primary_table_link(table))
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
            id=str(uuid.uuid4()),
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

    # 【S6】字典导入：按 dict_code 聚合创建标准字典 + 字典项
    dict_count = 0
    item_count = 0
    for d_def in v2_result.dictionaries:
        dict_obj = StandardDictionary(
            id=str(uuid.uuid4()),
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
                id=str(uuid.uuid4()),
                dict_id=dict_obj.id,
                item_code=item_code,
                item_name=item_name or item_code,
                ordering=i,
            ))
            item_count += 1

    return {"groups": len(v2_result.groups), "tables": tables_count,
            "fields": fields_count, "dicts": dict_count, "items": item_count}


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
    mode: str = Form("create", description="导入模式: create/update/upsert（update/upsert 按 name 匹配目标标准并重建）"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """从 CSV 文件导入数据标准。每个 CSV 文件对应一个数据表。

    mode 说明:
      - create（默认）: 新建标准；同 (api_key_id, name) 冲突时 409
      - update: 按标准名称匹配目标标准并整体重建；未命中 404
      - upsert: 命中则更新重建，未命中则新建
    """
    import csv
    import io

    if mode not in VALID_IMPORT_MODES:
        raise HTTPException(400, f"mode 必须是 {'/'.join(VALID_IMPORT_MODES)} 之一")

    target = await _resolve_import_target(db, api_key, mode, None, name)
    is_update = target is not None

    if is_update:
        std = target
        std.name = name
        std.description = description if description is not None else std.description
        std.category = category if category != "custom" else std.category
        await _delete_standard_children(db, std.id)
        tables_count, fields_count, warnings = await _create_csv_children(db, std.id, files)
        await db.flush()
        version = await _import_version_snapshot(db, api_key, std, f"CSV 导入更新（{mode}）")
        await db.flush()
        return ImportResult(
            standard_id=std.id, name=std.name, mode=mode, updated=True, version=version,
            tables_count=tables_count, fields_count=fields_count, warnings=warnings,
            message=f"更新成功：{tables_count} 个表，{fields_count} 个字段（版本 v{version}）",
        )

    # 创建模式
    std = DataStandard(
        id=str(uuid.uuid4()),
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
        standard_id=std.id,
        name=std.name,
        mode=mode,
        tables_count=tables_count,
        fields_count=fields_count,
        warnings=warnings,
        message=f"导入成功：{tables_count} 个表，{fields_count} 个字段",
    )


async def _create_csv_children(db, standard_id: str, files) -> tuple[int, int, list[str]]:
    """CSV 导入：每个 CSV 文件 → 层组 + 表 + 字段。返回 (tables, fields, warnings)。"""
    import csv
    import io

    tables_count = 0
    fields_count = 0
    warnings = []

    for file in files:
        if not file.filename or not file.filename.endswith('.csv'):
            warnings.append(f"跳过非 CSV 文件: {file.filename}")
            continue

        content = await file.read()
        text = content.decode('utf-8-sig')  # 处理 BOM
        reader = csv.reader(io.StringIO(text))
        rows = list(reader)

        if not rows:
            warnings.append(f"空文件: {file.filename}")
            continue

        # 第一行为表名，第二行为字段名
        table_name = file.filename.replace('.csv', '')
        field_names = rows[0] if rows else []

        # 创建层组
        layer = StandardLayerGroup(
            id=str(uuid.uuid4()),
            standard_id=standard_id,
            group_name=f"导入层组 - {table_name}",
            ordering=tables_count,
        )
        db.add(layer)

        # 创建表
        table = StandardTable(
            id=str(uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=table_name,
            table_type="attribute",
        )
        db.add(table)
        # S9 表多分类：主归属
        db.add(_primary_table_link(table))

        # 创建字段
        for idx, field_name in enumerate(field_names):
            field = StandardField(
                id=str(uuid.uuid4()),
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
    # 生成简单的 Excel 模板
    import openpyxl
    wb = openpyxl.Workbook()

    # Sheet 1: 标准信息
    ws1 = wb.active
    ws1.title = "标准信息"
    ws1.append(["字段名", "值"])
    ws1.append(["标准名称", "示例标准"])
    ws1.append(["标准编码", "STD_CODE"])
    ws1.append(["分类", "custom"])
    ws1.append(["描述", "标准描述"])

    # Sheet 2: 层组定义
    ws2 = wb.create_sheet("层组定义")
    ws2.append(["层组名", "层组编码", "父级编码", "描述"])
    ws2.append(["基础地理要素", "BG", "", "基础地理控制点"])

    # Sheet 3: 数据表定义
    ws3 = wb.create_sheet("数据表定义")
    ws3.append(["层组编码", "表名", "表编码", "表类型", "几何类型", "描述"])
    ws3.append(["BG", "控制点", "CTRL_PT", "spatial", "Point", "各级控制点"])

    # Sheet 4: 字段定义
    ws4 = wb.create_sheet("字段定义")
    ws4.append(["表编码", "字段名", "中文名", "数据类型", "长度", "精度", "必填", "主键", "描述"])
    ws4.append(["CTRL_PT", "pt_id", "点号", "string", "20", "", "是", "是", "唯一标识"])
    ws4.append(["CTRL_PT", "pt_name", "点名", "string", "50", "", "是", "", "控制点名称"])

    # Sheet 5: 字典定义（S6 新增）
    ws5 = wb.create_sheet("字典定义")
    ws5.append(["字典编码", "字典名称", "适用范围", "字典项编码", "字典项名称", "描述"])
    ws5.append(["PT_TYPE", "点类型", "standard", "A", "平面点", "点类型字典"])
    ws5.append(["PT_TYPE", "点类型", "standard", "B", "高程点", ""])

    # 保存到内存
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
    import csv

    # 创建 ZIP 文件
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        # 控制点表
        ctrl_csv = io.StringIO()
        writer = csv.writer(ctrl_csv)
        writer.writerow(["pt_id", "pt_name", "pt_type", "x_coord", "y_coord"])
        writer.writerow(["001", "控制点1", "GPS", "123.456", "45.678"])
        zf.writestr("控制点.csv", ctrl_csv.getvalue())

        # 水准点表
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

    # 加载完整数据
    q = select(DataStandard).where(DataStandard.id == standard_id).options(
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.children),
        selectinload(DataStandard.layer_groups).selectinload(StandardLayerGroup.tables)
            .selectinload(StandardTable.fields),
        selectinload(DataStandard.standard_dictionaries).selectinload(StandardDictionary.items),
    )
    result = await db.execute(q)
    std = result.scalar_one()

    if format == "json":
        # 构建 JSON（仅根层组在顶层，子层组递归进 children，避免重复）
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

        # 标准信息
        ws = wb.active
        ws.title = "标准信息"
        ws.append(["字段名", "值"])
        ws.append(["标准名称", std.name])
        ws.append(["标准编码", std.code or ""])
        ws.append(["分类", std.category])
        ws.append(["描述", std.description or ""])

        # 【S6】层组编码索引（含子层组）：parent_id(UUID) → 父层组编码，供「父级编码」列引用
        group_code_by_id: dict[str, str] = {}
        for lg in std.layer_groups:
            group_code_by_id[lg.id] = lg.group_code or ""

        # 【S6】层组定义 — 与模板/解析器对齐：层组名 | 层组编码 | 父级编码 | 描述
        ws2 = wb.create_sheet("层组定义")
        ws2.append(["层组名", "层组编码", "父级编码", "描述"])
        for lg in std.layer_groups:
            parent_code = group_code_by_id.get(str(lg.parent_id), "") if lg.parent_id else ""
            ws2.append([lg.group_name, lg.group_code or "", parent_code, lg.description or ""])

        # 【S6】数据表定义 — 与模板/解析器对齐：层组编码 | 表名 | 表编码 | 表类型 | 几何类型 | 描述
        ws3 = wb.create_sheet("数据表定义")
        ws3.append(["层组编码", "表名", "表编码", "表类型", "几何类型", "描述"])
        for lg in std.layer_groups:
            for t in lg.tables:
                ws3.append([lg.group_code or "", t.table_name, t.table_code or "",
                            t.table_type, t.geometry_type or "", t.description or ""])

        # 【S6】字段定义 — 与模板/解析器对齐：表编码 | 字段名 | 中文名 | 数据类型 | 长度 | 精度 | 必填 | 主键 | 描述
        ws4 = wb.create_sheet("字段定义")
        ws4.append(["表编码", "字段名", "中文名", "数据类型", "长度", "精度", "必填", "主键", "描述"])
        for lg in std.layer_groups:
            for t in lg.tables:
                for f in t.fields:
                    ws4.append([t.table_code or "", f.field_name, f.field_alias or "", f.data_type,
                               f.length or "", f.precision or "", "是" if f.is_required else "",
                               "是" if f.is_primary_key else "", f.description or ""])

        # 【S6】字典定义（新增）— 字典编码 | 字典名称 | 适用范围 | 字典项编码 | 字典项名称 | 描述
        # 每字典至少一行；有字典项时展开为多行（重复字典信息，解析器按 dict_code 聚合）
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
    """生成安全的 Content-Disposition 头（支持中文文件名）。

    中文文件名在 latin-1 编码下会抛 UnicodeEncodeError，导致 500；
    使用 RFC 5987 的 filename* 扩展携带 UTF-8 文件名，fallback 用 ASCII 名。
    """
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


async def _create_layer_from_json(
    db: AsyncSession, standard_id: str,
    lg_data: dict, parent_id: str | None
) -> StandardLayerGroup:
    """从 JSON 数据创建层组（递归）。"""
    layer = StandardLayerGroup(
        id=str(uuid.uuid4()),
        standard_id=standard_id,
        parent_id=parent_id,
        group_name=lg_data.get("group_name", "未命名层组"),
        group_code=lg_data.get("group_code"),
        description=lg_data.get("description"),
    )
    db.add(layer)

    # 创建表
    for t_data in lg_data.get("tables", []):
        table = StandardTable(
            id=str(uuid.uuid4()),
            layer_id=layer.id,
            standard_id=standard_id,
            table_name=t_data.get("table_name", "未命名表"),
            table_code=t_data.get("table_code"),
            table_type=t_data.get("table_type", "spatial"),
            geometry_type=t_data.get("geometry_type"),
        )
        db.add(table)
        # S9 表多分类：主归属
        db.add(_primary_table_link(table))

        # 创建字段
        for f_data in t_data.get("fields", []):
            field = StandardField(
                id=str(uuid.uuid4()),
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

    # 递归创建子层组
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


# ── 自动创建标准表（从上传文件的 field_schema） ──────────────────────────────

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
    """根据上传文件的 field_schema 自动创建标准层组 + 标准表 + 标准字段。

    典型流程：
    1. 上传文件 → 格式检测 → 得到 field_schema
    2. 调用此端点 → 自动创建标准表定义
    3. 将文件的 standard_table_id 指向新创建的标准表
    """
    from app.models.stored_file import StoredFile
    from app.services.structure_analyzer import auto_create_standard_from_schema

    # 验证文件存在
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

    # 调用结构分析器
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
