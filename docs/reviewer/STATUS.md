# PR reviewer: status and how to finish

Written at the point work stopped, so the remaining steps are unambiguous.

## Done and committed

| Piece | State |
|---|---|
| `reviewer/` package | diff->unit mapping, context, 5 agents, critic, pipeline, 5 configs |
| CLI | `python -m reviewer <pr-url> [--post]`, dry-run by default |
| `POST /api/review` | wired, registered, returns comments + usage + `had_repo_context` |
| Frontend | `ReviewPanel.tsx`, mounted on both the landing and ready phases, typechecks clean |
| GitHub Action | `.github/workflows/pr-review.yml`, dry-run only, `contents: read`, uploads an artifact |
| Seeded-bug dataset | 76 cases (60 bugged, 16 clean), all 7 bug types >= 8, validated 76/76 |
| Holdout | committed in `0c03032` **before** anything was scored on it |
| Tests | 300 passing (224 pre-existing + 76 new for diff mapping, schema, critic, context, matching) |
| Decisions | `docs/reviewer/DECISIONS.md`, D1-D7 |

## Not done

1. **The dev run was still in flight.** It was launched with prompts frozen:
   ```bash
   python eval/reviewer/run_reviewer_eval.py --split dev
   ```
   Progress log: `%TEMP%\rev_dev.log`. Per-config results land in
   `eval/reviewer/results/<config>-dev.jsonl` and `summary-dev.json`.
   Config A had reached 37/43 and was scoring hits.

2. **The holdout run has not been started.** Prompts must not change first:
   ```bash
   python eval/reviewer/run_reviewer_eval.py --split holdout
   ```

3. **`eval/reviewer/SPOT_CHECK.md` not generated** - 15 judged cases for a
   human to verify. The judged records needed for it are already in the
   per-config result files (`judged` field on each row).

4. **No report or README section yet** - no numbers exist to put in them, and
   writing either before the runs finish would mean inventing figures.

## What is already known, without the runs

* **Recall is capped at ~90% by unit selection.** 53 of 60 bugged cases have
  their gold line inside a reviewed unit and marked CHANGED; 6 fall in no
  reviewed unit because `MAX_UNITS_PER_PR=3` dropped it. Raising that cap is
  the lever.
* **Three harness defects were found and fixed on dev**, each of which would
  have produced a misleadingly low number:
  - the critic *rewrote* comments, turning a correct diagnosis of swapped
    arguments into "deleted a guard";
  - the judge compared against the bug-type *label*, rejecting "this error is
    now ignored" as not matching `deleted_error_handling`;
  - the listing was unnumbered while the prompt demanded a line number, so the
    model described defects correctly and attached them 6-7 lines off. Fixing
    that alone took located-bugs from 0/5 to 2/6.
* **The eval runs on `qwen2.5-coder:3b` locally**, because no LLM key exists in
  this environment. Absolute detection rates are a property of that model;
  only the between-config comparison is meaningful. See D1.
