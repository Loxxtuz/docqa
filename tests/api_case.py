"""为 API 集成测试准备独立的 PostgreSQL schema 和测试账户。"""

from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from dotenv import load_dotenv
import httpx
import psycopg
from psycopg import sql

from docqa.main import app

ROOT = Path(__file__).resolve().parents[1]
A = {"Authorization": "Bearer test-token-a"}
B = {"Authorization": "Bearer test-token-b"}


class APITestCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        load_dotenv(ROOT / ".env")
        schema = "docqa_test_" + uuid4().hex
        admin = psycopg.connect(autocommit=True)
        cls.addClassCleanup(admin.close)
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        cls.addClassCleanup(admin.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        admin.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
        for migration in sorted((ROOT / "backend/migrations").glob("*.sql")):
            admin.execute(migration.read_text())
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        tokens = Path(temp.name) / "users.json"
        tokens.write_text(json.dumps({"a": "test-token-a", "b": "test-token-b"}))
        settings = patch.dict(os.environ, PGOPTIONS=f"-c search_path={schema},public", DOCQA_TOKEN_FILE=str(tokens))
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
