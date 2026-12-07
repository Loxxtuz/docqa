"""根据仓库根目录的配置示例生成仅当前用户可读写的本地配置。"""

import os
from pathlib import Path
import secrets
import json


def create_private_file(path: Path, content: str) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(content)


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    template = (root / ".env.example").read_text(encoding="utf-8")
    content = template.replace("PGPASSWORD=\n", f"PGPASSWORD={secrets.token_urlsafe(32)}\n")
    create_private_file(root / ".env", content)
    data = root / "data"
    data.mkdir(exist_ok=True)
    credentials = {name: secrets.token_urlsafe(32) for name in ("demo-a", "demo-b")}
    create_private_file(data / "auth-tokens.json", json.dumps(credentials, indent=2) + "\n")
    print("本地配置已就绪，开发用令牌保存在 data/auth-tokens.json。")


if __name__ == "__main__":
    main()
