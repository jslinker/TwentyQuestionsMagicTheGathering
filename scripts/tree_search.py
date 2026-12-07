"""Deterministic exhaustive Pareto search with admissible branch-and-bound.

No sampled questions, beam widths, time-based decisions, or agent calls.
Only equivalent partitions and provably dominated configurations are pruned.
"""
import hashlib
import heapq
import json
import sqlite3
import zlib
from collections import Counter, OrderedDict
from dataclasses import dataclass

from question_combinations import ManaValueGroups, mana_group_question


@dataclass(frozen=True)
class Score:
    height: int
    total: int
    weak_exposures: int = 0


@dataclass(frozen=True)
class Plan:
    mask: int
    score: Score
    question: str = ""
    question_id: int = -1
    card_test: object = None
    yes: object = None
    no: object = None


@dataclass(frozen=True)
class Candidate:
    yes: int
    question_id: int = -1
    values: tuple = ()
    selected: int = 0


def indices(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def mask_from_indices(values):
    result = 0
    for value in values:
        result |= 1 << value
    return result


def score_complete_tree(tree):
    if "question" not in tree:
        return tree.get("record_count", 1), Score(0, 0)
    yn, y = score_complete_tree(tree["yes"])
    nn, n = score_complete_tree(tree["no"])
    count = yn + nn
    return count, Score(1 + max(y.height, n.height), count + y.total + n.total,
                        y.weak_exposures + n.weak_exposures + (count if min(yn, nn)*10 < count*3 else 0))


def dominates(a, b):
    """Equal scores cannot outperform the incumbent either."""
    return a.height <= b.height and a.total <= b.total


def pareto_insert(front, plan):
    if any(dominates(p.score, plan.score) for p in front):
        return front
    return sorted([p for p in front if not dominates(plan.score, p.score)] + [plan],
                  key=lambda p: (p.score.height, p.score.total))


def normalize_goals(goals):
    """Union of (maximum height, maximum total) rectangles; None is unbounded."""
    goals = set((h,s) for h,s in goals if (h is None or h>=0) and (s is None or s>=0))
    def contains(a,b):
        return (a[0] is None or (b[0] is not None and a[0]>=b[0])) and (a[1] is None or (b[1] is not None and a[1]>=b[1]))
    return tuple(sorted((g for g in goals if not any(other!=g and contains(other,g) for other in goals)),
                        key=lambda g:(float('inf') if g[0] is None else g[0],float('inf') if g[1] is None else g[1])))


def fits(score, goals):
    return any((h is None or score.height<=h) and (s is None or score.total<=s) for h,s in goals)


def child_goals(goals, count, other):
    return normalize_goals((None if h is None else h-1, None if s is None else s-count-other.total)
                           for h,s in goals if h is None or other.height<=h-1)


class ExactTreeSearch:
    def __init__(self, cards, questions, masks, fallback_factory, *, cache_entries=10000,
                 memo_path=None, fingerprint="", persistent_max_records=32):
        self.cards, self.questions, self.masks = cards, questions, masks
        self.fallback_factory = fallback_factory
        self.mana = ManaValueGroups(cards)
        self.cache_entries = cache_entries
        self.cache, self.greedy_cache, self.bounds_cache = OrderedDict(), OrderedDict(), OrderedDict()
        self.counts = Counter()
        self.persistent_max_records = persistent_max_records
        self.pending, self.db = [], None
        self.progress = None
        if memo_path:
            self.db = sqlite3.connect(str(memo_path),check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (fingerprint TEXT PRIMARY KEY)")
            existing = self.db.execute("SELECT fingerprint FROM meta").fetchone()
            if existing and existing[0] != fingerprint:
                self.db.close()
                raise ValueError("Memo inputs changed; use a new checkpoint directory")
            self.db.execute("INSERT OR IGNORE INTO meta VALUES (?)", (fingerprint,))
            self.db.execute("CREATE TABLE IF NOT EXISTS memo (key BLOB PRIMARY KEY, plans BLOB NOT NULL)")
            self.db.commit()

    def _remember(self, cache, key, value):
        cache[key] = value
        cache.move_to_end(key)
        if self.cache_entries and len(cache) > self.cache_entries:
            cache.popitem(last=False)
        return value

    def candidates(self, mask):
        seen = set()
        for qid, question_mask in enumerate(self.masks):
            self.counts["static_mask_tests"] += 1
            yes = mask & question_mask
            if not yes or yes == mask:
                continue
            canonical = min(yes, mask ^ yes)
            if canonical in seen:
                self.counts["equivalent_partitions_pruned"] += 1
                continue
            seen.add(canonical)
            yield Candidate(yes, qid)
        for yes, values, selected in self.mana.partitions(mask):
            self.counts["mana_partitions_enumerated"] += 1
            if min(yes, mask ^ yes) in seen:
                self.counts["equivalent_partitions_pruned"] += 1
                continue
            yield Candidate(yes, values=values, selected=selected)

    def describe(self, candidate):
        if candidate.question_id >= 0:
            return self.questions[candidate.question_id], None
        return self.mana.describe(candidate.values, candidate.selected)

    def terminal(self, mask):
        names = [self.cards[i]["name"] for i in indices(mask)]
        score = Score(0, 0) if len(names) == 1 else score_complete_tree(self.fallback_factory(names))[1]
        return Plan(mask, score)

    def join(self, mask, candidate, yes, no):
        count = mask.bit_count()
        weak = min(yes.mask.bit_count(), no.mask.bit_count()) * 10 < count * 3
        text, test = self.describe(candidate)
        return Plan(mask, Score(1 + max(yes.score.height, no.score.height),
                                count + yes.score.total + no.score.total,
                                yes.score.weak_exposures + no.score.weak_exposures + (count if weak else 0)),
                    text, candidate.question_id, test, yes, no)

    def lower_bound(self, mask):
        """Optimistic binary-identification bounds, ignoring question restrictions.

        Height is ceil(log2(distinct names)). Total depth is exact unrestricted
        Huffman cost, weighted by records. Equal names are merged for safety.
        """
        if mask in self.bounds_cache:
            return self.bounds_cache[mask]
        counts = Counter(self.cards[i]["name"] for i in indices(mask))
        k = len(counts)
        height = (k - 1).bit_length()
        if k == mask.bit_count():
            floor = k.bit_length() - 1
            total = k * floor + 2 * (k - (1 << floor))
        else:
            heap = list(counts.values())
            heapq.heapify(heap)
            total = 0
            while len(heap) > 1:
                combined = heapq.heappop(heap) + heapq.heappop(heap)
                total += combined
                heapq.heappush(heap, combined)
        return self._remember(self.bounds_cache, mask, Score(height, total))

    def greedy(self, mask):
        """Construct a feasible incumbent, never an optimality claim."""
        if mask in self.greedy_cache:
            return self.greedy_cache[mask]
        best, balance = None, -1
        if mask.bit_count() > 1:
            for candidate in self.candidates(mask):
                candidate_balance = min(candidate.yes.bit_count(), (mask ^ candidate.yes).bit_count())
                if candidate_balance > balance:
                    best, balance = candidate, candidate_balance
        plan = self.terminal(mask) if best is None else self.join(mask, best, self.greedy(best.yes), self.greedy(mask ^ best.yes))
        return self._remember(self.greedy_cache, mask, plan)

    def pack(self, plan):
        result = [list(indices(plan.mask)), plan.score.height, plan.score.total, plan.score.weak_exposures]
        if plan.question:
            result.extend([plan.question_id, plan.card_test, self.pack(plan.yes), self.pack(plan.no)])
        return result

    def unpack(self, data):
        mask = mask_from_indices(data[0])
        score = Score(*data[1:4])
        if len(data) == 4:
            return Plan(mask, score)
        qid, test = data[4:6]
        text = self.questions[qid] if qid >= 0 else mana_group_question(test["values"])
        return Plan(mask, score, text, qid, test, self.unpack(data[6]), self.unpack(data[7]))

    @staticmethod
    def memo_key(mask, goals):
        return hashlib.sha256(mask.to_bytes((mask.bit_length()+7)//8, "little") + b':' + json.dumps(goals).encode()).digest()

    def flush(self):
        if self.db and self.pending:
            self.db.executemany("INSERT OR REPLACE INTO memo VALUES (?,?)", self.pending)
            self.db.commit()
            self.pending.clear()

    def close(self):
        self.flush()
        if self.db is not None:
            self.db.close()
            self.db = None

    def solve(self, mask, goals=((None,None),)):
        goals = normalize_goals(goals)
        cache_key = mask,goals
        if cache_key in self.cache:
            self.counts["memory_cache_hits"] += 1
            return self.cache[cache_key]
        persistent = self.db is not None and mask.bit_count() <= self.persistent_max_records
        key = self.memo_key(mask,goals) if persistent else None
        if persistent:
            row = self.db.execute("SELECT plans FROM memo WHERE key=?", (key,)).fetchone()
            if row:
                data = json.loads(zlib.decompress(row[0]))
                front = tuple(self.unpack(p) for p in data['plans'])
                if mask_from_indices(data['mask']) == mask and tuple(tuple(g) for g in data['goals']) == goals:
                    self.counts["disk_cache_hits"] += 1
                    return self._remember(self.cache, cache_key, front)
        self.counts["states_solved"] += 1
        if self.progress and self.counts['states_solved']%1024 == 0:
            self.progress(dict(self.counts))
        lower = self.lower_bound(mask)
        if not fits(lower,goals):
            self.counts['states_pruned_by_incumbent_goals'] += 1
            return self._remember(self.cache,cache_key,())
        baseline = self.greedy(mask)
        front = [baseline] if fits(baseline.score,goals) else []
        if not baseline.question or dominates(baseline.score, lower):
            self.counts["states_closed_at_lower_bound"] += 1
        else:
            for candidate in self.candidates(mask):
                yl, nl = self.lower_bound(candidate.yes), self.lower_bound(mask ^ candidate.yes)
                bound = Score(1 + max(yl.height, nl.height), mask.bit_count() + yl.total + nl.total)
                if not fits(bound,goals) or any(dominates(p.score, bound) for p in front):
                    self.counts["subtrees_pruned_by_bound"] += 1
                    continue
                yes = self.solve(candidate.yes,child_goals(goals,mask.bit_count(),nl))
                useful = [p for p in yes if not any(dominates(f.score, Score(1+max(p.score.height,nl.height),
                                            mask.bit_count()+p.score.total+nl.total)) for f in front)]
                if not useful:
                    self.counts["partial_trees_pruned_by_bound"] += 1
                    continue
                for yp in useful:
                    no = self.solve(mask ^ candidate.yes,child_goals(goals,mask.bit_count(),yp.score))
                    for np in no:
                        self.counts["complete_configurations_combined"] += 1
                        plan = self.join(mask,candidate,yp,np)
                        if fits(plan.score,goals):
                            front = pareto_insert(front,plan)
        result = tuple(front)
        self._remember(self.cache, cache_key, result)
        if persistent:
            blob = zlib.compress(json.dumps({'mask':list(indices(mask)),'goals':goals,'plans':[self.pack(p) for p in result]}, separators=(",", ":")).encode())
            self.pending.append((key, blob))
            if len(self.pending) >= 128:
                self.flush()
        return result

    def export(self, plan, depth=0):
        if not plan.question:
            names = [self.cards[i]["name"] for i in indices(plan.mask)]
            return ({"card_name": names[0], "depth": depth} if len(names) == 1 else
                    {"remainingPossibleCardNames": names, "depth": depth})
        node = {"question": plan.question, "depth": depth,
                "yes": self.export(plan.yes,depth+1), "no": self.export(plan.no,depth+1)}
        if plan.card_test:
            node["card_test"] = plan.card_test
        return node
