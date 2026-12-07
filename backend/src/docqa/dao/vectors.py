from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from docqa.dao.models import ChunkEmbedding, DocumentChunk, KnowledgeBase
from docqa.dao.retrieval_scope import scoped_chunks
from docqa.retrieval.policy import AUTO_HNSW_MIN_CHUNKS, RecallPolicy


class VectorDAO:
    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def pending(self, base_id: UUID, model_key: str, limit: int, *, lock: bool = False):
        chunks = DocumentChunk
        query = (scoped_chunks(base_id, self.owner, chunks.id, chunks.text, chunks.context)
                 .outerjoin(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                 .where(or_(ChunkEmbedding.chunk_id.is_(None), ChunkEmbedding.model_key != model_key))
                 .order_by(chunks.id).limit(limit))
        if lock:
            query = query.with_for_update(of=chunks)
        return self.session.execute(query).all()

    def store(self, rows: list[dict]):
        statement = insert(ChunkEmbedding).values(rows)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[ChunkEmbedding.chunk_id],
            set_={"embedding": statement.excluded.embedding, "model_key": statement.excluded.model_key},
        ))

    def lock_base(self, base_id: UUID):
        statement = (select(KnowledgeBase.id)
                     .where(KnowledgeBase.id == base_id, KnowledgeBase.owner_id == self.owner)
                     .with_for_update(key_share=True))
        self.session.execute(statement).scalar_one()

    def nearest(self, base_id: UUID, vector, model_key: str, limit: int,
                identifiers: tuple[str, ...], policy: RecallPolicy):
        chunks = DocumentChunk
        distance = ChunkEmbedding.embedding.cosine_distance(vector)
        scope = (scoped_chunks(base_id, self.owner, chunks.id.label("chunk_id"),
                               distance.label("distance"), identifiers=identifiers)
                 .join(ChunkEmbedding, ChunkEmbedding.chunk_id == chunks.id)
                 .where(ChunkEmbedding.model_key == model_key))
        rows = []
        use_hnsw = policy.strategy == "hnsw" and not identifiers
        if policy.strategy == "auto" and not identifiers:
            probe = scope.with_only_columns(chunks.id).offset(AUTO_HNSW_MIN_CHUNKS - 1).limit(1)
            use_hnsw = self.session.scalar(select(probe.exists()))
        if use_hnsw:
            self.session.execute(select(func.set_config("hnsw.iterative_scan", "strict_order", True),
                                        func.set_config("hnsw.ef_search", str(max(64, limit)), True)))
            # 裸距离升序加 LIMIT 允许使用余弦 HNSW，库与模型过滤仍在同一条查询中。
            rows = self.session.execute(scope.order_by(distance).limit(limit)).all()
        if len(rows) < limit:
            # 距离加零使 PostgreSQL 在本库合格片段内精确排序，也用于近似查询返回不足时补齐。
            rows = self.session.execute(scope.order_by(distance + 0.0, chunks.id).limit(limit)).all()
        ordered = sorted(rows, key=lambda row: (row.distance, row.chunk_id))
        return [{"chunk_id": row.chunk_id, "score": 1 - row.distance, "rank": i}
                for i, row in enumerate(ordered, 1) if 1 - row.distance >= policy.similarity]
