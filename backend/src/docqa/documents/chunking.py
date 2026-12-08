"""为 PDF 和 TXT 生成带原文位置的片段。"""

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
import re
from typing import Literal

from pydantic import BaseModel, Field

from docqa.documents.parsers.pdf import ParsedPage
from docqa.documents.text_sections import text_sections
from docqa.documents.text_tables import blocks as text_blocks

CHUNK_VERSION = 2
TEXT_CHUNK_VERSION = 4
MAX_TEXT_CHARS = 512
NUMBER = r"[〇零一二三四五六七八九十百千万两0-9]+"
SECTION = re.compile(rf"^(?:第\s*{NUMBER}\s*(?P<unit>[章条节步])|(?P<label>实验|步骤)\s*{NUMBER})")
LEVEL = {"章": 1, "节": 2, "实验": 3, "条": 4, "步骤": 5, "步": 5}
CONTINUATION = re.compile(r"^(?:但|其中|经批准|获批|另有规定|除外|续上页)")
PAGE_NUMBER = re.compile(r"第\s*\d+\s*页")
CONTINUED_TABLE = {"续表", "（续表）", "(续表)"}
TABLE_CAPTION = re.compile(
    rf"(?:表\s*{NUMBER}(?:[.．-]\d+)*(?:[\s：:、]+[^。！？；;!?]+)?|"
    r"[^。！？；;!?]{1,50}(?:课程|学分|安排|统计|评分|对照|汇总)表)"
)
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


class ChunkContext(BaseModel):
    kind: Literal["heading", "caption"]
    text: str
    source: ChunkSource | TextChunkSource


class Chunk(BaseModel):
    kind: Literal["text", "table"]
    text: str
    sources: list[ChunkSource | TextChunkSource]
    context: list[ChunkContext] = Field(default_factory=list)


@dataclass
class Entry:
    text: str
    source: ChunkSource
    rows: list[list[str]] | None = None


def text_lines(raw: str, source: ChunkSource) -> Iterator[Entry]:
    offset = 0
    for line in raw.splitlines(keepends=True):
        text = line.strip()
        if text and not PAGE_NUMBER.fullmatch(text):
            start = offset + len(line) - len(line.lstrip())
            yield Entry(text, source.model_copy(update={"char_start": start, "char_end": start + len(text)}))
        offset += len(line)


def page_entries(number: int, page: ParsedPage) -> Iterator[Entry]:
    if not page.blocks:
        yield from text_lines(page.text, ChunkSource(page_number=number))
    for index, block in enumerate(page.blocks, 1):
        if block.role:
            continue
        source = ChunkSource(page_number=number, block_number=index, bbox=block.bbox)
        if block.rows and len(block.rows) >= 2 and any(any(cell.strip() for cell in row) for row in block.rows[1:]):
            yield Entry(block.text, source, block.rows)
        else:
            yield from text_lines(block.text, source)


def excerpt(entry: Entry, start: int, end: int) -> ChunkSource:
    """字符区间左闭右开，相对于解析块。旧数据相对于整页正文。"""
    offset = entry.source.char_start
    assert offset is not None
    return entry.source.model_copy(update={"char_start": offset + start, "char_end": offset + end})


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


def split_text(text: str) -> Iterator[Chunk]:
    """偏移相对于预览使用的规范化正文，每片取原文的一个连续区间。"""
    previous_end = 0
    line = 1
    for left, right, headings in text_sections(text, MAX_TEXT_CHARS):
        context = [ChunkContext(
            kind="heading", text=text[h.start:h.end],
            source=TextChunkSource(start_line=h.line, end_line=h.line, start_offset=h.start, end_offset=h.end),
        ) for h in headings]
        for block in text_blocks(text, left, right):
            block_context = context
            if block.header:
                hstart, hend = block.header
                if block.start == hstart:
                    hline = line + text.count("\n", previous_end, hstart)
                    caption = ChunkContext(kind="caption", text=text[hstart:hend], source=TextChunkSource(
                        start_line=hline, end_line=hline, start_offset=hstart, end_offset=hend))
                block_context = [*context, caption]
                ranges = ((pos, min(pos + MAX_TEXT_CHARS, block.end))
                          for pos in range(block.start, block.end, MAX_TEXT_CHARS))
            else:
                start, end = block.start, block.end
                while start < end and text[start].isspace():
                    start += 1
                while end > start and text[end - 1].isspace():
                    end -= 1
                ranges = chunk_ranges(text, start, end, prefer_lines=True)
            for start, end in ranges:
                first_line = line + text.count("\n", previous_end, start)
                line = first_line + text.count("\n", start, end)
                source = TextChunkSource(start_line=first_line, end_line=line, start_offset=start, end_offset=end)
                yield Chunk(kind="table" if block.header else "text", text=text[start:end],
                            sources=[source], context=block_context)
                previous_end = end


def split_passage(lines: list[Entry], context: list[ChunkContext]) -> Iterator[Chunk]:
    if not lines:
        return
    text = "\n".join(line.text for line in lines)
    starts = []
    pos = 0
    for line in lines:
        starts.append(pos)
        pos += len(line.text) + 1

    for start, end in chunk_ranges(text):
        sources = []
        index = bisect_right(starts, start) - 1
        while index < len(lines) and starts[index] < end:
            line = lines[index]
            left = max(0, start - starts[index])
            right = min(len(line.text), end - starts[index])
            if left < right:
                sources.append(excerpt(line, left, right))
            index += 1
        yield Chunk(kind="text", text=text[start:end], sources=sources, context=context)


def section_heading(entry: Entry) -> tuple[int, ChunkContext] | None:
    match = SECTION.match(entry.text)
    if not match:
        return None
    level = LEVEL[match["unit"] or match["label"]]
    # 编号与正文写在同一行时，只继承编号，以免将整句规定当成标题。
    end = len(entry.text)
    if end > 64 or re.search(r"[。！？；，,;!?]", entry.text):
        end = match.end()
    return level, ChunkContext(kind="heading", text=entry.text[:end], source=excerpt(entry, 0, end))


def continues_on_page(previous: Entry, first: Entry) -> bool:
    if first.rows or SECTION.match(first.text) or TABLE_CAPTION.fullmatch(first.text) or first.text in CONTINUED_TABLE:
        return False
    if previous.text.endswith(("，", "、", "：", ",", ":")) or CONTINUATION.match(first.text):
        return True
    # 没有续文提示时，要求页底和下一页页首的行左侧对齐，且上一句尚未结束。
    before, after = previous.source.bbox, first.source.bbox
    return bool(before and after and before[3] >= 0.80 and after[1] <= 0.20 and abs(before[0] - after[0]) <= 0.08
                and not re.search(r"[。！？.!?；;]$", previous.text))


def table_rows(entry: Entry, context: list[ChunkContext]) -> Iterator[Chunk]:
    assert entry.rows
    header = "\t".join(entry.rows[0])
    for number, row in enumerate(entry.rows[1:], 2):
        if any(cell.strip() for cell in row):
            source = entry.source.model_copy(update={"row_number": number})
            yield Chunk(kind="table", text=header + "\n" + "\t".join(row), sources=[source], context=context)


def split_pdf(pages: Iterable[tuple[int, ParsedPage]]) -> Iterator[Chunk]:
    headings: dict[int, ChunkContext] = {}
    passage: list[Entry] = []
    previous_page = None
    # 只有前一页末尾的具名表格可由下一页的明确续表标记承接。
    last_table: tuple[list[str], ChunkContext] | None = None
    for number, page in pages:
        entries = list(page_entries(number, page))
        adjacent = previous_page == number - 1
        previous_page = number
        if not (adjacent and entries and passage and headings and continues_on_page(passage[-1], entries[0])):
            yield from split_passage(passage, list(headings.values()))
            passage.clear()
            headings = {level: item for level, item in headings.items() if adjacent and entries and level < LEVEL["条"]}
        carry_table = last_table if adjacent else None
        last_table = None
        caption = None
        for index, entry in enumerate(entries):
            if entry.rows:
                yield from split_passage(passage, list(headings.values()))
                passage.clear()
                context = list(headings.values())
                if caption:
                    context.append(caption)
                    if index == len(entries) - 1:
                        last_table = (entry.rows[0], caption)
                yield from table_rows(entry, context)
                caption = None
                continue

            next_rows = entries[index + 1].rows if index + 1 < len(entries) else None
            if next_rows:
                if (index == 0 and entry.text in CONTINUED_TABLE
                        and carry_table and next_rows[0] == carry_table[0]):
                    caption = carry_table[1]
                    continue
                if len(entry.text) <= 64 and TABLE_CAPTION.fullmatch(entry.text):
                    caption = ChunkContext(kind="caption", text=entry.text, source=entry.source)
                    continue

            heading = section_heading(entry)
            if heading:
                yield from split_passage(passage, list(headings.values()))
                passage.clear()
                level, item = heading
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = item
            passage.append(entry)
    yield from split_passage(passage, list(headings.values()))
