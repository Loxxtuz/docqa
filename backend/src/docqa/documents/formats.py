"""上传白名单与轻量格式检查。正文解析在后续阶段单独执行。"""

import codecs
from io import BytesIO
from pathlib import PurePosixPath
from struct import error as StructError
import unicodedata
from zipfile import BadZipFile, ZipFile

import olefile

from docqa.documents.errors import InvalidDocument, UnsupportedFormat

MAX_FILE_BYTES = 20 * 1024 * 1024
MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


def checked_name(name: str) -> str:
    name = name.strip()
    if (not name or "/" in name or "\\" in name
            or any(unicodedata.category(char) in ("Cc", "Cs") for char in name)
            or len(name.encode("utf-8")) > 255):
        raise InvalidDocument("文件名无效")
    if suffix(name) not in MEDIA_TYPES:
        raise UnsupportedFormat("支持的扩展名为 " + ", ".join(MEDIA_TYPES))
    return name


def suffix(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def is_text(content: bytes) -> bool:
    if content.startswith((codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE)):
        encodings = ("utf-32",)
    elif content.startswith((codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE)):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        return all(ord(char) >= 32 or char in "\t\r\n\f" for char in text)
    return False


def validate_content(name: str, content: bytes) -> None:
    if not content:
        raise InvalidDocument("不能上传空文件")
    ext = suffix(name)
    if ext == ".pdf":
        valid = content.startswith(b"%PDF-")
    elif ext in (".docx", ".pptx"):
        part = "word/document.xml" if ext == ".docx" else "ppt/presentation.xml"
        try:
            with ZipFile(BytesIO(content)) as package:
                valid = package.getinfo(part).file_size > 0 and package.getinfo("[Content_Types].xml").file_size > 0
        except (BadZipFile, KeyError, UnicodeError, NotImplementedError):
            valid = False
    elif ext in (".doc", ".ppt"):
        stream = "WordDocument" if ext == ".doc" else "PowerPoint Document"
        try:
            with olefile.OleFileIO(BytesIO(content)) as package:
                valid = package.get_type(stream) == olefile.STGTY_STREAM
        except (OSError, ValueError, StructError):
            valid = False
    else:
        valid = is_text(content)
    if not valid:
        raise UnsupportedFormat("文件内容与扩展名不符或格式无法识别")
