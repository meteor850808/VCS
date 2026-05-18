"""Celery 实例配置。"""

from celery import Celery
from app.config import settings

celery_app = Celery(
    "vcs",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_default_queue="vector_conversion",
)
