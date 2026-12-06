import itertools
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from generate_tree import make_questions
from question_combinations import COLORS, joined, make_combination_questions


class IdentityCombinationTests(unittest.TestCase):
    def test_every_group_against_every_identity(self):
        questions = {text: predicate for predicate, text in make_combination_questions([])
                     if 'color identity' in text}
        self.assertEqual(len(questions), 52)
        for size in range(2, 6):
            for group in itertools.combinations(COLORS, size):
                wanted = {symbol for symbol, _ in group}
                names = [name for _, name in group]
                all_colors = questions[f"Does its color identity include {joined(names, 'and')}?"]
                any_color = questions[f"Does its color identity include {joined(names, 'or')}?"]
                for mask in range(32):
                    identity = {symbol for i, (symbol, _) in enumerate(COLORS) if mask & (1 << i)}
                    # Deliberately unrelated cost/face colors must not affect identity.
                    card = {'color_identity': list(identity), 'mana_cost': '{W}{U}{B}{R}{G}',
                            'card_faces': [{'colors': ['W']}, {'colors': ['U']}]}
                    self.assertEqual(all_colors(card), wanted <= identity)
                    self.assertEqual(any_color(card), bool(wanted & identity))
                self.assertFalse(all_colors({}))
                self.assertFalse(any_color({}))

    def test_v2_pool_includes_combinations_without_duplicate_questions(self):
        cards = [{'name': 'Fixture', 'cmc': 0, 'type_line': 'Artifact'}]
        for version, expected in [('v1', 0), ('v2', 52)]:
            questions = [text for _, text in make_questions(cards, version=version)]
            combinations = [text for text in questions if text.startswith('Does its color identity include ')
                            and (' and ' in text or ' or ' in text)]
            self.assertEqual(len(combinations), expected)
            self.assertEqual(len(questions), len(set(questions)))


if __name__ == '__main__':
    unittest.main()
