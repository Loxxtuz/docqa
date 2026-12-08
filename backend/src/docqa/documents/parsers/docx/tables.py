"""解析 OOXML 表格、合并单元格传播、表头推断与单元格内嵌表格/图片。"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET

from docqa.documents.parsers.docx.models import DocxImage, DocxTableCell
from docqa.documents.parsers.docx.package import W_NS, local_name, qn

W_VAL = qn(W_NS, "val")
PURE_DATA_CELL = re.compile(r"^[\d\s.,:%/+-]+$")


@dataclass(frozen=True)
class ParsedTableResult:
    rows: list[list[str]]
    filled_rows: list[list[str]]
    cells: list[DocxTableCell]
    header_row_count: int
    header_inferred: bool
    has_nested_tables: bool
    table_text: str
    images: list[DocxImage]


def _positive_int(element: ET.Element | None, default: int = 1) -> int:
    if element is None:
        return default
    raw = element.attrib.get(W_VAL)
    if raw is None:
        return default
    try:
        value = int(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def _is_enabled(element: ET.Element | None) -> bool:
    if element is None:
        return False
    val = (element.attrib.get(W_VAL) or "true").lower()
    return val not in ("0", "false", "off")


def _iter_rows(container: ET.Element) -> Iterator[ET.Element]:
    for child in container:
        tag = local_name(child.tag)
        if tag == "tr":
            yield child
        elif tag == "sdt":
            content = child.find(qn(W_NS, "sdtContent"))
            if content is not None:
                yield from _iter_rows(content)


def _iter_cells(row: ET.Element) -> Iterator[ET.Element]:
    for child in row:
        tag = local_name(child.tag)
        if tag == "tc":
            yield child
        elif tag == "sdt":
            content = child.find(qn(W_NS, "sdtContent"))
            if content is not None:
                yield from _iter_cells(content)


def _looks_like_column_header(row: list[str]) -> bool:
    first = [cell.strip() for cell in row]
    non_empty = [cell for cell in first if cell]
    if len(non_empty) < 2:
        return False
    if any(len(cell) > 48 or "\n" in cell for cell in non_empty):
        return False
    text_like = sum(1 for cell in non_empty if any(ch.isalpha() for ch in cell) and not PURE_DATA_CELL.match(cell))
    return text_like == len(non_empty)


def _infer_header_row_count(rows: list[list[str]], cells: list[DocxTableCell], max_cols: int) -> int:
    """在未显式设置 w:tblHeader 时，推断单行表头或通栏表题加列名双行表头。"""
    if len(rows) < 2:
        return 0
    if _looks_like_column_header(rows[0]):
        return 1
    if len(rows) >= 3 and max_cols >= 2:
        row1_cells = [c for c in cells if c.row_index == 1]
        if len(row1_cells) == 1 and row1_cells[0].col_span == max_cols and 0 < len(row1_cells[0].text.strip()) <= 64:
            if _looks_like_column_header(rows[1]):
                return 2
    return 0


def _build_filled_rows(rows: list[list[str]], cells: list[DocxTableCell], header_row_count: int, max_cols: int) -> list[list[str]]:
    """构造逻辑填充网格：向下传播纵向合并单元格，并在分组表头内横向传播列分组名称。"""
    filled = [list(row) for row in rows]
    for cell in cells:
        if not cell.text:
            continue
        r0 = cell.row_index - 1
        c0 = cell.col_index - 1
        # 纵向合并单元格向下填充，确保分片每一数据行都能保留所属类别或模块名。
        if cell.row_span > 1:
            for r in range(r0 + 1, min(r0 + cell.row_span, len(filled))):
                if not filled[r][c0]:
                    filled[r][c0] = cell.text
        # 多级分组表头横向填充，跳过整行通栏标题，避免无意义重复。
        if 1 < cell.col_span < max_cols and cell.row_index <= header_row_count:
            for c in range(c0 + 1, min(c0 + cell.col_span, max_cols)):
                if not filled[r0][c]:
                    filled[r0][c] = cell.text
    return filled


def parse_table_element(
    tbl_el: ET.Element,
    extract_cell: Callable[[ET.Element], tuple[str, bool, list[DocxImage]]],
) -> ParsedTableResult:
    """将 <w:tbl> 展开为原始二维网格、逻辑填充网格和主单元格跨度列表。"""
    raw_rows: list[list[str]] = []
    cells: list[DocxTableCell] = []
    table_images: list[DocxImage] = []
    active_vmerge: dict[int, DocxTableCell] = {}
    header_row_count = 0
    in_header_prefix = True
    has_nested_tables = False
    max_cols = 0

    for row_number, tr_el in enumerate(_iter_rows(tbl_el), 1):
        tr_pr = tr_el.find(qn(W_NS, "trPr"))
        is_header = tr_pr is not None and _is_enabled(tr_pr.find(qn(W_NS, "tblHeader")))
        if in_header_prefix and is_header:
            header_row_count += 1
        else:
            in_header_prefix = False

        grid_before = 0
        if tr_pr is not None:
            before_el = tr_pr.find(qn(W_NS, "gridBefore"))
            if before_el is not None:
                grid_before = max(0, _positive_int(before_el, default=0))

        row_values: list[str] = [""] * grid_before
        col_index = grid_before + 1
        incremented_origins: set[int] = set()

        for tc_el in _iter_cells(tr_el):
            tc_pr = tc_el.find(qn(W_NS, "tcPr"))
            col_span = _positive_int(tc_pr.find(qn(W_NS, "gridSpan")) if tc_pr is not None else None, default=1)
            vmerge_el = tc_pr.find(qn(W_NS, "vMerge")) if tc_pr is not None else None
            cell_text, nested, cell_images = extract_cell(tc_el)
            if nested:
                has_nested_tables = True
            if cell_images:
                table_images.extend(cell_images)

            if vmerge_el is not None:
                vmerge_val = (vmerge_el.attrib.get(W_VAL) or "continue").lower()
            else:
                vmerge_val = None

            if vmerge_val == "continue":
                origin = active_vmerge.get(col_index)
                if origin is not None and id(origin) not in incremented_origins:
                    origin.row_span += 1
                    incremented_origins.add(id(origin))
                    if cell_text:
                        origin.text = f"{origin.text}\n{cell_text}" if origin.text else cell_text
                        raw_rows[origin.row_index - 1][origin.col_index - 1] = origin.text
                row_values.extend([""] * col_span)
            else:
                cell = DocxTableCell(
                    row_index=row_number,
                    col_index=col_index,
                    text=cell_text,
                    row_span=1,
                    col_span=col_span,
                )
                cells.append(cell)
                if vmerge_val == "restart":
                    for offset in range(col_span):
                        active_vmerge[col_index + offset] = cell
                else:
                    for offset in range(col_span):
                        active_vmerge.pop(col_index + offset, None)
                row_values.append(cell_text)
                if col_span > 1:
                    row_values.extend([""] * (col_span - 1))

            col_index += col_span

        for col in [c for c in active_vmerge if c >= col_index]:
            active_vmerge.pop(col, None)

        max_cols = max(max_cols, len(row_values))
        raw_rows.append(row_values)

    rows = [row + [""] * (max_cols - len(row)) for row in raw_rows]
    header_inferred = False
    if header_row_count == 0:
        inferred = _infer_header_row_count(rows, cells, max_cols)
        if inferred > 0:
            header_row_count = inferred
            header_inferred = True

    filled_rows = _build_filled_rows(rows, cells, header_row_count, max_cols)
    text_lines = ["\t".join(cell.replace("\n", " ") for cell in row) for row in rows if any(cell.strip() for cell in row)]
    table_text = "\n".join(text_lines)
    return ParsedTableResult(
        rows=rows,
        filled_rows=filled_rows,
        cells=cells,
        header_row_count=header_row_count,
        header_inferred=header_inferred,
        has_nested_tables=has_nested_tables,
        table_text=table_text,
        images=table_images,
    )
