import codecs
from hashlib import sha256
import unittest
from uuid import uuid4

import psycopg

from api_case import A, B, APITestCase
from docqa.documents.chunking import MAX_TEXT_CHARS
from docqa.documents.markdown import split_markdown


class MarkdownChunkTests(unittest.TestCase):
    def checked(self, text):
        chunks = list(split_markdown(text))
        cursor = 0
        for chunk in chunks:
            ref, = chunk.sources
            self.assertFalse(text[cursor:ref.start_offset].strip())
            cursor = ref.end_offset
            self.assertLessEqual(len(chunk.text), MAX_TEXT_CHARS)
            for value, loc in [(chunk.text, ref), *((h.text, h.source) for h in chunk.context)]:
                self.assertEqual(text[loc.start_offset:loc.end_offset], value)
                self.assertEqual(loc.start_line, text.count("\n", 0, loc.start_offset) + 1)
                self.assertEqual(loc.end_line, text.count("\n", 0, loc.end_offset - 1) + 1)
        self.assertFalse(text[cursor:].strip())
        return chunks

    def test_headings_fences_frontmatter_and_nested_blocks(self):
        text = ("---\ntitle: 元数据\n# 注释\n---\n课程手册\n=====\n### 实验 ###\n"
                "~~~~text\n# 代码\n~~~\n    保留缩进\n~~~~\n> # 引用里的标题\n"
                "- [资料](https://example.org)\n## 复习\n```\n# 未闭合代码围栏\n")
        chunks = self.checked(text)
        code = next(c for c in chunks if "保留缩进" in c.text)
        self.assertEqual([h.text for h in code.context], ["课程手册", "实验"])
        self.assertTrue(code.text.startswith("~~~~") and code.text.endswith("~~~~"))
        self.assertEqual([h.text for h in chunks[-1].context], ["课程手册", "复习"])

    def test_long_tables_lines_and_unstructured_text(self):
        text = "# 课程\n\n| 课程 | 学时 |\n| --- | --- |\n" + "| 数据结构 | 56 |\n" * 80
        tables = [c for c in self.checked(text) if c.kind == "table"]
        self.assertGreater(len(tables), 1)
        for chunk in tables:
            self.assertEqual([c.text for c in chunk.context], ["课程", "| 课程 | 学时 |"])
            self.assertTrue(chunk.text.endswith("|"))
        self.checked("🧪" * 1400)
        self.checked("#\n##\n" + "a" * 1600 + "\n---")
        self.assertEqual(self.checked(" \t\n\n"), [])


class MarkdownImportTests(APITestCase):
    async def test_upload_search_and_historical_citation(self):
        raw = codecs.BOM_UTF8 + "# 教务指南\r\n## 补考申请\r\n材料递交地点为行政楼。\r\n".encode()
        submitted = await self.upload("指南.MD", raw)
        path = submitted.headers["location"]
        self.assertIsNotNone(submitted.json()["job_id"])
        self.assertEqual((await self.metadata(submitted))["parse_status"], "parsed")
        self.assertEqual((await self.client.get(path + "/download", headers=A)).content, raw)
        chunks = (await self.client.get(path + "/chunks", headers=A)).json()
        old = chunks[-1]
        self.assertEqual([c["text"] for c in old["context"]], ["教务指南", "补考申请"])
        for mode in ("keyword", "vector", "hybrid"):
            hits = (await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A,
                    json={"query": "补考申请 行政楼", "mode": mode})).raise_for_status().json()
            self.assertEqual(hits[0]["chunk_id"], old["id"], mode)
        citation = hits[0]["citation_url"]
        job = (await self.client.post(path + "/reindex", headers=A)).raise_for_status().json()
        self.assertEqual((await self.finish_job(job["id"]))["revision"], 2)
        self.assertEqual((await self.client.get(citation, headers=A)).json(), old)
        self.assertEqual((await self.client.get(citation, headers=B)).status_code, 404)
        preview = (await self.client.get(path + "/text?revision=1&offset=2&limit=1", headers=A)).json()
        self.assertEqual(preview["lines"][0]["text"], "材料递交地点为行政楼。")

    async def test_encoding_and_empty_markdown(self):
        uploaded = await self.client.post(self.files, headers=A, files={
            "file": ("課程.md", "課程".encode("big5"), "text/markdown; charset=big5")})
        self.assertEqual((await self.finish_upload(uploaded))["status"], "succeeded")
        path = uploaded.headers["location"]
        self.assertEqual((await self.client.get(path + "/text", headers=A)).json()["encoding"], "big5")
        blank = await self.upload("空.md", codecs.BOM_UTF8 + b"\n  ")
        self.assertEqual((await self.metadata(blank))["parse_status"], "no_text")

    async def test_parse_previously_stored_original(self):
        document_id = uuid4()
        raw = "# 手册\n在教务处领取。".encode()
        with psycopg.connect() as db:
            db.execute("""INSERT INTO documents
                (id, knowledge_base_id, original_name, filename, media_type, size_bytes, sha256, content)
                VALUES (%s, %s, 'old.md', 'old.md', 'text/markdown', %s, %s, %s)""",
                       (document_id, self.base, len(raw), sha256(raw).hexdigest(), raw))
        path = f"/documents/{document_id}"
        first = await self.parse(path)
        self.assertEqual((first["status"], first["revision"]), ("succeeded", 1))
        chunks = (await self.client.get(path + "/chunks", headers=A)).json()
        self.assertEqual(chunks[0]["text"], raw.decode())
        self.assertEqual((await self.parse(path))["revision"], 1)
        self.assertEqual((await self.client.get(path + "/chunks", headers=A)).json(), chunks)
