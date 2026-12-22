# Work Plan

Backlog snapshot from current GitHub label state, maintained by the Guide role.

The body below is a snapshot of GitHub label state as of the last merged docs-maintenance PR — it may lag live labels until the next one merges. The `_Generated:` stamp at the top of the generated region dates the snapshot; `git log -1 -- WORK_PLAN.md` finds the merge that wrote it.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

<!-- guide:plan-body:start -->
_Generated: 2026-12-22T21:50:59Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#46**: feat: gate contributor recording on eligibility and consent *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#5**: Contributor sign-up, eligibility and consent records

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#5**: Contributor sign-up, eligibility and consent records
- **#71**: Remove integer mask conversions from ingest clipping and speech detection

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#83**: Name the AWS profile for GPU training runs

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#46**: feat: gate contributor recording on eligibility and consent — closes #5 *(held: champion merge-risk hold)*
- **#82**: perf: find ingest run edges from boolean mask differences — closes #71

## Proposed

Issues carrying `loom:curated`.

- **#5**: Contributor sign-up, eligibility and consent records *(curated)*
- **#20**: Recruit and pay contributors through Prolific *(curated)* *(held)*
- **#76**: Translation: 8-bit and 4-bit post-training quantization with a shared evaluation *(curated)* *(held)*

## Proposed (Architect / Hermit)

- **#70**: Stop resuming speech training states that lack their own records *(hermit)* *(held)*

## Epics

- **#75**: Translation model family: full-precision baseline and quantized variants

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 0 |
| Important | 1 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 2 |
| Held, no other bucket | 17 |
| PRs awaiting review | 1 |
| Approved PRs awaiting merge | 2 |
| Curated | 3 |
| Architect / Hermit proposals | 1 |
| Active epics | 1 |
<!-- guide:plan-body:end -->
