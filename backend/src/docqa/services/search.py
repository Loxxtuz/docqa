from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.search import SearchDAO
from docqa.documents.errors import ResourceNotFound
from docqa.retrieval.keywords import analyze_query


class SearchService:
    def __init__(self, documents: DocumentDAO, search: SearchDAO):
        self.documents = documents
        self.index = search

    def search(self, base_id: UUID, query: str, limit: int):
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")
        return self.index.keyword_search(base_id, analyze_query(query), limit)
