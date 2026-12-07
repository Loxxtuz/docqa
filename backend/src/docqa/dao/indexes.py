"""索引构建使用的批次读写、归属检查和覆盖数量。"""

from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from docqa.dao.models import ChunkEmbedding, Document, DocumentChunk, KnowledgeBase
from docqa.dao.retrieval_scope import scoped_chunks


class IndexDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def pending(self, base_id: UUID, model_key: str, limit: int, *, document_id: UUID | None = None, lock: bool = False):
        chunks = DocumentChunk
        query = (scoped_chunks(base_id, self.owner, chunks.id, chunks.text, chunks.context)
                 .outerjoin(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                 .where(or_(ChunkEmbedding.chunk_id.is_(None), ChunkEmbedding.model_key != model_key))
                 .order_by(chunks.id).limit(limit))
        if document_id is not None:
            query = query.where(chunks.document_id == document_id)
        if lock:
            query = query.with_for_update(of=chunks)
        return self.session.execute(query).all()

    def store(self, rows: list[dict]):
        statement = insert(ChunkEmbedding).values(rows)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[ChunkEmbedding.chunk_id],
            set_={"embedding": statement.excluded.embedding, "model_key": statement.excluded.model_key},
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
