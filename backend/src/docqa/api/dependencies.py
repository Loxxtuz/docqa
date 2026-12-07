from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from docqa.api.auth import current_user
from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.dao.search import SearchDAO
from docqa.dao.vectors import VectorDAO
from docqa.infrastructure.database import sessions
from docqa.services.documents import DocumentService
from docqa.services.indexing import IndexService
from docqa.services.search import SearchService


def database_session() -> Iterator[Session]:
    with sessions.begin() as session:
        yield session


# 路由成功返回后提交事务，提交成功后才向客户端发送响应。
Database = Annotated[Session, Depends(database_session, scope="function")]


def document_service(session: Database) -> DocumentService:
    return DocumentService(DocumentDAO(session, current_user()))


Documents = Annotated[DocumentService, Depends(document_service)]


def index_service(session: Database) -> IndexService:
    owner = current_user()
    return IndexService(DocumentDAO(session, owner), IndexDAO(session, owner))


Indexes = Annotated[IndexService, Depends(index_service)]


def search_service(session: Database, indexing: Indexes) -> SearchService:
    owner = current_user()
    return SearchService(DocumentDAO(session, owner), SearchDAO(session, owner), VectorDAO(session, owner),
                         indexing.prepare_base)


Search = Annotated[SearchService, Depends(search_service)]
