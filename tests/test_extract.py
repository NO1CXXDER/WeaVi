import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from logicmap.extract import extract, read_pdf


class ExtractionSmokeTests(unittest.TestCase):
    def test_pdf_text_and_schema_validated_result(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "paper.pdf"
            with pymupdf.open() as document:
                document.new_page().insert_text((72, 72), "The sample grew.")
                document.save(pdf)
            text = read_pdf(pdf)
        self.assertIn("The sample grew.", text)

        graph = {"nodes": [{"tempId": "n1", "kind": "claim", "level": 1,
                            "text": "Growth", "confidence": 0.9,
                            "anchor": {"quote": "The sample grew."}}], "edges": []}

        def fake_cli(args, **options):
            self.assertEqual(args[-1], "-")
            self.assertIn("The sample grew.", options["input"])
            self.assertIn("read-only", args)
            self.assertEqual(list(Path(options["cwd"]).iterdir()), [])
            Path(args[args.index("-o") + 1]).write_text(json.dumps(graph))
            return subprocess.CompletedProcess(args, 0)

        with patch("logicmap.extract.subprocess.run", side_effect=fake_cli):
            self.assertEqual(extract(text), graph)
            del graph["nodes"][0]["anchor"]
            with self.assertRaisesRegex(ValueError, "schema"):
                extract(text)

    def test_rejects_pdf_without_text(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "empty.pdf"
            with pymupdf.open() as document:
                document.new_page()
                document.save(pdf)
            with self.assertRaisesRegex(ValueError, "text"):
                read_pdf(pdf)
