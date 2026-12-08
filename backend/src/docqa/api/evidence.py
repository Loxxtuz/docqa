from typing import Annotated
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, Field, StringConstraints

from docqa.documents.chunking import Chunk


class EvidenceQuery(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256, pattern=r"^[^\x00]+$")]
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


def citation_path(request: Request, chunk: dict) -> str:
    return request.url_for("citation", document_id=chunk["document_id"], chunk_id=chunk["chunk_id"]).path
