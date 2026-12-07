import unittest

from docqa.documents.chunking import MAX_TEXT_CHARS, split_pdf
from docqa.documents.parsers.pdf import PageBlock, ParsedPage


def page_with_lines(*lines: str) -> ParsedPage:
    return ParsedPage(text="\n".join(lines), blocks=[
        PageBlock(kind="text", text=line, bbox=(0.1, 0.2, 0.8, 0.3)) for line in lines
    ])


class PDFChunkTests(unittest.TestCase):
    def test_long_steps_keep_the_right_experiment_and_exact_ocr_spans(self):
        pages = [page_with_lines(f"实验{number} 数据分析", "步骤一 提交材料",
                                 "甲" * 300 + "。" + "乙" * 40, "  " + "丙" * 230 + "🧪截止周五。  ")
                 for number in ("一", "二")]
        for page in pages:
            page.blocks[-1].kind = "ocr"
        chunks = list(split_pdf(enumerate(pages, 1)))
        steps = [c for c in chunks if any(h.text == "步骤一 提交材料" for h in c.context)]
        self.assertEqual(len(steps), 4)
        for i, chunk in enumerate(steps):
            page_number = i // 2 + 1
            page = pages[page_number - 1]
            self.assertEqual([h.text for h in chunk.context], [page.blocks[0].text, page.blocks[1].text])
            self.assertEqual([h.source.page_number for h in chunk.context], [page_number] * 2)
            pieces = [page.blocks[s.block_number - 1].text[s.char_start:s.char_end] for s in chunk.sources]
            self.assertEqual("\n".join(pieces), chunk.text)
            self.assertTrue(all(s.page_number == page_number for s in chunk.sources))
            self.assertLessEqual(len(chunk.text), MAX_TEXT_CHARS)
        self.assertTrue(steps[0].text.endswith("。"))
        self.assertTrue(steps[1].text.startswith("乙" * 40))

    def test_legacy_ranges_use_page_offsets_including_crlf_and_spaces(self):
        raw = "  第一条 报名。\r\n\n  " + "甲" * 650 + "🧪  "
        chunks = list(split_pdf([(7, ParsedPage(text=raw, blocks=[]))]))
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertEqual("\n".join(raw[s.char_start:s.char_end] for s in chunk.sources), chunk.text)
            self.assertTrue(all(s.block_number is None and s.page_number == 7 for s in chunk.sources))
            label, = chunk.context
            self.assertEqual(raw[label.source.char_start:label.source.char_end], "第一条")

    def test_confirmed_continued_table_and_unrelated_same_header(self):
        def table_page(title, header):
            page = page_with_lines(title)
            rows = [header, ["数据结构", "3.5"]]
            page.blocks.append(PageBlock(kind="table", text="\n".join("\t".join(r) for r in rows),
                                         rows=rows, bbox=(0.15, 0.20, 0.85, 0.75)))
            return page

        header = ["课程", "学分"]
        pages = [table_page("表 1-2 培养方案", header), table_page("续表", header),
                 table_page("续表", ["课程", "学时"]), table_page("表 2 选修课", header),
                 table_page("另一个专业的清单", header)]
        chunks = list(split_pdf(enumerate(pages, 1)))
        rows = [c for c in chunks if c.kind == "table"]
        self.assertEqual([[h.text for h in c.context] for c in rows],
                         [["表 1-2 培养方案"], ["表 1-2 培养方案"], [], ["表 2 选修课"], []])
        caption, = rows[1].context
        self.assertEqual((caption.kind, caption.source.page_number, caption.source.block_number), ("caption", 1, 1))
        self.assertEqual((rows[1].sources[0].page_number, rows[1].sources[0].row_number), (2, 2))
        self.assertIn("另一个专业的清单", [c.text for c in chunks])

    def test_cross_page_layout_and_blank_page_boundaries(self):
        first = page_with_lines("第二章 学籍", "第一节 选课", "第三条 学生应当提交")
        first.blocks[-1].bbox = (0.1, 0.85, 0.8, 0.90)
        second = page_with_lines("本人签名的申请表。", "第四条 课程结束后归档。")
        second.blocks[0].bbox = (0.1, 0.10, 0.8, 0.15)
        chunks = list(split_pdf(enumerate([first, second, page_with_lines(), page_with_lines("其中包括学时。")], 1)))
        clause = next(c for c in chunks if "本人签名" in c.text)
        self.assertEqual([s.page_number for s in clause.sources], [1, 2])
        self.assertEqual([h.text for h in clause.context][:2], ["第二章 学籍", "第一节 选课"])
        self.assertEqual(chunks[-1].context, [])
        self.assertEqual(chunks[-1].text, "其中包括学时。")

        second.blocks[0].bbox = (0.6, 0.10, 0.9, 0.15)
        chunks = list(split_pdf([(1, first), (2, second)]))
        right_column = next(c for c in chunks if "本人签名" in c.text)
        self.assertEqual([s.page_number for s in right_column.sources], [2])
        self.assertEqual([h.text for h in right_column.context], ["第二章 学籍", "第一节 选课"])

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
