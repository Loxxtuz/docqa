from uuid import UUID

from sqlalchemy import Text, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from docqa.dao.models import Document, DocumentChunk, KnowledgeBase


class SearchDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def keyword_search(self, base_id: UUID, query: str, limit: int):
        chunks = DocumentChunk
        terms = chunks.keyword_terms
        wanted = func.docqa_keyword_terms(query, False, type_=ARRAY(Text))
        score = (1.0 / func.greatest(func.cardinality(terms), 1)).label("score")
        statement = (
            select(chunks.id.label("chunk_id"), chunks.document_id, Document.filename,
                   chunks.chunk_number, chunks.kind, chunks.text, chunks.sources, chunks.context, score)
            .join(Document, Document.id == chunks.document_id)
            .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
            .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == self.owner,
                   Document.parse_status == "parsed", func.cardinality(wanted) > 0, terms.contains(wanted))
            .order_by(score.desc(), chunks.document_id, chunks.chunk_number).limit(limit)
        )
        return self.session.execute(statement).mappings().all()
