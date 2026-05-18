"""质量报告 ORM 模型。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class QualityReport(Base):
    __tablename__ = "quality_reports"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    batch_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    api_key_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    file_name: Mapped[str] = mapped_column(String(512), nullable=False)
    detected_format: Mapped[str] = mapped_column(String(64), nullable=False)
    total_features: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_fields: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completeness_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    missing_fields: Mapped[list | None] = mapped_column(JSON, nullable=True)
    null_value_counts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    critical_fields_status: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    issues: Mapped[list | None] = mapped_column(JSON, nullable=True)
    html_report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    json_report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
