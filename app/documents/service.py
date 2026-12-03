from __future__ import annotations

from pymupdf.extra import Document_extend_toc_items
from fastapi.openapi.utils import status_code_ranges
import asyncio
import logging
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile, status
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.tasks import process_document
from app.documents.storage_keys import generate_document_storage_key
from app.documents.validator import (
    ValidatedDocumentUpload,
    validate_pdf_upload,
)
from app.core.config import settings
from app.models.document import (
    Document,
    DocumentStatus,
    DocumentVisibility,
)
from app.models.user import User, UserRole
from app.storage.s3 import S3Storage, S3StorageError

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DUPLICATE_DOCUMENT_CONSTRAINT = (
    "uq_documents_company_visibility_sha256_active"
)

MAX_DOCUMENTS_PER_COMPANY = 500

DOWNLOAD_URL_EXPIRES_SECONDS = 300

MAX_PAGE_LIMIT = 100

MANAGER_ROLES = {UserRole.OWNER, UserRole.ADMIN}


class DocumentAlreadyExistsError(Exception):
    """Same content already uploaded with the same visibility."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_constraint_name(exc: IntegrityError) -> str | None:
    """Extract the constraint name from a SQLAlchemy IntegrityError."""
    original = exc.orig

    for candidate in (
        original,
        getattr(original, "__cause__", None),
        getattr(original, "__context__", None),
    ):
        if candidate is None:
            continue

        name = getattr(candidate, "constraint_name", None) or getattr(
            getattr(candidate, "diag", None), "constraint_name", None
        )
        if name:
            return name

    return None


def _not_found() -> HTTPException:
    """404 for missing documents."""
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Document not found",
    )


def _forbidden() -> HTTPException:
    """403 for insufficient permissions."""
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to perform this action",
    )


def _visibility_filters(company_id: UUID, role: UserRole) -> list:
    """Company scope + visibility rule. Used by every read query."""
    filters = [
        Document.company_id == company_id,
        Document.status != DocumentStatus.DELETING,
    ]
    if role not in MANAGER_ROLES:
        filters.append(
            Document.visibility == DocumentVisibility.ALL_MEMBERS
        )
    return filters


async def _cleanup_s3_object(
    storage: S3Storage,
    *,
    key: str,
) -> None:
    """Best-effort cleanup of an orphaned S3 object."""
    try:
        await storage.delete_file(key=key)
    except Exception:
        logger.exception("Failed to clean up S3 object: %s", key)


def _safe_download_name(filename: str) -> str:
    """Sanitise a filename for the Content-Disposition header."""
    return (
        filename.replace("\\", "_")
        .replace('"', "_")
        .replace(";", "_")
        .replace("\r", "")
        .replace("\n", "")
    )


async def _load_document(
    db: AsyncSession,
    *,
    company_id: UUID,
    role: UserRole,
    document_id: UUID,
) -> Document:
    """Retrieve one authorised document from the database."""
    document = await db.scalar(
        select(Document).where(
            Document.id == document_id,
            *_visibility_filters(company_id, role),
        )
    )
    if document is None:
        raise _not_found()
    return document


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

async def upload_document(
    db: AsyncSession,
    *,
    upload: UploadFile,
    current_user: User,
    storage: S3Storage,
    visibility: DocumentVisibility = DocumentVisibility.ALL_MEMBERS,
) -> Document:
    # Copy values now: rollback() expires ORM objects
    company_id: UUID = current_user.company_id
    user_id: UUID = current_user.id
    role: UserRole = current_user.role

    # Only owners/admins may create admin-only documents
    if visibility == DocumentVisibility.ADMINS_ONLY and role not in MANAGER_ROLES:
        raise _forbidden()

    validated = await validate_pdf_upload(upload)

    # Quota (soft limit: two simultaneous uploads could both pass)
    count = await db.scalar(
        select(func.count())
        .select_from(Document)
        .where(Document.company_id == company_id)
    )
    if (count or 0) >= MAX_DOCUMENTS_PER_COMPANY:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Document limit reached",
        )

    # Duplicate check scoped by visibility, so hidden documents never leak
    duplicate = await db.scalar(
        select(Document.id).where(
            Document.company_id == company_id,
            Document.visibility == visibility,
            Document.sha256 == validated.sha256,
            Document.status.notin_(
                (DocumentStatus.FAILED, DocumentStatus.DELETING)
            ),
        )
    )
    if duplicate is not None:
        raise DocumentAlreadyExistsError(
            "This document has already been uploaded"
        )

    # Generate identifiers for the new document
    document_id = uuid4()
    storage_key = generate_document_storage_key(
        company_id=company_id, document_id=document_id
    )

    # Upload to S3
    try:
        await upload.seek(0)
        await storage.upload_file(
            upload.file, key=storage_key, content_type=validated.content_type
        )
    except S3StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to upload document to storage. Please try again.",
        ) from exc

    # Create the database record
    document = Document(
        id=document_id,
        company_id=company_id,
        uploaded_by_user_id=user_id,
        filename=validated.filename,
        storage_key=storage_key,
        content_type=validated.content_type,
        file_size=validated.file_size,
        sha256=validated.sha256,
        status=DocumentStatus.QUEUED,
        visibility=visibility,
    )

    try:
        db.add(document)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # Both may pass the earlier duplicate check before either has
        # created its database record. This is a race condition.
        # The database uniqueness constraint provides an additional
        # layer of protection.
        if _get_constraint_name(exc) == DUPLICATE_DOCUMENT_CONSTRAINT:
            await _cleanup_s3_object(storage, key=storage_key)
            raise DocumentAlreadyExistsError(
                "This document has already been uploaded"
            ) from exc
        # Not a duplicate — some other integrity violation
        await _cleanup_s3_object(storage, key=storage_key)
        raise
    except Exception:
        await db.rollback()
        await _cleanup_s3_object(storage, key=storage_key)
        raise
    
# ------------------------------------------------------------------
# Enqueue background processing
# ------------------------------------------------------------------
     
    try:   
     task_result = await asyncio.to_thread(
         process_document.delay,   # this line the api put the document id and then its store the redis then celery check any id comes then find the s3 key from db and then download the file through the s3
         str(document.id),
     )

     logger.info(
           "Document processing task queued: document_id=%s, task_id=%s",
           document.id,
           task_result.id
     )
        
    except Exception as exc:
        logger.exception(
            "Failed to enqueue document processing: document_id=%s",
            document.id,
        )
    document.status = DocumentStatus.FAILED
    document.processing_error = ("Backend processing could not be queued.")

    try:
        await db.commit()
        await db.refresh(document)

    except Exception as db_exc:
        await db.rollback()

        logger.exception(
         "Failed to save queue failure status: document_id=%s",
         document_id,
        )
        raise HTTPException(
            status_code = status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document was uploaded, but processing could not be started."
        )from db_exc

        raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "Document was uploaded, but processing could not be started. "
            f"Document ID: {document.id}"
        ),
    ) from exc

    await db.refresh(document)
    
    return document 
     # loads server-default created_at / updated_at
    # TODO: enqueue the processing job here (ARQ/Celery).
    # If enqueue fails: set document.status = FAILED, a short
    # processing_error, and commit. Otherwise it stays QUEUED forever.

   




# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

async def list_documents(
    db: AsyncSession,
    *,
    current_user: User,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Document], int]:
    """Return (items, total). Members only see ALL_MEMBERS documents."""

    filters = _visibility_filters(current_user.company_id, current_user.role)

    total = await db.scalar(
        select(func.count()).select_from(Document).where(*filters)
    )
    result = await db.scalars(
        select(Document)
        .where(*filters)
        .order_by(Document.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.all()), total or 0


async def get_document(
    db: AsyncSession,
    *,
    current_user: User,
    document_id: UUID,
) -> Document:
    return await _load_document(
        db,
        company_id=current_user.company_id,
        role=current_user.role,
        document_id=document_id,
    )


async def get_download_url(
    db: AsyncSession,
    *,
    current_user: User,
    document_id: UUID,
    storage: S3Storage,
) -> tuple[str, int]:
    """Return (presigned_url, expires_in_seconds)."""
    document = await _load_document(
        db,
        company_id=current_user.company_id,
        role=current_user.role,
        document_id=document_id,
    )

    try:
        url = await storage.presigned_url(
            key=document.storage_key,
            filename=_safe_download_name(document.filename),
            expires=DOWNLOAD_URL_EXPIRES_SECONDS,
        )
    except S3StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Storage unavailable",
        ) from exc

    return url, DOWNLOAD_URL_EXPIRES_SECONDS


# ---------------------------------------------------------------------------
# Update visibility
# ---------------------------------------------------------------------------

async def update_visibility(
    db: AsyncSession,
    *,
    current_user: User,
    document_id: UUID,
    visibility: DocumentVisibility,
) -> Document:
    company_id: UUID = current_user.company_id
    role: UserRole = current_user.role

    if role not in MANAGER_ROLES:
        raise _forbidden()

    document = await _load_document(
        db, company_id=company_id, role=role, document_id=document_id
    )

    if document.visibility == visibility:
        return document

    # Update the SQLAlchemy object's field
    document.visibility = visibility

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # Same content already exists with the target visibility
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A document with the same content already exists at that visibility",
        ) from exc

    await db.refresh(document)  # loads the new updated_at

    # TODO: update `visibility` in the Qdrant payload of this document's
    # chunks (or enqueue a job). Otherwise chat retrieval keeps using the
    # old visibility and can leak admin-only content.

    return document


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

async def delete_document(
    db: AsyncSession,
    *,
    current_user: User,
    document_id: UUID,
    storage: S3Storage,
) -> None:
    """Mark DELETING (hidden from every read), remove the S3 object, then
    remove the row. If a step fails, the row stays DELETING so a retry or a
    cleanup job can finish the work."""

    company_id: UUID = current_user.company_id
    role: UserRole = current_user.role

    if role not in MANAGER_ROLES:
        raise _forbidden()

    # Include DELETING rows here, so a failed delete can be retried
    document = await db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.company_id == company_id,  # tenant isolation
        )
    )

    if document is None:
        raise _not_found()

    storage_key = document.storage_key

    if document.status != DocumentStatus.DELETING:
        document.status = DocumentStatus.DELETING
        await db.commit()

    try:
        await storage.delete_file(key=storage_key)
    except S3StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Storage unavailable, deletion will need a retry",
        ) from exc

    qdrant = AsyncQdrantClient(url=settings.QDRANT_URL)
    try:
        await qdrant.delete(
            collection_name="documents",
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="company_id",
                            match=models.MatchValue(value=str(company_id)),
                        ),
                        models.FieldCondition(
                            key="document_id",
                            match=models.MatchValue(value=str(document_id)),
                        ),
                    ]
                )
            ),
        )
    finally:
        await qdrant.close()

    await db.delete(document)
    await db.commit()
