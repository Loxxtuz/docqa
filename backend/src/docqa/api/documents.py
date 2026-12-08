from datetime import datetime
from email.message import Message
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Header, HTTPException, Query, Request, Response, Security, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel, StringConstraints

from docqa.api.auth import authenticated, bearer
from docqa.api.dependencies import Documents, Jobs
from docqa.documents.docx import DocxPreview
from docqa.documents.formats import MAX_FILE_BYTES, MEDIA_TYPES, TEXT_MEDIA_TYPES, suffix
from docqa.documents.models import Chunk
from docqa.documents.pdf import PageBlock
from docqa.documents.text import TextPreview
from docqa.services.jobs import JobInfo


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
TextEncoding = Annotated[str | None, Query(min_length=1, max_length=64, description="文本原件编码，例如 big5、gb18030、utf-16-le")]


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
    revision: int


class UploadResult(Document):
    job_id: UUID | None


class DocumentPage(BaseModel):
    page_number: int
    text: str
    blocks: list[PageBlock]


class DocumentChunk(Chunk):
    id: UUID
    document_id: UUID
    chunk_number: int
    revision: int


@router.post("/knowledge-bases", status_code=201, response_model=KnowledgeBase, summary="创建知识库")
def create_base(body: BaseName, service: Documents):
    return service.create_base(body.name)


@router.get("/knowledge-bases", response_model=list[KnowledgeBase], summary="我的知识库")
def list_bases(service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_bases(limit, offset)


@router.get("/documents/formats", summary="查询允许上传的格式与大小")
def formats():
    return {"extensions": list(MEDIA_TYPES), "max_file_bytes": MAX_FILE_BYTES}


@router.post("/knowledge-bases/{base_id}/documents", response_model=UploadResult, status_code=201,
             form_limits={"max_files": 1, "max_fields": 0},
             responses={200: {"model": UploadResult, "description": "已保存过的同一上传请求"}}, summary="上传文档")
def upload(
    base_id: UUID,
    response: Response,
    service: Documents,
    file: Annotated[UploadFile, File(description="PDF、Word、PowerPoint、TXT 或 Markdown，最大 20 MiB")],
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
    encoding: TextEncoding = None,
):
    name = file.filename or ""
    if encoding is None and MEDIA_TYPES.get(suffix(name.strip())) in TEXT_MEDIA_TYPES and file.content_type:
        part = Message()
        part["Content-Type"] = file.content_type
        if part.get_content_type() in TEXT_MEDIA_TYPES or (
            suffix(name.strip()) == ".md" and part.get_content_type() == "text/x-markdown"
        ):
            encoding = part.get_content_charset()
    document, created, job_id = service.upload(base_id, name, file.file, file.size, idempotency_key, encoding)
    if not created:
        response.status_code = 200
    response.headers["Location"] = f"/documents/{document.id}"
    return UploadResult(**Document.model_validate(document, from_attributes=True).model_dump(), job_id=job_id)


@router.get("/knowledge-bases/{base_id}/documents", response_model=list[Document], summary="列出库内文档")
def list_documents(base_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0):
    return service.list_documents(base_id, limit, offset)


@router.get("/documents/{document_id}", response_model=Document, summary="查看文件详情")
def document(document_id: UUID, service: Documents):
    return service.get_document(document_id)


@router.post("/documents/{document_id}/parse", name="parse_pdf", response_model=JobInfo, status_code=202, summary="解析已上传的 PDF、Word、TXT 或 Markdown")
def parse_document(document_id: UUID, service: Jobs, encoding: TextEncoding = None):
    return service.submit(document_id, "parse", encoding)


@router.get("/documents/{document_id}/text", response_model=TextPreview, summary="按行读取 TXT 或 Markdown 正文")
def text_preview(document_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0,
                 revision: Annotated[int | None, Query(ge=1)] = None):
    return service.text_preview(document_id, limit, offset, revision)


@router.get("/documents/{document_id}/blocks", response_model=DocxPreview,
            response_model_exclude_none=True, summary="按块读取 Word 正文、表格和脚注")
def docx_preview(document_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0,
                 revision: Annotated[int | None, Query(ge=1)] = None):
    return service.docx_preview(document_id, limit, offset, revision)


@router.get("/documents/{document_id}/pages", response_model=list[DocumentPage],
            response_model_exclude_none=True, summary="按页读取 PDF 正文和来源位置")
def list_pages(document_id: UUID, service: Documents, limit: Limit = 50, offset: Offset = 0,
               revision: Annotated[int | None, Query(ge=1)] = None):
    return service.list_pages(document_id, limit, offset, revision)


@router.get("/documents/{document_id}/chunks", response_model=list[DocumentChunk],
            response_model_exclude_none=True, summary="按原文顺序读取 PDF、Word、TXT 或 Markdown 片段")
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


@router.get("/documents/{document_id}/citations/{chunk_id}", response_model=DocumentChunk,
            response_model_exclude_none=True, summary="按原片段编号查看引用及其版本")
def citation(document_id: UUID, chunk_id: UUID, service: Documents):
    return service.citation(document_id, chunk_id)


@router.get("/documents/{document_id}/jobs", response_model=list[JobInfo], summary="查看文档的处理记录")
def jobs(document_id: UUID, service: Jobs, limit: Limit = 50, offset: Offset = 0):
    return service.list_jobs(document_id, limit, offset)


@router.get("/jobs/{job_id}", response_model=JobInfo, summary="查询任务进度和失败原因")
def job(job_id: UUID, service: Jobs):
    return service.get(job_id)


@router.post("/jobs/{job_id}/retry", status_code=202, response_model=JobInfo, summary="重试失败的任务")
def retry(job_id: UUID, service: Jobs):
    return service.retry(job_id)
