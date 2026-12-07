"""把用户的问题整理为关键词、必须匹配的编号和辅助排序的提示词。"""

from dataclasses import dataclass
import re
from unicodedata import normalize


@dataclass(frozen=True)
class KeywordQuery:
    text: str
    question: bool
    identifiers: tuple[str, ...]
    hints: str


# 用空格替换问法，避免把前后两个词拼成新的中文双字。
QUESTION_WORDS = re.compile(
    r"请问|请告诉我|我想知道|在?哪里|在?哪儿|什么地方|什么时候|什么时间|"
    r"[是有]?多少|有哪些|哪些|怎样|怎么|如何|是否|是什么|吗[？?。!！\s]*$"
)
IDENTIFIER = re.compile(
    r"[a-z0-9]+(?:[-._][a-z0-9]+)*|"
    r"第\s*[零〇一二三四五六七八九十百千万0-9]+\s*[章节条步]|"
    r"(?:实验|步骤)\s*[零〇一二三四五六七八九十百千万0-9]+"
)
MINIMUM_COVERAGE = 0.5


def analyze_query(raw: str) -> KeywordQuery:
    text = normalize("NFKC", raw).strip().lower()
    cleaned, count = QUESTION_WORDS.subn(" ", text)
    question = count > 0 or text.endswith("?")
    hints = []
    # 时间顺序单独参与同分排序，避免把它与前后的词拼接。
    if question:
        hints.extend(re.findall(r"之后|之前", cleaned))
        cleaned = re.sub(r"之后|之前", " ", cleaned)
    identifiers = [m[0] for m in IDENTIFIER.finditer(text)
                   if any(c.isdigit() for c in m[0]) or not m[0].isascii()]
    if re.search(r"哪里|哪儿|什么地方", text):
        hints.append("地点")
    if re.search(r"什么时候|什么时间", text):
        hints.append("时间")
    return KeywordQuery(cleaned, question, tuple("".join(value.split()) for value in identifiers), " ".join(hints))
