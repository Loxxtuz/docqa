from api_case import A, B, APITestCase


class EvidenceNeighborTests(APITestCase):
    async def test_neighbors_are_scoped_versioned_and_optional(self):
        text = "第一条 缓考申请。\n" + "核对姓名。" * 120 + "\n经批准可以延期。\n第二条 退课须另行申请。"
        doc = await self.upload("规定.txt", text.encode())
        await self.upload("另一门课.txt", text.encode())
        body = {"query": "延期", "document_ids": [doc.json()["id"]], "limit": 1}
        url = f"/knowledge-bases/{self.base}/search"
        original, = (await self.client.post(url, headers=A, json=body)).raise_for_status().json()
        self.assertNotIn("neighbors", original)
        hit, = (await self.client.post(url, headers=A, json={**body, "include_neighbors": True})).raise_for_status().json()
        neighbors = hit.pop("neighbors")
        self.assertEqual(hit, original)
        self.assertTrue(neighbors)
        for chunk in neighbors:
            self.assertIn("核对姓名", chunk["text"])
            self.assertNotIn("第二条", chunk["text"])
            self.assertEqual((chunk["document_id"], chunk["revision"]), (hit["document_id"], hit["revision"]))
            cited = (await self.client.get(chunk["citation_url"], headers=A)).raise_for_status().json()
            self.assertEqual((cited["text"], cited["sources"]), (chunk["text"], chunk["sources"]))
            self.assertEqual((await self.client.get(chunk["citation_url"], headers=B)).status_code, 404)
