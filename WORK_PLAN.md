# Work Plan

Backlog snapshot from current GitHub label state, maintained by the Guide role.

The body below is a snapshot of GitHub label state as of the last merged docs-maintenance PR — it may lag live labels until the next one merges. The `_Generated:` stamp at the top of the generated region dates the snapshot; `git log -1 -- WORK_PLAN.md` finds the merge that wrote it.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

<!-- guide:plan-body:start -->
_Generated: 2026-12-23T13:37:02Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#100**: feat: let Prolific participants enter with a verified study link *(held: champion merge-risk hold)*
- **#111**: feat: add a sampled second review pass with agreement and work counts *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#6**: Paired recording session in the browser *(held)*
- **#57**: Deploy the contribution site: staging, then production
- **#58**: Let Prolific participants take part without giving an email address
- **#59**: Contributor terms, privacy notice and study description from the operator *(held)*
- **#95**: Complete the contributor recording flow and verify the two-device play-test
- **#102**: A refused multipart abort blocks a withdrawal's audio deletion

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#25**: Review quality and accounting: second-pass sampling, agreement report, time and task counts
- **#57**: Deploy the contribution site: staging, then production
- **#58**: Let Prolific participants take part without giving an email address

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#122**: chore(site): configure parleyproject.org Cloudflare bindings for staging and production

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#100**: feat: let Prolific participants enter with a verified study link — closes #58 *(held: champion merge-risk hold)*
- **#111**: feat: add a sampled second review pass with agreement and work counts — closes #25 *(held: champion critical-file hold)*

## Proposed

Issues carrying `loom:curated`.

- **#8**: Bootstrap speech recognition models (English, Spanish) from accepted sources *(curated)* *(held)*
- **#12**: Bootstrap English-Spanish translation model *(curated)* *(held)*
- **#20**: Recruit and pay contributors through Prolific *(curated)* *(held)*
- **#25**: Review quality and accounting: second-pass sampling, agreement report, time and task counts *(curated)*
- **#57**: Deploy the contribution site: staging, then production *(curated)*
- **#58**: Let Prolific participants take part without giving an email address *(curated)*
- **#76**: Translation: 8-bit and 4-bit post-training quantization with a shared evaluation *(curated)* *(held)*
- **#79**: Translation: ternary (1.58-bit) quantization-aware training *(curated)* *(held)*

## Proposed (Architect / Hermit)

- **#105**: Let the session lock alone guard ingest originals *(hermit)* *(held)*

## Epics

- **#75**: Translation model family: full-precision baseline and quantized variants

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 0 |
| Important | 6 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 3 |
| Held, no other bucket | 7 |
| PRs awaiting review | 1 |
| Approved PRs awaiting merge | 2 |
| Curated | 8 |
| Architect / Hermit proposals | 1 |
| Active epics | 1 |
<!-- guide:plan-body:end -->
