"""DOCX 分片与基础索引构建公开入口。"""

from docqa.documents.docx.chunking import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_CONTEXT_CHARS,
    DOCX_CHUNK_VERSION,
    DocxChunk,
    DocxChunkContext,
    DocxChunker,
    DocxChunkerConfig,
    DocxChunkSource,
    split_docx,
)
from docqa.documents.docx.indexing import (
    DEFAULT_BATCH_SIZE,
    DocxIndexArtifact,
    DocxIndexBuilder,
    DocxIndexStats,
    IndexedDocxChunk,
    TextEncoder,
    build_docx_index,
    extract_keyword_terms,
    extract_numbered_refs,
)

__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MAX_CONTEXT_CHARS",
    "DOCX_CHUNK_VERSION",
    "DocxChunk",
    "DocxChunkContext",
    "DocxChunkSource",
    "DocxChunker",
    "DocxChunkerConfig",
    "DocxIndexArtifact",
    "DocxIndexBuilder",
    "DocxIndexStats",
    "IndexedDocxChunk",
    "TextEncoder",
    "build_docx_index",
    "extract_keyword_terms",
    "extract_numbered_refs",
    "split_docx",
]
