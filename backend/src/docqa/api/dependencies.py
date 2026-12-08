from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from docqa.api.auth import current_user
from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.dao.search import SearchDAO
from docqa.dao.sessions import SessionDAO
from docqa.dao.vectors import VectorDAO
from docqa.infrastructure.database import search_engine, sessions
from docqa.retrieval.scope import DocumentScope
from docqa.services.documents import DocumentService
from docqa.services.indexing import IndexService
from docqa.services.jobs import JobService
from docqa.services.search import SearchService
from docqa.services.sessions import SessionService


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


@contextmanager
def open_search_service() -> Iterator[SearchService]:
    owner = current_user()

    def prepare_vectors(scope: DocumentScope) -> int:
        with sessions.begin() as writer:
            return IndexService(DocumentDAO(writer, owner), IndexDAO(writer, owner)).prepare(scope)

    # 两路召回和读取原文共用一个快照；补建向量在取得快照前提交。
    with sessions(bind=search_engine) as reader:
        yield SearchService(DocumentDAO(reader, owner), SearchDAO(reader, owner), VectorDAO(reader, owner),
                            prepare_vectors)


def search_service() -> Iterator[SearchService]:
    with open_search_service() as service:
        yield service


Search = Annotated[SearchService, Depends(search_service)]


def job_service(session: Database) -> JobService:
    return JobService(DocumentDAO(session, current_user()))


Jobs = Annotated[JobService, Depends(job_service)]


def session_service(session: Database) -> SessionService:
    owner = current_user()
    return SessionService(SessionDAO(session, owner), DocumentDAO(session, owner))


Sessions = Annotated[SessionService, Depends(session_service)]


@contextmanager
def open_session_service() -> Iterator[SessionService]:
    owner = current_user()
    with sessions.begin() as db:
        yield SessionService(SessionDAO(db, owner), DocumentDAO(db, owner))
