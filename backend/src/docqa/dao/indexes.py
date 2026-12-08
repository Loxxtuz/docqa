"""索引构建使用的批次读写、归属检查和覆盖数量。"""

from uuid import UUID

from sqlalchemy import LargeBinary, and_, column, func, or_, select, true, values
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from docqa.dao.models import Document, DocumentChunk, KnowledgeBase, embedding_table
from docqa.dao.retrieval_scope import scoped_chunks
from docqa.retrieval.scope import DocumentScope


class IndexDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def _pending(self, scope: DocumentScope, model_key: str, *columns):
        chunks = DocumentChunk
        vectors = embedding_table(model_key)
        return (scoped_chunks(scope, self.owner, *columns)
                .outerjoin(vectors, vectors.chunk_id == chunks.id)
                .where(or_(vectors.chunk_id.is_(None), vectors.model_key != model_key)))

    def has_pending(self, scope: DocumentScope, model_key: str) -> bool:
        return self.session.scalar(select(self._pending(scope, model_key, DocumentChunk.id).exists()))

    def pending_batches(self, scope: DocumentScope, model_key: str, size: int):
        chunks = DocumentChunk
        query = self._pending(scope, model_key, chunks.id, chunks.text, chunks.context)
        query = query.order_by(chunks.id).with_for_update(of=chunks).execution_options(yield_per=size)
        with self.session.execute(query) as result:
            yield from result.partitions(size)

    def reusable_vectors(self, base_id: UUID, model_key: str, digests: list[bytes]) -> dict:
        vectors = embedding_table(model_key)
        requested = values(column("digest", LargeBinary), name="requested").data([(digest,) for digest in digests])
        # 已发布的历史片段也可复用。同库、同模型且索引输入完全一致才复用。
        match = (select(vectors.embedding).select_from(vectors)
                 .join(DocumentChunk, DocumentChunk.id == vectors.chunk_id)
                 .join(Document, Document.id == DocumentChunk.document_id)
                 .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
                 .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == self.owner,
                        vectors.model_key == model_key, vectors.input_digest == requested.c.digest)
                 .order_by(vectors.chunk_id).limit(1).correlate(requested).lateral())
        query = select(requested.c.digest, match.c.embedding).select_from(requested.join(match, true()))
        return dict(self.session.execute(query).all())

    def store(self, model_key: str, rows: list[dict]):
        vectors = embedding_table(model_key)
        statement = insert(vectors).values(rows)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[vectors.chunk_id],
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
        vectors = embedding_table(model_key)
        # 一个查询读取同一快照，空文档与还没有向量的片段也要计入。
        statement = (select(Document.id.label("document_id"), Document.parse_status, Document.media_type,
                            Document.revision, Document.chunk_version, func.count(chunks.id).label("chunk_count"),
                            func.count(chunks.id).filter(func.cardinality(chunks.keyword_terms) > 0).label("keyword_chunks"),
                            func.count(vectors.chunk_id).label("vector_chunks"))
                     .select_from(Document).join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
                     .outerjoin(chunks, and_(chunks.document_id == Document.id, chunks.revision == Document.revision))
                     .outerjoin(vectors, and_(vectors.chunk_id == chunks.id, vectors.model_key == model_key))
                     .where(Document.id == document_id, KnowledgeBase.owner_id == self.owner).group_by(Document.id))
        return self.session.execute(statement).mappings().one_or_none()
