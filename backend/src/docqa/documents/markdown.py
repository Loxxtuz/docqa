"""按 Markdown 块边界分片，正文和标题位置都指向同一份规范化源码。"""

from bisect import bisect_right
from collections.abc import Iterator
import re

import yaml
from markdown_it import MarkdownIt
from yaml.nodes import MappingNode, ScalarNode

from docqa.documents.chunking import MAX_TEXT_CHARS, Chunk, ChunkContext
from docqa.documents.markdown_source import MarkdownSource

MARKDOWN_CHUNK_VERSION = 3
BLOCKS = MarkdownIt("commonmark").enable("table")
MAX_FRONT_MATTER_CHARS = 16 * 1024
FRONT_MATTER_END = re.compile(r"^(?:---|\.\.\.)[ \t]*$", re.MULTILINE)
ROW_KEY = re.compile(r"[ \t]*(?:>[ \t]*)*\|?[ \t]*((?:\\.|[^|\\\n])+)")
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
    return start, end


def front_matter(source: MarkdownSource) -> tuple[int, ChunkContext | None]:
    text, lines = source.text, source.lines
    if text[:lines[1]].rstrip(" \t\n") != "---":
        return 0, None
    # 只检查文件头；后面的水平分隔线或代码示例不能吞掉整份讲义。
    closing = FRONT_MATTER_END.search(text, lines[1], min(len(text), MAX_FRONT_MATTER_CHARS))
    if not closing or (closing.end() < len(text) and text[closing.end()] != "\n"):
        return 0, None
    try:
        mapping = yaml.compose(text[lines[1]:closing.start()], Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError):
        return 0, None
    if not isinstance(mapping, MappingNode):
        return 0, None
    first = bisect_right(lines, closing.end() - 1)
    titles = [v for k, v in mapping.value if isinstance(k, ScalarNode) and k.value == "title"]
    if len(titles) == 1 and isinstance(title := titles[0], ScalarNode) and title.tag == "tag:yaml.org,2002:str":
        left = lines[1] + title.start_mark.index
        right = lines[1] + title.end_mark.index
        if title.style in ("'", '"'):
            left += 1
            right -= 1
        if title.value == text[left:right] and "\n" not in title.value:
            return first, source.label(left, right, "heading")
    return first, None


def table_chunks(source: MarkdownSource, first: int, end: int, context: list[ChunkContext]) -> Iterator[Chunk]:
    lines, text = source.lines, source.text
    if header := source.label(lines[first], lines[first + 1], "caption"):
        context = [*context, header]
    # 单独保留表头和对齐标记。每条数据的主引用只覆盖本行。
    data = min(first + 2, end)
    yield from source.chunks(lines[first], lines[data], context, kind="table")
    for row in range(data, end):
        left, right = lines[row], lines[row + 1]
        row_context = context
        if right - left > MAX_TEXT_CHARS:
            # 长行跨片后仍可引用首列的课程代码；跳过单元格内转义的竖线。
            match = ROW_KEY.match(text, left, min(right, left + 256))
            if match and (key := source.label(match.start(1), match.end(1), "caption")):
                row_context = [*context, key]
        yield from source.chunks(left, right, row_context, kind="table")


def split_markdown(text: str) -> Iterator[Chunk]:
    if not text.strip():
        return
    source = MarkdownSource(text)
    lines = source.lines
    first, title = front_matter(source)
    cursor = lines[first]
    yield from source.chunks(0, cursor, [])
    tokens = []
    BLOCKS.block.parse(text[cursor:], BLOCKS, {}, tokens)
    # 仅采用独立段落和外层列表项的结束行，避免在短列表项内部断开。
    breaks = sorted({lines[first + t.map[1]] for t in tokens if t.map and
                     ((t.type == "paragraph_open" and t.level == 0) or
                      (t.type == "list_item_open" and t.level == 1))})
    headings = {0: title} if title else {}
    for token in tokens:
        if token.type == "heading_open":
            # 引用和列表中的标题留在局部正文。
            if token.level:
                continue
        elif token.type == "fence" and token.level and len(token.content) <= MAX_TEXT_CHARS:
            # 保留简短命令前的说明和章节标题。
            continue
        elif token.type not in ("fence", "code_block", "table_open"):
            continue
        start_line, end_line = (first + index for index in token.map)
        left, right = lines[start_line], lines[end_line]
        # 列表标记和子块可能从同一行开始，确保引用范围不重叠。
        if left < cursor:
            continue
        yield from source.chunks(cursor, left, list(headings.values()), prose_breaks=breaks)
        cursor = left
        if token.type == "heading_open":
            level = int(token.tag[1:])
            headings = {depth: heading for depth, heading in headings.items() if depth < level}
            start, end = heading_bounds(text, left, right, lines[end_line - 1], token.markup.startswith("#"))
            if heading := source.label(start, end, "heading"):
                headings[level] = heading
            continue
        context = list(headings.values())
        if token.type == "table_open":
            yield from table_chunks(source, start_line, end_line, context)
        else:
            if token.type == "fence" and token.info.strip() and right - left > MAX_TEXT_CHARS:
                if opener := source.label(left, lines[start_line + 1], "caption"):
                    context.append(opener)
            yield from source.chunks(left, right, context)
        cursor = right
    yield from source.chunks(cursor, len(text), list(headings.values()), prose_breaks=breaks)
