from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from uuid import UUID

import pymupdf
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select


from app.models.document import Document, DocumentStatus
from app.storage.s3 import S3Storage, S3StorageError
from app.workers.celery_app import celery_app
from app.workers.db import WorkerSession

logger = logging.getLogger(__name__)

# --------------c-------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

MAX_PAGES = 300
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 5
RETRY_BACKOFF_MAX = 60
MAX_PROCESSING_ERROR_LENGTH = 2000

RETRYABLE_EXCEPTIONS = (
    S3StorageError,
    ConnectionError,
    TimeoutError,
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class PermanentProcessingError(Exception):
    """Non-retryable input or validation failure safe to surface to the user."""


# ---------------------------------------------------------------------------
# PDF Extraction
# ---------------------------------------------------------------------------

def _extract_pdf(path: Path) -> tuple[int, list[tuple[int, str]]]:
    """Blocking extraction returning (page_count, [(page_number, text), ...])."""
    try:
        pdf = pymupdf.open(path)
    except Exception as exc:
        raise PermanentProcessingError("Could not read this PDF file.") from exc

    with pdf:
        if pdf.needs_pass:
            raise PermanentProcessingError("Password-protected PDFs are not supported.")

        page_count = pdf.page_count
        if page_count > MAX_PAGES:
            raise PermanentProcessingError(
                f"PDF exceeds the maximum limit of {MAX_PAGES} pages."
            )

        pages: list[tuple[int, str]] = []
        for page_number, page in enumerate(pdf, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append((page_number, text))

    if not pages:
        raise PermanentProcessingError(
            "No extractable text found. Scanned PDFs are not supported yet."
        )

    return page_count, pages


# ---------------------------------------------------------------------------
# Database Operations
# ---------------------------------------------------------------------------

async def _claim_document(document_id: UUID) -> str | None:
    """Lock row, mark as PROCESSING, and return S3 key (or None to skip)."""
    async with WorkerSession() as db:
        result = await db.execute(
            select(Document)
            .where(Document.id == document_id)
            .with_for_update()
        )
        document = result.scalar_one_or_none()

        if document is None:
            logger.warning("Skipping missing document: %s", document_id)
            return None

        # PROCESSING is allowed so re-delivered jobs after a worker crash can resume
        if document.status in {DocumentStatus.READY, DocumentStatus.DELETING}:
            logger.info(
                "Skipping document %s with status %s",
                document_id,
                document.status.value,
            )
            return None

        storage_key = document.storage_key
        document.status = DocumentStatus.PROCESSING
        document.processing_error = None
        await db.commit()

        logger.info("Document marked PROCESSING: %s", document_id)
        return storage_key


async def _mark_failed(document_id: UUID, message: str) -> None:
    """Persist FAILED status without overwriting DELETING."""
    try:
        async with WorkerSession() as db:
            result = await db.execute(
                select(Document)
                .where(Document.id == document_id)
                .with_for_update()
            )
            document = result.scalar_one_or_none()

            if document is None or document.status == DocumentStatus.DELETING:
                return

            document.status = DocumentStatus.FAILED
            document.processing_error = message[:MAX_PROCESSING_ERROR_LENGTH]
            await db.commit()
            logger.error("Document marked FAILED: %s", document_id)
    except Exception:
        logger.exception("Could not update FAILED status for document %s", document_id)


async def _save_extraction_metadata(document_id: UUID, page_count: int) -> bool:
    """Persist page count; return False if deleted mid-flight."""
    async with WorkerSession() as db:
        result = await db.execute(
            select(Document)
            .where(Document.id == document_id)
            .with_for_update()
        )
        document = result.scalar_one_or_none()

        if document is None or document.status == DocumentStatus.DELETING:
            return False

        document.page_count = page_count
        await db.commit()
        return True


# ---------------------------------------------------------------------------
# Main Document Processing
# ---------------------------------------------------------------------------

async def _process_document_async(document_id: UUID) -> dict:
    """Download PDF from S3, extract text, and update metadata."""
    storage_key = await _claim_document(document_id)
    if storage_key is None:
        return {"status": "SKIPPED", "document_id": str(document_id)}

    try:
        with tempfile.TemporaryDirectory(prefix="rag-document-") as temp_dir:
            pdf_path = Path(temp_dir) / "document.pdf"
            await S3Storage().download_file(key=storage_key, destination=pdf_path)
            logger.info("PDF downloaded from S3: %s", document_id)

            page_count, pages = await asyncio.to_thread(_extract_pdf, pdf_path)

        saved = await _save_extraction_metadata(document_id, page_count)
        if not saved:
            logger.info("Document deleted during extraction: %s", document_id)
            return {"status": "SKIPPED", "document_id": str(document_id)}

        # TODO Stage 2: Chunk `pages` and generate embeddings.
        # TODO Stage 3: Delete stale vectors, upsert to Qdrant, then set READY.

        logger.info(
            "PDF extraction completed: document_id=%s pages=%s text_pages=%s characters=%s",
            document_id,
            page_count,
            len(pages),
            sum(len(text) for _, text in pages),
        )

        return {
            "status": "EXTRACTED",
            "document_id": str(document_id),
            "page_count": page_count,
            "text_pages": len(pages),
        }

    except PermanentProcessingError as exc:
        logger.warning("Permanent processing error for %s: %s", document_id, exc)
        await _mark_failed(document_id, str(exc))
        return {
            "status": "FAILED",
            "document_id": str(document_id),
            "reason": str(exc),
        }

    except RETRYABLE_EXCEPTIONS:
        # Let Celery autoretry handle backoff; on_failure marks FAILED if exhausted
        raise

    except SoftTimeLimitExceeded:
        logger.error("Document processing timed out: %s", document_id)
        await _mark_failed(
            document_id,
            "Document processing timed out. Please try a smaller file.",
        )
        raise

    except Exception:
        logger.exception("Unexpected document processing error: %s", document_id)
        await _mark_failed(
            document_id,
            "Document processing failed. Please try again.",
        )
        raise


# ---------------------------------------------------------------------------
# Celery Base & Tasks
# ---------------------------------------------------------------------------

#This is a custom Celery task base class.

#You created it to handle exhausted retries.

#Retry example
#1. Attempt 1
 #  S3 error
#2. Attempt 2
 #  S3 error
#3. Attempt 3
 #  S3 error
#4. Attempt 4
 #  Final failure

#on_failure() executes
#- Retrieves document ID.
#- Marks document FAILED.
#- Stores the error message.

class DocumentTask(celery_app.Task):
    """Ensures exhausted retries never leave a document stuck in PROCESSING."""

    def on_failure(self, exc, task_id, args, kwargs, einfo) -> None:
        if isinstance(exc, RETRYABLE_EXCEPTIONS):
            raw_id = args[0] if args else kwargs.get("document_id")
            if raw_id:
                asyncio.run(
                    _mark_failed(
                        UUID(str(raw_id)),
                        "Document storage unavailable after multiple attempts.",
                    )
                )


@celery_app.task(bind=True, name="app.workers.tasks.ping")
def ping(self) -> str:
    """Verify Celery and broker connectivity."""
    return "pong"


@celery_app.task(
    bind=True,
    base=DocumentTask,
    name="app.workers.tasks.process_document",
    acks_late=True,
    autoretry_for=RETRYABLE_EXCEPTIONS,
    retry_backoff=RETRY_BACKOFF_BASE,
    retry_backoff_max=RETRY_BACKOFF_MAX,
    retry_jitter=True,
    retry_kwargs={"max_retries": MAX_RETRIES},
)
def process_document(self, document_id: str) -> dict:
    """Ingest an uploaded PDF: download from S3, extract text, and update DB."""
    logger.info(
        "Starting document processing: document_id=%s task_id=%s attempt=%s",
        document_id,
        self.request.id,
        self.request.retries + 1,
    )
    return asyncio.run(_process_document_async(UUID(document_id)))