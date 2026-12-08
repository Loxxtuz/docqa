"""会话持久化与有状态问答 REST 接口。"""

from datetime import datetime, timezone
from time import perf_counter
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, Security
from pydantic import BaseModel, Field, StringConstraints

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Sessions, open_search_service, open_session_service
from docqa.api.evidence import EvidenceQuery
from docqa.chat.answers import answer_question
from docqa.chat.ollama import AnswerModelUnavailable, LocalAnswerModel
from docqa.services.sessions import CitationDetail, MessageView, SessionSummary, TurnView

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["会话与历史"])

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
SessionTitle = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120, pattern=r"^[^\x00-\x1f\x7f]*$")]
SessionDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$")]
RequestId = Annotated[str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]


class CreateSessionRequest(BaseModel):
    knowledge_base_id: UUID
    title: SessionTitle = ""
    description: SessionDescription = ""


class UpdateSessionRequest(BaseModel):
    title: SessionTitle | None = None
    description: SessionDescription | None = None


class PostMessageRequest(EvidenceQuery):
    request_id: RequestId = Field(default=None, description="可选请求编号，支持幂等重试；也可通过 Idempotency-Key 头传入")


@router.post("/sessions", status_code=201, response_model=SessionSummary, summary="创建问答会话")
def create_session(body: CreateSessionRequest, response: Response, service: Sessions):
    created = service.create_session(body.knowledge_base_id, title=body.title, description=body.description)
    response.headers["Location"] = f"/sessions/{created.id}"
    return created


@router.get("/sessions", response_model=list[SessionSummary], summary="列出当前用户的会话")
def list_sessions(
    service: Sessions,
    knowledge_base_id: UUID | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
):
    return service.list_sessions(knowledge_base_id=knowledge_base_id, limit=limit, offset=offset)


@router.get("/sessions/{session_id}", response_model=SessionSummary, summary="查看单个会话详情")
def get_session(session_id: UUID, service: Sessions):
    return service.get_session(session_id)


@router.patch("/sessions/{session_id}", response_model=SessionSummary, summary="更新会话标题或说明")
def update_session(session_id: UUID, body: UpdateSessionRequest, service: Sessions):
    return service.update_session(session_id, title=body.title, description=body.description)


@router.delete("/sessions/{session_id}", status_code=204, response_class=Response, summary="删除会话及历史消息")
def delete_session(session_id: UUID, service: Sessions):
    service.delete_session(session_id)
    return Response(status_code=204)


@router.get(
    "/sessions/{session_id}/messages",
    response_model=list[MessageView],
    response_model_exclude_none=True,
    summary="按顺序分页读取会话历史消息与引用",
)
def list_messages(session_id: UUID, service: Sessions, limit: Limit = 50, offset: Offset = 0):
    return service.list_messages(session_id, limit=limit, offset=offset)


@router.post(
    "/sessions/{session_id}/messages",
    status_code=201,
    response_model=TurnView,
    response_model_exclude_none=True,
    responses={200: {"model": TurnView, "description": "重复请求编号命中已有问答记录"}},
    summary="在会话中提问并持久化本轮消息与引用",
)
def post_message(
    session_id: UUID,
    body: PostMessageRequest,
    response: Response,
    model: Annotated[LocalAnswerModel, Depends()],
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
):
    request_id = idempotency_key or body.request_id or uuid4().hex

    # 1. 短事务核对归属和幂等重放，避免在模型推理期间占用数据库写锁。
    with open_session_service() as service:
        knowledge_base_id, existing = service.prepare_turn(session_id, body.query, request_id)
    if existing is not None:
        response.status_code = 200
        return existing

    # 2. 独立只读快照完成混合检索，随后调用本地问答模型生成并校验引用。
    started_at = datetime.now(timezone.utc)
    started_clock = perf_counter()
    with open_search_service() as search:
        hits = search.search(
            knowledge_base_id,
            body.query,
            4,
            "hybrid",
            document_ids=body.document_ids,
            include_neighbors=True,
        )
    retrieval_status = "hit" if hits else "empty"
    try:
        result = answer_question(body.query, hits, model)
    except AnswerModelUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    completed_at = datetime.now(timezone.utc)
    latency_ms = max(0, int((perf_counter() - started_clock) * 1000))

    # 3. 原子提交本轮用户消息、助手答复与引用记录。
    with open_session_service() as service:
        turn, created = service.commit_turn(
            session_id,
            request_id=request_id,
            query=body.query,
            answer_result=result,
            retrieval_status=retrieval_status,
            evidence_count=len(hits),
            latency_ms=latency_ms,
            created_at=started_at,
            completed_at=completed_at,
        )
    if not created:
        response.status_code = 200
    return turn


@router.get(
    "/messages/{message_id}/citations/{citation_number}",
    response_model=CitationDetail,
    response_model_exclude_none=True,
    summary="按消息编号与引用序号查询来源详情",
)
def get_message_citation(
    message_id: UUID,
    citation_number: int,
    service: Sessions,
):
    if citation_number < 1:
        raise HTTPException(status_code=422, detail="引用序号须大于 0")
    return service.get_citation(message_id, citation_number)
