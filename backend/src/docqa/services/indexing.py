"""按库补建向量，按文档维护关键词和向量索引。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.documents.errors import IndexNotReady, ResourceNotFound, UnsupportedFormat
from docqa.retrieval.embeddings import BATCH_SIZE, MODEL_KEY, local_encoder
from docqa.services.document_chunks import CHUNK_VERSIONS, ensure_chunks


class DocumentIndexStatus(BaseModel):
    document_id: UUID
    media_type: str
    parse_status: str
    chunk_version: int | None
    model_key: str
    chunk_count: int
    keyword_chunks: int
    vector_chunks: int
    state: Literal["unsupported", "needs_parse", "needs_chunks", "empty", "needs_vectors", "ready"]


class IndexBuildResult(BaseModel):
    index: DocumentIndexStatus
    vectors_written: int


class IndexService:
    def __init__(self, documents: DocumentDAO, indexes: IndexDAO):
        self.documents = documents
        self.indexes = indexes

    def status(self, document_id: UUID) -> DocumentIndexStatus:
        row = self.indexes.status(document_id, MODEL_KEY)
        if row is None:
            raise ResourceNotFound("文档不存在")
        if row.media_type not in CHUNK_VERSIONS:
            state = "unsupported"
        elif row.parse_status not in ("parsed", "no_text"):
            state = "needs_parse"
        elif row.chunk_version != CHUNK_VERSIONS[row.media_type]:
            state = "needs_chunks"
        elif row.chunk_count == 0:
            state = "empty"
        elif row.vector_chunks < row.chunk_count:
            state = "needs_vectors"
        else:
            state = "ready"
        return DocumentIndexStatus(**row, state=state, model_key=MODEL_KEY)

    def build_document(self, document_id: UUID, *, force: bool) -> IndexBuildResult:
        document = self.documents.get_document(document_id, for_update=True)
        if document is None:
            raise ResourceNotFound("文档不存在")
        if document.media_type not in CHUNK_VERSIONS:
            raise UnsupportedFormat("当前支持为 TXT 和 PDF 建索引")
        if document.parse_status not in ("parsed", "no_text"):
            raise IndexNotReady("请先成功解析文档，再建立索引")
        # 与整库补建使用同一把库锁，取得库锁后才修改片段和向量。
        self.indexes.lock_base(document.knowledge_base_id)
        if force and document.chunk_version == CHUNK_VERSIONS[document.media_type]:
            self.indexes.reset_document(document)
        ensure_chunks(self.documents, document)
        written = self._write_missing(document.knowledge_base_id, document_id)
        return IndexBuildResult(index=self.status(document_id), vectors_written=written)

    def prepare_base(self, base_id: UUID) -> int:
        if self.documents.get_base(base_id) is None:
            raise ResourceNotFound("知识库不存在")
        if not self.indexes.pending(base_id, MODEL_KEY, 1):
            return 0
        self.indexes.lock_base(base_id)
        return self._write_missing(base_id)

    def _write_missing(self, base_id: UUID, document_id: UUID | None = None) -> int:
        written = 0
        while batch := self.indexes.pending(base_id, MODEL_KEY, BATCH_SIZE, document_id=document_id, lock=True):
            vectors = local_encoder().encode([index_text(row.text, row.context) for row in batch])
            self.indexes.store([{"chunk_id": row.id, "model_key": MODEL_KEY, "embedding": vector}
                                for row, vector in zip(batch, vectors, strict=True)])
            written += len(batch)
        return written


def index_text(text: str, context: list[dict]) -> str:
    labels = dict.fromkeys(item["text"] for item in context if item["text"] and item["text"] not in text)
    return "\n".join([*labels, text])
