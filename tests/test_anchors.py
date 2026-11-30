import unittest
from uuid import UUID

from logicmap.anchors import validate_graph


def node(temp_id, quote, kind="claim"):
    return {
        "tempId": temp_id, "kind": kind, "level": 3,
        "text": f"Summary for {temp_id}", "confidence": 0.87,
        "anchor": {"quote": quote},
    }


def edge(source, target, relation="supports"):
    return {"from": source, "to": target, "relation": relation}


class AnchorTests(unittest.TestCase):
    def test_normalization_maps_back_to_the_original_page_slice(self):
        quote = "Straße  EX-\r\n  PERIMENT\t근거"
        page = "머리말 📚\n" + quote + " 남은 본문"
        raw = {"nodes": [node("c", "STRASSE Experiment 근거")], "edges": []}

        result = validate_graph(raw, ["", page])
        saved, = result["nodes"]
        self.assertEqual(saved["anchor"], {
            "page": 2, "charStart": page.index(quote), "charEnd": page.index(quote) + len(quote),
            "quote": quote,
        })
        self.assertEqual(saved["text"], "Summary for c")
        self.assertEqual(saved["status"], "ai_extracted")
        self.assertEqual(saved["confidence"], 0.87)
        self.assertEqual(saved["level"], 1)
        self.assertNotIn("tempId", saved)
        UUID(saved["id"])

    def test_matches_whole_source_characters_when_casefold_expands_ligatures(self):
        raw = {"nodes": [node("n", "fl")], "edges": []}
        with self.assertRaisesRegex(ValueError, "verified source anchor"):
            validate_graph(raw, ["ﬄ"])
        page = "ﬄ | ﬂ"
        saved, = validate_graph(raw, [page])["nodes"]
        self.assertEqual(saved["anchor"]["quote"], "ﬂ")
        self.assertEqual(saved["anchor"]["charStart"], 4)

    def test_fuzzy_typo_matches_whole_quote_with_correct_offsets(self):
        source = "The measured signal increased significantly after treatment."
        pages = ["The measured", "Header\n" + source + "\nFooter"]
        raw = {"nodes": [node("n", source.replace("signal", "signel"))], "edges": []}
        saved, = validate_graph(raw, pages)["nodes"]
        self.assertEqual(saved["anchor"], {
            "page": 2, "charStart": 7, "charEnd": 7 + len(source), "quote": source,
        })

    def test_exact_match_on_later_page_wins_over_fuzzy_match(self):
        quote = "Our model produces significantly better measurements."
        raw = {"nodes": [node("n", quote)], "edges": []}
        saved, = validate_graph(raw, [quote.replace("better", "batter"), quote])["nodes"]
        self.assertEqual(saved["anchor"]["page"], 2)

    def test_rejects_short_page_fragment_and_absent_quotes(self):
        raw = {"nodes": [
            node("n1", "The pressure fell immediately when the valve closed."),
            node("n2", "A nonexistent measurement."), node("n3", " \n "),
        ], "edges": []}
        with self.assertRaisesRegex(ValueError, "verified source anchor"):
            validate_graph(raw, ["when", "valve closed.", ""])

    def test_graph_prunes_duplicate_ids_missing_nodes_and_dangling_edges(self):
        raw = {
            "nodes": [node("e", "실험 결과", "evidence"), node("c", "우리 결론"),
                      node("amb", "우리 결론"), node("amb", "실험 결과"), node("lost", "없는 문장")],
            "edges": [edge("e", "c"), edge("e", "amb"), edge("lost", "c"), edge("e", "other")],
        }
        result = validate_graph(raw, ["실험 결과입니다. 우리 결론입니다."])
        evidence, claim = result["nodes"]
        self.assertEqual([evidence["level"], claim["level"]], [3, 1])
        support, = result["edges"]
        UUID(support["id"])
        self.assertEqual((support["from"], support["to"], support["relation"]),
                         (evidence["id"], claim["id"], "supports"))

    def test_keeps_only_one_copy_of_an_identical_directed_relation(self):
        raw = {
            "nodes": [node("a", "first"), node("b", "second")],
            "edges": [edge("a", "b"), edge("a", "b"), edge("b", "a"), edge("a", "b", "cites")],
        }
        graph = validate_graph(raw, ["first and second"])
        a, b = [item["id"] for item in graph["nodes"]]
        triples = [(item["from"], item["to"], item["relation"]) for item in graph["edges"]]
        self.assertEqual(triples, [(a, b, "supports"), (b, a, "supports"), (a, b, "cites")])

    def test_keeps_anchored_relations_regardless_of_direction(self):
        raw = {
            "nodes": [node("a", "1번"), node("b", "2번"), node("c", "3번")],
            "edges": [edge("a", "a"), edge("a", "b"), edge("b", "c"), edge("c", "a"),
                      edge("c", "a", "contradicts")],
        }
        relations = [item["relation"] for item in validate_graph(raw, ["1번 2번 3번"])["edges"]]
        self.assertEqual(relations, ["supports"] * 4 + ["contradicts"])
