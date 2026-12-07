from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Security
from pydantic import BaseModel, Field, StringConstraints

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Search
from docqa.documents.chunking import PdfChunk

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["知识库检索"])


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256, pattern=r"^[^\x00]+$")]
    mode: Literal["keyword"] = "keyword"
    limit: int = Field(default=5, ge=1, le=50)


class SearchHit(PdfChunk):
    chunk_id: UUID
    document_id: UUID
    filename: str
    chunk_number: int
    score: float
    rank: int


@router.post("/knowledge-bases/{base_id}/search", response_model=list[SearchHit],
             response_model_exclude_none=True, summary="按关键词查找库内的 PDF 片段")
def search(base_id: UUID, body: SearchRequest, service: Search):
    return service.search(base_id, body.query, body.limit)
