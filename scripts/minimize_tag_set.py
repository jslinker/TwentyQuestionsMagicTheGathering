#!/usr/bin/env python3
"""Find small sufficient tag sets from measured regional tree completions.

All snapshot tags compete. Exact set cover minimizes the number of labels for
the measured single-tag completion menu, not over every possible global tree.
"""
import argparse
from collections import Counter, defaultdict
import copy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import time

from experiment_all_tags import local_model, metrics, replace, write
from generate_tree import (ROOT, expand_name_fallbacks, load_semantic_questions,
                           make_questions, normal_deck_card_exclusion,
                           validate_card_routes, validate_tree)
from improve_v2 import LocalOptimizer, histogram, indices, score, set_depths
from native_rollout import NativeRollout, compile_native
from question_combinations import evaluate_card_test

PREFIX = '[Oracle tag] '


def minimum_cover(coverage, universe):
    """Exact cardinality cover; same-coverage aliases keep the first label."""
    by_mask = {}
    for label, mask in sorted(coverage.items()):
        mask &= universe
        if mask:
            by_mask.setdefault(mask, label)
    # A strict superset costs the same one label. This is safe for cardinality,
    # but not a claim to optimize secondary depth scores across minimum covers.
    options = [(mask, label) for mask, label in by_mask.items()
               if not any(mask != other and mask & other == mask for other in by_mask)]
    by_bit = defaultdict(list)
    for mask, label in options:
        for i in indices(mask):
            by_bit[1 << i].append((mask, label))
    states = 0
    @lru_cache(None)
    def solve(left):
        nonlocal states
        states += 1
        if not left:
            return ()
        bit = min((1 << i for i in indices(left)), key=lambda b: len(by_bit[b]))
        choices = sorted(by_bit[bit], key=lambda row: (-(row[0]&left).bit_count(), row[1]))
        best = None
        for mask, label in choices:
            remainder = left & ~mask
            if best is not None:
                largest = max(((m & remainder).bit_count() for m, _ in options), default=0)
                lower = (remainder.bit_count()+largest-1)//largest if largest else int(bool(remainder))*10**9
                if 1+lower >= len(best):
                    continue
            rest = solve(remainder)
            if rest is not None:
                candidate = (label,)+rest
                if best is None or len(candidate) < len(best):
                    best = candidate
        return best
    result = solve(universe)
    return result, {'states': states, 'distinct_nondominated_coverage_masks': len(options)}


def relabel_single(tree, old, new, invert=False):
    tree = copy.deepcopy(tree)
    def visit(node):
        if 'question' not in node:
            return
        if node['question'] == PREFIX+old:
            node['question'] = PREFIX+new
            if invert:
                node['yes'], node['no'] = node['no'], node['yes']
        visit(node['yes']); visit(node['no'])
    visit(tree)
    return tree


def used_tags(tree):
    if 'question' not in tree:
        return set()
    own = {tree['question'][len(PREFIX):]} if tree['question'].startswith(PREFIX) else set()
    return own | used_tags(tree['yes']) | used_tags(tree['no'])


def minimum_union_cover(groups, seconds=45, max_states=200000):
    """Branch-and-bound minimum union of one sufficient option per region."""
    groups = [tuple(o for o in set(g) if not any(p < o for p in set(g))) for g in groups]
    if any(not g for g in groups):
        return None, {'complete': True, 'states': 0}
    groups = [g for g in groups if frozenset() not in g]
    selected = frozenset()
    while any(not any(o <= selected for o in g) for g in groups):
        unsatisfied = [g for g in groups if not any(o <= selected for o in g)]
        choices = {o | selected for g in unsatisfied for o in g}
        selected = min(choices, key=lambda s: (
            -sum(any(o <= s for o in g) for g in unsatisfied)/max(1,len(s-selected)), len(s), tuple(sorted(s))))
    best = selected
    started = time.monotonic()
    seen, states, complete = set(), 0, True
    def visit(chosen):
        nonlocal best, states, complete
        if chosen in seen or len(chosen) >= len(best):
            return
        states += 1
        if states > max_states or time.monotonic()-started > seconds:
            complete = False
            return
        seen.add(chosen)
        remaining = [g for g in groups if not any(o <= chosen for o in g)]
        if not remaining:
            best = chosen
            return
        lower = max(min(len(o-chosen) for o in g) for g in remaining)
        if len(chosen)+lower >= len(best):
            return
        group = min(remaining, key=lambda g:(len(g), -min(len(o-chosen) for o in g)))
        for option in sorted(group, key=lambda o:(len(o-chosen),
                -sum(any(p <= (chosen|o) for p in g) for g in remaining), tuple(sorted(o)))):
            visit(chosen | option)
            if not complete:
                return
    visit(frozenset())
    return tuple(sorted(best)), {'complete': complete, 'states': states, 'elapsed_seconds': time.monotonic()-started}


def attach_tests(tree, tests):
    if 'question' in tree:
        if tree['question'] in tests:
            tree['card_test'] = tests[tree['question']]
        attach_tests(tree['yes'], tests); attach_tests(tree['no'], tests)
    return tree


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mask-cache', type=Path, required=True)
    parser.add_argument('--max-pool', type=int, default=128)
    parser.add_argument('--audit-depth', type=int, default=20)
    parser.add_argument('--target-depth', type=int, default=22)
    parser.add_argument('--forward-limit', type=int, default=16)
    parser.add_argument('--prune-seed', type=Path,
                        help='regional all-tag tree with the same published outer branches')
    parser.add_argument('--prune-orders', type=int, default=3)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    card_path = ROOT/'data/card-data.json'
    snapshot = max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    config_path = ROOT/'config/semantic-questions.json'
    baseline_path = ROOT/'decision-tree-v2.json'
    cards = [c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    semantic, _ = load_semantic_questions(snapshot, config_path)
    questions = make_questions(cards, semantic, version='v2')
    fingerprint = hashlib.sha256(card_path.read_bytes()+snapshot.read_bytes()+config_path.read_bytes()+
                                (ROOT/'scripts/generate_tree.py').read_bytes()+
                                (ROOT/'scripts/question_combinations.py').read_bytes()).hexdigest()
    cache = json.loads(args.mask_cache.read_text())
    if cache['fingerprint'] != fingerprint:
        raise ValueError('Question mask cache does not match current inputs')
    masks = [int(m, 16) for m in cache['masks']]
    assert len(masks) == len(questions)
    baseline = json.loads(baseline_path.read_text())
    seed_tree = json.loads(args.prune_seed.read_text()) if args.prune_seed else None
    validate_tree(baseline, len(cards)); validate_card_routes(cards, baseline, questions)
    tags = defaultdict(set)
    for row in json.loads(snapshot.read_text())['data']:
        tags[row['label']].update(row['oracle_ids'])
    configured = {row['tag'] for row in json.loads(config_path.read_text())['questions']}
    positions = {c['oracle_id']: i for i,c in enumerate(cards)}
    tag_masks = {tag: sum(1 << positions[oid] for oid in ids if oid in positions)
                 for tag,ids in sorted(tags.items()) if tag not in configured}
    reference = ROOT.parent/'decision-tree-analysis/all-tags-experiment/combined-report.json'
    preference = dict(json.loads(reference.read_text())['new_tags_by_record_exposures']) if reference.exists() else {}
    library = compile_native(args.output/'native')
    router = LocalOptimizer(cards, questions, masks)
    regions = []
    def discover(node, mask, path):
        if 'question' not in node:
            return
        if mask.bit_count() <= args.max_pool:
            if len(path)+score(node)[0] > args.audit_depth:
                regions.append((path, mask, node))
            return
        yes = router.yes_mask(node, mask)
        discover(node['yes'], yes, path+'Y'); discover(node['no'], mask ^ yes, path+'N')
    discover(baseline, (1 << len(cards))-1, '')
    regions.sort(key=lambda r: (-len(r[0])-score(r[2])[0], r[0]))
    print(f'{len(regions)} disjoint regions; {len(tag_masks)} unused labels; all single tags will compete', flush=True)
    menus, summaries = [], []
    single_trials = 0
    for ri, (path, mask, incumbent) in enumerate(regions):
        cc, qq, mm = local_model(cards, questions, masks, mask)
        full = (1 << len(cc))-1
        tests = {}
        def saved_tests(node):
            if 'question' not in node:
                return
            if node.get('card_test'):
                tests[node['question']] = node['card_test']
            saved_tests(node['yes']); saved_tests(node['no'])
        saved_tests(incumbent)
        known = {min(m, full ^ m) for m in mm}
        for text, test in tests.items():
            bits = sum(1 << i for i,c in enumerate(cc) if evaluate_card_test(c, test))
            if bits and bits != full and min(bits, full ^ bits) not in known:
                qq.append((lambda c, test=test: evaluate_card_test(c, test), text)); mm.append(bits)
                known.add(min(bits, full ^ bits))
        fallback = lambda names: expand_name_fallbacks({'remainingPossibleCardNames': names, 'depth': 0})[0]
        def rollout(qs, ms):
            solver = NativeRollout(cc, [q for _,q in qs], ms, fallback, library=library, cache_entries=2048)
            plan = solver.greedy(full)
            tree = attach_tests(expand_name_fallbacks(solver.export(plan))[0], tests)
            solver.close()
            return tree
        zero = min((incumbent, rollout(qq, mm)), key=score)
        optimizer = LocalOptimizer(cc, qq, mm, width=6, lookahead=2, exact_limit=8)
        proposal = optimizer.solve(full, 2)
        zero = copy.deepcopy(min((zero, attach_tests(proposal, tests)), key=score))
        optimizer.solve.cache_clear(); optimizer.splits.cache_clear()
        menu = [{'tags': frozenset(), 'aliases': (), 'tree': zero, 'score': score(zero)}]
        pattern_aliases = defaultdict(list)
        pattern_bits = {}
        for label, bits in tag_masks.items():
            local = sum(1 << j for j,c in enumerate(cc) if bits & (1 << positions[c['oracle_id']]))
            key = min(local, full ^ local)
            if not local or local == full or key in known:
                continue
            pattern_aliases[key].append((label, local))
            pattern_bits.setdefault(key, local)
        patterns = sorted(pattern_aliases, key=lambda k: pattern_aliases[k][0][0])
        for key in patterns:
            aliases = pattern_aliases[key]
            label, bits = aliases[0]
            predicate = lambda c, ids=tags[label]: c['oracle_id'] in ids
            tree = rollout(qq+[(predicate, PREFIX+label)], mm+[bits])
            single_trials += 1
            if score(tree) < score(zero):
                menu.append({'tags': frozenset([label]), 'aliases': tuple(aliases),
                             'representative': label, 'bits': bits, 'tree': tree, 'score': score(tree)})
        if seed_tree is not None:
            seed = seed_tree
            for answer in path:
                seed = seed['yes' if answer == 'Y' else 'no']
            # A regional alias may be cheaper globally because it is shared.
            for label in sorted(used_tags(seed)):
                bits = sum(1 << j for j,c in enumerate(cc)
                           if c['oracle_id'] in tags[label])
                aliases = pattern_aliases.get(min(bits, full ^ bits), ())
                if aliases:
                    new, new_bits = min(aliases, key=lambda row:(-preference.get(row[0],0), row[0]))
                    seed = relabel_single(seed, label, new, bits != new_bits)
            seeds = [seed]
            cache = {}
            def solve_subset(allowed, bound):
                key = frozenset(allowed), bound
                if key in cache:
                    return cache[key]
                extra_q, extra_m = [], []
                for label in sorted(allowed):
                    bits = sum(1 << j for j,c in enumerate(cc) if c['oracle_id'] in tags[label])
                    extra_q.append((lambda c, ids=tags[label]: c['oracle_id'] in ids, PREFIX+label))
                    extra_m.append(bits)
                candidate = rollout(qq+extra_q, mm+extra_m)
                if score(candidate)[0] > bound:
                    opt = LocalOptimizer(cc, qq+extra_q, mm+extra_m, width=6, lookahead=2, exact_limit=8)
                    candidate = min((candidate, attach_tests(opt.solve(full,2), tests)), key=score)
                    opt.solve.cache_clear(); opt.splits.cache_clear()
                cache[key] = candidate
                return candidate
            for absolute_bound in [args.target_depth, args.target_depth-1, args.audit_depth]:
                bound = absolute_bound-len(path)
                if score(seed)[0] > bound:
                    continue
                for order in range(args.prune_orders):
                    candidate = copy.deepcopy(seed)
                    attempted = set()
                    while True:
                        remaining = used_tags(candidate)-attempted
                        if not remaining:
                            break
                        def priority(label):
                            if order % 3 == 0:
                                return preference.get(label,0), label
                            if order % 3 == 1:
                                return -preference.get(label,0), label
                            return 0, label
                        label = min(remaining, key=priority)
                        attempted.add(label)
                        trial = solve_subset(used_tags(candidate)-{label}, bound)
                        if score(trial)[0] <= bound:
                            candidate = trial
                    seeds.append(candidate)
            unique_sets = {}
            for candidate in seeds:
                required = frozenset(used_tags(candidate))
                if required not in unique_sets or score(candidate) < score(unique_sets[required]):
                    unique_sets[required] = candidate
            for required, candidate in unique_sets.items():
                menu.append({'tags': required, 'aliases': (), 'tree': candidate, 'score': score(candidate)})
        menus.append(menu)
        summaries.append({'path': path, 'records': len(cc), 'published_height': score(incumbent)[0],
                          'zero_tag_height': score(zero)[0], 'distinct_novel_tag_partitions': len(patterns),
                          'improving_completion_options': len(menu)-1})
        print(f'Region {ri+1}/{len(regions)} {path}: {len(patterns)} distinct tag trials, '
              f'{len(menu)-1} improving; zero-tag height {score(zero)[0]}', flush=True)
        # Small checkpoint summaries are reviewable while the experiment runs.
        write(args.output/'progress.json', summaries)

    # All options are complete measured trees. Multi-region reuse costs one label.
    published_hist = Counter({i:n for i,n in enumerate(histogram(baseline))})
    fixed_hist = published_hist.copy()
    for (path, _, old) in regions:
        for d, n in enumerate(histogram(old)):
            fixed_hist[len(path)+d] -= n
    def eligible(option, selected):
        return (any(label in selected for label,_ in option['aliases']) if option['aliases']
                else option['tags'] <= selected)
    def evaluate(selected):
        hist = fixed_hist.copy()
        choices = []
        for (path, _, _), menu in zip(regions, menus):
            best = min((o for o in menu if eligible(o, selected)), key=lambda o:o['score'])
            choices.append(best)
            for d, n in enumerate(best['hist']):
                hist[len(path)+d] += n
        height = max(d for d,n in hist.items() if n)
        return (height, tuple(hist[d] for d in range(height,-1,-1))), choices
    all_labels = set(tag_masks)
    def compose(selected):
        _, choices = evaluate(selected)
        tree = copy.deepcopy(baseline)
        for (path, _, _), option in zip(regions, choices):
            replacement = option['tree']
            if option['tags'] and option['aliases']:
                label, bits = next((label,bits) for label,bits in option['aliases'] if label in selected)
                replacement = relabel_single(replacement, option['representative'], label, bits != option['bits'])
            tree = replace(tree, path, replacement)
        set_depths(tree)
        return tree
    for menu in menus:
        for option in menu:
            option['hist'] = histogram(option['tree'])
    zero_tree = compose(set())
    zero_metrics = metrics(zero_tree)
    coverage = defaultdict(int)
    universe = 0
    for ri, ((path, _, _), menu) in enumerate(zip(regions, menus)):
        if len(path)+menu[0]['score'][0] <= args.target_depth:
            continue
        universe |= 1 << ri
        for option in menu[1:]:
            if len(path)+option['score'][0] <= args.target_depth:
                for label,_ in option['aliases']:
                    coverage[label] |= 1 << ri
    selected, cover_stats = minimum_cover(coverage, universe)
    if seed_tree is not None:
        groups = []
        for (path,_,_), menu in zip(regions,menus):
            sufficient = []
            for option in menu:
                if len(path)+option['score'][0] > args.target_depth:
                    continue
                sufficient.extend([frozenset([label]) for label,_ in option['aliases']]
                                  if option['aliases'] else [option['tags']])
            groups.append(sufficient)
        selected, cover_stats = minimum_union_cover(groups)
    print(f'Exact menu cover for depth {args.target_depth}: {selected}; {cover_stats}', flush=True)
    outputs = []
    def save(label, chosen):
        tree = compose(set(chosen))
        qq = questions+[(lambda c, ids=tags[tag]: c['oracle_id'] in ids, PREFIX+tag) for tag in sorted(chosen)]
        validate_tree(tree, len(cards)); validate_card_routes(cards, tree, qq)
        write(args.output/f'{label}-tree.json', tree)
        actual = used_tags(tree)
        row = {'label': label, 'tag_count': len(actual), 'tags': sorted(actual), 'metrics': metrics(tree),
               'all_record_routes_correct': True, 'records_checked': len(cards)}
        outputs.append(row)
        print(f'{label}: {row}', flush=True)
        return row
    save('zero-tags', set())
    if selected is not None:
        save('minimum-target-set', selected)
    # A measured budget curve, choosing the best next global depth histogram.
    chosen = set()
    forward_rows = []
    relevant = {label for menu in menus for o in menu[1:]
                for label in ([a for a,_ in o['aliases']] if o['aliases'] else o['tags'])}
    # Globally equivalent columns can keep one representative, reducing scans.
    signatures = defaultdict(list)
    for label in relevant:
        signature = tuple(next((j for j,o in enumerate(menu) if any(label==a for a,_ in o.get('aliases', ()))), 0)
                          for menu in menus)
        signatures[signature].append(label)
    if seed_tree is None:
        relevant = {min(labels) for labels in signatures.values()}
    for step in range(args.forward_limit):
        incumbent_score = evaluate(chosen)[0]
        label = min(relevant-chosen, key=lambda t:(evaluate(chosen|{t})[0],t), default=None)
        if label is None or evaluate(chosen|{label})[0] >= incumbent_score:
            break
        chosen.add(label)
        row = save(f'budget-{len(chosen):02d}', chosen)
        forward_rows.append(row)
    if selected is not None:
        # Improve the small sufficient set without requiring the broad 435 tags.
        chosen = set(selected)
        for step in range(min(8, args.forward_limit)):
            incumbent_score = evaluate(chosen)[0]
            label = min(relevant-chosen, key=lambda t:(evaluate(chosen|{t})[0],t), default=None)
            if label is None or evaluate(chosen|{label})[0] >= incumbent_score:
                break
            chosen.add(label)
            save(f'target-plus-{step+1:02d}', chosen)
    # Record all measured singleton effects without bloating the report with trees.
    write(args.output/'single-tag-menu.json', [
        {'region': summary, 'options': [{'tags': sorted(o['tags']),
                                       'equivalent_labels': [a for a,_ in o['aliases']],
                                       'relative_metrics': metrics(o['tree'])} for o in menu]}
        for summary,menu in zip(summaries,menus)])
    write(args.output/'completion-certificates.json', [
        {'path': summary['path'], 'options': [
            {'tags': sorted(o['tags']), 'aliases': [[label,hex(bits)] for label,bits in o['aliases']],
             'representative': o.get('representative'),
             'bits': hex(o['bits']) if 'bits' in o else None, 'tree': o['tree']}
            for o in menu]} for summary,menu in zip(summaries,menus)])
    report = {'scope': 'Published outer branches fixed; disjoint boundary pools up to max-pool. '
                       'All unused tags tested as single-tag greedy completions with current questions, '
                       'all mana-value unions and saved regional composite tests. Incumbents retained. '
                       'Zero-tag controls also use six-candidate/two-level lookahead and exact pools <=8. '
                       'When supplied, a regional all-tag seed supplies multi-tag alternatives, '
                       'pruned in multiple orders and at multiple depth caps. '
                       'Minimum cover is exact only when the recorded completion flag is true; '
                       'multi-tag interactions and globally reordered trees are not exhausted.',
              'settings': {k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()},
              'inputs': {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in [card_path,snapshot,config_path,baseline_path,Path(__file__),
                                   ROOT/'scripts/native_rollout.py',ROOT/'scripts/native_split.cpp',
                                   ROOT/'scripts/improve_v2.py',ROOT/'scripts/tree_search.py']},
              'question_input_fingerprint': fingerprint,
              'all_unused_tag_labels_considered': len(tag_masks), 'distinct_single_tag_trials': single_trials,
              'published': metrics(baseline), 'zero_tag_control': zero_metrics,
              'regions': summaries, 'target_depth': args.target_depth,
              'minimum_target_tag_set': list(selected) if selected is not None else None,
              'minimum_cover_stats': cover_stats,
              'cardinality_optimal_in_measured_menu': selected is not None and cover_stats.get('complete',True),
              'global_minimum_tag_set_proven': False,
              'candidates': outputs, 'elapsed_seconds': time.monotonic()-started}
    write(args.output/'report.json', report)
    lines = ['SMALL SUFFICIENT TAG SET EXPERIMENT', '', report['scope'], '',
             'Candidate | tags | max questions | average | records over 20']
    for row in outputs:
        m = row['metrics']
        lines.append(f'{row["label"]} | {row["tag_count"]} | {m["maximum_questions"]} | '
                     f'{m["average_questions"]:.4f} | {m["records_over_20_questions"]}')
    lines += ['', 'Minimum measured target set: '+str(selected),
              'All depths exclude final guess. Every saved candidate checked against every record.',
              'This does not prove the globally smallest tag set over all possible tree constructions.']
    (args.output/'report.txt').write_text('\n'.join(lines)+'\n')
    print('\n'.join(lines), flush=True)


if __name__ == '__main__':
    main()
