from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Security
from pydantic import BaseModel, Field, StringConstraints

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Search
from docqa.documents.chunking import Chunk
from docqa.retrieval.recall import RecallMode

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["知识库检索"])


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256, pattern=r"^[^\x00]+$")]
    mode: RecallMode = "keyword"
    include_neighbors: bool = Field(default=False, description="附上命中 TXT 片段在同一条款内的前后原文")
    limit: int = Field(default=5, ge=1, le=50)
    document_ids: tuple[UUID, ...] | None = Field(
        default=None, min_length=1, max_length=50, description="限定检索的文档 ID，省略时检索整个知识库",
    )


class EvidenceChunk(Chunk):
    revision: int
    chunk_id: UUID
    document_id: UUID
    filename: str
    citation_url: str
    chunk_number: int


class SearchHit(EvidenceChunk):
    neighbors: list[EvidenceChunk] | None = None
    score: float
    rank: int
    keyword_rank: int | None = None
    vector_rank: int | None = None
    keyword_score: float | None = None
    vector_score: float | None = None


@router.post("/knowledge-bases/{base_id}/search", response_model=list[SearchHit],
             response_model_exclude_none=True, summary="按指定模式检索库内片段")
def search(base_id: UUID, body: SearchRequest, service: Search, request: Request):
    hits = service.search(base_id, body.query, body.limit, body.mode, document_ids=body.document_ids,
                          include_neighbors=body.include_neighbors)
    for hit in hits:
        for chunk in [hit, *hit.get("neighbors", [])]:
            chunk["citation_url"] = request.url_for("citation", document_id=chunk["document_id"],
                                                    chunk_id=chunk["chunk_id"]).path
    return hits
