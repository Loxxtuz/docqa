from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException

from docqa.documents.formats import MEDIA_TYPES, suffix
from docqa.infrastructure.database import connect

FIELDS = "id, knowledge_base_id, filename, original_name, media_type, size_bytes, sha256, uploaded_at"


def create_base(owner: str, name: str):
    with connect() as db:
        return db.execute(
            "INSERT INTO knowledge_bases (id, owner_id, name) VALUES (%s, %s, %s) RETURNING id, name, created_at",
            (uuid4(), owner, name),
        ).fetchone()


def list_bases(owner: str, limit: int, offset: int):
    with connect() as db:
        return db.execute(
            """SELECT id, name, created_at FROM knowledge_bases WHERE owner_id = %s
               ORDER BY created_at DESC, id LIMIT %s OFFSET %s""",
            (owner, limit, offset),
        ).fetchall()


def require_base(db, owner: str, base_id: UUID) -> None:
    row = db.execute(
        "SELECT id FROM knowledge_bases WHERE id = %s AND owner_id = %s", (base_id, owner)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "知识库不存在")


def upload(owner: str, base_id: UUID, name: str, content: bytes, key: str | None):
    digest = sha256(content).hexdigest()
    with connect() as db:
        require_base(db, owner, base_id)
        row = db.execute(
            f"""INSERT INTO documents
                (id, knowledge_base_id, original_name, filename, media_type, size_bytes, sha256, content, upload_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (knowledge_base_id, upload_key) DO NOTHING RETURNING {FIELDS}""",
            (uuid4(), base_id, name, name, MEDIA_TYPES[suffix(name)], len(content), digest, content, key),
        ).fetchone()
        if row is not None:
            return row, True
        row = db.execute(
            f"SELECT {FIELDS} FROM documents WHERE knowledge_base_id = %s AND upload_key = %s FOR SHARE",
            (base_id, key),
        ).fetchone()
        if row is None or row["original_name"] != name or row["sha256"] != digest:
            raise HTTPException(409, "上传请求编号已被使用，请核对原始请求")
        return row, False


def list_documents(owner: str, base_id: UUID, limit: int, offset: int):
    with connect() as db:
        require_base(db, owner, base_id)
        return db.execute(
            f"""SELECT {FIELDS} FROM documents WHERE knowledge_base_id = %s
                ORDER BY uploaded_at DESC, id LIMIT %s OFFSET %s""",
            (base_id, limit, offset),
        ).fetchall()


# 单文件操作在同一条 SQL 中限定所属知识库，下载和删除也遵循相同的可见范围。
OWNED_DOCUMENT = """id = %s AND knowledge_base_id IN
                    (SELECT id FROM knowledge_bases WHERE owner_id = %s)"""


def found(row):
    if row is None:
        raise HTTPException(404, "文档不存在")
    return row


def get_document(owner: str, document_id: UUID, *, download: bool = False):
    fields = "filename, media_type, content" if download else FIELDS
    with connect() as db:
        return found(db.execute(
            f"SELECT {fields} FROM documents WHERE {OWNED_DOCUMENT}", (document_id, owner)
        ).fetchone())


def rename_document(owner: str, document_id: UUID, name: str):
    with connect() as db:
        row = found(db.execute(
            f"SELECT filename FROM documents WHERE {OWNED_DOCUMENT} FOR UPDATE", (document_id, owner)
        ).fetchone())
        if suffix(name) != suffix(row["filename"]):
            raise HTTPException(422, "重命名时请保留文件扩展名")
        return db.execute(
            f"UPDATE documents SET filename = %s WHERE id = %s RETURNING {FIELDS}", (name, document_id)
        ).fetchone()


def delete_document(owner: str, document_id: UUID) -> None:
    with connect() as db:
        found(db.execute(
            f"DELETE FROM documents WHERE {OWNED_DOCUMENT} RETURNING id", (document_id, owner)
        ).fetchone())
