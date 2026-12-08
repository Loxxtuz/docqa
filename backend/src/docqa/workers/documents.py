"""从 PostgreSQL 领取任务，提交解析结果和索引版本。"""

import logging
from time import sleep
from uuid import UUID

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.dao.jobs import JobDAO
from docqa.dao.models import Document, KnowledgeBase, ProcessingJob
from docqa.documents.docx import DocxParseError
from docqa.documents.errors import DocumentError
from docqa.documents.formats import MEDIA_TYPES, WORD_MEDIA_TYPES
from docqa.documents.pdf import PdfParseError
from docqa.infrastructure.database import engine, sessions
from docqa.infrastructure.settings import PROJECT_ROOT, get_settings
from docqa.retrieval.embedding import EmbeddingUnavailable
from docqa.services.documents import DocumentService
from docqa.services.indexing import IndexService

log = logging.getLogger(__name__)


def run_one(job_id: UUID | None = None) -> bool:
    """处理一项任务。可指定编号，便于单次运行或测试。"""
    with sessions.begin() as work:
        jobs = JobDAO(work)
        claimed = jobs.claim(job_id)
        if claimed is None:
            return False

        def progress(stage: str, percent: int, **values):
            # 进度独立提交，等待 OCR 或模型计算时也可以查询。
            with sessions.begin() as status:
                JobDAO(status).set_status(claimed, stage=stage, progress=percent, **values)

        progress("starting", 5, status="running", attempts=ProcessingJob.attempts + 1, error=None)
        job = work.get(ProcessingJob, claimed)
        if job is None:
            return True
        owner = work.scalar(select(KnowledgeBase.owner_id).join(Document)
                            .where(Document.id == job.document_id))
        dao = DocumentDAO(work, owner)
        try:
            with work.begin_nested():
                doc = dao.get_document(job.document_id, for_update=True)
                if doc is None:
                    return True
                index = IndexService(dao, IndexDAO(work, owner))
                previous = doc.revision
                auto_build_vectors = doc.media_type in (MEDIA_TYPES[".md"], *WORD_MEDIA_TYPES)
                refresh_vectors = False
                if job.kind != "reindex":
                    refresh_vectors = bool(not auto_build_vectors and previous and index.status(doc.id).vector_chunks)
                    progress("parsing", 15)
                    DocumentService(dao, lambda: progress("chunking", 55)).parse_document(doc.id, job.encoding)
                    doc.parse_error = None
                written = 0
                if auto_build_vectors or job.kind == "reindex" or (refresh_vectors and doc.revision != previous):
                    progress("indexing", 65)
                    def batch_progress(done: int, total: int):
                        progress("indexing", 65 + 30 * done // max(total, 1))

                    result = index.build_document(doc.id, force=job.force, on_batch=batch_progress)
                    written = result.vectors_written
                # Markdown 和 Word 初次导入在同一事务内同步生成向量。
                progress("publishing", 98)
                jobs.set_status(claimed, status="succeeded", stage="done", progress=100,
                                revision=doc.revision, vectors_written=written, error=None)
        except Exception as exc:
            # 保存点回滚新页、新片段与索引；外层事务仍持有任务锁。
            if isinstance(exc, (DocumentError, PdfParseError, DocxParseError, EmbeddingUnavailable)):
                reason = str(exc)
            else:
                log.exception("后台文档任务 %s 失败", claimed)
                reason = "处理异常，请根据任务编号查看工作进程日志"
            doc = dao.get_document(job.document_id, for_update=True)
            if doc is not None:
                if job.kind != "reindex":
                    if not doc.revision:
                        doc.parse_status = "failed"
                    doc.parse_error = reason
                jobs.set_status(claimed, status="failed", error=reason)
        return True


def main():
    load_dotenv(PROJECT_ROOT / ".env")
    interval = get_settings().worker.poll_interval_seconds
    logging.basicConfig(level=logging.INFO)
    try:
        while True:
            try:
                if run_one():
                    continue
            except SQLAlchemyError:
                log.exception("数据库暂不可用，稍后重新领取任务")
            sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
