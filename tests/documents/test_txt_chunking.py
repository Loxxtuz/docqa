"""验证 TXT 分片边界、原文位置、历史数据补分片和关键词检索。"""

import asyncio
import unittest
from unittest.mock import patch

import psycopg

from api_case import A, B, APITestCase
from docqa.documents.models import MAX_TEXT_CHARS
from docqa.documents.text import TEXT_CHUNK_VERSION, split_text


class TextChunkTests(unittest.TestCase):
    def test_compact_rules_and_nested_chinese_outline(self):
        text = ("第一条学生须按时报到。\n第二条申请延期须提交证明。\n"
                "一、申请条件\n（一）在校生\n凭学生证办理。\n按第一条办理。\n第一条规定的材料须备齐。\n"
                "二、办理时限\n五日。")
        chunks = list(split_text(text))
        self.assertEqual([[h.text for h in c.context] for c in chunks], [
            ["第一条"], ["第二条"], ["第二条", "一、申请条件", "（一）在校生"], ["第二条", "二、办理时限"],
        ])
        self.assertEqual(chunks[-2].sources[0].end_line, 7)
        self.assert_sources(text, chunks)

    def assert_sources(self, text, chunks):
        previous = 0
        for chunk in chunks:
            source, = chunk.sources
            self.assertLessEqual(len(chunk.text), MAX_TEXT_CHARS)
            self.assertLessEqual(previous, source.start_offset)
            self.assertFalse(text[previous:source.start_offset].strip())
            excerpts = [(chunk.text, source)] + [(h.text, h.source) for h in chunk.context]
            for value, loc in excerpts:
                self.assertEqual(text[loc.start_offset:loc.end_offset], value)
                self.assertEqual(loc.start_line, text.count("\n", 0, loc.start_offset) + 1)
                self.assertEqual(loc.end_line, text.count("\n", 0, loc.end_offset) + 1)
            previous = source.end_offset
        self.assertFalse(text[previous:].strip())

    def test_boundaries_and_exact_source_ranges(self):
        short = "通知\n提交报告。"
        paragraph = "甲" * 285 + "。" + "乙" * 301
        repeated = "🧪" * 1025
        text = f"  {short}\n  \t\n{paragraph}\n{repeated}\n"
        chunks = list(split_text(text))
        self.assertEqual([c.text for c in chunks], [
            short + "\n  \t\n" + "甲" * 285 + "。", "乙" * 301, "🧪" * 512, "🧪" * 512, "🧪",
        ])
        self.assertEqual([(c.sources[0].start_line, c.sources[0].end_line) for c in chunks],
                         [(1, 4), (4, 4), (5, 5), (5, 5), (5, 5)])
        self.assert_sources(text, chunks)

    def test_short_paragraphs_and_empty_text(self):
        text = "课程安排\n\n下周有实验\n  交报告\t并签名"
        chunk, = split_text(text)
        self.assertEqual(chunk.text, text)
        self.assertEqual((chunk.sources[0].start_line, chunk.sources[0].end_line), (1, 4))
        self.assertEqual(list(split_text("")), [])
        self.assertEqual(list(split_text(" \n\t" * 600)), [])

    def test_articles_preserve_exceptions_and_reset_the_chapter(self):
        text = ("第一章 考勤\n  第一节 请假\n　第一条 提交申请。\n经批准可延期。\n第二条 复课须销假。\n"
                "第二章 学籍\n  第一條：申請時附成績單。")
        chunks = list(split_text(text))
        self.assertEqual([[h.text for h in c.context] for c in chunks], [
            ["第一章 考勤", "第一节 请假", "第一条"], ["第一章 考勤", "第一节 请假", "第二条"],
            ["第二章 学籍", "第一條"],
        ])
        self.assertEqual(chunks[0].sources[0].end_line, 4)
        self.assertEqual(chunks[1].text, "第二条 复课须销假。")
        self.assert_sources(text, chunks)

    def test_experiments_and_long_steps(self):
        text = ("实验一 电路测量\n步骤一 校准\n" + "甲" * 280 + "。" + "乙" * 340 +
                "\n步骤二 读数\n记录电压。\n實驗二 熱傳導\n步驟一 校準\n記錄溫度。")
        chunks = list(split_text(text))
        self.assertEqual([[h.text for h in c.context] for c in chunks], [
            ["实验一 电路测量", "步骤一 校准"], ["实验一 电路测量", "步骤一 校准"],
            ["实验一 电路测量", "步骤二 读数"], ["實驗二 熱傳導", "步驟一 校準"],
        ])
        self.assertTrue(chunks[0].text.endswith("甲。"))
        self.assertEqual(chunks[1].text, "乙" * 340)
        self.assert_sources(text, chunks)

    def test_only_explicit_question_answer_pairs_open_a_section(self):
        preamble = "按第二条办理。\n第一条记录如下\n步骤1.5 的说明\n3.5 学分\n问：这是示例？\n另见附录。"
        text = preamble + "\n  問：如何補交？\n\t\n答：交到教務處。\nQ: Where to apply?\nA: Student office."
        chunks = list(split_text(text))
        self.assertEqual(chunks[0].text, preamble)
        self.assertEqual([[h.text for h in c.context] for c in chunks],
                         [[], ["問：如何補交？"], ["Q: Where to apply?"]])
        self.assert_sources(text, chunks)

    def test_exact_budget_followed_by_another_section(self):
        first = "第一条 " + "甲" * (MAX_TEXT_CHARS - len("第一条 "))
        text = first + "  \n\n第二条 签到。"
        chunks = list(split_text(text))
        self.assertEqual([c.text for c in chunks], [first, "第二条 签到。"])
        self.assert_sources(text, chunks)


class TextChunkAPITests(APITestCase):
    async def test_v1_upgrade_finds_late_answer_by_question_and_keeps_both_sources(self):
        question = "问：缓考材料如何提交？"
        first = question + "\n答：" + "请核对姓名。" * 50
        last = "纸质材料送至教务处。" + "请保留回执。" * 45
        text = first + "\n" + last
        response = await self.upload("缓考问答.txt", text.encode())
        path = response.headers["location"]
        original = (await self.client.get(path + "/chunks", headers=A)).json()
        self.assertEqual([c["text"] for c in original], [first, last])

        # 这个样例在两版中的正文边界相同。还原旧版的空上下文，用同一条查询对照。
        document_id = response.json()["id"]
        with psycopg.connect() as db:
            db.execute("UPDATE document_chunks SET context = '[]' WHERE document_id = %s", (document_id,))
            db.execute("UPDATE documents SET chunk_version = 1 WHERE id = %s", (document_id,))
        search = f"/knowledge-bases/{self.base}/search"
        query = {"query": "缓考 教务处"}
        before = await self.client.post(search, headers=A, json=query)
        self.assertEqual(before.raise_for_status().json(), [])

        with patch("docqa.services.documents.parse_text", side_effect=AssertionError("重复解码原件")):
            await self.parse(path)
            rebuilt = (await self.client.get(path + "/chunks", headers=A)).raise_for_status().json()
        self.assertTrue({c["id"] for c in original}.isdisjoint(c["id"] for c in rebuilt))
        hit, = (await self.client.post(search, headers=A, json=query)).raise_for_status().json()
        self.assertEqual((hit["chunk_id"], hit["text"]), (rebuilt[1]["id"], last))
        self.assertEqual(hit["sources"], [{"start_line": 3, "end_line": 3,
                                         "start_offset": len(first) + 1, "end_offset": len(text)}])
        self.assertEqual(hit["context"], [{"kind": "heading", "text": question, "source": {
            "start_line": 1, "end_line": 1, "start_offset": 0, "end_offset": len(question),
        }}])
        await self.parse(path)
        parsed = await self.metadata(response)
        self.assertEqual(parsed["chunk_version"], TEXT_CHUNK_VERSION)
        self.assertEqual((await self.client.get(path + "/chunks", headers=A)).json(), rebuilt)

    async def test_upload_search_reparse_and_delete(self):
        raw = "課程\r\n\r\n提交報告。".encode("big5")
        uploaded = await self.client.post(self.files, params={"encoding": "big5"}, headers=A,
                                          files={"file": ("教務.txt", raw)})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        await self.finish_upload(uploaded)
        self.assertEqual((await self.metadata(uploaded))["chunk_version"], TEXT_CHUNK_VERSION)
        path = uploaded.headers["location"]
        chunks_url = path + "/chunks"
        search_url = f"/knowledge-bases/{self.base}/search"
        chunks = (await self.client.get(chunks_url, headers=A)).json()
        chunk, = chunks
        self.assertEqual(chunk["text"], "課程\n\n提交報告。")
        self.assertEqual(chunk["sources"], [{"start_line": 1, "end_line": 3, "start_offset": 0,
                                             "end_offset": len(chunk["text"])}])
        hits = (await self.client.post(search_url, headers=A, json={"query": "課程"})).json()
        hit, = hits
        self.assertEqual((hit["chunk_id"], hit["sources"]), (chunk["id"], chunk["sources"]))
        self.assertEqual((await self.client.get(chunks_url, headers=B)).status_code, 404)
        self.assertEqual((await self.client.get(chunks_url)).status_code, 401)
        for charset, status in (("utf-8", "failed"), ("big5", "succeeded")):
            parsed = await self.parse(path, encoding=charset)
            self.assertEqual(parsed["status"], status)
            self.assertEqual((await self.client.get(chunks_url, headers=A)).json(), chunks)
        changed = await self.parse(path, encoding="gb18030")
        self.assertEqual(changed["status"], "succeeded")
        new, = (await self.client.get(chunks_url, headers=A)).json()
        self.assertNotEqual(new["id"], chunk["id"])
        self.assertEqual(new["text"], raw.decode("gb18030").replace("\r\n", "\n"))
        self.assertEqual((await self.client.post(search_url, headers=A, json={"query": "課程"})).json(), [])
        self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
        self.assertEqual((await self.client.get(chunks_url, headers=A)).status_code, 404)
        with psycopg.connect() as db:
            count = db.execute("SELECT count(*) FROM document_chunks WHERE document_id = %s", (uploaded.json()["id"],))
            self.assertEqual(count.fetchone()[0], 0)

    async def test_concurrent_backfill_pagination_and_blank_text(self):
        uploaded = await self.upload("长行.txt", ("条款" * 700).encode())
        path = uploaded.headers["location"]
        document_id = uploaded.json()["id"]
        with psycopg.connect() as db:
            db.execute("DELETE FROM document_chunks WHERE document_id = %s", (document_id,))
            db.execute("UPDATE documents SET chunk_version = NULL WHERE id = %s", (document_id,))
        with patch("docqa.services.documents.parse_text", side_effect=AssertionError("重复解码原件")):
            await self.parse(path)
            first, second = await asyncio.gather(*(self.client.get(path + "/chunks", headers=A) for _ in range(2)))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual((await self.metadata(uploaded))["chunk_version"], TEXT_CHUNK_VERSION)
        self.assertEqual([chunk["chunk_number"] for chunk in first.json()], [1, 2, 3])
        later = await self.client.get(path + "/chunks?offset=1&limit=1", headers=A)
        self.assertEqual(later.json(), first.json()[1:2])
        blank = await self.upload("空白.txt", b"\r\n \t")
        self.assertEqual((await self.metadata(blank))["parse_status"], "no_text")
        self.assertEqual((await self.metadata(blank))["chunk_version"], TEXT_CHUNK_VERSION)
        self.assertEqual((await self.client.get(blank.headers["location"] + "/chunks", headers=A)).json(), [])
