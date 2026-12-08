"""会话、消息与引用记录的持久化仓储，所有查询严格按用户归属隔离。"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from docqa.dao.models import ChatMessage, ChatSession, MessageCitation


class SessionDAO:
    """封装 chat_sessions、chat_messages 和 message_citations 的读写，事务由调用方管理。"""

    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def create_session(self, knowledge_base_id: UUID, title: str = "", description: str = "") -> ChatSession:
        record = ChatSession(
            owner_id=self.owner,
            knowledge_base_id=knowledge_base_id,
            title=title,
            description=description,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def get_session(self, session_id: UUID, *, for_update: bool = False) -> ChatSession | None:
        query = select(ChatSession).where(ChatSession.id == session_id, ChatSession.owner_id == self.owner)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(query)

    def list_sessions(
        self,
        *,
        knowledge_base_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[ChatSession]:
        query = select(ChatSession).where(ChatSession.owner_id == self.owner)
        if knowledge_base_id is not None:
            query = query.where(ChatSession.knowledge_base_id == knowledge_base_id)
        query = query.order_by(ChatSession.updated_at.desc(), ChatSession.id).limit(limit).offset(offset)
        return self.session.scalars(query).all()

    def message_counts(self, session_ids: Sequence[UUID]) -> dict[UUID, int]:
        if not session_ids:
            return {}
        rows = self.session.execute(
            select(ChatMessage.session_id, func.count(ChatMessage.id))
            .where(ChatMessage.session_id.in_(session_ids))
            .group_by(ChatMessage.session_id)
        ).all()
        return {sid: int(count) for sid, count in rows}

    def delete_session(self, session_id: UUID) -> bool:
        statement = (
            delete(ChatSession)
            .where(ChatSession.id == session_id, ChatSession.owner_id == self.owner)
            .returning(ChatSession.id)
        )
        return self.session.scalar(statement) is not None

    def list_messages(self, session_id: UUID, *, limit: int = 50, offset: int = 0) -> Sequence[ChatMessage]:
        query = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.sequence.asc())
            .limit(limit)
            .offset(offset)
        )
        return self.session.scalars(query).all()

    def find_turn_by_request(self, session_id: UUID, request_id: str) -> tuple[ChatMessage, ChatMessage] | None:
        rows = self.session.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id, ChatMessage.request_id == request_id)
            .order_by(ChatMessage.sequence.asc())
        ).all()
        user_msg = next((row for row in rows if row.role == "user"), None)
        assistant_msg = next((row for row in rows if row.role == "assistant"), None)
        if user_msg is not None and assistant_msg is not None:
            return user_msg, assistant_msg
        return None

    def next_sequence(self, session_id: UUID) -> int:
        latest = self.session.scalar(
            select(func.coalesce(func.max(ChatMessage.sequence), 0)).where(ChatMessage.session_id == session_id)
        )
        return int(latest or 0) + 1

    def append_turn(
        self,
        chat_session: ChatSession,
        *,
        request_id: str,
        user_content: str,
        assistant_content: str,
        status: str,
        retrieval_status: str,
        evidence_count: int,
        latency_ms: int,
        citations: Sequence[dict],
        created_at: datetime,
        completed_at: datetime,
        error: str | None = None,
    ) -> tuple[ChatMessage, ChatMessage, list[MessageCitation]]:
        seq = self.next_sequence(chat_session.id)
        user_msg = ChatMessage(
            session_id=chat_session.id,
            request_id=request_id,
            sequence=seq,
            role="user",
            content=user_content,
            status="completed",
            created_at=created_at,
            completed_at=created_at,
        )
        assistant_msg = ChatMessage(
            session_id=chat_session.id,
            request_id=request_id,
            sequence=seq + 1,
            role="assistant",
            content=assistant_content,
            status=status,
            retrieval_status=retrieval_status,
            evidence_count=evidence_count,
            latency_ms=latency_ms,
            error=error,
            created_at=created_at,
            completed_at=completed_at,
        )
        self.session.add_all([user_msg, assistant_msg])
        self.session.flush()

        saved_citations: list[MessageCitation] = []
        for item in citations:
            record = MessageCitation(
                message_id=assistant_msg.id,
                citation_number=item["number"],
                document_id=item["document_id"],
                chunk_id=item["chunk_id"],
                revision=item["revision"],
                filename=item["filename"],
                chunk_number=item["chunk_number"],
                kind=item["kind"],
                quote=item["quote"],
                quote_sources=item["quote_sources"],
                chunk_sources=item["sources"],
                context=item.get("context", []),
            )
            saved_citations.append(record)
        if saved_citations:
            self.session.add_all(saved_citations)
            self.session.flush()

        chat_session.updated_at = completed_at
        return user_msg, assistant_msg, saved_citations

    def list_citations_for_messages(self, message_ids: Sequence[UUID]) -> dict[UUID, list[MessageCitation]]:
        if not message_ids:
            return {}
        rows = self.session.scalars(
            select(MessageCitation)
            .where(MessageCitation.message_id.in_(message_ids))
            .order_by(MessageCitation.message_id, MessageCitation.citation_number.asc())
        ).all()
        grouped: dict[UUID, list[MessageCitation]] = defaultdict(list)
        for row in rows:
            grouped[row.message_id].append(row)
        return dict(grouped)

    def get_citation(self, message_id: UUID, citation_number: int) -> MessageCitation | None:
        query = (
            select(MessageCitation)
            .join(ChatMessage, ChatMessage.id == MessageCitation.message_id)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                MessageCitation.message_id == message_id,
                MessageCitation.citation_number == citation_number,
                ChatSession.owner_id == self.owner,
            )
        )
        return self.session.scalar(query)
