"""按库补建向量，按文档维护关键词和向量索引。"""

from collections.abc import Callable
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.documents.errors import IndexNotReady, ResourceNotFound, UnsupportedFormat
from docqa.infrastructure.settings import get_settings
from docqa.retrieval.embedding import MaaSEncoder, active_model_key, is_maas_model, local_encoder
from docqa.retrieval.index_inputs import IndexInput
from docqa.retrieval.scope import DocumentScope
from docqa.services.document_chunks import CHUNK_VERSIONS, ensure_chunks


class DocumentIndexStatus(BaseModel):
    document_id: UUID
    media_type: str
    parse_status: str
    revision: int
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
        self.model_key = active_model_key()

    def status(self, document_id: UUID) -> DocumentIndexStatus:
        row = self.indexes.status(document_id, self.model_key)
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
        return DocumentIndexStatus(**row, state=state, model_key=self.model_key)

    def build_document(self, document_id: UUID, *, force: bool,
                       on_batch: Callable[[int, int], None] | None = None) -> IndexBuildResult:
        document = self.documents.get_document(document_id, for_update=True)
        if document is None:
            raise ResourceNotFound("文档不存在")
        if document.media_type not in CHUNK_VERSIONS:
            raise UnsupportedFormat("当前支持为 PDF、Word、TXT 和 Markdown 建索引")
        if document.parse_status not in ("parsed", "no_text"):
            raise IndexNotReady("请先成功解析文档，再建立索引")
        # 新版本的片段只在本事务内可见。整库补建仍可能修改旧版本，
        # 只有复用当前片段补建缺失向量时需要共用库锁。
        if not force and document.chunk_version == CHUNK_VERSIONS[document.media_type]:
            self.indexes.lock_base(document.knowledge_base_id)
        ensure_chunks(self.documents, document, force=force)
        count = self.status(document_id).chunk_count if on_batch else 0
        scope = DocumentScope(document.knowledge_base_id, (document_id,))
        written = self._write_missing(scope, reuse=not force, on_batch=on_batch, total=count)
        return IndexBuildResult(index=self.status(document_id), vectors_written=written)

    def prepare(self, scope: DocumentScope) -> int:
        if self.documents.get_base(scope.base_id) is None:
            raise ResourceNotFound("知识库不存在")
        if not self.indexes.has_pending(scope, self.model_key):
            return 0
        self.indexes.lock_base(scope.base_id)
        written = self._write_missing(scope)
        # 游标只看打开时的快照。整库构建期间新提交的片段在下一轮处理。
        while self.indexes.has_pending(scope, self.model_key):
            written += self._write_missing(scope)
        return written

    def _write_missing(self, scope: DocumentScope, *,
                       reuse: bool = True, on_batch: Callable[[int, int], None] | None = None, total: int = 0) -> int:
        written = 0
        batch_size = get_settings().embedding.batch_size
        for batch in self.indexes.pending_batches(scope, self.model_key, batch_size):
            inputs = [IndexInput.from_chunk(row.id, row.text, row.context) for row in batch]
            self._store_batch(scope.base_id, inputs, reuse)
            written += len(batch)
            if on_batch:
                on_batch(written, total)
        return written

    def _store_batch(self, base_id: UUID, inputs: list[IndexInput], reuse: bool) -> None:
        unique = {item.digest: item.text for item in inputs}
        vectors = self.indexes.reusable_vectors(base_id, self.model_key, list(unique)) if reuse else {}
        missing = [digest for digest in unique if digest not in vectors]
        if missing:
            encoder = MaaSEncoder() if is_maas_model(self.model_key) else local_encoder()
            encoded = encoder.encode([unique[digest] for digest in missing])
            vectors.update(zip(missing, encoded, strict=True))
        self.indexes.store(self.model_key, [{"chunk_id": item.chunk_id, "model_key": self.model_key, "input_digest": item.digest,
                             "embedding": vectors[item.digest]} for item in inputs])
