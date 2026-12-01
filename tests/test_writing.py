from types import SimpleNamespace
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from logicmap import drafts, graph_store, storage


class WritingTest(unittest.TestCase):
    def test_reopen_link_edit_and_conflict(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize_storage(root)
            paper = drafts.create(root, "연구 초안")["documentId"]
            claim = SimpleNamespace(kind="claim", text="첫 주장", source="", claims=[], id=None, revision=0)
            target = drafts.save_block(root, paper, claim)["nodeId"]
            evidence = SimpleNamespace(kind="evidence", text="측정 결과", source="실험 기록", claims=[target], id=None, revision=1)
            evidence.id = drafts.save_block(root, paper, evidence)["nodeId"]
            with self.assertRaises(ValueError):
                drafts.save_block(root, paper, evidence)
            storage.initialize_storage(root)
            self.assertEqual(storage.list_documents(root)[0]["draftRevision"], 2)
            detail = graph_store.get_node(root, evidence.id)
            self.assertEqual(detail["anchor"]["quote"], "실험 기록")
            self.assertEqual(detail["connections"][0]["nodeId"], target)
            evidence.revision, evidence.claims = 2, []
            drafts.save_block(root, paper, evidence)
            self.assertFalse(graph_store.get_graph(root, paper)["edges"])

    def test_node_note_is_persistent_and_detects_stale_edits(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize_storage(root)
            paper = drafts.create(root, "초안")["documentId"]
            block = SimpleNamespace(kind="claim", text="첫 주장", source="", claims=[], id=None, revision=0)
            node = drafts.save_block(root, paper, block)["nodeId"]
            self.assertEqual(storage.read_node_note(root, node), {"body": "", "revision": 0})
            saved = storage.save_node_note(root, node, "인용 확인\n표 2", 0)
            storage.initialize_storage(root)
            self.assertEqual(storage.read_node_note(root, node), saved)
            with self.assertRaises(ValueError):
                storage.save_node_note(root, node, "오래된 편집", 0)
            with self.assertRaises(KeyError):
                storage.save_node_note(root, "missing", "내용", 0)
            self.assertEqual(storage.read_node_note(root, node), saved)
            self.assertEqual(storage.save_node_note(root, node, "", 1)["revision"], 2)

    def test_injection_one_hop_and_parent_isolation(self):
        from logicmap import session_store, question_store
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize_storage(root)
            paper = drafts.create(root, "초안")["documentId"]
            def block(revision, kind, text, claims):
                data = SimpleNamespace(id=None, kind=kind, text=text, claims=claims, revision=revision, source=text)
                return drafts.save_block(root, paper, data)["nodeId"]
            first = block(0, "claim", "첫 주장", [])
            other = block(1, "claim", "범위 밖", [])
            block(2, "evidence", "공유 근거", [first, other])
            session = session_store.inject(root, first, None, "A")["sessionId"]
            self.assertEqual(session, session_store.inject(root, first, None, "A")["sessionId"])
            parent = session_store.create(root, paper, "다른 대화")
            self.assertNotEqual(session, session_store.inject(root, first, parent["sessionId"], "A")["sessionId"])
            q = question_store.enqueue_in_session(root, session, "왜?")
            passages, graph = question_store.node_context(root, q["questionId"])
            self.assertEqual({p["text"] for p in passages}, {"첫 주장", "공유 근거"})
            self.assertEqual(len(graph["edges"]), 1)

    def test_analysis_worker_rejects_quote_from_elsewhere_on_same_page(self):
        from unittest.mock import patch
        from logicmap import question_store, session_store, worker
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize_storage(root)
            page = "A measured change. An unrelated conclusion."
            paper = storage.register_upload(root, "analysis.txt", "txt", page.encode(), [page], None)
            job = graph_store.claim_next(root)
            graph_store.save_result(root, job, [page], {
                "nodes": [{"id": "c", "kind": "claim", "text": "A change", "level": 1,
                           "confidence": 1, "status": "ai_extracted",
                           "anchor": {"page": 1, "charStart": 0, "charEnd": 17, "quote": "A measured change"}}],
                "edges": [],
            })
            session = session_store.inject(root, "c", None, "주장")["sessionId"]
            question = question_store.enqueue_in_session(root, session, "Explain the change")
            def fake_model(instruction, payload, schema):
                self.assertEqual(payload["passages"], [{"page": 1, "text": "A measured change"}])
                return {"answer": "Outside scope", "sources": [{"page": 1, "quote": "An unrelated conclusion."}]}
            with patch("logicmap.qa.run_codex_json", side_effect=fake_model):
                worker.process_question(root)
            saved = question_store.get_in_session(root, session, question["questionId"])
            self.assertEqual(saved["state"], "failed")
            self.assertEqual(saved["sources"], [])
            self.assertEqual(paper["documentId"], saved["documentId"])
