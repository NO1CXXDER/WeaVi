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
