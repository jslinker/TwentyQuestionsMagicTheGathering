#!/usr/bin/env python3
"""Profile the exact search on prepared roots, without changing its proof run.

The time/state limits apply only to this diagnostic replay. No partial result
is recorded in the exhaustive checkpoint. Uses only the Python standard library.
"""
import argparse
from collections import Counter, OrderedDict
from concurrent.futures import ProcessPoolExecutor
import cProfile
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import pstats
import re
import signal
import sys
import time

import exhaustive_search as search


class ProfileWindowComplete(Exception):
    pass


def size_band(mask):
    size = mask.bit_count()
    power = (max(1, size)-1).bit_length()
    return str(size) if size <= 2 else f'{(1 << (power-1))+1}-{1 << power}'


class MeteredLRU(OrderedDict):
    """Observe existing cache operations; retain the original eviction policy."""
    def __init__(self):
        super().__init__()
        self.metrics = Counter()
        self.by_size = {}
        self.stop_requested = False

    def __contains__(self, key):
        if self.stop_requested:
            raise ProfileWindowComplete()
        present = super().__contains__(key)
        self.metrics['hits' if present else 'misses'] += 1
        band = size_band(key[0] if isinstance(key, tuple) else key) if isinstance(key, (int, tuple)) else 'other'
        self.by_size.setdefault(band, Counter())['hits' if present else 'misses'] += 1
        return present

    def popitem(self, last=True):
        self.metrics['evictions'] += 1
        return super().popitem(last=last)

    def summary(self):
        hits, misses = self.metrics['hits'], self.metrics['misses']
        return dict(self.metrics, entries=len(self), lookups=hits+misses,
                    hit_rate=hits/(hits+misses) if hits+misses else None)


def function_rows(stats):
    rows = []
    for (filename, line, name), (primitive, calls, own, cumulative, _) in stats.stats.items():
        rows.append({'file': filename, 'line': line, 'function': re.sub(r'0x[0-9a-fA-F]+', '0xADDR', name),
                     'primitive_calls': primitive, 'calls': calls,
                     'self_cpu_seconds': own, 'cumulative_cpu_seconds': cumulative})
    return rows


def profile_worker(task):
    checkpoint, output, rank, descriptor, seconds, max_states, cache_entries, *options = task
    warmup = options[0] if options else 'none'
    directory = Path(output)/f'root-{rank:07d}'
    directory.mkdir()
    model = json.loads((Path(checkpoint)/'model.json').read_text())
    sys.setrecursionlimit(max(5000, len(model['cards'])*2))
    solver = search.solver_for(model, cache_entries=cache_entries,
                              memo_path=directory/'memo.sqlite', fingerprint=model['fingerprint'])
    solver.cache, solver.greedy_cache, solver.bounds_cache = MeteredLRU(), MeteredLRU(), MeteredLRU()
    search.LOCAL.model, search.LOCAL.solver, search.LOCAL.directory = model, solver, directory
    search.LOCAL.progress_path = directory/'heartbeat.json'
    warmup_wall, warmup_cpu = time.monotonic(), time.process_time()
    if warmup == 'greedy':
        full = (1 << len(model['cards']))-1
        qid, selected = descriptor[:2]
        yes = full & solver.masks[qid] if qid >= 0 else sum(
            bits for i, (_, bits) in enumerate(solver.mana.bins) if selected & (1 << i))
        solver.greedy(yes)
    warmup_report = {'kind': warmup, 'elapsed_wall_seconds': time.monotonic()-warmup_wall,
                     'elapsed_cpu_seconds': time.process_time()-warmup_cpu,
                     'counts': dict(solver.counts)}
    solver.counts.clear()
    for cache in (solver.cache, solver.greedy_cache, solver.bounds_cache):
        cache.metrics.clear()
        cache.by_size.clear()
    scans_by_size = Counter()
    original_candidates = solver.candidates
    def measured_candidates(mask):
        scans_by_size[size_band(mask)] += 1
        return original_candidates(mask)
    solver.candidates = measured_candidates
    # Process CPU time excludes time when other workers own the CPU. cProfile
    # adds overhead, so these runs measure relative costs, not production speed.
    profiler = cProfile.Profile(timer=time.process_time)
    started_wall, started_cpu = time.monotonic(), time.process_time()
    last_snapshot = started_wall
    original_write = search.write_json
    outcome, error = 'running', None

    def snapshot(state):
        profiler.disable()
        try:
            profiler.dump_stats(str(directory/'cpu.pstats'))
            stats = pstats.Stats(profiler)
            rows = function_rows(stats)
            report = {
                'root_rank': rank, 'pid': os.getpid(), 'status': state,
                'diagnostic_only': True, 'fingerprint': model['fingerprint'],
                'warmup': warmup_report,
                'elapsed_wall_seconds': time.monotonic()-started_wall,
                'elapsed_cpu_seconds': time.process_time()-started_cpu,
                'profiled_self_cpu_seconds': sum(r['self_cpu_seconds'] for r in rows),
                'counts': dict(solver.counts),
                'candidate_scans_by_subset_size': dict(scans_by_size),
                'cache_lookups_by_subset_size': {name: dict(getattr(solver, name).by_size)
                    for name in ('cache', 'greedy_cache', 'bounds_cache')},
                'caches': {name: getattr(solver, name).summary()
                           for name in ('cache', 'greedy_cache', 'bounds_cache')},
                'functions': rows,
            }
            if error:
                report['error'] = error
            original_write(directory/'profile.json', report)
        finally:
            if state == 'running':
                profiler.enable()

    def observed_write(path, value):
        nonlocal last_snapshot
        original_write(path, value)
        if Path(path) != search.LOCAL.progress_path:
            return
        now = time.monotonic()
        if now-last_snapshot >= 10:
            snapshot('running')
            last_snapshot = now
        if ((seconds and now-started_wall >= seconds) or
                (max_states and solver.counts['states_solved'] >= max_states)):
            raise ProfileWindowComplete()

    search.write_json = observed_write
    def deadline(signum, frame):
        # Never raise asynchronously inside cProfile's clock callback or a
        # SQLite operation. Unwind at the next normal Python cache lookup.
        for cache in (solver.cache, solver.greedy_cache, solver.bounds_cache):
            cache.stop_requested = True
    previous_alarm = signal.signal(signal.SIGALRM, deadline)
    profiler.enable()
    try:
        if seconds:
            signal.setitimer(signal.ITIMER_REAL, seconds)
        search.run_root((rank, descriptor, [model['incumbent']]))
        outcome = 'root_completed'
    except ProfileWindowComplete:
        outcome = 'diagnostic_limit_reached'
    except BaseException as exc:
        outcome, error = 'failed', repr(exc)
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_alarm)
        search.write_json = original_write
        try:
            profiler.disable()
            snapshot(outcome)
        finally:
            solver.close()
    return str(directory/'profile.json')


def summarize(output):
    output = Path(output)
    profiles = [json.loads(p.read_text()) for p in sorted(output.glob('root-*/profile.json'))]
    functions, counts, caches, scans_by_size, cache_by_size = {}, Counter(), {}, Counter(), {}
    for profile in profiles:
        counts.update(profile['counts'])
        scans_by_size.update(profile.get('candidate_scans_by_subset_size', {}))
        for name, bands in profile.get('cache_lookups_by_subset_size', {}).items():
            aggregate = cache_by_size.setdefault(name, {})
            for band, values in bands.items():
                aggregate.setdefault(band, Counter()).update(values)
        for row in profile['functions']:
            key = row['file'], row['line'], row['function']
            if key not in functions:
                functions[key] = dict(row)
            else:
                for field in ('primitive_calls', 'calls', 'self_cpu_seconds', 'cumulative_cpu_seconds'):
                    functions[key][field] += row[field]
        for name, values in profile['caches'].items():
            cache = caches.setdefault(name, Counter())
            cache.update({k: v for k, v in values.items() if k != 'hit_rate'})
    for values in caches.values():
        values['hit_rate'] = values['hits']/values['lookups'] if values['lookups'] else None
    rows = list(functions.values())
    total = sum(r['self_cpu_seconds'] for r in rows)
    ranked = sorted(rows, key=lambda r: (-r['self_cpu_seconds'], r['file'], r['line']))
    report = {'diagnostic_only': True, 'roots': [{k: p.get(k) for k in
              ('root_rank', 'status', 'elapsed_wall_seconds', 'elapsed_cpu_seconds', 'warmup')} for p in profiles],
              'profiled_self_cpu_seconds': total, 'counts': dict(counts), 'caches': caches,
              'candidate_scans_by_subset_size': dict(scans_by_size),
              'cache_lookups_by_subset_size': cache_by_size,
              'functions_by_self_cpu': ranked,
              'functions_by_cumulative_cpu': sorted(rows, key=lambda r: -r['cumulative_cpu_seconds']),
              'caveats': ['CPU timings exclude scheduling waits; wall time includes contention.',
                          'cProfile and cache counters add overhead; use shares to locate costs.',
                          'Replay caches are isolated; selected warmup is recorded per root.',
                          'Cumulative timings overlap and must not be added.',
                          'Limits stop diagnostic replay only, never the exhaustive proof run.']}
    search.write_json(output/'report.json', report)
    lines = ['Exact search performance profile (diagnostic replay)', '',
             f'Roots observed: {len(profiles)}; profiled CPU: {total:.2f}s',
             '', 'Top functions by exclusive CPU time (shares do not overlap):']
    for row in ranked[:20]:
        label = f"{Path(row['file']).name}:{row['line']} {row['function']}"
        lines.append(f"{row['self_cpu_seconds']:9.3f}s {100*row['self_cpu_seconds']/total if total else 0:6.2f}% "
                     f"{row['calls']:12,d} calls  {label}")
    lines += ['', 'Cache operations:']
    for name, values in caches.items():
        hit_rate = values['hit_rate']
        lines.append(f"{name}: hits={values['hits']:,}, misses={values['misses']:,}, "
                     f"evictions={values['evictions']:,}, hit rate={hit_rate:.1%}" if hit_rate is not None
                     else f'{name}: no lookups')
    lines += ['', 'Candidate scan starts by subset size:', json.dumps(dict(scans_by_size), indent=2)]
    lines += ['', 'Work counters:', json.dumps(dict(counts), indent=2), '', *report['caveats']]
    (output/'report.txt').write_text('\n'.join(lines)+'\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'report'))
    parser.add_argument('--checkpoint', type=Path, default=search.ROOT.parent/'decision-tree-analysis/exhaustive-search')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--roots', default='0,1', help='Stable comma-separated root ranks to replay.')
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--seconds', type=float, default=60, help='Wall seconds per diagnostic root; 0 disables.')
    parser.add_argument('--max-states', type=int, default=0,
                        help='Optional deterministic state-count limit, checked every 1024 new states.')
    parser.add_argument('--cache-entries', type=int, default=10000)
    parser.add_argument('--warmup', choices=('none', 'greedy'), default='none',
                        help='Optionally build the first greedy subtree before starting CPU profiling and limits.')
    args = parser.parse_args()
    if args.action == 'report':
        if not args.output:
            parser.error('report requires --output')
        summarize(args.output)
        print((args.output/'report.txt').read_text())
        return
    try:
        ranks = list(dict.fromkeys(int(v) for v in args.roots.split(',')))
    except ValueError:
        parser.error('--roots must contain integer ranks')
    if args.workers < 1 or args.seconds < 0 or args.max_states < 0 or args.cache_entries < 1:
        parser.error('Invalid workers, limits, or cache size')
    if not ranks:
        parser.error('Select at least one root')
    model = json.loads((args.checkpoint/'model.json').read_text())
    for path, expected in model.get('sources', {}).items():
        if search.sha(path) != expected:
            parser.error(f'Prepared source changed: {path}; profile a matching prepared model')
    manifest = json.loads((args.checkpoint/'roots.json').read_text())
    if manifest['fingerprint'] != model['fingerprint']:
        parser.error('Roots and model fingerprints differ')
    if any(rank < 0 or rank >= len(manifest['roots']) for rank in ranks):
        parser.error('Root rank out of range')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output = (args.output or args.checkpoint.parent/f'performance-{stamp}').resolve()
    # Never write reports/candidates/memo entries into the proof checkpoint.
    if output == args.checkpoint.resolve() or args.checkpoint.resolve() in output.parents:
        parser.error('--output must be outside the exhaustive checkpoint')
    output.mkdir(parents=True, exist_ok=False)
    search.write_json(output/'settings.json', {'roots': ranks, 'workers': args.workers,
        'seconds': args.seconds, 'max_states': args.max_states, 'cache_entries': args.cache_entries,
        'warmup': args.warmup,
        'fingerprint': model['fingerprint'], 'diagnostic_only': True})
    tasks = [(str(args.checkpoint.resolve()), str(output), rank, manifest['roots'][rank],
              args.seconds, args.max_states, args.cache_entries, args.warmup) for rank in ranks]
    print(f'Profiling roots {ranks}; reports: {output}', flush=True)
    try:
        with ProcessPoolExecutor(max_workers=args.workers,
                                 mp_context=multiprocessing.get_context('spawn')) as pool:
            for path in pool.map(profile_worker, tasks):
                print(f'Profile saved: {path}', flush=True)
    finally:
        summarize(output)
    print((output/'report.txt').read_text())


if __name__ == '__main__':
    main()
