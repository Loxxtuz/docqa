from io import BytesIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from docqa.documents.parsers.docx import (
    DOCX_PARSER_VERSION,
    DocxParseError,
    parse_docx,
)
from docqa.documents.parsers.docx.package import MAX_ARCHIVE_ENTRIES, OLE_MAGIC

DEFAULT_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""

DEFAULT_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>
"""


def build_docx(
    body_xml: str,
    *,
    styles_xml: str | None = None,
    numbering_xml: str | None = None,
    doc_rels_xml: str | None = None,
    core_xml: str | None = None,
    extra_parts: dict[str, bytes | str] | None = None,
    content_types_xml: str = DEFAULT_CONTENT_TYPES,
    root_rels_xml: str = DEFAULT_ROOT_RELS,
    document_path: str = "word/document.xml",
) -> bytes:
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"
            xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
            xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
            xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
            xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
            xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
            xmlns:v="urn:schemas-microsoft-com:vml">
  <w:body>
    {body_xml}
  </w:body>
</w:document>
"""
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types_xml)
        archive.writestr("_rels/.rels", root_rels_xml)
        archive.writestr(document_path, document_xml)
        if styles_xml is not None:
            archive.writestr("word/styles.xml", styles_xml)
        if numbering_xml is not None:
            archive.writestr("word/numbering.xml", numbering_xml)
        if doc_rels_xml is not None:
            archive.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        if core_xml is not None:
            archive.writestr("docProps/core.xml", core_xml)
        for path, payload in (extra_parts or {}).items():
            archive.writestr(path, payload)
    return buf.getvalue()


class DocxParserBasicTests(unittest.TestCase):
    def test_reading_order_headings_styles_and_metadata(self):
        styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="CustomSub">
    <w:name w:val="实验小节"/>
    <w:basedOn w:val="Heading2"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="标题 2"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="CycleA">
    <w:name w:val="循环样式"/>
    <w:basedOn w:val="CycleB"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="CycleB">
    <w:basedOn w:val="CycleA"/>
  </w:style>
</w:styles>
"""
        core_xml = """<?xml version="1.0" encoding="UTF-8"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
                   xmlns:dc="http://purl.org/dc/elements/1.1/"
                   xmlns:dcterms="http://purl.org/dc/terms/">
  <dc:title>数据结构实验指导书</dc:title>
  <dc:subject>计算机科学</dc:subject>
  <dc:creator>教务处</dc:creator>
  <cp:lastModifiedBy>张老师</cp:lastModifiedBy>
  <dcterms:created>2026-09-01T08:00:00Z</dcterms:created>
  <dcterms:modified>2026-09-10T10:30:00Z</dcterms:modified>
</cp:coreProperties>
"""
        body_xml = """
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第一章 总则</w:t></w:r></w:p>
<w:p><w:r><w:t>课程考核包含平时实验与期末考试。</w:t></w:r></w:p>
<w:p><w:pPr><w:pStyle w:val="CustomSub"/></w:pPr><w:r><w:t>1.1 提交方式</w:t></w:r></w:p>
<w:tbl>
  <w:tr>
    <w:trPr><w:tblHeader/></w:trPr>
    <w:tc><w:p><w:r><w:t>实验项目</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>截止时间</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:p><w:r><w:t>实验一</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>第 4 周周五</w:t></w:r></w:p></w:tc>
  </w:tr>
</w:tbl>
<w:p><w:pPr><w:pStyle w:val="CycleA"/></w:pPr><w:r><w:t>逾期需提前申请。</w:t></w:r></w:p>
"""
        parsed = parse_docx(build_docx(body_xml, styles_xml=styles_xml, core_xml=core_xml))
        self.assertEqual(parsed.parser_version, DOCX_PARSER_VERSION)
        self.assertTrue(parsed.has_text)
        self.assertEqual(parsed.metadata.title, "数据结构实验指导书")
        self.assertEqual(parsed.metadata.creator, "教务处")
        self.assertEqual(parsed.metadata.last_modified_by, "张老师")

        self.assertEqual([b.kind for b in parsed.blocks], ["paragraph", "paragraph", "paragraph", "table", "paragraph"])
        self.assertEqual([b.block_index for b in parsed.blocks], [1, 2, 3, 4, 5])

        h1, p1, h2, tbl, p2 = parsed.blocks
        self.assertEqual((h1.heading_level, h1.heading_path), (1, []))
        self.assertEqual((p1.heading_level, p1.heading_path), (None, ["第一章 总则"]))
        self.assertEqual((h2.heading_level, h2.heading_path, h2.style_name), (2, ["第一章 总则"], "实验小节"))
        self.assertEqual(tbl.heading_path, ["第一章 总则", "1.1 提交方式"])
        self.assertEqual(tbl.header_row_count, 1)
        self.assertEqual(tbl.rows, [["实验项目", "截止时间"], ["实验一", "第 4 周周五"]])
        self.assertEqual(p2.heading_path, ["第一章 总则", "1.1 提交方式"])
        self.assertEqual(p2.text, "逾期需提前申请。")

    def test_multilevel_numbering_and_chinese_counters(self):
        numbering_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="chineseCounting"/>
      <w:lvlText w:val="第%1条"/>
    </w:lvl>
    <w:lvl w:ilvl="1">
      <w:start w:val="1"/>
      <w:numFmt w:val="decimal"/>
      <w:lvlText w:val="(%2)"/>
    </w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="2">
    <w:lvl w:ilvl="0">
      <w:numFmt w:val="bullet"/>
      <w:lvlText w:val=""/>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="10"><w:abstractNumId w:val="1"/></w:num>
  <w:num w:numId="20"><w:abstractNumId w:val="2"/></w:num>
</w:numbering>
"""
        body_xml = """
<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="10"/></w:numPr></w:pPr><w:r><w:t>缓考条件</w:t></w:r></w:p>
<w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="10"/></w:numPr></w:pPr><w:r><w:t>因病住院</w:t></w:r></w:p>
<w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="10"/></w:numPr></w:pPr><w:r><w:t>直系亲属变故</w:t></w:r></w:p>
<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="10"/></w:numPr></w:pPr><w:r><w:t>申请材料</w:t></w:r></w:p>
<w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="10"/></w:numPr></w:pPr><w:r><w:t>医院诊断证明</w:t></w:r></w:p>
<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="20"/></w:numPr></w:pPr><w:r><w:t>辅导员签字</w:t></w:r></w:p>
"""
        parsed = parse_docx(build_docx(body_xml, numbering_xml=numbering_xml))
        markers = [(b.list_info.ordered, b.list_info.level, b.list_info.marker, b.display_text) for b in parsed.blocks]
        self.assertEqual(
            markers,
            [
                (True, 0, "第一条", "第一条 缓考条件"),
                (True, 1, "(1)", "(1) 因病住院"),
                (True, 1, "(2)", "(2) 直系亲属变故"),
                (True, 0, "第二条", "第二条 申请材料"),
                (True, 1, "(1)", "(1) 医院诊断证明"),
                (False, 0, "-", "- 辅导员签字"),
            ],
        )

    def test_track_changes_complex_fields_sdt_and_textboxes_without_duplication(self):
        body_xml = """
<w:p>
  <w:r><w:t>报告提交截止日期为</w:t></w:r>
  <w:del><w:r><w:delText>周三</w:delText></w:r></w:del>
  <w:ins><w:r><w:t>周五 18:00</w:t></w:r></w:ins>
  <w:r><w:t>，参见</w:t></w:r>
  <w:r><w:fldChar w:fldCharType="begin"/></w:r>
  <w:r><w:instrText> REF _Ref9981 \\h </w:instrText></w:r>
  <w:r><w:fldChar w:fldCharType="separate"/></w:r>
  <w:r><w:t>附录 A</w:t></w:r>
  <w:r><w:fldChar w:fldCharType="end"/></w:r>
  <w:r><w:t>。</w:t></w:r>
</w:p>
<w:sdt>
  <w:sdtContent>
    <w:p><w:r><w:t>内容控件中的学院声明</w:t></w:r></w:p>
  </w:sdtContent>
</w:sdt>
<w:p>
  <w:r><w:t>流程图说明：</w:t></w:r>
  <mc:AlternateContent>
    <mc:Choice Requires="wps">
      <w:drawing>
        <w:txbxContent>
          <w:p><w:r><w:t>文本框内审批节点：教务科盖章</w:t></w:r></w:p>
        </w:txbxContent>
      </w:drawing>
    </mc:Choice>
    <mc:Fallback>
      <w:pict>
        <w:txbxContent>
          <w:p><w:r><w:t>文本框内审批节点：教务科盖章</w:t></w:r></w:p>
        </w:txbxContent>
      </w:pict>
    </mc:Fallback>
  </mc:AlternateContent>
</w:p>
"""
        parsed = parse_docx(build_docx(body_xml))
        self.assertEqual(len(parsed.blocks), 4)
        self.assertEqual(parsed.blocks[0].text, "报告提交截止日期为周五 18:00，参见附录 A。")
        self.assertNotIn("周三", parsed.text)
        self.assertNotIn("_Ref9981", parsed.text)
        self.assertEqual((parsed.blocks[1].source, parsed.blocks[1].text), ("sdt", "内容控件中的学院声明"))
        self.assertEqual((parsed.blocks[2].source, parsed.blocks[2].text), ("body", "流程图说明："))
        self.assertEqual((parsed.blocks[3].source, parsed.blocks[3].text), ("textbox", "文本框内审批节点：教务科盖章"))
        self.assertEqual(parsed.text.count("教务科盖章"), 1)

    def test_merged_and_nested_tables(self):
        body_xml = """
<w:tbl>
  <w:tr>
    <w:trPr><w:tblHeader/></w:trPr>
    <w:tc><w:tcPr><w:gridSpan w:val="3"/></w:tcPr><w:p><w:r><w:t>2026 秋季课程表</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>必修</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>数据结构</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>3.5</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
    <w:tc><w:p><w:r><w:t>操作系统</w:t></w:r></w:p></w:tc>
    <w:tc>
      <w:p><w:r><w:t>4.0</w:t></w:r></w:p>
      <w:tbl>
        <w:tr>
          <w:tc><w:p><w:r><w:t>理论</w:t></w:r></w:p></w:tc>
          <w:tc><w:p><w:r><w:t>48 学时</w:t></w:r></w:p></w:tc>
        </w:tr>
      </w:tbl>
    </w:tc>
  </w:tr>
</w:tbl>
"""
        parsed = parse_docx(build_docx(body_xml))
        self.assertEqual(len(parsed.blocks), 1)
        table = parsed.blocks[0]
        self.assertEqual(table.kind, "table")
        self.assertEqual(table.header_row_count, 1)
        self.assertTrue(table.has_nested_tables)
        self.assertEqual(
            table.rows,
            [
                ["2026 秋季课程表", "", ""],
                ["必修", "数据结构", "3.5"],
                ["", "操作系统", "4.0\n理论 | 48 学时"],
            ],
        )
        title_cell = next(c for c in table.cells if c.text == "2026 秋季课程表")
        self.assertEqual((title_cell.row_index, title_cell.col_index, title_cell.row_span, title_cell.col_span), (1, 1, 1, 3))
        required_cell = next(c for c in table.cells if c.text == "必修")
        self.assertEqual((required_cell.row_index, required_cell.col_index, required_cell.row_span, required_cell.col_span), (2, 1, 2, 1))

    def test_hyperlinks_notes_headers_footers_and_images(self):
        doc_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rLink1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://jwc.example.edu.cn/notice" TargetMode="External"/>
  <Relationship Id="rImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/campus.png"/>
  <Relationship Id="rHdr1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
  <Relationship Id="rFtr1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>
  <Relationship Id="rFoot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>
</Relationships>
"""
        footnotes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>
  <w:footnote w:id="1"><w:p><w:r><w:t>含法定节假日顺延。</w:t></w:r></w:p></w:footnote>
</w:footnotes>
"""
        header_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:r><w:t>教务处正式文件</w:t></w:r></w:p>
</w:hdr>
"""
        footer_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:r><w:t>内部资料 请勿外传</w:t></w:r></w:p>
</w:ftr>
"""
        body_xml = """
<w:p>
  <w:r><w:t>详见</w:t></w:r>
  <w:hyperlink r:id="rLink1"><w:r><w:t>教务网通知</w:t></w:r></w:hyperlink>
  <w:r><w:footnoteReference w:id="1"/></w:r>
</w:p>
<w:p>
  <w:r>
    <w:drawing>
      <wp:inline>
        <wp:docPr id="1" name="图片 1" descr="实验楼平面图"/>
        <a:graphic>
          <a:graphicData>
            <a:blip r:embed="rImg1"/>
          </a:graphicData>
        </a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>
<w:sectPr>
  <w:headerReference w:type="default" r:id="rHdr1"/>
  <w:footerReference w:type="default" r:id="rFtr1"/>
</w:sectPr>
"""
        parsed = parse_docx(
            build_docx(
                body_xml,
                doc_rels_xml=doc_rels_xml,
                extra_parts={
                    "word/footnotes.xml": footnotes_xml,
                    "word/header1.xml": header_xml,
                    "word/footer1.xml": footer_xml,
                    "word/media/campus.png": b"\x89PNG\r\n\x1a\n",
                },
            )
        )
        self.assertEqual(len(parsed.blocks), 2)
        first, second = parsed.blocks
        self.assertEqual(first.text, "详见教务网通知")
        self.assertEqual(len(first.hyperlinks), 1)
        self.assertEqual((first.hyperlinks[0].text, first.hyperlinks[0].target, first.hyperlinks[0].is_external),
                         ("教务网通知", "https://jwc.example.edu.cn/notice", True))
        self.assertEqual([(ref.kind, ref.note_id, ref.label) for ref in first.note_refs], [("footnote", "1", "1")])

        self.assertEqual(len(parsed.footnotes), 1)
        self.assertEqual(parsed.footnotes[0].text, "含法定节假日顺延。")

        self.assertEqual(len(parsed.headers), 1)
        self.assertEqual((parsed.headers[0].section_index, parsed.headers[0].variant, parsed.headers[0].text),
                         (1, "default", "教务处正式文件"))
        self.assertEqual(len(parsed.footers), 1)
        self.assertEqual(parsed.footers[0].text, "内部资料 请勿外传")

        self.assertEqual(len(second.images), 1)
        self.assertEqual(len(parsed.images), 1)
        img = parsed.images[0]
        self.assertEqual((img.target, img.media_type, img.alt_text, img.block_index),
                         ("word/media/campus.png", "image/png", "实验楼平面图", 2))

    def test_custom_main_document_path_via_root_relationships(self):
        root_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="/word/document2.xml"/>
</Relationships>
"""
        parsed = parse_docx(
            build_docx(
                "<w:p><w:r><w:t>来自非默认路径的主文档</w:t></w:r></w:p>",
                root_rels_xml=root_rels,
                document_path="word/document2.xml",
            )
        )
        self.assertEqual(parsed.text, "来自非默认路径的主文档")

    def test_security_and_invalid_package_guards(self):
        with self.assertRaisesRegex(DocxParseError, "为空"):
            parse_docx(b"")

        with self.assertRaisesRegex(DocxParseError, "已加密|旧版"):
            parse_docx(OLE_MAGIC + b"\x00" * 64)

        with self.assertRaisesRegex(DocxParseError, "压缩包"):
            parse_docx(b"not a zip archive")

        xxe_doc = build_docx("<w:p><w:r><w:t>ok</w:t></w:r></w:p>")
        buf = BytesIO()
        with ZipFile(BytesIO(xxe_doc)) as src, ZipFile(buf, "w") as dst:
            for item in src.infolist():
                if item.filename == "word/document.xml":
                    dst.writestr(item, '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x "a">]><w:document/>')
                else:
                    dst.writestr(item, src.read(item))
        with self.assertRaisesRegex(DocxParseError, "不安全的 XML 实体"):
            parse_docx(buf.getvalue())

        encrypted_zip = BytesIO()
        with ZipFile(encrypted_zip, "w") as archive:
            archive.writestr("[Content_Types].xml", DEFAULT_CONTENT_TYPES)
            archive.writestr("EncryptedPackage", b"secret")
        with self.assertRaisesRegex(DocxParseError, "加密"):
            parse_docx(encrypted_zip.getvalue())

        too_many = BytesIO()
        with ZipFile(too_many, "w") as archive:
            archive.writestr("[Content_Types].xml", DEFAULT_CONTENT_TYPES)
            for index in range(MAX_ARCHIVE_ENTRIES + 1):
                archive.writestr(f"extra/{index}.txt", b"x")
        with self.assertRaisesRegex(DocxParseError, "条目数"):
            parse_docx(too_many.getvalue())

    def test_empty_docx_reports_no_text_and_json_roundtrip(self):
        parsed = parse_docx(build_docx("<w:p><w:r><w:t>   </w:t></w:r></w:p><w:p/>"))
        self.assertFalse(parsed.has_text)
        self.assertEqual(parsed.blocks, [])
        self.assertEqual(parsed.text, "")

        # 验证包含多种块类型的解析结果可无损 JSON 序列化与反序列化。
        rich = parse_docx(
            build_docx(
                """
<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>课程简介</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>学分</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
"""
            )
        )
        restored = type(rich).model_validate_json(rich.model_dump_json())
        self.assertEqual(restored, rich)

    def test_multi_section_breaks_inline_controls_and_num_override(self):
        styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="ListPara">
    <w:name w:val="List Paragraph"/>
    <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>
  </w:style>
</w:styles>
"""
        numbering_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>
</w:numbering>
"""
        doc_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rHdr1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
  <Relationship Id="rHdr2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header2.xml"/>
  <Relationship Id="rExtImg" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="https://example.edu.cn/logo.png" TargetMode="External"/>
</Relationships>
"""
        body_xml = """
<w:p>
  <w:pPr>
    <w:pStyle w:val="ListPara"/>
    <w:sectPr><w:headerReference w:type="default" r:id="rHdr1"/></w:sectPr>
  </w:pPr>
  <w:r><w:t>第一行</w:t><w:br/><w:t>CS</w:t><w:noBreakHyphen/><w:t>101</w:t><w:tab/><w:t>必修</w:t></w:r>
</w:p>
<w:p>
  <w:pPr>
    <w:pStyle w:val="ListPara"/>
    <w:numPr><w:numId w:val="0"/></w:numPr>
  </w:pPr>
  <w:r><w:t>取消继承编号的正文</w:t></w:r>
  <w:r>
    <w:drawing>
      <wp:inline>
        <wp:docPr id="2" name="外链图" descr="校园徽标"/>
        <a:graphic><a:graphicData><a:blip r:link="rExtImg"/></a:graphicData></a:graphic>
      </wp:inline>
    </w:drawing>
  </w:r>
</w:p>
<w:sectPr><w:headerReference w:type="default" r:id="rHdr2"/></w:sectPr>
"""
        parsed = parse_docx(
            build_docx(
                body_xml,
                styles_xml=styles_xml,
                numbering_xml=numbering_xml,
                doc_rels_xml=doc_rels_xml,
                extra_parts={
                    "word/header1.xml": '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>第一节页眉</w:t></w:r></w:p></w:hdr>',
                    "word/header2.xml": '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>第二节页眉</w:t></w:r></w:p></w:hdr>',
                },
            )
        )
        self.assertEqual(len(parsed.blocks), 2)
        p1, p2 = parsed.blocks
        self.assertEqual(p1.section_index, 1)
        self.assertEqual(p1.text, "第一行\nCS-101\t必修")
        self.assertEqual(p1.list_info.marker, "1.")
        self.assertEqual(p2.section_index, 2)
        self.assertIsNone(p2.list_info)
        self.assertEqual(len(p2.images), 1)
        self.assertTrue(p2.images[0].is_external)
        self.assertIsNone(p2.images[0].media_type)
        self.assertEqual([(h.section_index, h.text) for h in parsed.headers], [(1, "第一节页眉"), (2, "第二节页眉")])

    def test_upload_format_validator_accepts_built_docx(self):
        from docqa.documents.formats import validate_content

        payload = build_docx("<w:p><w:r><w:t>课程通知</w:t></w:r></w:p>")
        self.assertIsNone(validate_content("notice.docx", payload))
        self.assertEqual(parse_docx(payload).text, "课程通知")

    def test_hidden_text_and_toc_are_filtered_out(self):
        styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="TOC1"><w:name w:val="toc 1"/></w:style>
</w:styles>
"""
        body_xml = """
<w:sdt>
  <w:sdtPr><w:docPartObj><w:docPartGallery w:val="Table of Contents"/></w:docPartObj></w:sdtPr>
  <w:sdtContent><w:p><w:r><w:t>第一章 总则 ...... 1</w:t></w:r></w:p></w:sdtContent>
</w:sdt>
<w:p><w:pPr><w:pStyle w:val="TOC1"/></w:pPr><w:r><w:t>第二章 附则 ...... 5</w:t></w:r></w:p>
<w:p>
  <w:r><w:fldChar w:fldCharType="begin"/></w:r>
  <w:r><w:instrText> TOC \\o "1-3" \\h </w:instrText></w:r>
  <w:r><w:fldChar w:fldCharType="separate"/></w:r>
  <w:r><w:t>第三章 成绩 ...... 8</w:t></w:r>
  <w:r><w:fldChar w:fldCharType="end"/></w:r>
</w:p>
<w:p>
  <w:r><w:t>公开条款：</w:t></w:r>
  <w:r><w:rPr><w:vanish/></w:rPr><w:t>内部批注不可泄露</w:t></w:r>
  <w:r><w:rPr><w:vanish w:val="false"/></w:rPr><w:t>按时提交报告。</w:t></w:r>
</w:p>
"""
        parsed = parse_docx(build_docx(body_xml, styles_xml=styles_xml))
        self.assertEqual(parsed.skipped_toc_count, 3)
        self.assertEqual(len(parsed.blocks), 1)
        self.assertEqual(parsed.blocks[0].text, "公开条款：按时提交报告。")
        self.assertNotIn("内部批注", parsed.text)
        self.assertNotIn("......", parsed.text)

    def test_omml_math_and_form_checkboxes(self):
        body_xml = """
<w:p>
  <w:r><w:t>综合成绩公式：</w:t></w:r>
  <m:oMath>
    <m:r><m:t>S=</m:t></m:r>
    <m:f><m:num><m:r><m:t>a+b</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>
    <m:r><m:t>+</m:t></m:r>
    <m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>
    <m:r><m:t>+</m:t></m:r>
    <m:rad><m:e><m:r><m:t>n</m:t></m:r></m:e></m:rad>
  </m:oMath>
</w:p>
<w:p>
  <w:sdt>
    <w:sdtPr><w14:checkbox><w14:checked w14:val="1"/></w14:checkbox></w:sdtPr>
    <w:sdtContent><w:r><w:t>☑</w:t></w:r></w:sdtContent>
  </w:sdt>
  <w:r><w:t> 缓考申请 </w:t></w:r>
  <w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:checkBox><w:default w:val="0"/></w:checkBox></w:ffData></w:fldChar></w:r>
  <w:r><w:fldChar w:fldCharType="end"/></w:r>
  <w:r><w:t> 免修申请</w:t></w:r>
</w:p>
"""
        parsed = parse_docx(build_docx(body_xml))
        self.assertEqual(parsed.blocks[0].text, r"综合成绩公式：$S=\frac{a+b}{2}+x^2+\sqrt{n}$")
        self.assertEqual(parsed.blocks[1].text, "☑ 缓考申请 ☐ 免修申请")

    def test_chinese_visual_heading_inference_and_table_enhancements(self):
        doc_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rCellImg" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/sign.png"/>
</Relationships>
"""
        body_xml = """
<w:p><w:r><w:rPr><w:b/><w:sz w:val="32"/></w:rPr><w:t>选课管理办法</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:sz w:val="21"/></w:rPr><w:t>本办法适用于全校全日制本科生，选课分为预选、正选和补退选三个阶段。</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:b/><w:sz w:val="21"/></w:rPr><w:t>一、学分要求</w:t></w:r></w:p>
<w:p><w:r><w:rPr><w:sz w:val="21"/></w:rPr><w:t>表 1 课程考核表</w:t></w:r></w:p>
<w:tbl>
  <w:tr>
    <w:tc><w:p><w:r><w:t>类别</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>课程名称</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>学分</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>核心必修</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>数据结构</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>3.5</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
    <w:tc><w:p><w:r><w:t>计算机网络</w:t></w:r></w:p></w:tc>
    <w:tc>
      <w:p>
        <w:r><w:t>3.0</w:t></w:r>
        <w:r>
          <w:drawing>
            <wp:inline>
              <wp:docPr id="5" name="盖章" descr="教务章"/>
              <a:graphic><a:graphicData><a:blip r:embed="rCellImg"/></a:graphicData></a:graphic>
            </wp:inline>
          </w:drawing>
        </w:r>
      </w:p>
    </w:tc>
  </w:tr>
</w:tbl>
"""
        parsed = parse_docx(
            build_docx(body_xml, doc_rels_xml=doc_rels_xml, extra_parts={"word/media/sign.png": b"\x89PNG\r\n\x1a\n"})
        )
        title, intro, sec, caption, table = parsed.blocks
        self.assertEqual((title.heading_level, title.heading_source), (1, "heuristic"))
        self.assertEqual(intro.heading_path, ["选课管理办法"])
        self.assertEqual((sec.heading_level, sec.heading_source, sec.heading_path), (2, "heuristic", ["选课管理办法"]))
        self.assertIsNone(caption.heading_level)
        self.assertEqual(table.caption, "表 1 课程考核表")
        self.assertEqual(table.caption_block_index, caption.block_index)
        self.assertEqual((table.header_row_count, table.header_inferred), (1, True))
        self.assertEqual(
            table.filled_rows,
            [
                ["类别", "课程名称", "学分"],
                ["核心必修", "数据结构", "3.5"],
                ["核心必修", "计算机网络", "3.0"],
            ],
        )
        self.assertEqual(len(table.images), 1)
        self.assertEqual((table.images[0].alt_text, table.images[0].block_index), ("教务章", table.block_index))


if __name__ == "__main__":
    unittest.main()
