# Label changes

Every change to `eval/gold.jsonl` made **after** the gold set was first
committed, with the reason. The rule for this eval: once the gold set is
committed and a config has been run against it, only labels that are
*verifiably wrong* may be fixed — never labels that merely make the numbers
look better.

The gold set was committed in `adbe4df` before any retrieval config was run.

## Pre-commit (not label changes, recorded for completeness)

Before the first commit, `eval/validate_gold.py` flagged 7 of the 20
`type="nl"` questions for sharing a distinctive token with their own gold
span. All 7 were rewritten rather than widening the checker's
common-English list, because widening the list to pass my own questions would
have defeated the check. The flagged tokens were:

| id | leaked token | fix |
|---|---|---|
| `r-nl-01` | `bytes` | asked about "the size of what it is about to send" |
| `r-nl-04` | `character` | asked about "how to decode a reply" |
| `f-nl-01` | `contents` | dropped the word; "hand something stored on disk back" |
| `f-nl-05` | `module` | asked about "a given dotted name" |
| `f-nl-06` | `handler` | asked what "the application knows how to deal with" |
| `a-nl-01` | `status` | asked about "numeric results" |
| `a-nl-05` | `function` | dropped the word; "a blocking view" |

After the rewrites all three validator checks pass: 35/35 gold spans match a
real chunk boundary, 14/14 gold commits are inside the indexed 500-commit
window, and no `nl` question shares a distinctive token with its gold span.

## Post-commit changes

**None.** After the full run, `eval/failure_analysis.py` was reviewed for every
miss in every config and proposed `label-error` for none of them. Two misses
were examined by hand as label candidates and both labels were kept:

| id | why it looked like a label error | why the label stands |
|---|---|---|
| `f-nl-05` | dense ranked `src/flask/sansio/app.py:508-519` first, and flask handles root paths in `sansio/scaffold.py` too | the question asks how the folder is *worked out*, which is `get_root_path` in `helpers.py`; the other sites consume its result |
| `a-nl-03` | dense ranked `fastapi/dependencies/utils.py:884-905` first | that code merges values during dependency solving; `deep_dict_update` in `utils.py` is the general nested-mapping merge the question describes |

Note that keeping a label is the costly choice here - both of these would have
become hits had I moved the gold to what the retriever returned. That is
exactly the pressure this file exists to resist.

## Human spot check: done, 15/15 correct

The 15-question stratified spot check in `SPOT_CHECK.md` was verified by the
repository owner on 2026-11-21. **All 15 labels were confirmed correct** - 3
commit, 4 identifier, 5 nl and 3 unanswerable. No corrections were needed, so
the gold set stands as committed in `adbe4df`.

That is the only external check on an otherwise AI-written gold set, and it
passing is what licenses treating the first split's numbers as meaningful.

## Second holdout

`eval/gold_holdout2.jsonl` (28 questions: 20 answerable + 8 unanswerable) was
built and committed before any fix existed, for the same reason the first gold
set was committed before any config ran. Its builder asserts that no question
text, gold span or gold commit is reused from `gold.jsonl`, so it is genuinely
unseen. It has **not** been spot-checked by hand.

Two of its `nl` questions were flagged by the leakage check and rewritten
before commit:

| id | leaked token | fix |
|---|---|---|
| `r2-nl-02` | `comma`, `quoted`, `separated` | target switched to `urldefragauth`; the `parse_list_header` docstring is saturated with the question's own vocabulary |
| `f2-nl-01` | `outside` | the `send_from_directory` docstring also contains `folder` and `serve`, so the question avoids all three |

<!--
Template for an entry:

### <question id> - <date>
**Was:** <old label>
**Now:** <new label>
**Why it was wrong:** <evidence, e.g. the span was off by one chunk boundary,
or the commit is outside the indexed window>
**Found by:** <which config's failure analysis surfaced it>
-->
