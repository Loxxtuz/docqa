import unittest

from docqa.documents.chunking import MAX_TEXT_CHARS, split_pdf
from docqa.documents.parsers.pdf import PageBlock, ParsedPage


def page_with_lines(*lines: str) -> ParsedPage:
    return ParsedPage(text="\n".join(lines), blocks=[
        PageBlock(kind="text", text=line, bbox=(0.1, 0.2, 0.8, 0.3)) for line in lines
    ])


class PDFChunkTests(unittest.TestCase):
    def test_cross_page_clause_and_new_section(self):
        pages = [
            page_with_lines("第一条 报告须在周五前提交。", "第 1 页"),
            page_with_lines("但经批准的同学可延期。", "步骤一 核对姓名", "填写课程编号"),
            page_with_lines("其他材料"),
        ]
        chunks = list(split_pdf(enumerate(pages, 1)))
        self.assertEqual([c.text for c in chunks], [
            "第一条 报告须在周五前提交。\n但经批准的同学可延期。",
            "步骤一 核对姓名\n填写课程编号", "其他材料",
        ])
        self.assertEqual([(s.page_number, s.block_number) for s in chunks[0].sources], [(1, 1), (2, 1)])

    def test_text_budget_and_old_pages_without_boxes(self):
        text = "甲" * (MAX_TEXT_CHARS - 15) + "。" + "乙" * (MAX_TEXT_CHARS + 20)
        legacy = ParsedPage(text=text, blocks=[])
        chunks = list(split_pdf([(4, legacy)]))
        self.assertEqual("".join(c.text for c in chunks), text)
        self.assertTrue(chunks[0].text.endswith("。"))
        self.assertTrue(all(0 < len(c.text) <= MAX_TEXT_CHARS for c in chunks))
        self.assertTrue(all(c.sources[0].page_number == 4 and c.sources[0].bbox is None for c in chunks))

    def test_empty_pages_and_long_table_rows(self):
        header = ["课程", "说明"]
        row = ["数据结构", "甲" * MAX_TEXT_CHARS]
        table = PageBlock(kind="table", text="课程表", rows=[header, row, ["", ""], ["信息检索", "选修"]],
                          bbox=(0.2, 0.2, 0.8, 0.8))
        margin = PageBlock(kind="text", text="教务处", role="header", bbox=(0, 0, 1, 0.05))
        chunks = list(split_pdf([(1, ParsedPage(text="教务处", blocks=[margin])),
                                 (2, ParsedPage(text="", blocks=[])),
                                 (3, ParsedPage(text=table.text, blocks=[margin, table]))]))
        self.assertEqual([c.text for c in chunks], ["课程\t说明\n" + "\t".join(row), "课程\t说明\n信息检索\t选修"])
        self.assertEqual([(c.sources[0].block_number, c.sources[0].row_number) for c in chunks], [(2, 2), (2, 4)])
