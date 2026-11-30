
from sqlalchemy.orm.query import RowReturningQuery
from functools import lru_cache #is a python decorator that cache the return value of a function
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status,Response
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
CurrentUser  = Annotated[User,Depends(get_current_user)]
Manager = Annotated[User,Depends(require_roles(UserRole.OWNER,
                                                UserRole.ADMIN))]
Storage = Annotated[S3Storage,Depends(get_storage)]

@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document_route(
    db: Dbsession,
    current_user: CurrentUser,
    storage: Storage,
    file: Annotated[UploadFile, File()],
    visibility: Annotated[DocumentVisibility, Form()] = DocumentVisibility.ALL_MEMBERS,
) -> DocumentUploadResponse:
    """Upload a PDF. Ingestion and indexing run asynchronously in the worker."""
    try:
        document = await service.upload_document(
            db,
            upload=file,
            current_user=current_user,
            storage=storage,
            visibility=visibility,
        )
    except DocumentUploadValidationError as exc:
        raise to_http_error(exc) from exc
    except service.DocumentAlreadyExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except S3StorageError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Storage unavailable") from exc

    return DocumentUploadResponse(document=DocumentResponse.model_validate(document))


@router.get("",response_model=DocumentListResponse)
async def list_documents_route(
    db: Dbsession,
    current_user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentListResponse:
     items, total = await service.list_documents(
        db, current_user=current_user, limit=limit, offset=offset
    )
     return DocumentListResponse(
        items=[
            DocumentResponse.model_validate(d)
            for d in items
        ],
        total=total,
        limit=limit,
        offset=offset,
     )


@router.get( "/{document_id}",response_model=DocumentResponse)
async def get_document_route(
    document_id: UUID,
    db:Dbsession,
    current_user:CurrentUser,
)-> DocumentResponse:
 document = await service.get_document(
    db,
    current_user=current_user,
    document_id=document_id
 )
 return DocumentResponse.model_validate(document)#Converts the database object into a response schema.



 #Endpoint 4: Download document
@router.get(
     "/{document_id}/download",
    response_model=DocumentDownloadResponse)
async def download_document_route(
    document_id: UUID,
    db: Dbsession,
    current_user: CurrentUser,
    storage: Storage,
) -> DocumentDownloadResponse: 
  url, expires_in = await service.get_download_url(
    db,
    current_user=current_user,
    document_id=document_id,
    storage=storage,
  )
  return DocumentDownloadResponse(      
    url=url,
expires_in=expires_in)
#Why use a presigned URL instead of downloading directly through FastAPI?
#Because:
#- Large files don't need to pass through your API server.
#- S3 handles the file transfer.
#- Private documents remain protected.
#- Access expires automatically.




#Endpoint 5: Update document visibility
@router.patch(
     "/{document_id}/visibility",
    response_model=DocumentResponse
)
async def update_visibility_route(
    document_id:UUID,
    data: DocumentVisibilityUpdate,
    db:Dbsession,
    current_user:Manager
)->DocumentResponse:
 document = await service.update_visibility(
    db,
    current_user=current_user,
    document_id=document_id,
    visibility=data.visibility,
 )
 return DocumentResponse.model_validate(document)



 #Endpoint 6: Delete document
@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_document_route(
    document_id: UUID,
    db: Dbsession,
    current_user: Manager,
    storage: Storage,
) -> Response:
  await service.delete_document(
    db,
    current_user=current_user,
    document_id=document_id,
    storage=storage
  )
  return Response(status_code=status.HTTP_204_NO_CONTENT)