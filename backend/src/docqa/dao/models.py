from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, Computed, DateTime, ForeignKey, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from docqa.retrieval.embedding import MAAS_DIMENSIONS, is_maas_model


class Base(DeclarativeBase):
    pass


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("size_bytes > 0"),
        CheckConstraint("parse_status IN ('not_parsed', 'parsed', 'no_text', 'failed')"),
        CheckConstraint("page_count > 0"),
        UniqueConstraint("knowledge_base_id", "upload_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    knowledge_base_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id"))
    original_name: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(Text)
    content: Mapped[bytes] = mapped_column(deferred=True, deferred_raiseload=True)
    upload_key: Mapped[str | None] = mapped_column(Text)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    parse_status: Mapped[str] = mapped_column(Text, server_default="not_parsed")
    parse_error: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None]
    parser_version: Mapped[int | None]
    revision: Mapped[int] = mapped_column(server_default="0")
    chunk_version: Mapped[int | None]


class DocumentText(Base):
    __tablename__ = "document_texts"
    __table_args__ = (CheckConstraint("line_count >= 0"),)

    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True, server_default="1")
    encoding: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    line_count: Mapped[int]


class DocumentPage(Base):
    __tablename__ = "document_pages"
    __table_args__ = (CheckConstraint("page_number > 0"),)

    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True, server_default="1")
    page_number: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    blocks: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")


class DocumentDocx(Base):
    __tablename__ = "document_docx"
    __table_args__ = (CheckConstraint("block_count >= 0"),)

    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True, server_default="1")
    block_count: Mapped[int] = mapped_column(server_default="0")
    payload: Mapped[dict] = mapped_column(JSONB)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "revision", "chunk_number"),
        CheckConstraint("chunk_number > 0"),
        CheckConstraint("kind IN ('text', 'table')"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(server_default="1")
    chunk_number: Mapped[int]
    kind: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    sources: Mapped[list[dict]] = mapped_column(JSONB)
    context: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")

    keyword_terms: Mapped[list[str]] = mapped_column(
        ARRAY(Text), Computed("docqa_chunk_terms(text, context)", persisted=True), deferred=True,
    )


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), primary_key=True)
    model_key: Mapped[str] = mapped_column(Text)
    input_digest: Mapped[bytes | None]
    embedding = mapped_column(VECTOR(512), nullable=False)


class MaaSChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings_maas"

    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), primary_key=True)
    model_key: Mapped[str] = mapped_column(Text)
    input_digest: Mapped[bytes | None]
    embedding = mapped_column(VECTOR(MAAS_DIMENSIONS), nullable=False)


def embedding_table(model_key: str):
    return MaaSChunkEmbedding if is_maas_model(model_key) else ChunkEmbedding


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)
    encoding: Mapped[str | None] = mapped_column(Text)
    force: Mapped[bool] = mapped_column(server_default="false")
    status: Mapped[str] = mapped_column(Text, server_default="queued")
    stage: Mapped[str] = mapped_column(Text, server_default="queued")
    progress: Mapped[int] = mapped_column(server_default="0")
    vectors_written: Mapped[int | None]
    attempts: Mapped[int] = mapped_column(server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[str] = mapped_column(Text)
    knowledge_base_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(Text, server_default="")
    description: Mapped[str] = mapped_column(Text, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence"),
        UniqueConstraint("session_id", "request_id", "role"),
        CheckConstraint("sequence > 0"),
        CheckConstraint("role IN ('user', 'assistant')"),
        CheckConstraint("status IN ('completed', 'answered', 'insufficient_evidence', 'failed')"),
        CheckConstraint("retrieval_status IN ('hit', 'empty', 'failed')"),
        CheckConstraint("evidence_count >= 0"),
        CheckConstraint("latency_ms >= 0"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"))
    request_id: Mapped[str | None] = mapped_column(Text)
    sequence: Mapped[int]
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="completed")
    retrieval_status: Mapped[str | None] = mapped_column(Text)
    evidence_count: Mapped[int] = mapped_column(server_default="0")
    latency_ms: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MessageCitation(Base):
    __tablename__ = "message_citations"
    __table_args__ = (
        UniqueConstraint("message_id", "citation_number"),
        CheckConstraint("citation_number > 0"),
        CheckConstraint("revision > 0"),
        CheckConstraint("chunk_number > 0"),
        CheckConstraint("kind IN ('text', 'table')"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    message_id: Mapped[UUID] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"))
    citation_number: Mapped[int]
    document_id: Mapped[UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    chunk_id: Mapped[UUID | None] = mapped_column(ForeignKey("document_chunks.id", ondelete="SET NULL"))
    revision: Mapped[int]
    filename: Mapped[str] = mapped_column(Text)
    chunk_number: Mapped[int]
    kind: Mapped[str] = mapped_column(Text)
    quote: Mapped[str] = mapped_column(Text)
    quote_sources: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")
    chunk_sources: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")
    context: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")
