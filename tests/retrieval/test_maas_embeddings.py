import os
import unittest
from unittest.mock import Mock, patch

import psycopg

from api_case import A, APITestCase
from docqa.infrastructure.settings import get_settings
from docqa.retrieval.embedding import (
    MAAS_DIMENSIONS,
    EmbeddingUnavailable,
    MaaSEncoder,
    active_model_key,
)


def embedding_response(texts):
    result = Mock(status_code=200)
    result.json.return_value = {"data": [
        {"index": i, "embedding": [1.0, *([0.0] * (MAAS_DIMENSIONS - 1))]}
        for i in reversed(range(len(texts)))
    ]}
    return result


class MaaSEncoderTests(unittest.TestCase):
    def test_reads_response_in_input_order_and_detects_invalid_dimensions(self):
        response = embedding_response(["甲", "乙"])
        response.json.return_value["data"][0]["embedding"][0] = 2.0
        with (patch.dict(os.environ, DOCQA_MAAS_API_KEY="test-only"),
              patch("docqa.retrieval.embedding.maas.requests.post", return_value=response) as post):
            vectors = MaaSEncoder().encode(["甲", "乙"])
            self.assertEqual(vectors.shape, (2, MAAS_DIMENSIONS))
            self.assertEqual(vectors[:, 0].tolist(), [1.0, 2.0])
            self.assertEqual(post.call_args.args, (get_settings().embedding.maas.endpoint,))
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-only")
            self.assertEqual(post.call_args.kwargs["json"]["model"], "bge-m3")
            response.json.return_value["data"][0]["embedding"] = [1]
            with self.assertRaisesRegex(EmbeddingUnavailable, "向量"):
                MaaSEncoder().encode(["甲", "乙"])

    def test_forbidden_error_does_not_use_response_body(self):
        response = Mock(status_code=403)
        with (patch.dict(os.environ, DOCQA_MAAS_API_KEY="test-only"),
              patch("docqa.retrieval.embedding.maas.requests.post", return_value=response)):
            with self.assertRaisesRegex(EmbeddingUnavailable, "^MaaS 向量服务返回 HTTP 403$"):
                MaaSEncoder().encode(["甲"])
        response.json.assert_not_called()


class MaaSIndexTests(APITestCase):
    async def test_maas_search_and_local_search_keep_separate_vectors(self):
        upload = await self.upload("通知.md", "# 实验须知\n领取地点为启明楼。".encode())
        path = upload.headers["location"]
        status = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
        self.assertEqual(status["state"], "ready")

        def post(_, **options):
            return embedding_response(options["json"]["input"])

        scoped_search = f"/knowledge-bases/{self.base}/search"
        with (patch.dict(os.environ, DOCQA_EMBEDDING_PROVIDER="maas", DOCQA_MAAS_API_KEY="test-only"),
              patch("docqa.retrieval.embedding.maas.requests.post", side_effect=post) as remote):
            remote_status = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
            self.assertEqual(remote_status["state"], "needs_vectors")
            query = await self.client.post(scoped_search, headers=A, json={"query": "启明楼", "mode": "hybrid"})
            hits = query.raise_for_status().json()
            self.assertEqual(hits[0]["document_id"], upload.json()["id"])
            status = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
            self.assertEqual((status["state"], status["model_key"]), ("ready", active_model_key()))
            self.assertEqual(remote.call_args.kwargs["json"]["input"], ["启明楼"])

        with psycopg.connect() as db:
            local, = db.execute("SELECT DISTINCT vector_dims(embedding) FROM chunk_embeddings").fetchone()
            maas, = db.execute("SELECT DISTINCT vector_dims(embedding) FROM chunk_embeddings_maas").fetchone()
            self.assertEqual((local, maas), (512, 1024))
            db.execute("UPDATE document_chunks SET context = '[]' WHERE document_id=%s", (upload.json()["id"],))
            self.assertEqual(db.execute("SELECT count(*) FROM chunk_embeddings_maas").fetchone()[0], 0)
