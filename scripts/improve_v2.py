#!/usr/bin/env python3
"""Improve a saved V2 tree locally; never reads or writes search experiments.

Compare complete leaf-depth histograms, deepest first. Keep the incumbent on
ties. Small pools are searched exactly; larger pools use bounded lookahead.
"""
import argparse
from collections import Counter
import copy
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from generate_tree import (annotate_flavor, ROOT, build_question_masks, calculate_tree_metrics,
                           evaluate_name_test, expand_name_fallbacks,
                           load_semantic_questions, make_questions,
                           normal_deck_card_exclusion, validate_card_routes, validate_tree)
from question_combinations import ManaValueGroups, PropertyGroups, evaluate_card_test
from question_review import annotate_question_metadata


def indices(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def histogram(tree):
    """Relative depths weighted by records, including duplicate card names."""
    if 'question' not in tree:
        return (tree.get('record_count', 1),)
    a, b = histogram(tree['yes']), histogram(tree['no'])
    return (0,) + tuple((a[i] if i < len(a) else 0) +
                        (b[i] if i < len(b) else 0) for i in range(max(len(a), len(b))))


def score(tree):
    counts = histogram(tree)
    return len(counts) - 1, tuple(reversed(counts))


def set_depths(tree, depth=0):
    tree['depth'] = depth
    if 'question' in tree:
        set_depths(tree['yes'], depth + 1)
        set_depths(tree['no'], depth + 1)


class LocalOptimizer:
    def __init__(self, cards, questions, masks, *, width=6, lookahead=2, exact_limit=7,
                 property_combinations=False):
        self.cards, self.questions, self.masks = cards, questions, masks
        self.lookup = dict(zip((q for _, q in questions), masks))
        self.mana = ManaValueGroups(cards)
        self.properties = PropertyGroups(cards) if property_combinations else None
        self.width, self.lookahead, self.exact_limit = width, lookahead, exact_limit

    def yes_mask(self, node, mask):
        if node.get('phase') == 'name':
            return sum(1 << i for i in indices(mask)
                       if evaluate_name_test(self.cards[i]['name'], node['name_test']))
        if node.get('card_test'):
            return sum(1 << i for i in indices(mask)
                       if evaluate_card_test(self.cards[i], node['card_test']))
        return mask & self.lookup[node['question']]

    @lru_cache(maxsize=8192)
    def splits(self, mask):
        unique = {}
        for (_, text), bits in zip(self.questions, self.masks):
            yes = mask & bits
            if yes and yes != mask:
                unique.setdefault(min(yes, mask ^ yes), (yes, text, None))
        for yes, values, selected in self.mana.partitions(mask):
            key = min(yes, mask ^ yes)
            if key not in unique:
                text, test = self.mana.describe(values, selected)
                unique[key] = (yes, text, test)
        # Every possible partition already exists in many small pools. Avoid
        # spending time generating combinations that cannot add a new split.
        count = mask.bit_count()
        complete = count < 16 and len(unique) == (1 << (count - 1)) - 1
        if self.properties is not None and not complete:
            for yes, text, test in self.properties.candidates(mask):
                unique.setdefault(min(yes, mask ^ yes), (yes, text, test))
        return tuple(sorted(unique.values(), key=lambda row: -min(row[0].bit_count(), (mask ^ row[0]).bit_count())))

    def fallback(self, mask):
        return expand_name_fallbacks({'remainingPossibleCardNames':
                                     [self.cards[i]['name'] for i in indices(mask)], 'depth': 0})[0]

    @lru_cache(maxsize=16384)
    def solve(self, mask, levels):
        # The same named card may have multiple records; guessing it ends the route.
        names = {self.cards[i]['name'] for i in indices(mask)}
        if len(names) == 1:
            return {'card_name': next(iter(names)), 'record_count': mask.bit_count()}
        splits = self.splits(mask)
        if not splits:
            return self.fallback(mask)
        exact = mask.bit_count() <= self.exact_limit
        choices = splits if exact else splits[:self.width if levels else 1]
        best = None
        for yes, text, test in choices:
            candidate = {'question': text,
                         'yes': self.solve(yes, max(0, levels - 1)),
                         'no': self.solve(mask ^ yes, max(0, levels - 1))}
            if test:
                candidate['card_test'] = test
            if best is None or score(candidate) < score(best):
                best = candidate
        return best

    def improve(self, tree, *, max_pool=128, regions=40, passes=3):
        tree = copy.deepcopy(tree)
        accepted = []
        visited = set()
        full_mask = (1 << len(self.cards)) - 1
        for iteration in range(passes):
            targets = []
            def discover(node, mask, path):
                if 'question' not in node:
                    return
                # Disjoint boundary subtrees keep each replacement independent.
                if mask.bit_count() <= max_pool:
                    if (path, mask) not in visited:
                        targets.append((path, node, mask))
                    return
                yes = self.yes_mask(node, mask)
                discover(node['yes'], yes, path + 'Y')
                discover(node['no'], mask ^ yes, path + 'N')
            discover(tree, full_mask, '')
            targets.sort(key=lambda row: (len(row[0]) + score(row[1])[0], score(row[1])[1]), reverse=True)
            improvements = 0
            for path, incumbent, mask in targets[:regions]:
                visited.add((path, mask))
                replacement = self.solve(mask, self.lookahead)
                if score(replacement) < score(incumbent):
                    before, after = score(incumbent)[0], score(replacement)[0]
                    if path:
                        parent = tree
                        for answer in path[:-1]:
                            parent = parent['yes' if answer == 'Y' else 'no']
                        parent['yes' if path[-1] == 'Y' else 'no'] = copy.deepcopy(replacement)
                    else:
                        tree = copy.deepcopy(replacement)
                    accepted.append({'pass': iteration + 1, 'path': path, 'records': mask.bit_count(),
                                     'height_before': before, 'height_after': after})
                    improvements += 1
                    print(f'Accepted {path or "root"}: {mask.bit_count()} records, height {before} -> {after}', flush=True)
            print(f'Pass {iteration + 1}: {improvements} improvements in {min(len(targets), regions)} regions', flush=True)
            if not targets:
                break
        set_depths(tree)
        return tree, accepted


def semantic_summary(tree, cards, optimizer):
    stats = Counter()
    used = set()
    def walk(node, mask):
        if node.get('phase') == 'name':
            names = [cards[i]['name'] for i in indices(mask)]
            stats['semantic_fallback_leaves'] += 1
            stats['records_entering_name_phase'] += len(names)
            stats['distinct_names_entering_name_phase'] += len(set(names))
            def count_names(n):
                if 'question' in n:
                    stats['name_question_nodes'] += 1
                    count_names(n['yes']); count_names(n['no'])
            count_names(node)
            return {'remainingPossibleCardNames': names, 'depth': node['depth']}
        if 'question' not in node:
            return node
        used.add(node['question'])
        yes = optimizer.yes_mask(node, mask)
        return {**node, 'yes': walk(node['yes'], yes), 'no': walk(node['no'], mask ^ yes)}
    semantic = walk(tree, (1 << len(cards)) - 1)
    return calculate_tree_metrics(semantic), dict(stats), used


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT/'build/decision-tree-v2.json')
    parser.add_argument('--metrics-output', type=Path, default=ROOT/'build/build-metrics-v2.json')
    parser.add_argument('--width', type=int, default=6)
    parser.add_argument('--lookahead', type=int, default=2)
    parser.add_argument('--exact-limit', type=int, default=7)
    parser.add_argument('--max-pool', type=int, default=128)
    parser.add_argument('--regions', type=int, default=40)
    parser.add_argument('--passes', type=int, default=3)
    parser.add_argument('--property-combinations', action='store_true',
                        help='try bounded pool-specific keyword/type combinations')
    args = parser.parse_args()
    if min(args.width, args.max_pool, args.regions, args.passes) < 1 or min(args.lookahead, args.exact_limit) < 0:
        parser.error('Search limits must be positive (lookahead/exact-limit may be zero).')
    snapshot = max((ROOT/'data/snapshots').glob('oracle-tags-snapshot-*.json'))
    card_path = ROOT/'data/card-data.json'
    cards = [c for c in json.loads(card_path.read_text()) if normal_deck_card_exclusion(c) is None]
    semantic, provenance = load_semantic_questions(snapshot, ROOT/'config/semantic-questions.json')
    questions = make_questions(cards, semantic, version='v2')
    baseline = json.loads(args.baseline.read_text())
    validate_tree(baseline, len(cards))
    validate_card_routes(cards, baseline, questions)
    cache_path = ROOT/'build/local-improvement-masks.json'
    fingerprint = hashlib.sha256(card_path.read_bytes() + snapshot.read_bytes() +
                                 (ROOT/'config/semantic-questions.json').read_bytes() +
                                 (ROOT/'scripts/generate_tree.py').read_bytes() +
                                 (ROOT/'scripts/question_combinations.py').read_bytes()).hexdigest()
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    if cache.get('fingerprint') == fingerprint:
        masks = [int(m, 16) for m in cache['masks']]
    else:
        print(f'Compiling {len(questions)} question masks for {len(cards)} records...', flush=True)
        masks = build_question_masks(cards, questions)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({'fingerprint': fingerprint, 'masks': [hex(m) for m in masks]}))
    optimizer = LocalOptimizer(cards, questions, masks, width=args.width, lookahead=args.lookahead,
                               exact_limit=args.exact_limit, property_combinations=args.property_combinations)
    tree, accepted = optimizer.improve(baseline, max_pool=args.max_pool, regions=args.regions, passes=args.passes)
    if score(tree) > score(baseline):
        raise ValueError('Refusing a regression against the baseline')
    validate_tree(tree, len(cards))
    validate_card_routes(cards, tree, questions)
    metrics = calculate_tree_metrics(tree)
    phase, fallback, used = semantic_summary(tree, cards, optimizer)
    metrics.update(version='v2', card_data=card_path.name, included_records=len(cards),
                   excluded_records=len(json.loads(card_path.read_text()))-len(cards),
                   available_questions=len(questions), questions_used=len(used),
                   semantic_provenance=provenance, semantic_phase=phase, name_fallback=fallback,
                   mana_value_group_family={'values': [v for v, _ in optimizer.mana.bins],
                                            'distinct_partitions': (1 << (len(optimizer.mana.bins)-1))-1},
                   semantic_questions=[{'question': text, 'matching_included_records': bits.bit_count(),
                                        'used_in_tree': text in used}
                                       for (_, text), bits in zip(questions, masks) if text in {q for _, q in semantic}],
                   local_improvement={'baseline_sha256': hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
                                      'baseline_metrics': calculate_tree_metrics(baseline),
                                      'objective': 'leaf-depth histogram, deepest first',
                                      'width': args.width, 'lookahead': args.lookahead,
                                      'exact_limit': args.exact_limit, 'max_pool': args.max_pool,
                                      'regions': args.regions, 'passes': args.passes,
                                      'property_combinations': ({'atom_limit': optimizer.properties.atom_limit,
                                                                 'beam_width': optimizer.properties.beam_width,
                                                                 'max_terms': optimizer.properties.max_terms,
                                                                 **optimizer.properties.stats}
                                                                if optimizer.properties else None),
                                      'accepted': accepted})
    annotate_question_metadata(tree, json.loads((ROOT/'config/semantic-questions.json').read_text())['questions'])
    annotate_flavor(tree)
    for path, value in ((args.output, tree), (args.metrics_output, metrics)):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        formatting = {'indent': 2} if path == args.metrics_output else {'separators': (',', ':')}
        temporary.write_text(json.dumps(value, ensure_ascii=False, **formatting) + '\n')
        temporary.replace(path)
    print(f'Validated tree: maximum {metrics["maximum_depth"]}, average {metrics["average_depth"]}; {len(accepted)} replacements', flush=True)


if __name__ == '__main__':
    main()
