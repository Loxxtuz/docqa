"""PDF 解析进程的入口与页面数据格式。"""

from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
from typing import Literal

from pydantic import BaseModel, TypeAdapter

PARSER_VERSION = 2
_slots = BoundedSemaphore(2)


class PdfParseError(Exception):
    pass


class PageBlock(BaseModel):
    kind: Literal["text", "ocr", "table"]
    text: str
    bbox: tuple[float, float, float, float]
    rows: list[list[str]] | None = None
    role: Literal["header", "footer"] | None = None
    confidence: float | None = None


class ParsedPage(BaseModel):
    text: str
    blocks: list[PageBlock]


page_list = TypeAdapter(list[ParsedPage])


def extract_pages(content: bytes) -> list[ParsedPage]:
    # PyMuPDF 不支持多线程调用。每个解析进程独占文档和 OCR 模型。
    with _slots:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "docqa.documents.parsers.pdf_worker"],
                cwd=Path(__file__).resolve().parents[3], input=content,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=180,
            )
        except subprocess.TimeoutExpired as exc:
            raise PdfParseError("PDF 解析超过 180 秒") from exc
        except OSError as exc:
            raise PdfParseError("无法启动 PDF 解析进程") from exc
    if result.returncode == 2:
        raise PdfParseError(result.stdout.decode("utf-8").strip())
    if result.returncode:
        raise PdfParseError("PDF 解析进程异常退出")
    try:
        return page_list.validate_json(result.stdout)
    except ValueError as exc:
        raise PdfParseError("PDF 解析进程未返回有效的页面数据") from exc
