"""跨格式共用的片段模型与长文本切分边界工具。"""

from collections.abc import Iterator
import re
from typing import Literal

from pydantic import BaseModel, Field

MAX_TEXT_CHARS = 512
SENTENCE_END = re.compile(r"[。！？!?；;]+|\.(?=\s|$)")
BLANK_LINE = re.compile(r"\n[^\S\n]*\n")


class ChunkSource(BaseModel):
    page_number: int
    block_number: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    row_number: int | None = None
    char_start: int | None = None
    char_end: int | None = None


class TextChunkSource(BaseModel):
    start_line: int
    end_line: int
    start_offset: int
    end_offset: int


class DocxChunkSource(BaseModel):
    block_index: int
    section_index: int = 1
    paragraph_index: int | None = None
    table_index: int | None = None
    row_number: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    source: Literal["body", "sdt", "textbox", "footnote", "endnote", "image_ocr"] = "body"
    note_id: str | None = None


ChunkLocation = ChunkSource | TextChunkSource | DocxChunkSource


class ChunkContext(BaseModel):
    kind: Literal["heading", "caption"]
    text: str
    source: ChunkLocation


class Chunk(BaseModel):
    kind: Literal["text", "table"]
    text: str
    sources: list[ChunkLocation]
    context: list[ChunkContext] = Field(default_factory=list)


def chunk_boundary(text: str, start: int, end: int, prefer_lines: bool) -> int:
    middle = (start + end) // 2
    if prefer_lines:
        # 短标题后的换行可能离片首只有几个字，优先在后半段寻找有正文的断点。
        last_paragraph = None
        for br in BLANK_LINE.finditer(text, middle, end):
            last_paragraph = br.end()
        if last_paragraph is not None:
            return last_paragraph
        newline = text.rfind("\n", middle, end)
        if newline >= 0:
            return newline + 1
    # 在窗口后半段选择句末，避免把长行切成大量极短片段。
    last_stop = None
    for match in SENTENCE_END.finditer(text, middle, end + 1):
        if match.end() <= end:
            last_stop = match.end()
    if last_stop is not None:
        return last_stop
    for separators in ("\n", "，、,", " \t"):
        boundary = max(text.rfind(ch, middle, end) for ch in separators)
        if boundary >= 0:
            return boundary + 1
    return end


def chunk_ranges(text: str, start: int = 0, stop: int | None = None, *,
                 prefer_lines: bool = False) -> Iterator[tuple[int, int]]:
    if stop is None:
        stop = len(text)
    while start < stop:
        end = min(start + MAX_TEXT_CHARS, stop)
        if end < stop:
            end = chunk_boundary(text, start, end, prefer_lines)
        while start < end and text[start].isspace():
            start += 1
        last = end
        while last > start and text[last - 1].isspace():
            last -= 1
        if last > start:
            yield start, last
        start = end
