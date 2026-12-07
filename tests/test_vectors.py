"""向量索引的可重入性、归属、删除和模型不可用处理。"""

import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

from api_case import A, B, ROOT, APITestCase


class VectorAPITests(APITestCase):
    async def test_lifecycle_and_modes(self):
        data = (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes()
        record = (await self.upload("手册.pdf", data)).json()
        prefix = f"/knowledge-bases/{self.base}"
        self.assertEqual((await self.client.post(prefix + "/vector-index", headers=B)).status_code, 404)
        for written in (2, 0):
            response = await self.client.post(prefix + "/vector-index", headers=A)
            self.assertEqual(response.raise_for_status().json(), {"indexed": written})

        other = (await self.client.post("/knowledge-bases", headers=A, json={"name":"别的课程"})).json()["id"]
        await self.client.post(f"/knowledge-bases/{other}/documents", headers=A, files={"file":("手册.pdf", data)})
        for mode in ("vector", "hybrid"):
            body = {"mode":mode, "query":"老师同意晚交，最迟哪天交上去"}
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
            failed = await self.client.post(url, headers=A, json={"query":"延期","mode":"vector"})
            self.assertEqual(failed.status_code, 503)
            hits = await self.client.post(url, headers=A, json={"query":"延期"})
            self.assertTrue(hits.raise_for_status().json())
