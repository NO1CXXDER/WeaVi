import json
import sqlite3
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from logicmap import worker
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

    def test_single_worker_lock_prevents_double_recovery(self):
        with worker.worker_lock(self.directory):
            with self.assertRaises(BlockingIOError), worker.worker_lock(self.directory):
                self.fail("Acquired another worker's lock")
        with worker.worker_lock(self.directory):
            pass
