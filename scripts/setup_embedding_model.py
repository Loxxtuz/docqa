"""下载并校验供本地 ONNX 推理使用的固定版本 BGE 模型。"""

from hashlib import file_digest
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from shutil import copyfileobj
from urllib.request import urlopen

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
URL = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}"
FILES = [
    ("onnx/model_quantized.onnx", "model.onnx", "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    ("tokenizer.json", "tokenizer.json", "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
]


def matches(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest() == digest


def main():
    folder = Path(os.getenv("DOCQA_EMBEDDING_DIR", Path(__file__).resolve().parents[1] / "data/models/bge-small-zh-v1.5"))
    folder.mkdir(parents=True, exist_ok=True)
    for remote, filename, digest in FILES:
        target = folder / filename
        if not matches(target, digest):
            with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                part = Path(tmp.name)
            try:
                with urlopen(f"{URL}/{remote}", timeout=90) as source, part.open("wb") as output:
                    copyfileobj(source, output)
                if not matches(part, digest):
                    raise ValueError(f"{filename} 校验失败")
                part.replace(target)
            finally:
                part.unlink(missing_ok=True)
        print(f"已校验 {target}")


if __name__ == "__main__":
    main()
