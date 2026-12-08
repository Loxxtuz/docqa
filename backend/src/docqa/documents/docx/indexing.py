"""低耦合 DOCX 索引构建：生成关键词词项、条款编号、索引输入摘要与向量。"""

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any, Protocol
from unicodedata import normalize
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from docqa.documents.docx.chunking import (
    DOCX_CHUNK_VERSION,
    DocxChunk,
    DocxChunkContext,
    DocxChunkerConfig,
    split_docx,
)
from docqa.documents.docx.models import ParsedDocx
from docqa.documents.docx.parser import parse_docx
from docqa.retrieval.index_inputs import IndexInput
from docqa.retrieval.references import REFERENCE, normalized_reference

DEFAULT_BATCH_SIZE = 16
TOKEN_RUN = re.compile(r"[㐀-䶿一-鿿]+|[a-z0-9]+(?:[-._][a-z0-9]+)*")


class TextEncoder(Protocol):
    """向量编码协议，便于测试替身与本地 BGE 模型解耦。"""

    def encode(self, texts: list[str]) -> Any: ...


def _combined_text(text: str, context: Sequence[DocxChunkContext]) -> str:
    if not context:
        return text
    return text + "\n" + "\n".join(item.text for item in context if item.text)


def extract_keyword_terms(text: str, context: Sequence[DocxChunkContext] = ()) -> list[str]:
    """按与数据库 docqa_chunk_terms 一致的规则抽取词项（NFKC、代码词项、中文单双字）。"""
    source = normalize("NFKC", _combined_text(text, context)).lower()
    terms: set[str] = set()
    for match in TOKEN_RUN.finditer(source):
        word = match.group(0)
        if word[0].isascii():
            if len(word) <= 256:
                terms.add(word)
        else:
            length = len(word)
            for i in range(length):
                terms.add(word[i])
                if i + 1 < length:
                    terms.add(word[i : i + 2])
    return sorted(terms)


def extract_numbered_refs(text: str, context: Sequence[DocxChunkContext] = ()) -> list[str]:
    """按与数据库 docqa_numbered_refs 一致的规则抽取规范化条款与实验编号。"""
    source = normalize("NFKC", _combined_text(text, context))
    refs = {normalized_reference(match.group(0)) for match in REFERENCE.finditer(source)}
    return sorted(refs)


class IndexedDocxChunk(BaseModel):
    chunk_id: UUID = Field(default_factory=uuid4)
    chunk_number: int
    chunk: DocxChunk
    index_text: str
    input_digest: str
    keyword_terms: list[str] = Field(default_factory=list)
    numbered_refs: list[str] = Field(default_factory=list)
    embedding: list[float] | None = None
    model_key: str | None = None

    @property
    def input_digest_bytes(self) -> bytes:
        return bytes.fromhex(self.input_digest)


class DocxIndexStats(BaseModel):
    parser_version: int
    chunk_version: int = DOCX_CHUNK_VERSION
    block_count: int
    chunk_count: int
    text_chunk_count: int
    table_chunk_count: int
    keyword_chunk_count: int
    vector_chunk_count: int
    vectors_computed: int
    vectors_reused: int
    skipped_toc_count: int = 0


class DocxIndexArtifact(BaseModel):
    document_id: UUID | None = None
    revision: int = 1
    model_key: str | None = None
    parsed: ParsedDocx
    items: list[IndexedDocxChunk] = Field(default_factory=list)
    stats: DocxIndexStats

    def to_chunk_records(self, document_id: UUID | None = None, revision: int | None = None) -> list[dict]:
        """生成可直接写入 document_chunks 表的记录列表。"""
        doc_id = document_id or self.document_id
        if doc_id is None:
            raise ValueError("生成入库片段记录需要提供 document_id")
        rev = revision if revision is not None else self.revision
        return [
            {
                "id": item.chunk_id,
                "document_id": doc_id,
                "revision": rev,
                "chunk_number": item.chunk_number,
                **item.chunk.to_storage_dict(),
            }
            for item in self.items
        ]

    def to_embedding_records(self) -> list[dict]:
        """生成可直接写入 chunk_embeddings 表的记录列表。"""
        records = []
        for item in self.items:
            if item.embedding is None or not item.model_key:
                continue
            records.append(
                {
                    "chunk_id": item.chunk_id,
                    "model_key": item.model_key,
                    "input_digest": item.input_digest_bytes,
                    "embedding": item.embedding,
                }
            )
        return records


def _coerce_vector(raw: Any) -> list[float]:
    values = [float(x) for x in raw]
    if not values or not all(math.isfinite(x) for x in values):
        raise ValueError("编码器返回了空向量或非法浮点值")
    return values


class DocxIndexBuilder:
    """编排 DOCX 解析、分片、关键词词项生成与去重向量构建。"""

    def __init__(
        self,
        *,
        chunker_config: DocxChunkerConfig | None = None,
        encoder: TextEncoder | None = None,
        model_key: str | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ):
        self.chunker_config = chunker_config or DocxChunkerConfig()
        self._encoder = encoder
        self._model_key = model_key
        self.batch_size = max(1, batch_size)

    def _resolve_encoder(self) -> tuple[TextEncoder, str]:
        if self._encoder is not None:
            return self._encoder, self._model_key or "custom-encoder"
        # 延迟导入编码模块，并遵循全局 DOCQA_EMBEDDING_PROVIDER（local / maas）配置。
        from docqa.retrieval.embedding import MaaSEncoder, active_model_key, is_maas_model, local_encoder

        model_key = self._model_key or active_model_key()
        encoder: TextEncoder = MaaSEncoder() if is_maas_model(model_key) else local_encoder()
        return encoder, model_key

    def build_from_bytes(
        self,
        content: bytes,
        *,
        document_id: UUID | None = None,
        revision: int = 1,
        reusable_vectors: Mapping[bytes, Sequence[float]] | None = None,
        compute_embeddings: bool = True,
    ) -> DocxIndexArtifact:
        parsed = parse_docx(content)
        return self.build_from_parsed(
            parsed,
            document_id=document_id,
            revision=revision,
            reusable_vectors=reusable_vectors,
            compute_embeddings=compute_embeddings,
        )

    def build_from_parsed(
        self,
        parsed: ParsedDocx,
        *,
        document_id: UUID | None = None,
        revision: int = 1,
        reusable_vectors: Mapping[bytes, Sequence[float]] | None = None,
        compute_embeddings: bool = True,
    ) -> DocxIndexArtifact:
        chunks = split_docx(parsed, self.chunker_config)
        items: list[IndexedDocxChunk] = []
        unique_inputs: dict[bytes, str] = {}

        for number, chunk in enumerate(chunks, 1):
            chunk_id = uuid4()
            context_dicts = [ctx.model_dump(exclude_none=True) for ctx in chunk.context]
            index_input = IndexInput.from_chunk(chunk_id, chunk.text, context_dicts)
            unique_inputs.setdefault(index_input.digest, index_input.text)
            items.append(
                IndexedDocxChunk(
                    chunk_id=chunk_id,
                    chunk_number=number,
                    chunk=chunk,
                    index_text=index_input.text,
                    input_digest=index_input.digest.hex(),
                    keyword_terms=extract_keyword_terms(chunk.text, chunk.context),
                    numbered_refs=extract_numbered_refs(chunk.text, chunk.context),
                )
            )

        active_model_key: str | None = None
        vectors_computed = 0
        vectors_reused = 0

        if compute_embeddings and items:
            encoder, active_model_key = self._resolve_encoder()
            vector_cache: dict[bytes, list[float]] = {}
            external_cache = reusable_vectors or {}
            missing_digests: list[bytes] = []

            for digest in unique_inputs:
                if digest in external_cache:
                    vector_cache[digest] = _coerce_vector(external_cache[digest])
                else:
                    missing_digests.append(digest)

            for start in range(0, len(missing_digests), self.batch_size):
                batch_digests = missing_digests[start : start + self.batch_size]
                batch_texts = [unique_inputs[d] for d in batch_digests]
                encoded = encoder.encode(batch_texts)
                if len(encoded) != len(batch_digests):
                    raise ValueError("编码器返回的向量数量与输入批次不一致")
                for digest, raw_vec in zip(batch_digests, encoded, strict=True):
                    vector_cache[digest] = _coerce_vector(raw_vec)
                vectors_computed += len(batch_digests)

            seen_computed: set[bytes] = set()
            for item in items:
                digest = item.input_digest_bytes
                item.embedding = vector_cache[digest]
                item.model_key = active_model_key
                if digest in external_cache or digest in seen_computed:
                    vectors_reused += 1
                else:
                    seen_computed.add(digest)

        text_count = sum(1 for item in items if item.chunk.kind == "text")
        table_count = sum(1 for item in items if item.chunk.kind == "table")
        keyword_count = sum(1 for item in items if item.keyword_terms)
        vector_count = sum(1 for item in items if item.embedding is not None)

        stats = DocxIndexStats(
            parser_version=parsed.parser_version,
            chunk_version=DOCX_CHUNK_VERSION,
            block_count=len(parsed.blocks),
            chunk_count=len(items),
            text_chunk_count=text_count,
            table_chunk_count=table_count,
            keyword_chunk_count=keyword_count,
            vector_chunk_count=vector_count,
            vectors_computed=vectors_computed,
            vectors_reused=vectors_reused,
            skipped_toc_count=parsed.skipped_toc_count,
        )
        return DocxIndexArtifact(
            document_id=document_id,
            revision=revision,
            model_key=active_model_key,
            parsed=parsed,
            items=items,
            stats=stats,
        )


def build_docx_index(
    source: bytes | ParsedDocx,
    *,
    document_id: UUID | None = None,
    revision: int = 1,
    chunker_config: DocxChunkerConfig | None = None,
    encoder: TextEncoder | None = None,
    model_key: str | None = None,
    reusable_vectors: Mapping[bytes, Sequence[float]] | None = None,
    compute_embeddings: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> DocxIndexArtifact:
    """便捷入口：从 DOCX 原件或解析结果一步生成分片与基础索引产物。"""
    builder = DocxIndexBuilder(
        chunker_config=chunker_config,
        encoder=encoder,
        model_key=model_key,
        batch_size=batch_size,
    )
    if isinstance(source, ParsedDocx):
        return builder.build_from_parsed(
            source,
            document_id=document_id,
            revision=revision,
            reusable_vectors=reusable_vectors,
            compute_embeddings=compute_embeddings,
        )
    return builder.build_from_bytes(
        source,
        document_id=document_id,
        revision=revision,
        reusable_vectors=reusable_vectors,
        compute_embeddings=compute_embeddings,
    )
