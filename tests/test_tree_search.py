import functools
import hashlib
import itertools
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from generate_tree import expand_name_fallbacks
from question_combinations import ManaValueGroups, make_combination_questions
from tree_search import ExactTreeSearch, Score, score_complete_tree, fits, normalize_goals
from exhaustive_search import run, caps_dominate, improvement_goals


def fallback(names):
    return expand_name_fallbacks({'remainingPossibleCardNames':names,'depth':0})[0]


def brute_front(cards,masks):
    """Independent oracle: enumerate every split/child combination, no bounds."""
    @functools.lru_cache(None)
    def visit(mask):
        options={min(mask&q,mask^(mask&q)) for q in masks if 0<(mask&q)<mask}
        if not options:
            names=[cards[i]['name'] for i in range(len(cards)) if mask&(1<<i)]
            score=score_complete_tree(fallback(names))[1]
            return frozenset([(score.height,score.total)])
        scores=set()
        for yes in options:
            for yh,ys in visit(yes):
                for nh,ns in visit(mask^yes):
                    scores.add((1+max(yh,nh),mask.bit_count()+ys+ns))
        return frozenset(p for p in scores if not any(q!=p and q[0]<=p[0] and q[1]<=p[1] for q in scores))
    return visit


class CombinationTests(unittest.TestCase):
    def test_every_mana_group_partition_including_fraction_and_outlier(self):
        cards=[{'cmc':v} for v in (0,0.5,1,3,1000000)]
        family=ManaValueGroups(cards)
        actual={min(yes,31^yes) for yes,_,_ in family.partitions(31)}
        expected={min(mask,31^mask) for mask in range(1,31)}
        self.assertEqual(actual,expected)
        self.assertEqual(len(actual),15)
        submask=0b10101
        self.assertEqual({min(y,submask^y) for y,_,_ in family.partitions(submask)},
                         {min(m,submask^m) for m in range(1,32) if m&submask==m and m!=submask})

    def test_odd_even_and_cost_colors_are_explicit(self):
        questions={q:f for f,q in make_combination_questions([{'cmc':0},{'cmc':0.5},{'cmc':1},{'cmc':3}])}
        self.assertTrue(questions['Is its mana value 1 or 3?']({'cmc':3}))
        self.assertTrue(questions['Is its mana value even?']({'cmc':0}))
        self.assertFalse(questions['Is its mana value odd?']({'cmc':0.5}))
        self.assertFalse(questions['Is its mana value even?']({'cmc':0.5}))
        both=questions['Does its mana cost include blue and green?']
        self.assertTrue(both({'mana_cost':'{1}{G}{U}'}))
        self.assertTrue(both({'mana_cost':'{G/U}'}))
        self.assertFalse(both({'card_faces':[{'mana_cost':'{G}'},{'mana_cost':'{U}'}]}))
        exact=questions['Does its mana cost contain blue and green, with no other colors?']
        self.assertTrue(exact({'mana_cost':'{4}{G}{U}'}))
        self.assertFalse(exact({'mana_cost':'{R}{G}{U}'}))
        self.assertIn('Does its mana cost include green?',questions)


class ExactSearchTests(unittest.TestCase):
    def setUp(self):
        self.cards=[{'name':chr(65+i),'cmc':0} for i in range(8)]
        self.masks=[161,90,214,238,86,89,196]

    def solver(self,cards=None,masks=None,**kwargs):
        return ExactTreeSearch(cards or self.cards,[f'Q{i}?' for i in range(len(masks or self.masks))],
                               masks or self.masks,fallback,**kwargs)

    def test_finds_a_tree_the_greedy_split_misses(self):
        solver=self.solver()
        self.assertEqual(solver.greedy(255).score.height,4)
        front=solver.solve(255)
        self.assertEqual({(p.score.height,p.score.total) for p in front},{(3,24)})
        self.assertGreater(solver.counts['subtrees_pruned_by_bound'],0)

    def test_pruned_search_equals_independent_unpruned_enumeration(self):
        oracle=brute_front(self.cards,self.masks)
        solver=self.solver()
        for mask in (255,127,63,55,31,21,7,3,1):
            self.assertEqual({(p.score.height,p.score.total) for p in solver.solve(mask)},set(oracle(mask)))
            bound=solver.lower_bound(mask)
            self.assertTrue(all(bound.height<=h and bound.total<=s for h,s in oracle(mask)))

    def test_goal_bounds_and_cache_do_not_discard_a_tradeoff(self):
        oracle=brute_front(self.cards,self.masks)(255)
        solver=self.solver()
        for goals in [((2,None),),((3,None),),((None,23),),((None,24),),((2,None),(None,24)),((3,24),)]:
            actual={(p.score.height,p.score.total) for p in solver.solve(255,goals)}
            expected={(h,s) for h,s in oracle if any((hc is None or h<=hc) and (sc is None or s<=sc) for hc,sc in goals)}
            self.assertEqual(actual,expected)

    def test_a_taller_but_cheaper_subtree_is_kept_on_the_pareto_front(self):
        cards=[{'name':'A','cmc':0} for _ in range(5)]+[{'name':n,'cmc':0} for n in 'BCDEF']
        atoms=[31,32,64,128,256,512]
        masks=[sum(atom for i,atom in enumerate(atoms) if group&(1<<i)) for group in range(1,63)]
        solver=self.solver(cards,masks)
        expected=set(brute_front(cards,masks)(1023))
        self.assertGreater(len(expected),1)
        self.assertEqual({(p.score.height,p.score.total) for p in solver.solve(1023)},expected)
        goals=((3,None),(None,22))
        self.assertEqual({(p.score.height,p.score.total) for p in solver.solve(1023,goals)},
                         {(h,s) for h,s in expected if h<=3 or s<=22})

    def test_global_pruning_requires_failure_to_improve_either_objective(self):
        caps=[{'height':4,'total':25,'rank':-1}]
        self.assertFalse(caps_dominate(caps,Score(5,24),0))
        self.assertFalse(caps_dominate(caps,Score(3,26),0))
        self.assertTrue(caps_dominate(caps,Score(5,26),0))
        self.assertTrue(caps_dominate(caps,Score(4,25),0))

    def test_projected_goals_match_the_entire_incumbent_frontier(self):
        caps=[{'height':3,'total':30,'rank':8},{'height':4,'total':25,'rank':2}]
        for rank in (0,5,10):
            goals=improvement_goals(caps,rank)
            for h in range(1,7):
                for total in range(10,40):
                    score=Score(h,total)
                    self.assertEqual(fits(score,goals),not caps_dominate(caps,score,rank))

    def test_duplicate_names_have_safe_weighted_bounds(self):
        cards=[{'name':name,'cmc':0} for name in ('Same','Same','Other','Third')]
        masks=[3,4,8]
        oracle=brute_front(cards,masks)(15)
        solver=self.solver(cards,masks)
        bound=solver.lower_bound(15)
        self.assertTrue(all(bound.height<=h and bound.total<=s for h,s in oracle))
        self.assertEqual({(p.score.height,p.score.total) for p in solver.solve(15)},set(oracle))

    def test_persistent_memo_is_scoped_to_goals_and_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'memo.sqlite'
            first=self.solver(memo_path=path,fingerprint='fixed')
            expected=first.solve(255)
            first.flush()
            again=self.solver(memo_path=path,fingerprint='fixed')
            self.assertEqual([p.score for p in again.solve(255)],[p.score for p in expected])
            self.assertGreater(again.counts['disk_cache_hits'],0)
            self.assertEqual(again.solve(255,((None,23),)),())
            with self.assertRaises(ValueError):self.solver(memo_path=path,fingerprint='changed')
            first.close();again.close()


class ParallelSearchTests(unittest.TestCase):
    def model(self,directory):
        cards=[{'name':chr(65+i),'cmc':i} for i in range(5)]
        # A deliberately poor incumbent. Mana groups can achieve (3,12).
        model={'fingerprint':'synthetic-v1','cards':cards,'questions':[], 'masks':[],
               'incumbent':{'height':4,'total':14,'rank':-1,'path':'fixture'}}
        (directory/'model.json').write_text(json.dumps(model))

    def winner_hashes(self,report):
        return [(c['height'],c['total'],hashlib.sha256(Path(c['path']).read_bytes()).hexdigest())
                for c in report['frontier'] if c['rank']>=0]

    def test_process_thread_and_resumed_runs_have_identical_completed_results(self):
        reports=[]
        with tempfile.TemporaryDirectory() as tmp:
            for label,workers,executor in [('serial',1,'processes'),('parallel',2,'processes'),('threads',2,'threads'),('resumed',2,'processes')]:
                directory=Path(tmp)/label;directory.mkdir();self.model(directory)
                if label=='resumed':
                    partial=run(directory,workers,executor,max_root_jobs=2)
                    self.assertFalse(partial['exhaustive_search_complete'])
                report=run(directory,workers,executor)
                self.assertTrue(report['exhaustive_search_complete'])
                self.assertEqual(report['total_root_partitions'],15)
                reports.append(self.winner_hashes(report))
            self.assertTrue(all(r==reports[0] for r in reports))


if __name__=='__main__':unittest.main()
