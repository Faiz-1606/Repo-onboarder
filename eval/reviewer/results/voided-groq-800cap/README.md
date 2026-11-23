# Voided: the Groq run with an 800-token completion cap

These files are kept as evidence of a defect, **not as results**. Nothing in
`eval/reviewer/REPORT.md` cites them.

`openai/gpt-oss-120b` is a reasoning model. It spends completion budget on
reasoning before it writes anything, and those tokens count against
`max_tokens`. The reviewer inherited the Q&A app's cap of 800, so on a long
prompt the model reasoned past the cap and returned HTTP 200 with
`content: ""` and `finish_reason: "length"`.

Measured: 41 of 116 cached responses came back empty, and **every one of them
reported `completion_tokens` of exactly 800** - the cap, to the token. In
`A-single-diff-holdout.jsonl` that is 21 of 33 cases carrying
`"single: no JSON object in response"`. Its recall of 0.28 therefore measures
a truncation setting, not the reviewer.

The client now treats an empty response as the error it is, refuses to cache
it, and names `REVIEWER_MAX_TOKENS` in the error text. `max_tokens` and
`reasoning_effort` are part of the cache key, so the two budgets can never be
mixed in one comparison. See D9 and D10 in `docs/reviewer/DECISIONS.md`.

`summary-holdout.json` here also shows why refused calls must not be scored:
it reports `C-multi-context` recall 0.2308 against `B-single-context` 0.36 -
"multi-agent is worse" - from 17 cases of which **all 17** had failed calls.
