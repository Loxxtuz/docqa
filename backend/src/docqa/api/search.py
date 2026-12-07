from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Security
from pydantic import BaseModel, Field, StringConstraints

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Search
from docqa.documents.chunking import Chunk

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["知识库检索"])


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256, pattern=r"^[^\x00]+$")]
    mode: Literal["keyword", "vector", "hybrid"] = "keyword"
    limit: int = Field(default=5, ge=1, le=50)


class SearchHit(Chunk):
    chunk_id: UUID
    document_id: UUID
    filename: str
    chunk_number: int
    score: float
    rank: int
    keyword_rank: int | None = None
    vector_rank: int | None = None
    keyword_score: float | None = None
    vector_score: float | None = None


@router.post("/knowledge-bases/{base_id}/search", response_model=list[SearchHit],
             response_model_exclude_none=True, summary="按指定模式检索库内片段")
def search(base_id: UUID, body: SearchRequest, service: Search):
    return service.search(base_id, body.query, body.limit, body.mode)


@router.post("/knowledge-bases/{base_id}/vector-index", summary="为当前库补建缺失的向量")
def prepare_index(base_id: UUID, service: Search) -> dict[str, int]:
    return {"indexed": service.prepare(base_id)}
