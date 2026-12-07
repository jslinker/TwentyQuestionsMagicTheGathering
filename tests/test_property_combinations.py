import copy
import itertools
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from generate_tree import validate_card_routes, validate_tree
from improve_v2 import LocalOptimizer, score, set_depths
from question_combinations import PropertyGroups, evaluate_card_test


class PropertyCombinationTests(unittest.TestCase):
    def test_predicates_use_metadata_and_all_faces(self):
        card = {'keywords': ['Flying', 'Haste'], 'type_line': 'Legendary Creature — Elf',
                'card_faces': [{'type_line': 'Artifact — Equipment'}]}
        for field, values in [('keywords', ['Flying', 'Haste', 'Trample']),
                              ('types', ['Creature', 'Artifact', 'Land']),
                              ('subtypes', ['Elf', 'Equipment', 'Goblin'])]:
            for count in (2, 3):
                for wanted in itertools.combinations(values, count):
                    for mode in ('and', 'or'):
                        test = {'kind': 'property_group', 'field': field, 'mode': mode, 'values': list(wanted)}
                        expected = all(v in values[:2] for v in wanted) if mode == 'and' else any(v in values[:2] for v in wanted)
                        self.assertEqual(evaluate_card_test(card, test), expected)
        with self.assertRaises(ValueError):
            evaluate_card_test(card, {'kind': 'property_group', 'field': 'oracle_text', 'mode': 'or', 'values': ['draw']})

    def fixture(self):
        return [{'name': chr(65 + i), 'cmc': 0, 'type_line': 'Creature',
                 'keywords': ['Flying'] if i < 2 else ['Haste'] if i < 4 else []}
                for i in range(8)]

    def test_generated_masks_match_independent_card_evaluation_in_subpools(self):
        cards = self.fixture()
        family = PropertyGroups(cards)
        for mask in (255, 127, 0b10110111):
            rows = list(family.candidates(mask))
            self.assertTrue(rows)
            self.assertLessEqual(len(rows), 3 * 2 * family.beam_width)
            self.assertEqual(rows, list(family.candidates(mask)))
            for yes, text, test in rows:
                expected = sum(1 << i for i, card in enumerate(cards)
                               if mask & (1 << i) and evaluate_card_test(card, test))
                self.assertEqual(yes, expected)
                self.assertTrue(0 < yes < mask)
                self.assertGreaterEqual(len(test['values']), 2)
                self.assertLessEqual(len(test['values']), family.max_terms)

    def test_optimizer_routes_and_keeps_a_useful_dynamic_question(self):
        cards = self.fixture()
        questions = [(lambda c, keyword=k: keyword in c['keywords'], f'Has {k}?')
                     for k in ('Flying', 'Haste')]
        masks = [3, 12]
        control = LocalOptimizer(cards, questions, masks)
        expanded = LocalOptimizer(cards, questions, masks, property_combinations=True)
        tree = copy.deepcopy(expanded.solve(255, 2))
        set_depths(tree)
        self.assertIn('card_test', tree)
        self.assertEqual(tree['card_test']['mode'], 'or')
        self.assertLess(score(tree), score(control.solve(255, 2)))
        validate_tree(tree, len(cards))
        validate_card_routes(cards, tree, questions)
        # A saved dynamic tree can be evaluated even when candidate generation is off.
        self.assertEqual(control.yes_mask(tree, 255), 15)

    def test_large_metadata_vocabulary_has_bounded_outputs(self):
        cards = [{'name': str(i), 'keywords': [f'K{j}' for j in range(100) if (i + j) % 7 < 3]}
                 for i in range(32)]
        family = PropertyGroups(cards)
        rows = list(family.candidates((1 << len(cards)) - 1))
        self.assertLessEqual(len(rows), 48)
        self.assertLessEqual(family.stats['mask_combinations_tested'], 3 * 2 * (12 * 12 + 8 * 12))


if __name__ == '__main__':
    unittest.main()
