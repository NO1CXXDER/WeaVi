from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from logicmap import api, graph_store, question_store
from logicmap.storage import initialize_storage, register_upload


class PaperQuestionTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LOGICMAP_DATA_DIR=str(self.data), LOGICMAP_API_TOKEN="test"))
        self.client = self.enterContext(TestClient(api.app))
        self.auth = {"Authorization": "Bearer test"}

    def upload(self, **fields):
        return self.client.post("/api/documents", headers=self.auth, data=fields,
                                files={"file": ("paper.txt", "표본은 5개다.".encode(), "text/plain")})

    def test_analysis_focus_persists_for_original_attempt_and_retry(self):
        self.assertEqual(self.upload(analysisFocus="가" * 2001).status_code, 422)
        response = self.upload(analysisFocus="표본의 한계")
        self.assertEqual(response.status_code, 201, response.text)
        first = graph_store.claim_next(self.data)
        self.assertEqual(first["analysisFocus"], "표본의 한계")
        graph_store.fail_job(self.data, first, "retry")
        graph_store.retry_job(self.data, first["jobId"])
        initialize_storage(self.data)
        self.assertEqual(graph_store.claim_next(self.data)["analysisFocus"], "표본의 한계")

    def test_queued_questions_are_scoped_persisted_and_claimed_once(self):
        doc_id = self.upload().json()["documentId"]
        other_id = self.upload().json()["documentId"]
        url = f"/api/documents/{doc_id}/questions"
        response = self.client.post(url, headers=self.auth, json={"prompt": "  표본은 몇 개인가?  "})
        self.assertEqual(response.status_code, 202, response.text)
        queued = response.json()
        qid = queued["questionId"]
        self.assertEqual(queued, {"questionId": qid, "documentId": doc_id, "prompt": "표본은 몇 개인가?",
                                  "state": "queued", "sources": [], "answer": None, "error": None})
        item = url + "/" + qid
        self.assertEqual(self.client.get(item).status_code, 401)
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(f"/api/documents/{other_id}/questions/{qid}", headers=self.auth).status_code, 404)
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: question_store.claim_next(self.data), range(4)))
        self.assertEqual(claims.count(None), 3)
        self.assertEqual(self.client.get(item, headers=self.auth).json()["state"], "running")
        sources = [{"page": 1, "quote": "표본은 5개다."}]
        question_store.finish(self.data, qid, "5개입니다.", sources)
        with self.assertRaises(ValueError):
            question_store.fail(self.data, qid, "stale")
        newest = self.client.post(url, headers=self.auth, json={"prompt": "표본의 종류는?"}).json()
        question_store.claim_next(self.data)
        self.assertEqual(question_store.recover_interrupted(self.data), 1)
        initialize_storage(self.data)
        history = self.client.get(url, headers=self.auth).json()
        self.assertEqual([q["questionId"] for q in history], [newest["questionId"], qid])
        self.assertEqual(history[0]["state"], "failed")
        self.assertTrue(history[0]["error"])
        self.assertEqual(history[1], {**queued, "state": "done", "sources": sources, "answer": "5개입니다."})
        self.assertEqual(self.client.get(item, headers=self.auth).json(), history[1])

    def test_question_requires_auth_valid_prompt_and_document_text(self):
        url = f"/api/documents/{self.upload().json()['documentId']}/questions"
        self.assertEqual(self.client.post(url, json={"prompt": "question"}).status_code, 401)
        for prompt in ("  ", "x" * 2001, None, 5):
            with self.subTest(prompt=str(prompt)[:10]):
                self.assertEqual(self.client.post(url, headers=self.auth, json={"prompt": prompt}).status_code, 422)
        missing = "/api/documents/missing/questions"
        self.assertEqual(self.client.post(missing, headers=self.auth, json={"prompt": "hello"}).status_code, 404)
        self.assertEqual(self.client.get(missing, headers=self.auth).status_code, 404)
        note = self.client.post("/api/notes", headers=self.auth, json={"title": "note", "body": "hello"}).json()
        response = self.client.post(f"/api/documents/{note['documentId']}/questions",
                                    headers=self.auth, json={"prompt": "hello"})
        self.assertEqual(response.status_code, 409)
        unreadable = register_upload(self.data, "locked.pdf", "pdf", b"%PDF-locked", [], "Encrypted")
        response = self.client.post(f"/api/documents/{unreadable['documentId']}/questions",
                                    headers=self.auth, json={"prompt": "Which method?"})
        self.assertEqual(response.status_code, 409)
