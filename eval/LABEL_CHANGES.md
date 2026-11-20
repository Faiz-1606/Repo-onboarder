# Label changes

Every change to `eval/gold.jsonl` made **after** the gold set was first
committed, with the reason. The rule for this eval: once the gold set is
committed and a config has been run against it, only labels that are
*verifiably wrong* may be fixed — never labels that merely make the numbers
look better.

The gold set was committed in `9fe9026` before any retrieval config was run.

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

None yet.

<!--
Template for an entry:

### <question id> - <date>
**Was:** <old label>
**Now:** <new label>
**Why it was wrong:** <evidence, e.g. the span was off by one chunk boundary,
or the commit is outside the indexed window>
**Found by:** <which config's failure analysis surfaced it>
-->
