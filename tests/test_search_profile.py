import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import exhaustive_search as search
from profile_tree_search import MeteredLRU, ProfileWindowComplete, profile_worker, summarize, size_band


class SearchProfileTests(unittest.TestCase):
    def test_cache_measurement_preserves_lookup_and_eviction_behavior(self):
        cache = MeteredLRU()
        cache['a'], cache['b'] = 1, 2
        self.assertTrue('a' in cache)
        self.assertFalse('c' in cache)
        cache.move_to_end('a')
        self.assertEqual(cache.popitem(last=False), ('b', 2))
        self.assertEqual(cache.summary(), {'hits': 1, 'misses': 1, 'evictions': 1,
                                         'entries': 1, 'lookups': 2, 'hit_rate': 0.5})
        cache.stop_requested = True
        with self.assertRaises(ProfileWindowComplete):
            'a' in cache
        self.assertEqual(cache['a'], 1)

    def test_size_bands_cover_pair_and_larger_subsets(self):
        for size, band in [(1, '1'), (2, '2'), (3, '3-4'), (4, '3-4'), (5, '5-8'), (34919, '32769-65536')]:
            self.assertEqual(size_band((1 << size)-1), band)

    def fixture(self, base):
        checkpoint, output = base/'proof', base/'profile'
        checkpoint.mkdir(); output.mkdir()
        masks = [161, 90, 214, 238, 86, 89, 196]
        model = {'fingerprint': 'profile-fixture',
                 'cards': [{'name': chr(65+i), 'cmc': 0} for i in range(8)],
                 'questions': [f'Q{i}?' for i in range(len(masks))],
                 'masks': [format(m, 'x') for m in masks],
                 'incumbent': {'height': 7, 'total': 40, 'rank': -1, 'path': 'fixture'}}
        (checkpoint/'model.json').write_text(json.dumps(model))
        return checkpoint, output, model

    def test_profiled_root_has_identical_candidates_and_leaves_proof_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            checkpoint, output, model = self.fixture(base)
            before = (checkpoint/'model.json').read_bytes()
            plain = base/'plain'; plain.mkdir()
            solver = search.solver_for(model)
            search.LOCAL.model, search.LOCAL.solver = model, solver
            search.LOCAL.directory, search.LOCAL.progress_path = plain, plain/'heartbeat.json'
            expected = search.run_root((0, [0, 0], [model['incumbent']]))
            solver.close()
            original_write = search.write_json
            path = profile_worker((str(checkpoint), str(output), 0, [0, 0], 0, 0, 10000))
            self.assertIs(search.write_json, original_write)
            profile = json.loads(Path(path).read_text())
            self.assertEqual(profile['status'], 'root_completed')
            actual = sorted((output/'root-0000000/candidates').glob('*.json'))
            self.assertEqual(len(actual), len(expected['candidates']))
            for got, wanted in zip(actual, sorted(expected['candidates'], key=lambda c: c['path'])):
                self.assertEqual(got.read_bytes(), Path(wanted['path']).read_bytes())
            self.assertEqual((checkpoint/'model.json').read_bytes(), before)
            self.assertEqual(list(checkpoint.iterdir()), [checkpoint/'model.json'])
            self.assertTrue((output/'root-0000000/cpu.pstats').exists())
            report = summarize(output)
            self.assertGreater(report['profiled_self_cpu_seconds'], 0)
            self.assertGreater(report['caches']['cache']['lookups'], 0)
            self.assertTrue(report['candidate_scans_by_subset_size'])
            self.assertAlmostEqual(sum(r['self_cpu_seconds'] for r in report['functions_by_self_cpu']),
                                   report['profiled_self_cpu_seconds'])
            warmed = base/'warmed'; warmed.mkdir()
            warmed_path = profile_worker((str(checkpoint), str(warmed), 0, [0, 0], 0, 0, 10000, 'greedy'))
            self.assertEqual(json.loads(Path(warmed_path).read_text())['warmup']['kind'], 'greedy')
            warm_candidates = sorted((warmed/'root-0000000/candidates').glob('*.json'))
            self.assertEqual([p.read_bytes() for p in actual], [p.read_bytes() for p in warm_candidates])

    def test_diagnostic_deadline_never_marks_an_unfinished_root_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkpoint, output, _ = self.fixture(Path(tmp))
            path = profile_worker((str(checkpoint), str(output), 0, [0, 0], 1e-12, 0, 10000))
            report = json.loads(Path(path).read_text())
            self.assertEqual(report['status'], 'diagnostic_limit_reached')
            self.assertTrue(report['diagnostic_only'])
            self.assertFalse((checkpoint/'checkpoint.sqlite').exists())


if __name__ == '__main__':
    unittest.main()
