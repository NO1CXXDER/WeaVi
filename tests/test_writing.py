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
