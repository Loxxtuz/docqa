"""为 API 集成测试准备独立的 PostgreSQL schema 和测试账户。"""

from contextlib import AsyncExitStack
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from dotenv import load_dotenv
import httpx
import psycopg
from psycopg import sql

from docqa.main import app
from docqa.workers.documents import run_one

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

    async def finish_job(self, job_id):
        await asyncio.to_thread(run_one, UUID(job_id))
        for _ in range(300):
            response = await self.client.get(f"/jobs/{job_id}", headers=A)
            job = response.raise_for_status().json()
            if job["status"] in ("succeeded", "failed"):
                return job
            await asyncio.sleep(0.1)
        self.fail(f"等待任务超时 {job_id}")

    async def upload(self, name, content, headers=A, **kwargs):
        response = await self.client.post(self.files, headers=headers, files={"file": (name, content)}, **kwargs)
        await self.finish_upload(response)
        return response

    async def finish_upload(self, response):
        if response.is_success and (job_id := response.json().get("job_id")):
            return await self.finish_job(job_id)

    async def metadata(self, uploaded):
        return (await self.client.get(uploaded.headers["location"], headers=A)).raise_for_status().json()

    async def parse(self, path, **params):
        response = await self.client.post(path + "/parse", headers=A, params=params)
        self.assertEqual(response.status_code, 202, response.text)
        return await self.finish_job(response.json()["id"])
