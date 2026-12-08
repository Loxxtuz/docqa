from collections.abc import Callable, Sequence
from hashlib import sha256
from typing import BinaryIO
from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.jobs import JobDAO
from docqa.dao.models import Document, DocumentChunk, DocumentPage, KnowledgeBase
from docqa.documents.docx import DOCX_PARSER_VERSION, DocxParseError, DocxPreview, ParsedDocx, parse_word
from docqa.documents.errors import FileTooLarge, InvalidDocument, ResourceNotFound, UnsupportedFormat, UploadConflict
from docqa.documents.formats import (
    MAX_FILE_BYTES, MEDIA_TYPES, TEXT_MEDIA_TYPES, WORD_MEDIA_TYPES, checked_name, suffix, validate_content,
)
from docqa.documents.pdf import CHUNK_VERSION, PARSER_VERSION, PdfParseError, extract_pages, split_pdf
from docqa.documents.text import (
    TEXT_PARSER_VERSION, ParsedText, TextPreview, canonical_encoding, parse_text, read_lines,
)
from docqa.services.document_chunks import CHUNK_VERSIONS, ensure_chunks, replace_docx_chunks, replace_text_chunks


class DocumentService:
    def __init__(self, dao: DocumentDAO, on_chunking: Callable[[], None] | None = None):
        self.dao = dao
        self.on_chunking = on_chunking

    def create_base(self, name: str) -> KnowledgeBase:
        return self.dao.create_base(name)

    def list_bases(self, limit: int, offset: int) -> Sequence[KnowledgeBase]:
        return self.dao.list_bases(limit, offset)

    def _require_base(self, base_id: UUID) -> KnowledgeBase:
        base = self.dao.get_base(base_id)
        if base is None:
            raise ResourceNotFound("知识库不存在")
        return base

    def upload(self, base_id: UUID, filename: str, stream: BinaryIO,
               size: int | None, key: str | None, encoding: str | None = None) -> tuple[Document, bool, UUID | None]:
        name = checked_name(filename)
        extension = suffix(name)
        if encoding is not None:
            if MEDIA_TYPES[extension] not in TEXT_MEDIA_TYPES:
                raise UnsupportedFormat("TXT 和 Markdown 支持指定编码")
            encoding = canonical_encoding(encoding)
        if size is not None and size > MAX_FILE_BYTES:
            raise FileTooLarge("文件超过 20 MiB")
        content = stream.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise FileTooLarge("文件超过 20 MiB")
        digest = sha256(content).hexdigest()
        base = self._require_base(base_id)
        existing = self.dao.find_upload(base, key) if key is not None else None
        if existing is None:
            codec = validate_content(name, content, encoding)
            document = self.dao.insert_document(base, name, MEDIA_TYPES[extension], content, digest, key)
            if document is not None:
                job = None
                if document.media_type in CHUNK_VERSIONS:
                    job = JobDAO(self.dao.session).create(document, "upload", codec)
                return document, True, job.id if job else None
            # 并发请求可能在本次校验期间已保存了原件。
            existing = self.dao.find_upload(base, key) if key is not None else None
        if existing is None or existing.original_name != name or existing.sha256 != digest:
            raise UploadConflict("上传请求编号已被使用，请核对原始请求")
        jobs = JobDAO(self.dao.session)
        upload_job = jobs.latest(existing.id, kind="upload")
        if upload_job is None and existing.media_type in CHUNK_VERSIONS:
            # 迁移前的上传没有任务记录。仅在重放原请求时为它补建任务。
            existing = self.dao.get_document(existing.id, for_update=True)
            if existing is None:
                raise ResourceNotFound("文档不存在")
            upload_job = jobs.latest(existing.id, kind="upload") or jobs.active(existing.id)
            if upload_job is None:
                upload_job = jobs.create(existing, "upload", encoding)
        return existing, False, upload_job.id if upload_job else None

    def list_documents(self, base_id: UUID, limit: int, offset: int) -> Sequence[Document]:
        return self.dao.list_documents(self._require_base(base_id), limit, offset)

    def get_document(self, document_id: UUID, *, download: bool = False) -> Document:
        document = self.dao.get_document(document_id, download=download)
        if document is None:
            raise ResourceNotFound("文档不存在")
        return document

    def _parse_pdf(self, document: Document, content: bytes) -> None:
        pages = extract_pages(content)
        has_text = any(page.text for page in pages)
        if document.parse_status == "parsed" and not has_text:
            raise PdfParseError("新版解析未提取到文字，已保留上次结果")
        if self.on_chunking:
            self.on_chunking()
        self.dao.advance_revision(document)
        self.dao.insert_pages(document, pages)
        self.dao.insert_chunks(document, split_pdf(enumerate(pages, 1)))
        document.chunk_version = CHUNK_VERSION
        document.parse_status = "parsed" if has_text else "no_text"
        document.parser_version = PARSER_VERSION
        document.page_count = len(pages)
        document.parse_error = None

    def _save_text(self, document: Document, parsed: ParsedText) -> None:
        previous = self.dao.get_text(document) if document.chunk_version == CHUNK_VERSIONS[document.media_type] else None
        if previous is None or previous.text != parsed.text or previous.encoding != parsed.encoding:
            if self.on_chunking:
                self.on_chunking()
            self.dao.advance_revision(document)
            replace_text_chunks(self.dao, document, parsed.text)
            self.dao.insert_text(document, parsed)
        document.parse_status = "parsed" if parsed.text and not parsed.text.isspace() else "no_text"
        document.parser_version = TEXT_PARSER_VERSION
        document.parse_error = None

    def _parse_word(self, document: Document, content: bytes) -> None:
        parsed = parse_word(content, is_legacy_doc=(document.media_type == MEDIA_TYPES[".doc"]))
        if document.parse_status == "parsed" and not parsed.has_text:
            raise DocxParseError("新版解析未提取到文字，已保留上次结果")
        if self.on_chunking:
            self.on_chunking()
        self.dao.advance_revision(document)
        self.dao.insert_docx(document, parsed)
        replace_docx_chunks(self.dao, document, parsed)
        document.parse_status = "parsed" if parsed.has_text else "no_text"
        document.parser_version = DOCX_PARSER_VERSION
        document.page_count = None
        document.parse_error = None

    def docx_preview(self, document_id: UUID, limit: int, offset: int, revision: int | None = None) -> DocxPreview:
        document = self.get_document(document_id)
        if document.media_type not in WORD_MEDIA_TYPES:
            raise UnsupportedFormat("当前仅支持按块读取 Word 文档")
        stored = self.dao.get_docx(document, revision)
        if stored is None:
            raise ResourceNotFound("尚无 Word 解析结果，请先调用解析接口")
        parsed = ParsedDocx.model_validate(stored.payload)
        return DocxPreview(
            parser_version=parsed.parser_version,
            revision=stored.revision,
            metadata=parsed.metadata,
            block_count=len(parsed.blocks),
            blocks=parsed.blocks[offset : offset + limit],
            headers=parsed.headers,
            footers=parsed.footers,
            footnotes=parsed.footnotes,
            endnotes=parsed.endnotes,
            images=parsed.images,
            skipped_toc_count=parsed.skipped_toc_count,
        )

    def text_preview(self, document_id: UUID, limit: int, offset: int, revision: int | None = None) -> TextPreview:
        document = self.get_document(document_id)
        if document.media_type not in TEXT_MEDIA_TYPES:
            raise UnsupportedFormat("当前仅支持按行读取 TXT 或 Markdown")
        stored = self.dao.get_text(document, revision)
        if stored is None:
            raise ResourceNotFound("尚无正文解析结果，请先调用解析接口")
        lines = read_lines(stored.text, offset, limit) if offset < stored.line_count else []
        return TextPreview(encoding=stored.encoding, line_count=stored.line_count, lines=lines)

    def parse_document(self, document_id: UUID, encoding: str | None = None) -> Document:
        document = self.dao.get_document(document_id, for_update=True)
        if document is None:
            raise ResourceNotFound("文档不存在")
        if document.media_type in TEXT_MEDIA_TYPES:
            previous_success = document.parse_status in ("parsed", "no_text")
            requested = encoding
            if requested is None and previous_success:
                if document.parser_version == TEXT_PARSER_VERSION:
                    ensure_chunks(self.dao, document)
                    return document
                # 升级换行规则时沿用原先成功读取正文的编码。
                requested = self.dao.text_encoding(document)
            original = self.get_document(document_id, download=True)
            parsed = parse_text(original.content, requested)
            self._save_text(document, parsed)
            return document
        if encoding is not None:
            raise UnsupportedFormat("TXT 和 Markdown 支持指定编码")
        if document.media_type in WORD_MEDIA_TYPES:
            if document.parser_version != DOCX_PARSER_VERSION or document.parse_status in ("not_parsed", "failed"):
                original = self.get_document(document_id, download=True)
                self._parse_word(document, original.content)
            else:
                ensure_chunks(self.dao, document)
            return document
        if document.media_type != MEDIA_TYPES[".pdf"]:
            raise UnsupportedFormat("当前支持解析 PDF、Word、TXT 和 Markdown")
        if document.parser_version != PARSER_VERSION or document.parse_status in ("not_parsed", "failed"):
            original = self.get_document(document_id, download=True)
            self._parse_pdf(document, original.content)
        else:
            ensure_chunks(self.dao, document)
        return document

    def list_chunks(self, document_id: UUID, limit: int, offset: int) -> Sequence[DocumentChunk]:
        document = self.get_document(document_id)
        if document.media_type not in CHUNK_VERSIONS:
            raise UnsupportedFormat("当前支持查询 PDF、Word、TXT 和 Markdown 片段")
        return self.dao.list_chunks(document, limit, offset)

    def list_pages(self, document_id: UUID, limit: int, offset: int, revision: int | None = None) -> Sequence[DocumentPage]:
        document = self.get_document(document_id)
        if document.media_type != MEDIA_TYPES[".pdf"]:
            raise UnsupportedFormat("当前仅支持查询 PDF 页面")
        return self.dao.list_pages(document, limit, offset, revision)

    def citation(self, document_id: UUID, chunk_id: UUID):
        chunk = self.dao.citation(self.get_document(document_id), chunk_id)
        if chunk is None:
            raise ResourceNotFound("引用片段不存在")
        return chunk

    def rename(self, document_id: UUID, filename: str) -> Document:
        name = checked_name(filename)
        document = self.dao.get_document(document_id, for_update=True)
        if document is None:
            raise ResourceNotFound("文档不存在")
        if suffix(name) != suffix(document.filename):
            raise InvalidDocument("重命名时请保留文件扩展名")
        document.filename = name
        return document

    def delete(self, document_id: UUID) -> None:
        if not self.dao.delete_document(document_id):
            raise ResourceNotFound("文档不存在")
