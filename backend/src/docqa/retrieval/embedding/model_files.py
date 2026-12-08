from hashlib import file_digest
from pathlib import Path

from docqa.infrastructure.settings import PROJECT_ROOT, get_settings

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
FILES = (
    ("onnx/model_quantized.onnx", "model.onnx", "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    ("tokenizer.json", "tokenizer.json", "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
)


def model_directory() -> Path:
    return PROJECT_ROOT / get_settings().embedding.local_model_dir


def matches(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest() == digest
