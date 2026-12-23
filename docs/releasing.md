# Releasing a dataset

`python -m release build` turns a screened originals directory into a release that may be published, and keeps it
only when every gate passes. It publishes nothing: uploading and tagging are a separate, deliberate step (#137),
because a published release cannot reliably be taken back.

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
release; the command is cheap to run again into a fresh directory.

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

To rebuild, give a new `--out` or remove the old release first.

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
echo S0001 > data/release-tryout/withdrawn.txt
python -m release build data/release-tryout/originals --state data/release-tryout/state \
    --fills data/release-tryout/fills --excluded data/release-tryout/withdrawn.txt \
    --out data/release-tryout/second
```

## Tests

`tests/release/` builds the example session end to end, checks that the build opens no network socket, and fails
each gate on a fixture of its own:

```sh
python -m pytest tests/release
```
