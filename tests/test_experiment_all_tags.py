"""Check the experiment's partition compression and paired comparison."""
import argparse
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from experiment_all_tags import audit, improve_regions, indistinguishable, local_model, metrics
from generate_tree import validate_card_routes, validate_tree


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.cards = [{'name': name, 'oracle_id': str(i), 'cmc': 0}
                      for i, name in enumerate('ABCD')]
        self.questions = [(lambda c, ids=ids: c['oracle_id'] in ids, text)
                          for ids, text in [({'0'}, 'A?'), ({'1'}, 'B?'),
                                            ({'2'}, 'C?'), ({'0', '1'}, '[Oracle tag] pair')]]
        self.masks = [1, 2, 4, 3]
        self.tree = {'question': 'A?', 'yes': {'card_name': 'A'},
                     'no': {'question': 'B?', 'yes': {'card_name': 'B'},
                            'no': {'question': 'C?', 'yes': {'card_name': 'C'},
                                   'no': {'card_name': 'D'}}}}

    def test_compression_retains_predicate_orientation_and_deduplicates_inverse(self):
        questions = self.questions + [(lambda c: c['oracle_id'] in {'2', '3'}, 'inverse')]
        cc, qq, mm = local_model(self.cards, questions, self.masks+[12], 13)
        self.assertEqual([c['name'] for c in cc], ['A', 'C', 'D'])
        self.assertEqual(mm, [1, 2])
        for (predicate, _), mask in zip(qq, mm):
            self.assertEqual(mask, sum(1 << i for i, c in enumerate(cc) if predicate(c)))

    def test_matched_lookahead_measures_added_tag_without_mutating_baseline(self):
        original = copy.deepcopy(self.tree)
        settings = argparse.Namespace(max_pool=4, regions=1, width=6, lookahead=2, exact_limit=8)
        control, _ = improve_regions(self.tree, self.cards, self.questions[:3], self.masks[:3], settings, 'control')
        expanded, _ = improve_regions(self.tree, self.cards, self.questions, self.masks, settings, 'tags')
        self.assertEqual(metrics(control)['maximum_questions'], 3)
        self.assertEqual(metrics(expanded)['maximum_questions'], 2)
        self.assertEqual(self.tree, original)
        validate_tree(expanded, 4)
        validate_card_routes(self.cards, expanded, self.questions)

    def test_audit_better_split_is_not_claimed_to_prove_depth_improvement(self):
        result = audit(self.tree, self.cards, self.questions, self.masks, {'pair': 3})
        root = next(r for r in result['weak_splits'] if r['path'] == '')
        self.assertEqual(root['better_unused_tags'], [{'tag': 'pair', 'yes': 2, 'no': 2}])
        self.assertEqual(root['deepest_descendant_questions'], 3)

    def test_duplicate_records_are_not_indistinguishable_distinct_names(self):
        cards = [dict(self.cards[0]), dict(self.cards[0]), self.cards[1], self.cards[2]]
        result = indistinguishable(cards, [3])
        self.assertEqual(result['indistinguishable_records'], 2)
        self.assertEqual(result['groups'], [['B', 'C']])

    def test_metrics_count_unique_names_across_separate_leaves(self):
        tree = {'question': 'Q?', 'yes': {'card_name': 'A', 'record_count': 2},
                'no': {'question': 'R?', 'yes': {'card_name': 'A'},
                       'no': {'card_name': 'B'}}}
        result = metrics(tree)
        self.assertEqual(result['records'], 4)
        self.assertEqual(result['distinct_names'], 2)
        self.assertEqual(result['average_questions'], 1.5)


if __name__ == '__main__':
    unittest.main()
