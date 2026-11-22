from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.document import DocumentStatus, DocumentVisibility


class DocumentResponse(BaseModel):
    """Public document metadata returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str = Field(description="Original upload filename")
    content_type: str = Field(description="MIME type of the document")
    file_size: int = Field(description="File size in bytes")

    status: DocumentStatus
    visibility: DocumentVisibility

    page_count: int | None = Field(
        default=None,
        description="Total number of pages",
    )

    chunk_count: int | None = Field(
        default=None,
        description="Total number of extracted chunks",
    )
    created_at: datetime
    updated_at: datetime


class DocumentUploadResponse(BaseModel):
    """Response returned after a document upload is accepted (HTTP 202)."""

    document: DocumentResponse
    message: str = "Document uploaded and queued for processing."


class DocumentListResponse(BaseModel):
    """Paginated document list."""

    items: list[DocumentResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class DocumentVisibilityUpdate(BaseModel):
    """Request body for changing a document's visibility."""

    visibility: DocumentVisibility


class DocumentDownloadResponse(BaseModel):
    """Short-lived presigned link for downloading the original PDF."""

    url: str
    expires_in: int = Field(gt=0, description="Seconds until the link expires")
