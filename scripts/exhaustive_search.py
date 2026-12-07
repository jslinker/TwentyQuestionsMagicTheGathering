#!/usr/bin/env python3
"""Prepare, run, resume, or inspect an exhaustive parallel decision-tree search.

No agent or network access is used. Interrupt with Ctrl-C and resume with the
same command. A stopped run is never labeled complete or globally optimal.
"""
import argparse
import atexit
import fcntl
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import sqlite3
import threading
import time

from generate_tree import (ROOT, build_question_masks, make_questions, load_semantic_questions,
                           normal_deck_card_exclusion, expand_name_fallbacks, validate_tree,
                           evaluate_name_test, validate_card_routes)
from question_combinations import evaluate_card_test
from tree_search import ExactTreeSearch, Candidate, Score, score_complete_tree, dominates, child_goals, normalize_goals

LOCAL = threading.local()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f'.{os.getpid()}.{threading.get_ident()}.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n')
    temporary.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fallback(names):
    return expand_name_fallbacks({'remainingPossibleCardNames':names,'depth':0})[0]


def prepare(directory, card_path=None, tree_path=None, snapshot=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    cards_path = Path(card_path or ROOT/'data/card-data.json')
    tree_path = Path(tree_path or ROOT/'decision-tree-v2.json')
    snapshot = Path(snapshot or max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json')))
    files = [cards_path, tree_path, snapshot, ROOT/'config/semantic-questions.json',
             ROOT/'scripts/generate_tree.py', ROOT/'scripts/question_combinations.py',
             ROOT/'scripts/tree_search.py', Path(__file__)]
    sources = {str(p.resolve()):sha(p) for p in files}
    fingerprint = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
    mask_sources={str(p.resolve()):sources[str(p.resolve())] for p in (cards_path,snapshot,ROOT/'config/semantic-questions.json',ROOT/'scripts/generate_tree.py',ROOT/'scripts/question_combinations.py')}
    mask_fingerprint=hashlib.sha256(json.dumps(mask_sources,sort_keys=True).encode()).hexdigest()
    path = directory/'model.json'
    if path.exists():
        model = json.loads(path.read_text())
        if model['fingerprint'] != fingerprint:
            prepared_masks=model.get('question_mask_fingerprint') or hashlib.sha256(json.dumps({p:model['sources'].get(p) for p in mask_sources},sort_keys=True).encode()).hexdigest()
            if not (directory/'checkpoint.sqlite').exists() and not (directory/'roots.json').exists() and prepared_masks==mask_fingerprint:
                # Prepared masks are reusable after search-code changes, but
                # completed proof states are never reused under changed code.
                model.update(fingerprint=fingerprint,sources=sources,question_mask_fingerprint=mask_fingerprint)
                incumbent=json.loads(tree_path.read_text())
                verify_routes(model,incumbent,[int(m,16) for m in model['masks']])
                _,score=score_complete_tree(incumbent)
                model['incumbent']={'height':score.height,'total':score.total,'rank':-1,'path':str(tree_path.resolve())}
                write_json(path,model)
            else:
                raise ValueError('Search inputs or code changed. Use a new checkpoint directory; existing results were preserved.')
        print('Using verified question-mask cache.', flush=True)
        return model
    print('Preparing all question masks once; workers will reuse this local cache.', flush=True)
    cards = [c for c in json.loads(cards_path.read_text()) if normal_deck_card_exclusion(c) is None]
    if not cards or any(c.get('cmc') is None for c in cards):
        raise ValueError('Exhaustive mana groups require a nonempty dataset with a mana value for every card.')
    semantic, _ = load_semantic_questions(snapshot, ROOT/'config/semantic-questions.json')
    questions = make_questions(cards, semantic, version='v2')
    masks = build_question_masks(cards, questions)
    incumbent = json.loads(tree_path.read_text())
    validate_card_routes(cards,incumbent,questions)
    records, score = score_complete_tree(incumbent)
    if records != len(cards):
        raise ValueError('The incumbent tree and card dataset have different record counts.')
    model = {'fingerprint':fingerprint, 'sources':sources,'question_mask_fingerprint':mask_fingerprint,
             'cards':[{k:c[k] for k in ('name','oracle_id','cmc')} for c in cards],
             'questions':[text for _,text in questions], 'masks':[format(m,'x') for m in masks],
             'incumbent':{'height':score.height,'total':score.total,'rank':-1,'path':str(tree_path.resolve())}}
    write_json(path, model)
    return model


def solver_for(model, **kwargs):
    return ExactTreeSearch(model['cards'], model['questions'], [int(m,16) for m in model['masks']], fallback, **kwargs)


def prepare_roots(directory, model):
    path = directory/'roots.json'
    if path.exists():
        data = json.loads(path.read_text())
        if data['fingerprint'] != model['fingerprint']:
            raise ValueError('Root manifest does not match the model')
        return data['roots']
    solver = solver_for(model)
    mask = (1 << len(model['cards'])) - 1
    roots = []
    for order,candidate in enumerate(solver.candidates(mask)):
        # Store a small descriptor, not a separate 35,000-bit mask per group.
        balance = min(candidate.yes.bit_count(), (mask^candidate.yes).bit_count())
        roots.append([candidate.question_id,candidate.selected,balance,order])
    # Balance changes enumeration order only; it never removes a configuration.
    roots.sort(key=lambda r:(-r[2],r[3]))
    write_json(path, {'fingerprint':model['fingerprint'],'roots':roots})
    return roots


def caps_dominate(caps, bound, rank):
    for cap in caps:
        score = Score(cap['height'],cap['total'])
        if dominates(score,bound) and (score.height != bound.height or score.total != bound.total or cap['rank'] < rank):
            return True
    return False


def improvement_goals(caps,rank):
    """Exact union of score rectangles not dominated by the current frontier."""
    ordered=sorted(caps,key=lambda c:(c['height'],c['total'],c['rank']))
    goals=[]
    previous_total=None
    for cap in ordered:
        goals.append((cap['height']-1,previous_total))
        previous_total=cap['total']-1
        if rank<cap['rank']:
            goals.append((cap['height'],cap['total']))
    goals.append((None,previous_total))
    return normalize_goals(goals)


def verify_routes(model, tree, masks):
    lookup = dict(zip(model['questions'], masks))
    for index,card in enumerate(model['cards']):
        node = tree
        while 'question' in node:
            if node.get('phase') == 'name':
                answer = evaluate_name_test(card['name'],node['name_test'])
            elif node.get('card_test'):
                answer = evaluate_card_test(card,node['card_test'])
            else:
                answer = bool(lookup[node['question']] & (1 << index))
            node = node['yes'] if answer else node['no']
        if node.get('card_name') != card['name']:
            raise ValueError(f'Candidate route failed for {card["name"]}')


def initialize_worker(model_path, directory, cache_entries):
    model = json.loads(Path(model_path).read_text())
    sys.setrecursionlimit(max(5000,len(model['cards'])*2))
    # One WAL database per worker: no shared memo write lock in the hot path.
    identity = multiprocessing.current_process()._identity
    worker = str(identity[0]) if identity else str(threading.get_ident())
    solver = solver_for(model, cache_entries=cache_entries,
                        memo_path=Path(directory)/f'memo-worker-{worker}.sqlite', fingerprint=model['fingerprint'])
    LOCAL.model, LOCAL.solver, LOCAL.directory = model, solver, Path(directory)
    LOCAL.progress_path = Path(directory)/f'worker-{worker}.json'
    atexit.register(solver.close)


def run_root(task):
    rank, descriptor, caps = task
    model,solver,directory = LOCAL.model,LOCAL.solver,LOCAL.directory
    def progress(counts):
        write_json(LOCAL.progress_path,{'pid':os.getpid(),'root_rank':rank,'status':'running','counts':counts})
    solver.progress = progress
    progress(dict(solver.counts))
    before = solver.counts.copy()
    mask = (1 << len(model['cards']))-1
    qid, selected = descriptor[:2]
    if qid >= 0:
        candidate = Candidate(mask & solver.masks[qid],qid)
    else:
        bins = solver.mana.bins
        yes = 0
        for i,(_,bits) in enumerate(bins):
            if selected & (1 << i):
                yes |= bits
        candidate = Candidate(yes,values=tuple(v for v,_ in bins),selected=selected)
    yl,nl = solver.lower_bound(candidate.yes),solver.lower_bound(mask^candidate.yes)
    bound = Score(1+max(yl.height,nl.height),len(model['cards'])+yl.total+nl.total)
    results,stage = [],'root_lower_bound'
    if not caps_dominate(caps,bound,rank):
        goals=improvement_goals(caps,rank)
        yes = solver.solve(candidate.yes,child_goals(goals,len(model['cards']),nl))
        useful = [p for p in yes if not caps_dominate(caps,Score(1+max(p.score.height,nl.height),
                                        len(model['cards'])+p.score.total+nl.total),rank)]
        stage = 'partial_tree_lower_bound'
        if useful:
            stage = 'solved'
            front = []
            from tree_search import pareto_insert
            for yp in useful:
                no = solver.solve(mask^candidate.yes,child_goals(goals,len(model['cards']),yp.score))
                for np in no:
                    plan = solver.join(mask,candidate,yp,np)
                    if not caps_dominate(caps,plan.score,rank):
                        front = pareto_insert(front,plan)
            for plan in front:
                tree = expand_name_fallbacks(solver.export(plan))[0]
                validate_tree(tree,len(model['cards']))
                verify_routes(model,tree,solver.masks)
                assert score_complete_tree(tree)[1] == plan.score
                path = directory/'candidates'/f'root-{rank:07d}-depth-{plan.score.height}-total-{plan.score.total}.json'
                write_json(path,tree)
                results.append({'height':plan.score.height,'total':plan.score.total,'rank':rank,'path':str(path.resolve())})
    solver.flush()
    counts = dict(solver.counts-before)
    write_json(LOCAL.progress_path,{'pid':os.getpid(),'root_rank':rank,'status':'root_completed','counts':dict(solver.counts)})
    return {'rank':rank,'stage':stage,'candidates':results,'counts':counts}


def merge_front(front, candidate):
    score = Score(candidate['height'],candidate['total'])
    for current in front:
        cs = Score(current['height'],current['total'])
        if dominates(cs,score) and (cs != score or current['rank'] <= candidate['rank']):
            return front
    return sorted([c for c in front if not dominates(score,Score(c['height'],c['total']))] + [candidate],
                  key=lambda c:(c['height'],c['total'],c['rank']))


def checkpoint_status(directory, model, roots, db, front, state):
    completed = db.execute('SELECT COUNT(*) FROM completed').fetchone()[0]
    report = {'status':state,'fingerprint':model['fingerprint'],'records':len(model['cards']),
              'total_root_partitions':len(roots),'completed_root_partitions':completed,
              'exhaustive_search_complete':completed == len(roots),
              'incumbent':model['incumbent'],'frontier':front,
              'scope':'Every distinct allowed property-question partition and every nondominated child-tree combination. Name tiebreakers use the existing policy and start only after property questions cannot split the pool.',
              'pruning':'Exact integer height bounds and weighted Huffman total-depth bounds; prune only if neither objective can improve. Equal-score deterministic ties prefer lower root rank.',
              'determinism':'Stable input order, root order and tie-breaking. No random sampling, beam limits, agent calls, or wall-clock decisions.'}
    write_json(directory/'status.json',report)
    return report


def run(directory, workers, executor='processes', max_root_jobs=0, cache_entries=10000):
    directory = Path(directory)
    model = json.loads((directory/'model.json').read_text())
    roots = prepare_roots(directory,model)
    db = sqlite3.connect(directory/'checkpoint.sqlite')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS completed (rank INTEGER PRIMARY KEY, result TEXT NOT NULL)')
    db.commit()
    front = [model['incumbent']]
    done = set()
    for rank,result in db.execute('SELECT rank,result FROM completed ORDER BY rank'):
        done.add(rank)
        for candidate in json.loads(result)['candidates']:
            front = merge_front(front,candidate)
    if len(done) == len(roots):
        report=checkpoint_status(directory,model,roots,db,front,'complete');db.close();return report
    if not roots:
        report=checkpoint_status(directory,model,roots,db,front,'complete');db.close();return report
    pending_roots = iter((i,r) for i,r in enumerate(roots) if i not in done)
    cls = ProcessPoolExecutor if executor=='processes' else ThreadPoolExecutor
    kwargs = {'max_workers':workers,'initializer':initialize_worker,
              'initargs':(str(directory/'model.json'),str(directory),cache_entries)}
    if executor=='processes':
        kwargs['mp_context'] = multiprocessing.get_context('spawn')
    pool = cls(**kwargs)
    futures = {}
    submitted = 0
    state = 'running'
    last_update = time.monotonic()
    checkpoint_status(directory,model,roots,db,front,state)
    print(f'Exhaustive search: {len(roots):,} root partitions, {len(done):,} already completed; {workers} {executor}.',flush=True)
    try:
        while True:
            while len(futures)<workers*2 and (not max_root_jobs or submitted<max_root_jobs):
                try:
                    rank,descriptor = next(pending_roots)
                except StopIteration:
                    break
                futures[pool.submit(run_root,(rank,descriptor,front))] = rank
                submitted += 1
            if not futures:
                state = 'complete' if len(done)==len(roots) else 'paused_after_job_limit'
                break
            finished,_ = wait(futures,timeout=1,return_when=FIRST_COMPLETED)
            for future in sorted(finished,key=lambda f:futures[f]):
                rank = futures.pop(future)
                result = future.result()
                db.execute('INSERT INTO completed VALUES (?,?)',(rank,json.dumps(result,separators=(',',':'))))
                db.commit()
                done.add(rank)
                for candidate in result['candidates']:
                    front = merge_front(front,candidate)
                checkpoint_status(directory,model,roots,db,front,'running')
            if time.monotonic()-last_update>=15:
                pairs=[(c['height'],round(c['total']/len(model['cards']),6)) for c in front]
                print(f'Completed {len(done):,}/{len(roots):,}; frontier (max, average): {pairs}',flush=True)
                last_update=time.monotonic()
    except KeyboardInterrupt:
        state='interrupted'
        print('Stopping workers. Completed roots and flushed subtree caches are resumable.',flush=True)
        if executor=='processes':
            for process in pool._processes.values():
                process.terminate()
        else:
            print('Thread workers finish their current root before exit; use processes for interruptible full-CPU runs.',flush=True)
    except BaseException:
        checkpoint_status(directory,model,roots,db,front,'failed')
        db.close()
        if executor=='processes':
            for process in pool._processes.values():
                process.terminate()
        raise
    finally:
        pool.shutdown(wait=True,cancel_futures=True)
    report=checkpoint_status(directory,model,roots,db,front,state)
    db.close()
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','run','status'))
    parser.add_argument('--checkpoint',type=Path,default=ROOT.parent/'decision-tree-analysis/exhaustive-search')
    parser.add_argument('--workers',type=int,default=os.cpu_count() or 1)
    parser.add_argument('--executor',choices=('processes','threads'),default='processes')
    parser.add_argument('--max-root-jobs',type=int,default=0,help='Optional deterministic smoke-test limit; 0 searches all roots.')
    parser.add_argument('--cache-entries',type=int,default=10000)
    parser.add_argument('--card-data',type=Path)
    parser.add_argument('--tree',type=Path)
    parser.add_argument('--snapshot',type=Path)
    args=parser.parse_args()
    if args.workers<1 or args.max_root_jobs<0 or args.cache_entries<1:
        parser.error('workers/cache-entries must be positive; max-root-jobs cannot be negative')
    if args.action=='status':
        report=json.loads((args.checkpoint/'status.json').read_text())
        report['workers']=[json.loads(p.read_text()) for p in sorted(args.checkpoint.glob('worker-*.json'))]
        print(json.dumps(report,indent=2))
        return
    prepare(args.checkpoint,args.card_data,args.tree,args.snapshot)
    if args.action=='run':
        with (args.checkpoint/'run.lock').open('w') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error('This checkpoint already has a running search.')
            def stop(signum,frame):
                raise KeyboardInterrupt
            signal.signal(signal.SIGTERM,stop)
            report=run(args.checkpoint,args.workers,args.executor,args.max_root_jobs,args.cache_entries)
            print(json.dumps(report,indent=2),flush=True)


if __name__=='__main__':
    main()
