# Twenty Questions: Magic The Gathering

The start screen offers V1 and V2, defaulting to V2. V1 uses the frozen
`decision-tree.json` and `card-data.json` bundle. Refreshing or rebuilding with
the pipeline updates **V2 only**: `decision-tree-v2.json`, `card-data-v2.json`,
`build-metrics-v2.json`, and `build-info-v2.json`. It leaves V1's browser assets
and build reports untouched.

V2 uses the front face for creature power/toughness and card-color questions.
It adds question explanations, the remaining card pool at every step, a final
guess count, and backtracking from the final guess and result screens.
Counts include the answered questions plus the final card guess; backtracking
removes superseded answers from that total.

V2 now adopts the reviewed 13-tag recovery tree: **26 maximum questions before
the final guess**, average 15.5279 across 34,919 Oracle records, and 285 records
above 20 questions. The tree keeps the measured experimental partitions while
using player-facing question text and saved explanations. The additions cover
alliteration, multiple creatures, additional blockers, any-target damage,
casting triggers, combat tricks, counterspell target types and payment options,
non-damage life loss, and attack prevention. The four rejected umbrella/design
questions and the `naming-scheme` alias remain excluded and documented in
`config/tag-question-review.json`.

The packaged tree is the saved result, not a fresh greedy reconstruction.
Use `python3 scripts/pipeline.py improve` to refine it while retaining the
incumbent. The adoption command validates every card route, maps approved tags
to configured wording without changing the tree's partitions, regenerates
flavor, and packages V2:

```sh
python3 scripts/pipeline.py adopt \
  --candidate ../decision-tree-analysis/excluded-question-impact/specific-name-recovery/candidate-tree.json \
  --source-report ../decision-tree-analysis/excluded-question-impact/specific-name-recovery/report.json \
  --expected-max-depth 26
```

The original candidate/report paths are local experiment artifacts. The
committed V2 tree, metrics, build provenance, approved wording and exclusion
notes preserve the adopted result in a fresh checkout. Ordinary
`pipeline.py build` still performs a new greedy build and may have different
depths.

V2 also asks about mana-production colors, fixed amounts of mana added,
activation costs, and counts of written `cost: effect` abilities. Production
colors use Scryfall's `produced_mana` possibilities, including conditional
choices and abilities granted by the card. A filter counts as producing mana
even when it costs mana to activate. Separate text questions identify “any
color,” “any type,” and Commander color-identity restrictions. “Any type” also
allows colorless; the generator corrects that omission in the source metadata
for cards such as Reflecting Pool. “Any color” alone does not add colorless.
See [Comprehensive Rules 106.1–106.3](https://media.wizards.com/2026/downloads/MagicCompRules%2020261106.pdf#page=12)
for mana colors, types, and production.

Fixed-output questions concern one explicit `add` instruction, before
subtracting activation costs. They do not total multiple activations or treat
an X/“for each”/“equal to” amount as fixed. For example, `Add {R}{G}` adds two,
while `Add {G}, {W}, or {U}` adds one. Text-based questions examine every face,
including quoted abilities and Oracle reminder text. Written-ability counts
count colons; keyword-only abilities without a shown colon do not add to the
count. Activation-cost questions examine text before each colon, separate
mana from tapping/life/discard/sacrifice, and count generic plus colored mana.
An ability whose only mana symbol is `{0}` does not count as costing mana.
X, Phyrexian mana, and `{2/W}`-style choices are excluded from fixed mana-cost
totals. In-game questions include these distinctions in their explanations.

Questions can be reused on different branches. A question is removed only
from the remaining choices on the path where it was already asked.

V2's power/toughness-change questions read bonuses and penalties after `get`
or `gets`, such as `+2/+2`, `+3/+0`, or `-1/-1`. They cover power and toughness
amounts from -7 through +7, changes to only one stat, matching changes to both
stats, and X/Y/Z amounts. Separate effects and modal choices are not added
together. A printed `+1/+1 for each ...` matches +1/+1, without multiplying
by a game-state count. Counters, token stats, printed creature stats, and
effects that set base power/toughness are excluded. Every face, quoted
ability, and Oracle reminder is included. The question helpers explain this
scope. These additions do not change the choice questions or split scoring.

Run UI behavior and generator regression checks with:

```sh
node --test tests/game.test.cjs
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

The workflow below downloads current inputs and generates the V2 bundle.
`pipeline.py verify` checks both published bundles.

A static yes/no game that guesses a Magic: The Gathering card. The decision tree is generated locally from Scryfall card data and a pinned Scryfall Tagger snapshot; the finished site has no database or application server.

The game asks card-property and semantic questions first. If those questions leave multiple candidates, the UI announces a **Name tiebreaker** phase and finishes with deterministic questions about the printed card name.

Name tiebreakers prefer word count, apostrophes, hyphens, and a starting vowel.
V2 also considers pairs of those conditions joined by “and” or “or,” using
a combination only when it splits the remaining names better than any single
condition. “And” requires both conditions; “or” accepts either or both.
Only when none of those can split the remaining names does V2 ask “Does its
name start with …?” using one or more explicit prefixes. Shared openings use
longer prefixes, and capitalization is ignored. To rebuild only V2's name
tiebreakers while retaining the existing card-property branches, run
`python3 scripts/rebuild_name_tiebreakers.py`.

## Requirements

- Python 3.10 or newer
- `curl`
- Approximately 250 MB of free working space for the uncompressed source data and generated files

There are no third-party Python packages to install. Run every command below from the project directory.

## Quick start with fresh data

Download fresh card and Tagger data, rebuild the tree, validate every card route, and package the static site:

```sh
python3 scripts/pipeline.py refresh
```

Start the local web server:

```sh
python3 scripts/pipeline.py serve
```

Open <http://localhost:8000> and press **Start Game**. Press Control-C in the terminal to stop the server.

Do not open `index.html` directly as a `file://` URL. Browsers commonly block its JSON requests in that mode; use the local HTTP server.

## Downloading the Scryfall card dump

Run:

```sh
python3 scripts/fetch_card_data.py
```

This creates or replaces:

- `data/card-data.json` — the current card dataset;
- `data/card-data.metadata.json` — source URL, Scryfall update time, selected payload type, record counts, and SHA-256 hash.

The script first requests Scryfall’s [bulk-data catalog](https://scryfall.com/docs/api/bulk-data), selects the entry whose machine-readable `type` is exactly `oracle_cards`, and then follows that entry’s current `download_uri`. Download URLs are not hardcoded because Scryfall changes them as bulk files are updated.

### Why `oracle_cards` is required

Scryfall offers several bulk payloads:

| Payload | Contents | Use here? |
|---|---|---|
| `oracle_cards` | One representative card object per Oracle ID | **Yes** |
| `default_cards` | English/printed-language card objects for individual printings | No; it introduces printing duplicates |
| `all_cards` | Every printing in every language | No; it introduces many printing and language duplicates |
| `unique_artwork` | Objects selected to represent distinct artwork | No; the game guesses cards, not artworks |
| `rulings` | Ruling objects rather than card objects | No |

The downloader refuses to continue unless it finds exactly one `oracle_cards` catalog entry. It supports both Scryfall’s array-style `download_uri` and its newer `jsonl_download_uri`. JSON Lines downloads may be gzip-compressed; the script detects the gzip header, decompresses the response, parses each JSON Lines record, and normalizes the result into the JSON array expected by the generator. If neither file URI is present, it checks the type-specific `oracle-cards` metadata endpoint and finally its file response. It accepts HTTPS URLs, protocol-relative URLs, and legacy HTTP URLs upgraded to HTTPS.

After decoding, the downloader verifies that the payload is non-empty and that every record has a unique `oracle_id`. That uniqueness check also protects the project from accidentally accepting a print-level dump. The metadata sidecar records the URI field used, source format, compression, response hash, and normalized-output hash.

The official bulk file contains tokens, planes, schemes, Vanguard cards, emblems, and other external game pieces. They remain in the source snapshot but are deterministically excluded during tree generation.

## Downloading Scryfall Tagger data

Run:

```sh
python3 scripts/fetch_oracle_tags.py
```

This writes an immutable timestamped file such as:

```text
data/snapshots/oracle-tags-snapshot-20260818-230352Z.json
```

The snapshot contains Oracle tag labels and their associated Oracle IDs. Duplicate tag-label rows are valid and deliberately preserved; the generator unions their Oracle IDs when it loads the snapshot.

Unlike Scryfall’s documented bulk-card catalog, the Tagger endpoint is private and undocumented. A future Scryfall change may require updating `scripts/fetch_oracle_tags.py`. The live endpoint is used only by the explicit download command—the game and tree generator never depend on it at runtime.

Both downloaders use the system `curl` executable by default. This avoids the Python certificate-store failure that occurs on some macOS installations. To try Python networking instead, pass `--transport urllib`; to try Python first and fall back to curl, pass `--transport auto`.

## Building the game

### Improving the saved V2 tree

V2 includes generated flavor transitions between questions. After a pool crosses
10,000, 1,000, 100, 10, or 3 remaining card records, the engine can add a
confidence beat. Entering a question whose smaller answer contains under 20%
of the pool can add a hesitation beat; entering name tiebreakers can add a
name-focused beat. Milestones take precedence, with at least three answers
between beats so long routes stay quick. These are descriptive heuristics for
the chosen tree's splits, not a claim that a question is mathematically optimal.

`annotate_flavor()` in `scripts/generate_tree.py` clears and regenerates each
node's incoming `flavor` metadata after the final tree shape is known, in both
fresh builds and local improvements. Edit its copy, thresholds, or spacing to
change the pacing. The browser displays the generated text for about 2
seconds with a fade/slide transition, honors reduced-motion preferences, and
cancels pending transitions on Back or Restart. Flavor never adds to the guess
count. V1 keeps its original pacing.

Run `python3 scripts/pipeline.py improve` to improve and package the current
V2 tree. This is a separate local optimizer; it does not read, restart, or
modify the exhaustive-search experiment. It uses the full current V2 question
pool, including CMC groups and the 40 written power/toughness-change questions.

The objective compares record-weighted leaf depths from deepest to shallowest:
lower maximum depth wins, then fewer records at that depth, then fewer at the
next depth, and so on. Equal or worse candidates retain the saved subtree.
Every card route is validated before the output is written and packaged.

By default, each pass visits up to 60 of the deepest unvisited disjoint regions with at most
128 records, trying six candidate questions at each of two lookahead levels
and completing each proposal greedily. Pools of seven records or fewer are
searched completely over the available semantic splits, with the existing
name fallback policy when no semantic split remains. This is local improvement,
not a proof that the complete tree is globally optimal.

Question masks are cached under `build/local-improvement-masks.json` and
invalidated when their inputs change. To spend more effort on a later run:

```sh
python3 scripts/pipeline.py improve --width 12 --lookahead 3 --regions 120
```

`--baseline PATH` chooses an explicit starting tree; otherwise each run starts
from the packaged V2 tree. `--max-pool`, `--exact-limit`, and `--passes` control
the other search limits. Build metrics record the baseline, settings, and
accepted replacements. Ordinary `pipeline.py build` still performs a fresh
greedy build; use `improve` to preserve and refine the saved tree.

### Color identity combinations

V2 also includes “and” and “or” color identity questions for every group of
two through five colors (52 questions). “And” requires all listed colors;
“or” requires at least one. Both allow additional colors and use the card's
full color identity across all faces, independently of its mana-cost colors.

### Exhaustive tree search

V2's question pool includes odd/even mana values, every pair of values in the
dataset, and every nonempty color group in mana costs: all listed colors,
at least one listed color, or exactly the listed colors. Hybrid symbols count
both colors; colors on different faces are checked separately. Fractional
mana values are neither odd nor even.

Larger mana-value groups are represented as a family, not thousands of stored
functions. Every nonempty proper subset of the observed values is available.
The current dataset has 19 values, including 0.5 and 1,000,000. That gives
262,143 distinct yes/no partitions after removing complementary duplicates.
An ordinary build generates a greedy baseline using this full family. The
exhaustive search below compares complete trees instead.

Run from the project directory:

```sh
python3 scripts/exhaustive_search.py run --workers 10 \
  --checkpoint ../decision-tree-analysis/exhaustive-search
```

The default worker count is the machine's logical CPU count. Workers are
processes so Python's GIL does not restrict the search to one core. A
`--executor threads` option is also supported and produces the same completed
result, though processes are preferable for this CPU work. No agent, API,
network access, or per-run human evaluation is needed.

The script compiles card tests into integer masks once. It enumerates every
distinct allowed root split and searches the possible child trees, keeping a
Pareto frontier of maximum depth and total depth. Total depth is an integer;
dividing it by the record count gives average depth. A taller child tree can
be retained when it has a lower total depth, so a locally shorter tree is not
mistaken for the best global result.

Early exits use proven lower bounds: the minimum binary-identification height
and the unrestricted weighted Huffman path cost. A branch is pruned only when
it cannot improve either objective. These bounds also apply partway through
a candidate tree. Equivalent partitions, complementary answers, and dominated
configurations are skipped without losing an improving result. The existing
property-first/name-tiebreaker policy is retained; name-phase costs are
included in the scores.

Stable input ordering, integer scores, and fixed tie-breaking make completed
results deterministic across worker counts and execution modes. Scheduling
can change progress timing and how much redundant work is pruned, but not the
completed result. There is no beam width, random sample, or default job/time
cutoff. `--max-root-jobs N` is an optional smoke-test limit and never reports
an unfinished search as complete.

Check progress without an agent:

```sh
python3 scripts/exhaustive_search.py status \
  --checkpoint ../decision-tree-analysis/exhaustive-search
```

Interrupt with Control-C, then resume using the original `run` command.
Completed roots and batches of exact subtree results are saved. Each worker
has its own SQLite WAL cache, avoiding a shared write lock in the hot path.
Worker heartbeat files expose ongoing work even before a root is finished.
Input and code hashes prevent resuming proof states against changed inputs.

All checkpoints and candidate trees default to a directory outside this
repository. Candidates are saved only after every card route is validated.
The status file contains the nondominated candidate paths and their scores;
the search does not overwrite the published game bundle. Exhaustive search is
exponential: `exhaustive_search_complete` becomes true only after all roots
are solved or safely pruned. Until then, results are incumbents, not a claim
of global optimality.

#### Profiling search performance

Replay selected prepared roots with function-level CPU profiling and measured
cache hits, misses, and evictions:

```sh
python3 scripts/profile_tree_search.py run --workers 2 --roots 0,1 --seconds 60 \
  --checkpoint ../decision-tree-analysis/exhaustive-search
```

This reads the prepared masks without scanning the card database again. It
does not modify the search implementation, proof checkpoint, or running
workers. Source hashes must match the prepared model. Diagnostic replays use
separate, initially empty caches and output directories outside the repository.
Choose roots explicitly to compare the same workloads between experiments;
`--cache-entries` allows cache-size comparisons. Add `--warmup greedy` to build
the first greedy subtree before starting the profiling window, separating
startup from ongoing search. Warmup durations and work are reported separately.

Each worker writes `cpu.pstats` (readable with Python's `pstats` module) and
`profile.json`, refreshed at work heartbeats approximately every ten seconds.
The aggregate `report.txt` and `report.json` rank functions by exclusive and
cumulative CPU time, expose call counts, summarize cache behavior, and include
the existing pruning/work counters. Candidate scan starts and cache lookups
are also grouped by remaining subset size. Exclusive times can be added; cumulative
times overlap. CPU timers exclude scheduling waits; wall time includes other
processes competing for the machine. Profiling adds overhead, so use the
relative costs to identify candidates for an unprofiled benchmark.

`--seconds` limits each diagnostic replay, including long initial greedy
construction. `--max-states N --seconds 0` instead stops at a deterministic
work-count boundary (checked every 1,024 new states). Neither limit changes
the exhaustive proof run or labels a partial search complete. Snapshots and
memo files are retained after a diagnostic limit; aggregate saved snapshots
again with:

```sh
python3 scripts/profile_tree_search.py report --output /path/to/performance-run
```

#### Testing whether greedy splits create difficult descendants

Run complete counterfactual rollouts on five disjoint troublesome regions of
50–300 cards, ranked by published maximum depth, name-question exposure, and
average depth:

```sh
python3 scripts/counterfactual_search.py \
  --output ../decision-tree-analysis/counterfactual-run
```

The first region is benchmarked before dispatching the others to worker
processes. Every distinct local first-question partition is evaluated,
including all applicable mana-value groups. Descendants use the same greedy
policy and fixed name fallback. Constant and equivalent questions are removed
at the region boundary, bitsets are compressed to local card positions, and
a C++17 selector performs repeated split comparisons. Greedy scans stop at the
best possible balance; the first question still wins ties. The standard
Python implementation is independently run for each region and must produce
the identical baseline tree. `clang++` is required; compiled libraries are
cached outside the repository. No agent, network access, or per-run judgment
is involved.

Add `--exact-leaf-records 8` to solve small remaining groups exactly, choosing
the Pareto solution with the lowest total depth and then maximum depth. That
same completion policy applies to the greedy baseline and every alternative.
This searches one changed first decision, with exact completion only below
the selected threshold; it is not an exhaustive search of each large region.
`--paths YNN,NNY` selects particular nonoverlapping published paths within the
size bounds. `--regions`, `--min-records`, `--max-records`, and `--workers`
control the experiment scope. A fresh output directory is required.

Outputs include all alternative scores, validated regional trees, an optional
combined candidate tree, machine-readable provenance, and `viewer.html` with
the ancestor questions, comparisons, card images, and embedded Oracle text.
Each proposed combined candidate is checked against every included card.
The published game is not replaced. Comparisons distinguish the existing
published subtree from a fresh greedy tree using the expanded question pool;
only improvement over the latter is evidence of a shortsighted greedy choice.
A flagged witness uses a strictly less balanced first question and improves
at least one depth objective without worsening the other.

The viewer also lists groups that answer every property question identically.
Reordering the current questions cannot separate those groups. They require
new distinguishing questions to avoid the name phase. Name-record counts in
this report mean records asked at least one name question, excluding duplicate
records of a single name that need no name question.

### Data-backed questions and pool-specific combinations

To experiment with every Oracle tag in the local snapshot, without changing
the packaged game or curated question wording, run:

```sh
python3 scripts/experiment_all_tags.py --output ../decision-tree-analysis/all-tags-run
```

Use a new output directory. The experiment audits every published split whose
smaller side is below 30%, ranks unused tags that improve its immediate balance,
and compares identical search policies with current questions versus current
questions plus all snapshot tags. It saves fresh greedy trees, paired local
improvements of the published tree, and a refined fresh all-tag tree. By default,
each local run examines the 120 deepest disjoint regions of at most 128 records,
using six candidates, two lookahead levels, and exact search on pools of eight
records or fewer. Flags with those settings' names adjust the search budget.

`report.txt` and `report.json` record depth distributions, name-question exposure,
input hashes, used tags, and a feasible upper bound alongside the unrestricted
binary lower bound. Depths exclude the final guess. Every candidate is routed
against every input record. Identical property signatures are reported separately;
new tag orderings cannot distinguish those groups. This is a bounded experiment,
not a proof of the global shallowest tree. It treats missing tag assignments as
false and includes technical or naming-related tags without reviewing their UX.
It does not generate arbitrary combinations of tags or modify exhaustive-search
checkpoints.

To spend more search effort on a saved experimental tree, use
`--refine-baseline PATH` with larger `--max-pool`, `--regions`, `--width`, or
`--lookahead` values. This mode saves a separate validated `candidate-tree.json`
and before/after metrics. `--mask-cache PATH` can reuse a previous run's
`current-masks.json`; the cache is accepted only when the question inputs match.

To search for a small sufficient tag set, run `scripts/minimize_tag_set.py` with
`--output` and `--mask-cache` pointing to a matching experiment cache. It tests
all unused labels as regional single-tag completions, coalescing equivalent
splits. `--prune-seed` can supply the earlier `all_tags_local-tree.json` to test
combinations by repeatedly deleting tags from successful regional trees. The
seed must preserve the published outer branches at the selected `--max-pool`
boundary. The default target is a maximum of 22 questions before the final
guess. A minimum-cover search minimizes shared tag labels across the measured
regional options; its completion status is recorded separately from the
unproven global minimum over all tree constructions. Candidate trees are
validated against every card record and saved outside the published bundle.

`scripts/refine_tag_set.py` independently tests deletions by rebuilding affected
regions with all remaining tags. Its optional `--swap-candidates` JSON array
tests replacing two selected labels with one alternative. `--allowlist` instead
evaluates one explicit JSON array of labels. `scripts/tag_set_frontier.py`
combines saved regional certificates from a minimization `--experiment` and
optional `--extra-seeds`, reporting validated small sets for several maximum
depth targets. These searches retain their scope and completion limits in the
reports; failed bounded rebuilds do not prove that a tag is globally necessary.

`scripts/experiment_tag_lookahead.py` runs a paired lookahead comparison with
`--output` and a matching `--mask-cache`. Defaults compare levels two and three
with candidate width six and exact completion at eight records, on the same
56 published boundary regions with routes above 20 questions. It compares
current questions, the recommended eight tags, and all unused tags, and tests
all distinct single-tag partitions on the six deepest sampled regions. Reports
subtract matched control gains when describing an increased tag advantage.
Each eight-tag deletion is also tested at both levels. Compatible saved and
shallower trees are retained; raw proposals are reported separately. More
levels can be passed with `--levels`, and `--singleton-regions` changes the
regional tag sample. The published game is not modified.

To review the adopted questions alongside their card assignments, run
`python3 scripts/build_tag_question_viewer.py`. This builds
`../decision-tree-analysis/question-review/viewer.html` as a self-contained
local viewer with embedded card text, the 13 adopted tag memberships, and the exact
yes/no card pools at every added question in the packaged tree. It also keeps
the four excluded categories available as clearly labeled reference groups. It
validates every card route and displayed split before writing the file. Choose
an actual tree occurrence or the entire dataset, search within the pool, or
look up any card to inspect its faces and tag assignments. `--tree PATH` can
instead show a historical experimental tree. Images load from Scryfall; card
text and classifications work offline.
Serve only this output directory with `python3 -m http.server 8766 --bind
127.0.0.1 --directory ../decision-tree-analysis/question-review` and open
`http://127.0.0.1:8766/viewer.html`, or open the HTML directly in a browser.

#### Question review decision — December 7, 2026

The user reviewed the proposed questions and rejected these four experimental
tags as unsuitable for coherent, consistently answerable player questions:

| Tag | Reason |
|---|---|
| `card-names` | Umbrella category with no single reliable yes/no wording. |
| `cycle` | Requires knowledge of other cards and set design. |
| `hate` | Broad and subjective classification of disruption and strategies. |
| `staple-with-sets-mechanic` | Requires subjective familiarity and set-mechanic knowledge. |

The same exclusion applies to the `naming-scheme` umbrella alias, which has
identical assignments to `card-names` in the pinned snapshot. Record these
decisions in `config/tag-question-review.json`. Practical follow-up experiments
must exclude these labels; existing unrestricted experiments remain historical
benchmarks and must not be treated as player-ready question sets. The four
remaining proposals at that point were `army-in-a-can`, `cast-trigger`,
`combat-trick`, and `prevent-attack`. The user subsequently approved building
and committing the 26-question recovery option, including its 13 additions.
Their approved wording and explanations are in `config/semantic-questions.json`;
the adopted option and the exclusions are recorded together in
`config/tag-question-review.json`. Other new replacements need independent
review rather than automatic approval based on their split scores.

In the controlled removal experiment (width six, three lookahead levels, exact
completion at eight records, affected published pools up to 128 records), the
historical eight-tag candidate has maximum depth 22 and 53 records above 20
questions. Removing all four rejected categories simultaneously leaves maximum
31 and 350 records above 20. A provisional mechanical replacement pool uses
12 added tags and reaches maximum 27 with 306 records above 20; adding the
specific `alliteration` name distinction uses 13 tags and reaches 26 with 285
records above 20. All candidates were validated against all 34,919 records.
These are achieved results, not global optimality bounds, and exclude the final
guess. Full reports are under
`../decision-tree-analysis/excluded-question-impact/`. The original removal
experiment did not change the packaged game. After approval, the 26-question
option was adopted into V2 as described above; V1 remains frozen.

The semantic configuration adds 50 questions from existing Oracle tags for
repeatable token categories, blocking triggers, alternative/additional casting
costs, draw engines, specific draw/discard patterns, graveyard destinations,
and top-of-library inspection. These use the existing tag loader. No new
Oracle-text parsers or taggers are used. General exact draw counts, token
power/toughness, and numbers of cards inspected are not inferred from missing
or incomplete metadata. Related-token links alone are not treated as proof
that a card creates a particular token.

Try bounded combinations during saved-tree improvement with:

```sh
python3 scripts/pipeline.py improve --property-combinations
```

At each remaining card pool, this optionally generates “and”/“or” groups of
keywords, types/supertypes, and subtypes from the existing structured metadata.
It discards constant and equivalent property masks, retains up to 12 varying
atoms per category by split balance, and uses a beam of eight to expand groups
of two or three terms. It emits at most eight candidates per conjunction per
category (48 total), then deduplicates them against the existing splits.
Pools that already have every possible partition skip combination generation.
Question text and executable `card_test` metadata are saved only in selected
tree nodes; these combinations do not enlarge the static question pool.

This is a bounded heuristic, not an exhaustive search over combinations.
The existing six-candidate, two-level look-ahead limits still apply. It can
improve how existing distinctions are combined, but cannot distinguish cards
that answer every underlying property identically. Added tags can supply new
distinctions. Fresh greedy and exhaustive-search experiments retain their
existing candidate policies; the new option is specific to saved-tree
look-ahead improvement. Saved tests can be routed and validated independently
of whether new combination generation is enabled.

Build from the card data and newest local Tagger snapshot:

```sh
python3 scripts/pipeline.py build
```

For a reproducible build pinned to a particular Tagger snapshot:

```sh
python3 scripts/pipeline.py build --snapshot data/snapshots/oracle-tags-snapshot-YYYYMMDD-HHMMSSZ.json
```

The build performs all of the following:

1. Loads the Oracle Cards dump.
2. Excludes tokens and other non-deck game pieces.
3. Loads the curated tags in `config/semantic-questions.json` from the selected Tagger snapshot.
4. Generates the card-property decision tree.
5. Adds deterministic word/alphabetical tiebreakers to semantic dead ends.
6. Simulates every included card through the finished tree and rejects incorrect routes.
7. Writes the compact V2 browser assets to the repository root for GitHub Pages, preserving V1.
8. Verifies every result name and image lookup used by the browser.

To verify the already-built root site without rebuilding:

```sh
python3 scripts/pipeline.py verify
```

## Refresh options

The pipeline provides these repeatable workflows:

| Command | Result |
|---|---|
| `python3 scripts/pipeline.py refresh` | Download fresh Oracle Cards and Tagger data, then build and verify. |
| `python3 scripts/pipeline.py refresh-tags` | Keep the current card dump, download fresh Tagger data, then build and verify. |
| `python3 scripts/pipeline.py build` | Build with the current card dump and newest local Tagger snapshot. |
| `python3 scripts/pipeline.py build --snapshot FILE` | Build with an explicitly selected Tagger snapshot. |
| `python3 scripts/pipeline.py verify` | Verify the root GitHub Pages artifacts without rebuilding. |
| `python3 scripts/pipeline.py serve` | Serve the repository-root site at `http://localhost:8000`. |
| `python3 scripts/pipeline.py serve --port 9000` | Serve locally on a different port. |

## Repository structure

```text
config/              Maintained question and tag configuration
data/                Downloaded datasets and reproducible snapshots
scripts/             Download, analysis, build, and verification tools
build/               Generated decision tree and build reports
index.html            GitHub Pages entry point
*.json                Compact browser assets generated for GitHub Pages
```

`build/` and the large files under `data/` are generated or downloaded and intentionally ignored by Git. The root browser assets are intended to be committed so GitHub Pages can serve them directly.

## Files and generated output

Maintained project files:

- `index.html` — browser UI and GitHub Pages entry point;
- `scripts/generate_tree.py` — filtering, questions, tree generation, routing validation, and name fallback generation;
- `config/semantic-questions.json` — reviewed Tagger labels and player-facing question wording;
- `scripts/fetch_card_data.py` — official Scryfall Oracle Cards downloader;
- `scripts/fetch_oracle_tags.py` — timestamped Tagger downloader;
- `scripts/pipeline.py` — refresh, build, verification, packaging, and local hosting commands.

Downloaded inputs:

- `data/card-data.json` — current Oracle Cards payload;
- `data/card-data.metadata.json` — card-download provenance;
- `data/snapshots/oracle-tags-snapshot-*.json` — pinned Oracle-tag snapshots.

Generated output:

- `build/decision-tree-v2.json` — complete V2 two-phase decision tree;
- `build/build-metrics-v2.json` — V2 semantic coverage, depth, fallback, and tag-use metrics;
- `build/tag-opportunities.json` — optional unused-tag ranking produced by `scripts/analyze_tag_opportunities.py`;
- `decision-tree-v2.json` — V2 root decision tree fetched by the browser;
- `card-data-v2.json` — V2 compact root card lookup fetched by the browser;
- `build-metrics-v2.json` — V2 root build metrics;
- `build-info-v2.json` — V2 input hashes and build provenance.

The corresponding root files without `-v2` are the frozen V1 bundle.

The 150+ MB source card dump remains in `data/card-data.json` and is not committed. The root `card-data-v2.json` is a compact lookup containing only the names, type information, and image URLs needed by the UI.

## Publishing to GitHub Pages

Configure GitHub Pages to deploy from the repository's primary branch and select **`/ (root)`** as the folder. The required `index.html`, `.nojekyll`, and compact JSON assets are all written at that level.

Before publishing, rebuild or verify the bundle:

```sh
python3 scripts/pipeline.py build
python3 scripts/pipeline.py verify
```

Commit the generated root assets along with `index.html`. Their paths are relative, so the game works both at a user site such as `username.github.io` and at a project site such as `username.github.io/repository-name/`.

## Troubleshooting

### SSL certificate failure

Use the default curl transport explicitly:

```sh
python3 scripts/pipeline.py refresh --transport curl
```

No local certificate changes are required.

### Tagger download fails with 401, 403, or 404

The Tagger endpoint is undocumented and may have changed or become unavailable. Existing timestamped snapshots remain usable:

```sh
python3 scripts/pipeline.py build --snapshot data/snapshots/oracle-tags-snapshot-YYYYMMDD-HHMMSSZ.json
```

### Port 8000 is already in use

Choose another local port:

```sh
python3 scripts/pipeline.py serve --port 9000
```

### Confirm which data produced the site

Inspect `build-info-v2.json` for V2 or `build-info.json` for V1. These record the Tagger snapshot filename, build time, and SHA-256 hashes for the card dump, tag snapshot, semantic configuration, and generator.
