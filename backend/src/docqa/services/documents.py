from collections.abc import Sequence
from hashlib import sha256
from typing import BinaryIO
from uuid import UUID

from docqa.dao.documents import DocumentDAO
from docqa.dao.models import Document, DocumentChunk, DocumentPage, KnowledgeBase
from docqa.documents.chunking import CHUNK_VERSION, TEXT_CHUNK_VERSION, split_pdf, split_text
from docqa.documents.errors import FileTooLarge, InvalidDocument, ResourceNotFound, UnsupportedFormat, UploadConflict
from docqa.documents.formats import MAX_FILE_BYTES, MEDIA_TYPES, checked_name, suffix, validate_content
from docqa.documents.parsers.pdf import PARSER_VERSION, PdfParseError, extract_pages
from docqa.documents.parsers.text import (
    TEXT_PARSER_VERSION, ParsedText, TextPreview, canonical_encoding, parse_text, read_lines,
)

CHUNK_VERSIONS = {MEDIA_TYPES[".pdf"]: CHUNK_VERSION, MEDIA_TYPES[".txt"]: TEXT_CHUNK_VERSION}


class DocumentService:
    def __init__(self, dao: DocumentDAO):
        self.dao = dao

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
               size: int | None, key: str | None, encoding: str | None = None) -> tuple[Document, bool]:
        name = checked_name(filename)
        extension = suffix(name)
        if encoding is not None:
            if extension != ".txt":
                raise UnsupportedFormat("仅 TXT 支持指定编码")
            encoding = canonical_encoding(encoding)
        if size is not None and size > MAX_FILE_BYTES:
            raise FileTooLarge("文件超过 20 MiB")
        content = stream.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise FileTooLarge("文件超过 20 MiB")
        digest = sha256(content).hexdigest()
        base = self._require_base(base_id)
        existing = self.dao.find_upload(base, key) if key is not None and extension == ".txt" else None
        if existing is None:
            parsed_text = validate_content(name, content, encoding)
            document = self.dao.insert_document(base, name, MEDIA_TYPES[extension], content, digest, key)
            if document is not None:
                if document.media_type == MEDIA_TYPES[".pdf"]:
                    self._parse_pdf(document, content)
                elif parsed_text is not None:
                    self._save_text(document, parsed_text)
                return document, True
            # 并发请求可能在本次校验期间已保存了原件。
            existing = self.dao.find_upload(base, key) if key is not None else None
        if existing is None or existing.original_name != name or existing.sha256 != digest:
            raise UploadConflict("上传请求编号已被使用，请核对原始请求")
        return existing, False

    def list_documents(self, base_id: UUID, limit: int, offset: int) -> Sequence[Document]:
        return self.dao.list_documents(self._require_base(base_id), limit, offset)

    def get_document(self, document_id: UUID, *, download: bool = False) -> Document:
        document = self.dao.get_document(document_id, download=download)
        if document is None:
            raise ResourceNotFound("文档不存在")
        return document

    def _parse_pdf(self, document: Document, content: bytes) -> None:
        try:
            pages = extract_pages(content)
        except PdfParseError as exc:
            if document.parse_status not in ("parsed", "no_text"):
                document.parse_status = "failed"
            document.parse_error = str(exc)
            return
        has_text = any(page.text for page in pages)
        if document.parse_status == "parsed" and not has_text:
            document.parse_error = "新版解析未提取到文字，已保留上次结果"
            return
        self.dao.replace_pages(document, pages)
        self.dao.replace_chunks(document, split_pdf(enumerate(pages, 1)))
        document.chunk_version = CHUNK_VERSION
        document.parse_status = "parsed" if has_text else "no_text"
        document.parser_version = PARSER_VERSION
        document.page_count = len(pages)
        document.parse_error = None

    def _save_text(self, document: Document, parsed: ParsedText) -> None:
        previous = self.dao.get_text(document) if document.chunk_version == TEXT_CHUNK_VERSION else None
        if previous is None or previous.text != parsed.text:
            self._replace_text_chunks(document, parsed.text)
        self.dao.save_text(document, parsed)
        document.parse_status = "parsed" if parsed.text and not parsed.text.isspace() else "no_text"
        document.parser_version = TEXT_PARSER_VERSION
        document.parse_error = None

    def _replace_text_chunks(self, document: Document, text: str) -> None:
        self.dao.replace_chunks(document, split_text(text))
        document.chunk_version = TEXT_CHUNK_VERSION

    def text_preview(self, document_id: UUID, limit: int, offset: int) -> TextPreview:
        document = self.get_document(document_id)
        if document.media_type != MEDIA_TYPES[".txt"]:
            raise UnsupportedFormat("当前仅支持按行读取 TXT")
        stored = self.dao.get_text(document)
        if stored is None:
            raise ResourceNotFound("尚无 TXT 解析结果，请先调用解析接口")
        lines = read_lines(stored.text, offset, limit) if offset < stored.line_count else []
        return TextPreview(encoding=stored.encoding, line_count=stored.line_count, lines=lines)

    def parse_document(self, document_id: UUID, encoding: str | None = None) -> Document:
        document = self.dao.get_document(document_id, for_update=True)
        if document is None:
            raise ResourceNotFound("文档不存在")
        if document.media_type == MEDIA_TYPES[".txt"]:
            previous_success = document.parse_status in ("parsed", "no_text")
            requested = encoding
            if requested is None and previous_success:
                if document.parser_version == TEXT_PARSER_VERSION:
                    self._backfill_chunks(document)
                    return document
                # 升级换行规则时沿用原先成功读取正文的编码。
                requested = self.dao.text_encoding(document)
            original = self.get_document(document_id, download=True)
            try:
                parsed = parse_text(original.content, requested)
            except UnsupportedFormat as exc:
                if encoding is not None:
                    raise
                if not previous_success:
                    document.parse_status = "failed"
                document.parse_error = str(exc)
                return document
            self._save_text(document, parsed)
            return document
        if encoding is not None:
            raise UnsupportedFormat("仅 TXT 支持指定编码")
        if document.media_type != MEDIA_TYPES[".pdf"]:
            raise UnsupportedFormat("当前支持解析 PDF 和 TXT")
        if document.parser_version != PARSER_VERSION or document.parse_status in ("not_parsed", "failed"):
            original = self.get_document(document_id, download=True)
            self._parse_pdf(document, original.content)
        else:
            self._backfill_chunks(document)
        return document

    def _backfill_chunks(self, document: Document) -> None:
        # 调用方持有文档行锁，先确认其他请求是否已补齐片段。
        if document.chunk_version == CHUNK_VERSIONS[document.media_type] or document.parse_status not in ("parsed", "no_text"):
            return
        if document.media_type == MEDIA_TYPES[".txt"]:
            stored = self.dao.get_text(document)
            if stored is None:
                raise ResourceNotFound("尚无 TXT 正文可供分片")
            self._replace_text_chunks(document, stored.text)
        else:
            self.dao.replace_chunks(document, split_pdf(self.dao.parsed_pages(document)))
            document.chunk_version = CHUNK_VERSION

    def list_chunks(self, document_id: UUID, limit: int, offset: int) -> Sequence[DocumentChunk]:
        document = self.get_document(document_id)
        version = CHUNK_VERSIONS.get(document.media_type)
        if version is None:
            raise UnsupportedFormat("当前支持查询 PDF 和 TXT 片段")
        if document.chunk_version != version and document.parse_status in ("parsed", "no_text"):
            document = self.dao.get_document(document_id, for_update=True)
            if document is None:
                raise ResourceNotFound("文档不存在")
            self._backfill_chunks(document)
        return self.dao.list_chunks(document, limit, offset)

    def list_pages(self, document_id: UUID, limit: int, offset: int) -> Sequence[DocumentPage]:
        document = self.get_document(document_id)
        if document.media_type != MEDIA_TYPES[".pdf"]:
            raise UnsupportedFormat("当前仅支持查询 PDF 页面")
        return self.dao.list_pages(document, limit, offset)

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
