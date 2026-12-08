"""验证会话持久化、历史消息顺序、幂等重放、引用预览、权限隔离与删文档脱敏。"""

from unittest.mock import patch

import psycopg

from api_case import A, B, ROOT, APITestCase
from docqa.chat.answers import INSUFFICIENT
from docqa.chat.ollama import AnswerModelUnavailable, LocalAnswerModel
from documents.test_docx_parser import build_docx


class SessionPersistenceTests(APITestCase):
    async def test_session_crud_filtering_and_ownership_isolation(self):
        # 其他用户无法在当前用户的知识库中创建会话。
        self.assertEqual(
            (await self.client.post("/sessions", headers=B, json={"knowledge_base_id": self.base})).status_code,
            404,
        )
        self.assertEqual(
            (await self.client.post("/sessions", json={"knowledge_base_id": self.base})).status_code,
            401,
        )

        other_kb = (await self.client.post("/knowledge-bases", headers=A, json={"name": "数据库原理"})).raise_for_status().json()["id"]
        first = (await self.client.post(
            "/sessions",
            headers=A,
            json={"knowledge_base_id": self.base, "title": "实验答疑", "description": "记录提交规范"},
        )).raise_for_status()
        self.assertEqual(first.status_code, 201)
        s1 = first.json()
        self.assertEqual(first.headers["location"], f"/sessions/{s1['id']}")
        self.assertEqual((s1["title"], s1["description"], s1["message_count"]), ("实验答疑", "记录提交规范", 0))

        second = (await self.client.post(
            "/sessions",
            headers=A,
            json={"knowledge_base_id": other_kb, "title": "SQL 练习"},
        )).raise_for_status().json()

        listed = (await self.client.get("/sessions", headers=A)).raise_for_status().json()
        self.assertEqual({item["id"] for item in listed}, {s1["id"], second["id"]})

        filtered = (await self.client.get(f"/sessions?knowledge_base_id={self.base}", headers=A)).raise_for_status().json()
        self.assertEqual([item["id"] for item in filtered], [s1["id"]])

        # 更新标题和说明。
        updated = (await self.client.patch(
            f"/sessions/{s1['id']}",
            headers=A,
            json={"title": "实验报告答疑", "description": "含补交说明"},
        )).raise_for_status().json()
        self.assertEqual((updated["title"], updated["description"]), ("实验报告答疑", "含补交说明"))

        # 用户 B 与未登录请求均不可读取、修改或删除用户 A 的会话。
        for method, url in (
            ("GET", f"/sessions/{s1['id']}"),
            ("PATCH", f"/sessions/{s1['id']}"),
            ("DELETE", f"/sessions/{s1['id']}"),
            ("GET", f"/sessions/{s1['id']}/messages"),
        ):
            kwargs = {"json": {"title": "越权"}} if method == "PATCH" else {}
            self.assertEqual((await self.client.request(method, url, headers=B, **kwargs)).status_code, 404)
            self.assertEqual((await self.client.request(method, url, **kwargs)).status_code, 401)

        self.assertEqual((await self.client.delete(f"/sessions/{s1['id']}", headers=A)).status_code, 204)
        self.assertEqual((await self.client.get(f"/sessions/{s1['id']}", headers=A)).status_code, 404)

    async def test_stateful_turns_auto_title_idempotency_and_citations_across_formats(self):
        pdf = await self.upload("实验手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())
        docx = await self.upload(
            "教室通知.docx",
            build_docx("<w:p><w:r><w:t>答辩教室调整为明德楼 405 室。</w:t></w:r></w:p>"),
        )
        session = (await self.client.post("/sessions", headers=A, json={"knowledge_base_id": self.base})).raise_for_status().json()
        sid = session["id"]
        self.assertEqual(session["title"], "")

        def select(_question, evidence, *, retry):
            for keyword in ("下周一补交", "明德楼 405 室"):
                for item in evidence:
                    if keyword in item["text"]:
                        return [item["id"]]
            return []

        # 第一轮提问：自动用首句填充会话标题，并落库用户/助手消息及 PDF 引用。
        with (
            patch.object(LocalAnswerModel, "select", side_effect=select) as mocked_select,
            patch.object(LocalAnswerModel, "supports", return_value=True),
        ):
            r1 = await self.client.post(
                f"/sessions/{sid}/messages",
                headers={**A, "Idempotency-Key": "req-turn-1"},
                json={"query": "延期后最晚哪天补交？", "document_ids": [pdf.json()["id"]]},
            )
            self.assertEqual(r1.status_code, 201, r1.text)
            turn1 = r1.json()
            self.assertEqual(turn1["request_id"], "req-turn-1")
            self.assertEqual(turn1["user_message"]["sequence"], 1)
            self.assertEqual(turn1["assistant_message"]["sequence"], 2)
            self.assertEqual(turn1["assistant_message"]["status"], "answered")
            self.assertEqual(turn1["assistant_message"]["retrieval_status"], "hit")
            self.assertGreaterEqual(turn1["assistant_message"]["evidence_count"], 1)
            self.assertIsNotNone(turn1["assistant_message"]["latency_ms"])
            self.assertEqual(mocked_select.call_count, 1)

            # 相同 Idempotency-Key 重试返回 200 和原消息，不再调用模型。
            replay = await self.client.post(
                f"/sessions/{sid}/messages",
                headers={**A, "Idempotency-Key": "req-turn-1"},
                json={"query": "延期后最晚哪天补交？", "document_ids": [pdf.json()["id"]]},
            )
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json()["assistant_message"]["id"], turn1["assistant_message"]["id"])
            self.assertEqual(mocked_select.call_count, 1)

            # 相同 Idempotency-Key 换用不同问题返回 409。
            conflict = await self.client.post(
                f"/sessions/{sid}/messages",
                headers={**A, "Idempotency-Key": "req-turn-1"},
                json={"query": "完全不同的问题"},
            )
            self.assertEqual(conflict.status_code, 409)

        # 会话自动获得首问标题，且第二轮提问不覆盖已有标题。
        after_first = (await self.client.get(f"/sessions/{sid}", headers=A)).raise_for_status().json()
        self.assertEqual(after_first["title"], "延期后最晚哪天补交？")
        self.assertEqual(after_first["message_count"], 2)

        # 第二轮提问命中 DOCX，核对单条引用接口和 preview_url。
        with (
            patch.object(LocalAnswerModel, "select", side_effect=select),
            patch.object(LocalAnswerModel, "supports", return_value=True),
        ):
            r2 = await self.client.post(
                f"/sessions/{sid}/messages",
                headers=A,
                json={"query": "答辩教室在哪里？", "document_ids": [docx.json()["id"]], "request_id": "req-turn-2"},
            )
        self.assertEqual(r2.status_code, 201)
        turn2 = r2.json()
        self.assertEqual((turn2["user_message"]["sequence"], turn2["assistant_message"]["sequence"]), (3, 4))
        self.assertEqual((await self.client.get(f"/sessions/{sid}", headers=A)).json()["title"], "延期后最晚哪天补交？")

        msg2_id = turn2["assistant_message"]["id"]
        cite = (await self.client.get(f"/messages/{msg2_id}/citations/1", headers=A)).raise_for_status().json()
        self.assertFalse(cite["source_deleted"])
        self.assertIn("明德楼 405 室", cite["quote"])
        self.assertIn("/blocks?", cite["preview_url"])
        preview = (await self.client.get(cite["preview_url"], headers=A)).raise_for_status().json()
        self.assertIn("明德楼 405 室", preview["blocks"][0]["text"])
        self.assertEqual((await self.client.get(f"/messages/{msg2_id}/citations/1", headers=B)).status_code, 404)

        # 分页读取历史消息，保持严格顺序。
        history = (await self.client.get(f"/sessions/{sid}/messages", headers=A)).raise_for_status().json()
        self.assertEqual([m["sequence"] for m in history], [1, 2, 3, 4])
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "user", "assistant"])
        tail = (await self.client.get(f"/sessions/{sid}/messages?offset=2&limit=2", headers=A)).raise_for_status().json()
        self.assertEqual([m["sequence"] for m in tail], [3, 4])

    async def test_deleted_document_redacts_citation_but_keeps_answer_and_handles_model_errors(self):
        doc = await self.upload("规章.txt", "缓考申请表须提交至教务处 108 室。".encode())
        session = (await self.client.post("/sessions", headers=A, json={"knowledge_base_id": self.base})).raise_for_status().json()
        sid = session["id"]

        # 模型不可用时返回 503 且不写入脏消息，恢复后可用同一 request_id 成功提交。
        with patch.object(LocalAnswerModel, "select", side_effect=AnswerModelUnavailable("Ollama 未运行")):
            failed = await self.client.post(
                f"/sessions/{sid}/messages",
                headers={**A, "Idempotency-Key": "req-retry-after-503"},
                json={"query": "缓考申请表交到哪里？"},
            )
        self.assertEqual(failed.status_code, 503)
        self.assertEqual((await self.client.get(f"/sessions/{sid}/messages", headers=A)).json(), [])

        with (
            patch.object(LocalAnswerModel, "select", return_value=[1]),
            patch.object(LocalAnswerModel, "supports", return_value=True),
        ):
            ok = (await self.client.post(
                f"/sessions/{sid}/messages",
                headers={**A, "Idempotency-Key": "req-retry-after-503"},
                json={"query": "缓考申请表交到哪里？"},
            )).raise_for_status().json()
        msg_id = ok["assistant_message"]["id"]

        # 无证据问题落库固定回复与空引用。
        no_hit = (await self.client.post(
            f"/sessions/{sid}/messages",
            headers=A,
            json={"query": "食堂几点开门？"},
        )).raise_for_status().json()
        self.assertEqual(no_hit["assistant_message"]["status"], "insufficient_evidence")
        self.assertEqual(no_hit["assistant_message"]["content"], INSUFFICIENT)
        self.assertEqual(no_hit["assistant_message"]["citations"], [])

        # 删除源文档后：历史回答文本保留，引用标为 source_deleted=True 且不再暴露摘录或预览地址。
        self.assertEqual((await self.client.delete(doc.headers["location"], headers=A)).status_code, 204)
        redacted = (await self.client.get(f"/messages/{msg_id}/citations/1", headers=A)).raise_for_status().json()
        self.assertTrue(redacted["source_deleted"])
        self.assertNotIn("quote", redacted)
        self.assertEqual(redacted["quote_sources"], [])
        self.assertEqual(redacted["sources"], [])
        self.assertNotIn("citation_url", redacted)
        self.assertNotIn("preview_url", redacted)

        messages = (await self.client.get(f"/sessions/{sid}/messages", headers=A)).raise_for_status().json()
        assistant = next(m for m in messages if m["id"] == msg_id)
        self.assertIn("教务处 108 室", assistant["content"])
        self.assertTrue(assistant["citations"][0]["source_deleted"])

        # 删除会话级联清理全部消息与引用。
        self.assertEqual((await self.client.delete(f"/sessions/{sid}", headers=A)).status_code, 204)
        with psycopg.connect() as db:
            msg_count = db.execute("SELECT count(*) FROM chat_messages WHERE session_id = %s", (sid,)).fetchone()[0]
            cite_count = db.execute("SELECT count(*) FROM message_citations WHERE message_id = %s", (msg_id,)).fetchone()[0]
            self.assertEqual((msg_count, cite_count), (0, 0))
