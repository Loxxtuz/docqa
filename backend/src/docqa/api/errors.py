from fastapi import Request
from fastapi.responses import JSONResponse

from docqa.documents.errors import (
    DocumentError, FileTooLarge, IndexNotReady, InvalidDocument, ResourceNotFound, UnsupportedFormat, UploadConflict,
)

HTTP_STATUS = {
    ResourceNotFound: 404,
    UploadConflict: 409,
    IndexNotReady: 409,
    FileTooLarge: 413,
    UnsupportedFormat: 415,
    InvalidDocument: 422,
}


async def document_error(request: Request, exc: DocumentError) -> JSONResponse:
    return JSONResponse(status_code=HTTP_STATUS[type(exc)], content={"detail": str(exc)})
