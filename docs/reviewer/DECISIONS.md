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
