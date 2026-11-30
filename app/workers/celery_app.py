
from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "ai_knowledge_base",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=["app.workers.tasks"]  # must match the real folder: app/workers/tasks.py

)

celery_app.conf.update(
    # Serialization
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    # Time
    timezone="UTC",
    enable_utc=True,
    # Results
    task_track_started=True,
    result_expires=3600,
    # Connection
    broker_connection_retry_on_startup=True,
    # Reliability: a crashed worker must not lose a document job
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    # Time limits: soft raises an exception first, hard kills the task
    task_soft_time_limit=12 * 60,
    task_time_limit=15 * 60,
    # Redis re-delivers unacked tasks after this; must be LONGER than task_time_limit
    broker_transport_options={"visibility_timeout": 20 * 60},
)