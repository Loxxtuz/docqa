"""通过真实 PDF、ASGI 和 PostgreSQL 验证索引与检索。"""

import psycopg

from api_case import A, B, ROOT, APITestCase


class SearchAPITests(APITestCase):
    async def test_keyword_search_pdf_lifecycle(self):
        search_url = f"/knowledge-bases/{self.base}/search"

        async def search(query, limit=5):
            response = await self.client.post(search_url, headers=A, json={"query": query, "limit": limit})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        pdf = (ROOT / "tests/fixtures/pdf-layouts.pdf").read_bytes()
        other = (await self.client.post("/knowledge-bases", headers=A, json={"name": "另一门课"})).json()["id"]
        await self.finish_upload(await self.client.post(f"/knowledge-bases/{other}/documents", headers=A, files={"file": ("同名.pdf", pdf)}))
        uploaded = await self.upload("同名.pdf", pdf)
        path = uploaded.headers["location"]
        hits = await search("数据结构 学分")
        self.assertEqual(len(hits), 1)
        hit = hits[0]
        self.assertEqual((hit["document_id"], hit["filename"]), (uploaded.json()["id"], "同名.pdf"))
        self.assertIn("数据结构\t3.5\t56", hit["text"])
        self.assertEqual((hit["sources"][0]["page_number"], hit["sources"][0]["row_number"]), (2, 2))
        self.assertEqual(hit["context"][-1]["text"], "培养方案课程表")
        spoken = await search("请问数据结构有多少学分？")
        self.assertEqual([h["document_id"] for h in spoken], [uploaded.json()["id"]])
        self.assertEqual(len(await search("培养方案课程表")), 2)
        self.assertEqual(len(await search("学分", 1)), 1)
        self.assertEqual(await search("天文学望远镜"), [])
        self.assertEqual(await search("？！"), [])
        body = {"query": "学分"}
        self.assertEqual((await self.client.post(search_url, headers=B, json=body)).status_code, 404)
        self.assertEqual((await self.client.post(search_url, json=body)).status_code, 401)
        self.assertEqual((await self.client.post(search_url, headers=A, json={"query": " "})).status_code, 422)
        await self.client.patch(path, headers=A, json={"filename": "新名称.pdf"})
        self.assertEqual((await search("数据结构"))[0]["filename"], "新名称.pdf")
        await self.client.delete(path, headers=A)
        self.assertEqual(await search("数据结构"), [])

    async def test_keyword_search_manual_and_historical_chunks(self):
        url = f"/knowledge-bases/{self.base}/search"
        doc = (await self.upload("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())).json()
        hits = (await self.client.post(url, headers=A, json={"query": "实验一 延期"})).json()
        self.assertIn("下周一补交", hits[0]["text"])
        self.assertEqual(hits[0]["sources"][-1]["page_number"], 2)
        # 模拟历史片段，验证迁移会为旧行补索引，且后续修改自动生效。
        with psycopg.connect() as db:
            db.execute("DROP INDEX document_chunks_keyword_gin")
            db.execute("ALTER TABLE document_chunks DROP COLUMN keyword_terms")
            db.execute("UPDATE document_chunks SET text = '课程 CS-101' WHERE id = %s", (hits[0]["chunk_id"],))
            db.execute((ROOT / "backend/migrations/007_pdf_keyword_search.sql").read_text())
        for query in ("CS-101", "ｃｓ－１０１"):
            records = (await self.client.post(url, headers=A, json={"query": query})).json()
            self.assertEqual([r["document_id"] for r in records], [doc["id"]])
        self.assertEqual((await self.client.post(url, headers=A, json={"query": "CS-10"})).json(), [])

    async def test_questions_against_three_pdfs(self):
        for name in ("pdf-layouts.pdf", "lab-manual.pdf", "image-only.pdf"):
            uploaded = await self.upload(name, (ROOT / "tests/fixtures" / name).read_bytes())
            self.assertEqual((await self.metadata(uploaded))["parse_status"], "parsed", name)
        # 目标用文件、物理页和原文摘录标注，避免只检查结果数量。
        cases = [
            ("数据结构 学分", "pdf-layouts.pdf", 2, "数据结构\t3.5\t56"),
            ("实验一 延期", "lab-manual.pdf", 2, "下周一补交"),
            ("申请期限", "pdf-layouts.pdf", 4, "申请期限为15日"),
            ("请问数据结构有多少学分？", "pdf-layouts.pdf", 2, "数据结构\t3.5\t56"),
            ("实验报告在哪里提交？", "pdf-layouts.pdf", 3, "提交地点"),
            ("延期之后什么时候补交实验报告？", "lab-manual.pdf", 2, "下周一补交"),
            ("课程表中信息检索的学时是多少？", "pdf-layouts.pdf", 2, "信息检索\t2.0\t32"),
            ("scanned notes", "image-only.pdf", 1, "Scanned lab notes"),
        ]
        url = f"/knowledge-bases/{self.base}/search"
        for query, filename, page, quote in cases:
            with self.subTest(query=query):
                hits = (await self.client.post(url, headers=A, json={"query": query})).raise_for_status().json()
                self.assertGreater(len(hits), 0)
                self.assertEqual([h["rank"] for h in hits], list(range(1, len(hits) + 1)))
                self.assertEqual(hits[0]["filename"], filename)
                self.assertIn(quote, hits[0]["text"])
                self.assertIn(page, [s["page_number"] for s in hits[0]["sources"]])
        for query in ("天文学望远镜", "CS-999 学分", "请问CS-999有多少学分？", "请问实验二在哪里提交？",
                      "请问有多少13.5学分的课程？", "请问？"):
            with self.subTest(query=query):
                result = await self.client.post(url, headers=A, json={"query": query})
                self.assertEqual(result.raise_for_status().json(), [])
