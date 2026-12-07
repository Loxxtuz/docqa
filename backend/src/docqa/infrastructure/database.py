import os

import psycopg
from psycopg.rows import dict_row


def connect():
    return psycopg.connect(connect_timeout=3, row_factory=dict_row)


def database_ready() -> bool:
    """检查项目数据库能否连接并提供 pgvector 扩展。"""
    required = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD")
    if not all(os.environ.get(key) for key in required):
        return False
    try:
        with psycopg.connect(connect_timeout=3, options="-c statement_timeout=3000") as connection:
            row = connection.execute(
                """SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')
                       AND to_regclass('knowledge_bases') IS NOT NULL
                       AND to_regclass('documents') IS NOT NULL"""
            ).fetchone()
            return bool(row and row[0])
    except psycopg.Error:
        return False
