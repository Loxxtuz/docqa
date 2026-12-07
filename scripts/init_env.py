"""根据仓库根目录的配置示例生成仅当前用户可读写的本地配置。"""

import os
from pathlib import Path
import secrets


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    template = (root / ".env.example").read_text(encoding="utf-8")
    content = template.replace("PGPASSWORD=\n", f"PGPASSWORD={secrets.token_urlsafe(32)}\n")
    try:
        descriptor = os.open(root / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print("已保留现有 .env。")
        return
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(content)
    print("已生成 .env 和本地数据库密码。")


if __name__ == "__main__":
    main()
