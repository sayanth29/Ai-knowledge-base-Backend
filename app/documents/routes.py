from functools import lru_cache #is a python decorator that cache the return value of a function
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user,require_roles
from app.documents import service
from app.documents.errors import to_http_error
from app.documents.validator import DocumentUploadValidationError
from app.models.document import DocumentVisibility
from app.models.user import User,UserRole
from app.schemas.document import ( #Their responsibility is to define the structure of incoming and outgoing API data
    DocumentDownloadResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentUploadResponse,
    DocumentVisibilityUpdate
)
from app.storage.s3 import S3Storage,S3StorageError

router = APIRouter(prefix="/api/v1/documents",tags=["Documents"])


@lru_cache(maxsize=1)
def get_storage() ->S3Storage:
    """Reuse one shared S3 client acorss the application process."""
    return S3Storage()# its only run in ones 


Dbsession = Annotated[AsyncSession,Depends(get_db)]













