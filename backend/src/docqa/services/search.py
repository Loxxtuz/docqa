from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.search import SearchDAO
from docqa.documents.errors import ResourceNotFound
from docqa.retrieval.fusion import fuse
from docqa.services.vector_index import VectorIndex
from docqa.retrieval.keywords import analyze_query


class SearchService:
    def __init__(self, documents: DocumentDAO, search: SearchDAO, vectors: VectorIndex):
        self.documents = documents
        self.index = search
        self.vectors = vectors

    def require_base(self, base_id: UUID):
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")

    def prepare(self, base_id: UUID) -> int:
        self.require_base(base_id)
        return self.vectors.prepare(base_id)

    def search(self, base_id: UUID, query: str, limit: int, mode: str = "keyword"):
        self.require_base(base_id)
        if mode == "keyword":
            return self.index.keyword_search(base_id, analyze_query(query), limit)
        semantic = self.vectors.search(base_id, query, limit)
        if mode == "vector":
            return semantic
        keyword = self.index.keyword_search(base_id, analyze_query(query), limit)
        return fuse(keyword, semantic, limit)
