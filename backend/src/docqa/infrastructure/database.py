import os

from sqlalchemy import column, create_engine, exists, func, inspect, select, table
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from docqa.dao.models import (
    Base, ChatMessage, ChatSession, ChunkEmbedding, Document, DocumentChunk, DocumentDocx, DocumentPage, MessageCitation,
)

# psycopg 从 PG* 环境变量读取连接信息。引擎按需建立连接并复用连接池。
engine = create_engine(
    "postgresql+psycopg://", connect_args={"connect_timeout": 3},
    pool_pre_ping=True, pool_timeout=3, hide_parameters=True,
)
search_engine = engine.execution_options(isolation_level="REPEATABLE READ")
sessions = sessionmaker(engine, expire_on_commit=False)


def database_ready() -> bool:
    """检查当前 schema 中的业务表和数据库可用的 pgvector 扩展。"""
    required = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD")
    if not all(os.environ.get(key) for key in required):
        return False
    try:
        with engine.connect() as connection:
            connection.execute(select(func.set_config("statement_timeout", "3000", True)))
            extensions = table("pg_available_extensions", column("name"), schema="pg_catalog")
            vector = connection.scalar(select(exists().where(extensions.c.name == "vector")))
            inspector = inspect(connection)
            if not vector or not all(inspector.has_table(name) for name in Base.metadata.tables):
                return False
            connection.execute(select(Document.parser_version, Document.chunk_version).limit(0))
            connection.execute(select(DocumentPage.blocks).limit(0))
            connection.execute(select(DocumentDocx.payload).limit(0))
            connection.execute(select(ChatSession.title).limit(0))
            connection.execute(select(ChatMessage.request_id, ChatMessage.latency_ms).limit(0))
            connection.execute(select(MessageCitation.quote_sources).limit(0))
            connection.execute(select(DocumentChunk.context, DocumentChunk.keyword_terms).limit(0))
            connection.execute(select(ChunkEmbedding.input_digest).limit(0))
            return True
    except SQLAlchemyError:
        return False
