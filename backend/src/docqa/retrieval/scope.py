from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class DocumentScope:
    """在一个知识库内检索全部文档，或只检索指定的文档。"""

    base_id: UUID
    document_ids: tuple[UUID, ...] | None = None
