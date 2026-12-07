from uuid import UUID

from fastapi import APIRouter, Security

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Indexes, Jobs
from docqa.retrieval.scope import DocumentScope
from docqa.services.indexing import DocumentIndexStatus
from docqa.services.jobs import JobInfo

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["索引管理"])


@router.get("/documents/{document_id}/index", summary="读取文档的索引状态")
def index_status(document_id: UUID, service: Indexes) -> DocumentIndexStatus:
    return service.status(document_id)


@router.post("/documents/{document_id}/reindex", status_code=202, summary="后台重建文档索引，force=false 时仅补建")
def reindex(document_id: UUID, service: Jobs, force: bool = True) -> JobInfo:
    return service.submit(document_id, "reindex", force=force)


@router.post("/knowledge-bases/{base_id}/vector-index", summary="为当前库补建缺失的向量")
def prepare_index(base_id: UUID, service: Indexes) -> dict[str, int]:
    return {"indexed": service.prepare(DocumentScope(base_id))}
