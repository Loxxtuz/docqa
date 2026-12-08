"""DOCX 主解析流程：正文块、修订、域代码、隐藏文本、目录过滤、公式、文本框与脚注。"""

from collections import Counter
from dataclasses import dataclass, field
import re
from typing import Literal
import xml.etree.ElementTree as ET

from docqa.documents.docx.models import (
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
from docqa.documents.docx.ocr import (
    MAX_IMAGE_BYTES,
    MAX_OCR_IMAGES,
    ImageOcrEngine,
    default_ocr_engine,
    is_ocr_candidate,
)
from docqa.documents.docx.omml import M_NS, render_omml
from docqa.documents.docx.package import (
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
from docqa.documents.docx.styles import (
    NumberingCatalog,
    NumberingTracker,
    StyleCatalog,
    infer_heading_level,
    is_caption_style,
    is_toc_style,
)
from docqa.documents.docx.tables import parse_table_element

W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
R_ID = qn(R_NS, "id")
R_EMBED = qn(R_NS, "embed")
R_LINK = qn(R_NS, "link")
W_ID = qn(W_NS, "id")
W_VAL = qn(W_NS, "val")
W_TYPE = qn(W_NS, "type")
W_ANCHOR = qn(W_NS, "anchor")
W_FLD_CHAR_TYPE = qn(W_NS, "fldCharType")
W14_VAL = qn(W14_NS, "val")

SKIP_NOTE_TYPES = {"separator", "continuationseparator", "continuationnotice"}
SKIP_ELEMENTS = {
    "pPr", "rPr", "del", "moveFrom", "delInstrText", "delText",
    "bookmarkStart", "bookmarkEnd", "proofErr",
    "commentRangeStart", "commentRangeEnd", "commentReference",
}
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
TOC_FIELD_PATTERN = re.compile(r"^\s*TOC\b", re.IGNORECASE)
TABLE_CAPTION_PATTERN = re.compile(
    r"^(?:(?:附)?表\s*[〇零一二三四五六七八九十百0-9]+(?:[.．-]\d+)*(?:[\s　：:、]+[^。！？；;!?]+)?|"
    r"Table\s+\d+(?:[.-]\d+)*(?:[\s:.-]+[^\n]+)?|"
    r"[^。！？；;!?]{2,40}(?:课程|学分|安排|统计|评分|对照|汇总|考核|一览|明细)表)$",
    re.IGNORECASE,
)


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


def _is_enabled(element: ET.Element | None) -> bool:
    if element is None:
        return False
    val = (element.attrib.get(W_VAL) or "true").lower()
    return val not in ("0", "false", "off")


def _run_is_hidden(run_el: ET.Element) -> bool:
    rpr = run_el.find(qn(W_NS, "rPr"))
    if rpr is None:
        return False
    return _is_enabled(rpr.find(qn(W_NS, "vanish"))) or _is_enabled(rpr.find(qn(W_NS, "webHidden")))


def _run_visual_props(run_el: ET.Element, default_bold: bool | None, default_size: int | None) -> tuple[bool, int | None]:
    rpr = run_el.find(qn(W_NS, "rPr"))
    bold = default_bold
    size = default_size
    if rpr is not None:
        b_el = rpr.find(qn(W_NS, "b"))
        if b_el is not None:
            bold = _is_enabled(b_el)
        sz_el = rpr.find(qn(W_NS, "sz"))
        if sz_el is not None:
            raw = sz_el.attrib.get(W_VAL)
            if raw and raw.isdigit():
                size = int(raw)
    return bool(bold), size


def _is_toc_sdt(sdt_el: ET.Element) -> bool:
    sdt_pr = sdt_el.find(qn(W_NS, "sdtPr"))
    if sdt_pr is None:
        return False
    doc_part = sdt_pr.find(qn(W_NS, "docPartObj"))
    if doc_part is not None:
        gallery = doc_part.find(qn(W_NS, "docPartGallery"))
        if gallery is not None and (gallery.attrib.get(W_VAL) or "").strip().lower() == "table of contents":
            return True
    alias = sdt_pr.find(qn(W_NS, "alias"))
    if alias is not None and (alias.attrib.get(W_VAL) or "").strip().lower() in ("table of contents", "目录"):
        return True
    return False


def _sdt_checkbox_symbol(sdt_el: ET.Element) -> str | None:
    sdt_pr = sdt_el.find(qn(W_NS, "sdtPr"))
    if sdt_pr is None:
        return None
    checkbox = sdt_pr.find(qn(W14_NS, "checkbox"))
    if checkbox is None:
        return None
    checked = checkbox.find(qn(W14_NS, "checked"))
    is_checked = checked is not None and (checked.attrib.get(W14_VAL) or "0") in ("1", "true")
    return "☑" if is_checked else "☐"


def _legacy_checkbox_symbol(fld_char_el: ET.Element) -> str | None:
    ff_data = fld_char_el.find(qn(W_NS, "ffData"))
    if ff_data is None:
        return None
    checkbox = ff_data.find(qn(W_NS, "checkBox"))
    if checkbox is None:
        return None
    checked = checkbox.find(qn(W_NS, "checked"))
    default = checkbox.find(qn(W_NS, "default"))
    active = _is_enabled(checked) if checked is not None else _is_enabled(default)
    return "☑" if active else "☐"


@dataclass
class _FieldFrame:
    in_instruction: bool = True
    instr_parts: list[str] = field(default_factory=list)
    suppress_result: bool = False


@dataclass
class _ParagraphExtraction:
    text_parts: list[str] = field(default_factory=list)
    hyperlinks: list[DocxHyperlink] = field(default_factory=list)
    note_refs: list[DocxNoteRef] = field(default_factory=list)
    images: list[DocxImage] = field(default_factory=list)
    textboxes: list[ET.Element] = field(default_factory=list)
    field_stack: list[_FieldFrame] = field(default_factory=list)
    bold_chars: int = 0
    visible_chars: int = 0
    size_counts: Counter[int] = field(default_factory=Counter)
    skipped_toc_field: bool = False

    @property
    def in_field_instruction(self) -> bool:
        return bool(self.field_stack and self.field_stack[-1].in_instruction)

    @property
    def suppress_field_result(self) -> bool:
        return any(frame.suppress_result for frame in self.field_stack)

    @property
    def all_bold(self) -> bool:
        return self.visible_chars > 0 and self.bold_chars == self.visible_chars

    @property
    def dominant_font_size(self) -> int | None:
        if not self.size_counts:
            return None
        return self.size_counts.most_common(1)[0][0]


class _DocxParser:
    def __init__(
        self,
        package: DocxPackage,
        *,
        enable_ocr: bool = True,
        ocr_engine: ImageOcrEngine | None = None,
    ):
        self.package = package
        self.enable_ocr = enable_ocr
        self._ocr_engine = ocr_engine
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
        self.skipped_toc_count = 0
        self._seen_hf: set[tuple[str, int, str]] = set()
        self._body_font_size: int | None = self.styles.default_font_size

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

        self._body_font_size = self._estimate_body_font_size(body)
        self._walk_container(body, source="body", track_sections=True)
        if self.enable_ocr and self.all_images:
            self._run_image_ocr()

        return ParsedDocx(
            parser_version=DOCX_PARSER_VERSION,
            metadata=self.package.read_metadata(),
            blocks=self.blocks,
            headers=self.headers,
            footers=self.footers,
            footnotes=self.footnotes,
            endnotes=self.endnotes,
            images=self.all_images,
            skipped_toc_count=self.skipped_toc_count,
            warnings=self.warnings,
        )

    def _estimate_body_font_size(self, body: ET.Element) -> int:
        """按正文字符加权统计文档基础字号（单位半磅），用于区分大字号标题。"""
        counts: Counter[int] = Counter()
        for child in body:
            if local_name(child.tag) != "p":
                continue
            ppr = child.find(qn(W_NS, "pPr"))
            _, _, heading_level, _, _, _, _, style_size = self.styles.paragraph_props(ppr)
            if heading_level is not None:
                continue
            for run in child.findall(qn(W_NS, "r")):
                if _run_is_hidden(run):
                    continue
                _, size = _run_visual_props(run, None, style_size)
                if size is None:
                    continue
                chars = sum(len((t.text or "").strip()) for t in run.findall(qn(W_NS, "t")))
                if chars:
                    counts[size] += chars
        if counts:
            return counts.most_common(1)[0][0]
        return self.styles.default_font_size or 21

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
                if _is_toc_sdt(child):
                    self.skipped_toc_count += 1
                    continue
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
        style_id, style_name, heading_level, heading_source, num_id, ilvl, style_bold, style_size = self.styles.paragraph_props(ppr)
        if is_toc_style(style_id, style_name):
            self.skipped_toc_count += 1
            return

        extracted = self._extract_paragraph(p_el, self.main_rels, default_bold=style_bold, default_size=style_size)
        if extracted.skipped_toc_field:
            self.skipped_toc_count += 1
        text = _strip_paragraph_text("".join(extracted.text_parts))

        list_info = None
        if text or extracted.images:
            list_info = self.numbering.next_info(num_id, ilvl)

        if text or extracted.images:
            effective_level: int | None = heading_level if source != "textbox" else None
            effective_source: Literal["outline", "style", "heuristic"] | None = heading_source if effective_level is not None else None

            # 未设置内置标题样式或大纲级别时，针对正文和内容控件启用中文字段与视觉标题推断。
            if effective_level is None and source != "textbox" and text and not is_caption_style(style_id, style_name):
                inferred = infer_heading_level(
                    text,
                    is_bold=extracted.all_bold,
                    font_size=extracted.dominant_font_size,
                    body_font_size=self._body_font_size,
                    has_list_info=list_info is not None,
                )
                if inferred is not None and not TABLE_CAPTION_PATTERN.match(text):
                    effective_level = inferred
                    effective_source = "heuristic"

            self._block_index += 1
            self._paragraph_index += 1
            block_index = self._block_index

            for image in extracted.images:
                image.block_index = block_index
                self.all_images.append(image)

            if effective_level is not None:
                ancestor_path = [title for lvl, title in self._heading_stack if lvl < effective_level]
            else:
                ancestor_path = self._current_heading_path()

            block = DocxParagraphBlock(
                block_index=block_index,
                paragraph_index=self._paragraph_index,
                section_index=self._section_index,
                text=text,
                style_id=style_id,
                style_name=style_name,
                heading_level=effective_level,
                heading_source=effective_source,
                list_info=list_info,
                source=source,
                heading_path=ancestor_path,
                hyperlinks=extracted.hyperlinks,
                note_refs=extracted.note_refs,
                images=extracted.images,
            )
            self.blocks.append(block)
            if effective_level is not None and text:
                self._push_heading(effective_level, block.display_text)

        for txbx in extracted.textboxes:
            self._walk_container(txbx, source="textbox", track_sections=False)

    def _find_preceding_table_caption(self, source: Literal["body", "sdt", "textbox"]) -> tuple[str | None, int | None]:
        if not self.blocks:
            return None, None
        prev = self.blocks[-1]
        if prev.kind != "paragraph" or prev.section_index != self._section_index or prev.source != source:
            return None, None
        candidate = prev.display_text.strip()
        if not candidate or len(candidate) > 80 or "\n" in candidate:
            return None, None
        if is_caption_style(prev.style_id, prev.style_name) or TABLE_CAPTION_PATTERN.match(candidate):
            return candidate, prev.block_index
        return None, None

    def _handle_table(self, tbl_el: ET.Element, *, source: Literal["body", "sdt", "textbox"]) -> None:
        parsed_table = parse_table_element(
            tbl_el,
            lambda tc: self._extract_cell_text(tc, self.main_rels),
        )
        if not parsed_table.rows or (not parsed_table.table_text and not any(cell.text for cell in parsed_table.cells) and not parsed_table.images):
            return
        caption, caption_block_index = self._find_preceding_table_caption(source)
        self._block_index += 1
        self._table_index += 1
        block_index = self._block_index

        for image in parsed_table.images:
            image.block_index = block_index
            self.all_images.append(image)

        self.blocks.append(
            DocxTableBlock(
                block_index=block_index,
                table_index=self._table_index,
                section_index=self._section_index,
                text=parsed_table.table_text,
                rows=parsed_table.rows,
                filled_rows=parsed_table.filled_rows,
                cells=parsed_table.cells,
                header_row_count=parsed_table.header_row_count,
                header_inferred=parsed_table.header_inferred,
                caption=caption,
                caption_block_index=caption_block_index,
                has_nested_tables=parsed_table.has_nested_tables,
                source=source,
                heading_path=self._current_heading_path(),
                images=parsed_table.images,
            )
        )

    def _extract_cell_text(self, tc_el: ET.Element, rels: dict[str, Relationship]) -> tuple[str, bool, list[DocxImage]]:
        lines: list[str] = []
        cell_images: list[DocxImage] = []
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
                    if extracted.images:
                        cell_images.extend(extracted.images)
                    for txbx in extracted.textboxes:
                        walk_cell(txbx)
                elif tag == "tbl":
                    has_nested = True
                    nested = parse_table_element(child, lambda nested_tc: self._extract_cell_text(nested_tc, rels))
                    if nested.images:
                        cell_images.extend(nested.images)
                    for nested_row in nested.rows:
                        rendered = " | ".join(cell.replace("\n", " ").strip() for cell in nested_row if cell.strip())
                        if rendered:
                            lines.append(rendered)
                elif tag == "sdt":
                    symbol = _sdt_checkbox_symbol(child)
                    if symbol is not None:
                        lines.append(symbol)
                        continue
                    content = child.find(qn(W_NS, "sdtContent"))
                    if content is not None:
                        walk_cell(content)
                elif tag in ("ins", "moveTo"):
                    walk_cell(child)

        walk_cell(tc_el)
        return "\n".join(lines), has_nested, cell_images

    def _extract_paragraph(
        self,
        p_el: ET.Element,
        rels: dict[str, Relationship],
        *,
        default_bold: bool | None = None,
        default_size: int | None = None,
    ) -> _ParagraphExtraction:
        state = _ParagraphExtraction()
        self._walk_inline(p_el, rels, state, default_bold=default_bold, default_size=default_size)
        return state

    def _walk_inline(
        self,
        node: ET.Element,
        rels: dict[str, Relationship],
        state: _ParagraphExtraction,
        *,
        default_bold: bool | None = None,
        default_size: int | None = None,
    ) -> None:
        for child in node:
            tag = local_name(child.tag)
            if tag in SKIP_ELEMENTS:
                continue
            if child.tag in (qn(M_NS, "oMath"), qn(M_NS, "oMathPara")):
                if not state.in_field_instruction and not state.suppress_field_result:
                    formula = render_omml(child)
                    if formula:
                        state.text_parts.append(formula)
                        state.visible_chars += sum(1 for ch in formula if not ch.isspace())
                continue
            if tag == "AlternateContent" and child.tag == qn(MC_NS, "AlternateContent"):
                choice = child.find(qn(MC_NS, "Choice"))
                branch = choice if choice is not None else child.find(qn(MC_NS, "Fallback"))
                if branch is not None:
                    self._walk_inline(branch, rels, state, default_bold=default_bold, default_size=default_size)
                continue
            if tag == "r":
                self._walk_run(child, rels, state, default_bold=default_bold, default_size=default_size)
            elif tag == "hyperlink":
                before = len(state.text_parts)
                self._walk_inline(child, rels, state, default_bold=default_bold, default_size=default_size)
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
                if (link_text or target) and not state.suppress_field_result:
                    state.hyperlinks.append(DocxHyperlink(text=link_text, target=target, is_external=is_external))
            elif tag == "sdt":
                symbol = _sdt_checkbox_symbol(child)
                if symbol is not None:
                    if not state.in_field_instruction and not state.suppress_field_result:
                        state.text_parts.append(symbol)
                    continue
                content = child.find(qn(W_NS, "sdtContent"))
                if content is not None:
                    self._walk_inline(content, rels, state, default_bold=default_bold, default_size=default_size)
            elif tag == "fldSimple":
                instr = child.attrib.get(qn(W_NS, "instr")) or ""
                if TOC_FIELD_PATTERN.match(instr):
                    state.skipped_toc_field = True
                    continue
                self._walk_inline(child, rels, state, default_bold=default_bold, default_size=default_size)
            elif tag in ("ins", "moveTo", "smartTag", "customXml"):
                self._walk_inline(child, rels, state, default_bold=default_bold, default_size=default_size)
            elif tag == "txbxContent":
                state.textboxes.append(child)
            elif tag in ("drawing", "pict"):
                self._extract_drawing_elements(child, rels, state)

    def _walk_run(
        self,
        run_el: ET.Element,
        rels: dict[str, Relationship],
        state: _ParagraphExtraction,
        *,
        default_bold: bool | None = None,
        default_size: int | None = None,
    ) -> None:
        if _run_is_hidden(run_el):
            return
        is_bold, font_size = _run_visual_props(run_el, default_bold, default_size)
        for child in run_el:
            tag = local_name(child.tag)
            if tag in SKIP_ELEMENTS:
                continue
            if tag == "fldChar":
                fld_type = (child.attrib.get(W_FLD_CHAR_TYPE) or "").lower()
                if fld_type == "begin":
                    checkbox = _legacy_checkbox_symbol(child)
                    if checkbox is not None and not state.suppress_field_result:
                        state.text_parts.append(checkbox)
                    state.field_stack.append(_FieldFrame())
                elif fld_type == "separate" and state.field_stack:
                    frame = state.field_stack[-1]
                    frame.in_instruction = False
                    if TOC_FIELD_PATTERN.match("".join(frame.instr_parts)):
                        frame.suppress_result = True
                        state.skipped_toc_field = True
                elif fld_type == "end" and state.field_stack:
                    state.field_stack.pop()
                continue
            if tag == "instrText":
                if state.field_stack and child.text:
                    state.field_stack[-1].instr_parts.append(child.text)
                continue
            if state.in_field_instruction or state.suppress_field_result:
                continue
            if tag == "t":
                if child.text:
                    state.text_parts.append(child.text)
                    non_ws = sum(1 for ch in child.text if not ch.isspace())
                    if non_ws:
                        state.visible_chars += non_ws
                        if is_bold:
                            state.bold_chars += non_ws
                        if font_size is not None:
                            state.size_counts[font_size] += non_ws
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
                    self._walk_inline(branch, rels, state, default_bold=default_bold, default_size=default_size)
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

    def _run_image_ocr(self) -> None:
        """对内嵌位图截图去重执行本地 OCR，将识别文字挂载到对应图片对象。"""
        cache: dict[str, str | None] = {}
        processed = 0
        engine: ImageOcrEngine | None = self._ocr_engine
        limit_warned = False

        for image in self.all_images:
            if image.is_external or not is_ocr_candidate(image.target, image.media_type):
                continue
            key = image.target.lower()
            if key in cache:
                image.ocr_text = cache[key]
                continue
            if processed >= MAX_OCR_IMAGES:
                if not limit_warned:
                    self.warnings.append(f"DOCX 内嵌图片超过单文档 OCR 上限（{MAX_OCR_IMAGES}），已跳过其余图片")
                    limit_warned = True
                continue
            raw = self.package.read_binary(image.target, max_bytes=MAX_IMAGE_BYTES)
            if not raw:
                cache[key] = None
                continue
            processed += 1
            if engine is None:
                engine = default_ocr_engine()
            try:
                recognized = _strip_paragraph_text(engine.recognize(raw))
            except Exception:
                self.warnings.append(f"图片 {image.target} OCR 识别失败，已跳过")
                cache[key] = None
                continue
            value = recognized or None
            cache[key] = value
            image.ocr_text = value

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
                    nested = parse_table_element(child, lambda tc: self._extract_cell_text(tc, rels))
                    if nested.table_text:
                        lines.append(nested.table_text)
                elif tag == "sdt":
                    content = child.find(qn(W_NS, "sdtContent"))
                    if content is not None:
                        walk(content)
                elif tag in ("ins", "moveTo"):
                    walk(child)

        walk(container)
        return "\n".join(lines)


def parse_docx(
    content: bytes,
    *,
    enable_ocr: bool = True,
    ocr_engine: ImageOcrEngine | None = None,
) -> ParsedDocx:
    """解析 DOCX 原件字节流，输出按阅读顺序组织的结构化内容（含可选内嵌图片 OCR）。"""
    with DocxPackage(content) as package:
        return _DocxParser(package, enable_ocr=enable_ocr, ocr_engine=ocr_engine).parse()
