from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Security
from pydantic import BaseModel

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import open_search_service
from docqa.api.evidence import EvidenceChunk, EvidenceQuery, citation_path
from docqa.chat.answers import answer_question
from docqa.chat.ollama import AnswerModelUnavailable, LocalAnswerModel
from docqa.documents.chunking import ChunkSource, TextChunkSource

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["知识库问答"])


class AnswerCitation(EvidenceChunk):
    number: int
    quote: str
    quote_sources: list[ChunkSource | TextChunkSource]


class Answer(BaseModel):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: list[AnswerCitation]


@router.post("/knowledge-bases/{base_id}/ask", response_model=Answer, response_model_exclude_none=True,
             summary="用库内证据回答单轮问题，并返回逐条引用")
def ask(base_id: UUID, body: EvidenceQuery, request: Request, model: Annotated[LocalAnswerModel, Depends()]):
    # 先在一致的数据库快照内取齐证据，再释放连接并调用本地模型。
    with open_search_service() as search:
        hits = search.search(base_id, body.query, 4, "hybrid", document_ids=body.document_ids, include_neighbors=True)
    try:
        result = answer_question(body.query, hits, model)
    except AnswerModelUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    for citation in result["citations"]:
        citation["citation_url"] = citation_path(request, citation)
    return result
