from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from logicmap import api, graph_store, storage


AUTH = {"Authorization": "Bearer project-test"}
TEXT = "연구 결과가 유의미했습니다."


class ProjectApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LOGICMAP_DATA_DIR=str(self.directory),
                                     LOGICMAP_API_TOKEN="project-test"))
        self.client = self.enterContext(TestClient(api.app))

    def project(self, name):
        response = self.client.post("/api/projects", headers=AUTH, json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def upload(self, **fields):
        return self.client.post("/api/documents", headers=AUTH, data=fields,
                                files={"file": ("paper.txt", TEXT.encode(), "text/plain")})

    def note(self, **fields):
        return self.client.post("/api/notes", headers=AUTH, json={"title": "메모", "body": "# 관찰\n", **fields})

    def documents(self):
        response = self.client.get("/api/documents", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        return {row["documentId"]: row for row in response.json()}

    def test_project_lifecycle_validates_names_keeps_creation_date_and_requires_auth(self):
        project = self.project("  읽는 논문  ")
        pid = project["projectId"]
        self.assertEqual(project["name"], "읽는 논문")
        self.assertTrue(project["createdAt"].endswith("Z"))
        self.assertEqual(datetime.fromisoformat(project["createdAt"]).tzinfo, timezone.utc)
        url = "/api/projects/" + pid
        for method, path, kwargs in [
            ("GET", "/api/projects", {}), ("POST", "/api/projects", {"json": {"name": "x"}}),
            ("PATCH", url, {"json": {"name": "x"}}), ("DELETE", url, {}),
            ("PATCH", "/api/documents/missing/project", {"json": {"projectId": pid}}),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path, **kwargs).status_code, 401)
        for name in [" ", "x" * 201, "한 줄\n두 줄"]:
            with self.subTest(name=name):
                self.assertEqual(self.client.post("/api/projects", json={"name": name}, headers=AUTH).status_code, 422)
                self.assertEqual(self.client.patch(url, json={"name": name}, headers=AUTH).status_code, 422)
        renamed = self.client.patch(url, headers=AUTH, json={"name": "검토 완료"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json(), {**project, "name": "검토 완료"})
        self.assertEqual(self.client.get("/api/projects", headers=AUTH).json(), [renamed.json()])
        deleted = self.client.delete(url, headers=AUTH)
        self.assertEqual((deleted.status_code, deleted.content), (204, b""))
        self.assertEqual(self.client.delete(url, headers=AUTH).status_code, 404)
        self.assertEqual(self.client.patch(url, headers=AUTH, json={"name": "x"}).status_code, 404)
        self.assertEqual(self.client.get("/api/projects", headers=AUTH).json(), [])

    def test_deleting_project_unfiles_paper_and_note_but_preserves_original_and_graph(self):
        pid = self.project("시연")["projectId"]
        paper_response = self.upload(projectId=pid, analysisFocus="표본")
        self.assertEqual(paper_response.status_code, 201, paper_response.text)
        ids = paper_response.json()
        self.assertEqual(set(ids), {"documentId", "jobId"})
        paper_id = ids["documentId"]
        note = self.note(projectId=pid)
        self.assertEqual(note.status_code, 201, note.text)
        note_id = note.json()["documentId"]
        self.assertEqual(note.json(), {"documentId": note_id, "title": "메모", "body": "# 관찰\n"})

        other_pid = self.project("다른 프로젝트")["projectId"]
        other_note = self.note(projectId=other_pid)
        self.assertEqual(other_note.status_code, 201, other_note.text)
        other_id = other_note.json()["documentId"]

        job = graph_store.claim_next(self.directory)
        self.assertEqual(job["analysisFocus"], "표본")
        graph_store.save_result(self.directory, job, [TEXT], {"nodes": [{
            "id": "claim", "kind": "claim", "text": "유의미한 결과", "level": 1, "status": "ai_extracted",
            "confidence": 0.9, "anchor": {"quote": TEXT, "page": 1, "charStart": 0, "charEnd": len(TEXT)},
        }], "edges": []})
        graph_url = f"/api/documents/{paper_id}/graph"
        graph = self.client.get(graph_url, headers=AUTH).json()
        self.assertEqual([n["id"] for n in graph["nodes"]], ["claim"])
        before = self.documents()
        self.assertEqual({before[id_]["projectId"] for id_ in (paper_id, note_id)}, {pid})
        storage.initialize_storage(self.directory)
        self.assertEqual(self.documents(), before)
        self.assertEqual(self.client.delete(f"/api/projects/{pid}", headers=AUTH).status_code, 204)
        storage.initialize_storage(self.directory)
        after = self.documents()
        self.assertEqual(after[paper_id], {**before[paper_id], "projectId": None})
        self.assertEqual(after[note_id], {**before[note_id], "projectId": None})
        self.assertEqual(after[other_id], before[other_id])
        self.assertEqual(self.client.get(graph_url, headers=AUTH).json(), graph)
        self.assertEqual(self.client.get(f"/api/notes/{note_id}", headers=AUTH).json(), note.json())
        self.assertEqual((self.directory / "uploads" / paper_id).read_bytes(), TEXT.encode())
        self.assertEqual(storage.get_job(self.directory, ids["jobId"])["state"], "done")

    def test_move_unassigned_document_between_projects_and_reject_unknown_targets_atomically(self):
        a, b = self.project("A")["projectId"], self.project("B")["projectId"]
        ids = self.upload().json()
        paper_id = ids["documentId"]
        url = f"/api/documents/{paper_id}/project"
        initial = self.documents()[paper_id]
        self.assertIsNone(initial["projectId"])
        self.assertTrue(initial["createdAt"].endswith("Z"))
        for pid in (a, b, None):
            moved = self.client.patch(url, headers=AUTH, json={"projectId": pid})
            self.assertEqual(moved.status_code, 200, moved.text)
            self.assertEqual(moved.json(), {"documentId": paper_id, "projectId": pid})
            self.assertEqual(self.documents()[paper_id], {**initial, "projectId": pid})
        self.assertEqual(self.client.patch("/api/documents/missing/project", headers=AUTH,
                                           json={"projectId": a}).status_code, 404)

        self.assertEqual(self.client.patch(url, headers=AUTH, json={"projectId": "missing"}).status_code, 404)
        self.assertEqual(self.upload(projectId="missing").status_code, 404)
        self.assertEqual(self.note(projectId="missing").status_code, 404)
        self.assertEqual(self.documents(), {paper_id: initial})
        self.assertEqual({p.name for p in (self.directory / "uploads").iterdir()}, {paper_id})


class LegacyProjectMigrationTests(unittest.TestCase):
    def test_old_document_survives_repeated_migration_with_utc_creation_and_no_project(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        uploads = directory / "uploads"
        uploads.mkdir()
        doc_id = "4df79d77-5852-4d90-94e3-eb71117001de"
        (uploads / doc_id).write_bytes(TEXT.encode())
        with closing(sqlite3.connect(directory / "logicmap.sqlite3")) as db, db:
            db.execute("""CREATE TABLE documents (id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL,
                       type TEXT NOT NULL, stored_path TEXT NOT NULL,
                       created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?)",
                       (doc_id, "옛 메모", "note", "uploads/" + doc_id, "2025-01-02 03:04:05"))
        storage.initialize_storage(directory)
        storage.initialize_storage(directory)
        row, = storage.list_documents(directory)
        self.assertEqual(row["documentId"], doc_id)
        self.assertIsNone(row["projectId"])
        self.assertTrue(row["createdAt"].endswith("Z"))
        self.assertEqual(datetime.fromisoformat(row["createdAt"]),
                         datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
        self.assertEqual(storage.get_note(directory, doc_id)["body"], TEXT)
        pid = storage.create_project(directory, "아카이브")["projectId"]
        storage.move_document(directory, doc_id, pid)
        storage.initialize_storage(directory)
        self.assertEqual(storage.list_documents(directory), [{**row, "projectId": pid}])
