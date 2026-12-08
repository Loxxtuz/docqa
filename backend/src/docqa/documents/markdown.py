"""按 Markdown 块边界分片，正文和标题位置都指向同一份规范化源码。"""

from bisect import bisect_right
from collections.abc import Iterator
import re

from markdown_it import MarkdownIt

from docqa.documents.chunking import MAX_TEXT_CHARS, Chunk, ChunkContext, TextChunkSource

MARKDOWN_CHUNK_VERSION = 1
BLOCKS = MarkdownIt("commonmark").enable("table")
FRONT_MATTER_END = re.compile(r"^(?:---|\.\.\.)[ \t]*$", re.MULTILINE)
ATX_PREFIX = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")


def heading_bounds(text: str, left: int, right: int, last_line: int, atx: bool) -> tuple[int, int]:
    if atx:
        title = text[left:right].rstrip(" \t\n")
        prefix = ATX_PREFIX.match(title)
        start = left + prefix.end()
        without_hashes = title.rstrip("#")
        if without_hashes.endswith((" ", "\t")):
            title = without_hashes
        end = left + len(title.rstrip())
    else:
        start, end = left, last_line
    while start < end and text[start].isspace():
        start += 1
    # 完整长标题保留在正文中，限制每个子片段重复保存的标题长度。
    end = min(end, start + 128)
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def split_markdown(text: str) -> Iterator[Chunk]:
    if not text.strip():
        return
    # token.map 使用从零开始的行区间，引用使用从一开始的行号和 Unicode 字符偏移。
    starts = [0, *(m.end() for m in re.finditer("\n", text))]
    if starts[-1] != len(text):
        starts.append(len(text))

    def source(left: int, right: int) -> TextChunkSource:
        return TextChunkSource(start_line=bisect_right(starts, left), end_line=bisect_right(starts, right - 1),
                               start_offset=left, end_offset=right)

    def chunks(left: int, stop: int, context: list[ChunkContext], kind="text") -> Iterator[Chunk]:
        while left < stop:
            if text[left] == "\n":
                left += 1
                continue
            right = min(left + MAX_TEXT_CHARS, stop)
            if right < stop and text[right] != "\n":
                newline = text.rfind("\n", left, right)
                if newline >= left:
                    right = newline
            body = text[left:right].rstrip("\n")
            if body.strip():
                yield Chunk(kind=kind, text=body, sources=[source(left, left + len(body))], context=context)
            left = right

    # 将文件开头成对的 YAML 分隔行及其内容保留为源码，避免元数据影响后面的标题路径。
    first = 0
    if text[:starts[1]].rstrip(" \t\n") == "---":
        closing = FRONT_MATTER_END.search(text, starts[1])
        if closing:
            first = bisect_right(starts, closing.end() - 1)
            yield from chunks(0, starts[first], [])

    tokens = []
    BLOCKS.block.parse(text[starts[first]:], BLOCKS, {}, tokens)
    headings = {}
    cursor = starts[first]
    for token in tokens:
        if token.level or token.type not in ("heading_open", "fence", "code_block", "table_open"):
            continue
        start_line, end_line = token.map
        left, right = starts[first + start_line], starts[first + end_line]
        yield from chunks(cursor, left, list(headings.values()))
        cursor = left
        if token.type == "heading_open":
            level = int(token.tag[1:])
            headings = {depth: heading for depth, heading in headings.items() if depth < level}
            start, end = heading_bounds(text, left, right, starts[first + end_line - 1],
                                        token.markup.startswith("#"))
            if end > start:
                headings[level] = ChunkContext(kind="heading", text=text[start:end], source=source(start, end))
        else:
            context = list(headings.values())
            kind = "text"
            if token.type == "table_open":
                kind = "table"
                header_end = min(starts[first + start_line + 1] - 1, left + 128)
                context.append(ChunkContext(kind="caption", text=text[left:header_end], source=source(left, header_end)))
            yield from chunks(left, right, context, kind)
            cursor = right
    yield from chunks(cursor, len(text), list(headings.values()))
