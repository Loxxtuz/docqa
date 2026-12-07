"""生成索引实际送入模型的文本。引用位置和片段 ID 独立保存。"""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID


@dataclass(frozen=True)
class IndexInput:
    chunk_id: UUID
    text: str
    digest: bytes

    @classmethod
    def from_chunk(cls, chunk_id: UUID, text: str, context: list[dict]) -> "IndexInput":
        labels = dict.fromkeys(item["text"] for item in context if item["text"] and item["text"] not in text)
        content = "\n".join([*labels, text])
        return cls(chunk_id, content, sha256(content.encode("utf-8")).digest())
