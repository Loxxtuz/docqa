import unittest

from api_case import A, APITestCase
from docqa.documents.chunking import split_text


class TextTableTests(unittest.TestCase):
    def test_tables_and_ordinary_text_keep_source_positions(self):
        text = "一、课程\n课程\t学分\t学时\n数据结构\t3.5\t56\n信息检索\t2\t32\n\n注释\n\t缩进保留\n"
        chunks = list(split_text(text))
        self.assertEqual([c.kind for c in chunks], ["text", "table", "table", "text"])
        for c in chunks:
            source, = c.sources
            self.assertEqual(c.text, text[source.start_offset:source.end_offset])
            if c.kind == "table":
                header = c.context[-1]
                self.assertEqual((header.text, header.source.start_line), ("课程\t学分\t学时", 2))
        self.assertEqual(chunks[2].sources[0].start_line, 4)
        self.assertEqual([h.kind for h in chunks[-1].context], ["heading"])


class TextTableRecallTests(APITestCase):
    async def test_late_row_can_be_found_by_column_name_and_cited(self):
        rows = [f"选修课程{i}\t2\t32" for i in range(80)]
        text = "\n".join(["课程\t学分\t学时", *rows, "数据结构\t3.5\t56"])
        await self.upload("培养方案.txt", text.encode())
        result = await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A, json={"query": "数据结构 学时"})
        hit, = result.raise_for_status().json()
        cited = (await self.client.get(hit["citation_url"], headers=A)).raise_for_status().json()
        self.assertEqual((cited["text"], cited["sources"][0]["start_line"]), ("数据结构\t3.5\t56", 82))
        self.assertEqual(cited["context"][-1]["source"]["start_line"], 1)
