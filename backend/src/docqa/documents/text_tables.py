"""在纯文本中识别有表头、列数一致的制表符表格，保留连续的源码区间。"""

from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class TextBlock:
    start: int
    end: int
    header: tuple[int, int] | None = None


def blocks(text: str, start: int, stop: int) -> Iterator[TextBlock]:
    def line_end(pos: int) -> int:
        newline = text.find("\n", pos, stop)
        return stop if newline < 0 else newline

    def is_row(left: int, right: int, columns: int) -> bool:
        return text.count("\t", left, right) == columns - 1 and bool(text[left:right].strip())

    plain = pos = start
    while pos < stop:
        end = line_end(pos)
        # 缩进、纯数值行和整段正文不会单独成为表头。
        cells = text[pos:end].split("\t") if end - pos <= 256 else []
        columns = len(cells)
        if (2 <= columns <= 32 and all(0 < len(c.strip()) <= 64 and any(ch.isalpha() for ch in c) for c in cells)
                and end < stop):
            row_end = line_end(end + 1)
            if is_row(end + 1, row_end, columns):
                if plain < pos:
                    yield TextBlock(plain, pos)
                header = (pos, end)
                yield TextBlock(pos, row_end, header)
                pos = row_end + 1
                while pos < stop:
                    row_end = line_end(pos)
                    if not is_row(pos, row_end, columns):
                        break
                    yield TextBlock(pos, row_end, header)
                    pos = row_end + 1
                plain = pos
                continue
        pos = end + 1
    if plain < stop:
        yield TextBlock(plain, stop)
