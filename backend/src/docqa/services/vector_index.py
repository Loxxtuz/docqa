from uuid import UUID

from docqa.dao.vectors import VectorDAO
from docqa.retrieval.embeddings import BATCH_SIZE, MODEL_KEY, local_encoder


class VectorIndex:
    def __init__(self, dao: VectorDAO):
        self.dao = dao

    def prepare(self, base_id: UUID) -> int:
        written = 0
        while batch := self.dao.pending(base_id, MODEL_KEY, BATCH_SIZE):
            vectors = local_encoder().encode([row.text for row in batch])
            self.dao.store([{"chunk_id": row.id, "model_key": MODEL_KEY, "embedding": vector}
                            for row, vector in zip(batch, vectors, strict=True)])
            written += len(batch)
        return written

    def search(self, base_id: UUID, query: str, limit: int):
        self.prepare(base_id)
        vector, = local_encoder().encode([query])
        return self.dao.nearest(base_id, vector, MODEL_KEY, limit)
