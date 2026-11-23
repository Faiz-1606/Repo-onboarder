# Repo Onboarding Assistant

Ask questions about an unfamiliar codebase and get answers with citations —
either a `file:line` in the source, or the commit that explains why something
is the way it is.

**Stack:** FastAPI · Qdrant · fastembed · tree-sitter · React + TypeScript + Tailwind

Embeddings are computed locally by a real sentence-embedding model running on
ONNX Runtime — no embedding API, no key, no per-query cost. Answers are written by any OpenAI-compatible chat model, which
means a local model while you develop and a free hosted one once deployed,
selected by environment variable rather than by changing code.

---

## The idea

Most "chat with your codebase" tools embed source files as flat text and run
similarity search over them — the same technique used for chatting with a PDF.
That works reasonably well for **"where"** questions, because the answer really
does live in the code.

It fails for **"why"** questions. *"Why do we retry three times before failing
over?"* almost never has its answer inside the code. That reasoning lives in a
commit message — an artifact a pure code-embedding system never indexes at all.

So this system treats a repository as **two separate knowledge sources**, and
decides which one to search *before* retrieving anything:

| Question | Route | Searched |
|---|---|---|
| "Where is auth handled?" | `code` | code chunks |
| "Why did we switch to JWT?" | `commits` | commit history |
| "How does the build process work?" | `both` | both collections |

Every answer reports the route it took and how many hits came from each
collection, so the routing decision is visible rather than a black box.

---

## Quickstart

Requires **Python 3.12** and **git** on your PATH.

**API only** — enough to use the whole system through `/docs` or curl:

```bash
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

**With the UI**, two terminals. The Vite dev server proxies API routes to
port 8000, so both halves stay same-origin while you work:

```bash
uvicorn backend.main:app --reload      # terminal 1
cd frontend && npm install && npm run dev   # terminal 2 -> localhost:5173
```

**One process**, the way it is deployed — build the frontend, and FastAPI
serves it from the root route:

```bash
cd frontend && npm install && npm run build && cd ..
uvicorn backend.main:app
```

Then open <http://localhost:8000> and paste a public repository URL, for
example `https://github.com/pypa/sampleproject.git`. Indexing that repo takes
about 10 seconds and produces 7 code chunks and 197 commit chunks.

Interactive API docs are at <http://localhost:8000/docs>.

### Answer synthesis (optional)

Retrieval works out of the box. To get written answers instead of raw cited
context, point the app at any OpenAI-compatible chat endpoint.

**Locally — free, no key, no signup.** Install
[Ollama](https://ollama.com/download) and pull a model:

```bash
ollama pull llama3.2:3b
```

That is all — the defaults already point at `http://localhost:11434/v1`. For
better answers on code questions, pull `qwen2.5-coder:7b` and set
`LLM_MODEL=qwen2.5-coder:7b`.

**Deployed — free hosted models.** See [Deployment](#deployment) below; it is
three environment variables and no code change.

**With no model reachable, nothing breaks.** Routing, retrieval, call
expansion, and citations all still work — `/chat` returns the cited context
block with a short note saying why it wasn't summarised. That is deliberate:
the retrieval half of the system never depends on a model being available,
which is also what makes it independently testable.

---

## How it works

### Ingestion — once per repository, in the background

`POST /index` returns a `session_id` immediately and hands the work to a
FastAPI background task, because cloning and indexing takes seconds to minutes.

1. **Clone** into a temp directory (`git clone`, full history — not shallow,
   since the history is half the point).
2. **Two independent extraction passes:**
   - `chunk_repo()` walks the tree and hands each file to the parser for its
     language — the stdlib `ast` module for Python, tree-sitter grammars for
     JavaScript, JSX, TypeScript and TSX. Either way it emits one chunk per
     function, class or type, never a fragment cut off mid-body, and records
     the function names each chunk calls. Only the parsing step is
     language-specific; every parser returns the same `CodeChunk`.
   - `get_commit_history()` runs `git log` with `\x1f`/`\x1e` field delimiters
     (a commit message can contain commas and pipes, but not ASCII unit
     separators), then one `git show --stat` per commit for its file list.
3. **Index each into its own Qdrant collection**, each with **its own embedder
   instance** — code and commit-message vocabularies are different enough that
   a shared vectorizer blurs both. The two collections end up with different
   vector widths as a result.

### Query — once per question

1. `classify_query()` runs two regexes — no LLM call, no latency — and returns
   `code`, `commits`, or `both`.
2. The routed collection(s) are searched, and results below a **relevance
   floor** are discarded. An embedding model always has a nearest neighbour,
   so without this a repository with nothing to say about the question still
   returns five confident-looking chunks. The floor lives on the embedder
   rather than in global config, because similarity scores are not comparable
   between embedding methods — TF-IDF sets its own to zero.
3. If code was searched, `expand_via_calls()` takes the **single** best hit,
   reads up to 3 names from its recorded `calls` list, and runs one
   exact-name-filtered search each. One hop, no recursion, so the context stays
   a bounded size however deep the real call chain goes.
4. `format_context_for_llm()` turns the hits into cited markdown — fenced
   `python` blocks headed by `file:line`, commits as hash / date / author /
   message / files. Pure string formatting, no model calls.
5. `synthesize_answer()` POSTs that to an OpenAI-compatible chat endpoint with
   instructions to answer only from the provided context and always cite its
   source. If no model is reachable, the cited context is returned unchanged.

Each question is answered fresh. There is no server-side conversation memory.

---

## API

| Route | Purpose |
|---|---|
| `POST /index` | `{repo_url}` → `{session_id, status: "indexing"}` |
| `GET /index/{session_id}` | Poll target → `{status, stats, error}`; 404 if unknown |
| `POST /chat` | `{session_id, question, top_k?}` → `{answer, route, code_hits, commit_hits}`; 400 if not ready |
| `POST /api/review` | `{pr_url, config?, session_id?}` → `{comments, config, usage, had_repo_context}`; 400 on an unknown config. Dry-run only — this route never posts to GitHub |
| `GET /health` | Liveness probe |

```bash
SESSION=$(curl -s -X POST localhost:8000/index \
  -H 'Content-Type: application/json' \
  -d '{"repo_url":"https://github.com/pypa/sampleproject.git"}' | jq -r .session_id)

curl -s localhost:8000/index/$SESSION | jq

curl -s -X POST localhost:8000/chat \
  -H 'Content-Type: application/json' \
  -d "{\"session_id\":\"$SESSION\",\"question\":\"why was the license changed\"}" | jq
```

---

## Layout

```
backend/
  main.py         FastAPI app, the four routes, in-memory SESSIONS
  config.py       every tuning knob in one place
  models.py       request/response schemas
  ingest.py       clone -> chunk -> index, and the embedding-text builders
  retrieve.py     query routing, call expansion, context formatting
  vectorstore.py  Qdrant wrapper and the embedding Protocol
  generate.py     system prompt and answer synthesis
chunkers/
  code_chunk.py       the CodeChunk every parser produces
  python_chunker.py   Python, via the stdlib ast module
  js_chunker.py       JavaScript/JSX/TypeScript/TSX, via tree-sitter
  repo.py             walks a repo, dispatches by file extension
  git_history.py      git log / git show parsing
frontend/         React + TypeScript + Tailwind (Vite)
  src/lib/api.ts       typed API client, one place that knows the base URL
  src/lib/answer.ts    parses the small markdown subset the API emits
  src/components/      RouteIndicator, AnswerBody, Conversation, ...
tests/
Dockerfile        multi-stage: Node builds the UI, Python serves it
```

`RouteIndicator` is the component worth looking at first — it lights a source
because it was *searched*, not because it returned hits, so "both" with zero
commit hits reads differently from the history never being consulted.

`ingest.py` draws a line worth knowing about: **what gets embedded is not what
gets stored.** A code chunk is embedded as
`"{kind} {name}\nin class {parent}\n{docstring}\n{source}"` — signature and
docstring ahead of the body, so the vector leans toward how a person would
phrase a question. The payload keeps every field verbatim, because that is what
produces the citation.

---

## Configuration

| Variable | Required | Effect if missing |
|---|---|---|
| `LLM_BASE_URL` | No | Defaults to `http://localhost:11434/v1` (local Ollama) |
| `LLM_MODEL` | No | Defaults to `llama3.2:3b` |
| `LLM_API_KEY` | Only for hosted providers | Empty — correct for local Ollama, which doesn't check it |
| `ALLOWED_ORIGINS` | Only if the frontend is hosted separately | Empty — correct when one process serves both |
| `EMBEDDING_BACKEND` | No | `fastembed` — set to `tfidf` for the low-memory, faster-indexing lexical fallback |
| `EMBEDDING_MODEL` | No | `BAAI/bge-small-en-v1.5` |
| `SCORE_THRESHOLD` | No | `0.6` — the relevance floor for semantic search; TF-IDF sets its own to `0` |
| `PORT` | Set by most hosts | Falls back to 8000 |

No key is needed to run locally, and none is ever written to disk — the key is
read from the environment only.

Everything else — chunk limits, `top_k`, the commit cap, the TF-IDF vocabulary
size — lives in [`backend/config.py`](backend/config.py).

---

## Tests

```bash
pytest
```

219 tests covering AST chunking, git history extraction (against a real git repo
built in a fixture, not a mocked `subprocess`), query routing, vector search and
payload filtering, answer synthesis with its fallbacks, and all four HTTP
routes. The suite needs no model and no network connection.

---

## Retrieval evaluation

`eval/` holds a retrieval evaluation against three pinned open-source Python
repositories (`psf/requests`, `pallets/flask`, `fastapi/fastapi`) and a
56-question hand-built gold set. **No LLM is called anywhere in it** — this
measures retrieval only.

### Rerunning it

```bash
bash eval/clone_corpus.sh
```

```bash
python eval/validate_gold.py
```

```bash
python eval/parity_check.py
```

```bash
python eval/run_eval.py --config all --split all
```

```bash
python eval/render_report.py --inject
```

`--config` takes `tfidf`, `dense`, `hybrid`, `expansion` or `all`; `--split`
takes `dev`, `holdout` or `all`; `--repos` takes a comma-separated subset for a
faster check. The clones and the chunk cache are gitignored — `eval/repos.json`
records the pinned commits so the corpus is reproducible without vendoring
three upstream repositories.

Expect roughly an hour: indexing 7,669 code chunks through the embedding model
at production settings (`EMBEDDING_BATCH_SIZE=8`, `EMBEDDING_THREADS=1`)
dominates the runtime.

### Headline result — 15-question holdout split

| config | k | n | hit@1 | hit@5 | hit@10 | MRR |
|---|---|---|---|---|---|---|
| `tfidf` | 10 | 12 | 16.7% | 50.0% | 58.3% | 0.275 |
| `dense` | 10 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
| `hybrid` | 10 | 12 | 25.0% | 50.0% | 58.3% | 0.375 |
| `dense-expansion-off` | 5 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |
| `dense-expansion-on` | 5 | 12 | 33.3% | 41.7% | 41.7% | 0.354 |

With 12 answerable questions each one is worth 8.3 points of hit@k, so these
gaps are one or two questions wide and **no config is distinguishable from
another on holdout alone**. Dense's clear win on the development split (1 win /
17 losses / 15 ties against TF-IDF) does not replicate here (4 / 3 / 5).

Four findings do replicate across both splits, and they are the useful output:

- **Plain-English behaviour questions fail.** Dense scores 0 of 6 on holdout
  and 21.4% hit@5 on dev. Identifier and commit questions are close to solved;
  the category a newcomer actually needs is the one that does not work.
- **One-hop call-graph expansion contributes nothing** — 0 wins / 0 losses /
  45 ties across both splits — while roughly doubling p50 latency, 120 ms to
  287 ms.
- **The `SCORE_THRESHOLD=0.6` floor never fires.** Every unanswerable question
  in both splits scores above it (minimum 0.695). It was tuned on a 7-chunk
  repository and does not generalise.
- **Most of the index is not the library.** `SKIP_DIRECTORIES` does not exclude
  `tests/`, `docs_src/` or `examples/`, which are 55.8%–88.4% of the chunks and
  62.8% of what dense retrieves.

`eval/REPORT.md` has the full tables, the failure analysis with worked
examples, a data-backed answer to "why TF-IDF?", the limitations, and a
prioritised list of what to change. `eval/SPOT_CHECK.md` is 15 gold labels laid
out for a human to verify by hand — **done, 15/15 confirmed correct**.

### Round two: what the eval changed

Part 2 of the report fixes the two biggest problems and measures the fixes on a
**second holdout of 28 questions, written and committed before any fix
existed** (`eval/gold_holdout2.jsonl`). Its builder asserts that no question,
span or commit is reused from the first gold set. It adds a fourth pinned repo,
`honojs/hono`, so the tree-sitter path for TypeScript is exercised for the
first time.

```bash
python eval/build_gold_holdout2.py && python eval/validate_gold.py gold_holdout2.jsonl
```

```bash
python eval/run_fixes.py
```

Before and after on the fresh holdout (20 answerable questions):

| config | hit@1 | hit@5 | hit@10 | MRR | p50 latency |
|---|---|---|---|---|---|
| baseline (as shipped before) | 55.0% | 65.0% | 70.0% | 0.583 | 206 ms |
| **with index hygiene** | 55.0% | **70.0%** | **75.0%** | **0.604** | **151 ms** |

The headline is not that table — the gains are one question wide — but the
paired counts underneath it: **exclusion improved 17 questions and regressed
zero** across 65 answerable questions on three splits. And the gain is entirely
in plain-English questions, which is where the problem was: `nl` hit@5 roughly
doubles on every split (dev 21.4% → 42.9%, holdout 0% → 16.7%, holdout2 12.5% →
25.0%). Three quarters of plain-English questions still fail, so this is
progress, not a solution.

Three further results:

- **Call-graph expansion contributes nothing to retrieval.** Across three
  splits, across six configs, it added 278 chunks and **none contained a gold
  span**. Now off by
  default (`ENABLE_CALL_GRAPH_EXPANSION`), kept as a flag because this measures
  finding the answer, not whether the extra context helps the model write one.
- **The `SCORE_THRESHOLD=0.6` floor fires 0 times out of 84 questions**, on
  fresh data including a repo it had never indexed. Replaced by
  `ABSTAIN_STRATEGY`, which offers `identifier` (100% precision where it fires,
  but it fires rarely — the default), `margin` (100% recall, but refuses 8 of
  20 answerable questions) and `reranker` (75% precision at ~4 s/query).
  **Abstention is still unsolved.**
- **A cross-encoder reranker fits the 512 MB budget** (407 MB with both models)
  but costs ~4 s per query, which rules it out on latency rather than memory.

### Configuration added by the eval

| Variable | Default | What it does |
|---|---|---|
| `EXCLUDE_NON_LIBRARY_CODE` | `1` | Drop `tests/`, `docs/`, `examples/`, `*.test.ts`, `test_*.py` etc. before indexing |
| `NON_LIBRARY_SCORE_PENALTY` | `1.0` (off) | Alternative to exclusion: keep them indexed, multiply their score |
| `ENABLE_CALL_GRAPH_EXPANSION` | `0` | One-hop expansion from the best code hit |
| `ABSTAIN_STRATEGY` | `identifier` | `none` / `identifier` / `margin` / `reranker` |
| `ABSTAIN_MARGIN_THRESHOLD` | `0.0782` | Fitted on dev only |
| `ABSTAIN_RERANK_THRESHOLD` | `-9.4309` | Fitted on dev only |
| `RERANK_MODEL` | `Xenova/ms-marco-MiniLM-L-6-v2` | Only loaded when `ABSTAIN_STRATEGY=reranker` |
| `RERANK_TOP_N` | `20` | Shortlist depth; latency is linear in this |

---

## Multi-agent PR reviewer

A second feature built on the same code index: it reads a pull request diff,
maps each hunk to the function or class it changed, pulls that unit's callers,
callees, tests and recent commits out of the index, and asks a model to review
it. Dry-run by default; posting to GitHub is opt-in.

```mermaid
flowchart TD
    PR["Pull request<br/>(URL or diff)"] --> DIFF["parse_diff<br/>hunks + deletion anchors"]
    DIFF --> UNITS["changed_units<br/>smallest enclosing function/class"]

    UNITS --> CTX["build_context"]
    IDX[("code_chunks<br/>test_chunks<br/>commit_chunks")] -.-> CTX
    GIT[("git log")] -.-> CTX
    CTX --> NUM["numbered_source<br/>real line numbers, CHANGED marked"]

    NUM --> PLAN["planner<br/>which checks per unit"]
    PLAN --> CORR["correctness"]
    PLAN --> IMP["impact"]
    PLAN --> TST["tests"]

    CORR --> MERGE["deterministic_critic<br/>dedupe, rank, cap"]
    IMP --> MERGE
    TST --> MERGE
    MERGE --> CRITIC["critic<br/>keeps by index"]
    CRITIC --> OUT["comments<br/>file, line, severity, problem, evidence"]

    NUM -.->|"configs A and B"| SINGLE["single agent<br/>one call"]
    SINGLE --> OUT

    OUT --> CLI["python -m reviewer URL"]
    OUT --> API["POST /api/review"]
    OUT --> GH["GitHub review<br/>opt-in flag, off by default"]

    LLM["LLMClient<br/>temperature 0, pinned model<br/>prompt-hash cache, token-budget throttle"] -.-> PLAN
    LLM -.-> CORR
    LLM -.-> IMP
    LLM -.-> TST
    LLM -.-> CRITIC
    LLM -.-> SINGLE
```

The critic selects comments **by index** rather than rewriting them, so it can
drop a finding but cannot invent or reword one. Every agent is a separate call
constrained to a strict JSON schema, at temperature 0 against a pinned model
name, through an on-disk cache keyed by prompt hash — so a rerun is free and
reproducible.

### Does the multi-agent design earn its cost?

Measured on a held-out split of seeded-bug pull requests, committed before
anything was run against it. Full method, limitations and failure analysis in
[eval/reviewer/REPORT.md](eval/reviewer/REPORT.md).

<!-- RTABLE:holdout_headline -->
| config | caught | recall | FP / clean PR | FP / bugged PR | calls / PR | tokens / PR | p50 s |
|---|---|---|---|---|---|---|---|
| `A-single-diff` | 3/25 | 12.0% | 4.12 | 4.12 | 1.00 | 2,101 | 0.0 |
| `B-single-context` | 4/25 | 16.0% | 3.12 | 2.12 | 1.00 | 2,305 | 0.3 |
| `C-multi-context` | 2/25 | 8.0% | 3.25 | 3.84 | 4.36 | 6,331 | 0.3 |
| `D-multi-no-critic` | 2/25 | 8.0% | 3.00 | 3.32 | 3.36 | 5,610 | 0.3 |
| `E-multi-no-callers` | 2/25 | 8.0% | 3.62 | 3.24 | 4.03 | 5,033 | 0.2 |
<!-- /RTABLE:holdout_headline -->

<!-- REVIEWER_VERDICT -->
`p50 s` is near zero because every prompt in this run was served from the
on-disk cache — it measures the cache, not the model. `calls / PR` and
`tokens / PR` are the cost figures that mean something.

**The multi-agent design did not earn its cost, and the honest recommendation
is to ship the single agent.**

In this run, the paired per-case counts below show `B-single-context` catching
bugs the multi-agent configs missed and - in two of the three pairings - no
bugs caught only by multi-agent, at roughly 2.7x the tokens.

**That zero is not the whole story, and the report says so.** An earlier run of
the same holdout had all five configs tied, with three bugs caught *only* by
multi-agent configs. A defect in the merge step - `deterministic_critic` ranks
by severity alone, so one verbose agent can fill the whole 8-comment budget -
threw two of them away. The claim that survives both runs is narrower:
multi-agent never *outscored* the single agent on recall, it cost 2.7x in both
runs, and the extra coverage it does find is not reliably delivered.

<!-- RTABLE:holdout_paired -->
| comparison (A vs B) | A only | B only | both | neither |
|---|---|---|---|---|
| `A-single-diff` vs `B-single-context` | 1 | 2 | 2 | 20 |
| `A-single-diff` vs `C-multi-context` | 1 | 0 | 2 | 22 |
| `A-single-diff` vs `D-multi-no-critic` | 2 | 1 | 1 | 21 |
| `A-single-diff` vs `E-multi-no-callers` | 1 | 0 | 2 | 22 |
| `B-single-context` vs `C-multi-context` | 2 | 0 | 2 | 21 |
| `B-single-context` vs `D-multi-no-critic` | 3 | 1 | 1 | 20 |
| `B-single-context` vs `E-multi-no-callers` | 2 | 0 | 2 | 21 |
| `C-multi-context` vs `D-multi-no-critic` | 1 | 1 | 1 | 22 |
| `C-multi-context` vs `E-multi-no-callers` | 0 | 0 | 2 | 23 |
| `D-multi-no-critic` vs `E-multi-no-callers` | 1 | 1 | 1 | 22 |
<!-- /RTABLE:holdout_paired -->

Read the magnitudes with care. A couple of cases out of 25 is well inside
noise, and the right reading is "no evidence multi-agent helps here", not
"multi-agent is proven worse". But the cost difference is *not* noise, and
when a cheaper design matches a more expensive one, the cheaper one ships.

Two caveats matter more than the ranking. The model is a 3B running locally, so
every config sits near the floor and a small real advantage could hide in this
noise. And the dominant failure is not localisation but identification: across
the 25 bugged PRs, more comments landed on the right line while describing the
wrong problem than there were bugs to find at all. The reviewer is looking in
the right place and misreading what it sees — a model-capability problem that
adding agents does not address.
<!-- /REVIEWER_VERDICT -->

### Using it

```powershell
python -m reviewer https://github.com/owner/repo/pull/123
```

Dry-run by default: it prints the comments it would post and exits. Add
`--post` to publish them as a GitHub review, which asks for typed confirmation
first unless `--yes` is also given. Reviews are posted with `event: "COMMENT"`,
never `REQUEST_CHANGES`. `GITHUB_TOKEN` or `GH_TOKEN` is read from the
environment only, never from a file.

The default config is `B-single-context` — the single agent — because that is
what the evaluation above recommends. `--config C-multi-context` still runs the
full planner/specialists/critic pipeline if you want to compare for yourself,
and `--index` points it at an existing Qdrant store so it has caller, callee
and test context to work with; without it the reviewer sees the diff alone.

The bundled GitHub Action (`.github/workflows/pr-review.yml`) runs the reviewer
on a pull request and uploads the comments as an artifact. It holds
`contents: read`, never passes `--post`, and reports "skipped" when no API key
is configured — so a fork's PR cannot make it write anything.

---

## Known limitations

Stated plainly, because each one is a deliberate trade rather than an oversight.

| Limitation | Why | Impact |
|---|---|---|
| Indexing is ~3× slower than the lexical fallback | Every chunk goes through the embedding model | Measured on `pypa/sampleproject` (204 chunks): 31.6s versus 11.4s, and slower still on a shared-CPU free tier. Set `EMBEDDING_BACKEND=tfidf` to trade retrieval quality for speed. |
| Peak memory is ~292 MB | The ONNX inference arena plus the loaded model | Fits a 512 MB host, but not with much to spare. Bounded by `EMBEDDING_BATCH_SIZE`, not by repository size, so a large repo takes longer without taking more memory. |
| Only Python, JS and TS are parsed | Each language needs a grammar | A Go or Rust file is invisible to code retrieval. Commit history still covers it — git is language-agnostic. Adding a language is a parser plus one row in `LANGUAGE_BY_SUFFIX`. |
| No PR or issue ingestion | Would need authenticated GitHub API calls with pagination | Design discussions that never reached a commit message aren't retrievable. |
| Sessions live in memory | Simplest thing that works for a single-user demo | A restart loses every indexed repo, and the app can't run behind multiple workers. |
| Regex query routing | Free, zero latency, right on common phrasings | Misroutes unusual wording containing none of the matched keywords. Measured at 39% accuracy on the eval gold set, though its only failure mode is over-predicting `both`, which costs a wasted search rather than the answer. |
| Plain-English questions retrieve poorly | A behaviour question and a control-flow implementation are far apart in embedding space | 25% hit@5 on the fresh holdout even after index hygiene doubled it. The single largest open problem; see `eval/REPORT.md` Part 2. |
| Abstention is unreliable | A bi-encoder score measures proximity, not relevance | The 0.6 floor never fires on a real repo. The replacements trade precision against recall and none is good; `ABSTAIN_STRATEGY` picks which way to fail. |
| History extraction is O(n) subprocess calls | One `git show --stat` per commit, for simplicity | Slow on repositories with thousands of commits; capped at 500 by default. |

---

## Roadmap

In priority order by expected impact on answer quality.

1. ~~Real embeddings.~~ **Done** — `BAAI/bge-small-en-v1.5` (384-dim) via
   fastembed, swapped in through the existing `embedder_factory` parameter on
   `RepoVectorStore` with no other code changes, exactly as designed.
   fastembed rather than sentence-transformers because it runs on ONNX Runtime
   instead of PyTorch, which is what keeps it inside a 512 MB host. TF-IDF is
   still there behind `EMBEDDING_BACKEND=tfidf`.
2. **PR and issue ingestion.** A third collection from the GitHub REST API, one
   chunk per closed PR kept whole, since a design debate only makes sense read
   end to end.
3. ~~Multi-language support via tree-sitter.~~ **Done** — Python, JavaScript,
   JSX, TypeScript and TSX. `CodeChunk` stayed identical, so `retrieve.py`,
   `generate.py` and the frontend needed no changes at all. Adding Go or Rust
   is a parser module plus one row in `LANGUAGE_BY_SUFFIX`.
4. **LLM routing fallback.** Keep the regex as the fast path; escalate only
   when it's ambiguous.
5. **Persistent, multi-user sessions.** Redis for session metadata plus a
   durable Qdrant path.

---

## Deployment

This is a genuine long-running server process: it shells out to `git`, writes to
local disk, and runs background tasks in-process. It needs a normal server host.

**Vercel, Netlify, and GitHub Pages will not work** — none of them support
arbitrary subprocess execution or persistent local disk. Railway, Render, and
Fly.io all do.

A [`Dockerfile`](Dockerfile) is included. It installs `git` — which the app
shells out to and which the slim Python base image does not include — and
listens on `$PORT`, falling back to 7860.

### Recommended: Hugging Face Spaces + Groq (both free)

Free hosting from one service, a free model from another, each used for the
thing it is actually free at.

**1. Create the Space.** At [huggingface.co/new-space](https://huggingface.co/new-space),
pick **Docker** as the SDK and **CPU basic** as the hardware (the free tier).

**2. Add the Space config** to the top of this README, above everything else —
Spaces reads it to know how to build:

```yaml
---
title: Repo Onboarding Assistant
emoji: 🔍
colorFrom: green
colorTo: gray
sdk: docker
app_port: 7860
---
```

**3. Push the repo** to the Space's git remote.

**4. Add the model settings** in *Settings → Variables and secrets*:

| Name | Kind | Value |
|---|---|---|
| `LLM_BASE_URL` | Variable | `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | Variable | `llama-3.3-70b-versatile` |
| `LLM_API_KEY` | **Secret** | your key from [console.groq.com](https://console.groq.com) |

Make `LLM_API_KEY` a *secret*, not a variable — secrets are not shown in the
Space's public settings. The key never goes in the repository, and never
reaches the browser: the frontend only ever calls this app's own `/chat`.

Two things to expect on the free tier: the Space **sleeps after inactivity**,
so the first visit after a quiet period waits for a cold start, and its disk is
wiped on restart, which clears indexed repos (the same limitation as the
in-memory session dictionary).

### Alternative: frontend and backend deployed separately

By default one process serves both, which needs no configuration. You can
instead put the frontend on a static host (GitHub Pages, Netlify, Vercel,
Cloudflare Pages) and the API somewhere that can run a server process.

The trade is real in both directions: a static host is always-on and instant,
where a free Space sleeps — but you now deploy two things, keep two URLs in
sync, and the API needs CORS.

**1. Point the frontend at the API** with `VITE_API_BASE_URL`. On Vercel or
Netlify, set it as an environment variable; locally, put it in
`frontend/.env.local`:

```
VITE_API_BASE_URL=https://faizz-repo-onboarder.hf.space
```

Note this one is **baked in at build time**, not read at runtime like the
backend's settings — changing it means rebuilding, which on a static host
means triggering a new deploy.

**2. Let the API accept that origin.** Set `ALLOWED_ORIGINS` on the backend to
the frontend's origin — scheme and host, no path, no trailing slash:

```
ALLOWED_ORIGINS = https://faizz.github.io
```

Several are allowed, comma-separated. Until an origin is listed the browser
blocks the request before it is sent, which shows up as a CORS error in the
console rather than anything in the server logs.

**3. Deploy `frontend/` to the static host.** On Vercel or Netlify: root
directory `frontend`, build command `npm run build`, output directory `dist`.

Leaving `VITE_API_BASE_URL` unset keeps the single-process deployment working,
so this is opt-in and both modes share one codebase.

### Other hosts and providers

Railway, Render, and Fly.io all run the same image. Any OpenAI-compatible
provider works — it is **three environment variables and no code change**.

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` |
|---|---|---|
| [Groq](https://console.groq.com) | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| [Google Gemini](https://aistudio.google.com) | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-3.6-flash` |
| [OpenRouter](https://openrouter.ai) | `https://openrouter.ai/api/v1` | a model ending in `:free` |

Hugging Face's router is worth a note: it is OpenAI-compatible too
(`https://router.huggingface.co/v1`), and one token reaches models across
several providers. Its free tier is a **$0.10/month credit cap** though, which
is roughly 50–300 questions depending on the model — Groq's per-minute rate
limit suits a demo better than a hard monthly ceiling.

Model names change over time; check the provider's model list if one stops
resolving. A wrong name surfaces as an `HTTP 404` note in the answer, not a
crash.

### Public-deployment caveats

- **There is no authentication on `POST /index`.** Anyone who can reach the URL
  can make the server clone an arbitrary public repository. Fine for a demo;
  add an API-key gate or rate limit for anything more exposed.
- **Session state is in memory**, so a redeploy clears every indexed repo.
- **Qdrant storage is under `tempfile.gettempdir()`**, so on a host with an
  ephemeral filesystem indexed data won't survive a restart anyway.
