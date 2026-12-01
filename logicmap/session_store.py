from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from .storage import _connect, _require_project


FIELDS = """
    id AS sessionId, project_id AS projectId, document_id AS documentId, title,
    legacy AS isDefault, strftime('%Y-%m-%dT%H:%M:%fZ', created_at) AS createdAt,
    strftime('%Y-%m-%dT%H:%M:%fZ', updated_at) AS updatedAt
"""


def _session(row: sqlite3.Row) -> dict:
    return {**row, "isDefault": bool(row["isDefault"])}


def list_sessions(directory: Path) -> list[dict]:
    with closing(_connect(directory)) as connection:
        rows = connection.execute(f"SELECT {FIELDS} FROM sessions ORDER BY updated_at DESC, rowid DESC")
        return [_session(row) for row in rows]


def create(directory: Path, document_id: str, title: str, project_id: str | None = None) -> dict:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        document = connection.execute("SELECT type FROM documents WHERE id = ?", (document_id,)).fetchone()
        if document is None:
            raise KeyError(document_id)
        if document["type"] == "note":
            raise ValueError("Select an uploaded paper as the session source.")
        _require_project(connection, project_id)
        row = connection.execute(
            f"INSERT INTO sessions (id, document_id, title, project_id) VALUES (?, ?, ?, ?) RETURNING {FIELDS}",
            (str(uuid4()), document_id, title, project_id),
        ).fetchone()
        return _session(row)


def update(directory: Path, session_id: str, changes: dict) -> dict:
    """Apply just the supplied title and folder fields under the same write lock."""
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT title, project_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        title = changes.get("title", row["title"])
        project_id = changes.get("projectId", row["project_id"])
        _require_project(connection, project_id)
        saved = connection.execute(
            f"""UPDATE sessions SET title = ?, project_id = ?, updated_at = strftime('%Y-%m-%d %H:%M:%f','now')
                WHERE id = ? RETURNING {FIELDS}""",
            (title, project_id, session_id),
        ).fetchone()
        return _session(saved)


def legacy_for_document(connection: sqlite3.Connection, document_id: str) -> str:
    """Called inside the legacy enqueue transaction, after validating the source paper."""
    row = connection.execute(
        "SELECT id FROM sessions WHERE document_id = ? AND legacy = 1", (document_id,),
    ).fetchone()
    if row is not None:
        return row["id"]
    session_id = str(uuid4())
    connection.execute(
        """INSERT INTO sessions (id, document_id, title, project_id, legacy)
           SELECT ?, id, title, project_id, 1 FROM documents WHERE id = ?""",
        (session_id, document_id),
    )
    return session_id
