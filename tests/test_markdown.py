import codecs
from hashlib import sha256
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg

from api_case import A, B, APITestCase
from docqa.documents import markdown
from docqa.services.document_chunks import CHUNK_VERSIONS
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
        self.assertEqual([h.text for h in code.context], ["元数据", "课程手册", "实验"])
        self.assertTrue(code.text.startswith("~~~~") and code.text.endswith("~~~~"))
        self.assertEqual([h.text for h in chunks[-1].context], ["元数据", "课程手册", "复习"])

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

    def test_document_title_and_thematic_breaks(self):
        doc = "---\ntitle: '光学实验课'  # 课程名\n---\n## 规定\n纸质报告交到知行楼。"
        body = self.checked(doc)[-1]
        self.assertEqual([h.text for h in body.context], ["光学实验课", "规定"])
        for preamble in ("---\n# 实验须知\n---", "---\ntitle: [broken\n---\n# 实验须知"):
            body = self.checked(preamble + "\n检查仪器。")[-1]
            self.assertEqual([h.text for h in body.context], ["实验须知"])

    def test_list_and_sentence_boundaries(self):
        item = "- 申请材料：" + "核对材料。" * 50 + "\n  审核结束后领取回执。"
        parts = self.checked(item + "\n" + item.replace("申请", "复核"))
        self.assertEqual(len(parts), 2)
        self.assertTrue(all(c.text.endswith("领取回执。") for c in parts))
        parts = self.checked("提交报告前先核对课程名称。" * 72)
        self.assertTrue(all(c.text.endswith("。") for c in parts))

    def test_long_fence_and_table_rows(self):
        text = "# 手册\n~~~~python\n" + "    check_report()\n" * 50 + "~~~~\n"
        code = self.checked(text)[-1]
        self.assertEqual([c.text for c in code.context], ["手册", "~~~~python"])
        text = r"| 课程 | 说明 |" + "\n| --- | --- |\n" + r"| 光学\|进阶 | " + "领取材料。" * 140 + "|"
        chunks = self.checked(text)
        self.assertTrue(all(c.sources[0].start_line == 3 for c in chunks[1:]))
        self.assertEqual(chunks[-1].context[-1].text, r"光学\|进阶")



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

    async def test_declared_windows_charset_and_v1_upgrade(self):
        raw = "---\r\ntitle: Optics Lab\r\n---\r\n## Café\r\nSubmit Mon–Fri.".encode("cp1252")
        # 在同一测试库保留第一版当时的分片规则和引用。
        with patch.dict(CHUNK_VERSIONS, {"text/markdown": 1}), patch.object(
            markdown, "front_matter", return_value=(3, None)
        ):
            response = await self.client.post(self.files, headers=A, files={
                "file": ("lab.md", raw, "text/x-markdown; charset=windows-1252")})
            self.assertEqual((await self.finish_upload(response))["status"], "succeeded")
        path = response.headers["location"]
        old = (await self.client.get(path + "/chunks", headers=A)).json()[-1]
        self.assertEqual([c["text"] for c in old["context"]], ["Café"])
        job = await self.parse(path)
        self.assertEqual((job["status"], job["revision"]), ("succeeded", 2))
        new = (await self.client.get(path + "/chunks", headers=A)).json()[-1]
        self.assertEqual([c["text"] for c in new["context"]], ["Optics Lab", "Café"])
        self.assertIn("Mon–Fri", new["text"])
        self.assertEqual((await self.client.get(path + "/citations/" + old["id"], headers=A)).json(), old)
        self.assertEqual((await self.parse(path))["revision"], 2)
        bad = await self.upload("bad.md", raw, params={"encoding": "us-ascii"})
        self.assertEqual(bad.status_code, 415)
