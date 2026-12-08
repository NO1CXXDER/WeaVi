import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4


def data_directory() -> Path:
    return Path(os.environ.get("LOGICMAP_DATA_DIR", "/data"))


def _connect(directory: Path, *, initialize: bool = False) -> sqlite3.Connection:
    database = (directory / "logicmap.sqlite3").resolve().as_uri()
    mode = "rwc" if initialize else "rw"
    connection = sqlite3.connect(f"{database}?mode={mode}", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _recover_uploads(connection: sqlite3.Connection, uploads: Path) -> None:
    # A pending hard link identifies files owned by an interrupted registration.
    # The same SQLite writer lock guards both registration and startup recovery.
    for pending in uploads.glob(".*.pending"):
        name = pending.name[1:-len(".pending")]
        try:
            if str(UUID(name)) != name:
                continue
        except ValueError:
            continue
        final = uploads / name
        registered = connection.execute(
            "SELECT 1 FROM documents WHERE stored_path = ?", (f"uploads/{name}",)
        ).fetchone()
        if registered is None and final.exists() and pending.samefile(final):
            final.unlink()
        pending.unlink(missing_ok=True)


def initialize_storage(directory: Path) -> None:
    uploads = directory / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    with closing(_connect(directory, initialize=True)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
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
        if "project_id" not in {row["name"] for row in connection.execute("PRAGMA table_info(documents)")}:
            connection.execute(
                "ALTER TABLE documents ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE SET NULL"
            )
        connection.execute("CREATE INDEX IF NOT EXISTS documents_project ON documents(project_id)")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY NOT NULL,
                document_id TEXT NOT NULL UNIQUE REFERENCES documents(id),
                state TEXT NOT NULL CHECK (state IN ('uploaded', 'parsing', 'extracting', 'done', 'failed')),
                error TEXT,
                attempts INTEGER NOT NULL CHECK (attempts >= 0)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS document_pages (
                document_id TEXT NOT NULL REFERENCES documents(id),
                page_number INTEGER NOT NULL CHECK (page_number >= 1),
                text TEXT NOT NULL,
                PRIMARY KEY (document_id, page_number)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS logic_nodes (
                id TEXT PRIMARY KEY NOT NULL,
                document_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('claim','evidence','method','assumption','limitation','definition')),
                text TEXT NOT NULL,
                level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
                confidence REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
                status TEXT NOT NULL CHECK (status IN ('ai_extracted','user_confirmed','user_created')),
                page_number INTEGER NOT NULL,
                char_start INTEGER NOT NULL CHECK (char_start >= 0),
                char_end INTEGER NOT NULL CHECK (char_end > char_start),
                quote TEXT NOT NULL CHECK (length(quote) > 0),
                FOREIGN KEY (document_id, page_number) REFERENCES document_pages(document_id, page_number),
                UNIQUE (document_id, id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS logic_edges (
                id TEXT PRIMARY KEY NOT NULL,
                document_id TEXT NOT NULL,
                from_id TEXT NOT NULL,
                to_id TEXT NOT NULL,
                relation TEXT NOT NULL CHECK (relation IN ('supports','contradicts','assumes','defines','cites')),
                FOREIGN KEY (document_id, from_id) REFERENCES logic_nodes(document_id, id) ON DELETE CASCADE,
                FOREIGN KEY (document_id, to_id) REFERENCES logic_nodes(document_id, id) ON DELETE CASCADE
            )
            """
        )
        for table, column, declaration in [
            ("documents", "paper_type", "TEXT"),
            ("jobs", "target_type", "TEXT"),
            ("logic_nodes", "archived", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        # This column is added under the existing startup writer lock on older volumes.
        if "analysis_focus" not in {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}:
            connection.execute("ALTER TABLE jobs ADD COLUMN analysis_focus TEXT NOT NULL DEFAULT ''")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS questions (
                id TEXT PRIMARY KEY NOT NULL,
                document_id TEXT NOT NULL REFERENCES documents(id),
                prompt TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
                answer TEXT,
                sources TEXT NOT NULL DEFAULT '[]',
                error TEXT
            )
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS questions_document ON questions(document_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS questions_queue ON questions(state)")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY NOT NULL,
                document_id TEXT NOT NULL REFERENCES documents(id),
                title TEXT NOT NULL CHECK (length(title) > 0),
                project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                legacy INTEGER NOT NULL DEFAULT 0 CHECK (legacy IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f','now'))
            )
            """
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS sessions_legacy_document ON sessions(document_id) WHERE legacy = 1"
        )
        if "session_id" not in {row["name"] for row in connection.execute("PRAGMA table_info(questions)")}:
            connection.execute("ALTER TABLE questions ADD COLUMN session_id TEXT REFERENCES sessions(id)")
            # Before sessions, a paper's folder and all its questions formed one implicit conversation.
            papers = connection.execute(
                """SELECT id, title, project_id, created_at FROM documents AS d WHERE type != 'note'
                   AND (project_id IS NOT NULL OR EXISTS (SELECT 1 FROM questions WHERE document_id = d.id))"""
            )
            connection.executemany(
                """INSERT INTO sessions (id, document_id, title, project_id, legacy, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?)""",
                ((str(uuid4()), row["id"], row["title"], row["project_id"], row["created_at"], row["created_at"]) for row in papers),
            )
            connection.execute(
                """UPDATE questions SET session_id = (
                   SELECT id FROM sessions WHERE legacy = 1 AND document_id = questions.document_id)"""
            )
        connection.execute("CREATE INDEX IF NOT EXISTS questions_session ON questions(session_id)")
        connection.execute("""CREATE TABLE IF NOT EXISTS drafts (
            document_id TEXT PRIMARY KEY REFERENCES documents(id), revision INTEGER NOT NULL DEFAULT 0)""")
        connection.execute("""CREATE TABLE IF NOT EXISTS node_sessions (
            session_id TEXT PRIMARY KEY REFERENCES sessions(id),
            parent_id TEXT NOT NULL REFERENCES sessions(id), node_id TEXT NOT NULL,
            UNIQUE(parent_id, node_id))""")
        connection.execute("""CREATE TABLE IF NOT EXISTS node_notes (
            node_id TEXT PRIMARY KEY REFERENCES logic_nodes(id) ON DELETE CASCADE,
            body TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0))""")
        _recover_uploads(connection, uploads)


def check_storage(directory: Path) -> None:
    if not (directory / "uploads").is_dir():
        raise FileNotFoundError("Missing uploads directory")
    with closing(_connect(directory)) as connection:
        connection.execute("SELECT id, title, type, stored_path, created_at FROM documents LIMIT 1")
        connection.execute("SELECT id, document_id, state, error, attempts FROM jobs LIMIT 1")
        connection.execute("SELECT document_id, page_number, text FROM document_pages LIMIT 1")


@contextmanager
def _new_document(
    directory: Path, title: str, kind: str, content: bytes, project_id: str | None = None
) -> Iterator[tuple[sqlite3.Connection, str]]:
    """Commit the original file and all document-specific rows together."""
    document_id = str(uuid4())
    relative_path = f"uploads/{document_id}"
    final = directory / relative_path
    pending = final.with_name(f".{document_id}.pending")
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project(connection, project_id)
        connection.execute(
            "INSERT INTO documents (id, title, type, stored_path, project_id) VALUES (?, ?, ?, ?, ?)",
            (document_id, title, kind, relative_path, project_id),
        )
        yield connection, document_id
        with pending.open("xb") as stream:
            try:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                final.hardlink_to(pending)
                try:
                    connection.commit()
                except sqlite3.Error:
                    final.unlink()
                    raise
            finally:
                # If cleanup fails, startup can complete it under the writer lock.
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning("Pending upload cleanup deferred", exc_info=True)


def register_upload(
    directory: Path, title: str, kind: str, content: bytes, pages: list[str], error: str | None,
    analysis_focus: str = "", project_id: str | None = None, paper_type: str | None = None,
) -> dict[str, str]:
    job_id = str(uuid4())
    state, attempts = ("uploaded", 0) if error is None else ("failed", 1)
    with _new_document(directory, title, kind, content, project_id) as (connection, document_id):
        connection.executemany(
            "INSERT INTO document_pages (document_id, page_number, text) VALUES (?, ?, ?)",
            ((document_id, number, text) for number, text in enumerate(pages, start=1)),
        )
        connection.execute(
            "INSERT INTO jobs (id, document_id, state, error, attempts, analysis_focus, target_type) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (job_id, document_id, state, error, attempts, analysis_focus, paper_type),
        )
    return {"documentId": document_id, "jobId": job_id}


def save_note(directory: Path, title: str, body: str, project_id: str | None = None) -> dict[str, str]:
    with _new_document(directory, title, "note", body.encode("utf-8"), project_id) as (_, document_id):
        return {"documentId": document_id, "title": title, "body": body}


def get_note(directory: Path, document_id: str) -> dict[str, str] | None:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            "SELECT title, stored_path FROM documents WHERE id = ? AND type = 'note'", (document_id,)
        ).fetchone()
    if row is None:
        return None
    path = (directory / row["stored_path"]).resolve()
    if not path.is_relative_to((directory / "uploads").resolve()):
        raise ValueError("Original note must be inside the uploads directory.")
    return {"documentId": document_id, "title": row["title"], "body": path.read_bytes().decode("utf-8")}


PROJECT_FIELDS = "id AS projectId, name, strftime('%Y-%m-%dT%H:%M:%SZ', created_at) AS createdAt"


def _require_project(connection: sqlite3.Connection, project_id: str | None) -> None:
    if project_id is not None:
        if connection.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
            raise KeyError(project_id)


def list_projects(directory: Path) -> list[dict]:
    with closing(_connect(directory)) as connection:
        rows = connection.execute(f"SELECT {PROJECT_FIELDS} FROM projects ORDER BY created_at DESC, rowid DESC")
        return [dict(row) for row in rows]


def create_project(directory: Path, name: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        row = connection.execute(
            f"INSERT INTO projects (id, name) VALUES (?, ?) RETURNING {PROJECT_FIELDS}", (str(uuid4()), name),
        ).fetchone()
        return dict(row)


def rename_project(directory: Path, project_id: str, name: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        row = connection.execute(
            f"UPDATE projects SET name = ? WHERE id = ? RETURNING {PROJECT_FIELDS}", (name, project_id),
        ).fetchone()
        if row is None:
            raise KeyError(project_id)
        return dict(row)


class DocumentBusyError(Exception):
    """The worker is currently using this paper."""


def delete_document(directory: Path, document_id: str) -> None:
    with closing(_connect(directory)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT stored_path FROM documents WHERE id=? AND type IN ('pdf','md','txt')
                            AND NOT EXISTS (SELECT 1 FROM drafts WHERE document_id=documents.id)""",
                         (document_id,)).fetchone()
        if row is None:
            raise KeyError(document_id)
        if db.execute("""SELECT 1 FROM jobs WHERE document_id=? AND state IN ('parsing','extracting')
                         UNION ALL SELECT 1 FROM questions WHERE document_id=? AND state='running'""",
                      (document_id, document_id)).fetchone():
            raise DocumentBusyError()
        db.execute("""DELETE FROM node_sessions WHERE session_id IN
                      (SELECT id FROM sessions WHERE document_id=?)""", (document_id,))
        for table in ("questions", "sessions", "logic_nodes", "document_pages", "jobs"):
            db.execute(f"DELETE FROM {table} WHERE document_id=?", (document_id,))
        db.execute("DELETE FROM documents WHERE id=?", (document_id,))
        original = directory / row["stored_path"]
        pending = original.with_name(f".{original.name}.pending")
        # Startup recovery removes both links if interrupted after the commit.
        if original.exists() and not pending.exists():
            pending.hardlink_to(original)
        db.commit()
        original.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)


def delete_project(directory: Path, project_id: str) -> None:
    with closing(_connect(directory)) as connection, connection:
        if not connection.execute("DELETE FROM projects WHERE id = ?", (project_id,)).rowcount:
            raise KeyError(project_id)


def move_document(directory: Path, document_id: str, project_id: str | None) -> dict:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_project(connection, project_id)
        if not connection.execute(
            "UPDATE documents SET project_id = ? WHERE id = ?", (project_id, document_id)
        ).rowcount:
            raise KeyError(document_id)
        return {"documentId": document_id, "projectId": project_id}


def list_documents(directory: Path) -> list[dict]:
    with closing(_connect(directory)) as connection:
        rows = connection.execute(
            """
            SELECT documents.id AS documentId, title, type, jobs.id AS jobId, state, project_id AS projectId,
                   strftime('%Y-%m-%dT%H:%M:%SZ', documents.created_at) AS createdAt
             , drafts.revision AS draftRevision
            FROM documents LEFT JOIN jobs ON jobs.document_id = documents.id
            LEFT JOIN drafts ON drafts.document_id=documents.id
            ORDER BY documents.created_at DESC, documents.rowid DESC
            """
        )
        return [{k: row[k] for k in row.keys() if k != "draftRevision" or row[k] is not None} for row in rows]


def get_job(directory: Path, job_id: str) -> dict | None:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            "SELECT id AS jobId, document_id AS documentId, state, error, attempts FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        return dict(row) if row else None


if __name__ == "__main__":
    initialize_storage(data_directory())

def read_node_note(directory: Path, node_id: str) -> dict:
    with closing(_connect(directory)) as db:
        row = db.execute("""SELECT coalesce(body, '') AS body, coalesce(revision, 0) AS revision
                            FROM logic_nodes LEFT JOIN node_notes ON node_id = id WHERE id=?""",
                         (node_id,)).fetchone()
        if row is None:
            raise KeyError(node_id)
        return dict(row)


def save_node_note(directory: Path, node_id: str, body: str, revision: int) -> dict:
    with closing(_connect(directory)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM logic_nodes WHERE id=?", (node_id,)).fetchone():
            raise KeyError(node_id)
        row = db.execute("SELECT revision FROM node_notes WHERE node_id=?", (node_id,)).fetchone()
        if revision != (row["revision"] if row else 0):
            raise ValueError("The note was updated in another tab.")
        db.execute("""INSERT INTO node_notes (node_id, body, revision) VALUES (?, ?, 1)
                      ON CONFLICT(node_id) DO UPDATE SET body=excluded.body, revision=node_notes.revision+1""",
                   (node_id, body))
        return {"revision": revision + 1, "body": body}
