"""
转换任务 API
POST /api/v1/convert          — 上传文件，提交转换任务
GET  /api/v1/jobs/{job_id}    — 查询任务状态与结果
GET  /api/v1/jobs             — 分页查询任务列表
DELETE /api/v1/jobs/{job_id}  — 取消/删除任务
POST /api/v1/detect           — 格式预检
GET  /api/v1/capabilities     — 查询支持格式与坐标系
"""

import uuid
from pathlib import Path
from typing import Optional

import aiofiles
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.deps import authenticated
from app.db.session import get_db
from app.models.api_key import ApiKey
from app.models.conversion_job import ConversionJob, JobStatus
from app.schemas.conversion import (
    FormatDetectionResponse, FieldSchemaResponse, JobBrief, JobDetail, JobSubmitResponse,
)
from app.services.crs_transform import get_supported_crs_list
from app.services.format_detection import detect_format
from app.workers.celery_app import celery_app
from app.workers.tasks import run_conversion

router = APIRouter()

OUTPUT_SUFFIX_MAP = {
    'GeoJSON': '.geojson', 'SHP': '.shp', 'GPKG': '.gpkg',
    'KML': '.kml', 'GML': '.gml', 'DXF': '.dxf',
}


@router.post(
    "/convert",
    response_model=JobSubmitResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="上传矢量文件并提交转换任务",
)
async def submit_conversion(
    file: UploadFile = File(..., description="矢量文件（SHP/GeoJSON/KML/KMZ/DXF/...）"),
    dst_crs: str = Form(..., description="目标坐标系，如 EPSG:4490 或 国家2000"),
    output_format: str = Form("GeoJSON"),
    src_crs: Optional[str] = Form(None),
    select_fields: Optional[str] = Form(None, description="逗号分隔字段名，如 NAME,CODE"),
    where_clause: Optional[str] = Form(None),
    repair_strategy: str = Form("auto_fix"),
    script_type: str = Form("ogr2ogr"),
    target_encoding: str = Form("UTF-8"),
    run_sandbox: bool = Form(True),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    # 检查文件大小
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    content = await file.read()
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过限制 {settings.max_upload_size_mb} MB",
        )

    # 保存上传文件
    job_id = str(uuid.uuid4())
    upload_dir = Path(settings.upload_dir) / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    input_path = str(upload_dir / file.filename)

    async with aiofiles.open(input_path, 'wb') as f:
        await f.write(content)

    out_name = Path(file.filename).stem + OUTPUT_SUFFIX_MAP.get(output_format, '.geojson')
    output_path = str(Path(settings.output_dir) / job_id / out_name)

    # 解析 select_fields
    fields_list = [f.strip() for f in select_fields.split(',')] if select_fields else None

    # 写入 DB
    job = ConversionJob(
        id=job_id,
        api_key_id=api_key.id,
        original_filename=file.filename,
        input_path=input_path,
        output_path=output_path,
        src_crs=src_crs,
        dst_crs=dst_crs,
        output_format=output_format,
        select_fields=fields_list,
        where_clause=where_clause,
        repair_strategy=repair_strategy,
        script_type=script_type,
        target_encoding=target_encoding,
        status=JobStatus.PENDING,
    )
    db.add(job)
    await db.commit()

    # 提交 Celery 任务
    run_conversion.apply_async(args=[job_id], task_id=job_id)

    return JobSubmitResponse(
        job_id=job_id,
        status=JobStatus.PENDING,
        message=f"任务已提交，使用 GET /api/v1/jobs/{job_id} 查询进度",
    )


@router.get("/jobs/{job_id}", response_model=JobDetail, summary="查询转换任务详情")
async def get_job(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    result = await db.execute(
        select(ConversionJob).where(
            ConversionJob.id == job_id,
            ConversionJob.api_key_id == api_key.id,
        )
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或无权限访问")
    return job


@router.get("/jobs", response_model=list[JobBrief], summary="查询任务列表（分页）")
async def list_jobs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: Optional[str] = Query(None, alias="status"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    query = select(ConversionJob).where(ConversionJob.api_key_id == api_key.id)
    if status_filter:
        query = query.where(ConversionJob.status == status_filter)
    query = query.order_by(ConversionJob.created_at.desc())
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    return result.scalars().all()


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_job(
    job_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    result = await db.execute(
        select(ConversionJob).where(
            ConversionJob.id == job_id,
            ConversionJob.api_key_id == api_key.id,
        )
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.status in (JobStatus.RUNNING,):
        celery_app.control.revoke(job.celery_task_id, terminate=True)
    job.status = JobStatus.CANCELLED
    await db.commit()


@router.post("/detect", response_model=FormatDetectionResponse, summary="格式预检（不上传全量文件）")
async def detect_file_format(
    file: UploadFile = File(..., description="待检测的矢量文件（仅读取头部）"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    """上传文件并执行格式检测，返回格式名、编码、CRS、字段 schema 等。"""
    content = await file.read()
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"文件超过限制 {settings.max_upload_size_mb} MB")

    tmp_dir = Path(settings.upload_dir) / "detect"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = str(tmp_dir / file.filename)
    async with aiofiles.open(tmp_path, 'wb') as f:
        await f.write(content)

    try:
        result = detect_format(tmp_path)
        return FormatDetectionResponse(
            format_name=result.format_name,
            encoding=result.encoding,
            crs_info=result.crs_info,
            confidence=result.confidence,
            magic_bytes=result.magic_bytes,
            attribute_schema=[
                FieldSchemaResponse(name=f.name, field_type=f.field_type, nullable=f.nullable)
                for f in result.attribute_schema
            ],
            feature_count=result.feature_count,
        )
    finally:
        try:
            Path(tmp_path).unlink()
        except Exception:
            pass


@router.get("/capabilities", summary="查询服务支持的格式与坐标系")
async def get_capabilities():
    return {
        "input_formats":  ["SHP", "GeoJSON", "KML", "KMZ", "GML", "DWG", "DXF", "DGN", "TAB", "GPKG"],
        "output_formats": ["SHP", "GeoJSON", "GML", "GPKG", "KML", "DXF"],
        "supported_crs":  get_supported_crs_list(),
        "encodings":      ["UTF-8", "GBK", "GB2312（自动检测）"],
        "script_types":   ["ogr2ogr", "python_fiona"],
        "repair_strategies": ["auto_fix", "isolate", "drop", "raise"],
    }
