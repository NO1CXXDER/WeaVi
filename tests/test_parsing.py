import unittest
from unittest.mock import patch

import pymupdf

from logicmap.parsing import InvalidUpload, ParseFailure, parse_upload


class UploadParsingTests(unittest.TestCase):
    def test_pdf_keeps_page_positions_and_text(self):
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 72), "First page")
            document.new_page()
            document.new_page().insert_text((72, 72), "Third page")
            content = document.tobytes()
        self.assertEqual(parse_upload("pdf", content), ["First page\n", "", "Third page\n"])

    def test_text_and_markdown_preserve_newlines(self):
        text = "# 한글\r\n\r\n두 번째 줄\n"
        for kind in ("txt", "md"):
            with self.subTest(kind=kind):
                self.assertEqual(parse_upload(kind, text.encode("utf-8-sig")), [text])

    def test_rejects_empty_binary_or_mislabeled_input(self):
        for kind, content in [
            ("pdf", b"text"), ("pdf", b""), ("md", b""), ("txt", b" \t\r\n"),
            ("txt", b"\xff"), ("md", b"x\x00y"), ("md", b"%PDF-1.7\n"),
            ("exe", b"text"),
        ]:
            with self.subTest(kind=kind, content=content), self.assertRaises(InvalidUpload):
                parse_upload(kind, content)

    def test_password_protected_pdf_reports_parse_failure(self):
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 72), "Locked")
            encrypted = document.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader",
            )
        with self.assertRaisesRegex(ParseFailure, "password"):
            parse_upload("pdf", encrypted)

    def test_pdf_without_selectable_text_reports_parse_failure(self):
        with pymupdf.open() as document:
            page = document.new_page()
            page.draw_rect((72, 72, 100, 100), fill=(1, 0, 0))
            scanned = document.tobytes()
        with self.assertRaisesRegex(ParseFailure, "selectable text"):
            parse_upload("pdf", scanned)

    def test_pdf_text_budget_applies_across_pages(self):
        with pymupdf.open() as document:
            for _ in range(2):
                document.new_page().insert_text((72, 72), "Five!")
            content = document.tobytes()
        with patch("logicmap.parsing.MAX_PDF_TEXT_CHARS", 9):
            with self.assertRaisesRegex(ParseFailure, "text limit"):
                parse_upload("pdf", content)

    def test_corrupt_pdf_reports_parse_failure(self):
        with self.assertRaises(ParseFailure):
            parse_upload("pdf", b"%PDF-1.7\nthis is not a valid object\n%%EOF")
