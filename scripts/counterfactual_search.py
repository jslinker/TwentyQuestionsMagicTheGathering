#!/usr/bin/env python3
"""Compare every first-question split in selected bad regions using complete rollouts.

One changed decision followed by the same deterministic greedy/name policy.
This is a counterfactual experiment, not a global optimality proof.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import copy
import html
import json
import multiprocessing
from pathlib import Path
import time

import exhaustive_search as search
from native_rollout import NativeRollout, compile_native, use_exact_leaves
from question_combinations import evaluate_card_test
from tree_search import Candidate, ExactTreeSearch, indices, score_complete_tree


def measure_tree(node):
    if 'question' not in node:
        return node.get('record_count', 1), 0, 0, 0
    yc, yh, yt, yf = measure_tree(node['yes'])
    nc, nh, nt, nf = measure_tree(node['no'])
    count = yc+nc
    return count, 1+max(yh, nh), count+yt+nt, count if node.get('phase') == 'name' else yf+nf


def discover(model, tree, minimum, maximum):
    lookup = dict(zip(model['questions'], (int(m, 16) for m in model['masks'])))
    candidates = []
    def walk(node, mask, path):
        if 'question' not in node or node.get('phase') == 'name':
            return
        if node.get('card_test'):
            yes = sum(1<<i for i in indices(mask) if evaluate_card_test(model['cards'][i], node['card_test']))
        else:
            yes = mask & lookup[node['question']]
        size = mask.bit_count()
        if minimum <= size <= maximum:
            count, height, total, names = measure_tree(node)
            if count != size:
                raise ValueError('Published subtree and prepared masks disagree')
            candidates.append({'path': path, 'mask': format(mask, 'x'), 'records': size,
                               'published_height': height, 'published_total': total,
                               'published_name_records': names, 'question': node['question']})
        walk(node['yes'], yes, path+'Y')
        walk(node['no'], mask^yes, path+'N')
    walk(tree, (1<<len(model['cards']))-1, '')
    return sorted(candidates, key=lambda r: (-r['published_height'], -r['published_name_records'],
                                           -r['published_total']/r['records'], r['path']))


def select_regions(rows, count):
    selected = []
    for row in rows:
        if any(row['path'].startswith(r['path']) or r['path'].startswith(row['path']) for r in selected):
            continue
        selected.append(row)
        if len(selected) == count:
            break
    return selected


def node_at(tree, path):
    node = tree
    for answer in path:
        node = node['yes' if answer == 'Y' else 'no']
    return node


def name_records(plan):
    if not plan.question:
        return plan.mask.bit_count() if plan.score.height else 0
    return name_records(plan.yes)+name_records(plan.no)


def plan_metrics(solver, plan, rank):
    count = plan.mask.bit_count()
    return {'rank': rank, 'question': plan.question, 'card_test': plan.card_test,
            'yes': plan.yes.mask.bit_count() if plan.question else 0,
            'no': plan.no.mask.bit_count() if plan.question else count,
            'height': plan.score.height, 'total': plan.score.total, 'average': plan.score.total/count,
            'name_records': name_records(plan)}


def is_improvement(row, baseline):
    return row['height'] <= baseline['height'] and row['total'] <= baseline['total'] and (
        row['height'] < baseline['height'] or row['total'] < baseline['total'])


def run_region(task):
    checkpoint, output, library, region, benchmark, *options = task
    exact_limit = options[0] if options else 0
    started = time.perf_counter()
    directory = Path(output)/('region-'+region['path'])
    directory.mkdir()
    model = json.loads((Path(checkpoint)/'model.json').read_text())
    global_ids = list(indices(int(region['mask'], 16)))
    bits = [1<<i for i in global_ids]
    cards = [model['cards'][i] for i in global_ids]
    full = (1<<len(cards))-1
    all_masks = [sum(1<<j for j, bit in enumerate(bits) if int_mask & bit)
                 for int_mask in (int(m, 16) for m in model['masks'])]
    # Constant and equivalent questions remain so in every descendant.
    kept, seen = [], set()
    for qid, yes in enumerate(all_masks):
        canonical = min(yes, full^yes)
        if not canonical or canonical in seen:
            continue
        kept.append(qid); seen.add(canonical)
    questions = [model['questions'][qid] for qid in kept]
    masks = [all_masks[qid] for qid in kept]
    solver = NativeRollout(cards, questions, masks, search.fallback, library=library, cache_entries=100000)
    exact = None
    if exact_limit:
        exact = NativeRollout(cards, questions, masks, search.fallback, library=library, cache_entries=100000)
        use_exact_leaves(solver, exact, exact_limit)
    before = time.perf_counter()
    greedy = solver.greedy(full)
    native_seconds = time.perf_counter()-before
    reference_seconds = None
    if benchmark:
        reference = ExactTreeSearch(cards, model['questions'], all_masks, search.fallback, cache_entries=100000)
        reference_exact = None
        if exact_limit:
            reference_exact = ExactTreeSearch(cards, model['questions'], all_masks, search.fallback, cache_entries=100000)
            use_exact_leaves(reference, reference_exact, exact_limit)
        before = time.perf_counter()
        reference_plan = reference.greedy(full)
        reference_seconds = time.perf_counter()-before
        if reference.export(reference_plan) != solver.export(greedy):
            raise AssertionError('Native greedy tree differs from the full-pool Python reference')
        reference.close()
        if reference_exact:
            reference_exact.close()
    baseline = plan_metrics(solver, greedy, -1)
    alternatives, best_average, best_maximum, witness = [], greedy, greedy, None
    best_average_rank, best_maximum_rank, witness_row = -1, -1, None
    baseline_balance = min(baseline['yes'], baseline['no'])
    before = time.perf_counter()
    for rank, candidate in enumerate(solver.candidates(full)):
        plan = solver.join(full, candidate, solver.greedy(candidate.yes), solver.greedy(full^candidate.yes))
        row = plan_metrics(solver, plan, rank)
        row['dominates_greedy'] = is_improvement(row, baseline)
        row['less_balanced_than_greedy'] = min(row['yes'], row['no']) < baseline_balance
        alternatives.append(row)
        if (plan.score.total, plan.score.height) < (best_average.score.total, best_average.score.height):
            best_average, best_average_rank = plan, rank
        if (plan.score.height, plan.score.total) < (best_maximum.score.height, best_maximum.score.total):
            best_maximum, best_maximum_rank = plan, rank
        if row['dominates_greedy'] and row['less_balanced_than_greedy']:
            if witness_row is None or (row['total'], row['height'], rank) < (witness_row['total'], witness_row['height'], witness_row['rank']):
                witness, witness_row = plan, row
        if rank % 25 == 0:
            search.write_json(directory/'progress.json', {'status': 'running', 'alternatives_completed': len(alternatives),
                              'elapsed_seconds': time.perf_counter()-started})
    rollout_seconds = time.perf_counter()-before
    groups = {}
    for i, card in enumerate(cards):
        signature = (card['cmc'], tuple(bool(q & (1<<i)) for q in masks))
        groups.setdefault(signature, []).append(card['name'])
    indistinguishable = sorted([{'records': len(names), 'names': sorted(set(names))}
                               for names in groups.values() if len(set(names)) > 1],
                              key=lambda g: (-g['records'], g['names']))
    local_model = {'cards': cards, 'questions': model['questions']}
    saved = {}
    for label, plan in [('greedy', greedy), ('best-average', best_average), ('best-maximum', best_maximum), ('witness', witness)]:
        if plan is None:
            continue
        tree = search.expand_name_fallbacks(solver.export(plan))[0]
        search.validate_tree(tree, len(cards))
        search.verify_routes(local_model, tree, all_masks)
        if score_complete_tree(tree)[1] != plan.score:
            raise AssertionError('Exported tree score changed')
        path = directory/f'{label}.json'
        search.write_json(path, tree)
        saved[label] = str(path.resolve())
    scope = 'Every distinct first-question split; complete greedy descendants and fixed name fallback.'
    if exact_limit:
        scope += f' Groups of at most {exact_limit} records use exact average-first Pareto solutions.'
    result = dict(region, status='complete', scope=scope, exact_leaf_records=exact_limit,
                  records=len(cards), mana_values=sorted({c['cmc'] for c in cards}),
                  original_static_questions=len(all_masks), distinct_static_partitions=len(kept),
                  alternatives_evaluated=len(alternatives), baseline_greedy=baseline,
                  best_average=plan_metrics(solver, best_average, best_average_rank),
                  best_maximum=plan_metrics(solver, best_maximum, best_maximum_rank),
                  strict_less_balanced_witness=witness_row,
                  alternatives_dominating_greedy=sum(r['dominates_greedy'] for r in alternatives),
                  indistinguishable_groups=indistinguishable,
                  native_matches_python_reference=bool(benchmark),
                  native_greedy_seconds=native_seconds, python_reference_seconds=reference_seconds,
                  rollout_seconds=rollout_seconds, elapsed_seconds=time.perf_counter()-started,
                  counts=dict(solver.counts), saved_trees=saved)
    if exact:
        result['exact_counts'] = dict(exact.counts)
        exact.close()
    search.write_json(directory/'alternatives.json', alternatives)
    search.write_json(directory/'result.json', result)
    search.write_json(directory/'progress.json', {'status': 'complete', 'alternatives_completed': len(alternatives)})
    solver.close()
    return result


def build_report(output, model, incumbent, results):
    full_records, full_height, full_total, full_names = measure_tree(incumbent)
    patched = copy.deepcopy(incumbent)
    patches = []
    for result in results:
        best = result['best_average']
        if best['total'] > result['published_total'] or best['height'] > result['published_height']:
            continue
        replacement = json.loads(Path(result['saved_trees']['best-average']).read_text())
        prefix = result['path']
        def rebase(node, depth):
            node['depth'] = depth
            if 'question' in node:
                rebase(node['yes'], depth+1); rebase(node['no'], depth+1)
        rebase(replacement, len(prefix))
        if not prefix:
            patched = replacement
        else:
            parent = node_at(patched, prefix[:-1])
            parent['yes' if prefix[-1] == 'Y' else 'no'] = replacement
        patches.append(prefix)
    search.validate_tree(patched, len(model['cards']))
    search.verify_routes(model, patched, [int(m, 16) for m in model['masks']])
    _, after_height, after_total, after_names = measure_tree(patched)
    search.write_json(output/'candidate-tree.json', patched)
    report = {'scope': 'One-question counterfactuals in disjoint selected regions. No global optimality claim.',
              'name_record_definition': 'Records that receive at least one name question; duplicate records of one name alone do not count.',
              'engine_sources': {name: search.sha(Path(__file__).with_name(name)) for name in
                                 ('counterfactual_search.py', 'native_rollout.py', 'native_split.cpp')},
              'model_fingerprint': model['fingerprint'], 'regions': results, 'patched_paths': patches,
              'whole_tree_before': {'height': full_height, 'total': full_total, 'average': full_total/full_records, 'name_records': full_names},
              'whole_tree_after': {'height': after_height, 'total': after_total, 'average': after_total/full_records, 'name_records': after_names},
              'all_card_routes_validated': len(model['cards'])}
    search.write_json(output/'report.json', report)
    lines = ['Counterfactual question experiments', '', report['scope'], '']
    for r in results:
        b, a = r['baseline_greedy'], r['best_average']
        lines += [f"Path {r['path']} | {r['records']} records | {r['alternatives_evaluated']} alternatives | {r['elapsed_seconds']:.3f}s",
                  f"Published subtree: average {r['published_total']/r['records']:.4f}, maximum {r['published_height']}",
                  f"Same-pool greedy: {b['question']} ({b['yes']}/{b['no']}); average {b['average']:.4f}, maximum {b['height']}, name records {b['name_records']}",
                  f"Best average: {a['question']} ({a['yes']}/{a['no']}); average {a['average']:.4f}, maximum {a['height']}, name records {a['name_records']}",
                  f"Strictly less balanced dominating witness: {bool(r['strict_less_balanced_witness'])}",
                  f"Exact completion threshold: {r['exact_leaf_records']} records (0 means pure greedy)", '']
    lines += ['Whole tree before: '+json.dumps(report['whole_tree_before']),
              'Whole tree after: '+json.dumps(report['whole_tree_after']),
              f"Validated all {len(model['cards']):,} card routes. Candidate is outside the published game bundle."]
    (output/'report.txt').write_text('\n'.join(lines)+'\n')
    return report


def build_viewer(output, model, incumbent, report):
    card_path = search.ROOT/'data/card-data.json'
    by_id = {c['oracle_id']: c for c in json.loads(card_path.read_text())}
    regions = []
    for result in report['regions']:
        path = result['path']
        source_ids = list(indices(int(result['mask'], 16)))
        cards = []
        for i in source_ids:
            card = by_id[model['cards'][i]['oracle_id']]
            faces = card.get('card_faces') or [card]
            cards.append({'name': card['name'], 'url': card.get('scryfall_uri', ''),
                          'faces': [{'name': f.get('name', card['name']), 'type': f.get('type_line', ''),
                                     'mana': f.get('mana_cost', ''), 'text': f.get('oracle_text', ''),
                                     'image': (f.get('image_uris') or card.get('image_uris') or {}).get('normal', '')}
                                    for f in faces]})
        ancestors, node = [], incumbent
        for depth, answer in enumerate(path):
            ancestors.append({'number': depth+1, 'question': node['question'], 'answer': answer})
            node = node['yes' if answer == 'Y' else 'no']
        alternatives = json.loads((output/('region-'+path)/'alternatives.json').read_text())
        regions.append({'result': result, 'ancestors': ancestors, 'cards': cards,
                        'alternatives': sorted(alternatives, key=lambda r: (r['total'], r['height'], r['rank']))})
    payload = {'report': report, 'regions': regions}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    template = Path(__file__).with_name('counterfactual_viewer.html').read_text()
    (output/'viewer.html').write_text(template.replace('__EXPERIMENT_DATA__', encoded))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', type=Path, default=search.ROOT.parent/'decision-tree-analysis/exhaustive-search')
    parser.add_argument('--output', type=Path, default=search.ROOT.parent/'decision-tree-analysis/counterfactual-search')
    parser.add_argument('--regions', type=int, default=5)
    parser.add_argument('--min-records', type=int, default=50)
    parser.add_argument('--max-records', type=int, default=300)
    parser.add_argument('--workers', type=int, default=5)
    parser.add_argument('--exact-leaf-records', type=int, default=0,
                        help='Optional exact average-first completion for small groups; default is pure greedy.')
    parser.add_argument('--paths', help='Optional comma-separated Y/N paths, overriding automatic selection.')
    args = parser.parse_args()
    if min(args.workers, args.regions, args.min_records) < 1 or args.max_records < args.min_records or not 0 <= args.exact_leaf_records <= 12:
        parser.error('Invalid region bounds or worker count')
    model = json.loads((args.checkpoint/'model.json').read_text())
    for path, expected in model['sources'].items():
        if search.sha(path) != expected:
            parser.error(f'Prepared source changed: {path}')
    incumbent = json.loads(Path(model['incumbent']['path']).read_text())
    rows = discover(model, incumbent, args.min_records, args.max_records)
    if args.paths:
        by_path = {r['path']: r for r in rows}
        try:
            selected = [by_path[p] for p in args.paths.split(',')]
        except KeyError as exc:
            parser.error(f'Path not inside selected size range: {exc}')
        if any(a['path'].startswith(b['path']) for i, a in enumerate(selected) for j, b in enumerate(selected) if i != j):
            parser.error('Selected paths must not overlap')
    else:
        selected = select_regions(rows, args.regions)
    if not selected:
        parser.error('No eligible regions')
    args.output.mkdir(parents=True, exist_ok=False)
    library = compile_native(args.output.parent/'native')
    search.write_json(args.output/'selection.json', {'regions': selected, 'ranking': 'Worst published maximum depth first; then name records, average depth, path.',
                      'minimum_records': args.min_records, 'maximum_records': args.max_records,
                      'native_source_sha256': search.sha(Path(__file__).with_name('native_split.cpp'))})
    first = run_region((str(args.checkpoint), str(args.output), str(library), selected[0], True, args.exact_leaf_records))
    print(f"Benchmark: {first['records']} cards, {first['alternatives_evaluated']} alternatives in {first['elapsed_seconds']:.3f}s; "
          f"native greedy {first['native_greedy_seconds']:.4f}s, Python reference {first['python_reference_seconds']:.4f}s. Trees identical.", flush=True)
    results = [first]
    report = build_report(args.output, model, incumbent, results)
    build_viewer(args.output, model, incumbent, report)
    tasks = [(str(args.checkpoint), str(args.output), str(library), region, True, args.exact_leaf_records) for region in selected[1:]]
    if tasks:
        with ProcessPoolExecutor(max_workers=min(args.workers, len(tasks)), mp_context=multiprocessing.get_context('spawn')) as pool:
            for result in pool.map(run_region, tasks):
                results.append(result)
                print(f"Completed {result['path']}: {result['records']} cards, {result['alternatives_evaluated']} alternatives in {result['elapsed_seconds']:.3f}s.", flush=True)
    report = build_report(args.output, model, incumbent, results)
    build_viewer(args.output, model, incumbent, report)
    print((args.output/'report.txt').read_text())


if __name__ == '__main__':
    main()
