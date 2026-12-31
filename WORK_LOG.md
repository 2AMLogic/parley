# Work Log

Chronological record of completed work in this repository, maintained by the Guide role.

Entries are grouped by date, newest first. Each entry references the merged PR or closed issue.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

## Archives

## Entries

### 2026-12-31

- **PR #185**: Reuse the shared Worker fixture for contributor and Prolific tests
- **PR #184**: refactor: share the dataset record JSON writer
- **PR #183**: Share streaming file SHA-256 between audio ingest and translation training
- **PR #182**: Share diagnostic path formatting across validators
- **PR #174**: Contributor tasks, time records and payout export
- **Issue #176** (closed): Reuse the shared Worker fixture for contributor and Prolific tests
- **Issue #178** (closed): Share the release and screening JSON writer for dataset records
- **Issue #181** (closed): Share streaming file SHA-256 between audio ingest and translation training
- **Issue #177** (closed): Share diagnostic path formatting across card, manifest and source checks
- **Issue #13** (closed): Contributor tasks, time records and payout export

### 2026-12-30

- **PR #180**: Let the session lock alone guard ingest originals
- **Issue #105** (closed): Let the session lock alone guard ingest originals

### 2026-12-29

- **PR #175**: chore(loom): resync installed Loom to v0.20.203
- **PR #173**: chore(loom): resync installed Loom to v0.20.200

### 2026-12-28

- **PR #171**: chore(loom): resync installed Loom to v0.20.199
- **PR #170**: chore(loom): resync installed Loom to v0.20.196

### 2026-12-27

- **PR #167**: chore(loom): resync installed Loom to v0.20.192

### 2026-12-26

- **PR #165**: chore(loom): resync installed Loom to v0.20.187
- **PR #164**: chore(loom): resync installed Loom to v0.20.186

### 2026-12-25

- **PR #163**: chore(loom): resync installed Loom to v0.20.184
- **PR #162**: Let sign-up reserve speakers for the dev split with a DEV_SHARE setting
- **PR #160**: Translation: train on back-translated pairs with recorded provenance
- **PR #161**: sources: propose monolingual English and Spanish text for back-translation
- **Issue #157** (closed): Let sign-up reserve speakers for the dev split with a DEV_SHARE setting
- **Issue #155** (closed): Translation: train on back-translated pairs with recorded provenance (split from #149)
- **Issue #149** (closed): Translation: propose monolingual English and Spanish sources for back-translation (split from #12)

### 2026-12-24

- **PR #154**: fix: pin the session clock of the release assembly fixture
- **Issue #153** (closed): Dataset release build is red on main: assemble fixture's clock_zero is wall-clock, pinned against DAY = 2026-12-23
- **PR #151**: fix: back-translate with a model that translates out of the text's language
- **PR #142**: feat: assemble release originals from the site export
- **PR #132**: docs: give the right reason for writing the second-pass rate as text
- **Issue #150** (closed): Back-translation feeds target-language text to a model that translates the other way
- **Issue #135** (closed): Release: assemble the private originals directory from site data
- **Issue #12** (closed): Bootstrap English-Spanish translation model
- **Issue #125** (closed): Correct the SECOND_PASS_RATE rationale in docs/review-quality.md after the deploy-check rewrite
- **PR #147**: chore(loom): resync installed Loom to v0.20.176

### 2026-12-23

- **PR #145**: fix: report a record lacking codec or channels in the audio gate
- **Issue #140** (closed): Release audio gate raises KeyError on a track record missing codec or channels
- **PR #139**: feat: build a gated dataset release with card, licence, attribution
- **Issue #136** (closed): Release: build a dataset release, run every gate, dry run
- **PR #141**: feat: ask speakers for device and room noise and store them per track
- **Issue #134** (closed): Collect device class and room noise for each recorded track
- **PR #133**: feat: reserve test speakers and keep model drafts out of their texts
- **PR #111**: feat: add a sampled second review pass with agreement and work counts
- **PR #130**: feat: wire the room page to recording, upload and problem reports
- **PR #128**: fix: fail the deploy config check on any unlisted config field
- **PR #100**: feat: let Prolific participants enter with a verified study link
- **Issue #11** (closed): Held-out test set protocol
- **Issue #10** (closed): Review and correction interface for transcripts and translations
- **Issue #25** (closed): Review quality and accounting: second-pass sampling, agreement report, time and task counts
- **Issue #126** (closed): Deploy config check: list the fields a config may use instead of 40 binding types it may not
- **Issue #76** (closed): Translation: 8-bit and 4-bit post-training quantization with a shared evaluation
- **Issue #57** (closed): Deploy the contribution site: staging, then production
- **Issue #58** (closed): Let Prolific participants take part without giving an email address
- **PR #124**: fix: delete a withdrawn speaker's audio before ending open uploads
- **PR #122**: chore(site): configure parleyproject.org Cloudflare bindings for staging and production
- **Issue #102** (closed): A refused multipart abort blocks a withdrawal's audio deletion
- **PR #104**: feat: record a local microphone track aligned to the session clock
- **PR #99**: feat: store recorder tracks in resumable parts for ingest
- **PR #120**: chore: run the Prolific and cue-card tests in the gate job
- **PR #121**: fix: stop flagging Miércoles and Sábado as names
- **PR #119**: fix: refuse k2 and version_metadata in the deploy config check
- **PR #116**: fix: require every top-level binding in each deploy environment
- **PR #114**: refactor: refuse screening review records from before version 5
- **PR #113**: perf: pad speech detector tracks without a float64 copy
- **PR #112**: fix: refuse to resume ASR states that lack their own records
- **PR #110**: feat: cite sources on translation cards and correct model docs
- **PR #98**: feat: add paired WebRTC rooms with role-specific cue cards
- **PR #107**: docs: record MT baseline cards and 8-bit/4-bit quantization results
- **PR #106**: feat: train ternary-weight translation models and pack them
- **Issue #93** (closed): Capture a continuous local microphone track and align it to the session clock
- **Issue #94** (closed): Resume private track uploads and hand the completed pair to ingest
- **Issue #115** (closed): Run the Prolific tests in CI: let the gate job collect tests by default
- **Issue #117** (closed): Drop screening word-list entries that no lookup can match, and stop flagging two weekdays as names
- **Issue #118** (closed): Deploy config check: refuse k2 and version_metadata, and fix two inaccuracies left by #116
- **Issue #101** (closed): Deploy config check passes when staging and production lack a binding the Worker uses
- **Issue #89** (closed): Stop reading screening review records from versions 1–4
- **Issue #97** (closed): Remove the full-track float64 copy from speech detector padding
- **Issue #70** (closed): Stop resuming speech training states that lack their own records
- **Issue #109** (closed): docs: correct the quantizer scales shape, and decide on model-card links and source citations
- **Issue #92** (closed): Pair contributors in a private WebRTC room with role-specific cue cards
- **Issue #60** (closed): Prolific: permission to publish recordings openly
- **PR #96**: feat: add staging and production deploy environments for the site
- **PR #91**: feat: add a private bilingual segment review workspace
- **PR #83**: Name the AWS profile for GPU training runs
- **Issue #103** (closed): Track duration that payouts use is self-reported and unbounded
- **Issue #24** (closed): Reviewer workspace: segment player, transcript correction and translation
- **PR #46**: feat: gate contributor recording on eligibility and consent
- **Issue #5** (closed): Contributor sign-up, eligibility and consent records

### 2026-12-22

- **PR #88**: chore: move the translation dependencies into an mt dependency group
- **PR #86**: fix: set a Python 3.11 floor on the asr group so uv resolves on 3.10
- **PR #82**: perf: find ingest run edges from boolean mask differences
- **Issue #87** (closed): Remove training/mt/requirements.txt: declare the translation dependencies as a dependency group
- **Issue #84** (closed): Whole-project dependency resolve fails: requires-python >=3.10 vs torch==2.16.0 in the asr group
- **Issue #71** (closed): Remove integer mask conversions from ingest clipping and speech detection
- **PR #81**: chore: move screening lint into the shared Ruff job
- **PR #80**: feat: add 8-bit and 4-bit weight quantization and a shared evaluation
- **PR #78**: fix: derive the translation model's mask values from the tensor dtype
- **PR #53**: fix: refuse one file for both tracks and partial stores in ingest
- **PR #54**: feat: screen session text for personal data before release
- **Issue #73** (closed): Lint screening in the one Ruff job and remove its second Ruff pin
- **Issue #74** (closed): Translation training fails on a GPU: bf16 overflow in the attention mask
- **Issue #52** (closed): Ingest accepts two paths to one track and partially stores a rejected pair
- **Issue #14** (closed): Personal-data screening before release
- **PR #68**: refactor: remove the translation loader's second source check
- **PR #65**: fix: read utterance lists line by line to keep Unicode separators
- **PR #66**: chore: lint every Python package in one pinned Ruff CI job
- **PR #62**: feat: fine-tune the Spanish speech model with a new CTC head
- **PR #55**: refactor: reuse the licence gate's source check in the ASR loader
- **PR #50**: feat: add ingest pipeline with audio checks and speech segmentation
- **Issue #64** (closed): Remove the translation loader's second source acceptance check
- **Issue #69** (closed): ASR prepare readers still split source transcripts with splitlines()
- **Issue #56** (closed): Read ASR manifests one line at a time to preserve Unicode transcripts
- **Issue #63** (closed): Lint Python in one CI job with one Ruff pin
- **Issue #61** (closed): Start the Spanish speech model from the accepted wav2vec2-base checkpoint
- **Issue #43** (closed): Share source acceptance checks between ASR and the licence gate
- **Issue #7** (closed): Ingest pipeline: audio checks and segmentation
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
