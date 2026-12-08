from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from docqa.dao.documents import DocumentDAO
from docqa.dao.jobs import ACTIVE, JobDAO
from docqa.dao.models import ProcessingJob
from docqa.documents.errors import IndexNotReady, ResourceNotFound, UnsupportedFormat
from docqa.documents.formats import TEXT_MEDIA_TYPES
from docqa.documents.parsers.text import canonical_encoding
from docqa.services.document_chunks import CHUNK_VERSIONS


class JobInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    kind: Literal["upload", "parse", "reindex"]
    status: Literal["queued", "running", "succeeded", "failed"]
    stage: str
    progress: int
    vectors_written: int | None
    attempts: int
    error: str | None
    revision: int | None
    created_at: datetime
    updated_at: datetime


class JobService:
    def __init__(self, documents: DocumentDAO):
        self.documents = documents
        self.jobs = JobDAO(documents.session)

    def get(self, job_id: UUID) -> ProcessingJob:
        job = self.jobs.owned(job_id, self.documents.owner)
        if job is None:
            raise ResourceNotFound("任务不存在")
        return job

    def list_jobs(self, document_id: UUID, limit: int, offset: int):
        self._document(document_id)
        return self.jobs.list_jobs(document_id, limit, offset)

    def _document(self, document_id: UUID, *, lock: bool = False):
        document = self.documents.get_document(document_id, for_update=lock)
        if document is None:
            raise ResourceNotFound("文档不存在")
        return document

    def submit(self, document_id: UUID, kind: str, encoding: str | None = None, force: bool = False):
        document = self._document(document_id)
        if document.media_type not in CHUNK_VERSIONS:
            raise UnsupportedFormat("当前支持处理 PDF、TXT 和 Markdown")
        if encoding is not None:
            if document.media_type not in TEXT_MEDIA_TYPES:
                raise UnsupportedFormat("TXT 和 Markdown 支持指定编码")
            encoding = canonical_encoding(encoding)
        active = self.jobs.active(document_id)
        if active is None:
            document = self._document(document_id, lock=True)
            active = self.jobs.active(document_id)
        if active:
            if (active.kind, active.encoding, active.force) == (kind, encoding, force):
                return active
            raise IndexNotReady("文档已有处理中的任务，请在完成后提交")
        if kind == "reindex" and document.parse_status not in ("parsed", "no_text"):
            raise IndexNotReady("请先成功解析文档，再建立索引")
        return self.jobs.create(document, kind, encoding, force)

    def retry(self, job_id: UUID):
        job = self.get(job_id)
        if job.status in ACTIVE:
            return job
        self._document(job.document_id, lock=True)
        self.documents.session.refresh(job)
        if job.status in ACTIVE:
            return job
        latest = self.jobs.latest(job.document_id)
        if job.status != "failed" or latest.id != job.id:
            raise IndexNotReady("仅能重试该文档最近一次失败的任务")
        job.status, job.stage, job.progress, job.error = "queued", "queued", 0, None
        return job
