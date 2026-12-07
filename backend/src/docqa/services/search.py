from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.search import SearchDAO
from docqa.documents.errors import ResourceNotFound
from docqa.retrieval.fusion import fuse
from docqa.retrieval.policy import candidate_limit
from docqa.retrieval.keywords import analyze_query
from docqa.services.vector_index import VectorIndex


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
        analyzed = analyze_query(query)
        if mode == "keyword":
            candidates = self.index.keyword_candidates(base_id, analyzed, limit)
        elif not any(char.isalnum() for char in analyzed.text):
            candidates = []
        else:
            pool = candidate_limit(limit) if mode == "hybrid" else limit
            candidates = self.vectors.search(base_id, query, pool, analyzed.identifiers)
            if mode == "hybrid":
                lexical = self.index.keyword_candidates(base_id, analyzed, pool)
                candidates = fuse(lexical, candidates, limit)
        return self.index.hydrate(base_id, candidates)
