from collections.abc import Callable
from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.search import SearchDAO
from docqa.dao.vectors import VectorDAO
from docqa.documents.errors import ResourceNotFound
from docqa.retrieval.embeddings import MODEL_KEY, QUERY_PREFIX, local_encoder
from docqa.retrieval.fusion import fuse
from docqa.retrieval.keywords import analyze_query
from docqa.retrieval.policy import RecallPolicy, candidate_limit, semantic_query


class SearchService:
    def __init__(self, documents: DocumentDAO, search: SearchDAO, vectors: VectorDAO,
                 prepare_vectors: Callable[[UUID], int]):
        self.documents = documents
        self.index = search
        self.vectors = vectors
        self.prepare_vectors = prepare_vectors

    def require_base(self, base_id: UUID):
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")

    def search(self, base_id: UUID, query: str, limit: int, mode: str = "keyword"):
        analyzed = analyze_query(query)
        if mode == "keyword":
            self.require_base(base_id)
            candidates = self.index.keyword_candidates(base_id, analyzed, limit)
        elif not any(char.isalnum() for char in analyzed.text):
            self.require_base(base_id)
            candidates = []
        else:
            self.prepare_vectors(base_id)
            pool = candidate_limit(limit) if mode == "hybrid" else limit
            vector, = local_encoder().encode([QUERY_PREFIX + semantic_query(query)])
            candidates = self.vectors.nearest(base_id, vector, MODEL_KEY, pool,
                                              analyzed.identifiers, RecallPolicy.from_env())
            if mode == "hybrid":
                lexical = self.index.keyword_candidates(base_id, analyzed, pool)
                candidates = fuse(lexical, candidates, limit)
        return self.index.hydrate(base_id, candidates)
