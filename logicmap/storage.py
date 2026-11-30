import os
import sqlite3
from contextlib import closing
from pathlib import Path


def data_directory() -> Path:
    return Path(os.environ.get("LOGICMAP_DATA_DIR", "/data"))


def initialize_storage(directory: Path) -> None:
    (directory / "uploads").mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "logicmap.sqlite3")) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY NOT NULL,
                title TEXT NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('pdf', 'md', 'txt', 'note')),
                stored_path TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()


def check_storage(directory: Path) -> None:
    if not (directory / "uploads").is_dir():
        raise FileNotFoundError("Missing uploads directory")
    database = (directory / "logicmap.sqlite3").resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as connection:
        connection.execute("SELECT id, title, type, stored_path, created_at FROM documents LIMIT 1")


if __name__ == "__main__":
    initialize_storage(data_directory())
