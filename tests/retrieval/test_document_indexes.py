"""从公开接口验证单文档索引的范围、重试和事务可见性。"""

import asyncio
import os
from threading import Event
from unittest.mock import patch

import psycopg

from api_case import A, B, ROOT, APITestCase
from docqa.retrieval.embedding import EmbeddingUnavailable, local_encoder


class DocumentIndexTests(APITestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 本测试组专门验证 needs_vectors -> ready 的增量补建与整库补建协作。
        env = patch.dict(os.environ, DOCQA_WORKER_BUILD_VECTORS_ON_UPLOAD="false")
        env.start()
        self.addCleanup(env.stop)

    async def build(self, path, *, force=True):
        accepted = await self.client.post(path + "/reindex", headers=A, params={"force": force})
        self.assertEqual(accepted.status_code, 202, accepted.text)
        job = await self.finish_job(accepted.json()["id"])
        self.assertEqual(job["status"], "succeeded", job)
        return job

    async def test_document_and_library_build_share_pending_vectors(self):
        pdf = await self.upload("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())
        txt = await self.upload("通知.txt", "下周一在教务处提交。".encode())
        document, library = await asyncio.gather(
            self.build(pdf.headers["location"], force=False),
            self.client.post(f"/knowledge-bases/{self.base}/vector-index", headers=A),
        )
        built = document
        status = (await self.client.get(pdf.headers["location"] + "/index", headers=A)).json()
        self.assertEqual((status["state"], status["vector_chunks"]), ("ready", 2))
        self.assertEqual(built["vectors_written"] + library.raise_for_status().json()["indexed"], 3)
        status = (await self.client.get(txt.headers["location"] + "/index", headers=A)).raise_for_status().json()
        self.assertEqual((status["state"], status["vector_chunks"]), ("ready", 1))

    async def test_force_recomputes_stored_keywords_for_only_the_selected_document(self):
        chosen = await self.upload("甲.txt", "教务处。".encode())
        other = await self.upload("乙.txt", "学生处。".encode())
        ids = (chosen.json()["id"], other.json()["id"])
        # 在测试 schema 中模拟词项规则升级。已有生成列要等显式重建后才反映新规则。
        with psycopg.connect() as db:
            definition, = db.execute("SELECT pg_get_functiondef('docqa_chunk_terms(text,jsonb)'::regprocedure)").fetchone()
            db.execute("CREATE OR REPLACE FUNCTION docqa_chunk_terms(body text, context jsonb) RETURNS text[] "
                       "LANGUAGE sql IMMUTABLE STRICT RETURN ARRAY['testindexterm']::text[]")
        try:
            await self.build(chosen.headers["location"])
            with psycopg.connect() as db:
                rows = db.execute("SELECT document_id::text, keyword_terms FROM document_chunks "
                                  "c JOIN documents d ON d.id=c.document_id AND d.revision=c.revision "
                                  "WHERE document_id IN (%s,%s)", ids)
                terms = dict(rows.fetchall())
            self.assertEqual(terms[ids[0]], ["testindexterm"])
            self.assertIn("学生", terms[ids[1]])
            search = f"/knowledge-bases/{self.base}/search"
            hits = (await self.client.post(search, headers=A, json={"query": "testindexterm"})).raise_for_status().json()
            self.assertEqual([hit["document_id"] for hit in hits], [ids[0]])
        finally:
            with psycopg.connect() as db:
                db.execute(definition)

    async def test_build_is_scoped_idempotent_and_searchable(self):
        doc = await self.upload("课程.txt", "第一章 选课\n第一条 到教务处申请。\n第二条 退课需填表。".encode())
        path = doc.headers["location"]
        other = (await self.upload("课程.txt", "另一份课程通知。".encode())).headers["location"]
        chunks = (await self.client.get(path + "/chunks", headers=A)).raise_for_status().json()
        before = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
        self.assertEqual((before["state"], before["chunk_count"], before["keyword_chunks"], before["vector_chunks"]),
                         ("needs_vectors", 2, 2, 0))
        builds = await asyncio.gather(*(self.client.post(path + "/reindex?force=false", headers=A) for _ in range(2)))
        self.assertEqual(builds[0].json()["id"], builds[1].json()["id"])
        self.assertEqual((await self.finish_job(builds[0].json()["id"]))["vectors_written"], 2)
        ready = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
        self.assertEqual((ready["state"], ready["vector_chunks"]), ("ready", 2))
        self.assertEqual((await self.client.get(other + "/index", headers=A)).json()["vector_chunks"], 0)

        with psycopg.connect() as db:
            db.execute("UPDATE chunk_embeddings SET model_key='old' WHERE chunk_id=%s", (chunks[0]["id"],))
        self.assertEqual((await self.client.get(path + "/index", headers=A)).json()["vector_chunks"], 1)
        repaired = await self.build(path, force=False)
        self.assertEqual((repaired["vectors_written"], repaired["revision"]), (1, ready["revision"]))
        forced = await self.build(path)
        self.assertEqual((forced["vectors_written"], forced["revision"]), (2, ready["revision"] + 1))
        old = chunks[0]
        chunks = (await self.client.get(path + "/chunks", headers=A)).json()
        self.assertNotEqual(chunks[0]["id"], old["id"])
        citation = await self.client.get(path + "/citations/" + old["id"], headers=A)
        self.assertEqual(citation.raise_for_status().json(), old)

        search = f"/knowledge-bases/{self.base}/search"
        for mode in ("keyword", "vector", "hybrid"):
            hits = (await self.client.post(search, headers=A, json={"query": "第一条 教务处", "mode": mode})).json()
            self.assertEqual(hits[0]["chunk_id"], chunks[0]["id"], mode)
            self.assertEqual(hits[0]["sources"], chunks[0]["sources"])
        for credentials, expected in ((B, 404), ({}, 401)):
            self.assertEqual((await self.client.get(path + "/index", headers=credentials)).status_code, expected)
            self.assertEqual((await self.client.post(path + "/reindex?force=true", headers=credentials)).status_code, expected)
        self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
        self.assertEqual((await self.client.get(path + "/index", headers=A)).status_code, 404)

    async def test_legacy_empty_and_unparsed(self):
        uploaded = await self.upload("旧文本.txt", "请在周五提交成绩单。".encode())
        path = uploaded.headers["location"]
        with psycopg.connect() as db:
            db.execute("DELETE FROM document_chunks WHERE document_id=%s", (uploaded.json()["id"],))
            db.execute("UPDATE documents SET chunk_version=NULL WHERE id=%s", (uploaded.json()["id"],))
        self.assertEqual((await self.client.get(path + "/index", headers=A)).json()["state"], "needs_chunks")
        with patch("docqa.services.documents.parse_text", side_effect=AssertionError("重复解码")):
            result = await self.build(path)
        status = (await self.client.get(path + "/index", headers=A)).json()
        self.assertEqual((status["state"], status["keyword_chunks"], result["vectors_written"]),
                         ("ready", 1, 1))
        blank = (await self.upload("空白.txt", b"\n ")).headers["location"]
        with patch("docqa.services.indexing.local_encoder", side_effect=AssertionError("空文档无需模型")):
            result = await self.build(blank)
            status = (await self.client.get(blank + "/index", headers=A)).json()
            self.assertEqual((status["state"], result["vectors_written"]), ("empty", 0))
        for name, data, state, status in (("课件.ppt", (ROOT / "tests/fixtures/sample.ppt").read_bytes(), "unsupported", 415),
                                          ("损坏.pdf", b"%PDF-broken", "needs_parse", 409)):
            file = (await self.upload(name, data)).headers["location"]
            self.assertEqual((await self.client.get(file + "/index", headers=A)).json()["state"], state)
            self.assertEqual((await self.client.post(file + "/reindex", headers=A)).status_code, status)

    async def test_old_index_remains_readable_during_a_failed_forced_rebuild(self):
        response = await self.upload("步骤.txt", "步骤一 准备\n检查电源。\n步骤二 测量\n记录电压。".encode())
        path = response.headers["location"]
        await self.build(path, force=False)
        previous = (await self.client.get(path + "/index", headers=A)).json()
        chunks = (await self.client.get(path + "/chunks", headers=A)).json()
        encoder = local_encoder()
        encode = encoder.encode
        paused, resume = Event(), Event()
        calls = 0

        def fail_second_batch(texts):
            nonlocal calls
            calls += 1
            if calls == 2:
                paused.set()
                if not resume.wait(10):
                    raise AssertionError("等待并发读取超时")
                raise EmbeddingUnavailable("测试第二批写入失败")
            return encode(texts)

        with patch.dict(os.environ, DOCQA_EMBEDDING_BATCH_SIZE="1"), patch.object(encoder, "encode", side_effect=fail_second_batch):
            accepted = await self.client.post(path + "/reindex", headers=A)
            job_id = accepted.raise_for_status().json()["id"]
            build = asyncio.create_task(self.finish_job(job_id))
            try:
                self.assertTrue(await asyncio.to_thread(paused.wait, 10))
                self.assertEqual((await self.client.get(path + "/index", headers=A)).json(), previous)
                running = (await self.client.get(f"/jobs/{job_id}", headers=A)).json()
                self.assertEqual((running["status"], running["stage"], running["attempts"]), ("running", "indexing", 1))
                self.assertGreater(running["progress"], 65)
                search = f"/knowledge-bases/{self.base}/search"
                for mode in ("keyword", "vector", "hybrid"):
                    response = await self.client.post(search, headers=A, json={"query": "步骤二 电压", "mode": mode})
                    self.assertEqual(response.raise_for_status().json()[0]["chunk_id"], chunks[1]["id"])
            finally:
                resume.set()
                failed = await build
            self.assertEqual((failed["status"], failed["error"]), ("failed", "测试第二批写入失败"))
        self.assertEqual((await self.client.get(path + "/index", headers=A)).json(), previous)
        retry = await self.client.post(f"/jobs/{job_id}/retry", headers=A)
        self.assertEqual(retry.status_code, 202)
        succeeded = await self.finish_job(job_id)
        self.assertEqual((succeeded["status"], succeeded["attempts"], succeeded["revision"]),
                         ("succeeded", 2, previous["revision"] + 1))
        self.assertEqual((await self.client.post(f"/jobs/{job_id}/retry", headers=A)).status_code, 409)
