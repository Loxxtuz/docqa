"""DOCX 基础解析入口与数据结构导出。"""

from docqa.documents.parsers.docx.models import (
    DOCX_PARSER_VERSION,
    DocxBlock,
    DocxHeaderFooter,
    DocxHyperlink,
    DocxImage,
    DocxListInfo,
    DocxMetadata,
    DocxNote,
    DocxNoteRef,
    DocxParagraphBlock,
    DocxParseError,
    DocxTableBlock,
    DocxTableCell,
    ParsedDocx,
)
from docqa.documents.parsers.docx.parser import parse_docx

__all__ = [
    "DOCX_PARSER_VERSION",
    "DocxBlock",
    "DocxHeaderFooter",
    "DocxHyperlink",
    "DocxImage",
    "DocxListInfo",
    "DocxMetadata",
    "DocxNote",
    "DocxNoteRef",
    "DocxParagraphBlock",
    "DocxParseError",
    "DocxTableBlock",
    "DocxTableCell",
    "ParsedDocx",
    "parse_docx",
]
