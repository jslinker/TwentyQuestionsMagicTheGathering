"""C++ split selection, with the existing deterministic Python tree/name policy."""
import ctypes
import hashlib
from pathlib import Path
import subprocess
import sys

from tree_search import ExactTreeSearch, Candidate


def use_exact_leaves(solver, exact_solver, limit):
    """Fixed rollout policy: average-first Pareto choice on small groups only."""
    original = solver.greedy
    def complete(mask):
        if mask.bit_count() > limit:
            return original(mask)
        if mask in solver.greedy_cache:
            return solver.greedy_cache[mask]
        front = exact_solver.solve(mask)
        best = min(front, key=lambda p: (p.score.total, p.score.height))
        solver.counts['exact_leaf_requests'] += 1
        return solver._remember(solver.greedy_cache, mask, best)
    solver.greedy = complete


def compile_native(directory):
    source = Path(__file__).with_name('native_split.cpp')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    output = Path(directory)/f'native-split-{digest}{".dylib" if sys.platform == "darwin" else ".so"}'
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists():
        subprocess.run(['clang++', '-std=c++17', '-O3', '-shared', '-fPIC', str(source), '-o', str(output)], check=True)
    return output.resolve()


class NativeRollout(ExactTreeSearch):
    def __init__(self, cards, questions, masks, fallback_factory, *, library, **kwargs):
        super().__init__(cards, questions, masks, fallback_factory, **kwargs)
        self.words = max(1, (len(cards)+63)//64)
        self.word_array = ctypes.c_uint64*self.words
        self.question_array = (ctypes.c_uint64*(self.words*len(masks)))(
            *(word for mask in masks for word in self.words_for(mask)))
        self.bin_array = (ctypes.c_uint64*(self.words*len(self.mana.bins)))(
            *(word for _, mask in self.mana.bins for word in self.words_for(mask)))
        self.library = ctypes.CDLL(str(library))
        self.pick = self.library.mtg_best_split
        pointer = ctypes.POINTER(ctypes.c_uint64)
        self.pick.argtypes = [pointer, ctypes.c_uint, pointer, ctypes.c_uint, pointer, ctypes.c_uint,
                              pointer, ctypes.POINTER(ctypes.c_int), pointer, pointer, pointer, pointer]
        self.pick.restype = ctypes.c_int

    def words_for(self, mask):
        return [(mask >> (64*w)) & ((1<<64)-1) for w in range(self.words)]

    def best_candidate(self, mask):
        answer = self.word_array()
        qid = ctypes.c_int(-1)
        values, selected, static, mana = (ctypes.c_uint64() for _ in range(4))
        result = self.pick(self.word_array(*self.words_for(mask)), self.words,
                           self.question_array, len(self.masks), self.bin_array, len(self.mana.bins),
                           answer, ctypes.byref(qid), ctypes.byref(values), ctypes.byref(selected),
                           ctypes.byref(static), ctypes.byref(mana))
        self.counts['native_static_tests'] += static.value
        self.counts['native_mana_tests'] += mana.value
        self.counts['native_split_calls'] += 1
        if result < 0:
            raise ValueError('Unsupported native split inputs')
        if not result:
            return None
        yes = sum(int(word) << (64*w) for w, word in enumerate(answer))
        if qid.value >= 0:
            return Candidate(yes, qid.value)
        active = tuple(value for b, (value, _) in enumerate(self.mana.bins) if values.value & (1<<b))
        return Candidate(yes, values=active, selected=selected.value)

    def greedy(self, mask):
        if mask in self.greedy_cache:
            self.counts['rollout_cache_hits'] += 1
            return self.greedy_cache[mask]
        candidate = self.best_candidate(mask) if mask.bit_count() > 1 else None
        plan = (self.terminal(mask) if candidate is None else
                self.join(mask, candidate, self.greedy(candidate.yes), self.greedy(mask^candidate.yes)))
        self.counts['rollout_subsets_built'] += 1
        return self._remember(self.greedy_cache, mask, plan)
