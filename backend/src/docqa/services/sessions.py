"""会话生命周期、历史消息持久化、幂等问答落库与引用脱敏视图。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from docqa.dao.documents import DocumentDAO
from docqa.dao.models import ChatMessage, ChatSession, MessageCitation
from docqa.dao.sessions import SessionDAO
from docqa.documents.errors import ResourceNotFound, UploadConflict
from docqa.documents.models import ChunkContext, ChunkLocation

MAX_AUTO_TITLE_CHARS = 40


class SessionSummary(BaseModel):
    id: UUID
    knowledge_base_id: UUID
    title: str
    description: str
    message_count: int = 0
    created_at: datetime
    updated_at: datetime


class CitationDetail(BaseModel):
    number: int
    filename: str
    revision: int
    chunk_number: int
    kind: Literal["text", "table"]
    source_deleted: bool = False
    document_id: UUID | None = None
    chunk_id: UUID | None = None
    quote: str | None = None
    quote_sources: list[ChunkLocation] = Field(default_factory=list)
    sources: list[ChunkLocation] = Field(default_factory=list)
    context: list[ChunkContext] = Field(default_factory=list)
    citation_url: str | None = None
    preview_url: str | None = None


class MessageView(BaseModel):
    id: UUID
    session_id: UUID
    request_id: str | None = None
    sequence: int
    role: Literal["user", "assistant"]
    content: str
    status: Literal["completed", "answered", "insufficient_evidence", "failed"]
    retrieval_status: Literal["hit", "empty", "failed"] | None = None
    evidence_count: int = 0
    latency_ms: int | None = None
    error: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    citations: list[CitationDetail] = Field(default_factory=list)


class TurnView(BaseModel):
    session_id: UUID
    request_id: str
    user_message: MessageView
    assistant_message: MessageView


def _default_title(question: str) -> str:
    cleaned = " ".join(question.split())
    if len(cleaned) <= MAX_AUTO_TITLE_CHARS:
        return cleaned
    return cleaned[:MAX_AUTO_TITLE_CHARS].rstrip() + "…"


def _preview_url(document_id: UUID, revision: int, sources: list[dict]) -> str | None:
    if not sources:
        return None
    first = sources[0]
    if "page_number" in first:
        offset = max(0, int(first["page_number"]) - 1)
        return f"/documents/{document_id}/pages?revision={revision}&offset={offset}&limit=1"
    if "start_line" in first:
        start_line = max(1, int(first["start_line"]))
        end_line = max(start_line, int(first.get("end_line", start_line)))
        return f"/documents/{document_id}/text?revision={revision}&offset={start_line - 1}&limit={end_line - start_line + 1}"
    if "block_index" in first:
        block_index = int(first["block_index"])
        if block_index >= 1:
            return f"/documents/{document_id}/blocks?revision={revision}&offset={block_index - 1}&limit=1"
    return None


def build_citation_view(record: MessageCitation) -> CitationDetail:
    """将数据库引用记录转为对外视图，源文档删除时自动隐藏原文摘录和定位。"""
    deleted = record.document_id is None or record.chunk_id is None
    if deleted:
        return CitationDetail(
            number=record.citation_number,
            filename=record.filename,
            revision=record.revision,
            chunk_number=record.chunk_number,
            kind=record.kind,
            source_deleted=True,
        )
    doc_id = record.document_id
    chunk_id = record.chunk_id
    assert doc_id is not None and chunk_id is not None
    return CitationDetail(
        number=record.citation_number,
        filename=record.filename,
        revision=record.revision,
        chunk_number=record.chunk_number,
        kind=record.kind,
        source_deleted=False,
        document_id=doc_id,
        chunk_id=chunk_id,
        quote=record.quote,
        quote_sources=record.quote_sources,
        sources=record.chunk_sources,
        context=record.context,
        citation_url=f"/documents/{doc_id}/citations/{chunk_id}",
        preview_url=_preview_url(doc_id, record.revision, record.quote_sources or record.chunk_sources),
    )


def build_message_view(message: ChatMessage, citations: list[MessageCitation]) -> MessageView:
    return MessageView(
        id=message.id,
        session_id=message.session_id,
        request_id=message.request_id,
        sequence=message.sequence,
        role=message.role,
        content=message.content,
        status=message.status,
        retrieval_status=message.retrieval_status,
        evidence_count=message.evidence_count,
        latency_ms=message.latency_ms,
        error=message.error,
        created_at=message.created_at,
        completed_at=message.completed_at,
        citations=[build_citation_view(item) for item in citations],
    )


class SessionService:
    """负责会话管理、消息持久化与幂等重试，不直接耦合检索或生成模型。"""

    def __init__(self, sessions: SessionDAO, documents: DocumentDAO):
        self.sessions = sessions
        self.documents = documents

    def _require_base(self, base_id: UUID) -> None:
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")

    def _require_session(self, session_id: UUID, *, for_update: bool = False) -> ChatSession:
        record = self.sessions.get_session(session_id, for_update=for_update)
        if record is None:
            raise ResourceNotFound("会话不存在")
        return record

    def _to_summary(self, record: ChatSession, message_count: int) -> SessionSummary:
        return SessionSummary(
            id=record.id,
            knowledge_base_id=record.knowledge_base_id,
            title=record.title,
            description=record.description,
            message_count=message_count,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def create_session(self, knowledge_base_id: UUID, title: str = "", description: str = "") -> SessionSummary:
        self._require_base(knowledge_base_id)
        record = self.sessions.create_session(knowledge_base_id, title=title, description=description)
        return self._to_summary(record, 0)

    def list_sessions(
        self,
        *,
        knowledge_base_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SessionSummary]:
        if knowledge_base_id is not None:
            self._require_base(knowledge_base_id)
        records = self.sessions.list_sessions(knowledge_base_id=knowledge_base_id, limit=limit, offset=offset)
        counts = self.sessions.message_counts([item.id for item in records])
        return [self._to_summary(item, counts.get(item.id, 0)) for item in records]

    def get_session(self, session_id: UUID) -> SessionSummary:
        record = self._require_session(session_id)
        counts = self.sessions.message_counts([record.id])
        return self._to_summary(record, counts.get(record.id, 0))

    def update_session(
        self,
        session_id: UUID,
        *,
        title: str | None = None,
        description: str | None = None,
    ) -> SessionSummary:
        record = self._require_session(session_id, for_update=True)
        if title is not None:
            record.title = title
        if description is not None:
            record.description = description
        counts = self.sessions.message_counts([record.id])
        return self._to_summary(record, counts.get(record.id, 0))

    def delete_session(self, session_id: UUID) -> None:
        if not self.sessions.delete_session(session_id):
            raise ResourceNotFound("会话不存在")

    def list_messages(self, session_id: UUID, *, limit: int = 50, offset: int = 0) -> list[MessageView]:
        self._require_session(session_id)
        messages = self.sessions.list_messages(session_id, limit=limit, offset=offset)
        assistant_ids = [msg.id for msg in messages if msg.role == "assistant"]
        citations_by_msg = self.sessions.list_citations_for_messages(assistant_ids)
        return [build_message_view(msg, citations_by_msg.get(msg.id, [])) for msg in messages]

    def get_citation(self, message_id: UUID, citation_number: int) -> CitationDetail:
        record = self.sessions.get_citation(message_id, citation_number)
        if record is None:
            raise ResourceNotFound("引用记录不存在")
        return build_citation_view(record)

    def _existing_turn(self, session_id: UUID, request_id: str, query: str) -> TurnView | None:
        existing = self.sessions.find_turn_by_request(session_id, request_id)
        if existing is None:
            return None
        user_msg, assistant_msg = existing
        if user_msg.content != query:
            raise UploadConflict("请求编号已被其他问题使用，请核对原始请求")
        citations = self.sessions.list_citations_for_messages([assistant_msg.id]).get(assistant_msg.id, [])
        return TurnView(
            session_id=session_id,
            request_id=request_id,
            user_message=build_message_view(user_msg, []),
            assistant_message=build_message_view(assistant_msg, citations),
        )

    def prepare_turn(self, session_id: UUID, query: str, request_id: str) -> tuple[UUID, TurnView | None]:
        """校验会话归属并检查幂等重放，供检索和模型调用前执行。"""
        record = self._require_session(session_id)
        existing = self._existing_turn(session_id, request_id, query)
        return record.knowledge_base_id, existing

    def commit_turn(
        self,
        session_id: UUID,
        *,
        request_id: str,
        query: str,
        answer_result: dict,
        retrieval_status: Literal["hit", "empty", "failed"],
        evidence_count: int,
        latency_ms: int,
        created_at: datetime,
        completed_at: datetime,
    ) -> tuple[TurnView, bool]:
        """加锁落库本轮用户消息、助手答复与引用；并发重放返回已有结果。"""
        record = self._require_session(session_id, for_update=True)
        existing = self._existing_turn(session_id, request_id, query)
        if existing is not None:
            return existing, False

        if not record.title.strip():
            record.title = _default_title(query)

        user_msg, assistant_msg, citations = self.sessions.append_turn(
            record,
            request_id=request_id,
            user_content=query,
            assistant_content=answer_result["answer"],
            status=answer_result["status"],
            retrieval_status=retrieval_status,
            evidence_count=evidence_count,
            latency_ms=latency_ms,
            citations=answer_result["citations"],
            created_at=created_at,
            completed_at=completed_at,
        )
        view = TurnView(
            session_id=session_id,
            request_id=request_id,
            user_message=build_message_view(user_msg, []),
            assistant_message=build_message_view(assistant_msg, citations),
        )
        return view, True
