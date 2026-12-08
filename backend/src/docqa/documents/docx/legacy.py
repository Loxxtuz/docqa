"""旧版二进制 Word（.doc）无头转换模块，参考 WeKnora 隔离 LibreOffice 用户目录的做法。"""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from docqa.documents.docx.models import DocxParseError, ParsedDocx
from docqa.documents.docx.ocr import ImageOcrEngine
from docqa.documents.docx.package import OLE_MAGIC
from docqa.documents.docx.parser import parse_docx

DEFAULT_CONVERT_TIMEOUT = 120
_slots = BoundedSemaphore(2)
_MACOS_SOFFICE = "/Applications/LibreOffice.app/Contents/MacOS/soffice"


def find_soffice() -> str | None:
    """按环境变量、PATH 和常见安装路径定位 LibreOffice 可执行文件。"""
    configured = os.environ.get("DOCQA_SOFFICE_BIN", "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found
    if Path(_MACOS_SOFFICE).is_file():
        return _MACOS_SOFFICE
    return None


def convert_doc_to_docx(content: bytes, *, timeout: int = DEFAULT_CONVERT_TIMEOUT) -> bytes:
    """调用无头 LibreOffice 将旧版 .doc 转换为 .docx 字节流，转换过程彼此隔离。"""
    if not content or not content.startswith(OLE_MAGIC):
        raise DocxParseError("无法识别旧版 DOC 文件头")
    binary = find_soffice()
    if binary is None:
        raise DocxParseError("未找到 LibreOffice（soffice），无法转换旧版 DOC 文件；请安装 LibreOffice 或设置 DOCQA_SOFFICE_BIN")

    with _slots, TemporaryDirectory(prefix="docqa-doc-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        profile_dir = tmp_path / "profile"
        out_dir = tmp_path / "out"
        profile_dir.mkdir()
        out_dir.mkdir()
        source_path = tmp_path / "input.doc"
        source_path.write_bytes(content)

        command = [
            binary,
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--headless",
            "--nologo",
            "--nodefault",
            "--norestore",
            "--nolockcheck",
            "--convert-to",
            "docx",
            "--outdir",
            str(out_dir),
            str(source_path),
        ]
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocxParseError(f"旧版 DOC 转换超过 {timeout} 秒") from exc
        except OSError as exc:
            raise DocxParseError("无法启动 LibreOffice 转换进程") from exc

        if result.returncode != 0:
            raise DocxParseError("LibreOffice 转换旧版 DOC 失败，原件可能已损坏或受密码保护")

        converted = out_dir / "input.docx"
        if not converted.is_file():
            candidates = sorted(out_dir.glob("*.docx"))
            if not candidates:
                raise DocxParseError("LibreOffice 未输出有效的 DOCX 文件")
            converted = candidates[0]
        payload = converted.read_bytes()
        if not payload:
            raise DocxParseError("LibreOffice 转换输出的 DOCX 内容为空")
        return payload


def parse_word(
    content: bytes,
    *,
    is_legacy_doc: bool = False,
    enable_ocr: bool = True,
    ocr_engine: ImageOcrEngine | None = None,
) -> ParsedDocx:
    """统一解析 .docx 和旧版 .doc 原件。"""
    docx_bytes = convert_doc_to_docx(content) if is_legacy_doc else content
    return parse_docx(docx_bytes, enable_ocr=enable_ocr, ocr_engine=ocr_engine)
