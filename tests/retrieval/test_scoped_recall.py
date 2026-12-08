"""从提问到引用，验证候选范围、按需补建和文档权限。"""

import os
from unittest.mock import patch
from uuid import uuid4

from api_case import A, B, APITestCase


class ScopedRecallTests(APITestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 本测试组验证按文档范围查询时的按需向量补建行为。
        env = patch.dict(os.environ, DOCQA_WORKER_BUILD_VECTORS_ON_UPLOAD="false")
        env.start()
        self.addCleanup(env.stop)

    async def search(self, query, **options):
        response = await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A,
                                          json={"query": query, **options})
        return response.raise_for_status().json()

    async def test_limit_applies_within_document_and_citation_matches_hit(self):
        notices = "\n".join(["第一条 退课申请。"] * 18)
        distractor = await self.upload("旧通知.txt", notices.encode())
        target = await self.upload("退课办法.txt", "退课申请请在开学第二周交到教务处，附上课程号和任课教师签名。".encode())
        selected = target.raise_for_status().json()["id"]

        full = await self.search("退课申请", limit=12)
        self.assertEqual([h["document_id"] for h in full], [distractor.json()["id"]] * 12)
        for mode in ("keyword", "vector", "hybrid"):
            with self.subTest(mode=mode):
                hit, = await self.search("退课申请", mode=mode, document_ids=[selected], limit=1)
                self.assertEqual((hit["document_id"], hit["rank"]), (selected, 1))
                channels = ("keyword", "vector") if mode == "hybrid" else (mode,)
                for channel in channels:
                    self.assertEqual(hit[f"{channel}_rank"], 1)
                    self.assertGreater(hit[f"{channel}_score"], 0)
                if mode != "hybrid":
                    self.assertEqual(hit["score"], hit[f"{mode}_score"])
                cited = (await self.client.get(hit["citation_url"], headers=A)).raise_for_status().json()
                self.assertEqual(cited["id"], hit["chunk_id"])
                for field in ("text", "sources", "revision", "document_id"):
                    self.assertEqual(cited[field], hit[field])
                self.assertEqual(cited["sources"][0]["start_line"], 1)
        for item, expected in ((distractor, 0), (target, 1)):
            status = await self.client.get(item.headers["location"] + "/index", headers=A)
            self.assertEqual(status.raise_for_status().json()["vector_chunks"], expected)
        self.assertEqual((await self.client.get(hit["citation_url"], headers=B)).status_code, 404)

        # 整库向量齐全后，选定文档仍能排在其自身范围内的首位。
        full = await self.search("退课申请", mode="vector", limit=12)
        self.assertEqual([h["document_id"] for h in full], [distractor.json()["id"]] * 12)
        with patch.dict(os.environ, DOCQA_VECTOR_STRATEGY="hnsw"):
            for mode in ("vector", "hybrid"):
                hit, = await self.search("退课申请", mode=mode, document_ids=[selected], limit=1)
                self.assertEqual(hit["document_id"], selected)

    async def test_scope_intersection_empty_results_and_validation(self):
        text = "退课申请".encode()
        first = (await self.upload("通知.txt", text)).raise_for_status().json()["id"]
        second = (await self.upload("办法.txt", text)).raise_for_status().json()["id"]
        blank = (await self.upload("空白.txt", b"\n ")).raise_for_status().json()["id"]
        other = await self.client.post("/knowledge-bases", headers=A, json={"name": "另一门课"})
        uploaded = await self.client.post(f"/knowledge-bases/{other.json()['id']}/documents", headers=A,
                                          files={"file": ("通知.txt", text)})
        await self.finish_upload(uploaded)
        foreign = uploaded.raise_for_status().json()["id"]
        unknown = str(uuid4())
        self.assertEqual(await self.search("退课申请", document_ids=None), await self.search("退课申请"))
        for mode in ("keyword", "vector", "hybrid"):
            hits = await self.search("退课申请", mode=mode, document_ids=[first, second, foreign, unknown, first])
            self.assertCountEqual([hit["document_id"] for hit in hits], [first, second])
        # 无有效文档时，查询和补建都无需加载模型。
        with (patch("docqa.services.search.local_encoder") as query_model,
              patch("docqa.services.indexing.local_encoder") as index_model):
            for mode in ("keyword", "vector", "hybrid"):
                self.assertEqual(await self.search("退课申请", mode=mode, document_ids=[blank, foreign, unknown]), [])
            query_model.assert_not_called()
            index_model.assert_not_called()

        url = f"/knowledge-bases/{self.base}/search"
        for ids in ([], ["无效编号"], [first] * 51):
            response = await self.client.post(url, headers=A, json={"query": "退课申请", "document_ids": ids})
            self.assertEqual(response.status_code, 422)
        for query in ("退课申请", "？！"):
            body = {"query": query, "document_ids": [first], "mode": "hybrid"}
            self.assertEqual((await self.client.post(url, headers=B, json=body)).status_code, 404)
            self.assertEqual((await self.client.post(url, json=body)).status_code, 401)
