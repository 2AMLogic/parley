# Work Plan

Backlog snapshot from current GitHub label state, maintained by the Guide role.

The body below is a snapshot of GitHub label state as of the last merged docs-maintenance PR — it may lag live labels until the next one merges. The `_Generated:` stamp at the top of the generated region dates the snapshot; `git log -1 -- WORK_PLAN.md` finds the merge that wrote it.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

<!-- guide:plan-body:start -->
_Generated: 2026-12-23T07:22:09Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#98**: feat: add paired WebRTC rooms with role-specific cue cards *(held: champion merge-risk hold)*
- **#100**: feat: let Prolific participants enter with a verified study link *(held: champion merge-risk hold)*
- **#104**: feat: record a local microphone track aligned to the session clock *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#6**: Paired recording session in the browser *(held)*
- **#58**: Let Prolific participants take part without giving an email address
- **#92**: Pair contributors in a private WebRTC room with role-specific cue cards
- **#93**: Capture a continuous local microphone track and align it to the session clock
- **#94**: Resume private track uploads and hand the completed pair to ingest
- **#95**: Complete the contributor recording flow and verify the two-device play-test *(held)*
- **#102**: A refused multipart abort blocks a withdrawal's audio deletion *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#25**: Review quality and accounting: second-pass sampling, agreement report, time and task counts
- **#58**: Let Prolific participants take part without giving an email address
- **#76**: Translation: 8-bit and 4-bit post-training quantization with a shared evaluation
- **#79**: Translation: ternary (1.58-bit) quantization-aware training
- **#92**: Pair contributors in a private WebRTC room with role-specific cue cards
- **#93**: Capture a continuous local microphone track and align it to the session clock
- **#94**: Resume private track uploads and hand the completed pair to ingest

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#107**: docs: record MT baseline cards and 8-bit/4-bit quantization results

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#98**: feat: add paired WebRTC rooms with role-specific cue cards — closes #92 *(held: champion merge-risk hold)*
- **#99**: feat: store recorder tracks in resumable parts for ingest — closes #94
- **#100**: feat: let Prolific participants enter with a verified study link — closes #58 *(held: champion merge-risk hold)*
- **#104**: feat: record a local microphone track aligned to the session clock — closes #93 *(held: champion critical-file hold)*
- **#106**: feat: train ternary-weight translation models and pack them

## Proposed

Issues carrying `loom:curated`.

- **#8**: Bootstrap speech recognition models (English, Spanish) from accepted sources *(curated)* *(held)*
- **#12**: Bootstrap English-Spanish translation model *(curated)* *(held)*
- **#20**: Recruit and pay contributors through Prolific *(curated)* *(held)*
- **#25**: Review quality and accounting: second-pass sampling, agreement report, time and task counts *(curated)*
- **#57**: Deploy the contribution site: staging, then production *(curated)* *(held)*
- **#58**: Let Prolific participants take part without giving an email address *(curated)*
- **#76**: Translation: 8-bit and 4-bit post-training quantization with a shared evaluation *(curated)*
- **#79**: Translation: ternary (1.58-bit) quantization-aware training *(curated)*
- **#92**: Pair contributors in a private WebRTC room with role-specific cue cards *(curated)*
- **#93**: Capture a continuous local microphone track and align it to the session clock *(curated)*
- **#94**: Resume private track uploads and hand the completed pair to ingest *(curated)*
- **#101**: Deploy config check passes when staging and production lack a binding the Worker uses *(curated)*

## Proposed (Architect / Hermit)

- **#70**: Stop resuming speech training states that lack their own records *(hermit)*
- **#89**: Stop reading screening review records from versions 1–4 *(hermit)*
- **#97**: Remove the full-track float64 copy from speech detector padding *(hermit)*
- **#105**: Let the session lock alone guard ingest originals *(hermit)*

## Epics

- **#75**: Translation model family: full-precision baseline and quantized variants

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 3 |
| Very important | 0 |
| Important | 7 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 7 |
| Held, no other bucket | 9 |
| PRs awaiting review | 1 |
| Approved PRs awaiting merge | 5 |
| Curated | 12 |
| Architect / Hermit proposals | 4 |
| Active epics | 1 |
<!-- guide:plan-body:end -->
