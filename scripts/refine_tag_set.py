#!/usr/bin/env python3
"""Rebuild affected branches to test whether a sufficient tag set can shrink."""
import argparse
from collections import defaultdict
import copy
import hashlib
import itertools
import json
from pathlib import Path
import time

from experiment_all_tags import local_model, metrics, replace, write
from generate_tree import (ROOT, expand_name_fallbacks, load_semantic_questions,
                           make_questions, normal_deck_card_exclusion,
                           validate_card_routes, validate_tree)
from improve_v2 import LocalOptimizer, score, set_depths
from minimize_tag_set import PREFIX, attach_tests, used_tags
from native_rollout import NativeRollout, compile_native
from question_combinations import evaluate_card_test
from question_review import rejected_tags, validate_question_tags, REVIEW_PATH


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=Path, required=True)
    parser.add_argument('--mask-cache', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-pool', type=int, default=128)
    parser.add_argument('--target-depth', type=int, default=22)
    parser.add_argument('--width', type=int, default=8)
    parser.add_argument('--lookahead', type=int, default=2)
    parser.add_argument('--exact-limit', type=int, default=8)
    parser.add_argument('--allowlist', type=Path,
                        help='JSON array of tag labels: rebuild every affected region once, without deletion search')
    parser.add_argument('--swap-candidates', type=Path,
                        help='JSON tag labels to try as one-for-two substitutions')
    parser.add_argument('--allow-rejected-for-analysis', action='store_true',
                        help='explicitly allow rejected questions for a historical theoretical benchmark')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    baseline_path = ROOT/'decision-tree-v2.json'
    baseline = json.loads(baseline_path.read_text())
    seed = json.loads(args.seed.read_text())
    card_path = ROOT/'data/card-data.json'
    snapshot = max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config = ROOT/'config/semantic-questions.json'
    cards = [c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    semantic, _ = load_semantic_questions(snapshot, config)
    questions = make_questions(cards, semantic, version='v2')
    fingerprint = hashlib.sha256(card_path.read_bytes()+snapshot.read_bytes()+config.read_bytes()+
                                (ROOT/'scripts/generate_tree.py').read_bytes()+
                                (ROOT/'scripts/question_combinations.py').read_bytes()).hexdigest()
    cache = json.loads(args.mask_cache.read_text())
    assert cache['fingerprint'] == fingerprint
    masks = [int(m,16) for m in cache['masks']]
    tags = defaultdict(set)
    for row in json.loads(snapshot.read_text())['data']:
        tags[row['label']].update(row['oracle_ids'])
    all_added = used_tags(seed)
    if not args.allowlist:
        validate_question_tags(all_added,allow_rejected=args.allow_rejected_for_analysis)
    def predicates(added):
        return questions+[(lambda c, ids=tags[t]:c['oracle_id'] in ids, PREFIX+t) for t in sorted(added)]
    validate_tree(seed,len(cards)); validate_card_routes(cards,seed,predicates(all_added))
    router = LocalOptimizer(cards,questions,masks)
    boundaries = []
    def find(n,mask,path):
        if 'question' not in n:
            return
        if mask.bit_count()<=args.max_pool:
            boundaries.append((path,mask,n));return
        yes=router.yes_mask(n,mask)
        find(n['yes'],yes,path+'Y');find(n['no'],mask^yes,path+'N')
    find(baseline,(1<<len(cards))-1,'')
    def at(tree,path):
        for answer in path:
            tree=tree['yes' if answer=='Y' else 'no']
        return tree
    library=compile_native(args.output/'native')
    models={}
    def model(path,mask,old):
        if path in models:
            return models[path]
        cc,qq,mm=local_model(cards,questions,masks,mask)
        tests={}
        def collect(n):
            if 'question' not in n:return
            if n.get('card_test'):tests[n['question']]=n['card_test']
            collect(n['yes']);collect(n['no'])
        collect(old);collect(at(seed,path))
        full=(1<<len(cc))-1
        known={min(m,full^m) for m in mm}
        for text,test in tests.items():
            bits=sum(1<<i for i,c in enumerate(cc) if evaluate_card_test(c,test))
            if bits and bits!=full and min(bits,full^bits) not in known:
                qq.append((lambda c,test=test:evaluate_card_test(c,test),text));mm.append(bits)
                known.add(min(bits,full^bits))
        models[path]=cc,qq,mm,tests
        return models[path]
    solved={}
    def complete(path,mask,old,allowed):
        key=path,frozenset(allowed)
        if key in solved:return solved[key]
        cc,qq,mm,tests=model(path,mask,old)
        qq=list(qq);mm=list(mm)
        for tag in sorted(allowed):
            qq.append((lambda c,ids=tags[tag]:c['oracle_id'] in ids,PREFIX+tag))
            mm.append(sum(1<<i for i,c in enumerate(cc) if c['oracle_id'] in tags[tag]))
        fallback=lambda names:expand_name_fallbacks({'remainingPossibleCardNames':names,'depth':0})[0]
        native=NativeRollout(cc,[q for _,q in qq],mm,fallback,library=library,cache_entries=4096)
        tree=attach_tests(expand_name_fallbacks(native.export(native.greedy((1<<len(cc))-1)))[0],tests)
        native.close()
        tree=min((old,tree),key=score)
        if len(path)+score(tree)[0]>args.target_depth:
            opt=LocalOptimizer(cc,qq,mm,width=args.width,lookahead=args.lookahead,exact_limit=args.exact_limit)
            tree=min((tree,attach_tests(opt.solve((1<<len(cc))-1,args.lookahead),tests)),key=score)
            opt.solve.cache_clear();opt.splits.cache_clear()
        solved[key]=tree
        return tree
    attempts=[]
    def rebuild(current,allowed,stop_on_failure):
        current=copy.deepcopy(current)
        affected=[r for r in boundaries if used_tags(at(current,r[0]))-set(allowed)]
        affected.sort(key=lambda r:-(len(r[0])+score(at(current,r[0]))[0]))
        failures=[]
        for path,mask,old in affected:
            replacement=complete(path,mask,old,allowed)
            height=len(path)+score(replacement)[0]
            if height>args.target_depth:
                failures.append({'path':path,'maximum_questions':height})
                if stop_on_failure:return None,failures
            current=replace(current,path,replacement)
        set_depths(current)
        return current,failures
    current=seed
    if args.allowlist:
        allowed=set(json.loads(args.allowlist.read_text()))
        validate_question_tags(allowed,allow_rejected=args.allow_rejected_for_analysis)
        current,failures=rebuild(seed,allowed,False)
        attempts.append({'allowed_tags':sorted(allowed),'failures':failures})
    else:
        while True:
            before=used_tags(current)
            for tag in sorted(before):
                if tag not in used_tags(current):continue
                allowed=used_tags(current)-{tag}
                proposal,failures=rebuild(current,allowed,True)
                row={'removed_tag':tag,'accepted':proposal is not None,'failure_witnesses':failures}
                attempts.append(row)
                if proposal is not None:
                    current=proposal
                print(f'Remove {tag}: {"accepted" if proposal is not None else "retained"}; '
                      f'{len(used_tags(current))} tags remain; {failures}',flush=True)
            if used_tags(current)==before:break
        if args.swap_candidates:
            alternatives=set(json.loads(args.swap_candidates.read_text()))
            if not args.allow_rejected_for_analysis:alternatives-=rejected_tags()
            while True:
                before=used_tags(current)
                success=False
                swaps=0
                for pair in itertools.combinations(sorted(before),2):
                    for added in sorted(alternatives-before):
                        allowed=(before-set(pair))|{added}
                        proposal,failures=rebuild(current,allowed,True)
                        swaps+=1
                        if proposal is not None:
                            current=proposal
                            attempts.append({'removed_tags':list(pair),'added_tag':added,'accepted':True})
                            print(f'Swap {pair} for {added}: accepted; {len(used_tags(current))} tags',flush=True)
                            success=True
                            break
                    if success:break
                    if swaps%100==0:print(f'Tested {swaps} swaps; {len(before)} tags still needed',flush=True)
                attempts.append({'swap_trials':swaps,'accepted_any':success,
                                 'candidate_alternatives':sorted(alternatives-before)})
                if not success:break
    actual=used_tags(current)
    validate_question_tags(actual,allow_rejected=args.allow_rejected_for_analysis)
    validate_tree(current,len(cards));validate_card_routes(cards,current,predicates(actual))
    write(args.output/'candidate-tree.json',current)
    write(args.output/'tags.json',sorted(actual))
    report={'before':metrics(seed),'after':metrics(current),'tags':sorted(actual),'tag_count':len(actual),
            'attempts':attempts,'all_record_routes_correct':True,'records_checked':len(cards),
            'settings':{k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()},
            'input_fingerprint':fingerprint,'seed_sha256':hashlib.sha256(args.seed.read_bytes()).hexdigest(),
            'question_review_sha256':hashlib.sha256(REVIEW_PATH.read_bytes()).hexdigest() if REVIEW_PATH.exists() else None,
            'scope':'Deletion search with bounded rebuilding of affected published boundary regions. '
                    'A failed deletion is not an exhaustive infeasibility proof. Global minimality is unproven.',
            'elapsed_seconds':time.monotonic()-started}
    write(args.output/'report.json',report)
    print(json.dumps(report,indent=2),flush=True)


if __name__=='__main__':main()
