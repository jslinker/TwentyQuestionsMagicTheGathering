import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from generate_tree import validate_card_routes, validate_tree
from improve_v2 import LocalOptimizer, histogram, score, set_depths


class LocalImprovementTests(unittest.TestCase):
    def fixture(self, **options):
        cards = [{'name': chr(65+i), 'cmc': 0} for i in range(8)]
        masks = [161, 90, 214, 238, 86, 89, 196]
        questions = [(lambda c, bits=bits: bool(bits & (1 << (ord(c['name'])-65))), f'Q{i}?')
                     for i, bits in enumerate(masks)]
        return cards, questions, LocalOptimizer(cards, questions, masks, **options)

    def test_lookahead_beats_a_locally_balanced_greedy_choice(self):
        cards, questions, greedy = self.fixture(width=1, lookahead=0, exact_limit=0)
        baseline = copy.deepcopy(greedy.solve(255, 0))
        set_depths(baseline)
        self.assertEqual(score(baseline)[0], 4)
        _, _, optimizer = self.fixture(width=7, lookahead=2, exact_limit=7)
        tree, accepted = optimizer.improve(baseline, max_pool=8)
        self.assertEqual(score(tree)[0], 3)
        self.assertTrue(accepted)
        validate_tree(tree, 8)
        validate_card_routes(cards, tree, questions)

    def test_worse_proposal_cannot_replace_the_incumbent(self):
        _, _, strong = self.fixture(width=7, exact_limit=8)
        baseline = copy.deepcopy(strong.solve(255, 2))
        set_depths(baseline)
        _, _, weak = self.fixture(width=1, exact_limit=0)
        saved = copy.deepcopy(baseline)
        tree, accepted = weak.improve(baseline, max_pool=8)
        self.assertEqual(tree, saved)
        self.assertEqual(baseline, saved)
        self.assertEqual(accepted, [])

    def test_histogram_prefers_fewer_deep_leaves_and_counts_duplicate_records(self):
        a = {'question': 'a', 'yes': {'card_name': 'A', 'record_count': 3},
             'no': {'question': 'b', 'yes': {'card_name': 'B'}, 'no': {'card_name': 'C'}}}
        b = {'question': 'a', 'yes': {'card_name': 'A'},
             'no': {'question': 'b', 'yes': {'card_name': 'B', 'record_count': 3}, 'no': {'card_name': 'C'}}}
        self.assertEqual(histogram(a), (0, 3, 2))
        self.assertLess(score(a), score(b))

    def test_generated_mana_groups_route_fractional_and_outlier_values(self):
        cards = [{'name': str(v), 'cmc': v} for v in (0, .5, 1, 3, 1000000)]
        optimizer = LocalOptimizer(cards, [], [], exact_limit=5)
        tree = copy.deepcopy(optimizer.solve(31, 2))
        set_depths(tree)
        self.assertIn('card_test', tree)
        validate_tree(tree, 5)
        validate_card_routes(cards, tree, [])


if __name__ == '__main__':
    unittest.main()
