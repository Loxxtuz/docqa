from collections.abc import Callable
from functools import cache, partial
from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.search import SearchDAO
from docqa.dao.vectors import VectorDAO
from docqa.documents.errors import ResourceNotFound
from docqa.retrieval.embedding_config import MAAS_MODEL_KEY, MODEL_KEY
from docqa.retrieval.embeddings import QUERY_PREFIX, active_model_key, local_encoder
from docqa.retrieval.keywords import analyze_query
from docqa.retrieval.maas_embeddings import MaaSEncoder
from docqa.retrieval.policy import RecallPolicy, semantic_query
from docqa.retrieval.recall import RecallMode, recall, recall_keywords
from docqa.retrieval.scope import DocumentScope


class SearchService:
    def __init__(self, documents: DocumentDAO, search: SearchDAO, vectors: VectorDAO,
                 prepare_vectors: Callable[[DocumentScope], int]):
        self.documents = documents
        self.index = search
        self.vectors = vectors
        self.prepare_vectors = prepare_vectors

    def require_base(self, base_id: UUID):
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")

    def search(self, base_id: UUID, query: str, limit: int, mode: RecallMode = "keyword",
               *, document_ids: tuple[UUID, ...] | None = None, include_neighbors: bool = False):
        scope = DocumentScope(base_id, document_ids)
        analyzed = analyze_query(query)
        if not analyzed.identifiers and not any(char.isalnum() for char in analyzed.text):
            self.require_base(base_id)
            return []
        if mode == "keyword":
            self.require_base(base_id)
        else:
            # 写事务验证归属并提交后，读事务才取得两路召回和引用共用的快照。
            self.prepare_vectors(scope)
            if not self.index.has_chunks(scope, analyzed.identifiers):
                return []

        model_key = MODEL_KEY if mode == "keyword" else active_model_key()

        def keyword_candidates(budget: int):
            return recall_keywords(analyzed, budget, partial(self.index.keyword_candidates, scope))

        @cache
        def query_vector():
            if model_key == MAAS_MODEL_KEY:
                vector, = MaaSEncoder().encode([semantic_query(query)])
            else:
                vector, = local_encoder().encode([QUERY_PREFIX + semantic_query(query)])
            return vector

        def vector_candidates(budget: int):
            return self.vectors.nearest(scope, query_vector(), model_key, budget, analyzed.identifiers,
                                        RecallPolicy.from_env())

        hits = recall(mode, limit, keyword=keyword_candidates, vector=vector_candidates,
                      hydrate=partial(self.index.hydrate, scope))
        if include_neighbors:
            self.index.attach_neighbors(scope, hits)
        return hits
