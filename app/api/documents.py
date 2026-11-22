"""
Document management API — upload, list, download, update visibility, delete.

All endpoints are tenant-scoped: users can only access documents belonging to
their own company.  OWNER and ADMIN roles can manage all documents;
regular MEMBER users can upload and view ALL_MEMBERS documents.
"""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.documents.errors import to_http_error
from app.documents.service import (
    DocumentAlreadyExistsError,
    create_document_record,
    ensure_document_not_duplicate,
)
from app.documents.storage_keys import generate_document_storage_key
from app.documents.validator import (
    DocumentUploadValidationError,
    validate_pdf_upload,
)
from app.models.document import Document, DocumentStatus, DocumentVisibility
from app.models.user import User, UserRole
from app.schemas.document import (
    DocumentDownloadResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentUploadResponse,
    DocumentVisibilityUpdate,
)
from app.storage.s3 import S3Storage, S3StorageError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/documents",
    tags=["Documents"],
)


# ---------------------------------------------------------------------------
# Shared type aliases (match the convention in invitations/routes.py)
# ---------------------------------------------------------------------------

DbSession = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
WorkspaceManager = Annotated[
    User,
    Depends(require_roles(UserRole.OWNER, UserRole.ADMIN)),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_s3_client: S3Storage | None = None


def _get_s3() -> S3Storage:
    """Return a lazily-created module-level S3 client (created once, reused)."""
    global _s3_client
    if _s3_client is None:
        _s3_client = S3Storage()
    return _s3_client


def _visible_documents_query(user: User):
    """
    Base query filtered to the user's company.
    Members only see ALL_MEMBERS documents; admins/owners see everything.
    """
    q = select(Document).where(Document.company_id == user.company_id)

    if user.role == UserRole.MEMBER:
        q = q.where(Document.visibility == DocumentVisibility.ALL_MEMBERS)

    return q


async def _get_document_or_404(
    db: AsyncSession,
    *,
    document_id: UUID,
    user: User,
) -> Document:
    """Load a document the user is authorised to see, or raise 404."""
    stmt = _visible_documents_query(user).where(Document.id == document_id)
    document = await db.scalar(stmt)

    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )
    return document


# ---------------------------------------------------------------------------
# POST  /api/v1/documents  — upload a new PDF
# ---------------------------------------------------------------------------

@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a PDF document",
)
async def upload_document(
    file: UploadFile,
    db: DbSession,
    current_user: CurrentUser,
    visibility: DocumentVisibility = DocumentVisibility.ALL_MEMBERS,
) -> DocumentUploadResponse:
    """
    Validate, upload to S3, and create a database record.

    The document enters ``QUEUED`` status and will be processed
    asynchronously (text extraction, chunking, embedding).
    """

    # 1. Validate the file (filename, content type, size, PDF signature, SHA-256)
    try:
        validated = await validate_pdf_upload(file)
    except DocumentUploadValidationError as exc:
        raise to_http_error(exc)

    # 2. Check for duplicates before uploading to S3
    try:
        await ensure_document_not_duplicate(
            db,
            company_id=current_user.company_id,
            sha256=validated.sha256,
            visibility=visibility,
        )
    except DocumentAlreadyExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A document with identical content already exists.",
        )

    # 3. Upload to S3
    document_id = uuid4()
    storage_key = generate_document_storage_key(
        company_id=current_user.company_id,
        document_id=document_id,
    )

    s3 = _get_s3()
    try:
        await s3.upload_file(
            file.file,
            key=storage_key,
            content_type=validated.content_type,
        )
    except S3StorageError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to upload document to storage. Please try again.",
        )

    # 4. Create the database record
    try:
        document = await create_document_record(
            db,
            document_id=document_id,
            company_id=current_user.company_id,
            uploaded_by_user_id=current_user.id,
            storage_key=storage_key,
            upload=validated,
            visibility=visibility,
        )
    except DocumentAlreadyExistsError:
        # Race condition: another request inserted while we were uploading.
        # Clean up the S3 object we just created.
        try:
            await s3.delete_file(key=storage_key)
        except S3StorageError:
            logger.warning("Orphan S3 key after duplicate race: %s", storage_key)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A document with identical content already exists.",
        )
    except Exception:
        # DB insert failed — remove the orphaned S3 object.
        try:
            await s3.delete_file(key=storage_key)
        except S3StorageError:
            logger.warning("Orphan S3 key after DB error: %s", storage_key)
        raise

    return DocumentUploadResponse(
        document=DocumentResponse.model_validate(document),
    )


# ---------------------------------------------------------------------------
# GET  /api/v1/documents  — list documents (paginated)
# ---------------------------------------------------------------------------

@router.get(
    "",
    response_model=DocumentListResponse,
    summary="List documents",
)
async def list_documents(
    db: DbSession,
    current_user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: DocumentStatus | None = Query(
        default=None, alias="status",
    ),
) -> DocumentListResponse:
    """Return paginated documents visible to the current user."""

    base = _visible_documents_query(current_user)

    if status_filter is not None:
        base = base.where(Document.status == status_filter)

    # Total count (for pagination metadata)
    total = await db.scalar(
        select(func.count()).select_from(base.subquery())
    )

    # Fetch the page
    rows = await db.scalars(
        base.order_by(Document.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [DocumentResponse.model_validate(doc) for doc in rows.all()]

    return DocumentListResponse(
        items=items,
        total=total or 0,
        limit=limit,
        offset=offset,
    )


# ---------------------------------------------------------------------------
# GET  /api/v1/documents/{document_id}  — single document metadata
# ---------------------------------------------------------------------------

@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
    summary="Get document details",
)
async def get_document(
    document_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> DocumentResponse:
    """Return metadata for a single document."""

    document = await _get_document_or_404(
        db, document_id=document_id, user=current_user,
    )
    return DocumentResponse.model_validate(document)


# ---------------------------------------------------------------------------
# GET  /api/v1/documents/{document_id}/download  — presigned download link
# ---------------------------------------------------------------------------

@router.get(
    "/{document_id}/download",
    response_model=DocumentDownloadResponse,
    summary="Get a download link",
)
async def download_document(
    document_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> DocumentDownloadResponse:
    """Return a short-lived presigned URL for downloading the original PDF."""

    document = await _get_document_or_404(
        db, document_id=document_id, user=current_user,
    )

    s3 = _get_s3()
    expires = 300  # 5 minutes
    try:
        url = await s3.presigned_url(
            key=document.storage_key,
            filename=document.filename,
            expires=expires,
        )
    except S3StorageError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to generate download link.",
        )

    return DocumentDownloadResponse(url=url, expires_in=expires)


# ---------------------------------------------------------------------------
# PATCH  /api/v1/documents/{document_id}/visibility  — change visibility
# ---------------------------------------------------------------------------

@router.patch(
    "/{document_id}/visibility",
    response_model=DocumentResponse,
    summary="Update document visibility",
)
async def update_document_visibility(
    document_id: UUID,
    body: DocumentVisibilityUpdate,
    db: DbSession,
    current_user: WorkspaceManager,
) -> DocumentResponse:
    """Change the visibility of a document. Requires OWNER or ADMIN role."""

    document = await _get_document_or_404(
        db, document_id=document_id, user=current_user,
    )

    if document.visibility == body.visibility:
        return DocumentResponse.model_validate(document)

    document.visibility = body.visibility
    await db.commit()
    await db.refresh(document)

    return DocumentResponse.model_validate(document)


# ---------------------------------------------------------------------------
# DELETE  /api/v1/documents/{document_id}  — soft-delete / full delete
# ---------------------------------------------------------------------------

@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document",
)
async def delete_document(
    document_id: UUID,
    db: DbSession,
    current_user: WorkspaceManager,
) -> None:
    """
    Delete a document's S3 object and database record.
    Requires OWNER or ADMIN role.
    """

    document = await _get_document_or_404(
        db, document_id=document_id, user=current_user,
    )

    # Mark as DELETING so other processes know to ignore it
    document.status = DocumentStatus.DELETING
    await db.commit()

    # Delete from S3 (best-effort; S3 delete is idempotent)
    s3 = _get_s3()
    try:
        await s3.delete_file(key=document.storage_key)
    except S3StorageError:
        logger.warning(
            "S3 deletion failed for key %s — will be orphaned",
            document.storage_key,
        )

    # Delete from database
    await db.delete(document)
    await db.commit()
