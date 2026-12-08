import itertools
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from minimize_tag_set import minimum_cover, minimum_union_cover, relabel_single, PREFIX
from generate_tree import validate_card_routes


class MinimumTagTests(unittest.TestCase):
    def test_exact_cover_matches_independent_subset_enumeration(self):
        rng = random.Random(923)
        for trial in range(80):
            coverage = {f't{i}': rng.randrange(32) for i in range(8)}
            expected = None
            for count in range(9):
                for chosen in itertools.combinations(coverage, count):
                    union = 0
                    for tag in chosen:
                        union |= coverage[tag]
                    if union == 31:
                        expected = count
                        break
                if expected is not None:
                    break
            actual, _ = minimum_cover(coverage, 31)
            self.assertEqual(None if actual is None else len(actual), expected)

    def test_empty_and_impossible_covers(self):
        self.assertEqual(minimum_cover({}, 0)[0], ())
        self.assertIsNone(minimum_cover({'only': 1}, 3)[0])

    def test_union_cover_matches_exhaustive_label_subsets(self):
        rng = random.Random(295)
        labels = list('abcdefg')
        for trial in range(40):
            groups = [[frozenset(rng.sample(labels, rng.randrange(1,4)))
                       for _ in range(4)] for _ in range(5)]
            expected = None
            for count in range(8):
                if any(all(any(o <= set(chosen) for o in g) for g in groups)
                       for chosen in itertools.combinations(labels,count)):
                    expected = count
                    break
            actual, stats = minimum_union_cover(groups)
            self.assertTrue(stats['complete'])
            self.assertEqual(len(actual), expected)

    def test_complement_alias_swaps_answer_branches_without_mutating_input(self):
        tree = {'question': PREFIX+'old', 'yes': {'card_name': 'A'}, 'no': {'card_name': 'B'}}
        replacement = relabel_single(tree, 'old', 'new', invert=True)
        self.assertEqual(tree['yes']['card_name'], 'A')
        cards = [{'name': 'A'}, {'name': 'B'}]
        validate_card_routes(cards, replacement, [(lambda c: c['name']=='B', PREFIX+'new')])


if __name__ == '__main__':
    unittest.main()
