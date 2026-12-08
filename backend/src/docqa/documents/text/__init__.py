"""纯文本解码、行定位、章节表格识别与分片子包。"""

from docqa.documents.text.chunking import TEXT_CHUNK_VERSION, split_text
from docqa.documents.text.parser import (
    TEXT_PARSER_VERSION,
    ParsedText,
    TextLine,
    TextPreview,
    canonical_encoding,
    decode_text,
    parse_text,
    read_lines,
)

__all__ = [
    "TEXT_CHUNK_VERSION",
    "TEXT_PARSER_VERSION",
    "ParsedText",
    "TextLine",
    "TextPreview",
    "canonical_encoding",
    "decode_text",
    "parse_text",
    "read_lines",
    "split_text",
]
