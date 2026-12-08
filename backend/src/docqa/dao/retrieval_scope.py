"""关键词、向量和原文查询共用的知识库归属与编号条件。"""

from sqlalchemy import Text, func, literal_column, select
from sqlalchemy.dialects.postgresql import ARRAY

from docqa.dao.models import Document, DocumentChunk, KnowledgeBase
from docqa.retrieval.references import reference_spellings
from docqa.retrieval.scope import DocumentScope


def keywords(text: str):
    return func.docqa_keyword_terms(text, False, type_=ARRAY(Text))


def article_heading_match(identifiers: tuple[str, ...]):
    """标题开头的条号表示该片段的归属，正文中的转引仍可参与召回。"""
    articles = [form for value in identifiers if value.startswith("第") and value.endswith("条")
                for form in reference_spellings(value)]
    if not articles:
        return None
    headings = func.jsonb_array_elements(DocumentChunk.context).table_valued("value").alias("headings")
    label = func.jsonb_extract_path_text(headings.c.value, "text")
    label = func.translate(func.normalize(label, literal_column("NFKC")), "條兩两萬", "条二二万")
    label = func.regexp_replace(label, "[[:space:]]+", "", "g")
    return (select(1).select_from(headings).where(func.jsonb_extract_path_text(headings.c.value, "kind") == "heading",
            label.op("~")("^(" + "|".join(articles) + ")")).correlate(DocumentChunk).exists())


def scoped_chunks(scope: DocumentScope, owner: str, *columns, identifiers: tuple[str, ...] = ()):
    chunks = DocumentChunk
    query = (select(*columns).select_from(chunks).join(Document, Document.id == chunks.document_id)
             .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
             .where(KnowledgeBase.id == scope.base_id, KnowledgeBase.owner_id == owner,
                    chunks.revision == Document.revision, Document.parse_status == "parsed"))
    if scope.document_ids is not None:
        query = query.where(chunks.document_id.in_(scope.document_ids))
    codes = [value for value in identifiers if value.isascii()]
    if codes:
        query = query.where(chunks.keyword_terms.contains(codes))
    references = [value for value in identifiers if not value.isascii()]
    if references:
        refs = func.docqa_numbered_refs(chunks.text, chunks.context, type_=ARRAY(Text))
        for reference in references:
            query = query.where(refs.overlap(list(reference_spellings(reference))))
    return query
