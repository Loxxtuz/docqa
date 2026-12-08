"""通过 ASGI 接口和独立的 PostgreSQL schema 验证文档生命周期。"""

import asyncio
import codecs
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import httpx
import psycopg
from pypdf import PdfReader, PdfWriter
from sqlalchemy import event, inspect
from sqlalchemy.exc import OperationalError

from docqa.api.auth import current_user
from docqa.dao.documents import DocumentDAO
from docqa.documents.chunking import CHUNK_VERSION
from docqa.documents.parsers.pdf import PARSER_VERSION, PdfParseError
from docqa.infrastructure.database import sessions
from docqa.main import app

from api_case import A, B, ROOT, APITestCase


def office_package(part: str) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr(part, "<document/>")
    return data.getvalue()


class DocumentAPITests(APITestCase):
    async def test_existing_document_metadata_and_download(self):
        # 模拟 ORM 引入前已按原迁移写入的文档。
        document_id = uuid4()
        content = b"course notes"
        with psycopg.connect() as connection:
            connection.execute(
                """INSERT INTO documents
                   (id, knowledge_base_id, filename, original_name, media_type, size_bytes, sha256, content)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (document_id, self.base, "notes.txt", "notes.txt", "text/plain",
                 len(content), sha256(content).hexdigest(), content),
            )
        with sessions.begin() as session:
            document = DocumentDAO(session, "a").get_document(document_id)
            self.assertIn("content", inspect(document).unloaded)
        path = f"/documents/{document_id}"
        self.assertEqual((await self.client.get(path, headers=A)).json()["filename"], "notes.txt")
        self.assertEqual((await self.client.get(path + "/download", headers=A)).content, content)
        self.assertEqual((await self.client.get(path + "/text", headers=A)).status_code, 404)
        parsed = await self.parse(path)
        self.assertEqual(parsed["status"], "succeeded")
        preview = (await self.client.get(path + "/text", headers=A)).json()
        self.assertEqual(preview["lines"][0]["text"], "course notes")
        with patch("docqa.services.documents.parse_text", side_effect=AssertionError("重复解析原件")):
            self.assertEqual((await self.parse(path))["revision"], parsed["revision"])
        self.assertEqual((await self.client.get("/health/ready")).status_code, 200)

    async def test_txt_upload_encodings_and_line_positions(self):
        source = "首行\r\n\r\n第😀行\t \r末行\n"
        for encoding, bom in (("utf-8", b""), ("utf-8", codecs.BOM_UTF8), ("gb18030", b""),
                              ("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE),
                              ("utf-32-le", codecs.BOM_UTF32_LE), ("utf-32-be", codecs.BOM_UTF32_BE)):
            with self.subTest(encoding=encoding, bom=bom):
                content = bom + source.encode(encoding)
                response = await self.upload("通知.TXT", content)
                self.assertEqual(response.status_code, 201, response.text)
                path = response.headers["location"]
                self.assertEqual((await self.metadata(response))["parse_status"], "parsed")
                self.assertIsNone((await self.metadata(response))["page_count"])
                preview = await self.client.get(path + "/text?offset=1&limit=2", headers=A)
                self.assertEqual(preview.json(), {
                    "encoding": encoding, "line_count": 4, "lines": [
                        {"line_number": 2, "start_offset": 3, "end_offset": 3, "text": ""},
                        {"line_number": 3, "start_offset": 4, "end_offset": 9, "text": "第😀行\t "},
                    ],
                })
                self.assertEqual((await self.client.get(path + "/text?offset=4", headers=A)).json()["lines"], [])
                self.assertEqual((await self.client.get(path + "/download", headers=A)).content, content)

    async def test_txt_blank_content_access_and_deletion(self):
        for data, expected_count in ((b"\r\n\t \r", 2), (codecs.BOM_UTF8, 0)):
            response = await self.upload("空白.txt", data)
            self.assertEqual((await self.metadata(response))["parse_status"], "no_text")
            path = response.headers["location"]
            preview = (await self.client.get(path + "/text", headers=A)).json()
            self.assertEqual(preview["line_count"], expected_count)
            for method, endpoint in (("GET", "/text"), ("POST", "/parse")):
                self.assertEqual((await self.client.request(method, path + endpoint)).status_code, 401)
                self.assertEqual((await self.client.request(method, path + endpoint, headers=B)).status_code, 404)
            self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
            self.assertEqual((await self.client.get(path + "/text", headers=A)).status_code, 404)
            with psycopg.connect() as db:
                count = db.execute("SELECT count(*) FROM document_texts WHERE document_id = %s", (response.json()["id"],))
                self.assertEqual(count.fetchone()[0], 0)

    async def test_txt_declared_encoding_and_repair(self):
        # 这四个字节按 Big5 和 GB18030 都可解码，正文却不同。
        content = "課程".encode("big5")
        upload = await self.client.post(self.files, headers=A, files={
            "file": ("教務.txt", content, 'text/plain; charset="Big5"'),
        })
        self.assertEqual(upload.status_code, 201, upload.text)
        await self.finish_upload(upload)
        path = upload.headers["location"]

        async def preview():
            response = await self.client.get(path + "/text", headers=A)
            self.assertEqual(response.status_code, 200)
            data = response.json()
            return data["encoding"], data["lines"][0]["text"]

        self.assertEqual(await preview(), ("big5", "課程"))
        default = await self.upload("另一份.txt", content)
        path = default.headers["location"]
        self.assertEqual(await preview(), ("gb18030", "揭祘"))
        repair = await self.parse(path, encoding="big5")
        self.assertEqual(repair["status"], "succeeded")
        self.assertEqual(repair["document_id"], default.json()["id"])
        self.assertEqual(await preview(), ("big5", "課程"))
        bad = await self.parse(path, encoding="utf-8")
        self.assertEqual(bad["status"], "failed")
        self.assertIn("字节偏移为 0", bad["error"])
        self.assertEqual(await preview(), ("big5", "課程"))
        self.assertEqual((await self.client.get(path + "/download", headers=A)).content, content)
        self.assertEqual((await self.client.post(path + "/parse?encoding=gbk", headers=B)).status_code, 404)
        with patch("docqa.services.documents.parse_text", side_effect=AssertionError("重复执行解码")):
            self.assertEqual((await self.parse(path))["status"], "succeeded")

    async def test_txt_bomless_import_bom_conflicts_and_retries(self):
        content = "中午".encode("utf-16-le")
        files = {"file": ("时间.TXT", content, "text/plain; charset=utf-8")}
        headers = {**A, "Idempotency-Key": "txt-encoding"}
        first = await self.client.post(self.files, params={"encoding": "UTF_16LE"}, headers=headers, files=files)
        self.assertEqual(first.status_code, 201, first.text)
        await self.finish_upload(first)
        path = first.headers["location"]
        data = (await self.client.get(path + "/text", headers=A)).json()
        self.assertEqual((data["encoding"], data["lines"][0]["text"]), ("utf-16-le", "中午"))
        with patch("docqa.documents.formats.decode_text", side_effect=AssertionError("重复解码上传内容")):
            retry = await self.client.post(self.files, params={"encoding": "utf-16-le"}, headers=headers, files=files)
            self.assertEqual(retry.status_code, 200)
            self.assertEqual(retry.json()["job_id"], first.json()["job_id"])
        for raw, encoding, reason in (
            (codecs.BOM_UTF8 + b"ok", "big5", "BOM 不一致"),
            (content, "utf-16", "缺少 BOM"),
            (codecs.BOM_UTF16_BE + b"\x00", "utf-16", "字节偏移为 2"),
            (b"abc", "unknown", "不支持"),
            (b"a\x00b", "utf-8", "U+0000"),
        ):
            with self.subTest(encoding=encoding, reason=reason):
                result = await self.client.post(self.files, params={"encoding": encoding}, headers=A,
                                                files={"file": ("测试.txt", raw)})
                self.assertEqual(result.status_code, 415)
                self.assertIn(reason, result.json()["detail"])
        self.assertEqual(len((await self.client.get(self.files, headers=A)).json()), 1)

    async def test_txt_unicode_newlines_and_version_upgrade(self):
        original = "甲\r\n乙\u0085\u2028😀\t \u2029末\ufeff行\f。"
        raw = codecs.BOM_UTF8 + original.encode()
        uploaded = await self.upload("各行.txt", raw)
        path = uploaded.headers["location"]
        with psycopg.connect() as db:
            db.execute("UPDATE documents SET parser_version = 1 WHERE id = %s", (uploaded.json()["id"],))
            db.execute("UPDATE document_texts SET text = %s, line_count = 2 WHERE document_id = %s",
                       (original.replace("\r\n", "\n"), uploaded.json()["id"]))
        results = await asyncio.gather(*(self.client.post(path + "/parse", headers=A) for _ in range(2)))
        self.assertEqual({r.status_code for r in results}, {202})
        self.assertEqual(results[0].json()["id"], results[1].json()["id"])
        self.assertEqual((await self.finish_job(results[0].json()["id"]))["status"], "succeeded")
        data = (await self.client.get(path + "/text", headers=A)).json()
        self.assertEqual(data["line_count"], 5)
        normalized = "甲\n乙\n\n😀\t \n末\ufeff行\f。"
        for line, expected in zip(data["lines"], normalized.split("\n"), strict=True):
            self.assertEqual(line["text"], expected)
            self.assertEqual(normalized[line["start_offset"]:line["end_offset"]], expected)
        self.assertEqual((await self.client.get(path + "/download", headers=A)).content, raw)

    async def test_failed_commit_rolls_back_before_response(self):
        name = "应当回滚的知识库"

        def fail_commit(session):
            raise OperationalError(None, None, RuntimeError("测试提交失败"))

        event.listen(sessions, "before_commit", fail_commit)
        try:
            response = await self.client.post("/knowledge-bases", headers=A, json={"name": name})
        finally:
            event.remove(sessions, "before_commit", fail_commit)
        self.assertEqual(response.status_code, 503)
        items = (await self.client.get("/knowledge-bases", headers=A)).json()
        self.assertNotIn(name, [item["name"] for item in items])

    async def test_formats_and_lifecycle(self):
        fixtures = ROOT / "tests/fixtures"
        files = {
            ".pdf": (fixtures / "lab-manual.pdf").read_bytes(), ".doc": (fixtures / "sample.doc").read_bytes(),
            ".ppt": (fixtures / "sample.ppt").read_bytes(), ".docx": office_package("word/document.xml"),
            ".pptx": office_package("ppt/presentation.xml"), ".txt": "提交地点".encode("gb18030"),
            ".md": "# 课程".encode(),
        }
        formats = await self.client.get("/documents/formats", headers=A)
        self.assertEqual(set(formats.json()["extensions"]), set(files))
        for ext, content in files.items():
            name = "课程" + ext
            uploaded = await self.upload(name, content)
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            info = uploaded.json()
            self.assertEqual(info["status"], "uploaded")
            self.assertEqual(info["sha256"], sha256(content).hexdigest())
            self.assertEqual(info["size_bytes"], len(content))
            path = uploaded.headers["location"]
            self.assertEqual((await self.metadata(uploaded))["sha256"], info["sha256"])
            rename = await self.client.patch(path, json={"filename": "新版" + ext}, headers=A)
            self.assertEqual(rename.json()["filename"], "新版" + ext)
            download = await self.client.get(path + "/download", headers=A)
            self.assertEqual(download.content, content)
            self.assertIn("attachment", download.headers["content-disposition"])
            self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
            self.assertEqual((await self.client.get(path + "/download", headers=A)).status_code, 404)
        self.assertEqual((await self.client.get(self.files, headers=A)).json(), [])

    async def test_pdf_upload_pages_and_access(self):
        # 在两页中文手册之间插入一个空白页，检查原始页码和分页顺序。
        with PdfReader(ROOT / "tests/fixtures/lab-manual.pdf") as reader:
            writer = PdfWriter()
            writer.add_page(reader.pages[0])
            writer.add_blank_page(width=420, height=595)
            writer.add_page(reader.pages[1])
            content = BytesIO()
            writer.write(content)
        headers = {**A, "Idempotency-Key": "pdf-pages"}
        first, retry = await asyncio.gather(*(self.upload("实验手册.PDF", content.getvalue(), headers) for _ in range(2)))
        self.assertEqual({first.status_code, retry.status_code}, {201, 200})
        self.assertEqual(first.json()["job_id"], retry.json()["job_id"])
        self.assertEqual((await self.metadata(first))["parse_status"], "parsed")
        self.assertEqual((await self.metadata(first))["page_count"], 3)
        path = first.headers["location"]
        pages = (await self.client.get(path + "/pages", headers=A)).json()
        self.assertEqual([p["page_number"] for p in pages], [1, 2, 3])
        self.assertIn("实验报告须在周五前提交", pages[0]["text"])
        self.assertEqual(pages[1]["text"], "")
        self.assertIn("获批延期的同学可以在下周一补交", pages[2]["text"])
        tail = await self.client.get(path + "/pages?limit=1&offset=2", headers=A)
        self.assertEqual(tail.json(), pages[2:])
        for method, endpoint in (("GET", "/pages"), ("POST", "/parse")):
            self.assertEqual((await self.client.request(method, path + endpoint, headers=B)).status_code, 404)
            self.assertEqual((await self.client.request(method, path + endpoint)).status_code, 401)
        self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
        self.assertEqual((await self.client.get(path + "/pages", headers=A)).status_code, 404)
        with psycopg.connect() as db:
            count = db.execute("SELECT count(*) FROM document_pages WHERE document_id = %s", (first.json()["id"],))
            self.assertEqual(count.fetchone()[0], 0)

    async def test_image_only_encrypted_and_broken_pdf(self):
        scanned = await self.upload("扫描件.pdf", (ROOT / "tests/fixtures/image-only.pdf").read_bytes())
        self.assertEqual((await self.metadata(scanned))["parse_status"], "parsed")
        pages = await self.client.get(scanned.headers["location"] + "/pages", headers=A)
        self.assertEqual(pages.json()[0]["text"], "Scanned lab notes")
        self.assertEqual(pages.json()[0]["blocks"][0]["kind"], "ocr")
        with psycopg.connect() as db:
            db.execute("UPDATE documents SET parser_version = NULL, parse_status = 'no_text' WHERE id = %s",
                       (scanned.json()["id"],))
            db.execute("UPDATE document_pages SET text = '', blocks = '[]' WHERE document_id = %s",
                       (scanned.json()["id"],))
        await self.parse(scanned.headers["location"])
        upgrade = await self.client.get(scanned.headers["location"], headers=A)
        self.assertEqual(upgrade.json()["parse_status"], "parsed")
        self.assertEqual(upgrade.json()["parser_version"], PARSER_VERSION)
        encrypted = PdfWriter()
        encrypted.add_blank_page(width=420, height=595)
        blank = BytesIO()
        encrypted.write(blank)
        blank_upload = await self.upload("空白.pdf", blank.getvalue())
        self.assertEqual((await self.metadata(blank_upload))["parse_status"], "no_text")
        self.assertEqual((await self.client.get(blank_upload.headers["location"] + "/chunks", headers=A)).json(), [])
        encrypted.encrypt("test-password", algorithm="RC4-128")
        content = BytesIO()
        encrypted.write(content)
        for data, message in ((content.getvalue(), "加密"), (b"%PDF-1.4\n%%EOF", "文件结构")):
            upload = await self.upload("打不开.pdf", data)
            self.assertEqual(upload.status_code, 201)
            info = await self.metadata(upload)
            self.assertEqual(info["parse_status"], "failed")
            self.assertIn(message, info["parse_error"])
            self.assertIsNone(info["page_count"])
            path = upload.headers["location"]
            self.assertEqual((await self.client.get(path + "/pages", headers=A)).json(), [])
            self.assertEqual((await self.client.get(path + "/download", headers=A)).content, data)

    async def test_unparsed_office_file_has_no_parse_job(self):
        upload = await self.upload("说明.doc", (ROOT / "tests/fixtures/sample.doc").read_bytes())
        self.assertIsNone(upload.json()["job_id"])
        path = upload.headers["location"]
        self.assertEqual((await self.client.get(path + "/chunks", headers=A)).status_code, 415)
        self.assertEqual((await self.client.post(path + "/parse", headers=A)).status_code, 415)

    async def test_parse_existing_pdf_and_retry_after_page_failure(self):
        data = (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes()
        document_id = uuid4()
        with psycopg.connect() as db:
            db.execute(
                """INSERT INTO documents
                   (id, knowledge_base_id, filename, original_name, media_type, size_bytes, sha256, content)
                   VALUES (%s, %s, 'old.pdf', 'old.pdf', 'application/pdf', %s, %s, %s)""",
                (document_id, self.base, len(data), sha256(data).hexdigest(), data),
            )
        path = f"/documents/{document_id}"
        self.assertEqual((await self.client.get(path, headers=A)).json()["parse_status"], "not_parsed")
        with patch("docqa.services.documents.extract_pages", side_effect=PdfParseError("无法提取 PDF 第 2 页")):
            await self.parse(path)
            failure = await self.client.get(path, headers=A)
        self.assertEqual(failure.json()["parse_status"], "failed")
        self.assertIn("第 2 页", failure.json()["parse_error"])
        self.assertEqual((await self.client.get(path + "/pages", headers=A)).json(), [])
        results = await asyncio.gather(*(self.client.post(path + "/parse", headers=A) for _ in range(2)))
        for result in results:
            self.assertEqual((await self.finish_job(result.json()["id"]))["status"], "succeeded")
        pages = (await self.client.get(path + "/pages", headers=A)).json()
        self.assertEqual([p["page_number"] for p in pages], [1, 2])

    async def test_pdf_layouts_and_chinese_ocr(self):
        uploaded = await self.upload("版面样例.pdf", (ROOT / "tests/fixtures/pdf-layouts.pdf").read_bytes())
        self.assertEqual((await self.metadata(uploaded))["parser_version"], PARSER_VERSION, uploaded.text)
        path = uploaded.headers["location"]
        pages = (await self.client.get(path + "/pages", headers=A)).json()
        self.assertEqual([p["page_number"] for p in pages], [1, 2, 3, 4, 5])
        self.assertEqual(pages[0]["text"].splitlines(), [
            "第一条 申请资格", "第二条 提交材料", "第三条 考核要求", "第四条 公示时间",
        ])
        margins = {b.get("role"): b["text"] for b in pages[0]["blocks"] if b.get("role")}
        self.assertEqual(margins, {"header": "教务资料样例", "footer": "第 1 页"})
        tables = [b for b in pages[1]["blocks"] if b["kind"] == "table"]
        self.assertEqual([t["rows"] for t in tables], [
            [["课程名称", "学分", "学时"], ["数据结构", "3.5", "56"], ["信息检索", "2.0", "32"]]
        ])
        self.assertEqual(pages[1]["text"].count("数据结构"), 1)
        self.assertIn("实验报告提交地点", pages[2]["text"])
        self.assertIn("提交地点：教学楼", pages[2]["text"])
        self.assertEqual({b["kind"] for b in pages[2]["blocks"]}, {"text", "ocr"})
        self.assertIn("申请期限为15日", pages[3]["text"])
        self.assertIn("课程学分为3.5", pages[3]["text"])
        self.assertEqual(pages[4], {"page_number": 5, "text": "", "blocks": []})
        for page in pages:
            for block in page["blocks"]:
                x0, y0, x1, y1 = block["bbox"]
                self.assertTrue(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)

        chunks = (await self.client.get(path + "/chunks", headers=A)).json()
        self.assertEqual((await self.metadata(uploaded))["chunk_version"], CHUNK_VERSION)
        self.assertEqual([c["chunk_number"] for c in chunks], list(range(1, len(chunks) + 1)))
        self.assertEqual([c["text"] for c in chunks[:4]], pages[0]["text"].splitlines())
        rows = [c for c in chunks if c["kind"] == "table"]
        self.assertEqual([c["text"] for c in rows], [
            "课程名称\t学分\t学时\n数据结构\t3.5\t56", "课程名称\t学分\t学时\n信息检索\t2.0\t32",
        ])
        self.assertEqual(rows[0]["sources"][0]["row_number"], 2)
        for row in rows:
            caption, = row["context"]
            self.assertEqual((caption["kind"], caption["text"]), ("caption", "培养方案课程表"))
            loc = caption["source"]
            block = pages[loc["page_number"] - 1]["blocks"][loc["block_number"] - 1]
            self.assertEqual(block["text"][loc["char_start"]:loc["char_end"]], caption["text"])
        scan = next(c for c in chunks if "申请期限为15日" in c["text"])
        self.assertEqual({s["page_number"] for s in scan["sources"]}, {4})
        for c in chunks:
            for source in c["sources"]:
                block = pages[source["page_number"] - 1]["blocks"][source["block_number"] - 1]
                self.assertEqual(source["bbox"], block["bbox"])
                self.assertNotIn("role", block)
            if c["kind"] == "text":
                pieces = [pages[s["page_number"] - 1]["blocks"][s["block_number"] - 1]["text"]
                          [s["char_start"]:s["char_end"]] for s in c["sources"]]
                self.assertEqual("\n".join(pieces), c["text"])
        self.assertEqual((await self.client.get(path + "/chunks?limit=1&offset=1", headers=A)).json(), chunks[1:2])
        self.assertEqual((await self.client.get(path + "/chunks", headers=B)).status_code, 404)
        self.assertEqual((await self.client.get(path + "/chunks")).status_code, 401)

    async def test_chunk_backfill_uses_saved_pages_once(self):
        uploaded = await self.upload("实验.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())
        path = uploaded.headers["location"]
        document_id = uploaded.json()["id"]
        with psycopg.connect() as db:
            db.execute("UPDATE document_chunks SET context = '[]', text = '旧版片段' WHERE document_id = %s",
                       (document_id,))
            db.execute("UPDATE documents SET chunk_version = 1 WHERE id = %s", (document_id,))
        with patch("docqa.services.documents.extract_pages", side_effect=AssertionError("重复解析原件")):
            await self.parse(path)
            responses = await asyncio.gather(*(self.client.get(path + "/chunks", headers=A) for _ in range(3)))
            original = responses[0].json()
            self.assertTrue(original)
            self.assertTrue(all(c["context"] and c["text"] != "旧版片段" for c in original))
            self.assertTrue(all(r.status_code == 200 and r.json() == original for r in responses))
            await self.parse(path)
            self.assertEqual((await self.metadata(uploaded))["chunk_version"], CHUNK_VERSION)
            self.assertEqual((await self.client.get(path + "/chunks", headers=A)).json(), original)
        self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
        self.assertEqual((await self.client.get(path + "/chunks", headers=A)).status_code, 404)
        with psycopg.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM document_chunks WHERE document_id = %s",
                                        (document_id,)).fetchone()[0], 0)

    async def test_upgrade_keeps_previous_pages_until_success(self):
        file = await self.upload("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes())
        path = file.headers["location"]
        with psycopg.connect() as db:
            db.execute("UPDATE documents SET parser_version = NULL WHERE id = %s", (file.json()["id"],))
            db.execute("UPDATE document_pages SET blocks = '[]' WHERE document_id = %s", (file.json()["id"],))
        before = (await self.client.get(path + "/pages", headers=A)).json()
        with patch("docqa.services.documents.extract_pages", side_effect=PdfParseError("解析失败")):
            await self.parse(path)
            failed = await self.metadata(file)
        self.assertEqual(failed["parse_status"], "parsed")
        self.assertIsNone(failed["parser_version"])
        self.assertEqual(failed["parse_error"], "解析失败")
        self.assertEqual((await self.client.get(path + "/pages", headers=A)).json(), before)
        await self.parse(path)
        upgraded = await self.metadata(file)
        self.assertEqual(upgraded["parser_version"], PARSER_VERSION)
        self.assertIsNone(upgraded["parse_error"])
        with patch("docqa.services.documents.extract_pages", side_effect=AssertionError("重复执行解析")):
            await self.parse(path)
            self.assertEqual(await self.metadata(file), upgraded)
        after = (await self.client.get(path + "/pages", headers=A)).json()
        self.assertEqual(len(after), len(before))
        self.assertTrue(all(page["blocks"] for page in after))

    async def test_ownership_and_concurrent_context(self):
        uploaded = await self.upload("学期.md", b"# course")
        path = uploaded.headers["location"]
        for method, url in (("GET", self.files), ("GET", path), ("GET", path + "/download"),
                            ("PATCH", path), ("DELETE", path)):
            args = {"json": {"filename": "other.md"}} if method == "PATCH" else {}
            foreign = await self.client.request(method, url, headers=B, **args)
            self.assertEqual(foreign.status_code, 404, (method, url))
        self.assertEqual((await self.upload("file.md", b"data", B)).status_code, 404)
        async def read(headers):
            return (await self.client.get(path, headers=headers)).status_code
        tasks = [read(h) for h in (A, B) * 8]
        self.assertEqual(await asyncio.gather(*tasks), [200, 404] * 8)
        with self.assertRaises(LookupError):
            current_user()
        for headers in ({}, {"Authorization": "Bearer unknown"}, {"X-User-Id": "a"}):
            result = await self.client.post(self.files, content=b"invalid", headers=headers)
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.headers["www-authenticate"], "Bearer")
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)
        operations = (await self.client.get("/openapi.json")).json()["paths"]
        self.assertTrue(operations["/knowledge-bases/{base_id}/documents"]["post"]["security"])

    async def test_retry_duplicate_names_and_paging(self):
        headers = {**A, "Idempotency-Key": "attempt-one"}
        first, retry = await asyncio.gather(*(self.upload("手册.txt", b"first", headers) for _ in range(2)))
        self.assertEqual({first.status_code, retry.status_code}, {200, 201})
        self.assertEqual(first.json()["id"], retry.json()["id"])
        conflict = await self.upload("手册.txt", b"changed", headers)
        self.assertEqual(conflict.status_code, 409)
        other = await self.upload("手册.txt", b"second")
        self.assertNotEqual(other.json()["id"], first.json()["id"])
        older = await self.client.get(self.files + "?limit=1&offset=1", headers=A)
        self.assertEqual([item["id"] for item in older.json()], [first.json()["id"]])
        renamed = await self.client.patch(other.headers["location"], headers=A, json={"filename": "new.pdf"})
        self.assertEqual(renamed.status_code, 422)
        missing = await self.client.post(f"/knowledge-bases/{uuid4()}/documents", headers=A,
                                         files={"file": ("ok.txt", b"ok")})
        self.assertEqual(missing.status_code, 404)

    async def test_same_filename_in_two_bases_after_app_restart(self):
        second = await self.client.post("/knowledge-bases", headers=A, json={"name": "另一门课程"})
        second_files = "/knowledge-bases/" + second.json()["id"] + "/documents"
        first = await self.upload("手册.txt", b"course one")
        other = await self.client.post(second_files, headers=A, files={"file": ("手册.txt", b"course two")})
        self.assertNotEqual(first.json()["id"], other.json()["id"])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for url, response, content in ((self.files, first, b"course one"), (second_files, other, b"course two")):
                    items = (await client.get(url, headers=A)).json()
                    self.assertEqual([item["id"] for item in items], [response.json()["id"]])
                    download = await client.get(response.headers["location"] + "/download", headers=A)
                    self.assertEqual(download.content, content)

    async def test_rejected_uploads(self):
        fixtures = ROOT / "tests/fixtures"
        for name, data, expected in (
            ("image.png", b"pic", 415), ("empty.md", b"", 422), ("fake.pdf", b"text", 415),
            ("bad.doc", b"not an office file", 415), ("wrong.doc", (fixtures / "sample.ppt").read_bytes(), 415),
            ("wrong.docx", office_package("ppt/presentation.xml"), 415), ("binary.txt", b"\x00\x01", 415),
            ("empty.txt", b"", 422), ("broken.txt", codecs.BOM_UTF16_LE + b"a", 415),
            ("large.txt", b"a" * (20 * 1024 * 1024 + 1), 413),
        ):
            result = await self.upload(name, data)
            self.assertEqual(result.status_code, expected, (name, result.text))
        many = await self.client.post(self.files, headers=A, files=[
            ("file", ("a.txt", b"a")), ("file", ("b.txt", b"b"))])
        self.assertEqual(many.status_code, 400)
        async def multipart_stream():
            yield b'--unit\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n\r\n'
            for _ in range(21):
                yield b"x" * (1024 * 1024)
            yield b"\r\n--unit--\r\n"

        headers = {**A, "Content-Type": "multipart/form-data; boundary=unit"}
        chunked = await self.client.post(self.files, headers=headers, content=multipart_stream())
        self.assertEqual(chunked.status_code, 413)
        self.assertEqual((await self.client.get(self.files, headers=A)).json(), [])
