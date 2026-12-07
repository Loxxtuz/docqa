from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Header, HTTPException, Query, Request, Response, Security, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel, StringConstraints

from docqa.api.auth import authenticated, bearer
from docqa.api.dependencies import Documents
from docqa.documents.chunking import PdfChunk
from docqa.documents.formats import MAX_FILE_BYTES, MEDIA_TYPES
from docqa.documents.parsers.pdf import PageBlock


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
    parse_status: Literal["not_parsed", "parsed", "no_text", "failed"]
    page_count: int | None
    parse_error: str | None
    parser_version: int | None
    chunk_version: int | None


class DocumentPage(BaseModel):
    page_number: int
    text: str
    blocks: list[PageBlock]


class DocumentChunk(PdfChunk):
    id: UUID
    document_id: UUID
    chunk_number: int


@router.post("/knowledge-bases", status_code=201, response_model=KnowledgeBase, summary="创建知识库")
def create_base(body: BaseName, service: Documents):
    return service.create_base(body.name)


@router.get("/knowledge-bases", response_model=list[KnowledgeBase], summary="我的知识库")
def list_bases(service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_bases(limit, offset)


@router.get("/documents/formats", summary="查询允许上传的格式与大小")
def formats():
    return {"extensions": list(MEDIA_TYPES), "max_file_bytes": MAX_FILE_BYTES}


@router.post("/knowledge-bases/{base_id}/documents", response_model=Document, status_code=201,
             form_limits={"max_files": 1, "max_fields": 0},
             responses={200: {"model": Document, "description": "已保存过的同一上传请求"}}, summary="上传文档")
def upload(
    base_id: UUID,
    response: Response,
    service: Documents,
    file: Annotated[UploadFile, File(description="PDF、Word、PowerPoint、TXT 或 Markdown，最大 20 MiB")],
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
):
    document, created = service.upload(base_id, file.filename or "", file.file, file.size, idempotency_key)
    if not created:
        response.status_code = 200
    response.headers["Location"] = f"/documents/{document.id}"
    return document


@router.get("/knowledge-bases/{base_id}/documents", response_model=list[Document], summary="列出库内文档")
def list_documents(base_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_documents(base_id, limit, offset)


@router.get("/documents/{document_id}", response_model=Document, summary="查看文件详情")
def document(document_id: UUID, service: Documents):
    return service.get_document(document_id)


@router.post("/documents/{document_id}/parse", response_model=Document, summary="解析已上传的 PDF")
def parse_pdf(document_id: UUID, service: Documents):
    return service.parse_pdf(document_id)


@router.get("/documents/{document_id}/pages", response_model=list[DocumentPage],
            response_model_exclude_none=True, summary="按页读取 PDF 正文和来源位置")
def list_pages(document_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_pages(document_id, limit, offset)


@router.get("/documents/{document_id}/chunks", response_model=list[DocumentChunk],
            response_model_exclude_none=True, summary="按原文顺序读取 PDF 片段")
def list_chunks(document_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_chunks(document_id, limit, offset)


@router.get("/documents/{document_id}/download", response_class=Response, summary="下载原件")
def download(document_id: UUID, service: Documents):
    item = service.get_document(document_id, download=True)
    return Response(content=item.content, media_type=item.media_type, headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(item.filename, safe=""),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.patch("/documents/{document_id}", response_model=Document, summary="重命名文件")
def rename(document_id: UUID, body: FileName, service: Documents):
    return service.rename(document_id, body.filename)


@router.delete("/documents/{document_id}", status_code=204, response_class=Response, summary="删除文件")
def delete(document_id: UUID, service: Documents):
    service.delete(document_id)
    return Response(status_code=204)
