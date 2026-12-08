"""识别校园 TXT 中有明确编号的标题和显式问答，保留原文位置。"""

from collections.abc import Iterator
from dataclasses import dataclass
import re


NUMBER = r"[〇零一二三四五六七八九十百千万两兩0-9]{1,12}"
SPACE = r"[ \t　]"
GAP = rf"{SPACE}{{0,8}}"
# 条号后可直接跟规范性正文。实验、步骤仍须有分隔符，以免把小数当编号。
MARKER = re.compile(
    rf"^{SPACE}*(?:"
    rf"(?P<numbered>第{GAP}{NUMBER}{GAP}(?P<unit>[章节節条條步])|"
    rf"(?P<label>实验|實驗|步骤|步驟){GAP}{NUMBER})(?={SPACE}|[：:、]|[.．](?!\d)|$)|"
    rf"(?P<compact>第{GAP}{NUMBER}{GAP}[条條])(?=[㐀-鿿])|"
    rf"(?P<outline>(?P<top>[零〇一二三四五六七八九十百]+、)|"
    rf"[（(][零〇一二三四五六七八九十百]+[）)])(?=[^\n])|"
    rf"(?P<question>(?:问|問|[Qq]){GAP}[:：]{GAP}(?=\S)[^\n]{{1,128}})"
    rf"(?=\n(?:{SPACE}*\n)*{SPACE}*(?:答|[Aa]){GAP}[:：]{SPACE}*\S))",
    re.MULTILINE,
)
LEVEL = {"章": 1, "节": 2, "節": 2, "条": 3, "條": 3, "实验": 3, "實驗": 3,
         "步骤": 4, "步驟": 4, "步": 4}
TITLE_LIMIT = 96
PROSE_PUNCTUATION = re.compile(r"[。！？；，,;!?]")
RULE_WORDS = re.compile(r"应当|應當|应|應|须|須|需|不得|可以|禁止|适用|適用|负责|負責|本办法|本辦法|本规定|本規定")
CROSS_REFERENCE = re.compile(r"(?:所[称稱指列述]|[规規]定的|[记記][录錄]|[数數][据據])")


@dataclass(frozen=True)
class Heading:
    level: int
    line: int
    start: int
    end: int


def headings(text: str) -> Iterator[Heading]:
    previous = 0
    line = 1
    for match in MARKER.finditer(text):
        line += text.count("\n", previous, match.start())
        previous = match.start()
        if match["compact"]:
            start, end = match.span("compact")
            opening = text[end:end + TITLE_LIMIT].partition("\n")[0]
            if not CROSS_REFERENCE.match(opening) and RULE_WORDS.search(opening):
                yield Heading(3, line, start, end)
            continue
        if match["outline"]:
            start, end = match.span("outline")
            title = text[end:end + TITLE_LIMIT + 1].partition("\n")[0].rstrip()
            if title.strip() and len(title) <= TITLE_LIMIT and not PROSE_PUNCTUATION.search(title) and "、" not in title:
                yield Heading(4 if match["top"] else 5, line, start, end + len(title))
            continue
        if match["question"]:
            start, end = match.span("question")
            yield Heading(3, line, start, start + len(text[start:end].rstrip()))
            continue

        label = match["unit"] or match["label"]
        start, end = match.span("numbered")
        # 同行的整句规定留在正文。只继承条号、步骤号或简短标题。
        if label not in ("条", "條"):
            title = text[start:start + TITLE_LIMIT + 1].partition("\n")[0]
            if len(title) <= TITLE_LIMIT and not PROSE_PUNCTUATION.search(title):
                end = start + len(title.rstrip())
        yield Heading(LEVEL[label], line, start, end)


def text_sections(text: str, max_chars: int) -> Iterator[tuple[int, int, list[Heading]]]:
    start = 0
    path: list[Heading] = []
    for heading in headings(text):
        # 将连续的上下级标题放在一起时，为正文预留至少半片。
        attach_child = (path and path[-1].level < heading.level and heading.end - start <= max_chars // 2
                        and not text[path[-1].end:heading.start].strip())
        if not attach_child:
            if heading.start > start:
                yield start, heading.start, path
            start = heading.start
        path = [item for item in path if item.level < heading.level]
        path.append(heading)
    if start < len(text):
        yield start, len(text), path
