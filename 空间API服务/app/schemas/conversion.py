"""Pydantic 请求/响应模型。"""

from datetime import datetime
from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    postgres: str
    redis: str


class JobSubmitResponse(BaseModel):
    job_id: str
    status: str
    message: str


class JobBrief(BaseModel):
    id: str
    original_filename: str
    status: str
    output_format: str
    progress: float | None = None
    current_step: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


class JobDetail(BaseModel):
    id: str
    original_filename: str
    status: str
    output_format: str
    input_path: str
    output_path: str | None = None
    src_crs: str | None = None
    dst_crs: str
    detected_format: str | None = None
    detected_crs: str | None = None
    detection_confidence: float | None = None
    generated_script: str | None = None
    feature_count_input: int | None = None
    feature_count_output: int | None = None
    feature_fixed: int | None = None
    feature_dropped: int | None = None
    error_message: str | None = None
    warnings: list | None = None
    sandbox_stdout: str | None = None
    sandbox_stderr: str | None = None
    batch_job_id: str | None = None
    quality_report_id: str | None = None
    progress: float | None = None
    current_step: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_seconds: float | None = None

    class Config:
        from_attributes = True


# ── 批量任务 ──────────────────────────────────────────────────────────────────

class BatchJobSubmitResponse(BaseModel):
    batch_job_id: str
    status: str
    file_count: int
    message: str


class BatchJobBrief(BaseModel):
    id: str
    name: str
    status: str
    total_count: int
    success_count: int
    failed_count: int
    output_format: str
    created_at: datetime

    class Config:
        from_attributes = True


class BatchJobDetail(BaseModel):
    id: str
    name: str
    status: str
    output_format: str
    dst_crs: str
    total_count: int
    success_count: int
    failed_count: int
    cancelled_count: int
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_seconds: float | None = None

    class Config:
        from_attributes = True


# ── 质量报告 ──────────────────────────────────────────────────────────────────

class QualityReportBrief(BaseModel):
    id: str
    file_name: str
    detected_format: str
    completeness_score: float
    total_features: int
    total_fields: int
    issues_count: int = 0
    created_at: datetime

    class Config:
        from_attributes = True


class QualityReportDetail(BaseModel):
    id: str
    job_id: str | None = None
    batch_job_id: str | None = None
    file_name: str
    detected_format: str
    total_features: int
    total_fields: int
    completeness_score: float
    missing_fields: list | None = None
    null_value_counts: dict | None = None
    critical_fields_status: dict | None = None
    issues: list | None = None
    html_report_path: str | None = None
    json_report_path: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


# ── 格式检测 ──────────────────────────────────────────────────────────────────

class FieldSchemaResponse(BaseModel):
    name: str
    field_type: str
    nullable: bool = True


class FormatDetectionResponse(BaseModel):
    format_name: str
    encoding: str
    crs_info: str | None = None
    confidence: float
    magic_bytes: str | None = None
    attribute_schema: list[FieldSchemaResponse] = []
    feature_count: int | None = None


# ── WebSocket 消息 ────────────────────────────────────────────────────────────

class WSMessage(BaseModel):
    type: str
    job_id: str | None = None
    batch_job_id: str | None = None
    status: str | None = None
    progress: float | None = None
    step: str | None = None
    step_index: int | None = None
    total_steps: int | None = None
    message: str | None = None
    timestamp: datetime = None
