import os
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote
import unittest
from unittest.mock import patch

import pymupdf
from fastapi.testclient import TestClient

from logicmap import api, worker


AUTH = {"Authorization": "Bearer integration-test-token"}


def make_pdf(*, image_only=False, encrypted=False):
    with pymupdf.open() as document:
        page = document.new_page()
        if image_only:
            image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
            image.clear_with(255)
            page.insert_image(pymupdf.Rect(0, 0, 8, 8), pixmap=image)
        else:
            page.insert_text((72, 72), "The sample has selectable text.")
        if encrypted:
            return document.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="owner",
                user_pw="reader",
            )
        return document.tobytes()


class DocumentApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "LOGICMAP_DATA_DIR": str(self.directory),
            "LOGICMAP_API_TOKEN": "integration-test-token",
        }))
        self.session = self.enterContext(ExitStack())
        self.client = self.session.enter_context(TestClient(api.app))

    def upload(self, filename, data, content_type, headers=AUTH):
        return self.client.post(
            "/api/documents", files={"file": (filename, data, content_type)}, headers=headers
        )

    def test_delete_removes_only_selected_upload(self):
        paper, other = [self.upload("paper.txt", text, "text/plain").json()["documentId"]
                        for text in (b"First paper", b"Second paper")]
        url = "/api/documents/" + paper
        self.assertEqual(self.client.delete(url).status_code, 401)
        self.assertEqual(self.client.delete(url, headers=AUTH).status_code, 204)
        self.assertEqual(self.client.delete(url, headers=AUTH).status_code, 404)
        self.assertEqual([path.name for path in (self.directory / "uploads").iterdir()], [other])
        self.assertEqual([row["documentId"] for row in self.client.get("/api/documents", headers=AUTH).json()], [other])

    def test_uploaded_files_and_jobs_survive_reopening(self):
        expected = {}
        for name, data, media_type in [
            ("논문.pdf", make_pdf(), "application/pdf"),
            ("노트.md", "# 제목\n\n둘째 줄".encode(), "text/markdown"),
            ("원문.txt", "문서 첫 줄\n다음 줄".encode(), "text/plain"),
        ]:
            with self.subTest(filename=name):
                response = self.upload(name, data, media_type)
                self.assertEqual(response.status_code, 201, response.text)
                ids = response.json()
                self.assertTrue(ids["documentId"])
                self.assertTrue(ids["jobId"])
                expected[ids["documentId"]] = (ids["jobId"], data)
        self.assertEqual(len(expected), 3)
        self.assertEqual(len({job for job, _ in expected.values()}), 3)
        self.session.close()
        with TestClient(api.app) as reopened:
            listing = reopened.get("/api/documents", headers=AUTH)
            self.assertEqual(listing.status_code, 200, listing.text)
            self.assertEqual(
                {row["documentId"]: row["jobId"] for row in listing.json()},
                {doc: job for doc, (job, _) in expected.items()},
            )
            for job_id, _ in expected.values():
                job = reopened.get(f"/api/jobs/{job_id}", headers=AUTH)
                self.assertEqual(job.status_code, 200, job.text)
                self.assertEqual(job.json()["state"], "uploaded")
        stored_files = (self.directory / "uploads").rglob("*")
        originals = [p.read_bytes() for p in stored_files if p.is_file()]
        self.assertCountEqual(originals, [data for _, data in expected.values()])

    def test_unreadable_pdf_has_inspectable_failed_job(self):
        for name, data in [
            ("locked.pdf", make_pdf(encrypted=True)),
            ("scan.pdf", make_pdf(image_only=True)),
        ]:
            with self.subTest(filename=name):
                response = self.upload(name, data, "application/pdf")
                self.assertEqual(response.status_code, 201, response.text)
                ids = response.json()
                job = self.client.get(f"/api/jobs/{ids['jobId']}", headers=AUTH)
                self.assertEqual(job.status_code, 200, job.text)
                self.assertEqual(job.json()["state"], "failed")
                self.assertTrue(job.json()["error"].strip())

    def test_rejected_files_leave_no_documents_or_originals(self):
        for name, data, mime in [
            ("empty.txt", b"", "text/plain"),
            ("pretend.pdf", b"plain text masquerading as PDF", "application/pdf"),
            ("broken.md", b"\xff\x00", "text/markdown"),
            ("notes.exe", b"irrelevant", "application/octet-stream"),
        ]:
            with self.subTest(filename=name):
                response = self.upload(name, data, mime)
                self.assertIn(response.status_code, (400, 413, 415, 422), response.text)
        with patch.object(api, "MAX_UPLOAD_BYTES", 128):
            too_large = self.upload("large.txt", b"x" * 129, "text/plain")
        self.assertEqual(too_large.status_code, 413, too_large.text)
        listing = self.client.get("/api/documents", headers=AUTH)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json(), [])
        self.assertEqual(list((self.directory / "uploads").iterdir()), [])

    def test_workspace_loads_before_authentication(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertNotIn("integration-test-token", response.text)
        self.assertEqual(response.headers["cache-control"], "no-cache")
        for name in ("workspace.css", "app.js"):
            url = f"{api.WEB_PREFIX}/{name}"
            self.assertIn(url, response.text)
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get("/api/documents").status_code, 401)

    def test_workspace_version_tracks_imported_sidebar_module(self):
        module = self.directory / "library.js"
        module.write_text("export const version = 1")
        first = api.web_asset_prefix(self.directory)
        module.write_text("export const version = 2")
        self.assertNotEqual(first, api.web_asset_prefix(self.directory))
        for name in ("library.js", "composer.js", "graph.js", "session-dialog.js"):
            response = self.client.get(f"{api.WEB_PREFIX}/{name}")
            self.assertEqual(response.content, (api.WEB_DIR / name).read_bytes())

    def test_api_operations_require_local_token(self):
        for headers in [{}, {"Authorization": "Bearer wrong-token"}]:
            for method, url, kwargs in [
                ("GET", "/api/documents", {}),
                ("GET", "/api/jobs/missing", {}),
                ("POST", "/api/documents", {"files": {"file": ("a.txt", b"text", "text/plain")}}),
            ]:
                with self.subTest(endpoint=url, method=method, headers=headers):
                    response = self.client.request(method, url, headers=headers, **kwargs)
                    self.assertEqual(response.status_code, 401, response.text)
        missing = self.client.get("/api/jobs/missing", headers=AUTH)
        self.assertEqual(missing.status_code, 404)

    def test_retry_requeues_only_failed_jobs_and_keeps_ids(self):
        ids = self.upload("scan.pdf", make_pdf(image_only=True), "application/pdf").json()
        retry_url = f"/api/jobs/{ids['jobId']}/retry"
        self.assertEqual(self.client.post(retry_url).status_code, 401)
        result = self.client.post(retry_url, headers=AUTH)
        self.assertEqual(result.status_code, 202, result.text)
        queued = result.json()
        self.assertEqual(queued["documentId"], ids["documentId"])
        self.assertEqual(queued["jobId"], ids["jobId"])
        self.assertEqual(queued["state"], "uploaded")
        self.assertIsNone(queued["error"])
        self.assertEqual(self.client.post(retry_url, headers=AUTH).status_code, 409)
        self.assertEqual(self.client.post("/api/jobs/missing/retry", headers=AUTH).status_code, 404)

    def test_failed_extraction_retry_publishes_verified_graph_under_original_ids(self):
        text = "We observed a higher score."
        ids = self.upload("result.txt", text.encode(), "text/plain").json()
        job_url = f"/api/jobs/{ids['jobId']}"
        graph_url = f"/api/documents/{ids['documentId']}/graph"

        worker.process_next(self.directory, lambda _: {"nodes": [], "edges": []})
        self.assertEqual(self.client.get(job_url, headers=AUTH).json()["state"], "failed")
        self.assertEqual(self.client.post(job_url + "/retry", headers=AUTH).status_code, 202)
        raw = {"nodes": [{"tempId": "c1", "kind": "claim", "level": 1, "text": "Score increased",
                          "confidence": 0.8, "anchor": {"quote": text}}], "edges": []}
        worker.process_next(self.directory, lambda _: raw)

        job = self.client.get(job_url, headers=AUTH).json()
        self.assertEqual((job["state"], job["attempts"], job["jobId"]), ("done", 2, ids["jobId"]))
        graph = self.client.get(graph_url, headers=AUTH).json()
        node, = graph["nodes"]
        self.assertEqual(node["anchor"], {"documentId": ids["documentId"], "page": 1,
                                          "charStart": 0, "charEnd": len(text), "quote": text})
        self.assertEqual(self.client.post(job_url + "/retry", headers=AUTH).status_code, 409)

    def test_node_details_include_source_page_and_both_connection_directions(self):
        paragraphs = ["논문 도입부 🛰️", "효과가 컸다.", "측정값은 5였다.", "정확한 측정을 가정한다."]
        page = "\n".join(paragraphs)
        ids = self.upload("연구.txt", page.encode(), "text/plain").json()
        raw = {"nodes": [
            {"tempId": kind, "kind": kind, "level": level, "text": quote, "confidence": 0.9,
             "anchor": {"quote": quote}}
            for kind, level, quote in zip(("claim", "evidence", "assumption"), (1, 3, 2), paragraphs[1:])
        ], "edges": [
            {"from": "evidence", "to": "claim", "relation": "supports"},
            {"from": "claim", "to": "assumption", "relation": "assumes"},
        ]}
        worker.process_next(self.directory, lambda _: raw)
        graph = self.client.get(f"/api/documents/{ids['documentId']}/graph", headers=AUTH).json()
        nodes = {node["kind"]: node for node in graph["nodes"]}
        claim = nodes["claim"]
        url = f"/api/nodes/{claim['id']}"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get("/api/nodes/unknown", headers=AUTH).status_code, 404)
        response = self.client.get(url, headers=AUTH)
        self.assertEqual(response.status_code, 200, response.text)
        detail = response.json()
        self.assertEqual(detail["documentTitle"], "연구.txt")
        self.assertEqual(detail["pageText"], page)
        self.assertEqual(detail["anchor"]["charStart"], len(paragraphs[0]) + 1)
        for field in claim:
            self.assertEqual(detail[field], claim[field])
        self.assertCountEqual(detail["connections"], [
            {"nodeId": nodes["evidence"]["id"], "kind": "evidence", "text": paragraphs[2],
             "relation": "supports", "direction": "incoming"},
            {"nodeId": nodes["assumption"]["id"], "kind": "assumption", "text": paragraphs[3],
             "relation": "assumes", "direction": "outgoing"},
        ])

    def test_graph_access_before_first_extraction(self):
        ids = self.upload("notes.txt", b"Some evidence.", "text/plain").json()
        graph_url = f"/api/documents/{ids['documentId']}/graph"
        self.assertEqual(self.client.get(graph_url).status_code, 401)
        result = self.client.get(graph_url, headers=AUTH)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["nodes"], [])
        self.assertEqual(result.json()["edges"], [])
        self.assertEqual(self.client.get("/api/documents/missing/graph", headers=AUTH).status_code, 404)

    def test_authored_markdown_reopens_and_downloads_without_an_extraction_job(self):
        title = "연구 노트"
        body = "# 관찰 📝\r\n\r\n  두 번째 줄  \n"
        payload = {"title": title, "body": body}
        response = self.client.post("/api/notes", json=payload, headers=AUTH)
        self.assertEqual(response.status_code, 201, response.text)
        created = response.json()
        note_id = created["documentId"]
        self.assertEqual(created, {"documentId": note_id, **payload})
        self.assertEqual(self.client.get(f"/api/notes/{note_id}", headers=AUTH).json(), created)
        with patch("logicmap.extract.subprocess.run") as cli:
            self.assertFalse(worker.process_next(self.directory))
            base = f"/api/documents/{note_id}"
            summary = self.client.get(base + "/summary", headers=AUTH)
            self.assertEqual(summary.json()["claims"], [])
            download = self.client.get(base + "/export.md", headers=AUTH)
            self.assertEqual(download.content, body.encode())
            self.assertIn("text/markdown", download.headers["content-type"])
            self.assertIn(title + ".md", unquote(download.headers["content-disposition"]))
            cli.assert_not_called()
        row, = self.client.get("/api/documents", headers=AUTH).json()
        self.assertEqual((row["type"], row["jobId"]), ("note", None))

    def test_note_validation_and_private_read_endpoints(self):
        for payload in ({"title": " ", "body": "본문"}, {"title": "a", "body": " "},
                        {"title": "a" * 201, "body": "text"}, {"title": "a", "body": 123}):
            with self.subTest(payload=payload):
                result = self.client.post("/api/notes", json=payload, headers=AUTH)
                self.assertEqual(result.status_code, 422)
        with patch.object(api, "MAX_UPLOAD_BYTES", 10):
            res = self.client.post("/api/notes", json={"title": "a", "body": "한글 노트"}, headers=AUTH)
            self.assertEqual(res.status_code, 413)
        self.assertEqual(self.client.post("/api/notes", json={"title": "a", "body": "b"}).status_code, 401)
        for path in ("/api/notes/missing", "/api/documents/missing/summary", "/api/documents/missing/export.md"):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, headers=AUTH).status_code, 404)
        self.assertEqual(self.client.get("/api/documents", headers=AUTH).json(), [])

    def test_document_created_before_jobs_were_supported_is_listed(self):
        with closing(sqlite3.connect(self.directory / "logicmap.sqlite3")) as connection:
            connection.execute(
                "INSERT INTO documents (id, title, type, stored_path) VALUES (?, ?, ?, ?)",
                ("legacy", "기존 파일", "txt", "uploads/legacy"),
            )
            connection.commit()
        (self.directory / "uploads/legacy").write_text("보존할 원문", encoding="utf-8")
        response = self.client.get("/api/documents", headers=AUTH)
        self.assertEqual(response.status_code, 200, response.text)
        [document] = response.json()
        self.assertEqual(document["documentId"], "legacy")
        self.assertIsNone(document["jobId"])
        self.assertIsNone(document["state"])
