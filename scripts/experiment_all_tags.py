#!/usr/bin/env python3
"""Offline all-tag depth experiment. Does not modify packaged game assets.

Compare identical search policies with/without every snapshot tag, audit weak
published splits, and save route-validated candidate trees and honest bounds.
"""
import argparse
from collections import Counter, defaultdict
import copy
import hashlib
import json
from pathlib import Path
import time

from generate_tree import (ROOT, build_question_masks, expand_name_fallbacks,
                           load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_card_routes, validate_tree)
from improve_v2 import LocalOptimizer, histogram, indices, score, set_depths
from native_rollout import NativeRollout, compile_native


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def metrics(tree):
    hist = histogram(tree)
    total = sum(hist)
    names = Counter()
    distinct = set()
    def walk(node, entered=False):
        entered |= node.get('phase') == 'name'
        if 'question' in node:
            walk(node['yes'], entered); walk(node['no'], entered)
        else:
            distinct.add(node['card_name'])
            names['records_entering_name_phase'] += node.get('record_count', 1) if entered else 0
    walk(tree)
    return {'records': total, 'distinct_names': len(distinct), **names, 'maximum_questions': len(hist)-1,
            'average_questions': sum(i*n for i, n in enumerate(hist))/total,
            'records_over_20_questions': sum(hist[21:]),
            'depth_histogram': {str(i): n for i, n in enumerate(hist) if n}}


def metric_score(summary):
    height = summary['maximum_questions']
    return height, tuple(summary['depth_histogram'].get(str(d), 0) for d in range(height, -1, -1))


def paired_regions(output):
    control = json.loads((output/'current-regions.json').read_text())
    expanded = json.loads((output/'all_tags-regions.json').read_text())
    assert [r['path'] for r in control] == [r['path'] for r in expanded]
    rows = []
    for a, b in zip(control, expanded):
        ca = a['proposal'] if a['accepted'] else a['before']
        cb = b['proposal'] if b['accepted'] else b['before']
        rows.append({'path': a['path'], 'records': a['records'],
                     'current_questions_height': ca['maximum_questions'],
                     'all_tags_height': cb['maximum_questions'],
                     'current_questions_average': ca['average_questions'],
                     'all_tags_average': cb['average_questions'],
                     'tag_tree_has_better_histogram': metric_score(cb) < metric_score(ca)})
    rows.sort(key=lambda r: (r['all_tags_height']-r['current_questions_height'], -r['records']))
    return rows


def local_model(cards, questions, masks, mask):
    positions = list(indices(mask))
    # Remove constants and equivalent/inverse splits at the regional boundary.
    unique = {}
    for question, bits in zip(questions, masks):
        yes = bits & mask
        if yes and yes != mask:
            unique.setdefault(min(yes, mask ^ yes), (question, yes))
    local_questions, local_masks = [], []
    for question, bits in unique.values():
        local_questions.append(question)
        local_masks.append(sum(1 << j for j, i in enumerate(positions) if bits & (1 << i)))
    return [cards[i] for i in positions], local_questions, local_masks


def replace(tree, path, replacement):
    if not path:
        return copy.deepcopy(replacement)
    node = tree
    for answer in path[:-1]:
        node = node['yes' if answer == 'Y' else 'no']
    node['yes' if path[-1] == 'Y' else 'no'] = copy.deepcopy(replacement)
    return tree


def improve_regions(tree, cards, questions, masks, args, label):
    router = LocalOptimizer(cards, questions, masks)
    targets = []
    def visit(node, mask, path):
        if 'question' not in node:
            return
        if mask.bit_count() <= args.max_pool:
            targets.append((path, node, mask))
            return
        yes = router.yes_mask(node, mask)
        visit(node['yes'], yes, path+'Y'); visit(node['no'], mask ^ yes, path+'N')
    visit(tree, (1 << len(cards))-1, '')
    targets.sort(key=lambda r: (len(r[0])+score(r[1])[0], score(r[1])[1]), reverse=True)
    result, rows = copy.deepcopy(tree), []
    for j, (path, incumbent, mask) in enumerate(targets[:args.regions]):
        cc, qq, mm = local_model(cards, questions, masks, mask)
        optimizer = LocalOptimizer(cc, qq, mm, width=args.width,
                                   lookahead=args.lookahead, exact_limit=args.exact_limit)
        candidate = optimizer.solve((1 << len(cc))-1, args.lookahead)
        accepted = score(candidate) < score(incumbent)
        if accepted:
            result = replace(result, path, candidate)
        rows.append({'path': path, 'records': len(cc), 'accepted': accepted,
                     'before': metrics(incumbent), 'proposal': metrics(candidate),
                     'regional_static_partitions': len(mm)})
        if j % 20 == 0:
            print(f'{label}: region {j+1}/{min(len(targets), args.regions)}; '
                  f'{sum(r["accepted"] for r in rows)} accepted', flush=True)
        # Method caches are shared across instances: release old regional trees.
        optimizer.solve.cache_clear(); optimizer.splits.cache_clear()
    set_depths(result)
    return result, rows


def indistinguishable(cards, masks):
    signatures = [0] * len(cards)
    # Mana bins are represented by the static exact-mana-value questions, so
    # arbitrary mana unions cannot distinguish an identical static signature.
    for j, mask in enumerate(masks):
        bit = 1 << j
        for i in indices(mask):
            signatures[i] |= bit
    groups = defaultdict(list)
    for card, signature in zip(cards, signatures):
        groups[signature].append(card['name'])
    ambiguous = [names for names in groups.values() if len(set(names)) > 1]
    ambiguous.sort(key=lambda names: (-len(set(names)), names))
    return {'signature_classes': len(groups), 'indistinguishable_groups': len(ambiguous),
            'indistinguishable_records': sum(map(len, ambiguous)),
            'largest_indistinguishable_group': max((len(set(g)) for g in ambiguous), default=0),
            'groups': ambiguous}


def audit(tree, cards, questions, masks, tag_masks):
    router = LocalOptimizer(cards, questions, masks)
    weak, routes = [], []
    def visit(node, mask, path, ancestors):
        if 'question' not in node:
            routes.append({'card': node['card_name'], 'questions': len(path),
                           'records': mask.bit_count(), 'path': path})
            return len(path)
        yes = router.yes_mask(node, mask)
        count = mask.bit_count()
        height = max(visit(node['yes'], yes, path+'Y', ancestors+[(node['question'], 'yes')]),
                     visit(node['no'], mask ^ yes, path+'N', ancestors+[(node['question'], 'no')]))
        minority = min(yes.bit_count(), count-yes.bit_count())
        if minority * 10 < count * 3:
            choices = []
            for label, bits in tag_masks.items():
                matches = (bits & mask).bit_count()
                balance = min(matches, count-matches)
                if balance > minority:
                    choices.append((balance, label, matches))
            choices.sort(key=lambda row: (-row[0], row[1]))
            weak.append({'path': path, 'question_number': len(path)+1, 'question': node['question'],
                         'phase': node.get('phase', 'property'), 'records': count,
                         'published_yes': yes.bit_count(), 'published_no': count-yes.bit_count(),
                         'deepest_descendant_questions': height,
                         'ancestors': [{'question': q, 'answer': a} for q,a in ancestors],
                         'better_unused_tags': [{'tag': label, 'yes': matches, 'no': count-matches}
                                                for _, label, matches in choices[:8]],
                         'better_unused_tag_count': len(choices)})
        return height
    visit(tree, (1 << len(cards))-1, '', [])
    weak.sort(key=lambda r: (-r['deepest_descendant_questions'], -r['records'], r['path']))
    routes.sort(key=lambda r: (-r['questions'], r['card']))
    return {'weak_split_rule': 'smaller side strictly below 30% of Oracle records',
            'weak_nodes': len(weak), 'weak_nodes_with_better_unused_tag': sum(bool(r['better_unused_tags']) for r in weak),
            'weak_splits': weak, 'deepest_routes': routes[:100]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--regions', type=int, default=120)
    parser.add_argument('--max-pool', type=int, default=128)
    parser.add_argument('--width', type=int, default=6)
    parser.add_argument('--lookahead', type=int, default=2)
    parser.add_argument('--exact-limit', type=int, default=8)
    parser.add_argument('--mask-cache', type=Path, default=ROOT/'build/local-improvement-masks.json')
    parser.add_argument('--refine-baseline', type=Path,
                        help='only refine this all-tag candidate instead of repeating the paired experiment')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    card_path = ROOT/'data/card-data.json'
    snapshot = max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config = ROOT/'config/semantic-questions.json'
    baseline_path = ROOT/'decision-tree-v2.json'
    cards = [c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    semantic, _ = load_semantic_questions(snapshot, config)
    questions = make_questions(cards, semantic, version='v2')
    fingerprint = hashlib.sha256(card_path.read_bytes()+snapshot.read_bytes()+config.read_bytes()+
                                (ROOT/'scripts/generate_tree.py').read_bytes()+
                                (ROOT/'scripts/question_combinations.py').read_bytes()).hexdigest()
    cache_path = args.mask_cache
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    print(f'Preparing {len(questions)} question masks ({"cached" if cache.get("fingerprint") == fingerprint else "recomputing"})', flush=True)
    masks = ([int(m, 16) for m in cache['masks']] if cache.get('fingerprint') == fingerprint
             else build_question_masks(cards, questions))
    assert len(masks) == len(questions)
    write(args.output/'current-masks.json', {'fingerprint': fingerprint, 'masks': [hex(m) for m in masks]})
    baseline = json.loads(baseline_path.read_text())
    configured = {q['tag'] for q in json.loads(config.read_text())['questions']}
    tags = defaultdict(set)
    for row in json.loads(snapshot.read_text())['data']:
        tags[row['label']].update(row['oracle_ids'])
    positions = {card['oracle_id']: i for i, card in enumerate(cards)}
    tag_masks = {tag: sum(1 << positions[oid] for oid in ids if oid in positions)
                 for tag, ids in sorted(tags.items()) if tag not in configured}
    extra = [(lambda card, ids=tags[tag]: card['oracle_id'] in ids, f'[Oracle tag] {tag}')
             for tag in tag_masks]
    expanded_questions, expanded_masks = questions+extra, masks+list(tag_masks.values())
    print(f'{len(cards)} records; {len(questions)} current questions; '
          f'{len(tag_masks)} unused tags; {len(tags)} total tags', flush=True)
    if args.refine_baseline:
        baseline = json.loads(args.refine_baseline.read_text())
        validate_tree(baseline, len(cards)); validate_card_routes(cards, baseline, expanded_questions)
        result, rows = improve_regions(baseline, cards, expanded_questions, expanded_masks, args, 'refinement')
        validate_tree(result, len(cards)); validate_card_routes(cards, result, expanded_questions)
        write(args.output/'candidate-tree.json', result)
        write(args.output/'regions.json', rows)
        write(args.output/'report.json', {
            'mode': 'bounded all-tag refinement', 'before': metrics(baseline), 'after': metrics(result),
            'settings': {k: str(v) if isinstance(v, Path) else v for k,v in vars(args).items()},
            'baseline_sha256': hashlib.sha256(args.refine_baseline.read_bytes()).hexdigest(),
            'question_input_fingerprint': fingerprint,
            'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'candidate_sha256': hashlib.sha256((args.output/'candidate-tree.json').read_bytes()).hexdigest(),
            'all_record_routes_correct': True, 'records_checked': len(cards),
            'global_optimality_proven': False, 'elapsed_seconds': time.monotonic()-started})
        print(f'Refinement: {metrics(baseline)} -> {metrics(result)}', flush=True)
        return
    write(args.output/'weak-splits.json', audit(baseline, cards, questions, masks, tag_masks))
    print('Weak split audit saved', flush=True)
    ident = {}
    for label, mm in [('current', masks), ('all_tags', expanded_masks)]:
        ident[label] = indistinguishable(cards, mm)
        write(args.output/f'{label}-indistinguishable.json', ident[label])
        print(f'{label}: {ident[label]["indistinguishable_records"]} inseparable records', flush=True)
    library = compile_native(args.output/'native')
    results = {'published': metrics(baseline)}
    trees = {'published': baseline}
    validations = {}
    for label, qq, mm in [('current', questions, masks), ('all_tags', expanded_questions, expanded_masks)]:
        fallback = lambda names: expand_name_fallbacks({'remainingPossibleCardNames': names, 'depth': 0})[0]
        solver = NativeRollout(cards, [q for _, q in qq], mm, fallback, library=library, cache_entries=40000)
        plan = solver.greedy((1 << len(cards))-1)
        fresh = expand_name_fallbacks(solver.export(plan))[0]
        set_depths(fresh)
        trees[f'{label}_fresh_greedy'] = fresh
        print(f'{label} fresh: {metrics(fresh)}', flush=True)
        # Paired local experiments start from exactly the same published tree.
        local, changes = improve_regions(baseline, cards, qq, mm, args, label)
        trees[f'{label}_local'] = local
        write(args.output/f'{label}-regions.json', changes)
        for name in (f'{label}_fresh_greedy', f'{label}_local'):
            tree = trees[name]
            validate_tree(tree, len(cards)); validate_card_routes(cards, tree, qq)
            validations[name] = {'all_record_routes_correct': True, 'records_checked': len(cards)}
            results[name] = metrics(tree)
            write(args.output/f'{name}-tree.json', tree)
        write(args.output/'progress.json', results)
    # Refine all regions of the fresh all-tag tree as an additional feasible bound.
    best, changes = improve_regions(trees['all_tags_fresh_greedy'], cards, expanded_questions,
                                    expanded_masks, args, 'all_tags_fresh_refined')
    validate_tree(best, len(cards)); validate_card_routes(cards, best, expanded_questions)
    trees['all_tags_fresh_refined'] = best
    results['all_tags_fresh_refined'] = metrics(best)
    validations['all_tags_fresh_refined'] = {'all_record_routes_correct': True, 'records_checked': len(cards)}
    write(args.output/'all_tags_fresh_refined-tree.json', best)
    write(args.output/'all_tags_fresh_refined-regions.json', changes)
    best_label = min((k for k in trees if k.startswith('all_tags')), key=lambda k: score(trees[k]))
    used = Counter()
    def count_used(node, mask):
        if 'question' not in node:
            return
        if node['question'].startswith('[Oracle tag] '):
            used[node['question'][13:]] += mask.bit_count()
        yes = router.yes_mask(node, mask)
        count_used(node['yes'], yes); count_used(node['no'], mask ^ yes)
    router = LocalOptimizer(cards, expanded_questions, expanded_masks)
    count_used(trees[best_label], (1 << len(cards))-1)
    distinct_names = len({c['name'] for c in cards})
    report = {'inputs': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in [card_path, snapshot, config, baseline_path, Path(__file__),
                                    ROOT/'scripts/generate_tree.py', ROOT/'scripts/improve_v2.py',
                                    ROOT/'scripts/native_rollout.py', ROOT/'scripts/tree_search.py',
                                    ROOT/'scripts/question_combinations.py', ROOT/'scripts/native_split.cpp']},
              'settings': {k: str(v) if isinstance(v, Path) else v for k,v in vars(args).items()},
              'current_questions': len(questions), 'total_tag_labels': len(tags),
              'configured_tags': len(configured), 'unused_tags_added': len(tag_masks),
              'unused_tags_matching_included_records': sum(bool(m) for m in tag_masks.values()),
              'results': results, 'best_candidate': best_label,
              'bounds': {'unrestricted_binary_lower_bound_questions': (distinct_names-1).bit_length(),
                         'feasible_upper_bound_questions': results[best_label]['maximum_questions'],
                         'global_optimality_proven': False},
              'indistinguishable': {k: {a:b for a,b in v.items() if a!='groups'} for k,v in ident.items()},
              'paired_regions': paired_regions(args.output),
              'new_tags_used_by_record_exposures': used.most_common(), 'validation': validations,
              'elapsed_seconds': time.monotonic()-started,
              'scope': 'Single existing questions, all single tags, all mana-value unions. No arbitrary tag unions. '
                       'Same deterministic name fallback only after property splits run out. '
                       'Bounded regional lookahead; exhaustive histogram optimization only at/below exact-limit. '
                       'All depths exclude the final card guess; add one for UI counts. '
                       'Missing tag assignment is treated as no. Snapshot labels are experimental predicates, not verified wording.'}
    write(args.output/'report.json', report)
    lines = ['ALL-TAG TREE DEPTH EXPERIMENT', '', report['scope'], '',
             'Candidate | max questions | average questions | records >20 | name-phase records']
    for k, m in results.items():
        lines.append(f'{k} | {m["maximum_questions"]} | {m["average_questions"]:.4f} | '
                     f'{m["records_over_20_questions"]} | {m["records_entering_name_phase"]}')
    lines += ['', f'Best candidate: {best_label}', f'Bounds: {report["bounds"]}', '',
              'Unused tags used in best candidate (record exposures, can overlap):']
    lines += [f'{tag}: {n}' for tag,n in used.most_common(40)]
    (args.output/'report.txt').write_text('\n'.join(lines)+'\n')
    print('\n'.join(lines), flush=True)


if __name__ == '__main__':
    main()
