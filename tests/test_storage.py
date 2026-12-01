from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from logicmap.storage import check_storage, get_job, initialize_storage, list_documents, register_upload


class StorageTests(unittest.TestCase):
    def test_reinitialization_preserves_document_record_and_file(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "data"
            initialize_storage(directory)
            source = directory / "uploads" / "example"
            source.write_bytes("샘플 원문".encode())
            database = directory / "logicmap.sqlite3"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute(
                    "INSERT INTO documents (id, title, type, stored_path) VALUES (?, ?, ?, ?)",
                    ("example", "논문", "txt", "uploads/example"),
                )
                connection.commit()

            initialize_storage(directory)
            check_storage(directory)
            with closing(sqlite3.connect(database)) as connection:
                rows = connection.execute("SELECT id, title, stored_path FROM documents").fetchall()
            self.assertEqual(rows, [("example", "논문", "uploads/example")])
            self.assertEqual(source.read_text(encoding="utf-8"), "샘플 원문")

    def test_readiness_does_not_recreate_missing_database(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            initialize_storage(directory)
            database = directory / "logicmap.sqlite3"
            database.unlink()
            with self.assertRaises(sqlite3.OperationalError):
                check_storage(directory)
            self.assertFalse(database.exists())


class UploadStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        initialize_storage(self.directory)
        self.uploads = self.directory / "uploads"
        self.database = self.directory / "logicmap.sqlite3"

    def test_register_stores_original_pages_and_job_across_restart(self):
        ids = register_upload(self.directory, "paper.pdf", "pdf", b"original", ["page A", "page B"], None)
        document_id, job_id = ids["documentId"], ids["jobId"]
        self.assertEqual(str(UUID(document_id)), document_id)
        self.assertEqual((self.uploads / document_id).read_bytes(), b"original")
        initialize_storage(self.directory)
        document, = list_documents(self.directory)
        created_at = datetime.fromisoformat(document.pop("createdAt"))
        self.assertEqual(created_at.utcoffset(), timedelta(0))
        self.assertEqual(document, {
            "documentId": document_id, "title": "paper.pdf", "type": "pdf",
            "jobId": job_id, "state": "uploaded", "projectId": None,
        })
        self.assertEqual(get_job(self.directory, job_id), {
            **ids, "state": "uploaded", "error": None, "attempts": 0,
        })
        self.assertIsNone(get_job(self.directory, "unknown"))
        with closing(sqlite3.connect(self.database)) as con:
            pages = con.execute(
                "SELECT page_number, text FROM document_pages WHERE document_id = ? ORDER BY page_number",
                (document_id,),
            ).fetchall()
        self.assertEqual(pages, [(1, "page A"), (2, "page B")])

    def test_failed_parse_remains_queryable_with_original_for_retry(self):
        error = "No selectable text"
        ids = register_upload(self.directory, "scan.pdf", "pdf", b"scan", [], error)
        self.assertEqual(get_job(self.directory, ids["jobId"]), {
            **ids, "state": "failed", "error": error, "attempts": 1,
        })
        self.assertEqual((self.uploads / ids["documentId"]).read_bytes(), b"scan")

    def test_job_insert_failure_rolls_back_document_pages_and_file(self):
        with closing(sqlite3.connect(self.database)) as con:
            con.execute("CREATE TRIGGER fail_job BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT, 'failed'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            register_upload(self.directory, "sample.txt", "txt", b"sample", ["sample"], None)
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertEqual(list_documents(self.directory), [])
        with closing(sqlite3.connect(self.database)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM document_pages").fetchone(), (0,))

    def test_file_sync_failure_removes_pending_file_and_rolls_back_registration(self):
        with patch("logicmap.storage.os.fsync", side_effect=OSError("write failure")):
            with self.assertRaises(OSError):
                register_upload(self.directory, "sample.txt", "txt", b"sample", ["sample"], None)
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertEqual(list_documents(self.directory), [])

    def test_restart_recovers_interrupted_uploads_without_removing_committed_files(self):
        ids = register_upload(self.directory, "keep.txt", "txt", b"keep", ["keep"], None)
        kept = self.uploads / ids["documentId"]
        (self.uploads / f".{kept.name}.pending").hardlink_to(kept)
        orphan = self.uploads / str(uuid4())
        pending = self.uploads / f".{orphan.name}.pending"
        pending.write_bytes(b"interrupted upload")
        orphan.hardlink_to(pending)
        unrelated = self.uploads / str(uuid4())
        unrelated.write_bytes(b"other")
        initialize_storage(self.directory)
        self.assertEqual(set(self.uploads.iterdir()), {kept, unrelated})
        self.assertEqual(kept.read_bytes(), b"keep")
