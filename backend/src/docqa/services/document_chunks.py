"""从已保存的正文、页面或 Word 结构维护片段，供解析、预览和索引构建共用。"""

from docqa.dao.documents import DocumentDAO
from docqa.dao.models import Document
from docqa.documents.docx import DOCX_CHUNK_VERSION, ParsedDocx, split_docx
from docqa.documents.errors import ResourceNotFound
from docqa.documents.formats import MEDIA_TYPES, TEXT_MEDIA_TYPES, WORD_MEDIA_TYPES
from docqa.documents.markdown import MARKDOWN_CHUNK_VERSION, split_markdown
from docqa.documents.pdf import CHUNK_VERSION, split_pdf
from docqa.documents.text import TEXT_CHUNK_VERSION, split_text

CHUNK_VERSIONS = {
    MEDIA_TYPES[".pdf"]: CHUNK_VERSION,
    MEDIA_TYPES[".txt"]: TEXT_CHUNK_VERSION,
    MEDIA_TYPES[".md"]: MARKDOWN_CHUNK_VERSION,
    MEDIA_TYPES[".docx"]: DOCX_CHUNK_VERSION,
    MEDIA_TYPES[".doc"]: DOCX_CHUNK_VERSION,
}


def replace_text_chunks(dao: DocumentDAO, document: Document, text: str) -> None:
    split = split_markdown if document.media_type == MEDIA_TYPES[".md"] else split_text
    dao.insert_chunks(document, split(text))
    document.chunk_version = CHUNK_VERSIONS[document.media_type]


def replace_docx_chunks(dao: DocumentDAO, document: Document, parsed: ParsedDocx) -> None:
    dao.insert_chunks(document, split_docx(parsed))
    document.chunk_version = CHUNK_VERSIONS[document.media_type]


def ensure_chunks(dao: DocumentDAO, document: Document, *, force: bool = False) -> None:
    """调用方持有文档行锁，仅在已有解析结果的分片版本过期时重建。"""
    if not force and document.chunk_version == CHUNK_VERSIONS[document.media_type]:
        return
    dao.advance_revision(document, copy_source=True)
    if document.media_type in TEXT_MEDIA_TYPES:
        stored = dao.get_text(document)
        if stored is None:
            raise ResourceNotFound("尚无正文可供分片")
        replace_text_chunks(dao, document, stored.text)
    elif document.media_type in WORD_MEDIA_TYPES:
        stored_docx = dao.get_docx(document)
        if stored_docx is None:
            raise ResourceNotFound("尚无 Word 解析结果可供分片")
        replace_docx_chunks(dao, document, ParsedDocx.model_validate(stored_docx.payload))
    else:
        dao.insert_chunks(document, split_pdf(dao.parsed_pages(document)))
        document.chunk_version = CHUNK_VERSION
