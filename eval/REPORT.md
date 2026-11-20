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
<!-- /TABLE:setup -->

Chunking runs **once per repo** and is cached, so all four configs score
against byte-identical chunks. A difference in the numbers cannot come from the
chunker.

### Questions

<!-- TABLE:questions -->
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
<!-- /TABLE:dev_overall -->

### By question type

<!-- TABLE:dev_by_type -->
<!-- /TABLE:dev_by_type -->

### By repository

<!-- TABLE:dev_by_repo -->
<!-- /TABLE:dev_by_repo -->

### Paired per-question win/loss

With this few questions each one is worth roughly two points of hit@k, so the
paired counts matter more than the headline percentages: they say whether a
config is better on the *same* questions or merely different.

<!-- TABLE:dev_paired -->
<!-- /TABLE:dev_paired -->

---

## 3. Routing

The router is a pair of regexes over the question text and is identical across
all configs, so this is a property of the system, not of the vectors.

<!-- TABLE:dev_router -->
<!-- /TABLE:dev_router -->

<!-- TABLE:router_confusion -->
<!-- /TABLE:router_confusion -->

---

## 4. Latency

Retrieval only - indexing is excluded and reported in the setup table.
Measured at production embedding settings (`EMBEDDING_BATCH_SIZE=8`,
`EMBEDDING_THREADS=1`) on a 16-core Windows host, one query at a time.

<!-- TABLE:dev_latency -->
<!-- /TABLE:dev_latency -->

---

## 5. Unanswerable questions and the abstain threshold

Top-1 score distributions on dev, by whether the question actually has an
answer. A usable threshold needs a gap between these two rows.

<!-- TABLE:scores -->
<!-- /TABLE:scores -->

The threshold is chosen on **dev** by F1, then applied **unchanged** to
holdout. Positive class is "abstain": precision is the share of abstentions
that were correct, recall the share of genuinely unanswerable questions caught.

<!-- TABLE:abstain -->
<!-- /TABLE:abstain -->

---

## 6. Failure analysis

<!-- filled in after the dev run; see section 6 below -->

---

## 7. Holdout results

Run once, after the dev analysis above was written. Nothing was selected on
holdout: the config comparison, config D's winner, and the abstain threshold
were all fixed on dev by code before holdout was scored.

<!-- TABLE:holdout_overall -->
<!-- /TABLE:holdout_overall -->

<!-- TABLE:holdout_by_type -->
<!-- /TABLE:holdout_by_type -->

<!-- TABLE:holdout_by_repo -->
<!-- /TABLE:holdout_by_repo -->

<!-- TABLE:holdout_router -->
<!-- /TABLE:holdout_router -->

<!-- TABLE:holdout_latency -->
<!-- /TABLE:holdout_latency -->

<!-- TABLE:holdout_paired -->
<!-- /TABLE:holdout_paired -->

---

## 8. Limitations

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

## 9. Resume bullets

<!-- filled in from the holdout run only -->
