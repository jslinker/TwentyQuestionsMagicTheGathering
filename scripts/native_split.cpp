// Deterministic greedy split selection on compact local card bitsets.
// The caller retains exhaustive enumeration and terminal/name policy.
#include <algorithm>
#include <cstdint>
#include <vector>

extern "C" int mtg_best_split(
    const uint64_t* subset, unsigned words, const uint64_t* questions, unsigned question_count,
    const uint64_t* bins, unsigned bin_count, uint64_t* answer, int* question_id,
    uint64_t* active_values, uint64_t* selected_values, uint64_t* static_tests, uint64_t* mana_tests) {
    if (!words || bin_count > 19) return -1;
    unsigned count = 0;
    for (unsigned w=0; w<words; ++w) count += __builtin_popcountll(subset[w]);
    unsigned best = 0;
    *question_id = -1; *active_values = 0; *selected_values = 0;
    *static_tests = 0; *mana_tests = 0;
    auto consider = [&](const uint64_t* yes, int qid, uint64_t values, uint64_t selected) {
        unsigned yn = 0;
        for (unsigned w=0; w<words; ++w) yn += __builtin_popcountll(yes[w]);
        const unsigned balance = std::min(yn, count-yn);
        if (balance > best) {
            best = balance;
            std::copy(yes, yes+words, answer);
            *question_id = qid; *active_values = values; *selected_values = selected;
        }
        return best && best == count/2;
    };
    if (count < 2) return 0;
    std::vector<uint64_t> yes(words);
    for (unsigned q=0; q<question_count; ++q) {
        ++*static_tests;
        for (unsigned w=0; w<words; ++w) yes[w] = subset[w] & questions[q*words+w];
        if (consider(yes.data(), q, 0, 0)) return 1;
    }
    std::vector<std::vector<uint64_t>> active;
    uint64_t values = 0;
    for (unsigned b=0; b<bin_count; ++b) {
        bool nonempty = false;
        for (unsigned w=0; w<words; ++w) {
            yes[w] = subset[w] & bins[b*words+w]; nonempty |= yes[w] != 0;
        }
        if (nonempty) { active.push_back(yes); values |= uint64_t(1)<<b; }
    }
    if (active.size() < 2) return best != 0;
    yes = active[0];
    uint64_t previous = 0;
    const unsigned size = active.size();
    for (uint64_t i=0; i<(uint64_t(1)<<(size-1)); ++i) {
        const uint64_t gray = i^(i>>1);
        if (i) {
            const unsigned changed = __builtin_ctzll(gray^previous)+1;
            for (unsigned w=0; w<words; ++w) yes[w] ^= active[changed][w];
        }
        previous = gray;
        bool whole = true;
        for (unsigned w=0; w<words; ++w) whole &= yes[w] == subset[w];
        if (whole) continue;
        ++*mana_tests;
        uint64_t selected = (gray<<1)|1;
        if (unsigned(__builtin_popcountll(selected)) > size/2) {
            std::vector<uint64_t> flipped(words);
            for (unsigned w=0; w<words; ++w) flipped[w] = subset[w]^yes[w];
            if (consider(flipped.data(), -1, values, selected^((uint64_t(1)<<size)-1))) return 1;
        } else if (consider(yes.data(), -1, values, selected)) return 1;
    }
    return best != 0;
}
