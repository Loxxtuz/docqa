"""用固定种子的合成向量对照两种数据库查询路径，不加载模型。"""

from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

import numpy as np
from sqlalchemy import event, func, insert, select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api_case import APITestCase
from docqa.dao.models import ChunkEmbedding, Document, DocumentChunk, KnowledgeBase
from docqa.dao.vectors import VectorDAO
from docqa.infrastructure.database import sessions
from docqa.retrieval.policy import RecallPolicy
from docqa.retrieval.scope import DocumentScope


def benchmark():
    rng = np.random.default_rng(42)
    with sessions.begin() as session:
        bases = [KnowledgeBase(owner_id="bench", name=label) for label in ("大库", "小库")]
        session.add_all(bases)
        session.flush()
        centers = rng.normal(size=(64, 512))
        queries = []
        for base, size in zip(bases, (6000, 120), strict=True):
            doc = Document(knowledge_base_id=base.id, filename="synthetic", original_name="synthetic", content=b"x",
                           size_bytes=1, sha256="0"*64, media_type="application/pdf", parse_status="parsed", revision=1)
            session.add(doc)
            session.flush()
            vectors = centers[np.arange(size) % len(centers)] + rng.normal(scale=0.35, size=(size, 512))
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
            ids = [uuid4() for _ in vectors]
            session.execute(insert(DocumentChunk), [
                {"id": key, "document_id": doc.id, "chunk_number": i, "kind":"text", "text":"合成样本", "sources":[]}
                for i, key in enumerate(ids, 1)])
            session.execute(insert(ChunkEmbedding), [
                {"chunk_id": key, "model_key":"bench", "embedding": vec} for key, vec in zip(ids, vectors, strict=True)])
            queries.append(vectors[rng.choice(size, 30, replace=False)] + rng.normal(scale=0.004, size=(30, 512)))
        for table in ("documents", "document_chunks", "chunk_embeddings"):
            session.execute(text("ANALYZE " + table))
        print("HNSW bytes", session.scalar(select(func.pg_relation_size("chunk_embeddings_cosine_hnsw"))))
        dao = VectorDAO(session, "bench")
        for base, questions in zip(bases, queries, strict=True):
            scope = DocumentScope(base.id)
            truth = []
            for strategy in ("exact", "hnsw", "auto"):
                policy = RecallPolicy(-1, strategy)
                # 热身并记录 DAO 实际执行的查询，确认规划器选用哪个索引。
                statements = []
                conn = session.connection()
                def capture(conn, cursor, statement, params, context, many):
                    if "ORDER BY" in statement:
                        statements.append((statement, params))
                event.listen(conn, "before_cursor_execute", capture)
                try:
                    dao.nearest(scope, questions[0], "bench", 5, (), policy)
                finally:
                    event.remove(conn, "before_cursor_execute", capture)
                plans = [conn.exec_driver_sql("EXPLAIN " + sql, params).all() for sql, params in statements]
                index_scan = any("chunk_embeddings_cosine_hnsw" in line for plan in plans for line, in plan)
                times, overlap = [], []
                for i, q in enumerate(questions):
                    start = perf_counter()
                    rows = dao.nearest(scope, q, "bench", 5, (), policy)
                    times.append(1000 * (perf_counter() - start))
                    ids = {r["chunk_id"] for r in rows}
                    assert len(ids) == 5
                    if strategy == "exact":
                        truth.append(ids)
                    overlap.append(len(ids & truth[i])/5)
                print(base.name, strategy, "hnsw_plan", index_scan, "overlap@5", round(np.mean(overlap), 3),
                      "p50/p95 ms", np.percentile(times, [50, 95]).round(2).tolist())


if __name__ == "__main__":
    try:
        APITestCase.setUpClass()
        benchmark()
    finally:
        APITestCase.doClassCleanups()
