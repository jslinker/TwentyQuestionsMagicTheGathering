import json
from pathlib import Path
import random
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import exhaustive_search as search
from counterfactual_search import run_region, select_regions
from native_rollout import NativeRollout, compile_native, use_exact_leaves
from tree_search import ExactTreeSearch


@unittest.skipUnless(shutil.which('clang++'), 'Native selector requires clang++')
class NativeRolloutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.library = compile_native(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def check(self, cards, masks, subsets):
        texts = [f'Q{i}?' for i in range(len(masks))]
        reference = ExactTreeSearch(cards, texts, masks, search.fallback)
        native = NativeRollout(cards, texts, masks, search.fallback, library=self.library)
        for subset in subsets:
            expected = reference.greedy(subset)
            actual = native.greedy(subset)
            self.assertEqual(reference.export(expected), native.export(actual))
            self.assertEqual(expected.score, actual.score)
        reference.close(); native.close()

    def test_native_matches_reference_on_every_subset_with_complement_and_constant_masks(self):
        cards = [{'name': n, 'cmc': 0} for n in 'ABCDEFGH']
        masks = [0, 255, 161, 94, 90, 214, 238, 86, 89, 196]
        self.check(cards, masks, range(1, 256))

    def test_dynamic_mana_groups_and_shorter_complements_match_reference(self):
        cards = [{'name': chr(65+i), 'cmc': v} for i, v in enumerate((0, 0.5, 1, 3, 1000000, 3, 1))]
        self.check(cards, [], range(1, 128))

    def test_word_boundaries_duplicates_and_odd_sizes_match_reference(self):
        rng = random.Random(42)
        cards = [{'name': f'Card {i//2}', 'cmc': i%3} for i in range(130)]
        masks = [rng.getrandbits(130) for _ in range(20)]
        self.check(cards, masks, [(1<<130)-1, (1<<65)-1, (1<<64)-1,
                                  (1<<129)|(1<<64)|(1<<63)|1])

    def test_exact_leaf_policy_retains_the_true_small_group_improvement(self):
        cards = [{'name': n, 'cmc': 0} for n in 'ABCDEFGH']
        masks = [161, 90, 214, 238, 86, 89, 196]
        texts = [f'Q{i}?' for i in range(len(masks))]
        solver = NativeRollout(cards, texts, masks, search.fallback, library=self.library)
        exact = NativeRollout(cards, texts, masks, search.fallback, library=self.library)
        self.assertEqual(solver.greedy(255).score.total, 25)
        solver.greedy_cache.clear()
        use_exact_leaves(solver, exact, 8)
        result = solver.greedy(255)
        self.assertEqual((result.score.height, result.score.total), (3, 24))
        solver.close(); exact.close()

    def test_all_first_questions_are_evaluated_and_every_saved_candidate_routes(self):
        cards = [{'name': n, 'cmc': 0} for n in 'ABCDEFGH']
        masks = [161, 90, 214, 238, 86, 89, 196]
        model = {'cards': cards, 'questions': [f'Q{i}?' for i in range(len(masks))],
                 'masks': [format(m, 'x') for m in masks]}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); checkpoint = base/'proof'; checkpoint.mkdir()
            (checkpoint/'model.json').write_text(json.dumps(model))
            region = {'path': 'Y', 'mask': 'ff', 'records': 8, 'published_height': 4,
                      'published_total': 25, 'published_name_records': 0, 'question': 'Q1?'}
            result = run_region((str(checkpoint), str(base), str(self.library), region, True))
            self.assertEqual(result['alternatives_evaluated'], len(masks))
            for path in result['saved_trees'].values():
                search.verify_routes(model, json.loads(Path(path).read_text()), masks)
            rows = json.loads((base/'region-Y/alternatives.json').read_text())
            self.assertEqual({r['rank'] for r in rows}, set(range(len(masks))))

    def test_selected_regions_do_not_overlap_and_preserve_severity_order(self):
        rows = [{'path': p} for p in ('YY', 'YYY', 'Y', 'NN', 'NNY', 'NY')]
        self.assertEqual([r['path'] for r in select_regions(rows, 3)], ['YY', 'NN', 'NY'])


if __name__ == '__main__':
    unittest.main()
