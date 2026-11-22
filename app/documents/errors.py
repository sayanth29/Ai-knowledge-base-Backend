from fastapi import HTTPException,status

from app.documents.validator import (
    DocumentTooLarge,
    DocumentUploadValidationError,
    UnsupportedDocumentTypes,
)


def to_http_error(exc: DocumentUploadValidationError) -> HTTPException:
    
    if isinstance(exc, DocumentTooLarge):
        return HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) 

    if isinstance(exc, UnsupportedDocumentTypes):
        return HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))