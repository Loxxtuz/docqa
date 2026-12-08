from sqlalchemy import any_, case, func, literal, literal_column, select, tuple_
from sqlalchemy.orm import Session

from docqa.dao.models import Document, DocumentChunk
from docqa.dao.retrieval_scope import article_heading_match, scoped_chunks, keywords
from docqa.retrieval.keywords import MINIMUM_COVERAGE, KeywordQuery
from docqa.retrieval.scope import DocumentScope


class SearchDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def has_chunks(self, scope: DocumentScope, identifiers: tuple[str, ...]) -> bool:
        eligible = scoped_chunks(scope, self.owner, DocumentChunk.id, identifiers=identifiers)
        return self.session.scalar(select(eligible.exists()))

    def keyword_candidates(self, scope: DocumentScope, query: KeywordQuery, limit: int):
        chunks = DocumentChunk
        wanted = keywords(query.text)
        eligible = scoped_chunks(scope, self.owner, chunks.id, chunks.keyword_terms, identifiers=query.identifiers)
        reference_only = bool(query.identifiers) and not any(c.isalnum() for c in query.text)
        if query.question and not reference_only:
            ranked = self._rank_question(eligible, wanted)
        else:
            score = 1.0 / func.greatest(func.cardinality(chunks.keyword_terms), 1)
            if not reference_only:
                eligible = eligible.where(func.cardinality(wanted) > 0, chunks.keyword_terms.contains(wanted))
                if len(query.text) >= 3:
                    body = func.lower(func.normalize(chunks.text, literal_column("NFKC")))
                    score += case((func.strpos(body, query.text) > 0, 1), else_=0)
            ranked = eligible.with_only_columns(chunks.id, score.label("score"))
        # 先取前几名，再读取 JSON 来源和正文。相同分数按稳定的文档和片段编号排列。
        hint = (chunks.keyword_terms.overlap(keywords(query.hints)) if query.hints else literal(False)).label("hint")
        definition = article_heading_match(query.identifiers)
        if definition is not None:
            score = ranked.selected_columns.score + case((definition, 2), else_=0)
            ranked = ranked.with_only_columns(chunks.id, score.label("score"))
        top = (ranked.add_columns(hint, chunks.document_id, chunks.chunk_number)
               .order_by(ranked.selected_columns.score.desc(), hint.desc(), chunks.document_id, chunks.chunk_number)
               .limit(limit).subquery())
        order = (top.c.score.desc(), top.c.hint.desc(), top.c.document_id, top.c.chunk_number)
        statement = select(top.c.id.label("chunk_id"), top.c.score,
                           func.row_number().over(order_by=order).label("rank")).order_by(*order)
        return self.session.execute(statement).mappings().all()

    def hydrate(self, scope: DocumentScope, candidates):
        if not candidates:
            return []
        chunks = DocumentChunk
        statement = scoped_chunks(scope, self.owner, chunks.id, chunks.document_id, Document.filename,
                                  chunks.revision, chunks.chunk_number, chunks.kind, chunks.text, chunks.sources, chunks.context)
        statement = statement.where(chunks.id.in_([c["chunk_id"] for c in candidates]))
        payloads = {r["id"]: r for r in self.session.execute(statement).mappings()}
        hits = []
        for candidate in candidates:
            if payload := payloads.get(candidate["chunk_id"]):
                hits.append({**payload, **candidate, "rank": len(hits) + 1})
        return hits

    def _rank_question(self, scope, wanted):
        chunks = DocumentChunk
        candidates = scope.where(chunks.keyword_terms.overlap(wanted))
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

    def attach_neighbors(self, scope: DocumentScope, hits: list[dict]) -> None:
        chunks = DocumentChunk
        requested = set()
        for hit in hits:
            hit["neighbors"] = []
            if hit["kind"] == "text" and hit["context"] and any("start_line" in s for s in hit["sources"]):
                for delta in (-1, 1):
                    requested.add((hit["document_id"], hit["chunk_number"] + delta))
        if not requested:
            return
        statement = scoped_chunks(scope, self.owner, chunks.id.label("chunk_id"), chunks.document_id, Document.filename,
                                  chunks.revision, chunks.chunk_number, chunks.kind, chunks.text, chunks.sources, chunks.context)
        statement = statement.where(Document.media_type == "text/plain", chunks.kind == "text",
                                    tuple_(chunks.document_id, chunks.chunk_number).in_(requested))
        nearby = {(row.document_id, row.chunk_number): dict(row) for row in self.session.execute(statement).mappings()}
        for hit in hits:
            if hit["kind"] != "text" or not hit["context"]:
                continue
            for delta in (-1, 1):
                neighbor = nearby.get((hit["document_id"], hit["chunk_number"] + delta))
                # 标题来源也须相同，以区分文中两处同名的条款或问答。
                if neighbor and hit["revision"] == neighbor["revision"] and hit["context"] == neighbor["context"]:
                    hit["neighbors"].append(neighbor.copy())
