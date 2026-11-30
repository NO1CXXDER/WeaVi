import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from logicmap.exports import document_summary, markdown_export
from logicmap.graph_store import claim_next, save_result
from logicmap.storage import initialize_storage, register_upload, save_note


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        initialize_storage(self.directory)

    def save_paper(self):
        quote = "근거 <tag>\n```\n다음 줄"
        page = "원문에서 " + quote
        document_id = register_upload(
            self.directory, "실험 [링크].txt", "txt", page.encode(), [page], None,
        )["documentId"]
        nodes = []
        for node_id, kind, text in [
            ("c1", "claim", "첫 결론 [링크](주소)"), ("c2", "claim", "독립 주장"),
            ("e1", "evidence", "근거 자료"), ("m1", "method", "측정 방법"),
            ("e2", "evidence", "별개의 근거"),
        ]:
            nodes.append({
                "id": node_id, "kind": kind, "text": text, "level": 1 if kind == "claim" else 3,
                "status": "ai_extracted", "confidence": 0.9,
                "anchor": {"page": 1, "charStart": page.index(quote), "charEnd": len(page), "quote": quote},
            })
        edges = [
            {"id": "1", "from": "e1", "to": "c1", "relation": "supports"},
            {"id": "2", "from": "c2", "to": "e2", "relation": "supports"},
            {"id": "3", "from": "e2", "to": "c2", "relation": "contradicts"},
            {"id": "4", "from": "m1", "to": "c2", "relation": "supports"},
        ]
        save_result(self.directory, claim_next(self.directory), [page], {"nodes": nodes, "edges": edges})
        return document_id, quote

    def test_summary_uses_only_direct_incoming_evidence_and_keeps_unsupported_claims(self):
        document_id, quote = self.save_paper()
        with patch("subprocess.run", side_effect=AssertionError("summary called Codex")):
            result = document_summary(self.directory, document_id)
        self.assertEqual((result["documentId"], result["state"], result["type"]),
                         (document_id, "done", "txt"))
        claim, unsupported = result["claims"]
        self.assertEqual(claim["id"], "c1")
        self.assertEqual(claim["text"], "첫 결론 [링크](주소)")
        self.assertEqual(claim["anchor"]["documentId"], document_id)
        item, = claim["evidence"]
        self.assertEqual((item["id"], item["text"], item["anchor"]["quote"]), ("e1", "근거 자료", quote))
        self.assertEqual((unsupported["id"], unsupported["evidence"]), ("c2", []))

    def test_paper_markdown_represents_source_offsets_and_directed_relations(self):
        document_id, quote = self.save_paper()
        filename, body = markdown_export(self.directory, document_id)
        self.assertEqual(filename, "실험 [링크].md")
        self.assertIn("근거 자료", body)
        self.assertNotIn("[링크](주소)", body)
        self.assertIn(f"````\n{quote}\n````", body)
        self.assertIn("1쪽", body)
        self.assertIn(f"[5, {5 + len(quote)})", body)
        self.assertIn("N3 → N1 · 지지 (supports)", body)
        self.assertIn("N5 → N2 · 반박 (contradicts)", body)

    def test_note_download_preserves_exact_body_and_sanitizes_filename(self):
        body = "# 한글 노트\r\n\r\n  본문 *그대로*\t \r\n"
        note = save_note(self.directory, "../하위\\노트\r\n이름.md", body)
        filename, exported = markdown_export(self.directory, note["documentId"])
        self.assertEqual(exported.encode("utf-8"), body.encode("utf-8"))
        self.assertTrue(filename.endswith(".md"))
        self.assertFalse(any(char in filename for char in "\r\n/\\"))
        self.assertEqual(document_summary(self.directory, note["documentId"])["claims"], [])

    def test_pending_failed_and_unknown_documents(self):
        for reason, state in [(None, "uploaded"), ("Unreadable", "failed")]:
            document = register_upload(self.directory, "p.pdf", "pdf", b"pdf", [], reason)["documentId"]
            summary = document_summary(self.directory, document)
            self.assertEqual((summary["state"], summary["claims"]), (state, []))
            _, body = markdown_export(self.directory, document)
            self.assertIn(state, body)
        self.assertIsNone(document_summary(self.directory, "missing"))
        self.assertIsNone(markdown_export(self.directory, "missing"))
