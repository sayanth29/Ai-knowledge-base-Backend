from __future__ import annotations


import asyncio
import logging
from uuid import UUID

from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

@celery_app.task
def ping() ->str:
    """Smoke test: proves Redis, the worker and the config are connected"""
    return "pong"
    
@celery_app.task(
    bind=True,
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3}
)

def process_document(document_id:UUID) -> None:
    """Process one uploaded PDF. Pass only the ID,reload everything from the DB"""
