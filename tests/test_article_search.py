from api_case import A, APITestCase


class ArticleSearchTests(APITestCase):
    async def test_defining_heading_precedes_reference_and_respects_scope(self):
        policy = await self.upload("规定.txt", "第十二条 延期申请应向教务处提交书面申请并附相关证明材料。".encode())
        index = await self.upload("索引.txt", "详见第十二条。".encode())
        url = f"/knowledge-bases/{self.base}/search"
        for mode in ("keyword", "vector", "hybrid"):
            body = {"query": "第十二条", "limit": 1, "mode": mode}
            hits = (await self.client.post(url, headers=A, json=body)).raise_for_status().json()
            self.assertEqual(hits[0]["document_id"], policy.json()["id"], mode)
            body["document_ids"] = [index.json()["id"]]
            hits = (await self.client.post(url, headers=A, json=body)).raise_for_status().json()
            self.assertEqual(hits[0]["document_id"], index.json()["id"], mode)
