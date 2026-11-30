from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from logicmap.storage import check_storage, initialize_storage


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
