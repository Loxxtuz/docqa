import math
from pathlib import Path
import unittest
from uuid import uuid4

from docqa.documents.docx import (
    DOCX_CHUNK_VERSION,
    DocxChunkerConfig,
    DocxIndexBuilder,
    build_docx_index,
    extract_keyword_terms,
    extract_numbered_refs,
    split_docx,
)
from docqa.documents.parsers.docx import parse_docx
from docqa.retrieval.index_inputs import IndexInput
from test_docx_parser import build_docx


class FakeEncoder:
    def __init__(self, dim: int = 8):
        self.dim = dim
        self.calls: list[list[str]] = []

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        result = []
        for text in texts:
            vec = [float(((sum(ord(c) for c in text) + i * 17) % 97) + 1) for i in range(self.dim)]
            norm = math.sqrt(sum(v * v for v in vec))
            result.append([v / norm for v in vec])
        return result


class DocxChunkingAndIndexingTests(unittest.TestCase):
    def test_structure_aware_chunking_clauses_tables_and_footnotes(self):
        styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="H1"><w:name w:val="Heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
  <w:style w:type="paragraph" w:styleId="H2"><w:name w:val="Heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>
</w:styles>
"""
        doc_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rFoot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>
</Relationships>
"""
        footnotes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:id="1"><w:p><w:r><w:t>法定节假日顺延至下一工作日。</w:t></w:r></w:p></w:footnote>
</w:footnotes>
"""
        body_xml = """
<w:p><w:pPr><w:pStyle w:val="H1"/></w:pPr><w:r><w:t>第一章 实验管理规定</w:t></w:r></w:p>
<w:p><w:pPr><w:pStyle w:val="H2"/></w:pPr><w:r><w:t>1.1 提交与考核</w:t></w:r></w:p>
<w:p><w:r><w:t>第一条 所有实验报告均须通过课程平台上传 PDF 版本。</w:t></w:r></w:p>
<w:p><w:r><w:t>第二条 逾期提交须提前向任课教师说明。</w:t><w:footnoteReference w:id="1"/></w:r></w:p>
<w:p><w:r><w:t>表 1 课程实验学分表</w:t></w:r></w:p>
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
        parsed = parse_docx(
            build_docx(
                body_xml,
                styles_xml=styles_xml,
                doc_rels_xml=doc_rels_xml,
                extra_parts={"word/footnotes.xml": footnotes_xml},
            )
        )
        chunks = split_docx(parsed)

        # 第一条与第二条分别独立分片，便于精准条款引用。
        clause_chunks = [c for c in chunks if c.kind == "text" and c.text.startswith(("第一条", "第二条"))]
        self.assertEqual(len(clause_chunks), 2)
        self.assertEqual([h.text for h in clause_chunks[0].context], ["第一章 实验管理规定", "1.1 提交与考核"])
        self.assertEqual([h.text for h in clause_chunks[1].context], ["第一章 实验管理规定", "1.1 提交与考核"])

        # 表格每行独立成片，携带标题、表题与表头上下文，且纵向合并已向下填充。
        table_chunks = [c for c in chunks if c.kind == "table"]
        self.assertEqual(len(table_chunks), 2)
        self.assertEqual(table_chunks[0].text, "必修\t数据结构\t3.5")
        self.assertEqual(table_chunks[1].text, "必修\t操作系统\t4.0")
        self.assertEqual(table_chunks[1].sources[0].row_number, 3)
        self.assertEqual(
            [ctx.text for ctx in table_chunks[1].context],
            ["第一章 实验管理规定", "1.1 提交与考核", "表 1 课程实验学分表", "类别\t课程\t学分"],
        )

        # 脚注片段保留引用段落的章节上下文和脚注标识。
        note_chunks = [c for c in chunks if c.sources[0].source == "footnote"]
        self.assertEqual(len(note_chunks), 1)
        self.assertEqual(note_chunks[0].text, "[脚注1] 法定节假日顺延至下一工作日。")
        self.assertEqual(note_chunks[0].sources[0].note_id, "1")
        self.assertEqual([h.text for h in note_chunks[0].context], ["第一章 实验管理规定", "1.1 提交与考核"])

    def test_long_paragraph_splits_on_sentence_boundary_with_exact_offsets(self):
        sentence = "实验报告必须包含实验目的、算法原理、核心实现与测试结果分析，并附上完整运行截图。"
        long_para = sentence * 12
        body_xml = f"<w:p><w:r><w:t>{long_para}</w:t></w:r></w:p>"
        parsed = parse_docx(build_docx(body_xml))
        chunks = split_docx(parsed, DocxChunkerConfig(max_chars=120))
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.text), 120)
            src = chunk.sources[0]
            self.assertEqual(long_para[src.char_start : src.char_end], chunk.text)
            self.assertTrue(chunk.text.endswith("。"))

    def test_index_builder_keywords_refs_dedup_and_vector_reuse(self):
        body_xml = """
<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>课程 CS-101 规范</w:t></w:r></w:p>
<w:p><w:r><w:t>第3条 实验二须在周五提交。</w:t></w:r></w:p>
<w:tbl>
  <w:tr>
    <w:trPr><w:tblHeader/></w:trPr>
    <w:tc><w:p><w:r><w:t>项目</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>说明</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:p><w:r><w:t>平时作业</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>每周五截止</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:p><w:r><w:t>平时作业</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>每周五截止</w:t></w:r></w:p></w:tc>
  </w:tr>
</w:tbl>
"""
        raw_docx = build_docx(body_xml)
        encoder = FakeEncoder(dim=8)
        doc_id = uuid4()

        artifact = build_docx_index(
            raw_docx,
            document_id=doc_id,
            revision=2,
            encoder=encoder,
            model_key="fake-bge-v1",
        )
        self.assertEqual(artifact.stats.chunk_version, DOCX_CHUNK_VERSION)
        self.assertEqual(artifact.stats.chunk_count, len(artifact.items))
        self.assertEqual(artifact.stats.vector_chunk_count, artifact.stats.chunk_count)
        # 表格中两条完全相同的行在同一批次内去重，只编码一次。
        self.assertEqual(artifact.stats.vectors_reused, 1)
        self.assertEqual(artifact.stats.vectors_computed, artifact.stats.chunk_count - 1)

        clause_item = next(item for item in artifact.items if "第3条" in item.chunk.text)
        self.assertIn("cs-101", clause_item.keyword_terms)
        self.assertIn("周五", clause_item.keyword_terms)
        self.assertEqual(clause_item.numbered_refs, ["实验二", "第3条"])

        # 验证索引输入与摘要与核心 IndexInput 完全一致。
        expected_input = IndexInput.from_chunk(
            clause_item.chunk_id,
            clause_item.chunk.text,
            [ctx.model_dump(exclude_none=True) for ctx in clause_item.chunk.context],
        )
        self.assertEqual(clause_item.index_text, expected_input.text)
        self.assertEqual(clause_item.input_digest_bytes, expected_input.digest)

        # 验证导出数据库写入格式。
        chunk_records = artifact.to_chunk_records()
        emb_records = artifact.to_embedding_records()
        self.assertEqual(len(chunk_records), len(artifact.items))
        self.assertEqual(len(emb_records), len(artifact.items))
        self.assertEqual(chunk_records[0]["document_id"], doc_id)
        self.assertEqual(chunk_records[0]["revision"], 2)
        self.assertEqual(emb_records[0]["model_key"], "fake-bge-v1")
        self.assertIsInstance(emb_records[0]["input_digest"], bytes)

        # 验证跨次构建复用已有向量，编码器调用次数为 0。
        reusable = {item.input_digest_bytes: item.embedding for item in artifact.items}
        second_encoder = FakeEncoder(dim=8)
        reused_artifact = DocxIndexBuilder(encoder=second_encoder, model_key="fake-bge-v1").build_from_bytes(
            raw_docx,
            reusable_vectors=reusable,
        )
        self.assertEqual(second_encoder.calls, [])
        self.assertEqual(reused_artifact.stats.vectors_computed, 0)
        self.assertEqual(reused_artifact.stats.vectors_reused, reused_artifact.stats.chunk_count)

    def test_keyword_only_mode_skips_encoder(self):
        raw_docx = build_docx("<w:p><w:r><w:t>仅构建关键词索引，不加载向量模型。</w:t></w:r></w:p>")
        artifact = build_docx_index(raw_docx, compute_embeddings=False)
        self.assertEqual(artifact.stats.chunk_count, 1)
        self.assertEqual(artifact.stats.keyword_chunk_count, 1)
        self.assertEqual(artifact.stats.vector_chunk_count, 0)
        self.assertEqual(artifact.to_embedding_records(), [])
        self.assertIn("关键", extract_keyword_terms("关键词检索"))
        self.assertEqual(extract_numbered_refs("實驗二 第3條"), ["实验二", "第3条"])

    def test_real_local_bge_encoder_end_to_end(self):
        model_dir = Path(__file__).resolve().parent.parent / "data" / "models" / "bge-small-zh-v1.5"
        if not (model_dir / "model.onnx").exists():
            self.skipTest("未安装本地 BGE 模型，跳过真实向量推理验证")
        raw_docx = build_docx(
            """
<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>缓考申请说明</w:t></w:r></w:p>
<w:p><w:r><w:t>因病无法参加期末考试的同学，须在开考前提交三级甲等医院诊断证明。</w:t></w:r></w:p>
"""
        )
        artifact = build_docx_index(raw_docx, compute_embeddings=True)
        self.assertEqual(artifact.stats.vector_chunk_count, 1)
        self.assertEqual(len(artifact.items[0].embedding), 512)
        norm = math.sqrt(sum(v * v for v in artifact.items[0].embedding))
        self.assertAlmostEqual(norm, 1.0, places=4)


if __name__ == "__main__":
    unittest.main()
