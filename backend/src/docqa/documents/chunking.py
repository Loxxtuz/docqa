"""按 PDF 阅读顺序合并短文本，保留来源块与表格行。"""

from collections.abc import Iterable, Iterator
import re
from typing import Literal

from pydantic import BaseModel

from docqa.documents.parsers.pdf import ParsedPage

CHUNK_VERSION = 1
MAX_TEXT_CHARS = 512
NUMBER = r"[〇零一二三四五六七八九十百千万两0-9]+"
SECTION = re.compile(rf"^(?:第\s*{NUMBER}\s*[章条节步]|(?:实验|步骤)\s*{NUMBER})")
CONTINUATION = re.compile(r"^(?:但|其中|经批准|获批|另有规定|除外|续上页)")
PAGE_NUMBER = re.compile(r"第\s*\d+\s*页")


class ChunkSource(BaseModel):
    page_number: int
    block_number: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    row_number: int | None = None


class PdfChunk(BaseModel):
    kind: Literal["text", "table"]
    text: str
    sources: list[ChunkSource]


def text_parts(text: str) -> Iterator[str]:
    start = 0
    while start < len(text):
        end = min(start + MAX_TEXT_CHARS, len(text))
        if end < len(text):
            # 尽量在后半段的句末切开，缺少标点时仍能处理长串文字。
            boundary = max(text.rfind(sep, (start + end) // 2, end) for sep in "。！？；\n")
            if boundary >= 0:
                end = boundary + 1
        part = text[start:end].strip()
        if part:
            yield part
        start = end


def split_pdf(pages: Iterable[tuple[int, ParsedPage]]) -> Iterator[PdfChunk]:
    pending: PdfChunk | None = None
    in_section = False
    for number, page in pages:
        # 较早版本只存页正文，仍用实际页码作为来源。
        entries = [
            (block.text.strip(), block.rows, ChunkSource(page_number=number, block_number=i, bbox=block.bbox))
            for i, block in enumerate(page.blocks, 1) if not block.role
        ]
        if not page.blocks and page.text.strip():
            entries = [(line.strip(), None, ChunkSource(page_number=number)) for line in page.text.splitlines()]
        entries = [entry for entry in entries if entry[0] and not PAGE_NUMBER.fullmatch(entry[0])]
        if pending:
            continues = (in_section and entries and
                         (pending.text.endswith(("，", "、", "：", ",", ":")) or CONTINUATION.match(entries[0][0])))
            if not continues:
                yield pending
                pending = None
                in_section = False
        for text, rows, source in entries:
            if rows and len(rows) >= 2:
                if pending:
                    yield pending
                    pending = None
                in_section = False
                header = "\t".join(rows[0])
                for row_number, row in enumerate(rows[1:], 2):
                    if any(cell.strip() for cell in row):
                        yield PdfChunk(kind="table", text=header + "\n" + "\t".join(row),
                                       sources=[source.model_copy(update={"row_number": row_number})])
                continue

            if SECTION.match(text):
                if pending:
                    yield pending
                    pending = None
                in_section = True
            for part in text_parts(text):
                if pending and len(pending.text) + 1 + len(part) > MAX_TEXT_CHARS:
                    yield pending
                    pending = None
                if pending is None:
                    pending = PdfChunk(kind="text", text=part, sources=[source])
                else:
                    pending.text += "\n" + part
                    if pending.sources[-1] != source:
                        pending.sources.append(source)
    if pending:
        yield pending
