# PR reviewer: decisions

A running record of choices made while building the multi-agent PR reviewer,
with the reasoning. Decisions that turned out to be wrong are corrected in
place with a note, not quietly rewritten.

---

## D1. The model the eval runs on, and why it is not Groq

**Decision:** run the evaluation against a local Ollama model, pinned by name
in config, over the same OpenAI-compatible interface the app already uses.

**Why not Groq:** there is no API key in this environment — `LLM_API_KEY`,
`GROQ_API_KEY` and `OPENAI_API_KEY` are all unset and there is no `.env`. I do
not handle the repository owner's keys, so I cannot supply one. The code
targets any OpenAI-compatible endpoint, so pointing it at Groq is a matter of
two environment variables; the throttling and backoff asked for in the brief
are implemented and exercised, they are simply not exercised *against Groq*.

**What this costs the result:** the absolute bug-detection rates below are a
property of the small local model, not of the architecture. The *relative*
comparison between configs is the thing being measured and every config sees
the same model, same temperature, same context — so a difference between
configs is attributable. An absolute number from this eval should not be read
as "this is how well the reviewer works"; it should be read as "this is how
these five designs compare on this model".

**Measurements that forced this:**

| | |
|---|---|
| `qwen2.5:0.5b`, cold | 65.5 s for 89 completion tokens |
| `qwen2.5:0.5b`, warm | 37 tok/s |
| Machine | 16 cores, 15.4 GB RAM (0.4 GB free), RTX 3050 with 4 GB VRAM |

`qwen2.5:0.5b` emits valid JSON but is not usable for this task: on a diff whose
only change is a deleted `if user is None` guard, it reported "missing a closing
parenthesis". It identifies the schema correctly and the bug not at all. A model
that cannot find a deliberately blatant seeded bug would score every config at
zero and the comparison would measure nothing, so a larger model was pulled.

4 GB of VRAM is the binding constraint on model size. A 7B at Q4 is ~4.7 GB and
would spill to system RAM, of which 0.4 GB is free. A 3B at Q4 is ~1.9 GB and
fits in VRAM, so `qwen2.5-coder:3b` is the pick — code-specialised, and the
largest thing that fits.

---

## D2. Where the reviewer gets test files from

**Decision:** add a second Qdrant collection, `test_chunks`, holding exactly
the chunks the main collection now excludes.

**Why:** the retrieval eval made `EXCLUDE_NON_LIBRARY_CODE` default to on,
because test code crowded out the library and was the single largest cause of
retrieval misses. The reviewer needs the opposite: it must find the tests for a
changed function in order to say "this behaviour changed and no test covers
it". Those two needs are not in conflict once the chunks live in separate
collections — the Q&A path searches `code_chunks` and never sees tests, and the
reviewer searches `test_chunks` on purpose.

**Rejected alternative:** turning exclusion off for the reviewer and indexing
one combined collection. That would have reversed a measured improvement to the
Q&A path, and would have cost a second full index of every repo.

---

## D3. Callers come from the existing payload filter, not a new graph

**Decision:** find callers with the payload filter already in the vector store:
a chunk's `calls` array lists its callees, and Qdrant matches a keyword against
an array field if any element matches. So the callers of `foo` are the chunks
whose `calls` array contains `foo`, which is one filtered search.

**Why:** the brief allowed for "add reverse call-graph edges if the graph only
stores callees". It turned out not to be necessary — the reverse edge is already
queryable, because `calls` is stored as a list on every chunk and
`RepoVectorStore.search` already accepts `filter_field` / `filter_value`. The
cheapest correct change is no change.

**Caveat recorded honestly:** the chunker's `calls` extraction is name-based
(`ast.Call` with a `Name` or `Attribute` target), so it is a *syntactic*
approximation. Two different functions with the same method name are
indistinguishable, and a call through a variable is invisible. Caller context is
therefore best-effort, and the eval measures whether that is good enough rather
than assuming it.

---

## D4. Head files are parsed on the fly; the index is not rebuilt per PR

**Decision:** as the brief specifies — the base index stays as it is, and each
changed file's head version is parsed in-process to map hunks onto changed
functions and classes.

**Why it matters for correctness:** a hunk's line numbers refer to the head
version, so mapping them against the indexed (base) chunk boundaries would be
off by whatever the diff shifted. Parsing head is the only way to get the right
unit for a line.

---

## D5. Caching and reproducibility

**Decision:** temperature 0, model pinned by name in config, and every LLM
response cached on disk under a key that hashes the model, the temperature, the
system prompt and the user prompt.

**Why:** the brief asks for free, reproducible reruns. It also makes the eval
honest in a second way — a rerun after a prompt change only re-calls the agents
whose prompt actually changed, so a config comparison cannot drift because of
sampling noise between runs.

**Consequence to watch:** a cache keyed on the prompt means a *prompt* change
invalidates, but a *model* change also invalidates (the model name is in the
key). That is deliberate; silently serving a different model's answer from
cache would be worse than re-paying for the call.

---

## D6. The reviewer's index uses TF-IDF, not the dense backend

**Decision:** build the reviewer's `code_chunks` and `test_chunks` collections
with `TfidfEmbedder`, even though the Q&A path now defaults to dense.

**Why it is sound rather than lazy:** look at what the reviewer actually asks
the index for.

| lookup | query | what decides the result |
|---|---|---|
| callers | `calls` array contains the unit name | the payload filter |
| callees | `name` equals the callee name | the payload filter |
| tests (primary) | test `calls` array contains the unit name | the payload filter |
| tests (fallback) | semantic search for the unit name | the vectors |

Three of the four are exact-name payload filters, where the vector only orders
results that the filter already restricted to the right answer. Only the test
fallback is genuinely semantic, and it is the weaker of the two test lookups by
construction - the primary one is evidence that a test calls the unit, the
fallback is a hint that a test mentions it.

**What it buys:** the retrieval eval measured dense indexing of these repos at
roughly 2 chunks/second, which is hours for four repos. TF-IDF is seconds. That
difference is what makes it possible to rebuild the index as part of the eval
run rather than treating it as a fixed cost.

**The honest caveat:** if the test *fallback* turns out to be carrying the
`tests` agent, this choice would be understating that agent. The eval reports
how often tests were found at all, which is what would reveal it.

---

## D7. A filtered lookup still needs a non-empty query vector

**Found by a test, not by reasoning.** `RepoVectorStore.search` bails at
`if not any(vector): return []` before the payload filter is consulted. With
TF-IDF that fires whenever no query token is in the corpus vocabulary, so a
filter that *would* have matched returns nothing.

**Why it is benign here, and how that was checked.** The `calls` array is
derived from the source by the chunker, so a chunk that calls `foo`
necessarily contains the token `foo`. The vocabulary is fitted over every
chunk, so any name reachable through a `calls` filter is in it. The failure can
only occur for a name that appears nowhere in the corpus - in which case there
is genuinely nothing to find.

The test fixture that exposed this declared `calls=["hash_password"]` on a body
of `pass`, which cannot occur in real code. The fixture was impossible, not the
lookup broken, and it now generates bodies that actually call what they claim.

**The residual risk, stated:** `TFIDF_MAX_FEATURES` is 4096, and the retrieval
eval measured fastapi's vocabulary at 9969 terms with 59% dropped. A rare
symbol cut by that cap would be unreachable through this path even though its
`calls` edge exists. Dense embeddings never produce a zero vector and so never
hit this; it is specific to the TF-IDF reviewer index chosen in D6.

---

## D8. Supersedes D1: the holdout runs on Groq, dev ran on a local 3B

D1 said no API key existed and the eval would run on a local model. A key was
supplied afterwards, so the position is now:

| split | backend | model | why |
|---|---|---|---|
| dev | local Ollama | `qwen2.5-coder:3b` | no key existed when dev was run; prompts were tuned here |
| holdout | Groq | `openai/gpt-oss-120b` | key supplied; the strongest model available on the account |

**The requested model did not exist.** `llama-3.3-70b-versatile` returned
`model_not_found` - the key authenticated fine, Groq had simply rotated it off
the account. `GET /models` returned 11 models, of which three were usable chat
models with a workable context window: `openai/gpt-oss-120b`,
`openai/gpt-oss-20b` and `qwen/qwen3.8-27b`. All three correctly identified a
deleted null check on a probe; `gpt-oss-120b` was the most precise (it named
`AttributeError` and the exact line, where qwen said `TypeError`), at 1.5s, so
it was chosen.

**What this does to the comparison.** Dev and holdout numbers are **not
comparable to each other** - they are different models. Within the holdout,
every config sees the same model, same temperature, same context, so the
between-config comparison there is sound and is the one the verdict rests on.
The dev numbers keep their own value as the record of what prompt tuning was
done and on what, which is what keeps the holdout honest.

**Prompts were frozen before the holdout ran** and were not touched after the
model changed. Tuning them for `gpt-oss-120b` would have made the holdout a
second dev set.

**Cost.** The response cache keys on the model name, so switching invalidated
every cached 3B response and the holdout paid full price. That is deliberate:
serving a 3B answer to a 120B question would silently corrupt the comparison.

---

## D9. A refused call is not a missed bug

**Decision:** the eval now reports a case whose LLM calls were refused as
**unmeasured** and leaves it out of recall entirely, rather than scoring it.
The client also throttles on a **token budget** rather than a fixed interval
between calls.

**What happened.** The first Groq holdout attempt ran configs A and B to
completion — 86 live calls, 86 successes, zero refusals — and then fell apart
in config C. Of 98 calls in the C phase, 55 exhausted all four retries with
HTTP 429 and 12 failed DNS resolution. Only 31 succeeded. Individual cases were
taking 2,000 seconds and producing nothing.

**The cause, from the server's own headers:**

    x-ratelimit-limit-requests: 1000     (per day  - never the binding one)
    x-ratelimit-limit-tokens:   8000     (per minute - this is what bites)

A single-agent review costs 2,316 tokens per PR in config A and 3,378 in
config B, so one call per PR fits inside 8,000 tokens a minute on its own —
which is exactly why A and B sailed through and nothing warned us. A five-call
multi-agent review costs 15,000–30,000 tokens, which cannot fit in a
one-minute bucket however the calls are spaced. The old throttle enforced two
seconds between calls, a limit of the wrong *shape*: it bounded call rate when
the ceiling was on tokens.

Backoff made it worse. Four attempts capped at 30 seconds each could wait at
most ~30 seconds in total, less than half a window, so every call was abandoned
while the quota it needed was still refilling.

**Why this is a correctness bug and not just a slow run.** A refused call
returns empty text. The pipeline records the error, but the case still went
into the denominator with `caught = False` — indistinguishable from the
reviewer reading the code and finding nothing. Had that run finished, config C
would have reported a recall far below A and B, and the honest-looking
conclusion would have been "multi-agent is worse". The number would have
measured a free-tier quota and nothing else. It is the most dangerous class of
wrong number: directional, plausible, and entirely an artefact.

**The fix, in three parts:**

1. `LLMClient` keeps a rolling 60-second ledger of tokens spent and waits for
   room before spending more (`REVIEWER_TOKENS_PER_MINUTE`, default 8000, used
   at `REVIEWER_RATE_HEADROOM` 0.8 because the pre-call estimate cannot be
   exact — gpt-oss bills reasoning tokens that never appear in the response).
   A refused call releases its reservation, so a run of 429s does not throttle
   the client against quota it never used. A call larger than the whole budget
   is let through on an empty window rather than deadlocking.
2. Retries go to 6 with the per-sleep cap at 90 seconds, so the client can
   outwait a full window. `Retry-After` and Groq's `x-ratelimit-reset-tokens`
   are both honoured; the latter is a Go-style duration (`547ms`, `1m26.4s`)
   that `float()` cannot read, so it used to fall through to a blind
   exponential guess — the whole point of the header being to replace the
   guess.
3. `summarise()` and `paired()` exclude cases flagged `infra_failed`, and the
   summary reports `n_unmeasured` alongside every rate. A paired comparison
   drops the pair unless **both** sides ran. The marker list deliberately
   excludes "no changed units could be mapped from the diff": that is the
   reviewer genuinely failing to see the code, a real miss, and it stays in the
   denominator.

**Also fixed while here:** results are written per case rather than per config.
The killed run lost all 16 completed C cases because the file was only written
when a config finished.

**What this costs.** At 8,000 tokens a minute a five-call review needs two to
four minutes of quota, so the multi-agent configs run at roughly two cases
every five minutes. The remaining three configs are a ~3 hour wall-clock run
that is mostly sleeping. The cache makes the already-completed work free, so
A and B replay in seconds.

**What it does not fix.** Nothing here makes multi-agent cheaper; it makes its
cost *visible and survivable*. If the verdict is that five calls do not buy
more bugs than one, this rate limit is a second, independent argument for the
same conclusion — and one that matters on free infrastructure.

---

## D10. The holdout runs locally, because the free tier cannot finish it

**Decision:** run the five-config holdout on local `qwen2.5-coder:3b` — the
same model the dev split used — and treat the Groq attempt as unfinishable on
free infrastructure. This supersedes D8.

**The wall, in the provider's own words.** Groq states the binding limit only
in the body of the 429, not in the rate-limit headers:

    Rate limit reached for model `openai/gpt-oss-120b` ... service tier
    `on_demand` on tokens per day (TPD): Limit 200000, Used 199668

So there are two ceilings, and the one that matters was invisible until it was
hit: **8,000 tokens per minute and 200,000 per day.** The earlier diagnosis in
D9 read the per-minute header and stopped there, which was half the story and
the less important half. The token-aware throttle from D9 is still right and
still needed — it is what keeps a run inside the per-minute bucket — but no
amount of throttling buys more than 200,000 tokens in a day.

**What the holdout actually costs.** Measured tokens per PR, from the run:

| config | tokens / PR | x 33 cases |
|---|---|---|
| `A-single-diff` | 2,316 | ~76k |
| `B-single-context` | 3,378 | ~111k |
| multi-agent (4–11 calls, ~4,500 each) | ~23,000 | ~740k each |

A and B together are 187k — which is why they completed, and why nothing warned
us: they fit inside one day's quota almost exactly, with 13k to spare. The
three multi-agent configs are roughly 2.2M tokens between them. At 200k a day
that is **about eleven days** of free-tier quota for one holdout.

**Why not spread it over eleven days.** The cache makes that genuinely
possible, and it remains available. It is not the right default for a portfolio
project: eleven days of wall-clock for one table, with every prompt change
restarting the clock, is a worse answer than a complete table today.

**Why local is sound for the question being asked.** The brief's central
question is comparative — does a five-call multi-agent review find more bugs
than one call? That comparison only requires both arms to run on the *same*
model, which local gives for free and without a quota. It also makes the dev
and holdout splits directly comparable again, which D8 had broken.

**What is lost.** A 3B model is weak at this task: dev recall was 5.7–11.4%.
With 25 bugged holdout cases, a one-case difference between configs is noise,
so the holdout can show a large effect but cannot resolve a small one. That is
a limitation of the measurement and is reported as one. The stronger-model
version of the same table is a quota away, not a code change away.

**Also recorded:** `max_tokens` and `reasoning_effort` are now part of the
cache key (D9), so the dev results in STATUS.md — produced under the old
800-token cap — will not be served from cache if dev is ever re-run. Those
numbers stand as what was measured at the time, under a cap that, on a
non-reasoning model like qwen2.5-coder, truncated nothing: of the 41 empty
responses, **all 41 were gpt-oss**. The dev split is untouched by the defect.

---

## D11. Reading JSON written by something that is quoting code

**Decision:** when strict JSON parsing fails, try escaping quotes that were
obviously meant literally; if that also fails, recover the comment fields
**positionally** using the known schema. Record on every agent run whether
salvage was needed, and report it.

**Why there is a problem at all.** A review comment quotes the line it is
complaining about, and code is full of quote characters. The model writes:

    "evidence": "return name.lower().endswith((".html", ".htm"))"

which is complete, correct in substance, and not valid JSON. Measured on the
local holdout run: of 59 unparseable responses, **43 were whole,
correctly-closed JSON objects** rejected for exactly this. Every one was
discarded as "no JSON object in response", so the loss landed on recall and
looked like the model failing to find bugs. 34 responses and 394 comments were
recovered once this was fixed.

**Why two passes rather than one.** The first pass escapes a `"` whose next
non-whitespace character is not one of `,:}]` — the only things that may
legally follow a string. That handles `rpartition(".")`. It cannot handle
`".html",`, because an embedded quote-comma is character-for-character
identical to a legitimate string end followed by a comma. No local rule can
separate those, so the second pass stops trying to fix the syntax and reads by
position instead: everything between one known key and the next belongs to the
first key, whatever quotes it contains. The value's own closing quote is the
last `"` before the structural tail, which is what makes the boundary
recoverable.

That is only sound because this schema is fixed and flat. It is not a general
JSON parser and is not used as one — `parse_plan` still requires real JSON.

**What is deliberately not relaxed.** A salvaged comment missing `file`, `line`
or `problem` is still dropped. Prose with no field keys in it still fails, and
must: 12 of the 59 were the model answering with an essay instead of a review,
which is a real failure of the output contract and stays counted as one.

**Honesty note: is this tuning against the holdout?** The defect was found by
reading the holdout run's cached responses, so the question is fair. It is not
tuning: no prompt changed, and nothing was fitted to which cases are bugged or
where their gold lines are — the fix is "read what the model actually said"
and would apply identically to any split. To keep that verifiable, **both dev
and holdout were re-run under the fixed parser**, so the two splits are
measured by the same code and dev remains the only set anything was tuned on.

**Disclosed, not buried.** `cases_needing_salvage` and
`agent_runs_needing_salvage` are in the summary and in the report's own table.
A config that only looks good because the salvage path rescued it is a config
whose output contract is not holding, and the reader should be able to see
that.
