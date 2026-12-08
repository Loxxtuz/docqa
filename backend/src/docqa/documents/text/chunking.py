"""为规范化 TXT 正文生成带行号与字符范围的片段。"""

from collections.abc import Iterator

from docqa.documents.models import MAX_TEXT_CHARS, Chunk, ChunkContext, TextChunkSource, chunk_ranges
from docqa.documents.text.sections import text_sections
from docqa.documents.text.tables import blocks as text_blocks

TEXT_CHUNK_VERSION = 4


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
