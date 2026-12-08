"""文本解码、换行规范化和原文行定位。"""

import codecs
from dataclasses import dataclass
import re

from pydantic import BaseModel

from docqa.documents.errors import UnsupportedFormat

TEXT_PARSER_VERSION = 2
# UTF-32 LE 和 UTF-16 LE 的前两个字节相同，先匹配较长的标记。
BOM_ENCODINGS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
    (codecs.BOM_UTF8, "utf-8"),
)
INVALID_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f]")
ENCODINGS = {name.replace("-", ""): name for name in (
    "utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be",
    "gb18030", "gbk", "gb2312", "big5", "cp950", "ascii", "windows-1252",
)}
ENCODINGS.update({"usascii": "ascii", "cp1252": "windows-1252", "utf8sig": "utf-8", "cp936": "gbk", "windows950": "cp950"})


@dataclass(frozen=True)
class ParsedText:
    encoding: str
    text: str

    @property
    def line_count(self) -> int:
        if not self.text:
            return 0
        return self.text.count("\n") + int(not self.text.endswith("\n"))


def canonical_encoding(label: str) -> str:
    key = label.strip().lower().replace("-", "").replace("_", "")
    if key not in ENCODINGS:
        raise UnsupportedFormat("不支持指定的文本编码。可使用 UTF-8、UTF-16/32、GB18030、GBK、GB2312、Big5、CP950、ASCII 或 Windows-1252")
    return ENCODINGS[key]


def matches_encoding(requested: str, actual: str) -> bool:
    return requested == actual or (requested in ("utf-16", "utf-32") and actual.startswith(requested + "-"))


def decode_text(content: bytes, encoding: str | None = None) -> tuple[str, str]:
    requested = canonical_encoding(encoding) if encoding is not None else None
    candidates = (requested,) if requested else ("utf-8", "gb18030")
    bom_length = 0
    for bom, detected in BOM_ENCODINGS:
        if content.startswith(bom):
            if requested and not matches_encoding(requested, detected):
                raise UnsupportedFormat(f"指定编码 {requested} 与文件开头的 {detected} BOM 不一致")
            candidates = (detected,)
            bom_length = len(bom)
            break
    if candidates[0] in ("utf-16", "utf-32"):
        raise UnsupportedFormat(f"文件缺少 BOM，请指定 {requested}-le 或 {requested}-be")
    for codec in candidates:
        try:
            text = content[bom_length:].decode(codec)
        except UnicodeDecodeError as exc:
            if len(candidates) == 1:
                raise UnsupportedFormat(f"{codec} 解码失败，原件字节偏移为 {bom_length + exc.start}") from exc
            continue
        invalid = INVALID_CONTROL.search(text)
        if invalid:
            raise UnsupportedFormat(f"解码结果含无效控制字符 U+{ord(invalid[0]):04X}，字符偏移为 {invalid.start()}")
        return codec, text
    raise UnsupportedFormat("无法按 UTF-8 或 GB18030 解码，请核对原件并指定编码")


def parse_text(content: bytes, encoding: str | None = None) -> ParsedText:
    codec, text = decode_text(content, encoding)
    # 先处理双字符换行，防止 Windows 文件多出空行。保留制表符、换页符及正文内部的 BOM。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u0085", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    return ParsedText(codec, text)


class TextLine(BaseModel):
    line_number: int
    start_offset: int
    end_offset: int
    text: str


class TextPreview(BaseModel):
    encoding: str
    line_count: int
    lines: list[TextLine]


def read_lines(text: str, offset: int, limit: int) -> list[TextLine]:
    # 偏移按 Unicode 字符计算。只截取请求范围内的行，保留空行和缩进。
    lines = []
    start = 0
    for number in range(1, offset + limit + 1):
        if start >= len(text):
            break
        end = text.find("\n", start)
        if end == -1:
            end = len(text)
        if number > offset:
            lines.append(TextLine(line_number=number, start_offset=start, end_offset=end, text=text[start:end]))
        start = end + 1
    return lines
