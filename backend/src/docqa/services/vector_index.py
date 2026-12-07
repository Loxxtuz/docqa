from uuid import UUID

from docqa.dao.vectors import VectorDAO
from docqa.retrieval.embeddings import BATCH_SIZE, MODEL_KEY, QUERY_PREFIX, local_encoder
from docqa.retrieval.policy import RecallPolicy, semantic_query


class VectorIndex:
    def __init__(self, dao: VectorDAO):
        self.dao = dao

    def prepare(self, base_id: UUID) -> int:
        if not self.dao.pending(base_id, MODEL_KEY, 1):
            return 0
        self.dao.lock_base(base_id)
        written = 0
        while batch := self.dao.pending(base_id, MODEL_KEY, BATCH_SIZE, lock=True):
            vectors = local_encoder().encode([index_text(row.text, row.context) for row in batch])
            self.dao.store([{"chunk_id": row.id, "model_key": MODEL_KEY, "embedding": vector}
                            for row, vector in zip(batch, vectors, strict=True)])
            written += len(batch)
        return written

    def search(self, base_id: UUID, query: str, limit: int, identifiers: tuple[str, ...]):
        self.prepare(base_id)
        vector, = local_encoder().encode([QUERY_PREFIX + semantic_query(query)])
        return self.dao.nearest(base_id, vector, MODEL_KEY, limit, identifiers, RecallPolicy.from_env())


def index_text(text: str, context: list[dict]) -> str:
    labels = dict.fromkeys(item["text"] for item in context if item["text"] and item["text"] not in text)
    return "\n".join([*labels, text])
