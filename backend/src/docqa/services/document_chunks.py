"""从已保存的正文或页面维护片段，供解析、预览和索引构建共用。"""

from docqa.dao.documents import DocumentDAO
from docqa.dao.models import Document
from docqa.documents.chunking import CHUNK_VERSION, TEXT_CHUNK_VERSION, split_pdf, split_text
from docqa.documents.errors import ResourceNotFound
from docqa.documents.formats import MEDIA_TYPES

CHUNK_VERSIONS = {MEDIA_TYPES[".pdf"]: CHUNK_VERSION, MEDIA_TYPES[".txt"]: TEXT_CHUNK_VERSION}


def replace_text_chunks(dao: DocumentDAO, document: Document, text: str) -> None:
    dao.insert_chunks(document, split_text(text))
    document.chunk_version = TEXT_CHUNK_VERSION


def ensure_chunks(dao: DocumentDAO, document: Document, *, force: bool = False) -> None:
    """调用方持有文档行锁，仅在已有解析结果的分片版本过期时重建。"""
    if not force and document.chunk_version == CHUNK_VERSIONS[document.media_type]:
        return
    dao.advance_revision(document, copy_source=True)
    if document.media_type == MEDIA_TYPES[".txt"]:
        stored = dao.get_text(document)
        if stored is None:
            raise ResourceNotFound("尚无 TXT 正文可供分片")
        replace_text_chunks(dao, document, stored.text)
    else:
        dao.insert_chunks(document, split_pdf(dao.parsed_pages(document)))
        document.chunk_version = CHUNK_VERSION
