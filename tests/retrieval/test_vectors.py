"""向量索引的可重入性、归属、删除和模型不可用处理。"""

import asyncio
import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg

from docqa.retrieval.embedding import EmbeddingUnavailable, local_encoder
from docqa.retrieval.fusion import fuse
from api_case import A, B, ROOT, APITestCase


class VectorAPITests(APITestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 本测试组专门验证按需/手动补建向量及并发补建路径。
        env = patch.dict(os.environ, DOCQA_WORKER_BUILD_VECTORS_ON_UPLOAD="false")
        env.start()
        self.addCleanup(env.stop)

    async def test_lifecycle_and_modes(self):
        data = (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes()
        record = (await self.upload("手册.pdf", data)).json()
        prefix = f"/knowledge-bases/{self.base}"
        self.assertEqual((await self.client.post(prefix + "/vector-index", headers=B)).status_code, 404)
        for written in (2, 0):
            response = await self.client.post(prefix + "/vector-index", headers=A)
            self.assertEqual(response.raise_for_status().json(), {"indexed": written})

        other = (await self.client.post("/knowledge-bases", headers=A, json={"name": "别的课程"})).json()["id"]
        await self.finish_upload(await self.client.post(f"/knowledge-bases/{other}/documents", headers=A, files={"file": ("手册.pdf", data)}))
        for mode in ("vector", "hybrid"):
            body = {"mode": mode, "query": "老师同意晚交，最迟哪天交上去"}
            result = (await self.client.post(prefix + "/search", headers=A, json=body)).raise_for_status().json()
            self.assertTrue(result)
            self.assertEqual({row["document_id"] for row in result}, {record["id"]})
            self.assertIn("下周一补交", result[0]["text"])
            self.assertEqual(result[0]["sources"][0]["page_number"], 2)
            self.assertEqual((await self.client.post(prefix + "/search", headers=B, json=body)).status_code, 404)
        await self.client.delete("/documents/" + record["id"], headers=A)
        self.assertEqual((await self.client.post(prefix + "/search", headers=A, json=body)).json(), [])

    async def test_missing_model_does_not_break_keywords(self):
        await self.upload("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())
        url = f"/knowledge-bases/{self.base}/search"
        with TemporaryDirectory() as folder, patch.dict(os.environ, DOCQA_EMBEDDING_DIR=folder):
            failed = await self.client.post(url, headers=A, json={"query": "延期", "mode": "vector"})
            self.assertEqual(failed.status_code, 503)
            hits = await self.client.post(url, headers=A, json={"query": "延期"})
            self.assertTrue(hits.raise_for_status().json())

    async def test_concurrent_rebuild_and_invalidation(self):
        doc = (await self.upload("实验.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())).json()
        path = f"/knowledge-bases/{self.base}/vector-index"
        both = await asyncio.gather(*(self.client.post(path, headers=A) for _ in range(2)))
        self.assertEqual(sorted(r.raise_for_status().json()["indexed"] for r in both), [0, 2])
        with psycopg.connect() as db:
            db.execute("UPDATE document_chunks SET text='实验一百 提交材料', context='[]' WHERE document_id=%s",
                       (doc["id"],))
        for mode in ("keyword", "vector", "hybrid"):
            result = await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A,
                                            json={"query": "请问实验一如何提交材料？", "mode": mode})
            self.assertEqual(result.raise_for_status().json(), [], mode)
        self.assertEqual((await self.client.post(path, headers=A)).json()["indexed"], 0)
        with psycopg.connect() as db:
            db.execute("UPDATE chunk_embeddings SET model_key='old' WHERE chunk_id IN "
                       "(SELECT id FROM document_chunks WHERE document_id=%s)", (doc["id"],))
        self.assertEqual((await self.client.post(path, headers=A)).json()["indexed"], 2)
        await self.client.delete("/documents/" + doc["id"], headers=A)
        with psycopg.connect() as db:
            self.assertIsNone(db.execute("SELECT e.chunk_id FROM chunk_embeddings e "
                                        "LEFT JOIN document_chunks c ON c.id=e.chunk_id WHERE c.id IS NULL").fetchone())

    async def test_failed_batch_rolls_back_and_retries(self):
        doc = (await self.upload("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())).json()
        path = f"/knowledge-bases/{self.base}/vector-index"
        model = local_encoder()
        original = model.encode
        with patch.dict(os.environ, DOCQA_EMBEDDING_BATCH_SIZE="1"):
            with patch.object(model, "encode", side_effect=[original(["实验"]), EmbeddingUnavailable("测试推理失败")]):
                self.assertEqual((await self.client.post(path, headers=A)).status_code, 503)
        with psycopg.connect() as db:
            count = db.execute("SELECT count(*) FROM chunk_embeddings e JOIN document_chunks c ON c.id=e.chunk_id "
                               "WHERE c.document_id=%s", (doc["id"],)).fetchone()[0]
            self.assertEqual(count, 0)
        self.assertEqual((await self.client.post(path, headers=A)).json()["indexed"], 2)


class RecallTests(unittest.TestCase):
    def test_long_table_tail_changes_embedding(self):
        common = "数据结构课程。" * 110
        encoder = local_encoder()
        first, second = encoder.encode([common + "申请期限" * 70, common + "实验地点" * 70])
        self.assertAlmostEqual(float(first @ first), 1.0, places=5)
        self.assertLess(float(first @ second), 0.999)

    def test_fusion_keeps_an_agreement_below_first_place(self):
        keyword = [{"chunk_id": key, "rank": i, "score": 1/i} for i, key in enumerate(("a", "b"), 1)]
        semantic = [{"chunk_id": key, "rank": i, "score": 1/i} for i, key in enumerate(("c", "b"), 1)]
        hit, = fuse(keyword, semantic, limit=1)
        self.assertEqual((hit["chunk_id"], hit["keyword_rank"], hit["vector_rank"]), ("b", 2, 2))
