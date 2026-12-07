"""通过 ASGI 接口和独立的 PostgreSQL schema 验证文档生命周期。"""

import asyncio
from contextlib import AsyncExitStack
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from dotenv import load_dotenv
import httpx
import psycopg
from psycopg import sql
from sqlalchemy import event, inspect
from sqlalchemy.exc import OperationalError

from docqa.api.auth import current_user
from docqa.dao.documents import DocumentDAO
from docqa.infrastructure.database import sessions
from docqa.main import app

ROOT = Path(__file__).resolve().parents[1]
A = {"Authorization": "Bearer test-token-a"}
B = {"Authorization": "Bearer test-token-b"}


def office_package(part: str) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr(part, "<document/>")
    return data.getvalue()


class DocumentAPITests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        load_dotenv(ROOT / ".env")
        schema = "docqa_test_" + uuid4().hex
        admin = psycopg.connect(autocommit=True)
        cls.addClassCleanup(admin.close)
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        cls.addClassCleanup(admin.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        admin.execute((ROOT / "backend/migrations/001_documents.sql").read_text())
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        tokens = Path(temp.name) / "users.json"
        tokens.write_text(json.dumps({"a": "test-token-a", "b": "test-token-b"}))
        settings = patch.dict(os.environ, PGOPTIONS=f"-c search_path={schema}", DOCQA_TOKEN_FILE=str(tokens))
        settings.start()
        cls.addClassCleanup(settings.stop)

    async def asyncSetUp(self):
        stack = AsyncExitStack()
        self.addAsyncCleanup(stack.aclose)
        await stack.enter_async_context(app.router.lifespan_context(app))
        self.client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ))
        base = await self.client.post("/knowledge-bases", headers=A, json={"name": "实验课"})
        self.assertEqual(base.status_code, 201, base.text)
        self.base = base.json()["id"]
        self.files = f"/knowledge-bases/{self.base}/documents"

    async def upload(self, name, content, headers=A):
        return await self.client.post(self.files, headers=headers, files={"file": (name, content)})

    async def test_existing_document_metadata_and_download(self):
        # 模拟 ORM 引入前已按原迁移写入的文档。
        document_id = uuid4()
        content = b"course notes"
        with psycopg.connect() as connection:
            connection.execute(
                """INSERT INTO documents
                   (id, knowledge_base_id, filename, original_name, media_type, size_bytes, sha256, content)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (document_id, self.base, "notes.txt", "notes.txt", "text/plain",
                 len(content), sha256(content).hexdigest(), content),
            )
        with sessions.begin() as session:
            document = DocumentDAO(session, "a").get_document(document_id)
            self.assertIn("content", inspect(document).unloaded)
        path = f"/documents/{document_id}"
        self.assertEqual((await self.client.get(path, headers=A)).json()["filename"], "notes.txt")
        self.assertEqual((await self.client.get(path + "/download", headers=A)).content, content)
        self.assertEqual((await self.client.get("/health/ready")).status_code, 200)

    async def test_failed_commit_rolls_back_before_response(self):
        name = "应当回滚的知识库"

        def fail_commit(session):
            raise OperationalError(None, None, RuntimeError("测试提交失败"))

        event.listen(sessions, "before_commit", fail_commit)
        try:
            response = await self.client.post("/knowledge-bases", headers=A, json={"name": name})
        finally:
            event.remove(sessions, "before_commit", fail_commit)
        self.assertEqual(response.status_code, 503)
        items = (await self.client.get("/knowledge-bases", headers=A)).json()
        self.assertNotIn(name, [item["name"] for item in items])

    async def test_formats_and_lifecycle(self):
        fixtures = ROOT / "tests/fixtures"
        files = {
            ".pdf": b"%PDF-1.4\n%%EOF", ".doc": (fixtures / "sample.doc").read_bytes(),
            ".ppt": (fixtures / "sample.ppt").read_bytes(), ".docx": office_package("word/document.xml"),
            ".pptx": office_package("ppt/presentation.xml"), ".txt": "提交地点".encode("gb18030"),
            ".md": "# 课程".encode(),
        }
        formats = await self.client.get("/documents/formats", headers=A)
        self.assertEqual(set(formats.json()["extensions"]), set(files))
        for ext, content in files.items():
            name = "课程" + ext
            uploaded = await self.upload(name, content)
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            info = uploaded.json()
            self.assertEqual(info["status"], "uploaded")
            self.assertEqual(info["sha256"], sha256(content).hexdigest())
            self.assertEqual(info["size_bytes"], len(content))
            path = uploaded.headers["location"]
            self.assertEqual((await self.client.get(path, headers=A)).json(), info)
            rename = await self.client.patch(path, json={"filename": "新版" + ext}, headers=A)
            self.assertEqual(rename.json()["filename"], "新版" + ext)
            download = await self.client.get(path + "/download", headers=A)
            self.assertEqual(download.content, content)
            self.assertIn("attachment", download.headers["content-disposition"])
            self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
            self.assertEqual((await self.client.get(path + "/download", headers=A)).status_code, 404)
        self.assertEqual((await self.client.get(self.files, headers=A)).json(), [])

    async def test_ownership_and_concurrent_context(self):
        uploaded = await self.upload("学期.md", b"# course")
        path = uploaded.headers["location"]
        for method, url in (("GET", self.files), ("GET", path), ("GET", path + "/download"),
                            ("PATCH", path), ("DELETE", path)):
            args = {"json": {"filename": "other.md"}} if method == "PATCH" else {}
            foreign = await self.client.request(method, url, headers=B, **args)
            self.assertEqual(foreign.status_code, 404, (method, url))
        self.assertEqual((await self.upload("file.md", b"data", B)).status_code, 404)
        async def read(headers):
            return (await self.client.get(path, headers=headers)).status_code
        tasks = [read(h) for h in (A, B) * 8]
        self.assertEqual(await asyncio.gather(*tasks), [200, 404] * 8)
        with self.assertRaises(LookupError):
            current_user()
        for headers in ({}, {"Authorization": "Bearer unknown"}, {"X-User-Id": "a"}):
            result = await self.client.post(self.files, content=b"invalid", headers=headers)
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.headers["www-authenticate"], "Bearer")
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)
        operations = (await self.client.get("/openapi.json")).json()["paths"]
        self.assertTrue(operations["/knowledge-bases/{base_id}/documents"]["post"]["security"])

    async def test_retry_duplicate_names_and_paging(self):
        headers = {**A, "Idempotency-Key": "attempt-one"}
        first, retry = await asyncio.gather(*(self.upload("手册.txt", b"first", headers) for _ in range(2)))
        self.assertEqual({first.status_code, retry.status_code}, {200, 201})
        self.assertEqual(first.json()["id"], retry.json()["id"])
        conflict = await self.upload("手册.txt", b"changed", headers)
        self.assertEqual(conflict.status_code, 409)
        other = await self.upload("手册.txt", b"second")
        self.assertNotEqual(other.json()["id"], first.json()["id"])
        older = await self.client.get(self.files + "?limit=1&offset=1", headers=A)
        self.assertEqual([item["id"] for item in older.json()], [first.json()["id"]])
        renamed = await self.client.patch(other.headers["location"], headers=A, json={"filename": "new.pdf"})
        self.assertEqual(renamed.status_code, 422)
        missing = await self.client.post(f"/knowledge-bases/{uuid4()}/documents", headers=A,
                                         files={"file": ("ok.txt", b"ok")})
        self.assertEqual(missing.status_code, 404)

    async def test_same_filename_in_two_bases_after_app_restart(self):
        second = await self.client.post("/knowledge-bases", headers=A, json={"name": "另一门课程"})
        second_files = "/knowledge-bases/" + second.json()["id"] + "/documents"
        first = await self.upload("手册.txt", b"course one")
        other = await self.client.post(second_files, headers=A, files={"file": ("手册.txt", b"course two")})
        self.assertNotEqual(first.json()["id"], other.json()["id"])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for url, response, content in ((self.files, first, b"course one"), (second_files, other, b"course two")):
                    items = (await client.get(url, headers=A)).json()
                    self.assertEqual([item["id"] for item in items], [response.json()["id"]])
                    download = await client.get(response.headers["location"] + "/download", headers=A)
                    self.assertEqual(download.content, content)

    async def test_rejected_uploads(self):
        fixtures = ROOT / "tests/fixtures"
        for name, data, expected in (
            ("image.png", b"pic", 415), ("empty.md", b"", 422), ("fake.pdf", b"text", 415),
            ("bad.doc", b"not an office file", 415), ("wrong.doc", (fixtures / "sample.ppt").read_bytes(), 415),
            ("wrong.docx", office_package("ppt/presentation.xml"), 415), ("binary.txt", b"\x00\x01", 415),
            ("large.txt", b"a" * (20 * 1024 * 1024 + 1), 413),
        ):
            result = await self.upload(name, data)
            self.assertEqual(result.status_code, expected, (name, result.text))
        many = await self.client.post(self.files, headers=A, files=[
            ("file", ("a.txt", b"a")), ("file", ("b.txt", b"b"))])
        self.assertEqual(many.status_code, 400)
        async def multipart_stream():
            yield b'--unit\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n\r\n'
            for _ in range(21):
                yield b"x" * (1024 * 1024)
            yield b"\r\n--unit--\r\n"

        headers = {**A, "Content-Type": "multipart/form-data; boundary=unit"}
        chunked = await self.client.post(self.files, headers=headers, content=multipart_stream())
        self.assertEqual(chunked.status_code, 413)
        self.assertEqual((await self.client.get(self.files, headers=A)).json(), [])
