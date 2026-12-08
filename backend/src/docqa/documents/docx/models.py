"""DOCX 基础解析输出模型与错误定义。"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

DOCX_PARSER_VERSION = 3


class DocxParseError(Exception):
    """DOCX 压缩包损坏、XML 非法、文件加密或超出安全限制时抛出。"""


class DocxMetadata(BaseModel):
    title: str | None = None
    subject: str | None = None
    creator: str | None = None
    last_modified_by: str | None = None
    created: str | None = None
    modified: str | None = None


class DocxListInfo(BaseModel):
    num_id: int
    level: int
    ordered: bool
    marker: str


class DocxHyperlink(BaseModel):
    text: str
    target: str | None = None
    is_external: bool = False


class DocxNoteRef(BaseModel):
    kind: Literal["footnote", "endnote"]
    note_id: str
    label: str


class DocxImage(BaseModel):
    rel_id: str
    target: str
    media_type: str | None = None
    alt_text: str | None = None
    name: str | None = None
    block_index: int | None = None
    is_external: bool = False
    ocr_text: str | None = None


class DocxNote(BaseModel):
    kind: Literal["footnote", "endnote"]
    note_id: str
    label: str
    text: str


class DocxHeaderFooter(BaseModel):
    kind: Literal["header", "footer"]
    section_index: int
    variant: Literal["default", "first", "even"] = "default"
    text: str


class DocxTableCell(BaseModel):
    row_index: int
    col_index: int
    text: str
    row_span: int = 1
    col_span: int = 1


class DocxParagraphBlock(BaseModel):
    kind: Literal["paragraph"] = "paragraph"
    block_index: int
    paragraph_index: int
    section_index: int = 1
    text: str
    style_id: str | None = None
    style_name: str | None = None
    heading_level: int | None = None
    heading_source: Literal["outline", "style", "heuristic"] | None = None
    list_info: DocxListInfo | None = None
    source: Literal["body", "sdt", "textbox"] = "body"
    heading_path: list[str] = Field(default_factory=list)
    hyperlinks: list[DocxHyperlink] = Field(default_factory=list)
    note_refs: list[DocxNoteRef] = Field(default_factory=list)
    images: list[DocxImage] = Field(default_factory=list)

    @property
    def display_text(self) -> str:
        if self.list_info and self.list_info.marker:
            marker = self.list_info.marker
            if not self.text:
                return marker
            if not self.text.startswith(marker):
                return f"{marker} {self.text}"
        return self.text


class DocxTableBlock(BaseModel):
    kind: Literal["table"] = "table"
    block_index: int
    table_index: int
    section_index: int = 1
    text: str
    rows: list[list[str]]
    filled_rows: list[list[str]] = Field(default_factory=list)
    cells: list[DocxTableCell] = Field(default_factory=list)
    header_row_count: int = 0
    header_inferred: bool = False
    caption: str | None = None
    caption_block_index: int | None = None
    has_nested_tables: bool = False
    source: Literal["body", "sdt", "textbox"] = "body"
    heading_path: list[str] = Field(default_factory=list)
    images: list[DocxImage] = Field(default_factory=list)


DocxBlock = Annotated[DocxParagraphBlock | DocxTableBlock, Field(discriminator="kind")]


class ParsedDocx(BaseModel):
    parser_version: int = DOCX_PARSER_VERSION
    metadata: DocxMetadata = Field(default_factory=DocxMetadata)
    blocks: list[DocxBlock] = Field(default_factory=list)
    headers: list[DocxHeaderFooter] = Field(default_factory=list)
    footers: list[DocxHeaderFooter] = Field(default_factory=list)
    footnotes: list[DocxNote] = Field(default_factory=list)
    endnotes: list[DocxNote] = Field(default_factory=list)
    images: list[DocxImage] = Field(default_factory=list)
    skipped_toc_count: int = 0
    warnings: list[str] = Field(default_factory=list)

    @property
    def text(self) -> str:
        parts = []
        for block in self.blocks:
            value = block.display_text if block.kind == "paragraph" else block.text
            if value.strip():
                parts.append(value)
        return "\n\n".join(parts)

    @property
    def has_text(self) -> bool:
        return (
            bool(self.text.strip())
            or any(note.text.strip() for note in (*self.footnotes, *self.endnotes))
            or any(image.ocr_text and image.ocr_text.strip() for image in self.images)
        )


class DocxPreview(BaseModel):
    parser_version: int
    revision: int
    metadata: DocxMetadata = Field(default_factory=DocxMetadata)
    block_count: int
    blocks: list[DocxBlock] = Field(default_factory=list)
    headers: list[DocxHeaderFooter] = Field(default_factory=list)
    footers: list[DocxHeaderFooter] = Field(default_factory=list)
    footnotes: list[DocxNote] = Field(default_factory=list)
    endnotes: list[DocxNote] = Field(default_factory=list)
    images: list[DocxImage] = Field(default_factory=list)
    skipped_toc_count: int = 0
