from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends

from docqa.api.auth import current_user
from docqa.dao.documents import DocumentDAO
from docqa.infrastructure.database import sessions
from docqa.services.documents import DocumentService


def document_service() -> Iterator[DocumentService]:
    with sessions.begin() as session:
        yield DocumentService(DocumentDAO(session, current_user()))


# 路由成功返回后提交事务，提交成功后才向客户端发送响应。
Documents = Annotated[DocumentService, Depends(document_service, scope="function")]
