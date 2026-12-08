from sqlalchemy import func, select
from sqlalchemy.orm import Session

from docqa.dao.models import DocumentChunk, embedding_table
from docqa.dao.retrieval_scope import article_heading_match, scoped_chunks
from docqa.infrastructure.settings import get_settings
from docqa.retrieval.policy import RecallPolicy
from docqa.retrieval.scope import DocumentScope


class VectorDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def nearest(self, scope: DocumentScope, vector, model_key: str, limit: int,
                identifiers: tuple[str, ...], policy: RecallPolicy):
        chunks = DocumentChunk
        vectors = embedding_table(model_key)
        distance = vectors.embedding.cosine_distance(vector)
        eligible = (scoped_chunks(scope, self.owner, chunks.id.label("chunk_id"),
                                  distance.label("distance"), identifiers=identifiers)
                    .join(vectors, vectors.chunk_id == chunks.id)
                    .where(vectors.model_key == model_key))
        rows = []
        allow_approximate = not identifiers and scope.document_ids is None
        use_hnsw = policy.strategy == "hnsw" and allow_approximate
        if policy.strategy == "auto" and allow_approximate:
            min_chunks = get_settings().retrieval.auto_hnsw_min_chunks
            probe = eligible.with_only_columns(chunks.id).offset(min_chunks - 1).limit(1)
            use_hnsw = self.session.scalar(select(probe.exists()))
        if use_hnsw:
            self.session.execute(select(func.set_config("hnsw.iterative_scan", "strict_order", True),
                                        func.set_config("hnsw.ef_search", str(max(64, limit)), True)))
            # 裸距离升序加 LIMIT 允许使用余弦 HNSW，库与模型过滤仍在同一条查询中。
            rows = self.session.execute(eligible.order_by(distance).limit(limit)).all()
        definition = article_heading_match(identifiers)
        if definition is not None:
            eligible = eligible.where(1 - distance >= policy.similarity)
            rows = self.session.execute(eligible.order_by(definition.desc(), distance + 0.0, chunks.id).limit(limit)).all()
        elif len(rows) < limit:
            # 距离加零使 PostgreSQL 在本库合格片段内精确排序，也用于近似查询返回不足时补齐。
            rows = self.session.execute(eligible.order_by(distance + 0.0, chunks.id).limit(limit)).all()
        ordered = sorted(rows, key=lambda row: (row.distance, row.chunk_id)) if use_hnsw else rows
        return [{"chunk_id": row.chunk_id, "score": 1 - row.distance, "rank": i}
                for i, row in enumerate(ordered, 1) if 1 - row.distance >= policy.similarity]
