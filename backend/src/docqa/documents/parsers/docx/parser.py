"""DOCX 主解析流程：正文块、修订、域代码、文本框、脚注与页眉页脚。"""

from dataclasses import dataclass, field
import re
from typing import Literal
import xml.etree.ElementTree as ET

from docqa.documents.parsers.docx.models import (
    DOCX_PARSER_VERSION,
    DocxBlock,
    DocxHeaderFooter,
    DocxHyperlink,
    DocxImage,
    DocxNote,
    DocxNoteRef,
    DocxParagraphBlock,
    DocxParseError,
    DocxTableBlock,
    ParsedDocx,
)
from docqa.documents.parsers.docx.package import (
    A_NS,
    MC_NS,
    R_NS,
    V_NS,
    W_NS,
    WP_NS,
    DocxPackage,
    Relationship,
    local_name,
    qn,
)
from docqa.documents.parsers.docx.styles import NumberingCatalog, NumberingTracker, StyleCatalog
from docqa.documents.parsers.docx.tables import parse_table_element

R_ID = qn(R_NS, "id")
R_EMBED = qn(R_NS, "embed")
R_LINK = qn(R_NS, "link")
W_ID = qn(W_NS, "id")
W_TYPE = qn(W_NS, "type")
W_ANCHOR = qn(W_NS, "anchor")
W_FLD_CHAR_TYPE = qn(W_NS, "fldCharType")

SKIP_NOTE_TYPES = {"separator", "continuationseparator", "continuationnotice"}
SKIP_ELEMENTS = {"pPr", "rPr", "del", "moveFrom", "instrText", "delInstrText", "delText", "bookmarkStart", "bookmarkEnd", "proofErr", "commentRangeStart", "commentRangeEnd", "commentReference"}
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u0085", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    return CONTROL_CHARS.sub("", text)


def _strip_paragraph_text(text: str) -> str:
    lines = [line.strip(" \t") for line in _clean_text(text).split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


@dataclass
class _ParagraphExtraction:
    text_parts: list[str] = field(default_factory=list)
    hyperlinks: list[DocxHyperlink] = field(default_factory=list)
    note_refs: list[DocxNoteRef] = field(default_factory=list)
    images: list[DocxImage] = field(default_factory=list)
    textboxes: list[ET.Element] = field(default_factory=list)
    field_stack: list[bool] = field(default_factory=list)

    @property
    def in_field_instruction(self) -> bool:
        return bool(self.field_stack and self.field_stack[-1])


class _DocxParser:
    def __init__(self, package: DocxPackage):
        self.package = package
        self.warnings: list[str] = []
        self.main_path = package.main_document_path()
        self.main_rels = package.relationships(self.main_path)

        styles_path = package.find_target(self.main_rels, "/styles", fallback="word/styles.xml")
        numbering_path = package.find_target(self.main_rels, "/numbering", fallback="word/numbering.xml")
        self.styles = StyleCatalog.from_xml(package.read_xml(styles_path) if styles_path else None)
        self.numbering: NumberingTracker = NumberingCatalog.from_xml(
            package.read_xml(numbering_path) if numbering_path else None
        ).create_tracker()

        self.footnotes, self.footnote_labels = self._load_notes("footnote", "/footnotes", "word/footnotes.xml")
        self.endnotes, self.endnote_labels = self._load_notes("endnote", "/endnotes", "word/endnotes.xml")

        self.blocks: list[DocxBlock] = []
        self.all_images: list[DocxImage] = []
        self.headers: list[DocxHeaderFooter] = []
        self.footers: list[DocxHeaderFooter] = []
        self._seen_hf: set[tuple[str, int, str]] = set()

        self._block_index = 0
        self._paragraph_index = 0
        self._table_index = 0
        self._section_index = 1
        self._heading_stack: list[tuple[int, str]] = []

    def parse(self) -> ParsedDocx:
        root = self.package.read_xml(self.main_path, required=True)
        assert root is not None
        body = root.find(qn(W_NS, "body"))
        if body is None:
            raise DocxParseError("DOCX 主文档缺少正文节点 w:body")

        self._walk_container(body, source="body", track_sections=True)

        return ParsedDocx(
            parser_version=DOCX_PARSER_VERSION,
            metadata=self.package.read_metadata(),
            blocks=self.blocks,
            headers=self.headers,
            footers=self.footers,
            footnotes=self.footnotes,
            endnotes=self.endnotes,
            images=self.all_images,
            warnings=self.warnings,
        )

    def _current_heading_path(self) -> list[str]:
        return [title for _, title in self._heading_stack]

    def _push_heading(self, level: int, title: str) -> None:
        while self._heading_stack and self._heading_stack[-1][0] >= level:
            self._heading_stack.pop()
        self._heading_stack.append((level, title))

    def _walk_container(
        self,
        container: ET.Element,
        *,
        source: Literal["body", "sdt", "textbox"],
        track_sections: bool = False,
    ) -> None:
        for child in container:
            tag = local_name(child.tag)
            if tag == "p":
                self._handle_paragraph(child, source=source)
                if track_sections:
                    ppr = child.find(qn(W_NS, "pPr"))
                    sect_pr = ppr.find(qn(W_NS, "sectPr")) if ppr is not None else None
                    if sect_pr is not None:
                        self._collect_section_headers_footers(sect_pr, self._section_index)
                        self._section_index += 1
            elif tag == "tbl":
                self._handle_table(child, source=source)
            elif tag == "sdt":
                content = child.find(qn(W_NS, "sdtContent"))
                if content is not None:
                    inner_source: Literal["body", "sdt", "textbox"] = "textbox" if source == "textbox" else "sdt"
                    self._walk_container(content, source=inner_source, track_sections=track_sections)
            elif tag in ("ins", "moveTo"):
                self._walk_container(child, source=source, track_sections=track_sections)
            elif tag == "sectPr" and track_sections:
                self._collect_section_headers_footers(child, self._section_index)

    def _handle_paragraph(self, p_el: ET.Element, *, source: Literal["body", "sdt", "textbox"]) -> None:
        ppr = p_el.find(qn(W_NS, "pPr"))
        style_id, style_name, heading_level, num_id, ilvl = self.styles.paragraph_props(ppr)
        extracted = self._extract_paragraph(p_el, self.main_rels)
        text = _strip_paragraph_text("".join(extracted.text_parts))

        list_info = None
        if text or extracted.images:
            list_info = self.numbering.next_info(num_id, ilvl)

        if text or extracted.images:
            self._block_index += 1
            self._paragraph_index += 1
            block_index = self._block_index

            for image in extracted.images:
                image.block_index = block_index
                self.all_images.append(image)

            # 仅主文档与内容控件中的标题更新章节路径，避免浮动文本框打乱正文层级。
            if heading_level is not None and source != "textbox":
                ancestor_path = [title for lvl, title in self._heading_stack if lvl < heading_level]
            else:
                ancestor_path = self._current_heading_path()

            block = DocxParagraphBlock(
                block_index=block_index,
                paragraph_index=self._paragraph_index,
                section_index=self._section_index,
                text=text,
                style_id=style_id,
                style_name=style_name,
                heading_level=heading_level if source != "textbox" else None,
                list_info=list_info,
                source=source,
                heading_path=ancestor_path,
                hyperlinks=extracted.hyperlinks,
                note_refs=extracted.note_refs,
                images=extracted.images,
            )
            self.blocks.append(block)
            if heading_level is not None and source != "textbox" and text:
                self._push_heading(heading_level, block.display_text)

        for txbx in extracted.textboxes:
            self._walk_container(txbx, source="textbox", track_sections=False)

    def _handle_table(self, tbl_el: ET.Element, *, source: Literal["body", "sdt", "textbox"]) -> None:
        rows, cells, header_row_count, has_nested_tables, table_text = parse_table_element(
            tbl_el,
            lambda tc: self._extract_cell_text(tc, self.main_rels),
        )
        if not rows or (not table_text and not any(cell.text for cell in cells)):
            return
        self._block_index += 1
        self._table_index += 1
        self.blocks.append(
            DocxTableBlock(
                block_index=self._block_index,
                table_index=self._table_index,
                section_index=self._section_index,
                text=table_text,
                rows=rows,
                cells=cells,
                header_row_count=header_row_count,
                has_nested_tables=has_nested_tables,
                source=source,
                heading_path=self._current_heading_path(),
            )
        )

    def _extract_cell_text(self, tc_el: ET.Element, rels: dict[str, Relationship]) -> tuple[str, bool]:
        lines: list[str] = []
        has_nested = False

        def walk_cell(container: ET.Element) -> None:
            nonlocal has_nested
            for child in container:
                tag = local_name(child.tag)
                if tag == "p":
                    extracted = self._extract_paragraph(child, rels)
                    para_text = _strip_paragraph_text("".join(extracted.text_parts))
                    if para_text:
                        lines.append(para_text)
                    for txbx in extracted.textboxes:
                        walk_cell(txbx)
                elif tag == "tbl":
                    has_nested = True
                    nested_rows, _, _, _, _ = parse_table_element(child, lambda nested_tc: self._extract_cell_text(nested_tc, rels))
                    for nested_row in nested_rows:
                        rendered = " | ".join(cell.replace("\n", " ").strip() for cell in nested_row if cell.strip())
                        if rendered:
                            lines.append(rendered)
                elif tag == "sdt":
                    content = child.find(qn(W_NS, "sdtContent"))
                    if content is not None:
                        walk_cell(content)
                elif tag in ("ins", "moveTo"):
                    walk_cell(child)

        walk_cell(tc_el)
        return "\n".join(lines), has_nested

    def _extract_paragraph(self, p_el: ET.Element, rels: dict[str, Relationship]) -> _ParagraphExtraction:
        state = _ParagraphExtraction()
        self._walk_inline(p_el, rels, state)
        return state

    def _walk_inline(self, node: ET.Element, rels: dict[str, Relationship], state: _ParagraphExtraction) -> None:
        for child in node:
            tag = local_name(child.tag)
            if tag in SKIP_ELEMENTS:
                continue
            if tag == "AlternateContent" and child.tag == qn(MC_NS, "AlternateContent"):
                choice = child.find(qn(MC_NS, "Choice"))
                branch = choice if choice is not None else child.find(qn(MC_NS, "Fallback"))
                if branch is not None:
                    self._walk_inline(branch, rels, state)
                continue
            if tag == "r":
                self._walk_run(child, rels, state)
            elif tag == "hyperlink":
                before = len(state.text_parts)
                self._walk_inline(child, rels, state)
                link_text = _strip_paragraph_text("".join(state.text_parts[before:]))
                rel_id = child.attrib.get(R_ID)
                anchor = child.attrib.get(W_ANCHOR)
                target = None
                is_external = False
                if rel_id and rel_id in rels:
                    rel = rels[rel_id]
                    target = rel.target
                    is_external = rel.is_external
                elif anchor:
                    target = f"#{anchor}"
                if link_text or target:
                    state.hyperlinks.append(DocxHyperlink(text=link_text, target=target, is_external=is_external))
            elif tag == "sdt":
                content = child.find(qn(W_NS, "sdtContent"))
                if content is not None:
                    self._walk_inline(content, rels, state)
            elif tag in ("ins", "moveTo", "smartTag", "fldSimple", "customXml"):
                self._walk_inline(child, rels, state)
            elif tag == "txbxContent":
                state.textboxes.append(child)
            elif tag in ("drawing", "pict"):
                self._extract_drawing_elements(child, rels, state)

    def _walk_run(self, run_el: ET.Element, rels: dict[str, Relationship], state: _ParagraphExtraction) -> None:
        for child in run_el:
            tag = local_name(child.tag)
            if tag in SKIP_ELEMENTS:
                continue
            if tag == "fldChar":
                fld_type = (child.attrib.get(W_FLD_CHAR_TYPE) or "").lower()
                if fld_type == "begin":
                    state.field_stack.append(True)
                elif fld_type == "separate" and state.field_stack:
                    state.field_stack[-1] = False
                elif fld_type == "end" and state.field_stack:
                    state.field_stack.pop()
                continue
            if state.in_field_instruction:
                continue
            if tag == "t":
                if child.text:
                    state.text_parts.append(child.text)
            elif tag == "tab":
                state.text_parts.append("\t")
            elif tag in ("br", "cr"):
                br_type = (child.attrib.get(W_TYPE) or "").lower()
                if br_type not in ("page", "column"):
                    state.text_parts.append("\n")
            elif tag == "noBreakHyphen":
                state.text_parts.append("-")
            elif tag == "footnoteReference":
                note_id = child.attrib.get(W_ID)
                if note_id and note_id in self.footnote_labels:
                    state.note_refs.append(DocxNoteRef(kind="footnote", note_id=note_id, label=self.footnote_labels[note_id]))
            elif tag == "endnoteReference":
                note_id = child.attrib.get(W_ID)
                if note_id and note_id in self.endnote_labels:
                    state.note_refs.append(DocxNoteRef(kind="endnote", note_id=note_id, label=self.endnote_labels[note_id]))
            elif tag == "AlternateContent" and child.tag == qn(MC_NS, "AlternateContent"):
                choice = child.find(qn(MC_NS, "Choice"))
                branch = choice if choice is not None else child.find(qn(MC_NS, "Fallback"))
                if branch is not None:
                    self._walk_inline(branch, rels, state)
            elif tag in ("drawing", "pict"):
                self._extract_drawing_elements(child, rels, state)

    def _extract_drawing_elements(
        self,
        container: ET.Element,
        rels: dict[str, Relationship],
        state: _ParagraphExtraction,
    ) -> None:
        doc_pr_info: tuple[str | None, str | None] = (None, None)

        def walk_drawing(node: ET.Element) -> None:
            nonlocal doc_pr_info
            tag = local_name(node.tag)
            if node.tag == qn(MC_NS, "AlternateContent"):
                choice = node.find(qn(MC_NS, "Choice"))
                branch = choice if choice is not None else node.find(qn(MC_NS, "Fallback"))
                if branch is not None:
                    walk_drawing(branch)
                return
            if node.tag == qn(WP_NS, "docPr"):
                alt = (node.attrib.get("descr") or node.attrib.get("title") or "").strip() or None
                name = (node.attrib.get("name") or "").strip() or None
                doc_pr_info = (alt, name)
                return
            if tag == "txbxContent":
                state.textboxes.append(node)
                return
            if node.tag == qn(A_NS, "blip"):
                rel_id = node.attrib.get(R_EMBED) or node.attrib.get(R_LINK)
                if rel_id:
                    self._record_image(rel_id, rels, doc_pr_info, state)
                return
            if node.tag == qn(V_NS, "imagedata"):
                rel_id = node.attrib.get(R_ID)
                if rel_id:
                    alt = (node.attrib.get("title") or "").strip() or doc_pr_info[0]
                    self._record_image(rel_id, rels, (alt, doc_pr_info[1]), state)
                return
            for child in node:
                walk_drawing(child)

        walk_drawing(container)

    def _record_image(
        self,
        rel_id: str,
        rels: dict[str, Relationship],
        doc_pr_info: tuple[str | None, str | None],
        state: _ParagraphExtraction,
    ) -> None:
        rel = rels.get(rel_id)
        if rel is None:
            self.warnings.append(f"图片关系 {rel_id} 未找到对应目标")
            return
        media_type = None if rel.is_external else self.package.part_media_type(rel.target)
        alt_text, name = doc_pr_info
        state.images.append(
            DocxImage(
                rel_id=rel_id,
                target=rel.target,
                media_type=media_type,
                alt_text=alt_text,
                name=name,
                is_external=rel.is_external,
            )
        )

    def _load_notes(
        self,
        kind: Literal["footnote", "endnote"],
        rel_suffix: str,
        fallback: str,
    ) -> tuple[list[DocxNote], dict[str, str]]:
        target = self.package.find_target(self.main_rels, rel_suffix, fallback=fallback)
        if not target:
            return [], {}
        root = self.package.read_xml(target, required=False)
        if root is None:
            return [], {}

        note_rels = self.package.relationships(target)
        notes: list[DocxNote] = []
        labels: dict[str, str] = {}
        counter = 0

        for child in root:
            if local_name(child.tag) != kind:
                continue
            note_type = (child.attrib.get(W_TYPE) or "").lower()
            note_id = child.attrib.get(W_ID)
            if not note_id or note_type in SKIP_NOTE_TYPES:
                continue
            try:
                if int(note_id) <= 0:
                    continue
            except ValueError:
                pass
            text = self._extract_flat_part_text(child, note_rels)
            if not text:
                continue
            counter += 1
            label = str(counter)
            labels[note_id] = label
            notes.append(DocxNote(kind=kind, note_id=note_id, label=label, text=text))

        return notes, labels

    def _collect_section_headers_footers(self, sect_pr: ET.Element, section_index: int) -> None:
        for child in sect_pr:
            tag = local_name(child.tag)
            if tag not in ("headerReference", "footerReference"):
                continue
            kind: Literal["header", "footer"] = "header" if tag == "headerReference" else "footer"
            raw_variant = (child.attrib.get(W_TYPE) or "default").lower()
            variant: Literal["default", "first", "even"] = raw_variant if raw_variant in ("default", "first", "even") else "default"
            rel_id = child.attrib.get(R_ID)
            if not rel_id or rel_id not in self.main_rels:
                continue
            key = (kind, section_index, variant)
            if key in self._seen_hf:
                continue
            rel = self.main_rels[rel_id]
            if rel.is_external:
                continue
            part_root = self.package.read_xml(rel.target, required=False)
            if part_root is None:
                self.warnings.append(f"缺少页眉/页脚部件 {rel.target}")
                continue
            part_rels = self.package.relationships(rel.target)
            text = self._extract_flat_part_text(part_root, part_rels)
            if not text:
                continue
            self._seen_hf.add(key)
            entry = DocxHeaderFooter(kind=kind, section_index=section_index, variant=variant, text=text)
            if kind == "header":
                self.headers.append(entry)
            else:
                self.footers.append(entry)

    def _extract_flat_part_text(self, container: ET.Element, rels: dict[str, Relationship]) -> str:
        lines: list[str] = []

        def walk(node: ET.Element) -> None:
            for child in node:
                tag = local_name(child.tag)
                if tag == "p":
                    extracted = self._extract_paragraph(child, rels)
                    para_text = _strip_paragraph_text("".join(extracted.text_parts))
                    if para_text:
                        lines.append(para_text)
                    for txbx in extracted.textboxes:
                        walk(txbx)
                elif tag == "tbl":
                    _, _, _, _, table_text = parse_table_element(child, lambda tc: self._extract_cell_text(tc, rels))
                    if table_text:
                        lines.append(table_text)
                elif tag == "sdt":
                    content = child.find(qn(W_NS, "sdtContent"))
                    if content is not None:
                        walk(content)
                elif tag in ("ins", "moveTo"):
                    walk(child)

        walk(container)
        return "\n".join(lines)


def parse_docx(content: bytes) -> ParsedDocx:
    """解析 DOCX 原件字节流，输出按阅读顺序组织的结构化内容。"""
    with DocxPackage(content) as package:
        return _DocxParser(package).parse()
