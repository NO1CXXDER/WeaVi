from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from logicmap import api, question_store
from logicmap.storage import initialize_storage


AUTH = {"Authorization": "Bearer session-test"}


class SessionApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LOGICMAP_DATA_DIR=str(self.directory),
                                     LOGICMAP_API_TOKEN="session-test"))
        self.client = self.enterContext(TestClient(api.app))

    def request(self, method, path, expected, **kwargs):
        response = self.client.request(method, "/api" + path, headers=AUTH, **kwargs)
        self.assertEqual(response.status_code, expected, response.text)
        if expected != 204:
            return response.json()

    def paper(self, filename="paper.txt"):
        return self.request("POST", "/documents", 201, files={
            "file": (filename, "표본은 다섯 개였다.".encode(), "text/plain"),
        })["documentId"]

    def session(self, paper_id, title, **extra):
        return self.request("POST", "/sessions", 201, json={
            "documentId": paper_id, "title": title, **extra,
        })["sessionId"]

    def ask(self, path, prompt):
        return self.request("POST", path, 202, json={"prompt": prompt})["questionId"]

    def test_sessions_require_auth_and_validate_references_and_patch_fields(self):
        paper_id = self.paper()
        session_id = self.session(paper_id, "토론")
        item = "/sessions/" + session_id
        questions = item + "/questions"
        question_id = self.ask(questions, "근거는?")
        for method, path, payload in [
            ("GET", "/sessions", None),
            ("POST", "/sessions", {"documentId": paper_id, "title": "토론"}),
            ("PATCH", item, {"title": "새 제목"}),
            ("GET", questions, None),
            ("POST", questions, {"prompt": "근거는?"}),
            ("GET", questions + "/" + question_id, None),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, "/api" + path, json=payload).status_code, 401)
        self.request("POST", "/sessions", 404, json={"documentId": "missing", "title": "토론"})
        self.request("POST", "/sessions", 404, json={"documentId": paper_id, "title": "토론", "projectId": "missing"})
        note = self.request("POST", "/notes", 201, json={"title": "메모", "body": "내용"})
        self.request("POST", "/sessions", 409, json={"documentId": note["documentId"], "title": "토론"})
        for invalid in [{}, {"title": None}, {"title": "  "}, {"documentId": self.paper("another.txt")}]:
            self.request("PATCH", item, 422, json=invalid)
        self.request("PATCH", item, 404, json={"projectId": "missing"})
        self.request("PATCH", "/sessions/missing", 404, json={"title": "토론"})
        self.request("GET", "/sessions/missing/questions", 404)
        self.request("POST", "/sessions/missing/questions", 404, json={"prompt": "첫 질문"})

    def test_rename_move_and_delete_project_do_not_lose_session_or_paper(self):
        paper_id = self.paper()
        project_id = self.request("POST", "/projects", 201, json={"name": "문헌 검토"})["projectId"]
        session_id = self.session(paper_id, "가설", projectId=project_id)
        item = "/sessions/" + session_id
        questions = item + "/questions"
        question_id = self.ask(questions, "표본은?")
        renamed = self.request("PATCH", item, 200, json={"title": "표본 검토"})
        self.assertEqual((renamed["title"], renamed["projectId"]), ("표본 검토", project_id))
        moved = self.request("PATCH", item, 200, json={"projectId": None})
        self.assertEqual((moved["title"], moved["projectId"]), ("표본 검토", None))
        self.request("PATCH", item, 200, json={"projectId": project_id})
        self.request("DELETE", "/projects/" + project_id, 204)
        initialize_storage(self.directory)
        sessions = self.request("GET", "/sessions", 200)
        stored = next(row for row in sessions if row["sessionId"] == session_id)
        self.assertIs(stored["isDefault"], False)
        self.assertEqual(stored["documentId"], paper_id)
        self.assertEqual(stored["title"], "표본 검토")
        self.assertIsNone(stored["projectId"])
        self.assertEqual(self.request("GET", questions, 200)[0]["questionId"], question_id)
        self.assertIn(paper_id, [doc["documentId"] for doc in self.request("GET", "/documents", 200)])

    def test_same_paper_chats_other_papers_and_legacy_chat_have_separate_questions(self):
        paper_id, other_id = self.paper("first.txt"), self.paper("second.txt")
        paths = []
        ids = []
        for doc_id, title in [(paper_id, "방법"), (paper_id, "결과"), (other_id, "방법")]:
            sid = self.session(doc_id, title)
            path = "/sessions/" + sid + "/questions"
            qid = self.ask(path, title)
            fetched = self.request("GET", path + "/" + qid, 200)
            self.assertEqual((fetched["sessionId"], fetched["documentId"]), (sid, doc_id))
            paths.append(path)
            ids.append(qid)
        legacy = "/documents/" + paper_id + "/questions"
        legacy_id = self.ask(legacy, "이전 API를 통한 질문")
        for path, own_id in zip(paths + [legacy], ids + [legacy_id]):
            rows = self.request("GET", path, 200)
            self.assertEqual([row["questionId"] for row in rows], [own_id])
            for unrelated_id in set(ids + [legacy_id]) - {own_id}:
                self.request("GET", path + "/" + unrelated_id, 404)

    def test_followup_context_uses_only_prior_completed_turns_in_its_session(self):
        paper_id = self.paper()
        left = "/sessions/" + self.session(paper_id, "첫 대화") + "/questions"
        right = "/sessions/" + self.session(paper_id, "다른 대화") + "/questions"
        for path, prompt, answer in [
            (left, "첫 질문", "첫 답"), (right, "다른 세션의 질문", "다른 답"),
            (left, "실패한 질문", None), (left, "둘째 질문", "둘째 답"),
        ]:
            qid = self.ask(path, prompt)
            self.assertEqual(question_store.claim_next(self.directory)["questionId"], qid)
            if answer is None:
                question_store.fail(self.directory, qid, "시범 실패")
            else:
                question_store.finish(self.directory, qid, answer, [])
        target = self.ask(left, "그럼 결론은?")
        self.assertEqual(question_store.claim_next(self.directory)["questionId"], target)
        later = self.ask(left, "나중에 접수된 질문")
        self.assertEqual(question_store.claim_next(self.directory)["questionId"], later)
        question_store.finish(self.directory, later, "나중 답", [])
        self.assertEqual(question_store.history_for_question(self.directory, target), [
            {"prompt": "첫 질문", "answer": "첫 답"}, {"prompt": "둘째 질문", "answer": "둘째 답"},
        ])


class SessionMigrationTests(unittest.TestCase):
    def test_pre_session_database_keeps_legacy_questions_states_answers_and_citations(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LOGICMAP_DATA_DIR=str(directory),
                                     LOGICMAP_API_TOKEN="session-test"))
        sources = [{"page": 2, "quote": "기존 답변의 근거"}]
        rows = [
            ("done", "a", "완료된 질문", "done", "보존할 답", json.dumps(sources), None),
            ("queued", "a", "대기 중", "queued", None, "[]", None),
            ("running", "a", "실행 중", "running", None, "[]", None),
            ("failed", "b", "실패 기록", "failed", None, "[]", "보존할 오류"),
        ]
        # Start with the actual previous relationships, without any session tables or columns.
        with closing(sqlite3.connect(directory / "logicmap.sqlite3")) as connection:
            connection.executescript("""
                CREATE TABLE projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO projects(id,name) VALUES ('folder','기존 폴더');
                CREATE TABLE documents (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL,
                    stored_path TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL
                );
                INSERT INTO documents(id,title,type,stored_path) VALUES
                    ('a','논문 A','txt','uploads/a'), ('b','논문 B','txt','uploads/b'),
                    ('unfiled','미분류 논문','txt','uploads/unfiled');
                INSERT INTO documents(id,title,type,stored_path,project_id)
                    VALUES ('c','폴더 내 논문','pdf','uploads/c','folder'),
                           ('n','폴더 내 직접 쓴 노트','note','uploads/n','folder');
                CREATE TABLE questions (
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
                    prompt TEXT NOT NULL, state TEXT NOT NULL, answer TEXT,
                    sources TEXT NOT NULL DEFAULT '[]', error TEXT
                );
            """)
            connection.executemany("INSERT INTO questions VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            connection.commit()
        initialize_storage(directory)
        with TestClient(api.app) as client:  # Lifespan runs initialization a second time.
            response = client.get("/api/sessions", headers=AUTH)
            self.assertEqual(response.status_code, 200, response.text)
            sessions = response.json()
            self.assertCountEqual([s["documentId"] for s in sessions], ["a", "b", "c"])
            filed = next(s for s in sessions if s["documentId"] == "c")
            self.assertEqual((filed["title"], filed["projectId"]), ("폴더 내 논문", "folder"))
            for session in sessions:
                self.assertIs(session["isDefault"], True)
                doc_id = session["documentId"]
                session_path = "/api/sessions/" + session["sessionId"] + "/questions"
                legacy_path = "/api/documents/" + doc_id + "/questions"
                session_rows = client.get(session_path, headers=AUTH).json()
                legacy_rows = client.get(legacy_path, headers=AUTH).json()
                for record in session_rows:
                    self.assertEqual(record["sessionId"], session["sessionId"])
                expected = [{"questionId": qid, "documentId": paper, "prompt": prompt, "state": state,
                             "answer": ans, "sources": json.loads(refs), "error": err}
                            for qid, paper, prompt, state, ans, refs, err in reversed(rows) if paper == doc_id]
                self.assertEqual(legacy_rows, expected)
                self.assertEqual([{k: v for k, v in q.items() if k != "sessionId"} for q in session_rows], expected)
