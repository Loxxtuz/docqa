from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Header, HTTPException, Query, Request, Response, Security, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel, StringConstraints

from docqa.api.auth import authenticated, bearer, current_user
from docqa.documents import store
from docqa.documents.formats import MAX_FILE_BYTES, MEDIA_TYPES, checked_name, validate_content


class LimitedRequest(Request):
    async def stream(self):
        received = 0
        async for chunk in super().stream():
            received += len(chunk)
            # 除原件外，允许 64 KiB 表单边界和头部。对分块传输同样生效。
            if received > MAX_FILE_BYTES + 64 * 1024:
                raise HTTPException(413, "单次上传限一份文件，最大 20 MiB")
            yield chunk


class DocumentRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        @authenticated
        async def route(request: Request):
            return await handler(LimitedRequest(request.scope, request.receive))

        return route


router = APIRouter(route_class=DocumentRoute, dependencies=[Security(bearer)], tags=["文档管理"])
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


class BaseName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120,
                                           pattern=r"^[^\x00-\x1f\x7f]+$")]


class KnowledgeBase(BaseName):
    id: UUID
    created_at: datetime


class FileName(BaseModel):
    filename: str


class Document(FileName):
    id: UUID
    knowledge_base_id: UUID
    original_name: str
    media_type: str
    size_bytes: int
    sha256: str
    uploaded_at: datetime
    status: Literal["uploaded"] = "uploaded"


@router.post("/knowledge-bases", status_code=201, response_model=KnowledgeBase, summary="创建知识库")
def create_base(body: BaseName):
    return store.create_base(current_user(), body.name)


@router.get("/knowledge-bases", response_model=list[KnowledgeBase], summary="我的知识库")
def list_bases(limit: Limit = 50, offset: Offset = 0):
    return store.list_bases(current_user(), limit, offset)


@router.get("/documents/formats", summary="查询允许上传的格式与大小")
def formats():
    return {"extensions": list(MEDIA_TYPES), "max_file_bytes": MAX_FILE_BYTES}


@router.post("/knowledge-bases/{base_id}/documents", response_model=Document, status_code=201,
             form_limits={"max_files": 1, "max_fields": 0},
             responses={200: {"model": Document, "description": "已保存过的同一上传请求"}}, summary="上传文档")
def upload(
    base_id: UUID,
    response: Response,
    file: Annotated[UploadFile, File(description="PDF、Word、PowerPoint、TXT 或 Markdown，最大 20 MiB")],
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
):
    name = checked_name(file.filename or "")
    if file.size is not None and file.size > MAX_FILE_BYTES:
        raise HTTPException(413, "文件超过 20 MiB")
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "文件超过 20 MiB")
    validate_content(name, content)
    document, created = store.upload(current_user(), base_id, name, content, idempotency_key)
    if not created:
        response.status_code = 200
    response.headers["Location"] = f"/documents/{document['id']}"
    return document


@router.get("/knowledge-bases/{base_id}/documents", response_model=list[Document], summary="列出库内文档")
def list_documents(base_id: UUID, limit: Limit = 50, offset: Offset = 0):
    return store.list_documents(current_user(), base_id, limit, offset)


@router.get("/documents/{document_id}", response_model=Document, summary="查看文件详情")
def document(document_id: UUID):
    return store.get_document(current_user(), document_id)


@router.get("/documents/{document_id}/download", response_class=Response, summary="下载原件")
def download(document_id: UUID):
    item = store.get_document(current_user(), document_id, download=True)
    return Response(content=item["content"], media_type=item["media_type"], headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(item["filename"], safe=""),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.patch("/documents/{document_id}", response_model=Document, summary="重命名文件")
def rename(document_id: UUID, body: FileName):
    return store.rename_document(current_user(), document_id, checked_name(body.filename))


@router.delete("/documents/{document_id}", status_code=204, response_class=Response, summary="删除文件")
def delete(document_id: UUID):
    store.delete_document(current_user(), document_id)
    return Response(status_code=204)
