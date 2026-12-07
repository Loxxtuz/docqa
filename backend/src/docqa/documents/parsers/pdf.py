"""读取 PDF 文字层，列表顺序对应从 1 开始的物理页码。"""

from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import DependencyError, FileNotDecryptedError


class PdfParseError(Exception):
    pass


def extract_pages(content: bytes) -> list[str]:
    pages = []
    page_number = None
    try:
        with PdfReader(BytesIO(content)) as reader:
            if reader.is_encrypted:
                raise PdfParseError("PDF 已加密，请上传解除加密后的文件")
            for page_number in range(1, len(reader.pages) + 1):
                text = reader.pages[page_number - 1].extract_text()
                text = text.replace("\r\n", "\n").replace("\r", "\n")
                # PostgreSQL text 只能保存有效 Unicode，且不能包含空字符。
                text = text.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8")
                pages.append(text.strip())
    except PdfParseError:
        raise
    except (DependencyError, FileNotDecryptedError) as exc:
        raise PdfParseError("无法解密 PDF，请上传解除加密后的文件") from exc
    except Exception as exc:
        # 损坏的对象、字体或内容流也可能使第三方解析器抛出普通 Python 异常。
        detail = "无法读取 PDF 文件结构" if page_number is None else f"无法提取 PDF 第 {page_number} 页"
        raise PdfParseError(detail) from exc
    if not pages:
        raise PdfParseError("PDF 没有页面")
    return pages
