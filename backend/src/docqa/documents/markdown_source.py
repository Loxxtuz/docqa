"""从规范化 Markdown 源码提取可回查的正文和上下文。"""

from bisect import bisect_right
from collections.abc import Iterator, Sequence
import re
from typing import Literal

from docqa.documents.chunking import MAX_TEXT_CHARS, Chunk, ChunkContext, TextChunkSource, chunk_boundary


class MarkdownSource:
    def __init__(self, text: str):
        self.text = text
        self.lines = [0, *(m.end() for m in re.finditer("\n", text))]
        if self.lines[-1] != len(text):
            self.lines.append(len(text))

    def location(self, left: int, right: int) -> TextChunkSource:
        return TextChunkSource(start_line=bisect_right(self.lines, left), end_line=bisect_right(self.lines, right - 1),
                               start_offset=left, end_offset=right)

    def label(self, left: int, right: int, kind: Literal["caption", "heading"]) -> ChunkContext | None:
        while left < right and self.text[left].isspace():
            left += 1
        value = self.text[left:min(right, left + 128)].rstrip()
        if value:
            return ChunkContext(kind=kind, text=value, source=self.location(left, left + len(value)))
        return None

    def chunks(self, left: int, stop: int, context: list[ChunkContext], *,
               kind: Literal["table", "text"] = "text", prose_breaks: Sequence[int] | None = None) -> Iterator[Chunk]:
        while left < stop:
            if self.text[left] == "\n":
                left += 1
                continue
            right = min(left + MAX_TEXT_CHARS, stop)
            if right < stop:
                if prose_breaks is None:
                    if self.text[right] != "\n":
                        newline = self.text.rfind("\n", left, right)
                        if newline > left:
                            right = newline
                else:
                    # 块结束位置可位于换行之后；换行本身无需占用片段预算。
                    limit = right + 1 if self.text[right] == "\n" else right
                    pos = bisect_right(prose_breaks, limit)
                    if pos and prose_breaks[pos - 1] > left:
                        right = min(right, prose_breaks[pos - 1])
                    elif self.text[right] != "\n":
                        right = chunk_boundary(self.text, left, right, prefer_lines=True)
            body = self.text[left:right].rstrip("\n")
            if body.strip():
                yield Chunk(kind=kind, text=body, sources=[self.location(left, left + len(body))], context=context)
            left = right
