from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from docqa.dao.models import Document, KnowledgeBase, ProcessingJob

ACTIVE = ("queued", "running")


class JobDAO:
    def __init__(self, session: Session):
        self.session = session

    def create(self, document: Document, kind: str, encoding: str | None = None, force: bool = False):
        job = ProcessingJob(document_id=document.id, kind=kind, encoding=encoding, force=force)
        self.session.add(job)
        self.session.flush()
        return job

    def owned(self, job_id: UUID, owner: str) -> ProcessingJob | None:
        return self.session.scalar(select(ProcessingJob).join(Document).join(KnowledgeBase).where(
            ProcessingJob.id == job_id, KnowledgeBase.owner_id == owner,
        ))

    def _for_document(self, document_id: UUID):
        return select(ProcessingJob).where(ProcessingJob.document_id == document_id).order_by(
            ProcessingJob.created_at.desc(), ProcessingJob.id,
        )

    def list_jobs(self, document_id: UUID, limit: int, offset: int):
        return self.session.scalars(self._for_document(document_id).limit(limit).offset(offset)).all()

    def latest(self, document_id: UUID, *, kind: str | None = None):
        query = self._for_document(document_id)
        if kind:
            query = query.where(ProcessingJob.kind == kind)
        return self.session.scalar(query.limit(1))

    def active(self, document_id: UUID):
        return self.session.scalar(self._for_document(document_id).where(ProcessingJob.status.in_(ACTIVE)))

    def claim(self, job_id: UUID | None) -> UUID | None:
        # 工作事务持有任务锁直至发布或回滚。进程退出时 PostgreSQL 会释放它，
        # 下一位工作进程即可接管仍标为 running 的任务。
        if job_id is None:
            ids = select(ProcessingJob.id).where(ProcessingJob.status == "running")
            queued = select(ProcessingJob.id).where(ProcessingJob.status == "queued").order_by(
                ProcessingJob.created_at, ProcessingJob.id,
            ).limit(1)
            candidates = self.session.scalars(ids.union_all(queued)).all()
        else:
            candidates = [job_id]
        for candidate in candidates:
            key = int.from_bytes(candidate.bytes[:8], "big", signed=True)
            if self.session.scalar(select(func.pg_try_advisory_xact_lock(key))):
                # 可能刚好有另一个进程在取得锁前完成任务。
                pending = select(ProcessingJob.id).where(ProcessingJob.id == candidate, ProcessingJob.status.in_(ACTIVE))
                if self.session.scalar(pending):
                    return candidate
        return None

    def set_status(self, job_id: UUID, **values):
        self.session.execute(update(ProcessingJob).where(ProcessingJob.id == job_id).values(**values))
