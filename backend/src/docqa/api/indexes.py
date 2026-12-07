from uuid import UUID

from fastapi import APIRouter, Security

from docqa.api.auth import AuthenticatedRoute, bearer
from docqa.api.dependencies import Indexes
from docqa.services.indexing import DocumentIndexStatus, IndexBuildResult

router = APIRouter(route_class=AuthenticatedRoute, dependencies=[Security(bearer)], tags=["索引管理"])


@router.get("/documents/{document_id}/index", summary="读取文档的索引状态")
def index_status(document_id: UUID, service: Indexes) -> DocumentIndexStatus:
    return service.status(document_id)


@router.post("/documents/{document_id}/reindex", summary="补建文档索引，force=true 时重新计算")
def reindex(document_id: UUID, service: Indexes, force: bool = False) -> IndexBuildResult:
    return service.build_document(document_id, force=force)


@router.post("/knowledge-bases/{base_id}/vector-index", summary="为当前库补建缺失的向量")
def prepare_index(base_id: UUID, service: Indexes) -> dict[str, int]:
    return {"indexed": service.prepare_base(base_id)}
