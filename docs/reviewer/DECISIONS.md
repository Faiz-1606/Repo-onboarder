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
