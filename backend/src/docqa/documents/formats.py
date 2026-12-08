"""上传白名单与轻量格式检查。"""

from io import BytesIO
from pathlib import PurePosixPath
import posixpath
from struct import error as StructError
import unicodedata
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

import olefile

from docqa.documents.errors import InvalidDocument, UnsupportedFormat
from docqa.documents.text.parser import decode_text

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
TEXT_MEDIA_TYPES = {MEDIA_TYPES[".txt"], MEDIA_TYPES[".md"]}
WORD_MEDIA_TYPES = {MEDIA_TYPES[".docx"], MEDIA_TYPES[".doc"]}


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


def validate_content(name: str, content: bytes, encoding: str | None = None) -> str | None:
    """校验上传内容，文本格式返回校验通过的编码，供后台解析原件。"""
    if not content:
        raise InvalidDocument("不能上传空文件")
    ext = suffix(name)
    if ext == ".pdf":
        valid = content.startswith(b"%PDF-")
    elif ext in (".docx", ".pptx"):
        part = "word/document.xml" if ext == ".docx" else "ppt/presentation.xml"
        try:
            with ZipFile(BytesIO(content)) as package:
                has_ct = package.getinfo("[Content_Types].xml").file_size > 0
                if has_ct and ext == ".docx":
                    valid = _has_docx_main_part(package)
                else:
                    valid = has_ct and package.getinfo(part).file_size > 0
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
        codec, _ = decode_text(content, encoding)
        return codec
    if not valid:
        raise UnsupportedFormat("文件内容与扩展名不符或格式无法识别")
    return None


def _has_docx_main_part(package: ZipFile) -> bool:
    """兼容默认 word/document.xml 与通过 _rels/.rels 声明的非默认主文档路径。"""
    names = {info.filename.lower(): info for info in package.infolist()}
    default = names.get("word/document.xml")
    if default is not None and default.file_size > 0:
        return True
    rels_info = names.get("_rels/.rels")
    if rels_info is None or rels_info.file_size <= 0 or rels_info.file_size > 1024 * 1024:
        return False
    try:
        raw = package.read(rels_info)
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            return False
        root = ET.fromstring(raw)
    except (ET.ParseError, BadZipFile, RuntimeError, OSError):
        return False
    for child in root:
        if child.tag.rsplit("}", 1)[-1] != "Relationship":
            continue
        if (child.attrib.get("TargetMode") or "").lower() == "external":
            continue
        if (child.attrib.get("Type") or "").lower().endswith("/officedocument"):
            raw_target = (child.attrib.get("Target") or "").replace("\\", "/").lstrip("/")
            normalized = posixpath.normpath(raw_target).lower()
            target_info = names.get(normalized)
            if target_info is not None and target_info.file_size > 0:
                return True
    return False
