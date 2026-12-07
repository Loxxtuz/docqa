"""索引构建使用的批次读写、归属检查和覆盖数量。"""

from uuid import UUID

from sqlalchemy import LargeBinary, and_, column, delete, func, or_, select, true, update, values
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from docqa.dao.models import ChunkEmbedding, Document, DocumentChunk, KnowledgeBase
from docqa.dao.retrieval_scope import scoped_chunks


class IndexDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def _pending(self, base_id: UUID, model_key: str, *columns):
        chunks = DocumentChunk
        return (scoped_chunks(base_id, self.owner, *columns)
                .outerjoin(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                .where(or_(ChunkEmbedding.chunk_id.is_(None), ChunkEmbedding.model_key != model_key)))

    def has_pending(self, base_id: UUID, model_key: str) -> bool:
        return self.session.scalar(select(self._pending(base_id, model_key, DocumentChunk.id).exists()))

    def pending_batches(self, base_id: UUID, model_key: str, size: int, document_id: UUID | None):
        chunks = DocumentChunk
        query = self._pending(base_id, model_key, chunks.id, chunks.text, chunks.context)
        if document_id is not None:
            query = query.where(chunks.document_id == document_id)
        query = query.order_by(chunks.id).with_for_update(of=chunks).execution_options(yield_per=size)
        with self.session.execute(query) as result:
            yield from result.partitions(size)

    def reusable_vectors(self, base_id: UUID, model_key: str, digests: list[bytes]) -> dict:
        vectors = ChunkEmbedding
        requested = values(column("digest", LargeBinary), name="requested").data([(digest,) for digest in digests])
        # 同一段模板可能出现很多次，每个摘要只取当前库的一条记录。
        match = (scoped_chunks(base_id, self.owner, vectors.embedding)
                 .join(vectors, vectors.chunk_id == DocumentChunk.id)
                 .where(vectors.model_key == model_key, vectors.input_digest == requested.c.digest)
                 .order_by(vectors.chunk_id).limit(1).correlate(requested).lateral())
        query = select(requested.c.digest, match.c.embedding).select_from(requested.join(match, true()))
        return dict(self.session.execute(query).all())

    def store(self, rows: list[dict]):
        statement = insert(ChunkEmbedding).values(rows)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[ChunkEmbedding.chunk_id],
            set_={"embedding": statement.excluded.embedding, "model_key": statement.excluded.model_key,
                  "input_digest": statement.excluded.input_digest},
        ))

    def lock_base(self, base_id: UUID):
        statement = (select(KnowledgeBase.id)
                     .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == self.owner)
                     .with_for_update(key_share=True))
        self.session.execute(statement).scalar_one()

    def status(self, document_id: UUID, model_key: str):
        chunks = DocumentChunk
        vectors = ChunkEmbedding
        # 一个查询读取同一快照，空文档与还没有向量的片段也要计入。
        statement = (select(Document.id.label("document_id"), Document.parse_status, Document.media_type,
                            Document.chunk_version, func.count(chunks.id).label("chunk_count"),
                            func.count(chunks.id).filter(func.cardinality(chunks.keyword_terms) > 0).label("keyword_chunks"),
                            func.count(vectors.chunk_id).label("vector_chunks"))
                     .select_from(Document).join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
                     .outerjoin(chunks, chunks.document_id == Document.id)
                     .outerjoin(vectors, and_(vectors.chunk_id == chunks.id, vectors.model_key == model_key))
                     .where(Document.id == document_id, KnowledgeBase.owner_id == self.owner).group_by(Document.id))
        return self.session.execute(statement).mappings().one_or_none()

    def reset_document(self, document: Document) -> None:
        # 显式更新生成列依赖的正文，使 PostgreSQL 按当前规则重算词项，同时保留片段 ID。
        ids = scoped_chunks(document.knowledge_base_id, self.owner, DocumentChunk.id).where(
            DocumentChunk.document_id == document.id)
        self.session.execute(update(DocumentChunk).where(DocumentChunk.id.in_(ids))
                             .values(text=DocumentChunk.text).execution_options(synchronize_session=False))
        self.session.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(ids))
                             .execution_options(synchronize_session=False))
