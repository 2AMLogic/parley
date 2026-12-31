# Work Plan

Backlog snapshot from current GitHub label state, maintained by the Guide role.

The body below is a snapshot of GitHub label state as of the last merged docs-maintenance PR — it may lag live labels until the next one merges. The `_Generated:` stamp at the top of the generated region dates the snapshot; `git log -1 -- WORK_PLAN.md` finds the merge that wrote it.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

<!-- guide:plan-body:start -->
_Generated: 2026-12-30T06:13:00Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#174**: Contributor tasks, time records and payout export *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#6**: Paired recording session in the browser *(held)*
- **#59**: Contributor terms, privacy notice and study description from the operator *(held)*
- **#95**: Complete the contributor recording flow and verify the two-device play-test *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#13**: Contributor tasks, time records and payout export
- **#137**: Release: publish step, repo tag and model-release version rule

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

_None._

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides), and PRs marked `*(draft: not queued)*` are drafts the Champion queue skips.

- **#174**: Contributor tasks, time records and payout export *(held: champion merge-risk hold)*

## Proposed

Issues carrying `loom:curated`.

- **#8**: Bootstrap speech recognition models (English, Spanish) from accepted sources *(curated)* *(held)*
- **#13**: Contributor tasks, time records and payout export *(curated)*
- **#20**: Recruit and pay contributors through Prolific *(curated)* *(held)*
- **#79**: Translation: ternary (1.58-bit) quantization-aware training *(curated)* *(held)*
- **#95**: Complete the contributor recording flow and verify the two-device play-test *(curated)* *(held)*
- **#137**: Release: publish step, repo tag and model-release version rule *(curated)*
- **#156**: Translation: run back-translation and fine-tune on Parley pairs (gated: source ruling, attended GPU, Parley data) *(curated)* *(held)*
- **#169**: Older back-translated pairs and model cards can omit a fine-tuned ancestor's sources *(curated)* *(held)*

## Proposed (Architect / Hermit)

- **#105**: Let the session lock alone guard ingest originals *(hermit)* *(held)*
- **#176**: Reuse the shared Worker fixture for contributor and Prolific tests
- **#177**: Share diagnostic path formatting across card, manifest and source checks
- **#178**: Share the release and screening JSON writer for dataset records

## Epics

- **#75**: Translation model family: full-precision baseline and quantized variants

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 0 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 2 |
| Held, no other bucket | 5 |
| PRs awaiting review | 0 |
| Approved PRs awaiting merge | 1 |
| Curated | 8 |
| Architect / Hermit proposals | 4 |
| Active epics | 1 |
<!-- guide:plan-body:end -->
