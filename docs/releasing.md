# Releasing a dataset

`python -m release build` turns a screened originals directory into a release that may be published, and keeps it
only when every gate passes. It publishes nothing. `python -m release publish` is the separate, deliberate step
that uploads a built release and tags the repository (#137), because a published release cannot reliably be taken
back: it shows what it would do unless it is asked to do it, and it refuses anything the build did not keep.

## What a release holds

A release is a directory in the [dataset format](dataset-format.md) with three more files at its top:

```
<release>/
├── README.md            the dataset card
├── LICENSE              the text of the release's licence
├── ATTRIBUTION.md       how to credit Parley, and the notice of each source it draws on
├── manifest.json
├── speakers/
├── sessions/
└── audio/
```

| File | Where it comes from |
|---|---|
| `manifest.json`, `speakers/`, `sessions/`, `audio/` | The release copy, written exactly as `python -m screening apply` writes it: decisions applied, excluded sessions absent ([`screening.md`](screening.md)). |
| `README.md` | Written at the build from the records. Its front matter names the licence and the languages; its tables count the sessions, speakers, segments and audio of each split. Nothing in it is typed by hand, so its numbers cannot drift from the records. |
| `LICENSE` | Copied from the repository: `LICENSES/CC-BY-4.0.txt` for a `CC-BY-4.0` release, `LICENSE` for `Apache-2.0`. A release under another licence fails the build until its text is kept in the repository. |
| `ATTRIBUTION.md` | The credit line for Parley, then one notice for each source named with `--source`, taken from `sources.yml`: the source's own licence statement, where and when it was read, and the citation it asks for. When `un-parallel-corpus` is named, the United Nations is credited as the source of the information, as its disclaimer asks (`CLAUDE.md`, rule 2). |

The card and the attribution file are Markdown, and the licence file has no suffix, on purpose. The screening check
refuses an unlisted `.json`, `.wav` or `.flac` anywhere in a release, and anything unlisted under `audio/` or
`sessions/`, so none of the three can be JSON, and none sits beside the records.

A release is what the build wrote. The gates ran on exactly those files, so change the build rather than a built
release; the command is cheap to run again into a fresh directory. The publish step refuses a release that is not
exactly what the build wrote (see [The pass record](#the-pass-record)).

## Before the build

- **Originals** in the dataset format, with every track's audio where its record points.
- **Review records** for every session, with every flag and held decision settled ([`screening.md`](screening.md)),
  and the **saved fills** the screening used.
- **A withdrawal list**: a text file holding the speaker code of each speaker who withdrew, one per line. Blank
  lines are ignored, and an empty file withdraws nobody. A line that is not a speaker code fails the build: a
  mistyped code must not pass for a speaker who did not withdraw.
- **Earlier published releases**, if there are any. Pass each one, or the rule that a version keeps one test set
  cannot fire: nothing else knows what the previous release held.
- **The repository**, which holds `sources.yml` and the licence texts. Run from its root.

## The command

From the root of the repository, with the package and its screening group installed
(`python -m pip install --group screening .`):

```sh
python -m release build ORIGINALS --state STATE --fills FILLS --excluded WITHDRAWN --out RELEASE \
    [--source ID]... [--earlier RELEASE]... [--root REPOSITORY]
```

| Argument | What it holds |
|---|---|
| `ORIGINALS` | The private originals directory. It is never changed. |
| `--state`, `--fills` | The review records and the saved fills, as `screening apply` and `screening check` take them. |
| `--excluded` | The withdrawal list. Required: when it is missing or cannot be read, the build fails. |
| `--out` | Where the release goes. It must not exist yet, and it must be outside the originals and the review records. |
| `--source` | An id in `sources.yml` for a source whose material is in this release. Repeatable; a release of Parley's own recordings alone names none. |
| `--earlier` | A published release to check against, by its directory or by its manifest. Repeatable. |
| `--root` | The repository, which holds `sources.yml` and the licence texts. The current directory by default. |

The command exits 0 when the release is at `--out`, 1 when it found a problem, and 2 on a usage error.

## The gates

The release copy is written first, the card, licence and attribution file are added, and then every gate runs on
the result. Each is an existing check where one exists:

| Printed as | What it refuses | The check |
|---|---|---|
| `schema` | A record outside its schema, a speaker in two splits, a test text that is not a reference, and a version whose test set differs from an earlier release's | `schema.check.check_manifests`, on the release together with every `--earlier` release ([`test-set.md`](test-set.md)) |
| `screening` | An unscreened, unresolved or altered session, and anything in the copy that `apply` would not have written | `screening.release.check_release`, as `python -m screening check` runs it ([`screening.md`](screening.md)) |
| `sources` | A source that `sources.yml` rejects, has not ruled on or does not list, wherever it is named: in the repository's configs and manifests, in the release, or with `--source` | `sources.check.check`, as `python -m sources.check` runs it, and `sources.check.source_problem` for each `--source` ([`sources.md`](sources.md)) |
| `withdrawals` | A speaker code from the withdrawal list anywhere in the release: in a session, in a manifest item, or in the speaker record of a speaker whose sessions were all left out | No release-time check existed, so this is new: the release is read through, file by file, and compared with the list |
| `audio` | A track whose file is missing, cannot be read, is in another container, is at another sample rate, has another channel count, or differs in length from its record by more than a millisecond | Also new: the dataset check reads records alone and never opens audio |

Every gate runs whatever the others found, and every problem is printed with the gate that found it. The one
exception is the release copy itself. When `apply` cannot write it, because a session was edited under its screen
or no session is left, the build stops there: there is nothing yet for the other gates to read.

A manifest cannot name a source, so the sources gate cannot tell from the release where its text came from. The
sources that apply are given with `--source` and judged one at a time, and the ones accepted are written to
`ATTRIBUTION.md`. Keeping that list complete is the author's job and the reviewer's, as it is for a training config.

## What is left on disk

The release is built in a hidden staging directory beside `--out`, and moved to `--out` only when every gate
passes. A build that fails removes its staging directory, so nothing publishable is left behind and a release
built earlier, at another path, is never touched. The problems of the `schema` gate name the staging directory,
because that is where each file was when it was checked; read the path after that.

Choose a fresh name for each build. Both the output directory and its sibling pass record must be available.
Concurrent builds targeting the same name can install only one release and its matching record.

## The pass record

A build that passed every gate writes one more file, beside the release and named after it:

```
data/release/               the release
data/release.passed.json    its pass record
```

The record is the proof that the build passed. It names the release (its `name`, `version`, `date` and `licence`,
as its manifest has them), the Git commit pinned before the build, the gates that passed in order, and the
SHA-256 of every file with one digest over that list. When `--root` is a Git checkout, the build reads its
source register, licence text, training configs and repository manifests from the pinned commit. The source
gate also checks the files in the staged release. Rebuild releases with pass records older than version 3 to
capture these inputs. Publishing requires a pass record with every current gate, a commit to tag, and the
exact file paths and digests from the build.

The record sits outside the release because the screening gate refuses an unlisted `.json` file inside one, and
because it is not part of the dataset. Move it with the release: a release on its own cannot be published. It is
not a signature. It shows that a release is the one the build kept and that nothing in it changed since; it says
nothing about who built it or who published it.

## Publishing

Publishing is deliberate, in three ways. The command is a dry run unless `--yes` is given. It refuses a release
that is not exactly the one the build kept. And the withdrawal list is read again as it is now, because a release
that has not changed can still hold a speaker who withdrew since it was built.

Install the package from the repository root with `python -m pip install --group publish .`. This includes the
screening dependencies used by the release CLI. A dry run also works with just the `screening` group installed.

Pass the repository containing the build commit as `--root`.

```sh
python -m release publish RELEASE --excluded WITHDRAWN [--root REPOSITORY] [--org ORGANIZATION] [--remote REMOTE] [--yes]
```

| Argument | What it holds |
|---|---|
| `RELEASE` | The release the build wrote, with its pass record beside it. |
| `--excluded` | The withdrawal list as it is now. Required: when it is missing, cannot be read, or holds a line that is not a speaker code, nothing is published. |
| `--root` | The repository to tag, which must hold the commit the release was built from. The current directory by default. |
| `--org` | The organization on the host that holds the release. `2AMLogic` by default: the operator named it for the translation models on #77, and is to confirm it holds datasets too before the first publish. |
| `--remote` | The Git repository where publishers coordinate version reservations and release tags. Defaults to `origin`. Use the same effective push destination for every publisher of the series. Git URL rewrites apply to both named remotes and literal URLs. A named remote must have one push destination. |
| `--yes` | Upload and tag. Without it the command only shows what it would do. |

Supply the write token through the `HF_TOKEN` environment variable. A confirmed publish validates the token
format and destination name before reserving a version. Hub error messages report the phase and HTTP status
when available.

What the dry run shows, here for the example built under "Trying it locally", and nothing else happens:

```
would upload 9 files (674,068 bytes) from data/release-tryout/release to https://huggingface.co/datasets/2AMLogic/parley-validation-fixture
  ATTRIBUTION.md  332 bytes  sha256 2d0f758c0134264c2a652525baaece9084bf70442c193123779e2cdee70e688f
  ...
would reserve refs/tags/parley-pending/dataset-v0.0.0 on origin before uploading
would tag commit 7beef8adf96a8d4d46144ed5f0e30f8fec7e560f as dataset-v0.0.0 and push it to origin
DRY RUN: nothing is uploaded or tagged; run again with --yes to publish
```

It opens no network connection and needs no token. It cannot see whether the tag is already taken on the
remote: only a publish asks that, before anything is uploaded.

With `--yes`, the publisher performs these steps.

1. The publisher copies the release to a private temporary directory. It checks the copy's files against the build
   record, checks the current withdrawal list, and verifies that the manifest agrees with the recorded name and
   version. Allow temporary disk space for a full copy. The manifest identifies the Hub dataset and version tag.
2. Before the upload, the publisher validates the full Git tag name and reserves the version on the Git remote
   under `refs/tags/parley-pending/dataset-v<version>`. The reservation records the build commit, destination URL
   and release digest. A competing build for the same version stops here.
3. The publisher checks that `https://huggingface.co/datasets/<org>/<name>` is public and ungated. A retry
   reuses the exact release if it already appears in the current Hub revision's history. For a new release,
   the publisher uploads to a temporary private repository in the same organization, verifies its file paths
   and SHA-256s, and deletes that repository. The write token must allow creation and deletion there.
4. The publisher preuploads any large files needed by the destination, checks that the prepared commit still
   contains every expected path and digest, and reads the withdrawal list again. Only then does it submit a
   single commit against the previously read `main` revision, preserving the Hub's `.gitattributes` and removing
   paths absent from the release. The publisher indexes the release's speaker codes before that last read, and
   holds a lock on the list from the read until the Hub answers. If the parent changed, retry against the new head. A release must fit in a
   single Hub commit.
5. The publisher checks the release identity, the public file listing and SHA-256s at that immutable Hub
   revision. After verification, the publisher rechecks withdrawals and creates an annotated Git tag with the
   Hub commit ID. One atomic push installs `dataset-v<version>` on the remote and removes the pending ref.
   The Git remote must support atomic pushes and allow both tag operations. The Hub commit ID in the tag
   identifies the version at `https://huggingface.co/datasets/<org>/<name>/tree/<Hub commit ID>`.

### Recording a withdrawal

Add a speaker to the list with the command, not with an editor:

```
python -m release withdraw --excluded WITHDRAWN S0001
```

It takes the lock that a publish holds during the public commit request. A withdrawal is therefore either on the
list before the publisher's last read, and nothing goes public, or is recorded after the request has ended. The
command waits in the meantime. A withdrawal recorded after the request needs a new release without that speaker
(see below). An editor or script that writes the list takes no lock, so a change it makes during the request
does not stop that commit.

After an interruption, rerun with the same release, organization and Git remote. Each attempt rechecks
withdrawals. A retry verifies the revision recorded in the local tag or the Hub history, even after the
dataset's main branch advances. A pending reservation stays tied to its original digest, destination and
build commit. If staging or promotion preparation fails, correct the cause and retry the same build.
A retry after promotion still verifies the immutable public revision before tagging.

A dataset tag is `dataset-v<version>`, with the version the release manifest names. A model release is tagged
`model-<name>-v<version>` by the same rule (`release.versioning.tag_for`), so the two never collide.

### What a later release does not take back

Publishing a release that no longer holds a file, such as the recordings of a speaker who has since withdrawn,
removes the file from the latest revision of the dataset repository only. The repository keeps its history:
**older revisions still hold the file**, and anyone can still download it from them. Copies already downloaded
stay where they are. The publish command does not rewrite or delete the host's history.

### Model releases

A model release carries a card that names the exact dataset version the model was trained on. The field is the
card's YAML front matter. Use `---` on its own line to close that block.

```yaml
---
license: cc-by-4.0
parley-dataset:
  name: parley
  version: 0.1.0
parley-sources:
  - un-parallel-corpus
---
```

A model trained on no Parley release says so and lists its sources instead:

```yaml
---
license: cc-by-4.0
parley-dataset: none
parley-sources:
  - un-parallel-corpus
  - europarl
---
```

The rule (`release.versioning.card_problems`) fails a card with neither: no front matter, no `parley-dataset`
field, a field that is not a release's `name` and `version` as the manifest schema has them, or `none` without a
list of sources. `python -m release check-card CARD...` runs it over card files. The translation model cards
are written with the field by `python -m training.mt card`, from the `dataset` key of the run's config, which
every config states; the speech recognition cards in `training/asr/model_cards/` carry it by hand. #77 uploads
the translation model family with its own cards and data manifest, and calls the same rule and tag function
rather than a second one.

## Trying it locally

The tests build the committed example, [`schema/examples/release/`](../schema/examples/release/), with generated
audio. The same helpers write it to try the command on; nothing in it is a recording:

```sh
python -m pip install --group screening --group dev .
python - <<'EOF'
from pathlib import Path
from tests.release.support import example, screen, withdrawn
root = Path("data/release-tryout")
originals, state, fills = example(root)
screen(originals, state, fills)
withdrawn(root)
EOF
python -m release build data/release-tryout/originals --state data/release-tryout/state \
    --fills data/release-tryout/fills --excluded data/release-tryout/withdrawn.txt \
    --out data/release-tryout/release
```

To watch a gate refuse, withdraw a speaker and build again into a fresh directory:

```sh
echo S0001 > data/release-tryout/test-withdrawn.txt
python -m release build data/release-tryout/originals --state data/release-tryout/state \
    --fills data/release-tryout/fills --excluded data/release-tryout/test-withdrawn.txt \
    --out data/release-tryout/second
```

To see what a publish would do, and that it changes a file at its peril:

```sh
python -m release publish data/release-tryout/release --excluded data/release-tryout/withdrawn.txt
echo "# edited" >> data/release-tryout/release/README.md
python -m release publish data/release-tryout/release --excluded data/release-tryout/withdrawn.txt
```

The first lists every file and the tag; the second refuses, naming the file that changed. Neither uploads
anything: the example is a validation fixture, not a release.

## Tests

`tests/release/` builds the example session end to end, checks that the build opens no network socket, and fails
each gate on a fixture of its own. Publish tests use a throwaway Git remote and run the Hub client against offline
HTTP fixtures. They cover the pass record, dry runs, competing versions, inaccessible and incomplete Hub revisions,
retrying a failed Git push, and the model card rule.

```sh
python -m pytest tests/release
```
