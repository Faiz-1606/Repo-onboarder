# Does a multi-agent PR reviewer beat a single agent?

An evaluation of the reviewer in `reviewer/`, on pull requests with one
deliberately injected bug each.

Every number in this report is injected from a committed script run by
`eval/reviewer/render_report.py`, between `<!-- RTABLE:... -->` markers. None
is typed by hand. Regenerate with:

```powershell
python eval/reviewer/render_report.py --split holdout --inject
```

---

## 1. The question, and why it needs an answer

A multi-agent reviewer is more interesting to build than a single-agent one.
It is also five times the cost per pull request. The only thing that justifies
the extra calls is finding bugs the single call misses, so that is what this
measures — and the brief it was built to was explicit: *if the single agent
matches multi-agent, say so plainly and recommend shipping the cheaper one.*

Five configurations, differing only in how the same context is routed to the
same model:

| config | what it is | calls per PR |
|---|---|---|
| `A-single-diff` | one call, diff only. The cheapest thing that could work. | 1 |
| `B-single-context` | one call, diff **plus** repo context | 1 |
| `C-multi-context` | planner → 3 specialists → critic, with context | ~4–5 |
| `D-multi-no-critic` | C without the critic agent (deterministic merge instead) | ~3–4 |
| `E-multi-no-callers` | C without caller context | ~4 |

A against B isolates what repository context is worth. B against C isolates
what the multi-agent structure is worth, holding context constant — that is
the comparison the headline verdict rests on. D and E remove one piece each,
to attribute any difference to a specific part rather than to "multi-agent"
as a vibe.

---

## 2. Setup

<!-- RTABLE:holdout_setup -->
|  |  |
|---|---|
| model | `qwen2.5-coder:3b` |
| endpoint | http://localhost:11434/v1 |
| temperature | 0.0 |
| completion cap | 2500 |
| reasoning effort | (not sent) |
| throttle | 0.0s between live calls |
| split | holdout |
| cases | 33 (25 bugged, 8 clean) |
| match rule | +/-3 lines plus an LLM judge |
| by bug type | clean: 8, deleted_error_handling: 3, off_by_one: 4, removed_null_check: 3, signature_change: 3, swapped_arguments: 5, wrong_comparison_operator: 4, wrong_variable: 3 |
| by repo | fastapi: 8, flask: 12, hono: 6, requests: 7 |
| by language | python: 27, typescript: 6 |
<!-- /RTABLE:holdout_setup -->

The dataset is 76 pull requests built by `eval/reviewer/build_dataset.py` from
four pinned repository clones, each with exactly one injected bug from a
seven-type list, or no bug at all. It was **committed before anything was run
against it** (commit `7be440f`, "Add the seeded-bug dataset, committed before
anything is scored on it"), and split into dev and holdout at that point.
Prompts were tuned on dev only.

A bug counts as caught when a comment lands within ±3 lines of the gold range
**and** an LLM judge agrees the comment describes the injected defect. Both
conditions are required: the line test alone would credit a comment that
happens to point at the right line while complaining about something else,
which is why `right line, wrong bug` is reported separately below.

---

## 3. Headline results

Read `calls / PR` and `tokens / PR` as the cost, not `p50 s`: every prompt in
this run was served from the on-disk response cache, so the latency column
measures the cache rather than the model. §8 gives the live-call counts that
say so.

<!-- RTABLE:holdout_headline -->
| config | caught | recall | FP / clean PR | FP / bugged PR | calls / PR | tokens / PR | p50 s |
|---|---|---|---|---|---|---|---|
| `A-single-diff` | 3/25 | 12.0% | 4.12 | 4.12 | 1.00 | 2,101 | 0.0 |
| `B-single-context` | 4/25 | 16.0% | 3.12 | 2.12 | 1.00 | 2,305 | 0.3 |
| `C-multi-context` | 2/25 | 8.0% | 3.25 | 3.84 | 4.36 | 6,331 | 0.3 |
| `D-multi-no-critic` | 2/25 | 8.0% | 3.00 | 3.32 | 3.36 | 5,610 | 0.3 |
| `E-multi-no-callers` | 2/25 | 8.0% | 3.62 | 3.24 | 4.03 | 5,033 | 0.2 |
<!-- /RTABLE:holdout_headline -->

---

### The verdict

**The multi-agent design did not earn its cost. Ship the single agent.**

`B-single-context` — one call, with repository context — caught the most bugs
of any config, at one call and 2,305 tokens per PR. `C-multi-context` caught
half as many for 4.36 calls and 6,331 tokens, roughly 2.7× the token cost.
Every multi-agent variant landed at 2/25; both single-agent variants landed
above it.

That is the answer the brief asked for in advance: *if the single agent matches
multi-agent, say so plainly and recommend shipping the cheaper one.* It does,
so that is the recommendation.

**What this verdict is not.** It is not a finding that multi-agent review adds
nothing. It demonstrably added something: in an earlier run of the same
holdout, three bugs were caught *only* by multi-agent configs and by no
single-agent config at all. §9 sets that out in full, along with the merge
defect that threw two of them away — `deterministic_critic` ranks by severity
alone, so one verbose agent can fill the entire 8-comment budget and crowd out
every other agent's findings.

So the claim is narrower than the table makes it look, and it is this:
multi-agent never *outscored* single-agent on total recall in either run, it
cost 2.7× in both, and the extra coverage it produces is not reliably
delivered. That is a cost-effectiveness recommendation, not a verdict on the
architecture. §13 is also relevant: a 3B model is the wrong instrument to
settle the question at all.

It is likewise not a statement that context is worthless. A against B is the
one comparison where the better config also won on the paired count, and
context is by far the cheaper of the two things being tested — though note that
the A/B ordering is not stable across splits, which §10 covers.

---

## 4. Paired win/loss

Recall totals can coincide while the configs disagree case by case, so the
load-bearing statistic is per-case: for each bugged PR, which config caught it.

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

This table is where the verdict actually comes from, and it is more pointed
than the recall column.

In `B-single-context` vs `C-multi-context`, and again in `B-single-context` vs
`E-multi-no-callers`, the multi-agent column is **zero**. Not "fewer" - zero.
Across 25 bugged pull requests, four to five coordinated LLM calls found no
defect that one call with the same context had not already found. The same
holds against the cheaper `A-single-diff` in two of its three multi-agent
pairings. The one row that goes the other way,
`B-single-context` vs `D-multi-no-critic`, has D catching one bug B missed
while B catches three D missed.

**How much weight this bears.** The counts are 0-3 out of 25, where a single
case is 4 percentage points of recall. None of these differences is
statistically meaningful on its own, and a config that "wins 2-0" is one lucky
case away from 1-1.

**And this table is less robust than it looks.** The zero in the multi-agent
column is a property of *this* run. An earlier run of the same holdout, before
the JSON parser was fixed, had all five configs tied at 3/25 with the
single-only and multi-only counts exactly equal in all six single-vs-multi
pairings - and three bugs that only multi-agent configs ever caught. §9 has
that table and the reason the pattern changed: a merge step that lets one
verbose agent take the whole comment budget. Do not read this table as
"multi-agent finds nothing".

The `neither` column is what should actually worry a reader: 20-23 of 25 bugs
went uncaught by both arms of every comparison. That is the real finding here,
and it is about the model rather than the architecture.

---

## 5. By bug type

<!-- RTABLE:holdout_by_bug_type -->
| config | signature change | removed null check | off by one | swapped arguments | wrong comparison operator | wrong variable | deleted error handling |
|---|---|---|---|---|---|---|---|
| `A-single-diff` | 1/3 | 0/3 | 0/4 | 1/5 | 1/4 | 0/3 | 0/3 |
| `B-single-context` | 0/3 | 0/3 | 1/4 | 1/5 | 1/4 | 1/3 | 0/3 |
| `C-multi-context` | 0/3 | 0/3 | 0/4 | 1/5 | 1/4 | 0/3 | 0/3 |
| `D-multi-no-critic` | 0/3 | 0/3 | 0/4 | 1/5 | 0/4 | 0/3 | 1/3 |
| `E-multi-no-callers` | 0/3 | 0/3 | 0/4 | 1/5 | 1/4 | 0/3 | 0/3 |
<!-- /RTABLE:holdout_by_bug_type -->

Cells hold 3-5 cases, so one case is 20-33 percentage points. Nothing in this
table is significant in isolation; it is here to show *where* the catches
happened rather than to rank the configs by type.

Two patterns are worth naming anyway.

**`swapped_arguments` is the only type every config found.** All five caught
exactly 1 of 5. A swapped argument is visible in the changed line itself -
`f(b, a)` where the signature says `f(a, b)` - so it needs no context and no
coordination, only attention to the diff. That is consistent with the rest of
the evidence: the things this reviewer can find, it finds with one call.

**`removed_null_check` and `deleted_error_handling` are near-blind spots.**
0/3 removed null checks across every config, and only `D-multi-no-critic`
caught a deleted error handler. Both of these are bugs of *absence* - the
defect is a line that is no longer there. The reviewer is shown the changed
unit with changed lines marked, which makes an added wrong line salient and a
deleted guard almost invisible. `parse_diff` does compute `deletion_anchors`
for exactly this reason, so the information is present in the prompt; the model
is not using it. That is a prompt-and-model problem with an obvious next
experiment, and it is not one more agents would fix.

### What caller context did for signature-change bugs

The brief asked specifically about this, on the reasonable theory that a
changed function signature is the case where knowing the callers should matter
most. The measurement says it did not help:

| config | caller context? | signature change |
|---|---|---|
| `A-single-diff` | none at all | **1/3** |
| `B-single-context` | yes | 0/3 |
| `C-multi-context` | yes | 0/3 |
| `D-multi-no-critic` | yes | 0/3 |
| `E-multi-no-callers` | no | 0/3 |

The only signature-change bug anyone caught was caught by the one config that
sees **no context whatsoever** - just the diff. Every config given callers
scored zero, and so did the multi-agent config with callers removed.

With n=3 this is close to a coin flip and must not be oversold: the honest
statement is that caller context produced **no measurable benefit on the bug
type it was most expected to help**, not that it is actively harmful. But the
direction is worth taking seriously, because there is a plausible mechanism for
it being real. Caller context lengthens the prompt substantially, and a 3B
model handed a changed function plus three callers plus callees plus tests has
more to lose track of than one handed eight lines of diff. If context costs
more attention than it supplies information, the cheapest config wins - which
is what the `A` column shows here and what the headline recall table hints at
too.

Testing that properly means re-running on a model with the headroom to use the
context it is given. That is §14.1, and it is the single most informative thing
left undone.

---

## 6. By language

<!-- RTABLE:holdout_by_language -->
| config | python | typescript |
|---|---|---|
| `A-single-diff` | 9.5% (n=21) | 25.0% (n=4) |
| `B-single-context` | 14.3% (n=21) | 25.0% (n=4) |
| `C-multi-context` | 4.8% (n=21) | 25.0% (n=4) |
| `D-multi-no-critic` | 4.8% (n=21) | 25.0% (n=4) |
| `E-multi-no-callers` | 4.8% (n=21) | 25.0% (n=4) |
<!-- /RTABLE:holdout_by_language -->

The TypeScript column is 4 bugged cases. Every config scored 25.0% on it,
which is one case - the same case - and carries no information beyond "the
tree-sitter path produces reviewable context at all". It does, which is the
only claim worth making here: the JS/TS repository (`hono`) was added to the
holdout specifically so the non-Python chunker was exercised rather than
assumed.

The Python column is where the configs separate, and it separates the same way
the headline does: `B-single-context` ahead, the three multi-agent configs tied
at the bottom.

---

## 7. False positives

A reviewer that comments on everything catches bugs by accident. The clean PRs
exist to price that: they contain no injected bug, so every comment on one is
a false positive by construction.

<!-- RTABLE:holdout_false_positives -->
| config | clean PRs | FP / clean PR | clean PRs with no comment | FP / bugged PR | right line, wrong bug |
|---|---|---|---|---|---|
| `A-single-diff` | 8 | 4.12 | 0/8 | 4.12 | 25 |
| `B-single-context` | 8 | 3.12 | 2/8 | 2.12 | 27 |
| `C-multi-context` | 8 | 3.25 | 0/8 | 3.84 | 15 |
| `D-multi-no-critic` | 8 | 3.00 | 0/8 | 3.32 | 10 |
| `E-multi-no-callers` | 8 | 3.62 | 0/8 | 3.24 | 11 |
<!-- /RTABLE:holdout_false_positives -->

This is the most alarming table in the report, and the column to read is the
last one.

**`right line, wrong bug` exceeds the number of bugs.** There are 25 bugged
pull requests. `B-single-context` produced 27 comments that landed within ±3
lines of the gold range and were then rejected by the judge as describing
something else; `A-single-diff` produced 25. So the reviewer points at the
right line roughly once per bug and *still* fails to say what is wrong with it.

That reframes the whole evaluation. The bottleneck is not localisation - it is
identification. And localisation is partly handed to the reviewer for free,
since `numbered_source` marks the changed lines with `<== CHANGED`, so
"comment on a changed line" is nearly the null strategy. Stripped of that, what
the recall column measures is almost entirely the model's ability to recognise
a defect it is already staring at.

It also explains why the architecture made no difference. Planning, splitting
the work across specialists and critiquing the result are all ways of deciding
*where to look and what to keep*. None of them helps a model that is looking in
the right place and misreading what it sees.

**Volume is a shipping problem.** 3-4 false positives on every clean pull
request, and `A-single-diff` commented on 8 of 8 clean PRs. Only
`B-single-context` stayed silent on any clean PR at all, and only on 2 of 8. A
reviewer that comments 3-4 times on a correct change would be switched off by a
real team inside a day.

Every config is already capped at 8 comments per PR, and the cap is doing more
work than it looks. On one bugged PR `A-single-diff` produced 18 candidate
comments and `C-multi-context` produced 32, both truncated to 8 - so the raw
model output is several times noisier than these false-positive rates suggest,
and `MAX_COMMENTS_PER_PR` is load-bearing rather than a safety margin.

That cuts against the multi-agent configs in a way the table hides. More
specialists generate more candidates, so more of C's output is thrown away
unseen by the cap than A's. The deterministic merge and the critic are real
work - they dedupe and rank before truncating, which is why the multi-agent
configs have lower false-positive rates per bugged PR than `A-single-diff` -
but `B-single-context` beats all of them on that axis with no critic at all,
simply by writing fewer comments in the first place.

---

## 8. Cost

<!-- RTABLE:holdout_cost -->
| config | calls / PR | live calls / PR | tokens / PR | p50 s | p95 s | comments / PR |
|---|---|---|---|---|---|---|
| `A-single-diff` | 1.00 | 0.00 | 2,101 | 0.0 | 0.0 | 4.21 |
| `B-single-context` | 1.00 | 0.00 | 2,305 | 0.3 | 0.8 | 2.61 |
| `C-multi-context` | 4.36 | 0.15 | 6,331 | 0.3 | 7.0 | 3.82 |
| `D-multi-no-critic` | 3.36 | 0.00 | 5,610 | 0.3 | 0.9 | 3.30 |
| `E-multi-no-callers` | 4.03 | 0.06 | 5,033 | 0.2 | 3.4 | 3.42 |
<!-- /RTABLE:holdout_cost -->

**`live calls / PR` is 0.00–0.15 across every config, so the latency columns
are not a measurement of this reviewer.** They are a measurement of reading
JSON off a local disk. The run was deliberately cache-served — that is what
made it free to repeat after each harness fix — and the honest consequence is
that this report has no latency figure for the model. It is not reported as
one.

Clearing the cache first produces real numbers:

```powershell
Remove-Item -Recurse -Force .reviewer_cache
python eval/reviewer/run_reviewer_eval.py --split holdout
```

The cost comparison does not depend on it. `calls / PR` and `tokens / PR` are
counted from each response's own usage figures, not timed, so they are
unaffected by caching — and for a hosted model they are the cost that matters,
since latency there is dominated by the provider's queue rather than by this
code. Multi-agent costs 3.4–4.4 calls and 5,000–6,300 tokens per pull request
against 1 call and ~2,100–2,300 tokens, which is the comparison the verdict
rests on.

`comments / PR` is worth reading next to §7: the configs are producing 2.6–4.2
comments on an average pull request, bugged or not.

---

## 9. Did the output contract hold?

Recall conflates two different failures: a model that reviewed the code and
found nothing, and a model whose answer could not be read at all. The second
is a harness problem masquerading as a quality result, so it is counted
separately.

<!-- RTABLE:holdout_output_contract -->
| config | PRs needing salvage | agent calls salvaged | PRs with any error | PRs with no mapped unit | unmeasured |
|---|---|---|---|---|---|
| `A-single-diff` | 3/33 | 3 | 0/33 | 0 | 0 |
| `B-single-context` | 2/33 | 2 | 8/33 | 0 | 0 |
| `C-multi-context` | 4/33 | 4 | 0/33 | 0 | 0 |
| `D-multi-no-critic` | 4/33 | 4 | 0/33 | 0 | 0 |
| `E-multi-no-callers` | 2/33 | 2 | 0/33 | 0 | 0 |
<!-- /RTABLE:holdout_output_contract -->

- **PRs needing salvage** — the response was not valid JSON and the comment
  fields had to be recovered positionally (D11).
- **PRs with any error** — chiefly "no JSON object in response": the model
  answered a schema request with prose, which salvage cannot and should not
  rescue.
- **PRs with no mapped unit** — the diff could not be mapped to a changed
  function or class. A real miss: the reviewer never saw the code.
- **unmeasured** — at least one LLM call was refused by the provider, so the
  case is excluded from every rate above rather than scored as a miss (D9).

**Nothing was unmeasured.** The local model has no quota, so no call was
refused anywhere in this run — which is precisely the property that made it the
right place to run the eval (D10).

**The salvage path earned one of the verdict's catches.** Of B's 2 salvaged
pull requests, 1 was a genuine catch; A's 3 and C's 4 salvaged PRs yielded
none. So one of `B-single-context`'s four caught bugs exists only because the
parser stopped discarding complete JSON that happened to quote code. Before
that fix B scored 3/25 and tied with A; after it, 4/25 and ahead. A harness
defect was worth a quarter of the shipping config's recall.

**The best config also had the most unreadable output.** `B-single-context`
reports 8 errored PRs against 0 for every other config — 6 of them among the
25 bugged cases. So B reached 4/25 while roughly a quarter of its bugged
reviews could not be read at all, and none of those 6 was caught. Its ceiling
with a reliable output contract is higher than this table shows, and that is
the strongest argument in the report for spending the next unit of effort on
the prompt rather than on the architecture: fixing the contract is worth more
recall than four extra agents bought.

### Why the multi-agent configs *lost* a catch when the parser improved

Fixing the parser (D11) should only ever add information. It did not help the
multi-agent configs — it hurt them, and the reason is a defect in the merge
step rather than noise.

Before the fix, all five configs caught 3 of 25. After it:

| config | before | after | change |
|---|---|---|---|
| `A-single-diff` | 3/25 | 3/25 | — |
| `B-single-context` | 3/25 | 4/25 | **+1** (`ho-055-swapped_arguments`) |
| `C-multi-context` | 3/25 | 2/25 | **−1** (`fa-038-wrong_variable`) |
| `D-multi-no-critic` | 3/25 | 2/25 | **−1** (`fa-038-wrong_variable`) |
| `E-multi-no-callers` | 3/25 | 2/25 | **−1** (`fl-067-off_by_one`) |

Every multi-agent config lost exactly one bug, and in all three cases the
newly-readable response belonged to the **`correctness`** agent. Taking
`C-multi-context` on `fa-038-wrong_variable`, where the gold line is 1042:

- candidates before the critic: **29**, capped to 8
- all 8 surviving comments: severity `high`, author `correctness`
- all 8 on lines 1226–1282 — nowhere near line 1042
- comments landing on the gold range: **0**

Nothing from `impact` or `tests` survived at all. `deterministic_critic` ranks
candidates by severity and nothing else:

```python
ranked = sorted(merged.values(), key=lambda c: order.get(c.severity, 3))
return ranked[:cap]
```

Python's sort is stable, so among equal severities insertion order wins. The
salvaged `correctness` response contributed a long run of `high` comments about
one region of the file, those filled all 8 slots in insertion order, and every
other agent's findings — including the one that had previously landed on the
bug — were discarded.

**So the comment budget is allocated by volume, not by quality or by agent.**
One verbose response takes the entire review. That makes the multi-agent design
*more* fragile than the single agent rather than merely more expensive: the
single agent has no merge step to lose a finding in, which is part of why `A`
was completely unaffected by the same change.

**This defect was not fixed.** A per-author quota, or a tie-break that
interleaves authors, is an obvious improvement and would plausibly recover
those three bugs — but it is a change to the *product*, made after seeing which
config lost and why, to help the config that lost. That is tuning on the
holdout however good the intention, and it is the one thing this evaluation is
not allowed to do. It belongs in the next round, fitted on dev and then
measured on a split that has never seen it.

**What it does to the verdict — and a claim this retracts.** The pre-fix run
does *not* support "multi-agent finds nothing extra", and it is worth setting
out plainly because it is the strongest evidence against the headline:

| pre-fix pairing | single-only | multi-only | both |
|---|---|---|---|
| `A-single-diff` vs `C-multi-context` | 1 | 1 | 2 |
| `A-single-diff` vs `D-multi-no-critic` | 2 | 2 | 1 |
| `A-single-diff` vs `E-multi-no-callers` | 1 | 1 | 2 |
| `B-single-context` vs `C-multi-context` | 2 | 2 | 1 |
| `B-single-context` vs `D-multi-no-critic` | 3 | 3 | 0 |
| `B-single-context` vs `E-multi-no-callers` | 2 | 2 | 1 |

Perfectly symmetric in every pairing. And in the union, **three bugs were
caught only ever by a multi-agent config** and by no single-agent config at
all: `fa-038-wrong_variable`, `fl-067-off_by_one` and
`fl-070-deleted_error_handling`. Single-agent configs caught 5 distinct bugs
between them; multi-agent configs also caught 5, and they were not the same 5.

So there *is* evidence of complementary coverage, and the "zero multi-only
catches" pattern in §4 is a property of the post-fix run specifically — the
run in which this merge defect ate two of those three bugs. §4 states it as a
fact about its own table, which is correct, but it should not be read as
"multi-agent adds nothing".

The claim that survives both runs is narrower and still decides the question:

1. Multi-agent never **outscored** single-agent on total recall in either run
   — tied at 3/25 before the fix, behind at 2/25 against 4/25 after it.
2. It cost 3.4–4.4 calls and 5,000–6,300 tokens against 1 call and ~2,300, in
   both runs.
3. The extra coverage it does produce is **not reliably delivered**, because
   the merge step can discard it and demonstrably did.

That is a recommendation to ship the single agent on cost-effectiveness, not a
finding that multi-agent review is worthless. The honest next step is to fix
the merge and re-measure, because points 1 and 3 may both be artefacts of a
budget allocated by volume — and if they are, the cost in point 2 might start
buying something.

---

## 10. The dev split, for comparison

Dev is where the prompts were tuned, so its numbers are not evidence about
generalisation. It is here because a large dev/holdout gap is itself worth
seeing, and because both splits were re-run under identical code (D11).


<!-- RTABLE:dev_headline -->
| config | caught | recall | FP / clean PR | FP / bugged PR | calls / PR | tokens / PR | p50 s |
|---|---|---|---|---|---|---|---|
| `A-single-diff` | 6/35 | 17.1% | 4.38 | 4.23 | 1.00 | 1,833 | 8.4 |
| `B-single-context` | 2/35 | 5.7% | 2.88 | 2.97 | 1.00 | 2,585 | 8.0 |
| `C-multi-context` | 2/35 | 5.7% | 1.75 | 3.97 | 4.05 | 5,518 | 17.1 |
| `D-multi-no-critic` | 2/35 | 5.7% | 1.50 | 3.63 | 3.05 | 4,848 | 0.2 |
| `E-multi-no-callers` | 3/35 | 8.6% | 2.38 | 3.77 | 3.84 | 4,669 | 13.4 |
<!-- /RTABLE:dev_headline -->

<!-- RTABLE:dev_by_bug_type -->
| config | signature change | removed null check | off by one | swapped arguments | wrong comparison operator | wrong variable | deleted error handling |
|---|---|---|---|---|---|---|---|
| `A-single-diff` | 0/5 | 2/5 | 0/4 | 1/6 | 1/5 | 1/5 | 1/5 |
| `B-single-context` | 0/5 | 0/5 | 0/4 | 0/6 | 1/5 | 0/5 | 1/5 |
| `C-multi-context` | 0/5 | 0/5 | 0/4 | 0/6 | 0/5 | 0/5 | 2/5 |
| `D-multi-no-critic` | 0/5 | 0/5 | 0/4 | 0/6 | 0/5 | 0/5 | 2/5 |
| `E-multi-no-callers` | 0/5 | 1/5 | 0/4 | 0/6 | 0/5 | 0/5 | 2/5 |
<!-- /RTABLE:dev_by_bug_type -->

### The splits disagree, and that is the most honest number in the report

| config | dev | holdout | pooled | pooled recall |
|---|---|---|---|---|
| `A-single-diff` | **6/35** | 3/25 | **9/60** | **15.0%** |
| `B-single-context` | 2/35 | **4/25** | 6/60 | 10.0% |
| `C-multi-context` | 2/35 | 2/25 | 4/60 | 6.7% |
| `D-multi-no-critic` | 2/35 | 2/25 | 4/60 | 6.7% |
| `E-multi-no-callers` | 3/35 | 2/25 | 5/60 | 8.3% |

**`A-single-diff` and `B-single-context` swap places between the splits.** On
dev, A catches three times as many bugs as B. On the holdout, B catches more
than A. On dev the paired count is A-only 6, B-only 2, **both 0** — the two
configs caught entirely disjoint sets of bugs, with no overlap at all.

This is the cleanest available demonstration that the A-vs-B difference is
noise, and it cuts directly against this report's own recommendation. §3
recommends `B-single-context` because the holdout is the unbiased estimate and
B won it. Pooled over both splits, A is ahead 9/60 to 6/60 — and A is also the
cheapest config in the study and the only one that needs no index at all.

So the recommendation should be read at two different strengths:

- **"Ship a single agent rather than the multi-agent pipeline"** — supported by
  both splits independently. The best multi-agent config reaches 3/35 on dev
  and 2/25 on the holdout; a single agent beats that on both, at a quarter to a
  third of the tokens. This is the part worth acting on.
- **"Ship `B-single-context` specifically"** — *not* settled. The holdout says
  B, dev says A emphatically, pooled says A. B is the defensible default on two
  grounds rather than one, and only the second is stable:

  1. the holdout is the split nothing was tuned on, and B won it — by a single
     case, so this is weak;
  2. **B produces fewer false positives on clean pull requests in both
     splits** — 3.12 against A's 4.12 on the holdout, 2.88 against A's 4.38 on
     dev. That is the one axis on which the two configs are ordered
     *consistently*, and for a reviewer that has to live in someone's pull
     request queue, commenting less on correct code matters as much as finding
     one more bug.

  Even so: a defensible default, not a finding. A is the cheapest config in the
  study and the only one that needs no index at all, which are real arguments
  on the other side. Choosing properly deserves a test built for that question,
  on more than 60 cases.

What the dev split does *not* disturb is the multi-agent conclusion, which is
the same on both splits and is the question this evaluation was built to
answer.

### Signature changes are undetected across both splits

| config | caller context? | signature change, pooled |
|---|---|---|
| `A-single-diff` | none at all | **1/8** |
| `B-single-context` | yes | 0/8 |
| `C-multi-context` | yes | 0/8 |
| `D-multi-no-critic` | yes | 0/8 |
| `E-multi-no-callers` | no | 0/8 |

Every config scored 0/5 on dev. Pooling the splits gives 40 config-case
opportunities on signature changes, of which exactly **one** was caught — by
the config that sees no context whatsoever.

This is a stronger version of the §5 result rather than a different one, and
with 8 cases instead of 3 it is harder to wave away. Caller context was the
single most plausible mechanism by which repository context should help a
reviewer, and on the bug type built to test it, it produced nothing on either
split.

---

## 11. Three defects that made the first holdout attempt worthless

The first attempt ran against Groq's `openai/gpt-oss-120b` and produced a
table. The table was wrong in three independent ways, each of which on its own
would have made the comparison invalid. They are recorded here because the
numbers they produced looked entirely reasonable, and that is the point.

The voided output is kept under `results/voided-groq-800cap/` rather than
deleted.

### 11.1 An 800-token completion cap silenced a reasoning model

The reviewer inherited the Q&A app's `LLM_MAX_TOKENS` of 800.
`openai/gpt-oss-120b` is a reasoning model: it spends completion budget
reasoning *before* it writes anything, and those tokens count against
`max_tokens`. On a long prompt it reasoned past the cap and returned HTTP 200
with `content: ""` and `finish_reason: "length"`.

**41 of 116 cached responses came back empty, and every single one reported
`completion_tokens` of exactly 800** — the cap, to the token. In
`A-single-diff` that was 21 of 33 cases logging "no JSON object in response".
Its reported recall of 0.28 measured a truncation setting.

Worse, those empty responses were **cached**, because the HTTP status was 200
and the text was merely empty — making the failure permanent and free.

Fixed: the reviewer has its own `REVIEWER_MAX_TOKENS` (2500) and an optional
`reasoning_effort`; both are part of the cache key, because both change the
answer. An empty response is now reported as an error, is never cached, and
names `REVIEWER_MAX_TOKENS` in its error text.

### 11.2 A refused call was scored as a missed bug

Of 98 calls in the `C-multi-context` phase, **55 exhausted their retries on
HTTP 429** and 12 failed DNS resolution. A refused call returns empty text —
and the case still went into the denominator with `caught = False`,
indistinguishable from the reviewer reading the code and finding nothing.

The voided summary reports `C-multi-context` at recall 0.2308 against
`B-single-context` at 0.36. That reads as *multi-agent is worse than single
agent*. It comes from 17 cases of which **all 17 had failed calls**. It is the
most dangerous kind of wrong number: directional, plausible, and entirely an
artefact of a free-tier quota.

Fixed: cases with a refused call are flagged `infra_failed`, excluded from
every rate, and reported as `unmeasured`. A paired comparison drops the pair
unless **both** sides ran. "No changed units could be mapped from the diff" is
deliberately *not* treated this way — that is the reviewer genuinely failing to
see the code, and it stays counted as a miss.

### 11.3 The throttle limited the wrong quantity

The client enforced two seconds between calls. The ceiling is on tokens:

```
x-ratelimit-limit-tokens: 8000        per minute, in the response headers
tokens per day (TPD): Limit 200000    stated only in the body of the 429
```

A single-agent review costs 2,316 tokens per PR in config A and 3,378 in
config B, so one call per PR fits inside 8,000 tokens a minute by itself —
which is exactly why A and B completed cleanly and nothing warned us. A
five-call multi-agent review costs 15,000–30,000 and cannot fit in a
one-minute bucket however the calls are spaced.

Backoff compounded it: four attempts capped at 30 seconds could wait about 30
seconds in total, less than half a window, so each call was abandoned while the
quota it needed was still refilling.

Fixed: the client keeps a rolling 60-second token ledger and waits for room
before spending, releases the reservation when a call is refused, retries six
times with sleeps capped at 90 seconds, and parses the Go-style duration
headers (`547ms`, `1m26.4s`) that `float()` could not read.

---

## 12. Why this does not run on the free hosted tier

With the throttle fixed, the run becomes survivable but not affordable.
Measured cost per PR against the daily ceiling of 200,000 tokens:

| config | tokens / PR (measured) | × 33 cases |
|---|---|---|
| `A-single-diff` | 2,316 | ~76k |
| `B-single-context` | 3,378 | ~111k |
| multi-agent, 4–11 calls at ~4,500 each | ~23,000 | ~740k each |

A and B together are 187k — one day's quota almost exactly, with 13k to spare.
The three multi-agent configs are roughly 2.2M tokens between them: **about
eleven days** of free-tier quota for a single holdout, with every prompt change
restarting the clock.

So the holdout reported above runs on local `qwen2.5-coder:3b` instead, which
is free, unmetered, and the same model the dev split used. The comparison the
brief asks for only requires both arms on the same model, and local supplies
that. D10 records the decision; the response cache makes a multi-day hosted run
possible later without repeating any work.

---

## 13. Limitations

These are the reasons to distrust the numbers above, stated before anyone else
has to find them.

1. **The model is small.** A 3B parameter model is weak at defect detection.
   With 25 bugged holdout cases, a one-case difference between configs is
   noise. This evaluation can detect a large effect and cannot resolve a small
   one. A null result here is therefore *consistent with* multi-agent being
   mildly better — it is not proof that it is not.
2. **The holdout is 33 cases.** Per-bug-type cells hold 3–5 cases each, so a
   per-type rate moves 20–33 percentage points per case. Read those cells as
   direction at best.
3. **The judge is an LLM.** It decides whether a comment describes the injected
   bug, so it sits directly in the recall number.
   `eval/reviewer/SPOT_CHECK.md` puts 15 of its decisions in front of a human
   for exactly this reason, sampled across both verdicts so it can expose a
   judge that is too harsh as readily as one that is too generous.
4. **Injected bugs are not real bugs.** They are small, local, and
   syntactically valid by construction. Real regressions are often none of
   those things, so this measures a specific and somewhat easy slice of review.
5. **Context is capped.** At most 3 changed units per PR, 3 callers, 3 callees,
   2 tests, 3 commits, and 900 characters per snippet. Those caps bound what
   any config can see, and a bug whose evidence lies outside them is
   unfindable in principle.
6. **One run per config.** Temperature is 0 and the model is pinned, so a
   rerun is identical — but that is reproducibility, not a confidence
   interval. Nothing here is repeated across seeds.
7. **Two holdout cases have a gold line past the end of their file.**
   `fl-068-deleted_error_handling` and `fl-072-deleted_error_handling` both
   point at line 59 of a `src/flask/__init__.py` that is 58 lines long: a
   `raise` on the file's last line was deleted, the file shrank, and the gold
   location did not follow. `validate_cases.py` missed it because the window
   check clamps its upper bound to the file length, so the window came out
   empty, and an empty window matched nothing and reported nothing.

   The ±3 line tolerance means both cases remain catchable — a comment on
   lines 56–58 still counts — so this understates `deleted_error_handling`
   rather than invalidating it, on 2 of the 25 bugged holdout cases.

   **These were not corrected.** Editing gold locations after seeing the
   results is how a holdout stops being a holdout, even when the edit is
   defensible, and "move the gold to where the model was looking" is the exact
   shape of the mistake to avoid. The validator now checks for it explicitly
   so the next dataset build cannot repeat it, and the defect is reported here
   instead of being quietly fixed.

---

## 14. What I would do next

In rough order of what would most change the conclusion:

1. **Re-run on a stronger model.** The null result is most likely a floor
   effect: if every config finds almost nothing, nothing can separate them. The
   code is ready for this; only quota stands in the way.
2. **Fix the output contract before adding agents.** Salvage recovers reviews
   the parser was dropping, but a model that answers a schema request with
   prose is a prompt problem, and prompt effort is cheaper than another agent.
3. **Grow the gold set.** 33 holdout cases cannot resolve the differences this
   question is actually about.
4. **Measure comment quality, not just location.** The eval scores *where* a
   comment points and *whether* it names the injected defect. It says nothing
   about whether the comment would help a human, which is what a reviewer is
   for.
