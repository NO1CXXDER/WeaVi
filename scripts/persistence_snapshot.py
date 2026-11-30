"""Print a comparable, read-only snapshot of one completed PDF and one saved note."""

import argparse
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID


def json_digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_id", type=UUID)
    parser.add_argument("note_id", type=UUID)
    args = parser.parse_args()
    paper_id, note_id = str(args.paper_id), str(args.note_id)

    token = os.environ.get("LOGICMAP_API_TOKEN")
    require(token, "LOGICMAP_API_TOKEN must be set in the API container.")
    opener = build_opener(ProxyHandler({}))

    def fetch(path):
        request = Request("http://127.0.0.1:8765/api/" + path, headers={"Authorization": "Bearer " + token})
        with opener.open(request, timeout=15) as response:
            return response.read()

    uploads = Path(os.environ.get("LOGICMAP_DATA_DIR", "/data")) / "uploads"

    def original(document_id):
        path = uploads / document_id
        require(path.resolve().parent == uploads.resolve() and not path.is_symlink(), "Invalid original file path.")
        return path.read_bytes()

    docs = {row["documentId"]: row for row in json.loads(fetch("documents"))}
    require(paper_id in docs and docs[paper_id]["type"] == "pdf", "PDF document not found.")
    require(note_id in docs and docs[note_id]["type"] == "note", "Note not found.")
    require(docs[note_id]["jobId"] is None, "Unexpected extraction job for a note.")
    require(docs[paper_id]["jobId"] and docs[paper_id]["state"] == "done",
            "처리가 완료된 PDF를 선택하세요.")
    job_id = str(UUID(docs[paper_id]["jobId"]))
    job = json.loads(fetch("jobs/" + job_id))
    require(job["jobId"] == job_id and job["documentId"] == paper_id and job["state"] == "done",
            "PDF extraction must be complete.")

    paper = "documents/" + paper_id
    graph = json.loads(fetch(paper + "/graph"))
    summary = json.loads(fetch(paper + "/summary"))
    require(graph["documentId"] == summary["documentId"] == paper_id and graph["nodes"],
            "Expected a saved graph for the selected PDF.")
    node_details = {}
    for node in graph["nodes"]:
        node_id = str(UUID(node["id"]))
        detail = json.loads(fetch("nodes/" + node_id))
        anchor = detail["anchor"]
        start, end = anchor["charStart"], anchor["charEnd"]
        page = detail["pageText"]
        require(detail["id"] == node_id and anchor["documentId"] == paper_id and anchor == node["anchor"]
                and 0 <= start < end <= len(page) and page[start:end] == anchor["quote"],
                "Stored anchor does not match the source page.")
        node_details[node_id] = json_digest(detail)

    note = json.loads(fetch("notes/" + note_id))
    note_bytes = note["body"].encode("utf-8")
    note_md = fetch("documents/" + note_id + "/export.md")
    require(note["documentId"] == note_id and note_bytes == original(note_id) == note_md,
            "Note API, stored original and Markdown export must agree.")
    paper_bytes = original(paper_id)
    require(paper_bytes.startswith(b"%PDF-"), "Stored PDF signature is missing.")
    manifest = {
        "paper": {
            "documentId": paper_id, "originalSha256": hashlib.sha256(paper_bytes).hexdigest(),
            "job": {field: job[field] for field in ("jobId", "state", "attempts")},
            "graphSha256": json_digest(graph), "summarySha256": json_digest(summary),
            "nodes": len(graph["nodes"]), "edges": len(graph["edges"]), "nodeDetailSha256": node_details,
            "markdownSha256": hashlib.sha256(fetch(paper + "/export.md")).hexdigest(),
        },
        "note": {
            "documentId": note_id, "noteSha256": json_digest(note),
            "originalSha256": hashlib.sha256(note_bytes).hexdigest(),
            "markdownSha256": hashlib.sha256(note_md).hexdigest(),
        },
    }
    print(json.dumps(manifest, sort_keys=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        raise SystemExit(f"LogicMap API returned HTTP {error.code}.") from None
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        # An invalid header or API response may contain private data.
        raise SystemExit(f"Could not read snapshot ({type(error).__name__}).") from None
