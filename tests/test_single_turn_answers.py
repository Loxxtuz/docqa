import os
import unittest
from unittest.mock import patch

from api_case import A, B, ROOT, APITestCase
from docqa.chat.answers import INSUFFICIENT
from docqa.chat.ollama import AnswerModelUnavailable, LocalAnswerModel


class SingleTurnTests(APITestCase):
    async def ask(self, query, **fields):
        return await self.client.post(f"/knowledge-bases/{self.base}/ask", headers=A, json={"query": query, **fields})

    async def test_answer_cites_only_selected_document_and_original_revision(self):
        doc = await self.upload("规定.txt", "缓考申请在教务处提交。".encode())
        await self.upload("其他通知.txt", "缓考申请在图书馆提交。".encode())
        with (patch.object(LocalAnswerModel, "select", return_value=[1]),
              patch.object(LocalAnswerModel, "supports", return_value=True)):
            result = (await self.ask("缓考申请在哪里提交？", document_ids=[doc.json()["id"]])).raise_for_status().json()
        self.assertEqual((result["status"], result["answer"]), ("answered", "缓考申请在教务处提交。 [1]"))
        cited, = result["citations"]
        self.assertEqual((cited["number"], cited["quote"], cited["sources"][0]["start_line"]),
                         (1, "缓考申请在教务处提交。", 1))
        job = await self.client.post(doc.headers["location"] + "/reindex", headers=A)
        self.assertEqual((await self.finish_job(job.json()["id"]))["status"], "succeeded")
        saved = (await self.client.get(cited["citation_url"], headers=A)).raise_for_status().json()
        self.assertEqual((saved["revision"], saved["text"]), (cited["revision"], cited["quote"]))
        self.assertEqual((await self.client.get(cited["citation_url"], headers=B)).status_code, 404)

    async def test_insufficient_evidence_and_model_errors(self):
        with patch.object(LocalAnswerModel, "select", side_effect=AssertionError("空库不应调用模型")):
            result = (await self.ask("缓考在哪里申请")).raise_for_status().json()
            self.assertEqual(result, {"status": "insufficient_evidence", "answer": INSUFFICIENT, "citations": []})
            for headers, expected in ((B, 404), ({}, 401)):
                res = await self.client.post(f"/knowledge-bases/{self.base}/ask", headers=headers, json={"query": "缓考"})
                self.assertEqual(res.status_code, expected)
        await self.upload("通知.txt", "缓考申请在教务处提交。".encode())
        for selection, supported in (([99], True), ([1, 1], True), ([1], False)):
            with (patch.object(LocalAnswerModel, "select", return_value=selection) as choose,
                  patch.object(LocalAnswerModel, "supports", return_value=supported)):
                result = (await self.ask("缓考申请截止日期是哪天？")).raise_for_status().json()
                self.assertEqual((result["answer"], result["citations"]), (INSUFFICIENT, []))
                self.assertEqual(choose.call_count, 2)
        with patch.object(LocalAnswerModel, "select", side_effect=AnswerModelUnavailable("模型未启动")):
            self.assertEqual((await self.ask("缓考在哪里申请")).status_code, 503)

    async def test_same_answer_interface_keeps_markdown_lines_and_pdf_pages(self):
        samples = [("教务.md", "# 教务\n\n缓考申请在教务处提交。".encode(), "缓考申请在哪里提交？", "教务处", "start_line", 3),
                   ("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes(),
                    "实验一延期后什么时候提交？", "下周一补交", "page_number", 2)]
        for name, raw, question, expected, key, position in samples:
            with self.subTest(name=name):
                doc = await self.upload(name, raw)

                def select(question, evidence, *, retry):
                    return [next(e["id"] for e in evidence if expected in e["text"])]

                with (patch.object(LocalAnswerModel, "select", side_effect=select),
                      patch.object(LocalAnswerModel, "supports", return_value=True)):
                    result = (await self.ask(question, document_ids=[doc.json()["id"]])).raise_for_status().json()
                citation, = result["citations"]
                source = (await self.client.get(citation["citation_url"], headers=A)).raise_for_status().json()
                self.assertIn(expected, result["answer"])
                self.assertIn(citation["quote"], source["text"])
                self.assertIn(position, [s[key] for s in citation["quote_sources"]])

    @unittest.skipUnless(os.getenv("DOCQA_TEST_OLLAMA") == "1", "设置 DOCQA_TEST_OLLAMA=1 验证本地生成模型")
    async def test_local_model_answers_place_and_declines_missing_deadline(self):
        await self.upload("办事指南.txt", "第一条 缓考申请在教务处提交。\n第二条 图书归还截止日期为六月十日。".encode())
        found = (await self.ask("缓考申请在哪里提交？")).raise_for_status().json()
        self.assertEqual(found["status"], "answered", found)
        self.assertIn("教务处", found["answer"])
        self.assertTrue(found["citations"])
        for citation in found["citations"]:
            saved = (await self.client.get(citation["citation_url"], headers=A)).raise_for_status().json()
            self.assertIn(citation["quote"], saved["text"])
        missing = (await self.ask("缓考申请的截止日期是哪天？")).raise_for_status().json()
        self.assertEqual(missing, {"status": "insufficient_evidence", "answer": INSUFFICIENT, "citations": []})
