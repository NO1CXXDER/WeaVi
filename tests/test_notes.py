from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from logicmap.graph_store import claim_next, get_graph
from logicmap.storage import get_note, initialize_storage, list_documents, register_upload, save_note


class NoteStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        initialize_storage(self.directory)

    def test_note_reopens_byte_for_byte_without_creating_an_extraction_job(self):
        title = "논문 읽기"
        body = "# 결과 🛰️\r\n\r\n유의미한 차이  \r\n다음 실험\n\n"
        saved = save_note(self.directory, title, body)
        document_id = saved["documentId"]
        self.assertEqual(saved, {"documentId": document_id, "title": title, "body": body})
        initialize_storage(self.directory)
        self.assertEqual(get_note(self.directory, document_id), saved)
        self.assertEqual((self.directory / "uploads" / document_id).read_bytes(), body.encode("utf-8"))
        document, = list_documents(self.directory)
        created_at = datetime.fromisoformat(document.pop("createdAt"))
        self.assertEqual(created_at.utcoffset(), timedelta(0))
        self.assertEqual(document, {
            "documentId": document_id, "title": title, "type": "note",
            "jobId": None, "state": None, "projectId": None,
        })
        self.assertIsNone(claim_next(self.directory))
        self.assertEqual(get_graph(self.directory, document_id), {
            "documentId": document_id, "nodes": [], "edges": [],
        })

    def test_ordinary_markdown_upload_and_unknown_id_are_not_notes(self):
        ids = register_upload(self.directory, "p.md", "md", b"# Paper", ["# Paper"], None)
        self.assertIsNone(get_note(self.directory, ids["documentId"]))
        self.assertIsNone(get_note(self.directory, "unknown"))

    def test_filesystem_failure_rolls_back_note_registration(self):
        with patch("logicmap.storage.os.fsync", side_effect=OSError("write failure")):
            with self.assertRaises(OSError):
                save_note(self.directory, "연구", "확인")
        self.assertEqual(list_documents(self.directory), [])
        self.assertEqual(list((self.directory / "uploads").iterdir()), [])
