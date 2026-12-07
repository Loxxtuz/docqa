from pathlib import Path
import unittest
from unittest.mock import patch

import pymupdf

from docqa.documents.parsers.pdf import PdfParseError
from docqa.documents.parsers.pdf_worker import extract_page, parse_document

FIXTURES = Path(__file__).parent / "fixtures"


class PDFLayoutTests(unittest.TestCase):
    def test_hidden_text_layer_is_not_duplicated_by_ocr(self):
        with pymupdf.open(FIXTURES / "image-only.pdf") as doc:
            page = doc[0]
            page.insert_text((30, 51), "Scanned lab notes", fontsize=11, render_mode=3)
            blocks = extract_page(page)
            self.assertEqual([(b.kind, b.text) for b in blocks], [("text", "Scanned lab notes")])

    def test_rotated_table_uses_display_coordinates(self):
        with pymupdf.open(FIXTURES / "pdf-layouts.pdf") as doc:
            page = doc[1]
            table = next(b for b in extract_page(page) if b.kind == "table")
            page.set_rotation(90)
            rotated = next(b for b in extract_page(page) if b.kind == "table")
            self.assertEqual(table.rows, rotated.rows)
            x0, y0, x1, y1 = table.bbox
            for actual, expected in zip(rotated.bbox, (1-y1, x0, 1-y0, x1)):
                self.assertAlmostEqual(actual, expected, places=4)

    def test_page_error_records_physical_page_number(self):
        data = (FIXTURES / "lab-manual.pdf").read_bytes()
        with patch("docqa.documents.parsers.pdf_worker.extract_page", side_effect=[[], ValueError()]):
            with self.assertRaisesRegex(PdfParseError, "第 2 页"):
                parse_document(data)
