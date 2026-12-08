"""验证召回中的完整编号、原词优先和重复片段补位。"""

from unittest import TestCase
from unittest.mock import patch

from api_case import A, APITestCase
from docqa.retrieval.embeddings import local_encoder
from docqa.retrieval.keywords import alternative_queries, analyze_query
from docqa.retrieval.recall import recall, recall_keywords
from docqa.retrieval.references import reference_spellings


class QueryAnalysisTests(TestCase):
    def test_reference_aliases_preserve_other_identifiers(self):
        for arabic, chinese in (("0", "零"), ("10", "十"), ("11", "十一"), ("110", "一百一十"),
                                ("1005", "一千零五"), ("9999", "九千九百九十九")):
            with self.subTest(arabic=arabic):
                self.assertIn("第" + arabic + "条", reference_spellings("第" + chinese + "条"))
                self.assertIn("第" + chinese + "条", reference_spellings("第" + arabic + "条"))
        for value in ("步骤01", "实验十十", "第10000条"):
            self.assertEqual(reference_spellings(value), (value,))
        self.assertEqual(analyze_query("實驗 １２ 步驟1.5 CS-021").identifiers, ("实验12", "1.5", "cs-021"))
        self.assertEqual(list(alternative_queries(analyze_query("开学时间和上课时间"))), [])

    def test_variants_share_one_rank_per_chunk_and_keep_original_first(self):
        calls = []

        def search(query, limit):
            calls.append(query.text)
            if query.text == "毕设 课时":
                return [{"chunk_id": "a", "rank": 1, "score": 0.2}]
            if query.text == "毕业设计 课时":
                return [{"chunk_id": "b", "rank": 1, "score": 0.9}]
            return [{"chunk_id": "a", "rank": 1, "score": 0.95}, {"chunk_id": "b", "rank": 2, "score": 0.4}]

        query = analyze_query("毕设 课时")
        hits = recall_keywords(query, 3, search)
        self.assertEqual([(h["chunk_id"], h["rank"]) for h in hits], [("a", 1), ("b", 2)])
        self.assertGreater(hits[0]["score"], hits[1]["score"])
        self.assertCountEqual(calls, ["毕设 课时", "毕业设计 学时", "毕业设计 课时", "毕设 学时"])
        calls.clear()
        recall_keywords(query, 1, search)
        self.assertEqual(calls, ["毕设 课时"])

    def test_identical_instructions_in_different_sections_keep_both_citations(self):
        candidates = [{"chunk_id": key, "rank": key, "score": 1 / key} for key in (1, 2, 3)]

        def hydrate(rows):
            hits = []
            for row in rows:
                section = "物理实验" if row["chunk_id"] < 3 else "化学实验"
                heading = {"kind": "heading", "text": section, "source": {"start_line": row["chunk_id"]}}
                hits.append({**row, "kind": "text", "text": "请携带手册。", "document_id": "d", "context": [heading]})
            return hits

        hits = recall("hybrid", 2, keyword=lambda limit: candidates, vector=lambda limit: [], hydrate=hydrate)
        self.assertEqual([(hit["rank"], hit["chunk_id"]) for hit in hits], [(1, 1), (2, 3)])


class RecallQualityTests(APITestCase):
    async def search(self, query, mode, **options):
        response = await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A,
                                          json={"query": query, "mode": mode, **options})
        return response.raise_for_status().json()

    async def test_equivalent_reference_in_scope_and_decimal_step(self):
        original = "實驗二十二 熱電偶\n步驟三 校準\n記錄校準時間。"
        doc = (await self.upload("手冊.txt", original.encode())).raise_for_status().json()["id"]
        await self.upload("其他.txt", "实验二十二 步骤四 另一套校准方法。\n步骤1.5 独立小节。".encode())
        for mode in ("keyword", "vector", "hybrid"):
            with self.subTest(mode=mode):
                hits = await self.search("實驗22 步驟３", mode, document_ids=[doc])
                self.assertTrue(hits)
                self.assertIn("校準", hits[0]["text"])
                self.assertEqual(await self.search("实验22 步骤4", mode, document_ids=[doc]), [])
                self.assertEqual(await self.search("步骤一", mode), [])
                self.assertEqual(await self.search("实验二百二十", mode), [])

    async def test_hybrid_refills_repeated_passages_once_and_preserves_sources(self):
        copies = ["第一条 奖学金申请。"] * 20
        text = "\n".join(copies + ["第二条 奖学金申请需附成绩单。"])
        doc = (await self.upload("奖学金.txt", text.encode())).raise_for_status().json()["id"]
        await self.upload("新通知.txt", "第一条 奖学金申请。".encode())
        with patch("docqa.services.search.local_encoder", wraps=local_encoder) as query_model:
            hits = await self.search("奖学金申请", "hybrid", limit=2, document_ids=[doc])
            query_model.assert_called_once()
        self.assertEqual([h["rank"] for h in hits], [1, 2])
        hit = next(h for h in hits if "成绩单" in h["text"])
        self.assertGreater(hit["keyword_rank"], 12)
        cited = (await self.client.get(hit["citation_url"], headers=A)).raise_for_status().json()
        self.assertEqual(cited["sources"][0]["start_line"], 21)
        hits = await self.search("奖学金申请", "hybrid", limit=5)
        self.assertEqual(len(hits), 3)
        self.assertEqual(len({h["document_id"] for h in hits}), 2)
