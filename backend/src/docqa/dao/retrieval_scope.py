"""关键词、向量和原文查询共用的知识库归属与编号条件。"""

from uuid import UUID

from sqlalchemy import Text, func, select
from sqlalchemy.dialects.postgresql import ARRAY

from docqa.dao.models import Document, DocumentChunk, KnowledgeBase


def keywords(text: str):
    return func.docqa_keyword_terms(text, False, type_=ARRAY(Text))


def scoped_chunks(base_id: UUID, owner: str, *columns, identifiers: tuple[str, ...] = ()):
    chunks = DocumentChunk
    query = (select(*columns).select_from(chunks).join(Document, Document.id == chunks.document_id)
             .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
             .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == owner, chunks.revision == Document.revision, Document.parse_status == "parsed"))
    codes = [value for value in identifiers if value.isascii()]
    if codes:
        query = query.where(chunks.keyword_terms.contains(codes))
    references = [value for value in identifiers if not value.isascii()]
    if references:
        refs = func.docqa_numbered_refs(chunks.text, chunks.context, type_=ARRAY(Text))
        query = query.where(refs.contains(references))
    return query
