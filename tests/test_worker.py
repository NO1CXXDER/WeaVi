import json
import sqlite3
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from logicmap import question_store, session_store, worker
from logicmap.extract import extract
from logicmap.storage import get_job, initialize_storage, register_upload


TEXT = "The second sample had a higher score."
RAW = {
    "nodes": [{
        "tempId": "n1", "kind": "claim", "level": 1, "text": "Higher score",
        "confidence": 0.75, "anchor": {"quote": TEXT},
    }],
    "edges": [],
}


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        initialize_storage(self.directory)

    def enqueue(self, pages=None):
        return register_upload(
            self.directory, "sample.txt", "txt", TEXT.encode(),
            [TEXT] if pages is None else pages, None,
        )["jobId"]

    def test_worker_checks_anchor_before_completing_job_and_logs_counts_only(self):
        job_id = self.enqueue()

        def extractor(text):
            self.assertEqual(text, TEXT)
            return RAW

        with self.assertLogs("logicmap.worker", "INFO") as logs:
            self.assertTrue(worker.process_next(self.directory, extractor))
        job = get_job(self.directory, job_id)
        self.assertEqual((job["state"], job["attempts"]), ("done", 1))
        self.assertIn("candidates=1 verified=1", logs.output[-1])
        self.assertIn("elapsed_s=", logs.output[-1])
        self.assertNotIn(TEXT, str(logs.output))
        self.assertFalse(worker.process_next(self.directory, extractor))

    def test_reparses_original_if_saved_pages_are_missing(self):
        job_id = self.enqueue(pages=[])
        worker.process_next(self.directory, lambda text: RAW if text == TEXT else None)
        self.assertEqual(get_job(self.directory, job_id)["state"], "done")

    def test_adapter_failures_are_recorded_and_worker_can_process_later_jobs(self):
        for fault in ["missing-cli", "timeout", "invalid-json", "schema", "empty", "unmatched"]:
            with self.subTest(fault=fault):
                job_id = self.enqueue()

                def invoke(args, **options):
                    if fault == "missing-cli":
                        raise FileNotFoundError("codex")
                    if fault == "timeout":
                        raise subprocess.TimeoutExpired(args, 300)
                    if fault == "invalid-json":
                        reply = "invalid JSON"
                    elif fault == "schema":
                        reply = json.dumps({"nodes": [{"private_text": TEXT}], "edges": []})
                    elif fault == "empty":
                        reply = '{"nodes":[],"edges":[]}'
                    else:
                        reply = json.dumps(RAW).replace(TEXT, "There are 123 zebras on the moon.")
                    Path(args[args.index("-o") + 1]).write_text(reply)
                    return subprocess.CompletedProcess(args, 0)

                with patch("logicmap.extract.subprocess.run", side_effect=invoke):
                    self.assertTrue(worker.process_next(self.directory, extract))
                result = get_job(self.directory, job_id)
                self.assertEqual(result["state"], "failed")
                self.assertTrue(result["error"])
                self.assertNotIn(TEXT, result["error"])
        next_id = self.enqueue()
        self.assertTrue(worker.process_next(self.directory, lambda _: RAW))
        self.assertEqual(get_job(self.directory, next_id)["state"], "done")

    def test_save_failure_records_failed_job(self):
        job_id = self.enqueue()
        with patch("logicmap.worker.graph_store.save_result", side_effect=sqlite3.OperationalError):
            worker.process_next(self.directory, lambda _: RAW)
        job = get_job(self.directory, job_id)
        self.assertEqual(job["state"], "failed")
        self.assertTrue(job["error"])

    def test_startup_fails_interrupted_attempt_before_polling_for_work(self):
        job_id = self.enqueue()
        interrupted = worker.graph_store.claim_next(self.directory)
        self.assertEqual(interrupted["state"], "extracting")
        with patch("logicmap.worker.time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            worker.serve(self.directory)
        recovered = get_job(self.directory, job_id)
        self.assertEqual(recovered["state"], "failed")
        self.assertIn("Retry", recovered["error"])

    def test_user_focus_reaches_extractor_and_document_results_are_saved(self):
        focus = "Explain how the sample size affects the conclusion."
        ids = register_upload(self.directory, "p.txt", "txt", TEXT.encode(), [TEXT], None, focus)
        extractor = Mock(return_value=RAW)
        self.assertTrue(worker.process_next(self.directory, extractor))
        extractor.assert_called_once_with(TEXT, focus)
        self.assertEqual(get_job(self.directory, ids["jobId"])["state"], "done")

    def test_question_reads_only_selected_document_and_recovers_after_bad_answer(self):
        ids = register_upload(self.directory, "p.txt", "txt", TEXT.encode(), [TEXT, "Appendix"], None)
        register_upload(self.directory, "other.txt", "txt", b"other", ["other"], None)
        doc_id = ids["documentId"]
        first = question_store.enqueue(self.directory, doc_id, "Private question")
        second = question_store.enqueue(self.directory, doc_id, "What does the appendix say?")
        answerer = Mock(side_effect=[ValueError("Private error"),
                                     ("Answer", [{"page": 2, "quote": "Appendix"}])])
        with self.assertLogs("logicmap.worker", "INFO") as logs:
            self.assertTrue(worker.process_question(self.directory, answerer))
            self.assertTrue(worker.process_question(self.directory, answerer))
        failed = question_store.get(self.directory, doc_id, first["questionId"])
        done = question_store.get(self.directory, doc_id, second["questionId"])
        self.assertEqual((failed["state"], done["state"]), ("failed", "done"))
        self.assertEqual(done["sources"], [{"page": 2, "quote": "Appendix"}])
        answerer.assert_called_with([TEXT, "Appendix"], second["prompt"])
        self.assertNotIn("Private", failed["error"] + str(logs.output))
        self.assertFalse(worker.process_question(self.directory, answerer))

    def test_followup_worker_sends_only_history_for_that_session_to_codex(self):
        doc_id = register_upload(self.directory, "p.txt", "txt", TEXT.encode(), [TEXT], None)["documentId"]
        session = session_store.create(self.directory, doc_id, "비교")["sessionId"]
        other = session_store.create(self.directory, doc_id, "다른 대화")["sessionId"]
        for sid, prompt, answer in [(session, "첫 질문", "첫 답변"), (other, "다른 질문", "다른 답변")]:
            qid = question_store.enqueue_in_session(self.directory, sid, prompt)["questionId"]
            self.assertEqual(question_store.claim_next(self.directory)["questionId"], qid)
            question_store.finish(self.directory, qid, answer, [])
        current = question_store.enqueue_in_session(self.directory, session, "그 수치는?")
        def respond(args, **options):
            payload = json.loads(options["input"].splitlines()[-1])
            self.assertEqual(payload["history"], [{"prompt": "첫 질문", "answer": "첫 답변"}])
            self.assertEqual(payload["question"], current["prompt"])
            reply = {"answer": "문서에 수치가 없습니다.", "sources": [{"page": 1, "quote": TEXT}]}
            Path(args[args.index("-o") + 1]).write_text(json.dumps(reply))
            return subprocess.CompletedProcess(args, 0)

        with patch("logicmap.extract.subprocess.run", side_effect=respond) as cli:
            self.assertTrue(worker.process_question(self.directory))
        cli.assert_called_once()
        saved = question_store.get_in_session(self.directory, session, current["questionId"])
        self.assertEqual(saved["state"], "done")
        self.assertEqual(saved["sources"], [{"page": 1, "quote": TEXT}])
        # Existing two-argument integrations still receive a follow-up on a nonempty session.
        injected = Mock(return_value=("확인", []))
        question_store.enqueue_in_session(self.directory, session, "다음 질문")
        self.assertTrue(worker.process_question(self.directory, injected))
        injected.assert_called_once_with([TEXT], "다음 질문")

    def test_startup_marks_interrupted_questions_failed(self):
        ids = register_upload(self.directory, "p.txt", "txt", TEXT.encode(), [TEXT], None)
        record = question_store.enqueue(self.directory, ids["documentId"], "How?")
        question_store.claim_next(self.directory)
        with patch("logicmap.worker.process_next", return_value=False), \
                patch("logicmap.worker.time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            worker.serve(self.directory)
        current = question_store.get(self.directory, ids["documentId"], record["questionId"])
        self.assertEqual(current["state"], "failed")

    def test_single_worker_lock_prevents_double_recovery(self):
        with worker.worker_lock(self.directory):
            with self.assertRaises(BlockingIOError), worker.worker_lock(self.directory):
                self.fail("Acquired another worker's lock")
        with worker.worker_lock(self.directory):
            pass
