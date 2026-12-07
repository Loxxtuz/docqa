from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import ForeignKey, Text, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from docqa.dao.models import Base, Document, DocumentChunk, KnowledgeBase


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), primary_key=True)
    model_key: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(VECTOR(512), nullable=False)


class VectorDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def _scoped(self, base_id: UUID, *columns):
        return (select(*columns).select_from(DocumentChunk).join(Document, Document.id == DocumentChunk.document_id)
                .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
                .where(KnowledgeBase.owner_id == self.owner, KnowledgeBase.id == base_id,
                       Document.parse_status == "parsed"))

    def pending(self, base_id: UUID, model_key: str, limit: int):
        chunks = DocumentChunk
        query = (self._scoped(base_id, chunks.id, chunks.text, chunks.context)
                 .outerjoin(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                 .where(or_(ChunkEmbedding.chunk_id.is_(None), ChunkEmbedding.model_key != model_key))
                 .order_by(chunks.id).limit(limit).with_for_update(of=chunks))
        return self.session.execute(query).all()

    def store(self, rows: list[dict]):
        statement = insert(ChunkEmbedding).values(rows)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[ChunkEmbedding.chunk_id],
            set_={"embedding": statement.excluded.embedding, "model_key": statement.excluded.model_key},
        ))

    def nearest(self, base_id: UUID, vector, model_key: str, limit: int):
        chunks = DocumentChunk
        distance = ChunkEmbedding.embedding.cosine_distance(vector)
        query = (self._scoped(base_id, chunks.id.label("chunk_id"), chunks.document_id, Document.filename,
                              chunks.chunk_number, chunks.kind, chunks.text, chunks.sources, chunks.context,
                              (1 - distance).label("score"))
                 .join(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                 .where(ChunkEmbedding.model_key == model_key)
                 .order_by(distance, chunks.document_id, chunks.chunk_number).limit(limit))
        return [dict(row, rank=i) for i, row in enumerate(self.session.execute(query).mappings(), 1)]
