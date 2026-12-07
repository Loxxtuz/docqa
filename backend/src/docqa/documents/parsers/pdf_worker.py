"""在单独进程中提取原生文字、表格和图片文字。"""

from collections import Counter
from contextlib import redirect_stdout
from functools import cache
import re
import sys

import pymupdf as fitz

from docqa.documents.parsers.pdf import PageBlock, ParsedPage, PdfParseError, page_list


def clean(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8").strip()


def relative_box(rect: fitz.Rect, page: fitz.Page) -> tuple[float, float, float, float]:
    rect = rect & page.rect
    return (rect.x0 / page.rect.width, rect.y0 / page.rect.height,
            rect.x1 / page.rect.width, rect.y1 / page.rect.height)


def covered(rect: fitz.Rect, boxes: list[fitz.Rect]) -> bool:
    return any((rect & box).get_area() >= 0.55 * rect.get_area() for box in boxes)


@cache
def ocr_engine():
    import onnxruntime
    from rapidocr_onnxruntime import RapidOCR

    onnxruntime.disable_telemetry_events()
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def recognize(page: fitz.Page, region: fitz.Rect, occupied: list[fitz.Rect]) -> list[PageBlock]:
    # 只渲染需要识别的区域，按最长边限制内存。pix.x/y 含裁剪后的像素偏移。
    scale = min(3.0, 2200 / max(region.width, region.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, colorspace=fitz.csRGB, alpha=False)
    lines, _ = ocr_engine()(pix.tobytes("png"))
    blocks = []
    for corners, value, confidence in lines or ():
        xs, ys = zip(*corners)
        rect = fitz.Rect((pix.x + min(xs)) / scale, (pix.y + min(ys)) / scale,
                         (pix.x + max(xs)) / scale, (pix.y + max(ys)) / scale) & region
        text = clean(value)
        if text and not rect.is_empty and not covered(rect, occupied):
            blocks.append(PageBlock(kind="ocr", text=text, bbox=relative_box(rect, page),
                                    confidence=round(float(confidence), 4)))
            occupied.append(rect)
    return blocks


def reading_order(blocks: list[PageBlock]) -> list[PageBlock]:
    ordered = sorted(blocks, key=lambda block: (block.bbox[1], block.bbox[0]))
    result = []
    band = []

    def finish_band():
        left = [block for block in band if block.bbox[2] <= 0.49]
        right = [block for block in band if block.bbox[0] >= 0.51]
        # 至少两行在另一栏有同高的文字，减少把缩进段落识别成双栏的情况。
        paired_rows = 0
        if len(left) >= 2 and len(right) >= 2:
            for a in left:
                if any(a.bbox[1] < b.bbox[3] and b.bbox[1] < a.bbox[3] for b in right):
                    paired_rows += 1
                    if paired_rows == 2:
                        break
        result.extend(left + right if paired_rows == 2 else band)
        band.clear()

    for block in ordered:
        if block.bbox[2] > 0.49 and block.bbox[0] < 0.51:
            finish_band()
            result.append(block)
        else:
            band.append(block)
    finish_band()
    return result


def has_grid(paths: list) -> bool:
    xs, ys = set(), set()
    for path in paths:
        for item in path["items"]:
            if item[0] == "re":
                rect = item[1]
                xs.update((round(rect.x0), round(rect.x1)))
                ys.update((round(rect.y0), round(rect.y1)))
            elif item[0] == "l":
                a, b = item[1:3]
                if abs(a.x - b.x) < 1 and abs(a.y - b.y) >= 6:
                    xs.add(round(a.x))
                if abs(a.y - b.y) < 1 and abs(a.x - b.x) >= 6:
                    ys.add(round(a.y))
            if len(xs) >= 3 and len(ys) >= 3:
                return True
    return False


def extract_tables(page: fitz.Page, drawings: list) -> list[tuple[fitz.Rect, list[list[str]]]]:
    # 表格线与文字的坐标都取自未旋转的页面，匹配完单元格后再转成预览坐标。
    angle = page.rotation
    if angle:
        page.set_rotation(0)
    try:
        tables = []
        for table in page.find_tables(paths=drawings, strategy="lines_strict", use_layout=False).tables:
            rows = [[clean(cell or "") for cell in row] for row in table.extract()]
            if table.row_count >= 2 and table.col_count >= 2 and any(any(row) for row in rows):
                tables.append((fitz.Rect(table.bbox), rows))
        return tables
    except (RuntimeError, ValueError, IndexError):
        # 表格结构无法恢复时，保留后续按行提取的原生正文。
        return []
    finally:
        if angle:
            page.set_rotation(angle)


def extract_page(page: fitz.Page) -> list[PageBlock]:
    rotation = page.rotation_matrix
    bounds = page.rect
    blocks = []
    occupied = []
    drawings = page.get_drawings()
    tables = extract_tables(page, drawings) if has_grid(drawings) else []
    for table_rect, rows in tables:
        rect = (table_rect * rotation) & bounds
        if not rect.is_empty:
            text = "\n".join("\t".join(row) for row in rows)
            blocks.append(PageBlock(kind="table", text=text, rows=rows, bbox=relative_box(rect, page)))
            occupied.append(rect)

    table_boxes = occupied.copy()
    regions = []
    for paragraph in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]:
        for line in paragraph.get("lines", []):
            rect = (fitz.Rect(line["bbox"]) * rotation) & bounds
            text = clean("".join(span["text"] for span in line["spans"]))
            if not text or rect.is_empty or covered(rect, table_boxes):
                continue
            if text.count("\ufffd") > len(text) / 3:
                regions.append(rect)
                continue
            blocks.append(PageBlock(kind="text", text=text, bbox=relative_box(rect, page)))
            occupied.append(rect)

    for image in page.get_image_info():
        rect = (fitz.Rect(image["bbox"]) * rotation) & bounds
        if rect.width >= 12 and rect.height >= 6:
            regions.append(rect)
    if (not blocks and drawings) or len(regions) > 12:
        regions = [bounds]
    # 大图先处理，避免扫描底图和嵌套小图发生重复识别。
    rendered = []
    for region in sorted(regions, key=lambda rect: rect.get_area(), reverse=True):
        if any(region in earlier for earlier in rendered):
            continue
        blocks.extend(recognize(page, region, occupied))
        rendered.append(region)
    return reading_order(blocks)


def margin_key(block: PageBlock):
    if block.kind != "text":
        return None
    if block.bbox[3] < 0.08:
        return ("header", block.text)
    if block.bbox[1] > 0.92:
        # 仅把单独的页号归一化，保留金额、日期等正文中的数字。
        text = re.sub(r"^(?:第\s*)?\d+(?:\s*页)?$", "#", block.text)
        return ("footer", text)
    return None


def parse_document(content: bytes) -> list[ParsedPage]:
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise PdfParseError("无法读取 PDF 文件结构") from exc
    with doc:
        if doc.needs_pass or (doc.metadata or {}).get("encryption"):
            raise PdfParseError("PDF 已加密，请上传解除加密后的文件")
        if not len(doc):
            raise PdfParseError("PDF 没有页面")
        pages = []
        counts = Counter()
        for index in range(len(doc)):
            try:
                blocks = extract_page(doc[index])
            except Exception as exc:
                raise PdfParseError(f"无法提取 PDF 第 {index + 1} 页") from exc
            pages.append(blocks)
            counts.update({key for b in blocks if (key := margin_key(b)) is not None})

    result = []
    for blocks in pages:
        for block in blocks:
            key = margin_key(block)
            if key and counts[key] >= 3 and counts[key] * 2 > len(pages):
                block.role = key[0]
        body = [block.text for block in blocks if block.role is None]
        result.append(ParsedPage(text="\n".join(body or [b.text for b in blocks]), blocks=blocks))
    return result


if __name__ == "__main__":
    try:
        with redirect_stdout(sys.stderr):
            pages = parse_document(sys.stdin.buffer.read())
    except PdfParseError as error:
        sys.stdout.buffer.write(str(error).encode("utf-8"))
        sys.exit(2)
    sys.stdout.buffer.write(page_list.dump_json(pages, exclude_none=True))
