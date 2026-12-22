# Work Log

Chronological record of completed work in this repository, maintained by the Guide role.

Entries are grouped by date, newest first. Each entry references the merged PR or closed issue.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

## Archives

## Entries

### 2026-12-22

- **PR #49**: test: assert the field of an empty value, not jsonschema's wording
- **PR #45**: fix: report unreadable record files once in the schema check
- **PR #42**: feat: add cue card format, validator, detail fills and preview
- **PR #41**: feat: define the dataset format with schemas, an example and checks
- **PR #40**: refactor: gate translation inputs on the documents their loaders read
- **PR #39**: refactor: build the translation model and checkpoint from one mapping
- **PR #30**: feat: add speech recognition training pipeline for English and Spanish
- **Issue #47** (closed): Tests fail at the declared jsonschema floor (>=4.18); wording they assert landed in 4.21
- **Issue #44** (closed): Report unreadable records once and continue in schema.check --kind
- **Issue #4** (closed): Scenario cue cards: format and tooling
- **Issue #48** (closed): Data file checks stop with RecursionError on a deeply nested or self-referencing file
- **Issue #2** (closed): Data model and on-disk dataset format
- **Issue #34** (closed): Remove duplicate parsing from translation licence checks
- **Issue #36** (closed): Use one model constructor mapping for training and translation checkpoints
- **PR #37**: fix: refuse translation training on an empty encoded dev split
- **Issue #33** (closed): An empty encoded dev split records a false best dev loss of 0.0
- **PR #32**: fix: refuse translation training on an empty encoded split
- **PR #29**: feat: add English-Spanish translation training pipeline
- **PR #27**: feat: add source licence register with a CI gate
- **Issue #31** (closed): Fail fast when the translation training split is empty
- **Issue #28** (closed): Source register: a non-text source id crashes the licence check instead of being reported
- **Issue #3** (closed): Source licence register with a CI check
- **PR #22**: feat: add Prolific researcher API client and pairing proposal
- **PR #19**: docs: add stack decision record for the contribution site
- **Issue #1** (closed): Decision: site stack, hosting and audio storage

### 2026-12-21

- **PR #17**: chore(loom): Install Loom 0.20.143
