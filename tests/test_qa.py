import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from logicmap.extract import ExtractionError, extract
from logicmap.qa import answer_question


def codex_reply(response):
    def reply(args, **options):
        output = Path(args[args.index("-o") + 1])
        output.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
        return subprocess.CompletedProcess(args, 0)

    return patch("subprocess.run", side_effect=reply)


class DocumentQuestionTests(unittest.TestCase):
    def test_full_pages_and_question_go_to_stdin_and_return_verified_source(self):
        quote = "The experi-\nment lasted\nseventeen weeks."
        pages = ["Abstract-only statement.", "Appendix beyond the graph. " + quote]
        question = '부록에서 "실험 기간"은?'
        answer = "부록에 따르면 실험은 17주 동안 진행되었습니다."
        source = {"page": 2, "quote": "The experiment lasted seventeen weeks."}
        with codex_reply({"answer": answer, "sources": [source, source]}) as cli:
            result, sources = answer_question(pages, question)
        self.assertEqual(result, answer)
        self.assertEqual(sources, [{"page": 2, "quote": quote}])
        args, options = cli.call_args
        self.assertEqual(args[0][-1], "-")
        self.assertFalse(options.get("shell", False))
        self.assertNotIn(question, args[0])
        self.assertNotIn(pages[1], args[0])
        payload = options["input"]
        self.assertIn("Abstract-only statement.", payload)
        self.assertIn("Appendix beyond the graph.", payload)
        self.assertIn(json.dumps(question, ensure_ascii=False)[1:-1], payload)

    def test_long_document_selects_relevant_appendix_and_rejects_unseen_passages(self):
        # Every page has a unique, verifiable sentence; the full input exceeds the model budget.
        markers = [f"The record label is Sample-{number:03}." for number in range(100)]
        pages = [marker + " General discussion." * 85 for marker in markers]
        appendix_page = 74
        appendix_quote = "The appendix sets the tracerneedle threshold at 17."
        pages[appendix_page - 1] += " " + appendix_quote
        question = "tracerneedle 임계값은?"
        source = {"page": appendix_page, "quote": appendix_quote}
        with codex_reply({"answer": "임계값은 17입니다.", "sources": [source]}) as cli:
            _, citations = answer_question(pages, question)
        self.assertEqual(citations, [source])
        sent = cli.call_args.kwargs["input"]
        self.assertIn(appendix_quote, sent)
        missing = [number for number, marker in enumerate(markers, start=1) if marker not in sent]
        self.assertTrue(missing, "The model should receive a bounded selection from long input.")
        page = missing[0]
        unseen = {"page": page, "quote": markers[page - 1]}
        with codex_reply({"answer": "모델이 받지 못한 원문입니다.", "sources": [unseen]}):
            with self.assertRaises(ExtractionError):
                answer_question(pages, question)

    def test_no_sources_returns_a_consistent_korean_insufficient_evidence_response(self):
        results = []
        for generated in ("An unsupported claim.", "Another unsupported claim."):
            with codex_reply({"answer": generated, "sources": []}):
                answer, citations = answer_question(["본문"], "질문")
            self.assertFalse(citations)
            self.assertNotIn(generated, answer)
            self.assertRegex(answer, "[가-힣]")
            results.append(answer)
        self.assertEqual(results[0], results[1])

    def test_invalid_source_fails_entire_answer_without_echoing_content(self):
        original = "The appendix reports 14 weeks of observation."
        invented = "Private fabricated quotation."
        pages = ["Page one introduction.", original]
        supported = {"page": 2, "quote": original}
        for invalid in (
            {"page": 3, "quote": original},
            {"page": 1, "quote": original},
            {"page": 2, "quote": invented},
            {"page": 2, "quote": original.replace("14", "41")},
        ):
            with self.subTest(source=invalid), codex_reply({
                "answer": "Private model response.", "sources": [supported, invalid],
            }):
                with self.assertRaises(ExtractionError) as caught:
                    answer_question(pages, "질문")
                for sensitive in (invented, original, "Private model response."):
                    self.assertNotIn(sensitive, str(caught.exception))

    def test_schema_mismatch_is_sanitized(self):
        private = "Private transcript from the model."
        with codex_reply({"answer": private, "sources": [{"page": "one", "quote": private}]}):
            with self.assertRaises(ExtractionError) as caught:
                answer_question(["본문"], "질문")
        self.assertNotIn(private, str(caught.exception))

    def test_user_focus_is_sent_along_with_paper_as_json_data(self):
        quote = "Our result held after the controls."
        focus = 'Compare "controls"\nwith the original'
        graph = {
            "nodes": [{"tempId": "n1", "kind": "claim", "level": 1, "text": "결과",
                       "confidence": 0.9, "anchor": {"quote": quote}}],
            "edges": [],
        }
        with codex_reply(graph) as cli:
            self.assertEqual(extract(quote, focus), graph)
        args, options = cli.call_args
        self.assertFalse(any(focus in argument or quote in argument for argument in args[0]))
        self.assertIn(json.dumps(focus, ensure_ascii=False)[1:-1], options["input"])
        self.assertIn(quote, options["input"])
