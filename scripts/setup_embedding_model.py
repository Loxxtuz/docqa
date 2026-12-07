"""下载并校验供本地 ONNX 推理使用的固定版本 BGE 模型。"""

import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from shutil import copyfileobj
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend/src"))
from docqa.retrieval.model_files import FILES, REVISION, matches, model_directory

URL = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}"


def main():
    folder = model_directory()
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
