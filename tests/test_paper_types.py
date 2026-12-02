from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from logicmap import graph_store, question_store, session_store, storage, worker
from logicmap.paper_types import recommend


class PaperTypeTests(TestCase):
    def test_recommendation_and_ambiguous_input(self):
        for text, expected in [('systematic review', 'review'), ('we prove', 'theoretical'),
                               ('experimental results', 'empirical'), ('Introduction', None),
                               ('systematic review and experimental results', None)]:
            with self.subTest(text=text):
                self.assertEqual(recommend('', [text]), expected)

    def test_switch_preserves_last_map_and_anchored_conversation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize_storage(root)
            page = 'A conclusion. An intermediate result. An underlying condition.'
            ids = storage.register_upload(root, 'sample.txt', 'txt', page.encode(), [page], None, paper_type='empirical')
            doc = ids['documentId']
            structures = {
                'empirical': [('claim', 1), ('evidence', 2), ('method', 3)],
                'review': [('claim', 1), ('limitation', 2), ('evidence', 3)],
                'theoretical': [('claim', 1), ('claim', 2), ('assumption', 3)],
            }

            def extractor(text, focus, paper_type):
                candidates = []
                for i, (kind, level) in enumerate(structures[paper_type]):
                    passage = page.split('. ')[i]
                    candidates.append(dict(tempId=str(i), kind=kind, level=level, confidence=1,
                                           text=passage, anchor={'quote': passage}))
                return {'nodes': candidates, 'edges': [
                    {'from': '2', 'to': '1', 'relation': 'supports'},
                    {'from': '1', 'to': '0', 'relation': 'supports'}]}

            previous = None
            for kind in structures:
                if previous:
                    self.assertTrue(graph_store.queue_reanalysis(root, doc, kind))
                    self.assertFalse(graph_store.queue_reanalysis(root, doc, kind))
                    self.assertEqual(graph_store.get_graph(root, doc), previous)
                self.assertTrue(worker.process_next(root, extractor))
                result = graph_store.get_graph(root, doc)
                self.assertEqual(result['paperType'], kind)
                self.assertEqual([(n['kind'], n['level']) for n in result['nodes']], structures[kind])
                self.assertEqual(len(result['edges']), 2)
                if previous is None:
                    original = result['nodes'][0]['id']
                    session = session_store.inject(root, original, None, '첫 분석')
                previous = result
            self.assertEqual(graph_store.get_node(root, original)['pageText'], page)
            self.assertTrue(any(s.get('archivedParent') for s in session_store.list_sessions(root)))
            question = question_store.enqueue_in_session(root, session['sessionId'], '이전 분석의 근거는?')
            _, context = question_store.node_context(root, question['questionId'])
            self.assertEqual(context['selectedNode'], original)
