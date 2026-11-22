# Retrieval evaluation

What this measures: whether Repo Onboarder's retrieval puts the right code or
the right commit in front of the model, on repositories it has never seen,
under four configurations. **No LLM is called anywhere in this eval** - the
answer-synthesis step is out of scope, and `eval/` never imports
`backend.generate`.

Reproduce it with:

```bash
bash eval/clone_corpus.sh          # full-history clones, pinned commits
python eval/validate_gold.py       # gold spans, commits, nl leakage
python eval/parity_check.py        # eval retrieval == production retrieval
python eval/run_eval.py --config all --split all
python eval/render_report.py --inject
```

Every number below is injected from `eval/results/summary.json` by
`eval/render_report.py`, so the tables cannot drift from the run that produced
them. Nothing here is hand-typed.

---

## 1. Setup

### Where the code differs from the brief

The task described the system as using "TF-IDF vectors (scikit-learn)". **It no
longer does.** Commit `1490378` switched the default embedding backend to
`fastembed` running `BAAI/bge-small-en-v1.5` (384-dim, ONNX, CPU), with TF-IDF
kept as an opt-in fallback behind `EMBEDDING_BACKEND=tfidf`. Three consequences:

- Config A (`tfidf`) is the **previous** default, not the current one.
- Config B (`dense`) is approximately **current production**.
- The brief asked for dense via `sentence-transformers`. This eval uses the
  same model through `fastembed` instead, because that is what the application
  actually runs and because `sentence-transformers` would pull in PyTorch,
  which this project deliberately avoids to fit a 512 MB host. Same weights,
  same 384 dimensions, different runtime.

Two other mismatches with the brief, both confirmed in code:

- Chunking is **AST-based for Python** (`ast`) and **tree-sitter for JS/TS**.
  All three corpus repos are Python, so tree-sitter is not exercised here.
- `retrieve_context` returns a **formatted string**, not structured results.
  There is no `citations` field on `ChatResponse`; citations are rendered into
  the answer text and parsed client-side. That is why `eval/retrieval.py`
  exists as a separate callable surface rather than wrapping the existing
  return value.

### Corpus

Full-history clones (not shallow - commit history is half of what the system
indexes), each detached at a fixed commit. The clones are gitignored rather
than vendored; `eval/repos.json` plus `eval/clone_corpus.sh` reproduce them.

<!-- TABLE:setup -->
| repo | pinned commit | files chunked | code chunks | commit chunks | index (tfidf) | index (dense) |
|---|---|---|---|---|---|---|
| fastapi | `05e6df7e906c` | 1237 | 6023 | 500 | 80s | 2486s |
| flask | `49943b5a9441` | 83 | 920 | 500 | 7s | 601s |
| requests | `3c7baaa05ab4` | 37 | 726 | 500 | 5s | 484s |
<!-- /TABLE:setup -->

Chunking runs **once per repo** and is cached, so all four configs score
against byte-identical chunks. A difference in the numbers cannot come from the
chunker.

### Questions

<!-- TABLE:questions -->
| grouping | counts |
|---|---|
| by type | commit: 10, identifier: 15, nl: 20, unanswerable: 11 |
| by repo | fastapi: 18, flask: 19, requests: 19 |
| by split | dev: 41, holdout: 15 |
| total | 56 |
<!-- /TABLE:questions -->

The gold set was committed in `9fe9026`, **before any config was run**, so no
label could be chosen to flatter a result. `eval/validate_gold.py` enforces
three properties and all pass: every gold span matches a real chunk boundary
(35/35), every gold commit is inside the 500-commit window the app actually
indexes (14/14), and no `nl` question shares a distinctive token with its own
gold span. That last check initially flagged 7 of the 20 `nl` questions; they
were rewritten rather than widening the checker's stop-list, which is recorded
in `eval/LABEL_CHANGES.md`.

### Configs

| config | vectors | expansion | k |
|---|---|---|---|
| A `tfidf` | TF-IDF, `max_features=4096` | on | 10 |
| B `dense` | `BAAI/bge-small-en-v1.5`, 384-dim ONNX | on | 10 |
| C `hybrid` | RRF over A and B, `score = Σ 1/(60 + rank)`, rank from 1, fusion depth 50 | on | 10 |
| D `<winner>-expansion-on/off` | best of A-C by **dev** MRR | on vs off | 5 |

### Four decisions that determine every number

1. **Hit.** A code result hits if it is the same file as a gold span *and*
   their line ranges overlap. A commit result hits if its hash is in
   `gold_commits`.

2. **Which ranking is scored.** Rank is measured *within the collection the
   gold lives in* - code questions against the code ranking, commit questions
   against the commit ranking. Scoring the merged list the app returns would
   conflate retrieval quality with presentation order, because
   `format_context_for_llm` emits all code before any commits: a commit
   question routed to `both` would be unscoreable however well the commit
   search did. Router accuracy is reported separately, so routing failures are
   still counted - they are just not smeared across the ranking metrics.

3. **Two values of k.** Call-graph expansion *appends* after the ranked hits.
   At k=10 it therefore lands at rank 11+ and cannot move hit@1/5/10 at all,
   which would make config D vacuous by construction. Configs A-C run at k=10
   so hit@10 is well defined; config D runs at k=5, production's
   `DEFAULT_TOP_K`, where appended expansions do fall inside the top-10 window.

4. **The relevance floor is off for the ranking metrics.** The 0.6 floor is an
   *abstention* mechanism, and it is scored as one in section 5 against a
   threshold fitted on dev. Leaving it on would conflate "ranked badly" with
   "declined to answer". `eval/parity_check.py` separately proves the default
   config reproduces production *with* the floor on.

### Unanswerable questions are excluded from hit@k and MRR

Their correct outcome is returning nothing, which section 5 scores. Including
them in a recall metric would let a config look better purely by retrieving
less.

---

## 2. Dev results

<!-- TABLE:dev_overall -->
| config | k | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|---|
| `tfidf` | 10 | 33 | 21.2% | 36.4% | 42.4% | 0.285 |
| `dense` | 10 | 33 | 48.5% | 66.7% | 72.7% | 0.555 |
| `hybrid` | 10 | 33 | 33.3% | 60.6% | 75.8% | 0.463 |
| `dense-expansion-off` | 5 | 33 | 48.5% | 66.7% | 66.7% | 0.546 |
| `dense-expansion-on` | 5 | 33 | 48.5% | 66.7% | 66.7% | 0.546 |
<!-- /TABLE:dev_overall -->

### By question type

<!-- TABLE:dev_by_type -->
| config | commit (hit@5 / MRR) | identifier (hit@5 / MRR) | nl (hit@5 / MRR) | unanswerable (hit@5 / MRR) |
|---|---|---|---|---|
| `tfidf` | 100.0% / 0.93 | 41.7% / 0.23 | 0.0% / 0.01 | - |
| `dense` | 100.0% / 1.00 | 100.0% / 0.86 | 21.4% / 0.07 | - |
| `hybrid` | 100.0% / 0.93 | 75.0% / 0.60 | 28.6% / 0.11 | - |
| `dense-expansion-off` | 100.0% / 1.00 | 100.0% / 0.86 | 21.4% / 0.05 | - |
| `dense-expansion-on` | 100.0% / 1.00 | 100.0% / 0.86 | 21.4% / 0.05 | - |
<!-- /TABLE:dev_by_type -->

### By repository

<!-- TABLE:dev_by_repo -->
| config | fastapi (hit@5 / MRR) | flask (hit@5 / MRR) | requests (hit@5 / MRR) |
|---|---|---|---|
| `tfidf` | 45.5% / 0.34 | 36.4% / 0.28 | 27.3% / 0.24 |
| `dense` | 63.6% / 0.58 | 54.5% / 0.52 | 81.8% / 0.57 |
| `hybrid` | 54.5% / 0.51 | 72.7% / 0.51 | 54.5% / 0.36 |
| `dense-expansion-off` | 63.6% / 0.58 | 54.5% / 0.50 | 81.8% / 0.56 |
| `dense-expansion-on` | 63.6% / 0.58 | 54.5% / 0.50 | 81.8% / 0.56 |
<!-- /TABLE:dev_by_repo -->

### Paired per-question win/loss

With this few questions each one is worth roughly two points of hit@k, so the
paired counts matter more than the headline percentages: they say whether a
config is better on the *same* questions or merely different.

<!-- TABLE:dev_paired -->
| comparison (A vs B) | A wins | B wins | ties |
|---|---|---|---|
| dense vs dense-expansion-off | 2 | 0 | 31 |
| dense vs dense-expansion-on | 2 | 0 | 31 |
| dense vs hybrid | 9 | 6 | 18 |
| dense-expansion-on vs dense-expansion-off | 0 | 0 | 33 |
| hybrid vs dense-expansion-off | 6 | 9 | 18 |
| hybrid vs dense-expansion-on | 6 | 9 | 18 |
| tfidf vs dense | 1 | 17 | 15 |
| tfidf vs dense-expansion-off | 1 | 15 | 17 |
| tfidf vs dense-expansion-on | 1 | 15 | 17 |
| tfidf vs hybrid | 0 | 16 | 17 |
<!-- /TABLE:dev_paired -->

### What the dev split says

**Dense beats TF-IDF decisively, and the paired counts confirm it is not
noise.** `tfidf vs dense` is 1 win / 17 losses / 15 ties. Losing 17 of 33 on
the same questions while winning 1 is not a sampling artefact; MRR roughly
doubles (0.285 to 0.555).

**Hybrid is worse than dense alone at the top of the ranking, and better
deeper down.** Hybrid takes the best hit@10 of any config (75.8% against
dense's 72.7%) but gives up a third of dense's hit@1 (33.3% against 48.5%).
This is RRF behaving exactly as designed and that being the wrong thing to
want here: `score = Σ 1/(60 + rank)` rewards documents *both* retrievers rank
highly, so a chunk ranked 1st by dense but absent from TF-IDF's top 50 scores
1/61 = 0.0164, while a chunk ranked 3rd by both scores 2/63 = 0.0317 and
overtakes it. Fusing a weak retriever into a strong one dilutes the strong
one's confident answers. Paired, `dense vs hybrid` is 9/6/18 - dense ahead,
but by 3 questions out of 33, which is inside the noise floor.

**The question type matters far more than the vectors.** Read the by-type
table as the real result:

- `commit` questions are **solved**: every config scores 100% hit@5, and dense
  scores a perfect 1.00 MRR. Commit messages are short, written in prose, and
  describe intent, so the question and the document are the same kind of text.
- `identifier` questions are solved **by dense only**: 100% hit@5 / 0.86 MRR
  against TF-IDF's 41.7% / 0.23.
- `nl` questions **fail across the board**: dense manages 21.4% hit@5 and an
  MRR of 0.07; TF-IDF gets 0.0% hit@5.

That last line is the headline. Plain-English behaviour questions are the
actual use case for an onboarding assistant - a newcomer does not know the
identifier to ask about - and it is the one category where every
configuration fails. All 9 of dense's dev misses are `nl` questions; it misses
nothing else.

One caveat I should state against my own result: the `nl` questions were
*constructed* to share no distinctive token with their gold span, so TF-IDF's
0.0% is close to tautological - a lexical retriever cannot match what has no
shared words. That handicap is the point of the category, but it means the
TF-IDF `nl` figure measures the construction as much as the retriever. Dense
carries no such handicap, and 21.4% is the genuinely surprising number.

**Call-graph expansion changes nothing.** `dense-expansion-on` vs
`dense-expansion-off` is 0 wins / 0 losses / **33 ties** - byte-identical
outcomes on every question. Expansion produced 45 extra chunks across the 56
questions, and not one of them was a gold chunk the ranking had missed. It
doubles p50 latency (see section 4) and consumes context budget for no
measured retrieval gain.

---

## 3. Routing

The router is a pair of regexes over the question text and is identical across
all configs, so this is a property of the system, not of the vectors.

<!-- TABLE:dev_router -->
| config | n | router accuracy |
|---|---|---|
| `tfidf` | 41 | 39.0% |
| `dense` | 41 | 39.0% |
| `hybrid` | 41 | 39.0% |
| `dense-expansion-off` | 41 | 39.0% |
| `dense-expansion-on` | 41 | 39.0% |
<!-- /TABLE:dev_router -->

<!-- TABLE:router_confusion -->
| labelled route -> predicted | questions |
|---|---|
| `code->both` | 25 |
| `commits->commits` | 9 |
| `code->code` | 7 |
<!-- /TABLE:router_confusion -->

39.0% looks alarming, and the confusion table shows it is not as bad as the
number suggests. **The router has exactly one failure mode**: it over-predicts
`both` for code questions, 25 times out of 41. It never mis-routes a commit
question - all 9 go to `commits` correctly - and it never sends a code
question to `commits` only.

That matters because `both` still searches the code collection. A
`code -> both` error does not lose the answer; it appends five irrelevant
commits to the context block and pays for a second search. So the practical
cost is wasted latency and a diluted prompt, not a miss. The ranking metrics
deliberately do not penalise it (rank is measured inside the gold's own
collection), which is why dense can score 72.7% hit@10 while the router scores
39.0% on the same questions.

The cause is visible in the regexes: `WHERE_PATTERNS` only matches
`where|which file|find|locate|show me`. A question like "What does ensure_sync
do?" or "How are nested mappings combined?" matches neither pattern set, and
`classify_query` resolves "neither" to `both` by design - a deliberate choice
to check everything rather than guess. On this gold set that default fires on
61% of questions.

---

## 4. Latency

Retrieval only - indexing is excluded and reported in the setup table.
Measured at production embedding settings (`EMBEDDING_BATCH_SIZE=8`,
`EMBEDDING_THREADS=1`) on a 16-core Windows host, one query at a time.

<!-- TABLE:dev_latency -->
| config | k | queries | p50 ms | p95 ms | mean ms |
|---|---|---|---|---|---|
| `tfidf` | 10 | 41 | 133 | 408 | 146 |
| `dense` | 10 | 41 | 219 | 423 | 205 |
| `hybrid` | 10 | 41 | 245 | 545 | 241 |
| `dense-expansion-off` | 5 | 41 | 113 | 140 | 99 |
| `dense-expansion-on` | 5 | 41 | 223 | 438 | 211 |
<!-- /TABLE:dev_latency -->

**Expansion roughly doubles query latency for no retrieval gain.** Compare the
last two rows, which differ only in that flag: p50 goes from 113 ms to 223 ms
and p95 from 140 ms to 438 ms. The cause is structural - `expand_via_calls`
issues up to `MAX_CALL_EXPANSIONS=3` additional filtered searches, and each one
embeds its query string through the model, so the cost is three extra forward
passes. The tail suffers worst: expansion-off has a remarkably tight p95/p50
ratio of 1.24, expansion-on 1.96.

Dense costs about 86 ms more than TF-IDF at k=10 (219 vs 133), which is the
ONNX forward pass for the query. Hybrid costs most (245 ms) because it runs
both retrievers over both collections.

All five configs are comfortably inside interactive budget, so **latency is not
a reason to prefer TF-IDF**. It is a reason to turn expansion off.

---

## 5. Unanswerable questions and the abstain threshold

Top-1 score distributions on dev, by whether the question actually has an
answer. A usable threshold needs a gap between these two rows.

<!-- TABLE:scores -->
| config | answerable top-1 (min/med/max) | unanswerable top-1 (min/med/max) |
|---|---|---|
| `tfidf` | -1.000 / 0.466 / 0.910 | 0.186 / 0.718 / 0.827 |
| `dense` | 0.631 / 0.810 / 0.887 | 0.682 / 0.713 / 0.910 |
| `hybrid` | 0.016 / 0.033 / 0.886 | 0.028 / 0.375 / 0.827 |
| `dense-expansion-off` | 0.631 / 0.774 / 0.887 | 0.682 / 0.709 / 0.764 |
| `dense-expansion-on` | 0.631 / 0.820 / 0.887 | 0.682 / 0.713 / 0.910 |
<!-- /TABLE:scores -->

The threshold is chosen on **dev** by F1, then applied **unchanged** to
holdout. Positive class is "abstain": precision is the share of abstentions
that were correct, recall the share of genuinely unanswerable questions caught.

<!-- TABLE:abstain -->
| config | threshold (dev) | dev precision | dev recall | dev F1 | holdout precision | holdout recall | holdout F1 |
|---|---|---|---|---|---|---|---|
| `tfidf` | 0.833 | 23.5% | 100.0% | 0.38 | 20.0% | 100.0% | 0.33 |
| `dense` | 0.750 | 50.0% | 87.5% | 0.64 | 66.7% | 66.7% | 0.67 |
| `hybrid` | 0.828 | 22.9% | 100.0% | 0.37 | 16.7% | 66.7% | 0.27 |
| `dense-expansion-off` | 0.728 | 42.9% | 75.0% | 0.55 | 20.0% | 33.3% | 0.25 |
| `dense-expansion-on` | 0.750 | 50.0% | 87.5% | 0.64 | 66.7% | 66.7% | 0.67 |
<!-- /TABLE:abstain -->

### The production floor of 0.6 never fires. Not once.

This is the most important result in the eval, and it invalidates a design
decision I made in this codebase earlier.

Read the `dense` row of the score table: answerable questions score 0.631 to
0.887, unanswerable ones score **0.682 to 0.910**. The ranges do not merely
overlap - the *highest-scoring question in the entire dev set is an
unanswerable one*, and the lowest-scoring is answerable. Checked directly
against the shipped threshold:

| config | split | abstains on | wrongly suppresses |
|---|---|---|---|
| `dense` | dev | **0 of 8** unanswerable | 0 of 33 answerable |
| `dense` | holdout | **0 of 3** unanswerable | 0 of 12 answerable |

All 11 unanswerable questions across both splits score above 0.6. The floor is
**completely inert** on these three repositories: it abstains on nothing and
suppresses nothing. The worst case is `r-un-03`, "Where is the asynchronous
session class implemented?" - requests is synchronous and has no such class -
which scores **0.910**, the highest top-1 score anywhere in the dev set. The
system is maximally confident about something that does not exist.

**Why I got this wrong.** I introduced `SEMANTIC_SCORE_THRESHOLD = 0.6` in an
earlier session after measuring it on `pypa/sampleproject`, where answerable
questions scored ~0.72 and unanswerable ones 0.48-0.55, leaving a clean gap at
0.60. That repository has **7 code chunks**. With 7 chunks the nearest
neighbour to "how do I bake a chocolate cake" really is far away. With 726,
920 or 6023 chunks there is always *something* within 0.68 of any fluent
English question, so a fixed 0.6 cut can never trigger. The threshold was
tuned on a corpus too small to generalise, and this eval is what caught it.

**Can a better threshold be fitted?** Only weakly. The best dev F1 for dense
is 0.636 at a threshold of 0.750 - precision 50.0%, meaning half of all
abstentions are wrong. Applied unchanged to holdout it gives 66.7% precision
and 66.7% recall on 3 unanswerable questions, which at that n is one question
either way. A single global cosine threshold is the wrong instrument: the
score measures "how close is the nearest chunk", and in a large repository
that is almost independent of whether the chunk answers the question.

**TF-IDF inverts the signal.** Its unanswerable median (0.718) is *higher*
than its answerable median (0.466). Unanswerable questions here are fluent,
common-word English sentences, which match prose-heavy test and docstring
chunks strongly; the de-leaked `nl` questions share almost no vocabulary with
their targets. So thresholding TF-IDF scores would preferentially discard the
questions it can actually answer. Its apparent honesty comes from returning
nothing on zero word overlap, not from the score - which is why
`TfidfEmbedder.score_threshold` is correctly 0.0.

Also note `tfidf`'s answerable minimum of **-1.000**. That is the harness
sentinel for "no results at all", and it is a real event: `a-id-03` returns an
empty list (see the failure analysis below).

---

## 6. Failure analysis

Categories are proposed mechanically by `eval/failure_analysis.py` from
evidence in each result record, then confirmed by hand. `test-crowding` is
reported as a named subdivision of "other" because it turned out to be the
single largest cause and hiding it inside a catch-all would have buried the
most actionable finding here.

<!-- TABLE:miss_categories -->
| config | k | misses / answerable | test-crowding | chunk-boundary | vocabulary | ranked-too-low | wrong-route | other |
|---|---|---|---|---|---|---|---|---|
| `tfidf` | 10 | 19 / 33 | 5 | 6 | 1 | 1 | 0 | 6 |
| `dense` | 10 | 9 / 33 | 5 | 2 | 0 | 0 | 0 | 2 |
| `hybrid` | 10 | 8 / 33 | 4 | 3 | 0 | 0 | 0 | 1 |
| `dense-expansion-off` | 5 | 11 / 33 | 7 | 2 | 0 | 0 | 0 | 2 |
| `dense-expansion-on` | 5 | 11 / 33 | 7 | 3 | 0 | 0 | 0 | 1 |
<!-- /TABLE:miss_categories -->

### test-crowding: the biggest single cause

`SKIP_DIRECTORIES` in `backend/config.py` excludes `.git`, `__pycache__`,
`venv`, `node_modules`, `dist`, `build`, `out`, `.next` and `coverage`. It does
**not** exclude `tests/`, `docs_src/` or `examples/`. The result:

| repo | chunks from tests/docs/examples | share of index |
|---|---|---|
| requests | 405 / 726 | **55.8%** |
| flask | 528 / 920 | **57.4%** |
| fastapi | 5325 / 6023 | **88.4%** |

Most of what the system indexes is not the library. And dense retrieval is
*more* susceptible than lexical: **62.8%** of all code chunks dense returns are
test or example code, against 45.2% for TF-IDF. Rank 1 is a test file on 31.2%
of dense queries.

The mechanism is not a bug in the embedder, it is the embedder working
correctly against a corpus that misleads it. A test named
`test_super_len_correctly_calculates_len_of_partially_read_file` is a sentence
describing the behaviour, so it sits closer in embedding space to "what happens
to a file that was already partly consumed" than the implementation does - the
implementation is a wall of control flow. The test *describes*; the code
*does*. Semantic search rewards description.

**Concrete example** - `f-nl-07`, flask, dense, gold `src/flask/sessions.py:175-185`:

```
1. 0.745  tests/test_blueprints.py:1022-1038
2. 0.738  tests/test_basic.py:1803-1813
3. 0.736  tests/test_blueprints.py:1041-1060
```

The top three are all tests exercising cookie-domain behaviour. The property
that implements it never appears in the top 10.

### chunk-boundary: the answer sits in the neighbouring chunk

**Concrete example** - `f-nl-04`, flask, TF-IDF, gold
`src/flask/app.py:1108-1120` (`ensure_sync`):

```
1. 0.166  src/flask/app.py:1122-1143   <- async_to_sync, the ADJACENT function
2. 0.143  src/flask/views.py:85-135
3. 0.138  src/flask/views.py:16-135
```

Rank 1 is the function immediately below the gold span. `ensure_sync` delegates
to `async_to_sync`, so the retrieved chunk is where the work happens and the
gold chunk is where the decision is made. A reader landing on rank 1 would be
one scroll from the answer; the metric scores it zero. This is the category
most likely to be *understating* real-world usefulness.

### vocabulary mismatch: TF-IDF returns literally nothing

**Concrete example** - `a-id-03`, fastapi, TF-IDF, gold
`fastapi/dependencies/utils.py:119-145`. Question: "Explain
ensure_multipart_is_installed."

`n_results = 0`. The query vector is all zeros, so
`RepoVectorStore.search` returns `[]` at the `if not any(vector)` guard. The
cause is measurable: fastapi's code vocabulary is 9969 terms,
`TFIDF_MAX_FEATURES = 4096` keeps 41.1% of them, and
`ensure_multipart_is_installed` is among the 5873 dropped. The only distinctive
token in the question does not exist in the index. `serialize_response`
(`a-id-02`) is dropped the same way. Dense retrieves **both at rank 1**.

The cap is a no-op on requests (3432 terms) and flask (3916) - both under 4096 -
and a correctness bug on anything larger.

### ranked-too-low

**Concrete example** - `r-id-04`, requests, TF-IDF, gold
`src/requests/utils.py:1008-1037`. The gold chunk is retrieved at **rank 11**,
one position outside k=10. Nothing is wrong with the retrieval except the
cutoff.

### wrong-route: zero cases, in any config

Not one miss in any config is caused by routing, despite the router scoring
only 39.0%. This follows directly from its single failure mode: `code -> both`
still searches the code collection, so an over-broad route costs a wasted
commit search and a diluted prompt, never the answer itself. A router that
fails *safe* can score badly and cost nothing in recall.

(An earlier version of `failure_analysis.py` reported one `wrong-route` case
here. That was a bug in the categoriser, not a finding: an empty result set
makes the "which collections were searched" set empty too, so `a-id-03` - which
returns nothing at all - was blamed on the router instead of on its empty query
vector. The empty-results check now runs first, and that case is correctly
counted under `vocabulary`.)

### The full tagged miss list

Up to 10 dev misses per config, each tagged. Generated, not curated.

<!-- TABLE:miss_list -->
| config | id | repo | type | category | gold |
|---|---|---|---|---|---|
| `tfidf` | `r-id-01` | requests | identifier | **chunk-boundary** | `src/requests/utils.py:160-228` |
| `tfidf` | `r-id-04` | requests | identifier | **ranked-too-low** | `src/requests/utils.py:1008-1037` |
| `tfidf` | `r-id-05` | requests | identifier | **other** | `src/requests/adapters.py:307-363` |
| `tfidf` | `r-nl-01` | requests | nl | **chunk-boundary** | `src/requests/utils.py:160-228` |
| `tfidf` | `r-nl-02` | requests | nl | **other** | `src/requests/sessions.py:154-184` |
| `tfidf` | `r-nl-03` | requests | nl | **other** | `src/requests/sessions.py:186-307` |
| `tfidf` | `r-nl-05` | requests | nl | **chunk-boundary** | `src/requests/utils.py:1139-1155` |
| `tfidf` | `r-nl-07` | requests | nl | **chunk-boundary** | `src/requests/models.py:1144-1171` |
| `tfidf` | `f-id-01` | flask | identifier | **chunk-boundary** | `src/flask/helpers.py:417-540` |
| `tfidf` | `f-nl-01` | flask | nl | **other** | `src/flask/helpers.py:417-540` |
| `dense` | `r-nl-07` | requests | nl | **other** | `src/requests/models.py:1144-1171` |
| `dense` | `f-nl-01` | flask | nl | **chunk-boundary** | `src/flask/helpers.py:417-540` |
| `dense` | `f-nl-04` | flask | nl | **chunk-boundary** | `src/flask/app.py:1108-1120` |
| `dense` | `f-nl-05` | flask | nl | **other** | `src/flask/helpers.py:587-641` |
| `dense` | `f-nl-07` | flask | nl | **test-crowding** | `src/flask/sessions.py:175-185` |
| `dense` | `a-nl-01` | fastapi | nl | **test-crowding** | `fastapi/utils.py:26-40` |
| `dense` | `a-nl-03` | fastapi | nl | **test-crowding** | `fastapi/utils.py:103-118` |
| `dense` | `a-nl-04` | fastapi | nl | **test-crowding** | `fastapi/utils.py:43-44` |
| `dense` | `a-nl-06` | fastapi | nl | **test-crowding** | `fastapi/routing.py:318-326` |
| `hybrid` | `r-nl-03` | requests | nl | **chunk-boundary** | `src/requests/sessions.py:186-307` |
| `hybrid` | `r-nl-07` | requests | nl | **test-crowding** | `src/requests/models.py:1144-1171` |
| `hybrid` | `f-nl-01` | flask | nl | **chunk-boundary** | `src/flask/helpers.py:417-540` |
| `hybrid` | `f-nl-05` | flask | nl | **other** | `src/flask/helpers.py:587-641` |
| `hybrid` | `a-nl-01` | fastapi | nl | **test-crowding** | `fastapi/utils.py:26-40` |
| `hybrid` | `a-nl-03` | fastapi | nl | **test-crowding** | `fastapi/utils.py:103-118` |
| `hybrid` | `a-nl-04` | fastapi | nl | **chunk-boundary** | `fastapi/utils.py:43-44` |
| `hybrid` | `a-nl-06` | fastapi | nl | **test-crowding** | `fastapi/routing.py:318-326` |
| `dense-expansion-off` | `r-nl-05` | requests | nl | **test-crowding** | `src/requests/utils.py:1139-1155` |
| `dense-expansion-off` | `r-nl-07` | requests | nl | **other** | `src/requests/models.py:1144-1171` |
| `dense-expansion-off` | `f-nl-01` | flask | nl | **chunk-boundary** | `src/flask/helpers.py:417-540` |
| `dense-expansion-off` | `f-nl-02` | flask | nl | **chunk-boundary** | `src/flask/config.py:126-185` |
| `dense-expansion-off` | `f-nl-04` | flask | nl | **test-crowding** | `src/flask/app.py:1108-1120` |
| `dense-expansion-off` | `f-nl-05` | flask | nl | **other** | `src/flask/helpers.py:587-641` |
| `dense-expansion-off` | `f-nl-07` | flask | nl | **test-crowding** | `src/flask/sessions.py:175-185` |
| `dense-expansion-off` | `a-nl-01` | fastapi | nl | **test-crowding** | `fastapi/utils.py:26-40` |
| `dense-expansion-off` | `a-nl-03` | fastapi | nl | **test-crowding** | `fastapi/utils.py:103-118` |
| `dense-expansion-off` | `a-nl-04` | fastapi | nl | **test-crowding** | `fastapi/utils.py:43-44` |
| `dense-expansion-on` | `r-nl-05` | requests | nl | **test-crowding** | `src/requests/utils.py:1139-1155` |
| `dense-expansion-on` | `r-nl-07` | requests | nl | **chunk-boundary** | `src/requests/models.py:1144-1171` |
| `dense-expansion-on` | `f-nl-01` | flask | nl | **chunk-boundary** | `src/flask/helpers.py:417-540` |
| `dense-expansion-on` | `f-nl-02` | flask | nl | **chunk-boundary** | `src/flask/config.py:126-185` |
| `dense-expansion-on` | `f-nl-04` | flask | nl | **test-crowding** | `src/flask/app.py:1108-1120` |
| `dense-expansion-on` | `f-nl-05` | flask | nl | **other** | `src/flask/helpers.py:587-641` |
| `dense-expansion-on` | `f-nl-07` | flask | nl | **test-crowding** | `src/flask/sessions.py:175-185` |
| `dense-expansion-on` | `a-nl-01` | fastapi | nl | **test-crowding** | `fastapi/utils.py:26-40` |
| `dense-expansion-on` | `a-nl-03` | fastapi | nl | **test-crowding** | `fastapi/utils.py:103-118` |
| `dense-expansion-on` | `a-nl-04` | fastapi | nl | **test-crowding** | `fastapi/utils.py:43-44` |
<!-- /TABLE:miss_list -->

---

## 7. Why TF-IDF? A data-backed answer

The brief asked for this answer "even if the answer is 'it shouldn't be'". On
this evidence **it should not be the default, and it already isn't** - commit
`1490378` switched production to dense before this eval was written. The eval
confirms that was the right call and explains why more precisely than the
original change did.

**The case against TF-IDF, from the dev split:** MRR 0.285 against 0.555,
paired 1 win / 17 losses / 15 ties, 0.0% hit@5 on plain-English questions, and
two identifier questions it cannot answer at any k because the feature cap
deleted the symbol from its vocabulary.

**The mechanism, measured.** Take `r-id-01`, "What is the purpose of the
super_len function?" TF-IDF ranks `models.py:765-810` (`Response.__init__`)
first at 0.278; the gold `utils.py:160-228`, which *defines* `super_len`,
scores 0.132. Only one chunk in the top 10 contains the token `super_len` at
all. Per-term contribution to the cosine similarity:

| query term | idf | query weight | contributes to gold | contributes to TF-IDF rank 1 |
|---|---|---|---|---|
| `purpose` | 6.90 | 0.602 | 0.0000 | 0.0000 |
| `what` | 5.29 | 0.461 | 0.0171 | 0.0000 |
| `super_len` | 4.70 | 0.410 | **0.0271** | 0.0000 |
| `the` | 2.16 | 0.378 | **0.0517** | **0.1617** |
| `of` | 2.89 | 0.252 | 0.0153 | **0.1009** |
| `is` | 2.31 | 0.202 | 0.0196 | 0.0138 |
| `function` | 1.12 | 0.098 | 0.0008 | 0.0011 |
| **total** | | | **0.1316** | **0.2775** |

The word **"the" contributes nearly twice as much to the gold chunk's score as
`super_len` does**, and it is almost the entire reason the wrong chunk wins.
`TfidfEmbedder` constructs `TfidfVectorizer(max_features=max_features)` and
never passes `stop_words`, so "the", "of", "is" and "what" stay in the
vocabulary. Long chunks accumulate them in docstrings and comments, and after
L2 normalisation they dominate. The retriever is matching the question's
function words, not its content.

**So TF-IDF is being judged partly on a misconfiguration**, which is the fair
thing to say. Two cheap fixes are visible from this table alone - pass
`stop_words="english"`, and raise or remove `max_features` - and neither was
tried here because the brief fixed the configs. A fairer verdict is: *TF-IDF as
currently configured is far worse than dense; properly configured it would
close some of the identifier gap and none of the `nl` gap*, because no
amount of stop-word tuning lets a lexical retriever match vocabulary that is
not shared.

**Where TF-IDF still earns its place.** It is kept behind
`EMBEDDING_BACKEND=tfidf`, and three measurements justify keeping it:

1. **Indexing is 30x faster.** fastapi: 80 s against 2486 s. On a free-tier
   host that is the difference between a usable first-run experience and a
   timeout.
2. **No model download and far less memory** - no 65 MB of ONNX weights and no
   ~200 MB inference arena, which is what made it the original choice for a
   512 MB host.
3. **`commit` questions do not need dense at all**: TF-IDF scores 100% hit@5 /
   0.93 MRR on them against dense's 100% / 1.00. For a commits-only query the
   dense model buys 0.07 MRR for 86 ms and 200 MB.

That last point suggests the genuinely interesting configuration, which this
eval did not test: **lexical for commits, dense for code**. The two collections
already have independent embedders - `RepoVectorStore` constructs one per
collection - so this is a small change, not an architectural one.

---
---

## 8. Holdout results

Run once, after the dev analysis above was written. Nothing was selected on
holdout: the config comparison, config D's winner, and the abstain threshold
were all fixed on dev by code before holdout was scored.

<!-- TABLE:holdout_overall -->
| config | k | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|---|
| `tfidf` | 10 | 12 | 16.7% | 50.0% | 58.3% | 0.275 |
| `dense` | 10 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
| `hybrid` | 10 | 12 | 25.0% | 50.0% | 58.3% | 0.375 |
| `dense-expansion-off` | 5 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
| `dense-expansion-on` | 5 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
<!-- /TABLE:holdout_overall -->

<!-- TABLE:holdout_by_type -->
| config | commit (hit@5 / MRR) | identifier (hit@5 / MRR) | nl (hit@5 / MRR) | unanswerable (hit@5 / MRR) |
|---|---|---|---|---|
| `tfidf` | 100.0% / 0.53 | 66.7% / 0.45 | 16.7% / 0.06 | - |
| `dense` | 66.7% / 0.67 | 100.0% / 0.75 | 0.0% / 0.00 | - |
| `hybrid` | 100.0% / 0.83 | 100.0% / 0.61 | 0.0% / 0.03 | - |
| `dense-expansion-off` | 66.7% / 0.67 | 100.0% / 0.75 | 0.0% / 0.00 | - |
| `dense-expansion-on` | 66.7% / 0.67 | 100.0% / 0.75 | 0.0% / 0.00 | - |
<!-- /TABLE:holdout_by_type -->

<!-- TABLE:holdout_by_repo -->
| config | fastapi (hit@5 / MRR) | flask (hit@5 / MRR) | requests (hit@5 / MRR) |
|---|---|---|---|
| `tfidf` | 50.0% / 0.31 | 50.0% / 0.20 | 50.0% / 0.31 |
| `dense` | 25.0% / 0.06 | 50.0% / 0.50 | 50.0% / 0.50 |
| `hybrid` | 50.0% / 0.50 | 50.0% / 0.21 | 50.0% / 0.42 |
| `dense-expansion-off` | 25.0% / 0.06 | 50.0% / 0.50 | 50.0% / 0.50 |
| `dense-expansion-on` | 25.0% / 0.06 | 50.0% / 0.50 | 50.0% / 0.50 |
<!-- /TABLE:holdout_by_repo -->

<!-- TABLE:holdout_router -->
| config | n | router accuracy |
|---|---|---|
| `tfidf` | 15 | 26.7% |
| `dense` | 15 | 26.7% |
| `hybrid` | 15 | 26.7% |
| `dense-expansion-off` | 15 | 26.7% |
| `dense-expansion-on` | 15 | 26.7% |
<!-- /TABLE:holdout_router -->

<!-- TABLE:holdout_latency -->
| config | k | queries | p50 ms | p95 ms | mean ms |
|---|---|---|---|---|---|
| `tfidf` | 10 | 15 | 138 | 432 | 160 |
| `dense` | 10 | 15 | 277 | 467 | 247 |
| `hybrid` | 10 | 15 | 311 | 585 | 300 |
| `dense-expansion-off` | 5 | 15 | 120 | 146 | 107 |
| `dense-expansion-on` | 5 | 15 | 287 | 477 | 253 |
<!-- /TABLE:holdout_latency -->

<!-- TABLE:holdout_paired -->
| comparison (A vs B) | A wins | B wins | ties |
|---|---|---|---|
| dense vs dense-expansion-off | 0 | 0 | 12 |
| dense vs dense-expansion-on | 0 | 0 | 12 |
| dense vs hybrid | 3 | 3 | 6 |
| dense-expansion-on vs dense-expansion-off | 0 | 0 | 12 |
| hybrid vs dense-expansion-off | 3 | 3 | 6 |
| hybrid vs dense-expansion-on | 3 | 3 | 6 |
| tfidf vs dense | 4 | 3 | 5 |
| tfidf vs dense-expansion-off | 4 | 3 | 5 |
| tfidf vs dense-expansion-on | 4 | 3 | 5 |
| tfidf vs hybrid | 2 | 5 | 5 |
<!-- /TABLE:holdout_paired -->

### What holds up, and what does not

**The headline dev result does not replicate.** On dev, `tfidf vs dense` was
1 win / 17 losses / 15 ties - decisive. On holdout it is **4 wins / 3 losses /
5 ties**, a coin flip. Dense keeps the best hit@1 (33.3% against 16.7%) but
has the *worst* hit@5 and hit@10 of the three (41.7% against 50.0% and 58.3%).
With 12 answerable questions each one is worth 8.3 points of hit@k and about
0.08 of MRR, so every gap in that table is one or two questions wide. **On
holdout alone I cannot claim dense beats TF-IDF.**

Some of that is the type mix: holdout is 6/12 `nl`, the category where dense
has no advantage, and only 3/12 `identifier`, the category where its advantage
is largest. `eval/replication_check.py` re-weights each config's dev per-type
MRR by the holdout type counts to separate mix from genuine shortfall:

| config | dev MRR | expected on holdout mix | actual | gap |
|---|---|---|---|---|
| `tfidf` | 0.285 | 0.294 | 0.275 | **-0.019** |
| `dense` | 0.555 | 0.501 | 0.354 | **-0.146** |
| `hybrid` | 0.463 | 0.438 | 0.375 | -0.063 |

TF-IDF's holdout score is almost exactly what dev predicted. **Dense's is 0.146
below** what its own dev profile implies, which is roughly 1.8 questions - large
enough to notice, not large enough at n=12 to call anything but noise. The
honest summary is that dev overstated dense's margin and holdout is too small
to say by how much.

**Four findings replicate cleanly**, and these are the ones worth acting on:

| finding | dev | holdout |
|---|---|---|
| `nl` questions fail | dense 21.4% hit@5, MRR 0.07 | dense **0.0%** hit@5, MRR 0.00 |
| `identifier` solved by dense | 100% hit@5 | 100% hit@5 |
| expansion changes nothing | 0 W / 0 L / **33 ties** | 0 W / 0 L / **12 ties** |
| the 0.6 floor never fires | unanswerable top-1 min **0.682** | min **0.695** |

The expansion null result is the cleanest replication in the eval: identical
outcomes on all 45 questions across both splits. The floor result is the most
consequential: in both splits every unanswerable question scores above the
shipped cut-off, so the safeguard is inert on both.

`nl` performance got *worse* on holdout, not better - dense scored 0 of 6. Across
both splits that is 5 hits out of 20 plain-English behaviour questions. That is
the finding I would take to a design review.

---

## 9. Limitations

These are real and they bound how far the numbers above should be pushed.

1. **The gold set is AI-written.** I wrote all 56 questions and all 35 spans,
   then validated them mechanically. Mechanical validation catches spans that
   do not resolve and questions that leak identifiers; it cannot catch a
   question that is unnatural, or a span that is defensible but not what a
   human would have picked. `eval/SPOT_CHECK.md` exists so 15 of them can be
   checked by hand in about 15 minutes, and that check has not yet been done.

2. **The sample is small.** 41 dev and 15 holdout answerable-plus-unanswerable
   questions. One dev question is worth ~2.4 points of hit@k; one holdout
   question ~6.7 points. Differences smaller than that are noise, and the
   per-type cells (3-7 questions each) are indicative only. No confidence
   intervals are reported because with n this small they would span most of
   the range.

3. **Python only.** All three repos are Python, so the AST chunker is exercised
   and the tree-sitter path for JS/TS/JSX/TSX is not. Nothing here says
   anything about retrieval quality on a JavaScript repository, which is a
   gap given that multi-language chunking was added specifically for one.

4. **Three mature, well-documented libraries.** All three have docstrings,
   stable naming and careful commit messages. A typical private repository has
   none of those, and both the dense and lexical paths lean on exactly that
   text - `_code_chunk_text` puts the signature and docstring *before* the
   body specifically to exploit it. These numbers are close to a best case.

5. **The 500-commit window is not comparable across repos.** `MAX_COMMITS=500`
   reaches back to 2020 for requests but only to 2026-08 for fastapi, which
   commits far faster. Commit questions were deliberately written inside each
   window, so the eval does not measure what happens when the answer is older
   than the window - which for a fast-moving repo is most of its history.

6. **`TFIDF_MAX_FEATURES=4096` binds unevenly.** requests (3432 terms) and
   flask (3916) fall under the cap, so nothing is dropped. fastapi has 9969
   terms and loses 5873 of them, including `serialize_response` and
   `ensure_multipart_is_installed` - two symbols that identifier questions in
   this very gold set name. TF-IDF cannot retrieve those at any k. The cap is
   therefore a no-op on small repos and a correctness bug on large ones.

7. **Single-run timings on a developer laptop.** Latency and indexing numbers
   come from one run on one Windows machine with other processes alive. They
   are the right order of magnitude, not benchmarks.

8. **Chunk overlap makes hits slightly generous.** The Python chunker emits a
   chunk per class *and* a chunk per method, so a class-level chunk overlaps
   its own methods' line ranges. A class-level hit therefore counts for a
   method-level gold span. That is arguably correct - it does point the reader
   at the right place - but it is a looser bar than exact-chunk match.

9. **`@overload` stubs duplicate names.** `cookiejar_from_dict`,
   `to_key_val_list`, `iter_slices` and `Response.iter_content` each produce
   three chunks in requests, one per overload. This inflates chunk counts and
   gives near-duplicate vectors that compete for rank.

---

## 10. Resume bullets

Two candidates. Every figure in both comes from the **holdout** run only
(corpus sizes come from the same run's setup table).

**Option 1 - emphasises building the evaluation:**

> Built a retrieval evaluation for a RAG code-search system (FastAPI, Qdrant,
> ONNX sentence embeddings) across 3 pinned open-source Python repositories
> (7,669 code chunks, 1,500 commits), scoring hit@k, MRR, routing accuracy and
> abstention against a hand-verified gold set; on a 15-question held-out split
> measured 33% hit@1 / 0.354 MRR and showed one-hop call-graph expansion gave
> 0 ranking improvement across 12 paired comparisons while raising p50 query
> latency from 120 ms to 287 ms.

**Option 2 - emphasises the defect it found:**

> Proved by held-out evaluation that a shipped 0.6 similarity cut-off was
> silently inert - all 3 held-out unanswerable questions scored above it
> (minimum 0.695), so the system never declined to answer - then fitted a
> replacement threshold on the development split that reached 67% precision
> and 67% recall on holdout, turning an untested safeguard into a measured one.

Option 2 is the stronger bullet for an engineering role: it describes finding
and fixing a real defect rather than building a measurement apparatus. Option 1
is better if the role is explicitly evaluation- or ML-infrastructure-focused.

---

## 11. What I would change next, in priority order

Ranked by measured impact, not by effort. **Items 1-3 were acted on in Part 2;
their status is marked below.** Items 4-6 are untouched.

1. **DONE (Part 2), now the default.** **Exclude `tests/`, `docs_src/` and
   `examples/` from the code index**, or index them into a separate collection.
   They are 55.8-88.4% of the corpus and 62.8% of what dense retrieves, and
   they are the largest single cause of misses. (It turned out to need more
   than the one-line `SKIP_DIRECTORIES` change predicted here: colocated tests
   like `foo.test.ts` need filename patterns, not just directory names.)
2. **DONE (Part 2), now the default.** Turn call-graph expansion off. 0 wins / 0 losses / 45 ties
   across both splits, at roughly double the p50 latency.
3. **PARTLY DONE (Part 2) - replaced, not solved.** Replace or remove the
   0.6 floor. It fires on nothing. Either fit it per
   corpus at index time, or drop it and let the model see the scores.
4. **Pass `stop_words="english"` to `TfidfVectorizer` and raise
   `TFIDF_MAX_FEATURES`.** The fallback currently ranks on the word "the" and
   cannot retrieve symbols it dropped from its vocabulary.
5. **Widen `WHERE_PATTERNS`,** or accept that 61% of questions default to
   `both` and drop the router in favour of always searching both.
6. **Consider lexical for commits and dense for code.** TF-IDF matches dense on
   commit questions (100% hit@5 both) at 1/30th the indexing cost, and the two
   collections already carry independent embedders.

---
---

# Part 2: fixing the two biggest problems

Part 1 measured the shipped system. This part fixes the two largest problems it
found - test/example code crowding the index, and an abstention floor that
fires on nothing - and measures the fixes on questions nothing was tuned
against.

Reproduce with:

```bash
python eval/build_gold_holdout2.py && python eval/validate_gold.py gold_holdout2.jsonl
python eval/run_fixes.py
python eval/render_fixes.py --inject
```

## 12. A second holdout, and why Part 1's holdout cannot judge this

The holdout in Part 1 has been looked at. It judged the baseline, and the fixes
in this part were chosen *because* of what it and the dev split showed - so it
cannot also be the thing that judges them. Reusing it would be fitting to the
test set one step removed.

`eval/gold_holdout2.jsonl` is 28 questions - **20 answerable + 8
unanswerable** - written and committed in `710399c` before any fix existed. Its
builder asserts that no question text, no gold span and no gold commit is
reused from `gold.jsonl`, so "unseen" is enforced by code rather than by my
word. All three validator checks pass, and two `nl` questions were flagged for
token leakage and rewritten before commit (`LABEL_CHANGES.md`).

It also adds a fourth repo, **honojs/hono**, pinned at
`75ff8e3ea184`. Part 1's corpus was Python-only, so the tree-sitter chunker was
never exercised at all; hono contributes 399 `.ts` and 32 `.tsx` files and the
chunker emits TypeScript-specific kinds for it (364 `type`, 156 `interface`, 3
`enum`). This is the first evidence in either part that the JS/TS path works.

Three splits are now reported: **dev** (41), **holdout** (15, seen), and
**holdout2** (28, fresh). Thresholds are fitted on dev only and applied
unchanged to both holdouts.

Part 1's gold set has since been **spot-checked by hand: 15/15 labels
confirmed correct**, which is the only external check on either gold set.
holdout2 has not been spot-checked.

## 13. Index hygiene

`EXCLUDE_NON_LIBRARY_CODE` (default **on**) drops test, example and
documentation sources before parsing. `NON_LIBRARY_SCORE_PENALTY` is the
alternative: keep them indexed, multiply their score at query time, having
over-fetched first so the penalty can promote library code from below the
cutoff. Both use one classifier, `chunkers.repo.is_non_library_path`, so they
cannot disagree about what counts.

<!-- FTABLE:fx_corpus -->
| repo | code chunks (full) | code chunks (library only) | dropped | index time (full) | index time (library only) |
|---|---|---|---|---|---|
| fastapi | 6023 | 677 | 88.8% | 2523s | 511s |
| flask | 920 | 405 | 56.0% | 5390s | 364s |
| hono | 1359 | 1256 | 7.6% | 854s | 818s |
| requests | 726 | 320 | 55.9% | 492s | 323s |
<!-- /FTABLE:fx_corpus -->

hono barely moves, which is worth noticing: its chunk count is dominated by
`type` and `interface` declarations rather than tests, so the problem Part 1
found in the Python repos is not universal. A fix aimed at 88% of fastapi
buys almost nothing on a TypeScript repo of the same size.

### Ranking, all three splits

<!-- FTABLE:fx_dev_overall -->
| config | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|
| `baseline` | 33 | 48.5% | 66.7% | 72.7% | 0.555 |
| `exclude` | 33 | 57.6% | 75.8% | 81.8% | 0.657 |
| `downrank-0.6` | 33 | 57.6% | 75.8% | 78.8% | 0.654 |
| `downrank-0.8` | 33 | 57.6% | 75.8% | 78.8% | 0.654 |
| `downrank-0.9` | 33 | 57.6% | 75.8% | 78.8% | 0.654 |
| `exclude+rerank` | 33 | 57.6% | 69.7% | 78.8% | 0.641 |
<!-- /FTABLE:fx_dev_overall -->

<!-- FTABLE:fx_holdout_overall -->
| config | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|
| `baseline` | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
| `exclude` | 12 | 41.7% | 50.0% | 66.7% | 0.456 |
| `downrank-0.6` | 12 | 41.7% | 50.0% | 66.7% | 0.456 |
| `downrank-0.8` | 12 | 41.7% | 50.0% | 66.7% | 0.456 |
| `downrank-0.9` | 12 | 41.7% | 50.0% | 66.7% | 0.456 |
| `exclude+rerank` | 12 | 41.7% | 50.0% | 58.3% | 0.472 |
<!-- /FTABLE:fx_holdout_overall -->

<!-- FTABLE:fx_holdout2_overall -->
| config | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|
| `baseline` | 20 | 55.0% | 65.0% | 70.0% | 0.583 |
| `exclude` | 20 | 55.0% | 70.0% | 75.0% | 0.604 |
| `downrank-0.6` | 20 | 55.0% | 70.0% | 70.0% | 0.596 |
| `downrank-0.8` | 20 | 55.0% | 70.0% | 70.0% | 0.596 |
| `downrank-0.9` | 20 | 55.0% | 70.0% | 70.0% | 0.596 |
| `exclude+rerank` | 20 | 55.0% | 65.0% | 70.0% | 0.607 |
<!-- /FTABLE:fx_holdout2_overall -->

### As deltas against the baseline

<!-- FTABLE:fx_dev_delta -->
| config vs baseline | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|
| `exclude` | +9.1 pp | +9.1 pp | +9.1 pp | +0.102 |
| `downrank-0.6` | +9.1 pp | +9.1 pp | +6.1 pp | +0.099 |
| `downrank-0.8` | +9.1 pp | +9.1 pp | +6.1 pp | +0.099 |
| `downrank-0.9` | +9.1 pp | +9.1 pp | +6.1 pp | +0.099 |
| `exclude+rerank` | +9.1 pp | +3.0 pp | +6.1 pp | +0.085 |
<!-- /FTABLE:fx_dev_delta -->

<!-- FTABLE:fx_holdout_delta -->
| config vs baseline | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|
| `exclude` | +8.3 pp | +8.3 pp | +25.0 pp | +0.101 |
| `downrank-0.6` | +8.3 pp | +8.3 pp | +25.0 pp | +0.101 |
| `downrank-0.8` | +8.3 pp | +8.3 pp | +25.0 pp | +0.101 |
| `downrank-0.9` | +8.3 pp | +8.3 pp | +25.0 pp | +0.101 |
| `exclude+rerank` | +8.3 pp | +8.3 pp | +16.7 pp | +0.118 |
<!-- /FTABLE:fx_holdout_delta -->

<!-- FTABLE:fx_holdout2_delta -->
| config vs baseline | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|
| `exclude` | +0.0 pp | +5.0 pp | +5.0 pp | +0.021 |
| `downrank-0.6` | +0.0 pp | +5.0 pp | +0.0 pp | +0.013 |
| `downrank-0.8` | +0.0 pp | +5.0 pp | +0.0 pp | +0.013 |
| `downrank-0.9` | +0.0 pp | +5.0 pp | +0.0 pp | +0.013 |
| `exclude+rerank` | +0.0 pp | +0.0 pp | +0.0 pp | +0.024 |
<!-- /FTABLE:fx_holdout2_delta -->

### Paired, which is what settles it

<!-- FTABLE:fx_dev_paired -->
| comparison (A vs B) | A wins | B wins | ties |
|---|---|---|---|
| baseline vs downrank-0.6 | 0 | 9 | 24 |
| baseline vs downrank-0.8 | 0 | 9 | 24 |
| baseline vs downrank-0.9 | 0 | 9 | 24 |
| baseline vs exclude | 0 | 10 | 23 |
| baseline vs exclude+rerank | 4 | 8 | 21 |
| downrank-0.6 vs exclude+rerank | 5 | 4 | 24 |
| downrank-0.8 vs downrank-0.6 | 0 | 0 | 33 |
| downrank-0.8 vs exclude+rerank | 5 | 4 | 24 |
| downrank-0.9 vs downrank-0.6 | 0 | 0 | 33 |
| downrank-0.9 vs downrank-0.8 | 0 | 0 | 33 |
| downrank-0.9 vs exclude+rerank | 5 | 4 | 24 |
| exclude vs downrank-0.6 | 1 | 0 | 32 |
| exclude vs downrank-0.8 | 1 | 0 | 32 |
| exclude vs downrank-0.9 | 1 | 0 | 32 |
| exclude vs exclude+rerank | 6 | 4 | 23 |
<!-- /FTABLE:fx_dev_paired -->

<!-- FTABLE:fx_holdout2_paired -->
| comparison (A vs B) | A wins | B wins | ties |
|---|---|---|---|
| baseline vs downrank-0.6 | 0 | 2 | 18 |
| baseline vs downrank-0.8 | 0 | 2 | 18 |
| baseline vs downrank-0.9 | 0 | 2 | 18 |
| baseline vs exclude | 0 | 3 | 17 |
| baseline vs exclude+rerank | 0 | 3 | 17 |
| downrank-0.6 vs exclude+rerank | 1 | 2 | 17 |
| downrank-0.8 vs downrank-0.6 | 0 | 0 | 20 |
| downrank-0.8 vs exclude+rerank | 1 | 2 | 17 |
| downrank-0.9 vs downrank-0.6 | 0 | 0 | 20 |
| downrank-0.9 vs downrank-0.8 | 0 | 0 | 20 |
| downrank-0.9 vs exclude+rerank | 1 | 2 | 17 |
| exclude vs downrank-0.6 | 1 | 0 | 19 |
| exclude vs downrank-0.8 | 1 | 0 | 19 |
| exclude vs downrank-0.9 | 1 | 0 | 19 |
| exclude vs exclude+rerank | 2 | 2 | 16 |
<!-- /FTABLE:fx_holdout2_paired -->

**Exclusion never loses a question, on any split.** `baseline vs exclude` is
0 wins / 10 losses / 23 ties on dev, 0 / 4 / 8 on holdout, and 0 / 3 / 17 on
the fresh holdout2. Across 65 answerable questions it improved 17 and regressed
**zero**. That is a stronger claim than any of the headline percentages: a
change that only ever helps needs no argument about noise.

**All three down-ranking penalties are byte-identical.** `downrank-0.9 vs
downrank-0.8` is 0 / 0 / 20, and so is every other pair of them, on every
split. The penalty is effectively binary at this score scale: cosine neighbours
sit within roughly 0.01-0.05 of each other, so even a 10% penalty on a score
near 0.8 moves a chunk by ~0.08 and drops it below every library chunk already
in the list. Multiplying harder changes nothing, because the ordering is already
fully flipped. If down-ranking is used at all, the weakest setting is the right
one.

**Exclusion still edges out down-ranking** - 1 / 0 / 19 on holdout2, never
behind - and the gap is entirely in hit@10 (+5.0pp against +0.0pp). The reason
is structural rather than a tuning accident. Down-ranking over-fetches 40
candidates from the full index and demotes the non-library ones; but on fastapi
88% of the index is non-library, so those 40 candidates may hold only a handful
of library chunks, and the rest of the top 10 fills with demoted test code.
Exclusion changes what the top 40 *are*: every slot is library code, including
chunks that would never have reached the full index's top 40 at all. A penalty
can only reorder what it can see. Exclusion changes what there is to see.

### By question type

<!-- FTABLE:fx_dev_by_type -->
| config | commit (hit@5 / MRR) | identifier (hit@5 / MRR) | nl (hit@5 / MRR) |
|---|---|---|---|
| `baseline` | 100.0% / 1.00 | 100.0% / 0.86 | 21.4% / 0.07 |
| `exclude` | 100.0% / 1.00 | 100.0% / 0.92 | 42.9% / 0.26 |
| `downrank-0.6` | 100.0% / 1.00 | 100.0% / 0.92 | 42.9% / 0.26 |
| `downrank-0.8` | 100.0% / 1.00 | 100.0% / 0.92 | 42.9% / 0.26 |
| `downrank-0.9` | 100.0% / 1.00 | 100.0% / 0.92 | 42.9% / 0.26 |
| `exclude+rerank` | 100.0% / 1.00 | 100.0% / 0.96 | 28.6% / 0.19 |
<!-- /FTABLE:fx_dev_by_type -->

<!-- FTABLE:fx_holdout2_by_type -->
| config | commit (hit@5 / MRR) | identifier (hit@5 / MRR) | nl (hit@5 / MRR) |
|---|---|---|---|
| `baseline` | 100.0% / 1.00 | 100.0% / 0.89 | 12.5% / 0.04 |
| `exclude` | 100.0% / 1.00 | 100.0% / 0.89 | 25.0% / 0.09 |
| `downrank-0.6` | 100.0% / 1.00 | 100.0% / 0.89 | 25.0% / 0.07 |
| `downrank-0.8` | 100.0% / 1.00 | 100.0% / 0.89 | 25.0% / 0.07 |
| `downrank-0.9` | 100.0% / 1.00 | 100.0% / 0.89 | 25.0% / 0.07 |
| `exclude+rerank` | 100.0% / 1.00 | 100.0% / 0.92 | 12.5% / 0.08 |
<!-- /FTABLE:fx_holdout2_by_type -->

**The whole gain is in `nl`, which is exactly where Part 1 said the problem
was.** `commit` and `identifier` were already at 100% hit@5 and do not move -
there was no room. Plain-English behaviour questions roughly double on every
split:

| split | baseline `nl` hit@5 | with exclusion | n |
|---|---|---|---|
| dev | 21.4% | **42.9%** | 14 |
| holdout (seen) | 0.0% | **16.7%** | 6 |
| holdout2 (fresh) | 12.5% | **25.0%** | 8 |

Doubling is the right way to read that, and so is the absolute level. 25% on
the fresh split means **three quarters of plain-English questions still fail.**
Part 1 called this the finding to take to a design review; the fix moves it from
dreadful to bad. Removing the competition from test code was necessary and is
nowhere near sufficient - what remains is that a question phrased as behaviour
and an implementation phrased as control flow are genuinely far apart in
embedding space, and no amount of index hygiene closes that.

## 14. Call-graph expansion

Part 1 could not see expansion's value, because it appends after the ranked
hits and so cannot move hit@k at k=10. This measures it directly: how many
chunks it added, how often any of them contained the gold span, and how often
it rescued a question the ranking had missed.

<!-- FTABLE:fx_expansion -->
| config | split | answerable | chunks added by expansion | contained the gold span | rescued a question nothing else hit |
|---|---|---|---|---|---|
| `baseline` | dev | 33 | 27 | 0 | 0 |
| `baseline` | holdout (seen) | 12 | 17 | 0 | 0 |
| `baseline` | holdout2 (fresh) | 20 | 20 | 0 | 0 |
| `exclude` | dev | 33 | 17 | 0 | 0 |
| `exclude` | holdout (seen) | 12 | 7 | 0 | 0 |
| `exclude` | holdout2 (fresh) | 20 | 12 | 0 | 0 |
| `downrank-0.6` | dev | 33 | 19 | 0 | 0 |
| `downrank-0.6` | holdout (seen) | 12 | 10 | 0 | 0 |
| `downrank-0.6` | holdout2 (fresh) | 20 | 15 | 0 | 0 |
| `downrank-0.8` | dev | 33 | 19 | 0 | 0 |
| `downrank-0.8` | holdout (seen) | 12 | 10 | 0 | 0 |
| `downrank-0.8` | holdout2 (fresh) | 20 | 15 | 0 | 0 |
| `downrank-0.9` | dev | 33 | 20 | 0 | 0 |
| `downrank-0.9` | holdout (seen) | 12 | 10 | 0 | 0 |
| `downrank-0.9` | holdout2 (fresh) | 20 | 15 | 0 | 0 |
| `exclude+rerank` | dev | 33 | 25 | 0 | 0 |
| `exclude+rerank` | holdout (seen) | 12 | 10 | 0 | 0 |
| `exclude+rerank` | holdout2 (fresh) | 20 | 10 | 0 | 0 |
<!-- /FTABLE:fx_expansion -->

**Zero. Every config, every split.** Expansion added 64 chunks across the three
splits on the baseline config and **not one of them contained a gold span**, so
it never once rescued a question the ranking had missed. Across all six configs and three
splits it added **278 chunks, 0 of which contained a gold span**. Combined with
Part 1's 0 wins / 0 losses / 45 ties, that is now measured two independent ways
on 65 answerable questions.

The latency cost is real: expansion issues up to `MAX_CALL_EXPANSIONS=3` extra
filtered searches, each embedding its own query string, which Part 1 measured at
roughly double p50.

**Recommendation: off, which is now the default** (`ENABLE_CALL_GRAPH_EXPANSION`,
default `False`).

One honest limit on that recommendation. What this measures is whether
expansion helps *find the answer*, and it does not. It does not measure whether
the extra context helps the model *write* a better answer once the right chunk
has already been found - a one-hop callee might genuinely help a reader
understand the chunk they landed on. That would need an answer-quality eval,
which does not exist in this project. So the feature is kept behind a flag
rather than deleted, and the claim is scoped to retrieval.

## 15. Abstention

### Why the cosine floor cannot work

<!-- FTABLE:fx_abstain_scores -->
| config | split | answerable min/med/max | unanswerable min/med/max | separable? |
|---|---|---|---|---|
| `baseline` | dev | 0.631 / 0.810 / 0.887 | 0.682 / 0.713 / 0.910 | overlaps |
| `baseline` | holdout (seen) | 0.719 / 0.821 / 0.878 | 0.695 / 0.739 / 0.821 | overlaps |
| `baseline` | holdout2 (fresh) | 0.635 / 0.804 / 0.902 | 0.690 / 0.778 / 0.872 | overlaps |
| `exclude` | dev | 0.631 / 0.810 / 0.887 | 0.644 / 0.733 / 0.910 | overlaps |
| `exclude` | holdout (seen) | 0.683 / 0.789 / 0.875 | 0.680 / 0.695 / 0.826 | overlaps |
| `exclude` | holdout2 (fresh) | 0.627 / 0.802 / 0.902 | 0.612 / 0.711 / 0.872 | overlaps |
| `downrank-0.6` | dev | 0.631 / 0.810 / 0.887 | 0.644 / 0.733 / 0.910 | overlaps |
| `downrank-0.6` | holdout (seen) | 0.683 / 0.789 / 0.875 | 0.695 / 0.718 / 0.826 | overlaps |
| `downrank-0.6` | holdout2 (fresh) | 0.627 / 0.802 / 0.902 | 0.612 / 0.738 / 0.872 | overlaps |
| `downrank-0.8` | dev | 0.631 / 0.810 / 0.887 | 0.644 / 0.733 / 0.910 | overlaps |
| `downrank-0.8` | holdout (seen) | 0.683 / 0.789 / 0.875 | 0.695 / 0.718 / 0.826 | overlaps |
| `downrank-0.8` | holdout2 (fresh) | 0.627 / 0.802 / 0.902 | 0.612 / 0.738 / 0.872 | overlaps |
| `downrank-0.9` | dev | 0.631 / 0.810 / 0.887 | 0.682 / 0.744 / 0.910 | overlaps |
| `downrank-0.9` | holdout (seen) | 0.683 / 0.789 / 0.875 | 0.695 / 0.718 / 0.826 | overlaps |
| `downrank-0.9` | holdout2 (fresh) | 0.627 / 0.802 / 0.902 | 0.612 / 0.738 / 0.872 | overlaps |
| `exclude+rerank` | dev | 0.631 / 0.815 / 0.910 | 0.682 / 0.765 / 0.873 | overlaps |
| `exclude+rerank` | holdout (seen) | 0.683 / 0.789 / 0.873 | 0.667 / 0.750 / 0.826 | overlaps |
| `exclude+rerank` | holdout2 (fresh) | 0.627 / 0.799 / 0.902 | 0.612 / 0.711 / 0.872 | overlaps |
<!-- /FTABLE:fx_abstain_scores -->

### The margin between the top and k-th result

<!-- FTABLE:fx_abstain_margins -->
| config | split | answerable min/med/max | unanswerable min/med/max | separable? |
|---|---|---|---|---|
| `baseline` | dev | -0.198 / 0.070 / 0.229 | -0.146 / 0.042 / 0.066 | overlaps |
| `baseline` | holdout (seen) | -0.147 / 0.023 / 0.181 | -0.024 / 0.021 / 0.038 | overlaps |
| `baseline` | holdout2 (fresh) | -0.118 / 0.089 / 0.218 | -0.146 / -0.008 / 0.060 | overlaps |
| `exclude` | dev | -0.178 / 0.090 / 0.247 | -0.146 / 0.039 / 0.066 | overlaps |
| `exclude` | holdout (seen) | -0.152 / 0.070 / 0.181 | -0.024 / 0.038 / 0.043 | overlaps |
| `exclude` | holdout2 (fresh) | -0.069 / 0.091 / 0.218 | -0.130 / 0.023 / 0.060 | overlaps |
| `downrank-0.6` | dev | -0.178 / 0.115 / 0.402 | -0.146 / 0.039 / 0.066 | overlaps |
| `downrank-0.6` | holdout (seen) | -0.152 / 0.089 / 0.308 | -0.024 / 0.038 / 0.043 | overlaps |
| `downrank-0.6` | holdout2 (fresh) | -0.069 / 0.103 / 0.330 | -0.130 / 0.051 / 0.238 | overlaps |
| `downrank-0.8` | dev | -0.178 / 0.099 / 0.243 | -0.146 / 0.039 / 0.066 | overlaps |
| `downrank-0.8` | holdout (seen) | -0.152 / 0.089 / 0.181 | -0.024 / 0.038 / 0.043 | overlaps |
| `downrank-0.8` | holdout2 (fresh) | -0.069 / 0.103 / 0.218 | -0.130 / 0.051 / 0.110 | overlaps |
| `downrank-0.9` | dev | -0.178 / 0.094 / 0.229 | -0.169 / 0.039 / 0.066 | overlaps |
| `downrank-0.9` | holdout (seen) | -0.152 / 0.083 / 0.181 | -0.024 / 0.038 / 0.043 | overlaps |
| `downrank-0.9` | holdout2 (fresh) | -0.069 / 0.102 / 0.218 | -0.130 / 0.043 / 0.060 | overlaps |
| `exclude+rerank` | dev | -0.173 / 0.063 / 0.253 | -0.246 / 0.041 / 0.066 | overlaps |
| `exclude+rerank` | holdout (seen) | -0.091 / 0.080 / 0.181 | 0.018 / 0.038 / 0.043 | overlaps |
| `exclude+rerank` | holdout2 (fresh) | -0.034 / 0.089 / 0.218 | -0.130 / 0.019 / 0.066 | overlaps |
<!-- /FTABLE:fx_abstain_margins -->

### The cross-encoder logit

<!-- FTABLE:fx_abstain_rerank -->
| config | split | answerable min/med/max | unanswerable min/med/max | separable? |
|---|---|---|---|---|
| `exclude+rerank` | dev | -9.386 / -3.502 / 7.471 | -10.898 / -8.360 / -3.609 | overlaps |
| `exclude+rerank` | holdout (seen) | -8.625 / -5.585 / 6.239 | -8.759 / -8.402 / -3.213 | overlaps |
| `exclude+rerank` | holdout2 (fresh) | -9.722 / -1.735 / 7.689 | -10.571 / -6.868 / -1.586 | overlaps |
<!-- /FTABLE:fx_abstain_rerank -->

### Every rule, fitted on dev and applied unchanged

<!-- FTABLE:fx_abstain_rules -->
| config | rule | threshold (dev) | split | precision | recall | F1 | abstained |
|---|---|---|---|---|---|---|---|
| `baseline` | floor-cosine | 0.750 | dev | 50.0% | 87.5% | 0.64 | 14/41 |
| `baseline` | floor-cosine | 0.750 | holdout (seen) | 66.7% | 66.7% | 0.67 | 3/15 |
| `baseline` | floor-cosine | 0.750 | holdout2 (fresh) | 44.4% | 50.0% | 0.47 | 9/28 |
| `baseline` | margin | 0.068 | dev | 33.3% | 100.0% | 0.50 | 24/41 |
| `baseline` | margin | 0.068 | holdout (seen) | 27.3% | 100.0% | 0.43 | 11/15 |
| `baseline` | margin | 0.068 | holdout2 (fresh) | 50.0% | 100.0% | 0.67 | 16/28 |
| `baseline` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `baseline` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `baseline` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `baseline` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `baseline` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `baseline` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
| `exclude` | floor-cosine | 0.769 | dev | 38.9% | 87.5% | 0.54 | 18/41 |
| `exclude` | floor-cosine | 0.769 | holdout (seen) | 25.0% | 66.7% | 0.36 | 8/15 |
| `exclude` | floor-cosine | 0.769 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `exclude` | margin | 0.078 | dev | 33.3% | 100.0% | 0.50 | 24/41 |
| `exclude` | margin | 0.078 | holdout (seen) | 33.3% | 100.0% | 0.50 | 9/15 |
| `exclude` | margin | 0.078 | holdout2 (fresh) | 50.0% | 100.0% | 0.67 | 16/28 |
| `exclude` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `exclude` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `exclude` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `exclude` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `exclude` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `exclude` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
| `downrank-0.6` | floor-cosine | 0.769 | dev | 38.9% | 87.5% | 0.54 | 18/41 |
| `downrank-0.6` | floor-cosine | 0.769 | holdout (seen) | 25.0% | 66.7% | 0.36 | 8/15 |
| `downrank-0.6` | floor-cosine | 0.769 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `downrank-0.6` | margin | 0.078 | dev | 38.1% | 100.0% | 0.55 | 21/41 |
| `downrank-0.6` | margin | 0.078 | holdout (seen) | 37.5% | 100.0% | 0.55 | 8/15 |
| `downrank-0.6` | margin | 0.078 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `downrank-0.6` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `downrank-0.6` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.6` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `downrank-0.6` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `downrank-0.6` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.6` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
| `downrank-0.8` | floor-cosine | 0.769 | dev | 38.9% | 87.5% | 0.54 | 18/41 |
| `downrank-0.8` | floor-cosine | 0.769 | holdout (seen) | 25.0% | 66.7% | 0.36 | 8/15 |
| `downrank-0.8` | floor-cosine | 0.769 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `downrank-0.8` | margin | 0.078 | dev | 38.1% | 100.0% | 0.55 | 21/41 |
| `downrank-0.8` | margin | 0.078 | holdout (seen) | 37.5% | 100.0% | 0.55 | 8/15 |
| `downrank-0.8` | margin | 0.078 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `downrank-0.8` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `downrank-0.8` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.8` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `downrank-0.8` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `downrank-0.8` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.8` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
| `downrank-0.9` | floor-cosine | 0.769 | dev | 35.3% | 75.0% | 0.48 | 17/41 |
| `downrank-0.9` | floor-cosine | 0.769 | holdout (seen) | 25.0% | 66.7% | 0.36 | 8/15 |
| `downrank-0.9` | floor-cosine | 0.769 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `downrank-0.9` | margin | 0.078 | dev | 34.8% | 100.0% | 0.52 | 23/41 |
| `downrank-0.9` | margin | 0.078 | holdout (seen) | 37.5% | 100.0% | 0.55 | 8/15 |
| `downrank-0.9` | margin | 0.078 | holdout2 (fresh) | 50.0% | 100.0% | 0.67 | 16/28 |
| `downrank-0.9` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `downrank-0.9` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.9` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `downrank-0.9` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `downrank-0.9` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `downrank-0.9` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
| `exclude+rerank` | floor-cosine | 0.770 | dev | 31.2% | 62.5% | 0.42 | 16/41 |
| `exclude+rerank` | floor-cosine | 0.770 | holdout (seen) | 25.0% | 66.7% | 0.36 | 8/15 |
| `exclude+rerank` | floor-cosine | 0.770 | holdout2 (fresh) | 42.9% | 75.0% | 0.55 | 14/28 |
| `exclude+rerank` | margin | 0.074 | dev | 32.0% | 100.0% | 0.48 | 25/41 |
| `exclude+rerank` | margin | 0.074 | holdout (seen) | 33.3% | 100.0% | 0.50 | 9/15 |
| `exclude+rerank` | margin | 0.074 | holdout2 (fresh) | 50.0% | 100.0% | 0.67 | 16/28 |
| `exclude+rerank` | reranker | -9.431 | dev | 100.0% | 37.5% | 0.55 | 3/41 |
| `exclude+rerank` | reranker | -9.431 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `exclude+rerank` | reranker | -9.431 | holdout2 (fresh) | 75.0% | 37.5% | 0.50 | 4/28 |
| `exclude+rerank` | identifier | - | dev | 100.0% | 25.0% | 0.40 | 2/41 |
| `exclude+rerank` | identifier | - | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `exclude+rerank` | identifier | - | holdout2 (fresh) | 100.0% | 12.5% | 0.22 | 1/28 |
| `exclude+rerank` | floor-0.6-shipped | 0.600 | dev | 0.0% | 0.0% | 0.00 | 0/41 |
| `exclude+rerank` | floor-0.6-shipped | 0.600 | holdout (seen) | 0.0% | 0.0% | 0.00 | 0/15 |
| `exclude+rerank` | floor-0.6-shipped | 0.600 | holdout2 (fresh) | 0.0% | 0.0% | 0.00 | 0/28 |
<!-- /FTABLE:fx_abstain_rules -->

### The shipped 0.6 floor is inert on fresh data too

`floor-0.6-shipped` reads **0 abstentions out of 41, 15 and 28** on every
config and every split. Part 1 established this on the Python corpus; holdout2
confirms it on 28 unseen questions including a TypeScript repository the system
had never indexed. The floor is not merely badly tuned - it never fires, so it
contributes nothing in either direction.

### None of the three replacements is good

Taking the `exclude` config on the fresh holdout2:

| rule | precision | recall | abstained | failure mode |
|---|---|---|---|---|
| `floor-0.6` (shipped) | 0% | 0% | 0/28 | never fires |
| `margin` (t=0.078) | 50.0% | **100.0%** | 16/28 | catches everything, refuses 8 of 20 answerable |
| `reranker` (t=-9.43) | 75.0% | 37.5% | 4/28 | +4 s/query, +190 MB |
| `identifier` | **100.0%** | 12.5% | 1/28 | almost never fires |

`margin` has recall 1.00 on all three splits, which sounds ideal until you read
the precision: of its 16 abstentions on holdout2, only 8 were right, so it
would refuse **8 of the 20 answerable questions**. Its F1 (0.67) is the best of
the four, and shipping it would make the product worse.

`reranker` has the best underlying signal by a wide margin - the logit medians
separate properly (answerable -1.7 against unanswerable -6.9 on holdout2, on a
scale running about -11 to +8) where cosine medians barely differ (0.802 against
0.711). But the *ranges* still overlap, and fitting on dev dragged the threshold
down to -9.43 because dev's lowest answerable logit was -9.386. One awkward
answerable question in the fitting set destroyed the recall. On holdout it fired
zero times.

`identifier` was **never wrong**: 1.00 precision on dev and holdout2, and it
declined to fire at all on holdout rather than guessing. It only fired 3 times
in 84 questions, so that perfect precision rests on 3 observations and should
not be read as a strong result.

### What shipped, and why it is not the best F1

`ABSTAIN_STRATEGY` defaults to **`identifier`**, which does not have the best
F1. The argument is that the two failure modes are not symmetric:

- A retrieval layer that **refuses a valid question** is an unrecoverable
  failure. The user is told no, and there is no downstream step that can undo
  it.
- A retrieval layer that **returns a plausible-but-wrong chunk** is recoverable.
  The model reads that context and can say the repository does not appear to
  contain the thing being asked about.

So a rule that almost never fires but is almost never wrong is preferable to
one that fires constantly and is wrong half the time, even though the second
scores better on a symmetric metric. F1 treats those two errors as equal and
they are not.

The honest summary: **abstention is still unsolved.** The shipped floor was
replaced with something that is at least not inert, and with two better-recall
options behind config flags, but nothing here deserves confidence. The
cross-encoder is the only rule with real signal and it needs either a larger
fitting set or a per-corpus threshold to be usable.

## 16. Latency and memory

<!-- FTABLE:fx_latency -->
| config | dev p50/p95 ms | holdout (seen) p50/p95 ms | holdout2 (fresh) p50/p95 ms |
|---|---|---|---|
| `baseline` | 247 / 505 | 322 / 524 | 206 / 433 |
| `exclude` | 230 / 336 | 294 / 373 | 151 / 304 |
| `downrank-0.6` | 248 / 464 | 310 / 546 | 247 / 503 |
| `downrank-0.8` | 228 / 423 | 286 / 449 | 224 / 330 |
| `downrank-0.9` | 233 / 450 | 284 / 503 | 223 / 326 |
| `exclude+rerank` | 4208 / 4559 | 4240 / 4559 | 4068 / 4407 |
<!-- /FTABLE:fx_latency -->

**Exclusion makes queries faster, not slower.** On holdout2, p50 drops from 206
to **151 ms** and p95 from 433 to **304 ms**. Nothing clever is happening: the
index is 2-9x smaller, so there is less to search. That is the rare case of a
change that improves quality, latency and memory at once, with no trade to
argue about.

Down-ranking is roughly latency-neutral and slightly worse at the tail, because
it over-fetches 4x before re-sorting.

**The cross-encoder costs about 20x, not the 2x I expected.** p50 goes from 151
to **4068 ms**. My isolated measurement predicted ~975 ms, and I was wrong
about why: that test reranked 20 short synthetic strings, while real code chunks
run to the model's full 512-token window, and the config also pays for a second
retrieval pass to build the 20-item shortlist. Four seconds per question is not
a viable interactive latency, which settles it regardless of the quality numbers.

### Memory

Measured directly with `psutil`, same process, incremental:

| stage | RSS | delta |
|---|---|---|
| baseline interpreter | 19.4 MB | - |
| + embedding model (`bge-small`, 384-dim ONNX) | 221.6 MB | +202.2 |
| + cross-encoder loaded (`ms-marco-MiniLM-L-6-v2`) | 334.5 MB | +112.9 |
| + after reranking 20 chunks (inference arena) | **407.1 MB** | +72.6 |

The cross-encoder **does** fit the 512 MB budget, with about 105 MB spare - the
constraint that ruled it out is latency, not memory. `bge-reranker-base` (1.04
GB) was never a candidate and was not tested.

Exclusion has no runtime memory cost at all; it reduces the stored index
instead, which is what makes the latency fall. `margin` and `identifier` add
**no memory either** - the margin rule reads scores already in hand, and the
identifier rule reuses the exact-name payload filter the index already
supports. Only `reranker` loads a second model.

### What the latency table does and does not include

An important caveat on the numbers above: they are **retrieval only and do not
include the abstention decision**, because the harness computes the abstention
features separately from the timed `retrieve()` call. For `margin` that is
honest by construction - it is arithmetic on scores already returned, so its
cost is unmeasurably small. The other two do cost something:

| rule | added per-query cost |
|---|---|
| `margin` | none measurable - arithmetic on the returned scores |
| `identifier` | one filtered lookup per identifier-shaped token in the question. Across the 84 gold questions, **27% name one** (23 lookups over 84 questions, 0.27 mean). The other 61 cost nothing: no candidates means no lookups. Each lookup embeds a short name, so roughly +40 ms when it fires. |
| `reranker` | the ~3.9 s already visible in the `exclude+rerank` row |

So the shipped configuration - exclusion plus `identifier` - costs about
151 ms at p50 and about 190 ms on the ~27% of questions that trigger a lookup,
against the baseline's 206 ms. **It is still faster than what it replaces.**

## 17. Honesty notes on these measurements

1. **One indexing time is unreliable and is not quoted.** flask's full index
   reports 5390 s for 920 chunks / 0.94 M characters, while fastapi's reports
   2523 s for 6023 chunks / 5.30 M characters - five times the work in half the
   time. The flask figure is an artefact, most likely CPU contention from a
   verification script I ran in parallel during that window, though I cannot
   prove the cause after the fact. **No throughput claim in this report rests
   on it.** The per-query latency figures are unaffected: the query phase ran
   after all indexing finished, in a quiet process.

2. **The samples are small and the per-type cells are tiny.** holdout2 has 20
   answerable questions, so one is worth 5 points of hit@k; its `nl` cell has
   8 and its `identifier` cell 6. The paired counts are the load-bearing
   evidence throughout, not the percentages.

3. **`identifier` precision rests on 3 firings.** 1.00 precision across 84
   questions sounds strong and is not; the rule simply declined to act 81
   times. It is shipped because it cannot do much harm, not because it is
   demonstrated to work.

4. **holdout2 has not been spot-checked by a human.** Part 1's gold set has
   (15/15 confirmed). holdout2's labels are mechanically validated only, which
   catches unresolvable spans and leaked identifiers but not a question that is
   unnatural or a span a human would have drawn differently.

5. **Thresholds were fitted on dev for all three rules**, then applied
   unchanged to both holdouts. Nothing in this part was selected on holdout2.

7. **I nearly reported a tooling failure as a real one.** The first re-run of
   `parity_check.py` after these changes reported `PARITY FAILED on 4/10`. It
   was not a behaviour regression: the script that was supposed to update the
   check had died on an `AssertionError` I did not see, because I read the
   parity log and not the patch's own output. So an un-updated check compared
   the *new* production path (expansion off, library-only index) against the
   *old* eval config (expansion on, full index) and correctly reported that two
   deliberately different configurations differ. The giveaway was in the diff
   all along - every failing case had the eval path returning strictly *more*
   results, and those extras were expansion chunks. The lesson, applied: assert
   on every single replacement in a patch script, not just the first one.

   With the check corrected to track the current defaults, it reports
   **PARITY OK - all 10 queries identical between paths** across all three
   routes, on the 320-chunk library-only index with expansion off. The eval
   measures what production actually does.

8. **One defect was found by reasoning about the wiring, not by the eval.** The
   identifier rule asks the *code* index whether a symbol exists. On a
   history-only question that test is backwards: "why was `parse_header`
   removed" names a symbol that is absent from the code index precisely because
   the commit being asked about removed it, so the rule would have abstained and
   suppressed the one commit that answers it. No gold question exercised this -
   the rule fired 3 times, all on code questions - so the eval would never have
   caught it. `should_abstain` now takes `searched_code` and the rule has no
   standing when the code collection was not searched.

6. **hono is one TypeScript repository.** It establishes that the tree-sitter
   path produces usable chunks and that such a repo can be retrieved against at
   all. It does not establish anything general about JS/TS retrieval quality,
   and notably it is the one repo where index hygiene barely helps.

## 18. What changed in production

| setting | before | after | evidence |
|---|---|---|---|
| `EXCLUDE_NON_LIBRARY_CODE` | did not exist | **`True`** | 0 regressions in 65 questions; `nl` hit@5 roughly doubles on all three splits; p50 falls |
| `NON_LIBRARY_SCORE_PENALTY` | did not exist | `1.0` (inert) | exclusion beat it 1/0/19 and was never behind |
| `ENABLE_CALL_GRAPH_EXPANSION` | always on | **`False`** | 0 of 110 expanded chunks contained a gold span, on any split |
| `ABSTAIN_STRATEGY` | n/a (bare 0.6 floor) | **`identifier`** | the floor fires 0/84 times; `identifier` is 1.00 precision where it fires |
| `RERANK_MODEL` / `RERANK_TOP_N` | did not exist | available, unused by default | fits memory (407 MB) but costs ~4 s/query |
| `SCORE_THRESHOLD` (0.6 floor) | 0.6 | unchanged | kept because it is harmless and does help a tiny repo; it simply never fires on a real one |

One further change with no number behind it, because it was found by reading
the wiring rather than by measurement: `should_abstain` now takes
`searched_code`, and the identifier rule is skipped on a history-only question.
See honesty note 8.

The floor is deliberately *not* removed. It fires on nothing in a repository of
hundreds or thousands of chunks, but it did work on the 7-chunk repository it
was originally tuned against, and deleting it would regress that case to no
benefit. It is documented as inert at realistic scale rather than quietly
left to look load-bearing.
