import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from logicmap import graph_store as store
from logicmap.storage import get_job, initialize_storage, register_upload


def graph(label):
    nodes = []
    for index, kind in enumerate(("claim", "evidence")):
        nodes.append({
            "id": f"{label}-{kind}", "kind": kind, "text": label,
            "level": index * 2 + 1, "confidence": 0.8, "status": "ai_extracted",
            "anchor": {"page": 1, "charStart": 0, "charEnd": len(label), "quote": label},
        })
    return {
        "nodes": nodes,
        "edges": [{"id": label, "from": nodes[1]["id"], "to": nodes[0]["id"], "relation": "supports"}],
    }


class GraphStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        initialize_storage(self.directory)
        self.ids = register_upload(self.directory, "p.txt", "txt", b"old", ["old"], None)
        self.document = self.ids["documentId"]
        self.job_id = self.ids["jobId"]

    def test_fifo_and_concurrent_claims(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: store.claim_next(self.directory), range(4)))
        self.assertEqual(results.count(None), 3)
        job = next(result for result in results if result is not None)
        self.assertEqual(job, {**self.ids, "attempts": 1, "state": "extracting", "error": None})

    def test_recover_retry_and_stale_results(self):
        first = store.claim_next(self.directory)
        self.assertEqual(store.recover_interrupted(self.directory), 1)
        failed = get_job(self.directory, self.job_id)
        self.assertEqual(failed["state"], "failed")
        self.assertTrue(failed["error"])
        queued = store.retry_job(self.directory, self.job_id)
        self.assertEqual(queued, {**self.ids, "attempts": 1, "state": "uploaded", "error": None})
        with self.assertRaises(ValueError):
            store.retry_job(self.directory, self.job_id)
        with self.assertRaises(KeyError):
            store.retry_job(self.directory, "missing")
        second = store.claim_next(self.directory)
        self.assertEqual(second["attempts"], 2)
        with self.assertRaises(ValueError):
            store.save_result(self.directory, first, ["old"], graph("old"))
        with self.assertRaises(ValueError):
            store.fail_job(self.directory, first, "stale")
        store.fail_job(self.directory, second, "timeout")
        self.assertEqual(get_job(self.directory, self.job_id)["error"], "timeout")

    def test_failed_parse_retry_reads_original_and_enters_extraction(self):
        ids = register_upload(self.directory, "p.pdf", "pdf", b"source", [], "unreadable")
        store.claim_next(self.directory)
        store.retry_job(self.directory, ids["jobId"])
        job = store.claim_next(self.directory)
        self.assertEqual(job["state"], "parsing")
        self.assertEqual(store.load_pages(self.directory, ids["documentId"]), [])
        self.assertEqual(store.load_original(self.directory, ids["documentId"]), ("pdf", b"source"))
        store.start_extraction(self.directory, job)
        self.assertEqual(get_job(self.directory, ids["jobId"])["state"], "extracting")
        store.save_result(self.directory, job, ["page"], graph("page"))
        self.assertEqual(store.load_pages(self.directory, ids["documentId"]), ["page"])

    def test_node_detail_selects_its_own_document_and_page(self):
        first = store.claim_next(self.directory)
        other = register_upload(self.directory, "other.txt", "txt", b"old", ["other page"], None)
        second = store.claim_next(self.directory)
        g = graph("target")
        pages = ["target appears on page one", "target appears on page two"]
        g["nodes"][0]["anchor"]["page"] = 2
        store.save_result(self.directory, first, pages, g)
        store.save_result(self.directory, second, ["other page"], graph("other"))
        self.assertEqual(store.get_node(self.directory, "target-claim")["pageText"], pages[1])
        self.assertEqual(store.get_node(self.directory, "other-claim")["anchor"]["documentId"], other["documentId"])

    def test_replacement_rollback_preserves_last_committed_graph_and_pages(self):
        job = store.claim_next(self.directory)
        store.save_result(self.directory, job, ["old"], graph("old"))
        initialize_storage(self.directory)
        previous = store.get_graph(self.directory, self.document)
        self.assertEqual(previous["documentId"], self.document)
        self.assertEqual(previous["nodes"][0]["anchor"]["documentId"], self.document)
        self.assertEqual(previous["edges"], graph("old")["edges"])
        with self.assertRaises(ValueError):
            store.retry_job(self.directory, self.job_id)
        # Seed an existing result on a failed job (e.g. a future refresh operation).
        with closing(sqlite3.connect(self.directory / "logicmap.sqlite3")) as db, db:
            db.execute("UPDATE jobs SET state = 'failed' WHERE id = ?", (self.job_id,))
        store.retry_job(self.directory, self.job_id)
        new_job = store.claim_next(self.directory)
        invalid = graph("new")
        invalid["edges"][0]["to"] = "nonexistent"
        with self.assertRaises(sqlite3.IntegrityError):
            store.save_result(self.directory, new_job, ["new"], invalid)
        self.assertEqual(store.get_graph(self.directory, self.document), previous)
        self.assertEqual(store.load_pages(self.directory, self.document), ["old"])
        self.assertEqual(get_job(self.directory, self.job_id)["state"], "extracting")
        store.save_result(self.directory, new_job, ["new"], graph("new"))
        current = store.get_graph(self.directory, self.document)
        self.assertEqual({node["text"] for node in current["nodes"]}, {"new"})
        self.assertEqual(len(current["nodes"]), 2)
        self.assertEqual(current["edges"], graph("new")["edges"])
        self.assertEqual(get_job(self.directory, self.job_id)["state"], "done")
        self.assertIsNone(store.get_graph(self.directory, "unknown"))
