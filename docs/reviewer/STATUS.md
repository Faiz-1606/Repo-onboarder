# PR reviewer: status

## Done and committed

| Piece | State |
|---|---|
| `reviewer/` package | diff→unit mapping, context, 5 agents, critic, pipeline, 5 configs |
| CLI | `python -m reviewer <pr-url> [--post]`, dry-run by default, defaults to `B-single-context` |
| `POST /api/review` | wired, registered, returns comments + usage + `had_repo_context`; never posts |
| Frontend | `ReviewPanel.tsx`, mounted on both the landing and ready phases, typechecks clean |
| GitHub Action | dry-run only, `contents: read`, uploads an artifact, never `--post` |
| Seeded-bug dataset | 76 cases (60 bugged, 16 clean), all 7 bug types ≥ 8 |
| Holdout | committed in `7be440f` **before** anything was scored on it |
| Holdout run | all 5 configs, 33/33 cases, 0 unmeasured — `summary-holdout.json` |
| Report | `eval/reviewer/REPORT.md`, every number injected by `render_report.py` |
| Spot check | `eval/reviewer/SPOT_CHECK.md`, 15 judged comments, 7 accepted / 8 rejected |
| README | Mermaid architecture diagram + generated headline and paired tables |
| Decisions | `docs/reviewer/DECISIONS.md`, D1–D11 |
| Tests | 343 passing |

## The result

**Ship the single agent.** On the held-out split, `B-single-context` caught
4/25 at 1 call and 2,305 tokens per PR; every multi-agent config caught 2/25
at 3.4–4.4 calls and 5,000–6,300 tokens. In the paired per-case counts,
`C-multi-context` and `E-multi-no-callers` each caught **zero** bugs that B
missed. Across all ten pairings there is no instance of multi-agent finding
something single-agent could not.

The magnitudes are small (0–3 cases of 25), so the claim is "no evidence of
benefit", not "multi-agent is worse". The cost difference is what decides it.
The CLI and API defaults were changed to `B-single-context` to match.

## Both splits are done

Dev was re-run under the fixed parser so both splits are measured by identical
code (D11), and its tables are injected in §10 of the report.

| config | dev | holdout | pooled |
|---|---|---|---|
| `A-single-diff` | **6/35** | 3/25 | **9/60** |
| `B-single-context` | 2/35 | **4/25** | 6/60 |
| `C-multi-context` | 2/35 | 2/25 | 4/60 |
| `D-multi-no-critic` | 2/35 | 2/25 | 4/60 |
| `E-multi-no-callers` | 3/35 | 2/25 | 5/60 |

A and B swap places between splits — on dev their paired count is A-only 6,
B-only 2, both **0**. So "ship a single agent" holds on both splits; "ship
`B-single-context` specifically" does not, and B remains the default on the
one axis that *is* consistent: fewer false positives on clean PRs in both
splits.

Signature changes pooled: 1 catch in 40 config-case opportunities, by the
config with no context at all.

## Known gaps, deliberately left

1. **No latency figure.** The holdout run was cache-served (`live calls / PR`
   of 0.00–0.15), so its p50/p95 measured disk reads. Rather than pass those
   off as model latency, the report says it has no latency measurement and
   gives the cache-clearing commands that would produce one. Calls and tokens
   are counted from each response's usage, so they are unaffected.

2. **Two holdout cases have a gold line past the end of their file** —
   `fl-068` and `fl-072`, line 59 of a 58-line `src/flask/__init__.py`. The ±3
   tolerance keeps them catchable, so this understates
   `deleted_error_handling` on 2 of 25 cases. **Not corrected**: editing gold
   after seeing results is how a holdout stops being one.
   `validate_cases.py` now fails on it, so the next dataset build cannot
   repeat it. It currently reports 74/76 sound for this reason.

3. **The Mermaid diagram is eyeballed, not executed.** The browser pane only
   renders local files as static snapshots, so the diagram was reviewed by
   reading rather than by rendering. If it breaks on GitHub, the likely cause
   is a label the parser reads as syntax.

4. **Groq cannot run this eval.** 200,000 tokens/day and 8,000/minute against
   ~2.2M tokens for five configs — about eleven days. D10 has the arithmetic.
   The response cache makes a multi-day run resumable if it is ever wanted.

## The four defects worth remembering

All four produced numbers that looked entirely reasonable. That is the point.

1. **An 800-token completion cap silenced a reasoning model.** 41 of 116
   cached gpt-oss responses came back empty, every one at exactly 800
   completion tokens. Config A logged "no JSON object" on 21 of 33 cases.
2. **Refused calls were scored as missed bugs.** 55 of 98 calls in the config C
   phase were 429s; the voided summary reports "multi-agent is worse" from 17
   cases of which all 17 had failed calls.
3. **The throttle limited call rate when the ceiling was on tokens.** One call
   per PR fit; five never could.
4. **Valid reviews were thrown away by strict JSON parsing.** 43 of 59
   unparseable responses were complete JSON objects rejected because the model
   quoted code containing quotes.

Fixes and reasoning: D9, D10, D11.
