import json
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .storage import _connect


QUESTION_FIELDS = "id AS questionId, document_id AS documentId, prompt, state, answer, sources, error"


def _record(row) -> dict:
    result = dict(row)
    result["sources"] = json.loads(result["sources"])
    return result


def enqueue(directory: Path, document_id: str, prompt: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT type, EXISTS (SELECT 1 FROM document_pages WHERE document_id = d.id) AS has_pages
               FROM documents AS d WHERE id = ?""", (document_id,),
        ).fetchone()
        if row is None:
            raise KeyError(document_id)
        if row["type"] == "note" or not row["has_pages"]:
            raise ValueError("Questions require an uploaded document with readable text.")
        saved = connection.execute(
            f"""INSERT INTO questions (id, document_id, prompt, state) VALUES (?, ?, ?, 'queued')
                RETURNING {QUESTION_FIELDS}""", (str(uuid4()), document_id, prompt),
        ).fetchone()
        return _record(saved)


def get(directory: Path, document_id: str, question_id: str) -> dict | None:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            f"SELECT {QUESTION_FIELDS} FROM questions WHERE id = ? AND document_id = ?",
            (question_id, document_id),
        ).fetchone()
        return _record(row) if row else None


def recent(directory: Path, document_id: str) -> list[dict]:
    with closing(_connect(directory)) as connection:
        if connection.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone() is None:
            raise KeyError(document_id)
        rows = connection.execute(
            f"SELECT {QUESTION_FIELDS} FROM questions WHERE document_id = ? ORDER BY rowid DESC LIMIT 50",
            (document_id,),
        )
        return [_record(row) for row in rows]


def claim_next(directory: Path) -> dict | None:
    with closing(_connect(directory)) as connection, connection:
        row = connection.execute(
            """UPDATE questions SET state = 'running'
               WHERE id = (SELECT id FROM questions WHERE state = 'queued' ORDER BY rowid LIMIT 1)
               RETURNING id AS questionId, document_id AS documentId, prompt"""
        ).fetchone()
        return dict(row) if row is not None else None


def finish(directory: Path, question_id: str, answer: str, sources: list[dict]) -> None:
    with closing(_connect(directory)) as connection, connection:
        changed = connection.execute(
            """UPDATE questions SET state = 'done', answer = ?, sources = ?
               WHERE id = ? AND state = 'running'""",
            (answer, json.dumps(sources, ensure_ascii=False), question_id),
        ).rowcount
        if not changed:
            raise ValueError("Question is no longer running.")


def fail(directory: Path, question_id: str, error: str) -> None:
    with closing(_connect(directory)) as connection, connection:
        changed = connection.execute(
            "UPDATE questions SET state = 'failed', error = ? WHERE id = ? AND state = 'running'",
            (error, question_id),
        ).rowcount
        if not changed:
            raise ValueError("Question is no longer running.")


def recover_interrupted(directory: Path) -> int:
    """Called only after taking the shared worker lock."""
    with closing(_connect(directory)) as connection, connection:
        return connection.execute(
            "UPDATE questions SET state = 'failed', error = ? WHERE state = 'running'",
            ("Worker stopped before completing this question. Submit the question again.",),
        ).rowcount
