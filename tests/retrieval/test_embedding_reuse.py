"""通过索引构建入口验证向量复用的内容、范围和批次边界。"""

import asyncio
import os
from threading import Event
from unittest.mock import patch
from uuid import UUID

import psycopg

from api_case import A, B, APITestCase
from docqa.dao.documents import DocumentDAO
from docqa.dao.indexes import IndexDAO
from docqa.infrastructure.database import sessions
from docqa.retrieval.embedding import local_encoder
from docqa.services.indexing import IndexService


class EmbeddingReuseTests(APITestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 本测试组验证显式调用 /vector-index 时的跨文档与批次内向量复用。
        env = patch.dict(os.environ, DOCQA_WORKER_BUILD_VECTORS_ON_UPLOAD="false")
        env.start()
        self.addCleanup(env.stop)

    async def prepare(self):
        response = await self.client.post(f"/knowledge-bases/{self.base}/vector-index", headers=A)
        return response.raise_for_status().json()["indexed"]

    async def test_repeated_templates_share_encoding_and_keep_each_source(self):
        clause = "第一条 按时提交申请。"
        body = "\n".join([clause] * 20)
        first = await self.upload("手册.txt", body.encode())
        model = local_encoder()
        with patch.object(model, "encode", wraps=model.encode) as encode:
            self.assertEqual(await self.prepare(), 20)
            encode.assert_called_once_with([clause])
            encode.reset_mock()
            extra = "第二条 请保留回执。"
            second = await self.upload("补充手册.txt", (body + "\n" + extra).encode())
            self.assertEqual(await self.prepare(), 21)
            encode.assert_called_once_with([extra])
            encode.reset_mock()
            self.assertEqual(await self.prepare(), 0)
            encode.assert_not_called()
        chunks = (await self.client.get(second.headers["location"] + "/chunks", headers=A)).raise_for_status().json()
        self.assertEqual(len({chunk["id"] for chunk in chunks}), 21)
        self.assertEqual([c["sources"][0]["start_line"] for c in chunks], list(range(1, 22)))
        with psycopg.connect() as db:
            rows, distinct = db.execute(
                "SELECT count(*), count(DISTINCT e.embedding::text) FROM chunk_embeddings e "
                "JOIN document_chunks c ON c.id=e.chunk_id WHERE c.document_id IN (%s,%s) AND c.text=%s",
                (first.json()["id"], second.json()["id"], clause)).fetchone()
            self.assertEqual((rows, distinct), (40, 1))

    async def test_headings_scope_model_and_legacy_rows(self):
        body = "\n" + "甲" * 290 + "。\n" + "需带学生证。" * 50
        model = local_encoder()
        with patch.object(model, "encode", wraps=model.encode) as encode:
            first = await self.upload("考勤.txt", ("第一章 考勤" + body).encode())
            self.assertEqual(await self.prepare(), 2)
            encode.reset_mock()
            await self.upload("预约.txt", ("第二章 预约" + body).encode())
            self.assertEqual(await self.prepare(), 2)
            texts, = encode.call_args.args
            self.assertIn("第二章 预约\n" + "需带学生证。" * 50, texts)

            # 一条向量缺少历史摘要，另一条使用旧模型。两者均不能作为新片段的复用来源。
            with psycopg.connect() as db:
                db.execute("UPDATE chunk_embeddings e SET input_digest=CASE WHEN c.chunk_number=1 THEN NULL "
                           "ELSE e.input_digest END, model_key=CASE WHEN c.chunk_number=2 THEN 'old' ELSE e.model_key END "
                           "FROM document_chunks c WHERE e.chunk_id=c.id AND c.document_id=%s", (first.json()["id"],))
            again = await self.upload("考勤副本.txt", ("第一章 考勤" + body).encode())
            encode.reset_mock()
            self.assertEqual(await self.prepare(), 3)
            self.assertEqual(sum(len(call.args[0]) for call in encode.call_args_list), 2)
            encode.reset_mock()
            with sessions.begin() as db:
                service = IndexService(DocumentDAO(db, "a"), IndexDAO(db, "a"))
                self.assertEqual(service.build_document(UUID(again.json()["id"]), force=True).vectors_written, 2)
            self.assertEqual(len(encode.call_args.args[0]), 2)

            self.base = (await self.client.post("/knowledge-bases", headers=A, json={"name": "另一个库"})).json()["id"]
            self.files = f"/knowledge-bases/{self.base}/documents"
            await self.upload("考勤.txt", ("第一章 考勤" + body).encode())
            encode.reset_mock()
            path = f"/knowledge-bases/{self.base}/vector-index"
            self.assertEqual((await self.client.post(path, headers=B)).status_code, 404)
            self.assertEqual(await self.prepare(), 2)
            self.assertEqual(len(encode.call_args.args[0]), 2)

    async def test_library_build_includes_a_document_committed_after_cursor_opened(self):
        await self.upload("签到.txt", "请签到。".encode())
        model = local_encoder()
        encode = model.encode
        started, resume = Event(), Event()

        def pause_first(texts):
            if not started.is_set():
                started.set()
                if not resume.wait(10):
                    raise AssertionError("等待第二份文档提交超时")
            return encode(texts)

        with patch.object(model, "encode", side_effect=pause_first):
            build = asyncio.create_task(self.prepare())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 10))
                await self.upload("测量.txt", "请读数。".encode())
            finally:
                resume.set()
                written = await build
        self.assertEqual(written, 2)
        self.assertEqual(await self.prepare(), 0)
