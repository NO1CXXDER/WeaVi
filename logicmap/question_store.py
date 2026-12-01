import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .session_store import legacy_for_document
from .storage import _connect


QUESTION_FIELDS = "id AS questionId, document_id AS documentId, prompt, state, answer, sources, error"


def _record(row) -> dict:
    result = dict(row)
    result["sources"] = json.loads(result["sources"])
    return result


def _insert(connection: sqlite3.Connection, document_id: str, session_id: str | None, prompt: str) -> dict:
    document = connection.execute(
        """SELECT type, EXISTS (SELECT 1 FROM document_pages WHERE document_id = d.id) AS has_pages
           FROM documents AS d WHERE id = ?""", (document_id,),
    ).fetchone()
    if document is None:
        raise KeyError(document_id)
    if document["type"] == "note" or not document["has_pages"]:
        raise ValueError("Questions require an uploaded document with readable text.")
    if session_id is None:
        session_id = legacy_for_document(connection, document_id)
    saved = connection.execute(
        f"""INSERT INTO questions (id, document_id, session_id, prompt, state) VALUES (?, ?, ?, ?, 'queued')
            RETURNING {QUESTION_FIELDS}, session_id AS sessionId""",
        (str(uuid4()), document_id, session_id, prompt),
    ).fetchone()
    connection.execute(
        "UPDATE sessions SET updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now') WHERE id = ?", (session_id,),
    )
    return _record(saved)


def enqueue(directory: Path, document_id: str, prompt: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        record = _insert(connection, document_id, None, prompt)
        del record["sessionId"]
        return record


def enqueue_in_session(directory: Path, session_id: str, prompt: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        session = connection.execute("SELECT document_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            raise KeyError(session_id)
        return _insert(connection, session["document_id"], session_id, prompt)


def get(directory: Path, document_id: str, question_id: str) -> dict | None:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            f"""SELECT {QUESTION_FIELDS} FROM questions WHERE id = ? AND session_id =
                (SELECT id FROM sessions WHERE document_id = ? AND legacy = 1)""",
            (question_id, document_id),
        ).fetchone()
        return _record(row) if row else None


def get_in_session(directory: Path, session_id: str, question_id: str) -> dict | None:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            f"SELECT {QUESTION_FIELDS}, session_id AS sessionId FROM questions WHERE id = ? AND session_id = ?",
            (question_id, session_id),
        ).fetchone()
        return _record(row) if row else None


def recent(directory: Path, document_id: str) -> list[dict]:
    with closing(_connect(directory)) as connection:
        if connection.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone() is None:
            raise KeyError(document_id)
        rows = connection.execute(
            f"""SELECT {QUESTION_FIELDS} FROM questions WHERE session_id =
                (SELECT id FROM sessions WHERE document_id = ? AND legacy = 1) ORDER BY rowid DESC LIMIT 50""",
            (document_id,),
        )
        return [_record(row) for row in rows]


def recent_in_session(directory: Path, session_id: str) -> list[dict]:
    with closing(_connect(directory)) as connection:
        if connection.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is None:
            raise KeyError(session_id)
        rows = connection.execute(
            f"""SELECT {QUESTION_FIELDS}, session_id AS sessionId FROM questions
                WHERE session_id = ? ORDER BY rowid DESC LIMIT 50""",
            (session_id,),
        )
        return [_record(row) for row in rows]


def history_for_question(directory: Path, question_id: str) -> list[dict]:
    # Earlier answers guide interpretation only. Source evidence still comes from the paper.
    with closing(_connect(directory)) as connection:
        rows = connection.execute(
            """SELECT prior.prompt, prior.answer FROM questions AS current
               JOIN questions AS prior ON prior.session_id = current.session_id AND prior.rowid < current.rowid
               WHERE current.id = ? AND prior.state = 'done' AND prior.answer IS NOT NULL
               ORDER BY prior.rowid DESC LIMIT 6""", (question_id,),
        )
        history = []
        remaining = 12_000
        for row in rows:
            if history and len(row["prompt"]) + len(row["answer"]) > remaining:
                break
            # A single particularly long latest answer still provides some context.
            prompt = row["prompt"][:2000]
            answer = row["answer"][:remaining - len(prompt)]
            history.append({"prompt": prompt, "answer": answer})
            remaining -= len(prompt) + len(answer)
        return list(reversed(history))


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

def node_context(directory: Path, question_id: str):
    with closing(_connect(directory)) as db:
        db.execute("BEGIN")
        scope = db.execute("""SELECT ns.node_id, q.document_id FROM questions q
                            JOIN node_sessions ns ON ns.session_id=q.session_id WHERE q.id=?""", (question_id,)).fetchone()
        if not scope:
            return None
        node = scope["node_id"]
        edges = db.execute("""SELECT from_id, relation, to_id FROM logic_edges WHERE document_id=?
                            AND (from_id=? OR to_id=?)""", (scope["document_id"], node, node)).fetchall()
        rows = db.execute("""SELECT id, kind, text, status, page_number AS page, quote FROM logic_nodes
                           WHERE document_id=? AND (id=? OR id IN (SELECT from_id FROM logic_edges WHERE to_id=?)
                           OR id IN (SELECT to_id FROM logic_edges WHERE from_id=?)) ORDER BY rowid""",
                          (scope["document_id"], node, node, node)).fetchall()
        if not any(row["id"] == node for row in rows):
            raise ValueError("Selected node no longer exists")
        passages = [{"page": row["page"], "text": row["quote"]} for row in rows]
        context = {"selectedNode": node, "nodes": [{k: row[k] for k in ("id","kind","text","status","page")} for row in rows],
                   "edges": [dict(edge) for edge in edges]}
        return passages, context
