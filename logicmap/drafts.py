"""Editable argument maps. Each authored block has a stable source segment."""
from contextlib import closing
from uuid import uuid4

from .storage import _connect, _new_document


def create(directory, title):
    with _new_document(directory, title, "md", b"") as (db, document_id):
        db.execute("INSERT INTO drafts VALUES (?, 0)", (document_id,))
    return {"documentId": document_id}


def save_block(directory, document_id, block):
    text = block.text.strip()
    source = block.source.strip() or text
    with closing(_connect(directory)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        draft = db.execute("SELECT revision FROM drafts WHERE document_id=?", (document_id,)).fetchone()
        if not draft:
            raise KeyError(document_id)
        if draft["revision"] != block.revision:
            raise ValueError("Draft changed")
        targets = set(block.claims)
        claims = db.execute("SELECT id FROM logic_nodes WHERE document_id=? AND kind='claim'", (document_id,))
        if (block.kind == "claim" and targets) or targets - {row["id"] for row in claims}:
            raise ValueError("Invalid claim")
        node_id = block.id or str(uuid4())
        if block.id:
            node = db.execute("SELECT page_number FROM logic_nodes WHERE document_id=? AND id=? AND kind=?",
                              (document_id, node_id, block.kind)).fetchone()
            if not node:
                raise KeyError(node_id)
            page = node["page_number"]
            db.execute("UPDATE document_pages SET text=? WHERE document_id=? AND page_number=?", (source, document_id, page))
            db.execute("UPDATE logic_nodes SET text=?, quote=?, char_end=? WHERE id=?", (text, source, len(source), node_id))
            db.execute("DELETE FROM logic_edges WHERE from_id=?", (node_id,))
        else:
            page = db.execute("SELECT coalesce(max(page_number),0)+1 FROM document_pages WHERE document_id=?",
                              (document_id,)).fetchone()[0]
            db.execute("INSERT INTO document_pages VALUES (?,?,?)", (document_id, page, source))
            db.execute("""INSERT INTO logic_nodes (id,document_id,kind,text,level,confidence,status,page_number,
                       char_start,char_end,quote) VALUES (?,?,?,?,?,1,'user_created',?,0,?,?)""",
                       (node_id, document_id, block.kind, text, 1 if block.kind == "claim" else 3, page, len(source), source))
        db.executemany("INSERT INTO logic_edges (id,document_id,from_id,to_id,relation) VALUES (?,?,?,?,'supports')",
                       [(str(uuid4()), document_id, node_id, target) for target in sorted(targets)])
        db.execute("UPDATE drafts SET revision=revision+1 WHERE document_id=?", (document_id,))
    return {"nodeId": node_id}
