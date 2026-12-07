from uuid import UUID

from sqlalchemy import Text, any_, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from docqa.dao.models import Document, DocumentChunk, KnowledgeBase
from docqa.retrieval.keywords import MINIMUM_COVERAGE, KeywordQuery


def keywords(text: str):
    return func.docqa_keyword_terms(text, False, type_=ARRAY(Text))


class SearchDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def keyword_search(self, base_id: UUID, query: KeywordQuery, limit: int):
        chunks = DocumentChunk
        wanted = keywords(query.text)
        scope = (
            select(chunks.id, chunks.keyword_terms)
            .join(Document, Document.id == chunks.document_id)
            .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
            .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == self.owner,
                   Document.parse_status == "parsed")
        )
        if query.question:
            ranked = self._rank_question(scope, query, wanted)
        else:
            score = (1.0 / func.greatest(func.cardinality(chunks.keyword_terms), 1)).label("score")
            ranked = (scope.where(func.cardinality(wanted) > 0, chunks.keyword_terms.contains(wanted))
                      .with_only_columns(chunks.id, score))
        # 先取前几名，再读取 JSON 来源和正文。相同分数按稳定的文档和片段编号排列。
        hint = (chunks.keyword_terms.overlap(keywords(query.hints)) if query.hints else literal(False)).label("hint")
        top = (ranked.add_columns(hint, chunks.document_id, chunks.chunk_number)
               .order_by(ranked.selected_columns.score.desc(), hint.desc(), chunks.document_id, chunks.chunk_number)
               .limit(limit).subquery())
        order = (top.c.score.desc(), top.c.hint.desc(), top.c.document_id, top.c.chunk_number)
        statement = (
            select(chunks.id.label("chunk_id"), chunks.document_id, Document.filename, chunks.chunk_number,
                   chunks.kind, chunks.text, chunks.sources, chunks.context, top.c.score,
                   func.row_number().over(order_by=order).label("rank"))
            .join(top, top.c.id == chunks.id).join(Document, Document.id == chunks.document_id)
            .order_by(*order)
        )
        return self.session.execute(statement).mappings().all()

    def _rank_question(self, scope, query: KeywordQuery, wanted):
        chunks = DocumentChunk
        candidates = scope.where(chunks.keyword_terms.overlap(wanted))
        if query.identifiers:
            candidates = candidates.where(chunks.keyword_terms.contains(keywords(query.identifiers)))
        candidates = candidates.cte("candidates")

        # 每个查询词在每个片段中至多计一次。在当前授权范围内降低常见词的权重。
        words = func.unnest(wanted).table_valued("word").render_derived(name="query_terms")
        matches = (
            select(candidates.c.id, func.count().over(partition_by=words.c.word).label("frequency"))
            .select_from(candidates).join(words, words.c.word == any_(candidates.c.keyword_terms))
            .subquery()
        )
        count = func.cardinality(wanted)
        scores = (select(matches.c.id, (func.sum(1.0 / func.sqrt(matches.c.frequency)) / count).label("coverage_score"))
                  .group_by(matches.c.id).having(func.count() >= func.ceil(count * MINIMUM_COVERAGE)).subquery())
        return select(chunks.id, scores.c.coverage_score.label("score")).join(scores, scores.c.id == chunks.id)
