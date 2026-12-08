"""把用户的问题整理为关键词、必须匹配的编号和辅助排序的提示词。"""

from dataclasses import dataclass, replace
import re
from unicodedata import normalize

from docqa.retrieval.references import REFERENCE, normalized_reference


@dataclass(frozen=True)
class KeywordQuery:
    text: str
    question: bool
    identifiers: tuple[str, ...]
    hints: str


# 用空格替换问法，避免把前后两个词拼成新的中文双字。
QUESTION_WORDS = re.compile(
    r"请问|请告诉我|我想知道|在?哪里|在?哪儿|什么地方|哪个地方|哪个|何处|什么时候|什么时间|何时|哪天|"
    r"周几|几(?:个)?(?=学分|学时|课时|小时|天|日)|"
    r"[是有]?多少|有哪些|哪些|怎样|怎么|如何|是否|是什么|吗[？?。!！\s]*$"
)
CODE = re.compile(r"[a-z0-9]+(?:[-._][a-z0-9]+)*")
MINIMUM_COVERAGE = 0.5

_ALTERNATIVES = {
    "学时": "课时", "课时": "学时", "办理时限": "办理期限", "办理期限": "办理时限",
    "授课地点": "上课地点", "上课地点": "授课地点", "毕设": "毕业设计", "毕业设计": "毕设",
}
_ALIAS = re.compile(r"(?<![上下听授备代开补停])课时(?![间候])|(?<![入开就放上下])学时(?![间候])|" +
                    "|".join(term for term in _ALTERNATIVES if term not in {"课时", "学时"}))


def alternative_queries(query: KeywordQuery):
    terms = list(dict.fromkeys(m[0] for m in _ALIAS.finditer(query.text)))
    if terms:
        yield replace(query, text=_ALIAS.sub(lambda m: _ALTERNATIVES[m[0]], query.text))
    if len(terms) > 1:
        # 混用新旧名称时也能匹配。最多另查两种局部替换，控制数据库查询次数。
        for term in terms[:2]:
            text = _ALIAS.sub(lambda m: _ALTERNATIVES[term] if m[0] == term else m[0], query.text)
            yield replace(query, text=text)


def analyze_query(raw: str) -> KeywordQuery:
    text = normalize("NFKC", raw).strip().lower()
    references = [normalized_reference(m[0]) for m in REFERENCE.finditer(text)]
    # 编号由两个通道共同的条件核对，余下正文单独生成词项。
    remainder = REFERENCE.sub(" ", text)
    codes = [m[0] for m in CODE.finditer(remainder) if any(c.isdigit() for c in m[0])]
    cleaned, count = QUESTION_WORDS.subn(" ", remainder)
    question = count > 0 or text.endswith("?")
    hints = []
    # 时间顺序单独参与同分排序，避免把它与前后的词拼接。
    if question:
        hints.extend(re.findall(r"之后|之前", cleaned))
        cleaned = re.sub(r"之后|之前|这门课|一共|总共|对应", " ", cleaned)
    if re.search(r"哪里|哪儿|什么地方|哪个地方|何处", text):
        hints.append("地点")
    if re.search(r"什么时候|什么时间|何时|哪天|周几", text):
        hints.append("时间")
    return KeywordQuery(cleaned.strip(), question, tuple(dict.fromkeys(references + codes)), " ".join(hints))
