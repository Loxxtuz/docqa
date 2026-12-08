"""OOXML ZIP 安全拆包、关系解析与核心属性读取。"""

from dataclasses import dataclass
from io import BytesIO
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

from docqa.documents.docx.models import DocxMetadata, DocxParseError

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"
DC_NS = "http://purl.org/dc/elements/1.1/"
CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DCTERMS_NS = "http://purl.org/dc/terms/"

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_ARCHIVE_ENTRIES = 2000
MAX_XML_PART_BYTES = 32 * 1024 * 1024
MAX_TOTAL_XML_BYTES = 64 * 1024 * 1024
UNSAFE_XML_DECL = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
ENCRYPTED_PARTS = {"encryptedpackage", "encryptioninfo"}


def qn(namespace: str, local: str) -> str:
    return f"{{{namespace}}}{local}"


def local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def normalize_part_path(path: str) -> str | None:
    cleaned = path.replace("\\", "/").lstrip("/")
    normalized = posixpath.normpath(cleaned)
    if normalized in ("", ".") or normalized.startswith("../") or normalized == "..":
        return None
    return normalized


@dataclass(frozen=True)
class Relationship:
    rel_id: str
    rel_type: str
    target: str
    is_external: bool


class DocxPackage:
    """封装 DOCX 压缩包的受限读取、关系索引和基础元数据。"""

    def __init__(self, content: bytes):
        if not content:
            raise DocxParseError("DOCX 内容为空")
        if content.startswith(OLE_MAGIC):
            raise DocxParseError("DOCX 文件已加密或属于旧版二进制 Word 格式，无法直接解析")
        try:
            self._zip = ZipFile(BytesIO(content))
        except (BadZipFile, OSError, ValueError) as exc:
            raise DocxParseError("无法打开 DOCX 压缩包，文件可能已损坏") from exc

        infos = self._zip.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            self._zip.close()
            raise DocxParseError("DOCX 压缩包条目数超出安全上限")

        self._names: dict[str, str] = {}
        for info in infos:
            normalized = normalize_part_path(info.filename)
            if normalized is None:
                continue
            lower = normalized.lower()
            if lower in ENCRYPTED_PARTS:
                self._zip.close()
                raise DocxParseError("DOCX 文件已加密或受密码保护，无法解析")
            self._names.setdefault(lower, info.filename)

        self._total_xml_bytes = 0
        self._overrides: dict[str, str] = {}
        self._defaults: dict[str, str] = {}
        self._rels_cache: dict[str, dict[str, Relationship]] = {}
        self._load_content_types()

    def close(self) -> None:
        self._zip.close()

    def __enter__(self) -> "DocxPackage":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _resolve_member(self, part_path: str) -> str | None:
        normalized = normalize_part_path(part_path)
        if normalized is None:
            return None
        return self._names.get(normalized.lower())

    def has_part(self, part_path: str) -> bool:
        return self._resolve_member(part_path) is not None

    def read_binary(self, part_path: str, *, max_bytes: int = MAX_XML_PART_BYTES) -> bytes | None:
        """按安全上限读取归档内的二进制部件（如内嵌图片），超限或不存在返回 None。"""
        member = self._resolve_member(part_path)
        if member is None:
            return None
        try:
            with self._zip.open(member) as stream:
                data = stream.read(max_bytes + 1)
        except (BadZipFile, RuntimeError, OSError, NotImplementedError):
            return None
        if len(data) > max_bytes:
            return None
        return data

    def read_xml(self, part_path: str, *, required: bool = False) -> ET.Element | None:
        member = self._resolve_member(part_path)
        if member is None:
            if required:
                raise DocxParseError(f"DOCX 缺少必要部件 {part_path}")
            return None
        try:
            with self._zip.open(member) as stream:
                data = stream.read(MAX_XML_PART_BYTES + 1)
        except (BadZipFile, RuntimeError, OSError, NotImplementedError) as exc:
            raise DocxParseError(f"无法读取 DOCX 部件 {part_path}") from exc
        if len(data) > MAX_XML_PART_BYTES:
            raise DocxParseError(f"DOCX 部件 {part_path} 解压后超过安全大小上限")
        self._total_xml_bytes += len(data)
        if self._total_xml_bytes > MAX_TOTAL_XML_BYTES:
            raise DocxParseError("DOCX 解压 XML 总大小超过安全上限")
        if UNSAFE_XML_DECL.search(data):
            raise DocxParseError(f"DOCX 部件 {part_path} 包含不安全的 XML 实体声明")
        try:
            return ET.fromstring(data)
        except ET.ParseError as exc:
            raise DocxParseError(f"DOCX 部件 {part_path} XML 结构损坏") from exc

    def _load_content_types(self) -> None:
        root = self.read_xml("[Content_Types].xml", required=True)
        assert root is not None
        for child in root:
            name = local_name(child.tag)
            content_type = (child.attrib.get("ContentType") or "").strip()
            if not content_type:
                continue
            if name == "Override":
                part = normalize_part_path(child.attrib.get("PartName") or "")
                if part:
                    self._overrides[part.lower()] = content_type
            elif name == "Default":
                ext = (child.attrib.get("Extension") or "").strip().lower().lstrip(".")
                if ext:
                    self._defaults[ext] = content_type

    def part_media_type(self, part_path: str) -> str | None:
        normalized = normalize_part_path(part_path)
        if normalized is None:
            return None
        lower = normalized.lower()
        if lower in self._overrides:
            return self._overrides[lower]
        if "." in lower:
            ext = lower.rsplit(".", 1)[1]
            return self._defaults.get(ext)
        return None

    def relationships(self, part_path: str = "") -> dict[str, Relationship]:
        cache_key = (normalize_part_path(part_path) or "").lower() if part_path else ""
        if cache_key in self._rels_cache:
            return self._rels_cache[cache_key]

        if not cache_key:
            rels_path = "_rels/.rels"
            base_dir = ""
        else:
            directory, filename = posixpath.split(cache_key)
            rels_path = posixpath.join(directory, "_rels", f"{filename}.rels") if directory else f"_rels/{filename}.rels"
            base_dir = directory

        result: dict[str, Relationship] = {}
        root = self.read_xml(rels_path, required=False)
        if root is not None:
            for child in root:
                if local_name(child.tag) != "Relationship":
                    continue
                rel_id = child.attrib.get("Id")
                rel_type = child.attrib.get("Type") or ""
                raw_target = (child.attrib.get("Target") or "").strip()
                if not rel_id or not raw_target:
                    continue
                is_external = (child.attrib.get("TargetMode") or "").lower() == "external"
                if is_external:
                    target = raw_target
                else:
                    raw_posix = raw_target.replace("\\", "/")
                    joined = raw_posix.lstrip("/") if raw_posix.startswith("/") else posixpath.join(base_dir, raw_posix)
                    normalized = normalize_part_path(joined)
                    if normalized is None:
                        continue
                    target = normalized
                result[rel_id] = Relationship(rel_id=rel_id, rel_type=rel_type, target=target, is_external=is_external)

        self._rels_cache[cache_key] = result
        return result

    def find_target(self, rels: dict[str, Relationship], type_suffix: str, fallback: str | None = None) -> str | None:
        suffix = type_suffix.lower()
        for rel in rels.values():
            if not rel.is_external and rel.rel_type.lower().endswith(suffix):
                return rel.target
        if fallback and self.has_part(fallback):
            return fallback
        return None

    def main_document_path(self) -> str:
        root_rels = self.relationships("")
        target = self.find_target(root_rels, "/officedocument", fallback="word/document.xml")
        if target is None or not self.has_part(target):
            raise DocxParseError("DOCX 缺少主文档内容")
        return target

    def read_metadata(self) -> DocxMetadata:
        root_rels = self.relationships("")
        target = self.find_target(root_rels, "/core-properties", fallback="docProps/core.xml")
        if not target:
            return DocxMetadata()
        root = self.read_xml(target, required=False)
        if root is None:
            return DocxMetadata()

        def text_of(namespace: str, local: str) -> str | None:
            el = root.find(qn(namespace, local))
            if el is None or not el.text:
                return None
            value = el.text.strip()
            return value or None

        return DocxMetadata(
            title=text_of(DC_NS, "title"),
            subject=text_of(DC_NS, "subject"),
            creator=text_of(DC_NS, "creator"),
            last_modified_by=text_of(CP_NS, "lastModifiedBy"),
            created=text_of(DCTERMS_NS, "created"),
            modified=text_of(DCTERMS_NS, "modified"),
        )
