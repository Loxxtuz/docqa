"""DOCX 内嵌图片 OCR 引擎封装，复用 RapidOCR 并按尺寸过滤装饰图标。"""

from functools import lru_cache
from io import BytesIO
import posixpath
from threading import BoundedSemaphore
from typing import Protocol

from PIL import Image, UnidentifiedImageError

RASTER_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/bmp",
    "image/webp",
    "image/tiff",
}
RASTER_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".tif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_OCR_IMAGES = 32
MIN_IMAGE_WIDTH = 48
MIN_IMAGE_HEIGHT = 20
MAX_IMAGE_SIDE = 2200
MIN_CONFIDENCE = 0.45


class ImageOcrEngine(Protocol):
    """图片文字识别协议，便于在单测中注入轻量替身。"""

    def recognize(self, image_bytes: bytes) -> str: ...


def is_ocr_candidate(target: str, media_type: str | None) -> bool:
    """判断图片是否为可识别的位图格式（跳过矢量图与未知格式）。"""
    if media_type and media_type.lower().split(";", 1)[0].strip() in RASTER_IMAGE_TYPES:
        return True
    _, ext = posixpath.splitext(target.lower())
    return ext in RASTER_EXTENSIONS


def prepare_image_for_ocr(image_bytes: bytes) -> bytes | None:
    """校验图片尺寸、将透明底合成为白底并按最长边限幅，跳过极小装饰图标。"""
    if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(BytesIO(image_bytes)) as img:
            width, height = img.size
            if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
                return None
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.getchannel("A"))
                working = canvas
            elif img.mode != "RGB":
                working = img.convert("RGB")
            else:
                working = img.copy()
    except (UnidentifiedImageError, OSError, ValueError):
        return None

    longest = max(working.size)
    if longest > MAX_IMAGE_SIDE:
        scale = MAX_IMAGE_SIDE / longest
        working = working.resize(
            (max(1, int(working.width * scale)), max(1, int(working.height * scale))),
            Image.Resampling.LANCZOS,
        )

    out = BytesIO()
    working.save(out, format="PNG")
    return out.getvalue()


class RapidOcrImageEngine:
    """基于本地 RapidOCR（ONNX Runtime）的延迟加载位图识别器。"""

    def __init__(self):
        self._slots = BoundedSemaphore(2)
        self._engine = None

    def _get_engine(self):
        if self._engine is None:
            import onnxruntime
            from rapidocr_onnxruntime import RapidOCR

            onnxruntime.disable_telemetry_events()
            self._engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        return self._engine

    def recognize(self, image_bytes: bytes) -> str:
        prepared = prepare_image_for_ocr(image_bytes)
        if prepared is None:
            return ""
        with self._slots:
            lines, _ = self._get_engine()(prepared)
        texts: list[str] = []
        for _corners, value, confidence in lines or ():
            if confidence is not None and float(confidence) < MIN_CONFIDENCE:
                continue
            cleaned = (value or "").replace("\x00", "").strip()
            if cleaned:
                texts.append(cleaned)
        return "\n".join(texts)


@lru_cache(maxsize=1)
def default_ocr_engine() -> RapidOcrImageEngine:
    return RapidOcrImageEngine()
