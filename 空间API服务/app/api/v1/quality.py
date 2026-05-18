"""数据质量检查 API。"""

import uuid
from pathlib import Path

import aiofiles
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.deps import authenticated
from app.db.session import get_db
from app.models.api_key import ApiKey
from app.models.quality_report import QualityReport
from app.schemas.conversion import QualityReportBrief, QualityReportDetail
from app.services.quality_checker import check_quality, generate_html_report, generate_json_report

router = APIRouter()


@router.post(
    "/quality/check",
    response_model=QualityReportDetail,
    status_code=status.HTTP_200_OK,
    summary="对单个文件执行质量检查",
)
async def run_quality_check(
    file: UploadFile = File(..., description="待检查的矢量文件"),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    report_id = str(uuid.uuid4())
    upload_dir = Path(settings.upload_dir) / "quality" / report_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = str(upload_dir / file.filename)

    content = await file.read()
    async with aiofiles.open(file_path, 'wb') as f:
        await f.write(content)

    result = check_quality(file_path)

    report_dir = Path(settings.quality_report_dir) / report_id
    report_dir.mkdir(parents=True, exist_ok=True)

    html_path = str(report_dir / "report.html")
    json_path = str(report_dir / "report.json")

    generate_html_report(result, html_path)
    generate_json_report(result, json_path)

    report = QualityReport(
        id=report_id,
        api_key_id=api_key.id,
        file_name=file.filename,
        detected_format=result.detected_format,
        total_features=result.total_features,
        total_fields=result.total_fields,
        completeness_score=result.completeness_score,
        missing_fields=result.missing_fields,
        null_value_counts=result.null_value_counts,
        critical_fields_status=result.critical_fields_status,
        issues=[
            {"severity": i.severity, "field": i.field, "issue_type": i.issue_type,
             "message": i.message, "affected_count": i.affected_count}
            for i in (result.issues or [])
        ],
        html_report_path=html_path,
        json_report_path=json_path,
    )
    db.add(report)
    await db.commit()

    return QualityReportDetail(
        id=report.id,
        file_name=report.file_name,
        detected_format=report.detected_format,
        total_features=report.total_features,
        total_fields=report.total_fields,
        completeness_score=report.completeness_score,
        missing_fields=report.missing_fields,
        null_value_counts=report.null_value_counts,
        critical_fields_status=report.critical_fields_status,
        issues=report.issues,
        html_report_path=report.html_report_path,
        json_report_path=report.json_report_path,
        created_at=report.created_at,
    )


@router.get("/quality/{report_id}", response_model=QualityReportDetail, summary="查询质量报告详情")
async def get_quality_report(
    report_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    result = await db.execute(
        select(QualityReport).where(
            QualityReport.id == report_id,
            QualityReport.api_key_id == api_key.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在或无权限访问")
    return report


@router.get("/quality/{report_id}/html", response_class=HTMLResponse, summary="查看 HTML 质量报告")
async def get_quality_report_html(
    report_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    result = await db.execute(
        select(QualityReport).where(
            QualityReport.id == report_id,
            QualityReport.api_key_id == api_key.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report or not report.html_report_path:
        raise HTTPException(status_code=404, detail="HTML 报告不存在")
    try:
        with open(report.html_report_path, encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="报告文件已丢失")


@router.get("/quality/{report_id}/json", summary="下载 JSON 质量报告")
async def get_quality_report_json(
    report_id: str,
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    result = await db.execute(
        select(QualityReport).where(
            QualityReport.id == report_id,
            QualityReport.api_key_id == api_key.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report or not report.json_report_path:
        raise HTTPException(status_code=404, detail="JSON 报告不存在")
    return FileResponse(report.json_report_path, media_type="application/json", filename="quality_report.json")


@router.get("/quality", response_model=list[QualityReportBrief], summary="查询质量报告列表")
async def list_quality_reports(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    api_key: ApiKey = Depends(authenticated),
):
    query = (
        select(QualityReport)
        .where(QualityReport.api_key_id == api_key.id)
        .order_by(QualityReport.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result = await db.execute(query)
    reports = result.scalars().all()
    return [
        QualityReportBrief(
            id=r.id,
            file_name=r.file_name,
            detected_format=r.detected_format,
            completeness_score=r.completeness_score,
            total_features=r.total_features,
            total_fields=r.total_fields,
            issues_count=len(r.issues or []),
            created_at=r.created_at,
        )
        for r in reports
    ]
