"""验证 DOCX 与旧版 DOC 的上传、后台解析、版本预览、混合检索与单轮问答引用全链路。"""

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import psycopg

from api_case import A, B, ROOT, APITestCase
from docqa.chat.ollama import LocalAnswerModel
from docqa.documents.docx import (
    DOCX_CHUNK_VERSION,
    DOCX_PARSER_VERSION,
    DocxParseError,
    convert_doc_to_docx,
)
from docqa.documents.docx.package import OLE_MAGIC
from docqa.services.document_chunks import CHUNK_VERSIONS

from .test_docx_parser import build_docx

SAMPLE_STYLES = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="H1"><w:name w:val="Heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
</w:styles>
"""


def sample_campus_docx() -> bytes:
    doc_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rFoot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>
</Relationships>
"""
    footnotes = """<?xml version="1.0" encoding="UTF-8"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:id="1"><w:p><w:r><w:t>法定节假日顺延至下一工作日。</w:t></w:r></w:p></w:footnote>
</w:footnotes>
"""
    body = """
<w:p><w:pPr><w:pStyle w:val="H1"/></w:pPr><w:r><w:t>第一章 实验报告提交规定</w:t></w:r></w:p>
<w:p><w:r><w:t>纸质版实验报告交到知行楼 302 室。电子版须同步上传至课程平台。</w:t><w:footnoteReference w:id="1"/></w:r></w:p>
<w:p><w:r><w:t>表 1 课程学分表</w:t></w:r></w:p>
<w:tbl>
  <w:tr>
    <w:trPr><w:tblHeader/></w:trPr>
    <w:tc><w:p><w:r><w:t>类别</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>课程</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>学分</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>必修</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>数据结构</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>3.5</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
    <w:tc><w:p><w:r><w:t>操作系统</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>4.0</w:t></w:r></w:p></w:tc>
  </w:tr>
</w:tbl>
"""
    return build_docx(
        body,
        styles_xml=SAMPLE_STYLES,
        doc_rels_xml=doc_rels,
        extra_parts={"word/footnotes.xml": footnotes},
    )


class LegacyDocConversionTests(unittest.TestCase):
    def test_rejects_non_ole_and_missing_libreoffice(self):
        with self.assertRaisesRegex(DocxParseError, "DOC 文件头"):
            convert_doc_to_docx(b"plain text")

        with patch("docqa.documents.docx.legacy.find_soffice", return_value=None):
            with self.assertRaisesRegex(DocxParseError, "LibreOffice"):
                convert_doc_to_docx(OLE_MAGIC + b"\x00" * 64)

    def test_uses_isolated_profile_and_returns_converted_docx(self):
        expected = build_docx("<w:p><w:r><w:t>旧版文档正文</w:t></w:r></w:p>")
        seen_cmd: list[str] = []

        def fake_run(cmd, **_kwargs):
            seen_cmd.extend(cmd)
            out_dir = Path(cmd[cmd.index("--outdir") + 1])
            (out_dir / "input.docx").write_bytes(expected)
            return Mock(returncode=0)

        with (
            patch("docqa.documents.docx.legacy.find_soffice", return_value="/usr/bin/soffice"),
            patch("docqa.documents.docx.legacy.subprocess.run", side_effect=fake_run),
        ):
            converted = convert_doc_to_docx(OLE_MAGIC + b"\x00" * 64)

        self.assertEqual(converted, expected)
        self.assertTrue(any(arg.startswith("-env:UserInstallation=file://") for arg in seen_cmd))
        self.assertIn("--headless", seen_cmd)
        self.assertIn("docx", seen_cmd)


class DocxPipelineAPITests(APITestCase):
    async def test_docx_upload_preview_search_reindex_and_delete(self):
        payload = sample_campus_docx()
        uploaded = await self.upload("实验手册.docx", payload)
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        info = uploaded.json()
        self.assertIsNotNone(info["job_id"])
        path = uploaded.headers["location"]

        meta = await self.metadata(uploaded)
        self.assertEqual(meta["parse_status"], "parsed")
        self.assertEqual(meta["parser_version"], DOCX_PARSER_VERSION)
        self.assertEqual(meta["chunk_version"], DOCX_CHUNK_VERSION)
        self.assertEqual(meta["revision"], 1)

        # 初次上传自动建立关键词和向量索引。
        index = (await self.client.get(path + "/index", headers=A)).raise_for_status().json()
        self.assertEqual(index["state"], "ready")
        self.assertGreater(index["chunk_count"], 0)
        self.assertEqual(index["vector_chunks"], index["chunk_count"])

        # 按块预览、分页、脚注和权限隔离。
        preview = (await self.client.get(path + "/blocks", headers=A)).raise_for_status().json()
        self.assertEqual(preview["revision"], 1)
        self.assertEqual(preview["block_count"], 4)
        self.assertEqual(len(preview["footnotes"]), 1)
        paged = (await self.client.get(path + "/blocks?offset=3&limit=1", headers=A)).raise_for_status().json()
        self.assertEqual(len(paged["blocks"]), 1)
        self.assertEqual(paged["blocks"][0]["kind"], "table")
        self.assertEqual((await self.client.get(path + "/blocks", headers=B)).status_code, 404)
        self.assertEqual((await self.client.get(path + "/blocks")).status_code, 401)

        # 三种检索模式均能命中，且引用回查定位精确。
        search_url = f"/knowledge-bases/{self.base}/search"
        for mode in ("keyword", "vector", "hybrid"):
            hits = (await self.client.post(
                search_url, headers=A, json={"query": "知行楼 302", "mode": mode}
            )).raise_for_status().json()
            self.assertGreaterEqual(len(hits), 1)
            self.assertEqual(hits[0]["document_id"], info["id"])
            self.assertIn("block_index", hits[0]["sources"][0])

        table_hits = (await self.client.post(
            search_url, headers=A, json={"query": "操作系统 学分", "mode": "hybrid"}
        )).raise_for_status().json()
        table_hit = next(h for h in table_hits if h["kind"] == "table")
        self.assertEqual(table_hit["sources"][0]["row_number"], 3)
        self.assertIn("必修", table_hit["text"])
        cited = (await self.client.get(table_hit["citation_url"], headers=A)).raise_for_status().json()
        self.assertEqual((cited["text"], cited["sources"], cited["revision"]),
                         (table_hit["text"], table_hit["sources"], 1))

        # 强制重建版本推进到 2，不重复解析原件，且历史版本块与旧引用仍可读。
        with patch("docqa.services.documents.parse_word", side_effect=AssertionError("重复解析原件")):
            reindex = (await self.client.post(path + "/reindex?force=true", headers=A)).raise_for_status().json()
            finished = await self.finish_job(reindex["id"])
        self.assertEqual((finished["status"], finished["revision"]), ("succeeded", 2))
        old_preview = (await self.client.get(path + "/blocks?revision=1", headers=A)).raise_for_status().json()
        self.assertEqual(old_preview["revision"], 1)
        self.assertEqual((await self.client.get(table_hit["citation_url"], headers=A)).raise_for_status().json()["revision"], 1)

        # 删除后级联清理 document_docx。
        self.assertEqual((await self.client.delete(path, headers=A)).status_code, 204)
        with psycopg.connect() as db:
            count = db.execute("SELECT count(*) FROM document_docx WHERE document_id = %s", (info["id"],)).fetchone()[0]
            self.assertEqual(count, 0)

    async def test_docx_single_turn_answer_returns_exact_quote_locations(self):
        uploaded = await self.upload("提交说明.docx", sample_campus_docx())
        self.assertEqual((await self.metadata(uploaded))["parse_status"], "parsed")

        def select(_question, evidence, *, retry):
            place = next(item["id"] for item in evidence if "知行楼 302 室" in item["text"])
            credit = next(item["id"] for item in evidence if "操作系统" in item["text"])
            return [place, credit]

        with (
            patch.object(LocalAnswerModel, "select", side_effect=select),
            patch.object(LocalAnswerModel, "supports", return_value=True),
        ):
            response = await self.client.post(
                f"/knowledge-bases/{self.base}/ask",
                headers=A,
                json={"query": "实验报告交到哪里，操作系统多少学分？"},
            )
        answer = response.raise_for_status().json()
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(len(answer["citations"]), 2)

        place_cite = next(c for c in answer["citations"] if "知行楼 302 室" in c["quote"])
        place_loc = place_cite["quote_sources"][0]
        self.assertEqual(place_loc["block_index"], 2)
        self.assertEqual(place_loc["paragraph_index"], 2)
        self.assertLess(place_loc["char_start"], place_loc["char_end"])

        # 按定位信息回到 /blocks 精确核对原文子串。
        blocks = (await self.client.get(
            uploaded.headers["location"] + f"/blocks?revision={place_cite['revision']}&offset={place_loc['block_index'] - 1}&limit=1",
            headers=A,
        )).raise_for_status().json()["blocks"]
        self.assertEqual(blocks[0]["text"][place_loc["char_start"] : place_loc["char_end"]], place_cite["quote"])

        credit_cite = next(c for c in answer["citations"] if "操作系统" in c["quote"])
        self.assertEqual(credit_cite["quote_sources"][0]["table_index"], 1)
        self.assertEqual(credit_cite["quote_sources"][0]["row_number"], 3)

    async def test_custom_main_part_blank_and_legacy_doc_flow(self):
        # 1. 非默认主文档路径（word/document2.xml）能通过上传校验并成功解析。
        root_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="/word/document2.xml"/>
</Relationships>
"""
        custom_docx = build_docx(
            "<w:p><w:r><w:t>来自非默认路径的课程通知。</w:t></w:r></w:p>",
            root_rels_xml=root_rels,
            document_path="word/document2.xml",
        )
        custom_upload = await self.upload("自定义路径.docx", custom_docx)
        self.assertEqual(custom_upload.status_code, 201)
        self.assertEqual((await self.metadata(custom_upload))["parse_status"], "parsed")

        # 2. 空白 DOCX 状态为 no_text，索引状态为 empty。
        blank_docx = build_docx("<w:p><w:r><w:t>   </w:t></w:r></w:p>")
        blank_upload = await self.upload("空白.docx", blank_docx)
        self.assertEqual((await self.metadata(blank_upload))["parse_status"], "no_text")
        blank_idx = (await self.client.get(blank_upload.headers["location"] + "/index", headers=A)).raise_for_status().json()
        self.assertEqual(blank_idx["state"], "empty")

        # 3. 旧版 .doc：缺少 LibreOffice 时上传仍保存原件且任务给出可读失败原因；转换可用时走通全链路。
        legacy_bytes = (ROOT / "tests/fixtures/sample.doc").read_bytes()
        with patch("docqa.documents.docx.legacy.find_soffice", return_value=None):
            failed_doc = await self.upload("旧通知.doc", legacy_bytes)
        self.assertEqual(failed_doc.status_code, 201)
        failed_meta = await self.metadata(failed_doc)
        self.assertEqual(failed_meta["parse_status"], "failed")
        self.assertIn("LibreOffice", failed_meta["parse_error"])
        self.assertEqual((await self.client.get(failed_doc.headers["location"] + "/download", headers=A)).content, legacy_bytes)

        with patch("docqa.documents.docx.legacy.convert_doc_to_docx", return_value=sample_campus_docx()):
            job = await self.parse(failed_doc.headers["location"])
        self.assertEqual((job["status"], job["revision"]), ("succeeded", 1))
        ok_meta = await self.metadata(failed_doc)
        self.assertEqual((ok_meta["parse_status"], ok_meta["chunk_version"]), ("parsed", CHUNK_VERSIONS["application/msword"]))
        blocks = (await self.client.get(failed_doc.headers["location"] + "/blocks", headers=A)).raise_for_status().json()
        self.assertEqual(blocks["block_count"], 4)

    async def test_docx_embedded_image_ocr_end_to_end_and_deduplication(self):
        from io import BytesIO
        from PIL import Image
        import pymupdf

        # 直接取出扫描 PDF 样例中的原始内嵌截图 PNG，再构造一张 16x16 小图标用于校验尺寸过滤。
        with pymupdf.open(ROOT / "tests/fixtures/image-only.pdf") as pdf:
            screenshot_png = pdf.extract_image(pdf[0].get_images()[0][0])["image"]
        tiny_buf = BytesIO()
        Image.new("RGB", (16, 16), (255, 255, 255)).save(tiny_buf, format="PNG")
        tiny_png = tiny_buf.getvalue()

        doc_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rShot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/screenshot.png"/>
  <Relationship Id="rIcon" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/icon.png"/>
</Relationships>
"""
        body = """
<w:p><w:pPr><w:pStyle w:val="H1"/></w:pPr><w:r><w:t>实验截图附件</w:t></w:r></w:p>
<w:p>
  <w:r>
    <w:drawing>
      <wp:inline>
        <wp:docPr id="1" name="截图1" descr="实验记录截图"/>
        <a:graphic><a:graphicData><a:blip r:embed="rShot"/></a:graphicData></a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>
<w:p>
  <w:r>
    <w:drawing>
      <wp:inline>
        <wp:docPr id="2" name="重复截图" descr="复用同一张图"/>
        <a:graphic><a:graphicData><a:blip r:embed="rShot"/></a:graphicData></a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
  <w:r>
    <w:drawing>
      <wp:inline>
        <wp:docPr id="3" name="小图标" descr="装饰点"/>
        <a:graphic><a:graphicData><a:blip r:embed="rIcon"/></a:graphicData></a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>
"""
        docx_bytes = build_docx(
            body,
            styles_xml=SAMPLE_STYLES,
            doc_rels_xml=doc_rels,
            extra_parts={
                "word/media/screenshot.png": screenshot_png,
                "word/media/icon.png": tiny_png,
            },
        )
        uploaded = await self.upload("截图说明.docx", docx_bytes)
        self.assertEqual((await self.metadata(uploaded))["parse_status"], "parsed")

        preview = (await self.client.get(uploaded.headers["location"] + "/blocks", headers=A)).raise_for_status().json()
        shot_images = [img for img in preview["images"] if img["target"] == "word/media/screenshot.png"]
        icon_images = [img for img in preview["images"] if img["target"] == "word/media/icon.png"]
        self.assertEqual(len(shot_images), 2)
        self.assertIn("Scanned lab notes", shot_images[0]["ocr_text"])
        self.assertEqual(shot_images[0]["ocr_text"], shot_images[1]["ocr_text"])
        self.assertIsNone(icon_images[0].get("ocr_text"))

        # 图片 OCR 识别出的文字可直接参与混合检索并定位到源块。
        hits = (await self.client.post(
            f"/knowledge-bases/{self.base}/search",
            headers=A,
            json={"query": "Scanned lab notes", "mode": "hybrid"},
        )).raise_for_status().json()
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["sources"][0]["source"], "image_ocr")
        self.assertEqual(hits[0]["sources"][0]["block_index"], 2)

    async def test_all_supported_formats_build_vectors_on_upload_by_default(self):
        samples = [
            ("手册.pdf", (ROOT / "tests/fixtures/lab-manual.pdf").read_bytes()),
            ("通知.txt", "实验报告须在周五提交。".encode()),
            ("指南.md", "# 提交说明\n实验报告交到知行楼。".encode()),
            ("大纲.docx", sample_campus_docx()),
        ]
        for filename, data in samples:
            with self.subTest(filename=filename):
                uploaded = await self.upload(filename, data)
                idx = (await self.client.get(uploaded.headers["location"] + "/index", headers=A)).raise_for_status().json()
                self.assertEqual(idx["state"], "ready")
                self.assertGreater(idx["vector_chunks"], 0)
                self.assertEqual(idx["vector_chunks"], idx["chunk_count"])

    async def test_real_libreoffice_converts_and_indexes_sample_doc(self):
        from docqa.documents.docx import find_soffice

        if find_soffice() is None:
            self.skipTest("未安装 LibreOffice，跳过真实旧版 DOC 转换验证")
        legacy_bytes = (ROOT / "tests/fixtures/sample.doc").read_bytes()
        uploaded = await self.upload("真实旧版.doc", legacy_bytes)
        self.assertEqual((await self.metadata(uploaded))["parse_status"], "parsed")
        hits = (await self.client.post(
            f"/knowledge-bases/{self.base}/search",
            headers=A,
            json={"query": "Synthetic course notes", "mode": "hybrid"},
        )).raise_for_status().json()
        self.assertGreaterEqual(len(hits), 1)
        self.assertIn("Synthetic course notes", hits[0]["text"])


if __name__ == "__main__":
    unittest.main()
