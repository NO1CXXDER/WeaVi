from contextlib import closing
from pathlib import Path

from .storage import _connect


JOB_FIELDS = "id AS jobId, document_id AS documentId, state, error, attempts"


def claim_next(directory: Path) -> dict | None:
    """Claim the oldest queued job in one write, including its new attempt number."""
    with closing(_connect(directory)) as connection, connection:
        row = connection.execute(
            f"""
            UPDATE jobs SET
                attempts = attempts + 1,
                state = CASE WHEN EXISTS (
                    SELECT 1 FROM document_pages WHERE document_id = jobs.document_id
                ) THEN 'extracting' ELSE 'parsing' END
            WHERE id = (SELECT id FROM jobs WHERE state = 'uploaded' ORDER BY rowid LIMIT 1)
            RETURNING {JOB_FIELDS}, analysis_focus AS analysisFocus, target_type AS paperType
            """
        ).fetchone()
        if row is None:
            return None
        job = dict(row)
        if job["paperType"] is None:
            del job["paperType"]
        if not job["analysisFocus"]:
            del job["analysisFocus"]
        return job


def retry_job(directory: Path, job_id: str) -> dict:
    with closing(_connect(directory)) as connection, connection:
        row = connection.execute(
            f"""UPDATE jobs SET state = 'uploaded', error = NULL
                WHERE id = ? AND state = 'failed' RETURNING {JOB_FIELDS}""",
            (job_id,),
        ).fetchone()
        if row is not None:
            return dict(row)
        if connection.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
            raise KeyError(job_id)
        raise ValueError("Only failed jobs can be retried.")


def queue_reanalysis(directory: Path, document_id: str, paper_type: str) -> bool:
    with closing(_connect(directory)) as db, db:
        return bool(db.execute("""UPDATE jobs SET target_type=?, state='uploaded', error=NULL
                        WHERE document_id=? AND state IN ('done','failed')""",
                               (paper_type, document_id)).rowcount)


def recover_interrupted(directory: Path) -> int:
    """Run after obtaining the worker lock, before claiming new work."""
    with closing(_connect(directory)) as connection, connection:
        return connection.execute(
            """UPDATE jobs SET state = 'failed', error = ?
               WHERE state IN ('parsing', 'extracting')""",
            ("Worker stopped before completing this attempt. Retry the job.",),
        ).rowcount


def load_pages(directory: Path, document_id: str) -> list[str]:
    with closing(_connect(directory)) as connection:
        rows = connection.execute(
            "SELECT text FROM document_pages WHERE document_id = ? ORDER BY page_number",
            (document_id,),
        )
        return [row["text"] for row in rows]


def load_original(directory: Path, document_id: str) -> tuple[str, bytes]:
    with closing(_connect(directory)) as connection:
        row = connection.execute(
            "SELECT type, stored_path FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    if row is None:
        raise KeyError(document_id)
    path = (directory / row["stored_path"]).resolve()
    if not path.is_relative_to((directory / "uploads").resolve()):
        raise ValueError("Original document must be inside the uploads directory.")
    return row["type"], path.read_bytes()


def start_extraction(directory: Path, job: dict) -> None:
    with closing(_connect(directory)) as connection, connection:
        changed = connection.execute(
            """UPDATE jobs SET state = 'extracting'
               WHERE id = ? AND document_id = ? AND attempts = ? AND state = 'parsing'""",
            (job["jobId"], job["documentId"], job["attempts"]),
        ).rowcount
        if not changed:
            raise ValueError("This attempt is no longer parsing.")


def fail_job(directory: Path, job: dict, error: str) -> None:
    with closing(_connect(directory)) as connection, connection:
        changed = connection.execute(
            """UPDATE jobs SET state = 'failed', error = ?
               WHERE id = ? AND document_id = ? AND attempts = ? AND state IN ('parsing', 'extracting')""",
            (error, job["jobId"], job["documentId"], job["attempts"]),
        ).rowcount
        if not changed:
            raise ValueError("This attempt is no longer active.")


def save_result(directory: Path, job: dict, pages: list[str], graph: dict) -> None:
    document_id = job["documentId"]
    with closing(_connect(directory)) as connection, connection:
        # Readers see 'done' and the replacement graph together when this transaction commits.
        changed = connection.execute(
            """UPDATE jobs SET state = 'done', error = NULL
               WHERE id = ? AND document_id = ? AND attempts = ? AND state = 'extracting'""",
            (job["jobId"], document_id, job["attempts"]),
        ).rowcount
        if not changed:
            raise ValueError("This attempt is no longer extracting.")
        if job.get("paperType"):
            # Reanalysis uses the same immutable source pages. Retain the old graph for node chats.
            connection.execute("UPDATE logic_nodes SET archived=1 WHERE document_id=? AND archived=0", (document_id,))
            connection.execute("UPDATE documents SET paper_type=? WHERE id=?", (job["paperType"], document_id))
            connection.executemany("INSERT INTO document_pages VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                   ((document_id, n, text) for n, text in enumerate(pages, 1)))
        else:
            connection.execute("DELETE FROM logic_nodes WHERE document_id = ?", (document_id,))
            connection.execute("DELETE FROM document_pages WHERE document_id = ?", (document_id,))
            connection.executemany(
                "INSERT INTO document_pages (document_id, page_number, text) VALUES (?, ?, ?)",
                ((document_id, n, text) for n, text in enumerate(pages, start=1)),
            )
        for node in graph["nodes"]:
            anchor = node["anchor"]
            connection.execute(
                """INSERT INTO logic_nodes
                   (id, document_id, kind, text, level, confidence, status, page_number, char_start, char_end, quote)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (node["id"], document_id, node["kind"], node["text"], node["level"], node["confidence"],
                 node["status"], anchor["page"], anchor["charStart"], anchor["charEnd"], anchor["quote"]),
            )
        connection.executemany(
            "INSERT INTO logic_edges (id, document_id, from_id, to_id, relation) VALUES (?, ?, ?, ?, ?)",
            ((edge["id"], document_id, edge["from"], edge["to"], edge["relation"]) for edge in graph["edges"]),
        )


NODE_COLUMNS = """
    n.id, n.kind, n.text, n.level, n.confidence, n.status, n.document_id AS documentId,
    n.page_number AS page, n.char_start AS charStart, n.char_end AS charEnd, n.quote
"""


def _with_anchor(row) -> dict:
    node = dict(row)
    node["anchor"] = {key: node.pop(key) for key in ("documentId", "page", "charStart", "charEnd", "quote")}
    return node


def get_graph(directory: Path, document_id: str, *, include_document: bool = False) -> dict | None:
    with closing(_connect(directory)) as connection, connection:
        # Hold a single snapshot while reading both halves of the graph during retries.
        connection.execute("BEGIN")
        document = connection.execute(
            """SELECT d.title, d.paper_type AS paperType, CASE WHEN EXISTS (SELECT 1 FROM drafts WHERE document_id=d.id)
               THEN 'draft' ELSE d.type END AS type, j.state FROM documents AS d
               LEFT JOIN jobs AS j ON d.id = j.document_id WHERE d.id = ?""", (document_id,),
        ).fetchone()
        if document is None:
            return None
        rows = connection.execute(
            f"SELECT {NODE_COLUMNS} FROM logic_nodes AS n WHERE n.document_id = ? AND n.archived=0 ORDER BY n.rowid",
            (document_id,),
        )
        nodes = [_with_anchor(row) for row in rows]
        edges = connection.execute(
            """SELECT id, from_id AS "from", to_id AS "to", relation
               FROM logic_edges WHERE document_id = ? AND from_id IN (SELECT id FROM logic_nodes WHERE archived=0) ORDER BY rowid""",
            (document_id,),
        )
        graph = {"documentId": document_id, "nodes": nodes, "edges": [dict(edge) for edge in edges]}
        if document["paperType"]:
            from .paper_types import PROFILES
            profile = PROFILES[document["paperType"]]
            graph.update(paperType=document["paperType"], typeName=profile["name"], layerNames=profile["layers"])
            for node in nodes:
                node["roleLabel"] = profile["roles"][f'{node["kind"]}:{node["level"]}']
        if include_document:
            graph.update(document)
        return graph


def get_node(directory: Path, node_id: str) -> dict | None:
    with closing(_connect(directory)) as connection, connection:
        connection.execute("BEGIN")
        row = connection.execute(
            f"""SELECT {NODE_COLUMNS}, d.title AS documentTitle, p.text AS pageText
                FROM logic_nodes AS n
                JOIN documents AS d ON d.id = n.document_id
                JOIN document_pages AS p ON p.document_id = n.document_id AND p.page_number = n.page_number
                WHERE n.id = ?""",
            (node_id,),
        ).fetchone()
        if row is None:
            return None
        node = _with_anchor(row)
        neighbors = connection.execute(
            """
            WITH neighbors(node_id, relation, direction, position) AS (
                SELECT from_id, relation, 'incoming', rowid FROM logic_edges WHERE to_id = ?
                UNION ALL
                SELECT to_id, relation, 'outgoing', rowid FROM logic_edges WHERE from_id = ?
            )
            SELECT n.id AS nodeId, n.kind, n.text, neighbors.relation, neighbors.direction
            FROM neighbors JOIN logic_nodes AS n ON n.id = neighbors.node_id
            ORDER BY neighbors.position, neighbors.direction
            """,
            (node_id, node_id),
        )
        node["connections"] = [dict(neighbor) for neighbor in neighbors]
        return node
