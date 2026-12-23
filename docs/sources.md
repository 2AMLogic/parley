# Sources and their licences

Everything Parley trains on comes from a source whose licence allows commercial use with no share-alike or
non-commercial terms ([`CLAUDE.md`](../CLAUDE.md), rule 2). [`sources.yml`](../sources.yml) is the register of
what has been ruled about each source: one record per external source, quoting the source's own licence statement
and the day it was read. A check runs on every pull request and fails when a training config or dataset manifest
names a source the register does not accept.

## The register

Each record is keyed by an id that configs and manifests use to name the source.

| Field | What it holds |
|---|---|
| `name` | The source's name as it publishes it. |
| `kind` | `dataset`; `model`, for weights used as a starting point; or `model-output`, for data an outside model produced. |
| `version` | The release that was checked, or `unversioned` when the source publishes no version. |
| `url` | Where the source is published. |
| `licence` | The licence the source declares, such as `CC-BY-4.0`. `none-declared` when it declares none, `custom-terms` when it publishes terms of its own instead. |
| `licence_statement` | The source's own words, quoted. |
| `licence_url` | The page the statement was read on. |
| `licence_read_on` | The day it was read. |
| `status` | `accepted`, `rejected` or `pending`. |
| `accepted_by` | On an accepted source: the operator ruling that accepted it. |
| `rejected_reason` | On a rejected source: why it was rejected. |
| `citation` | When the source asks to be cited: the work to cite. Generated translation model cards print it. |
| `notes` | Anything else a reader should know, such as a condition attached to the ruling. |

## Statuses

| Status | Meaning | Needed |
|---|---|---|
| `accepted` | May be named by a training config or dataset manifest. | `accepted_by` |
| `rejected` | May not be used. The check fails and prints the reason. | `rejected_reason` |
| `pending` | Proposed, not yet ruled on. The check fails until the operator rules on it. | |

A new source always starts as `pending`. Only the operator's comment turns it into `accepted` or `rejected`.
The check also reads the register itself: a record whose status and fields disagree is an error, so a broken
register fails the check instead of passing silently. A `model-output` source can never be accepted, because no
outside model's output may enter the data, whatever its licence (rule 3).

## Proposing a source

1. Read the licence statement on the source's own page, not on a site that mirrors it. If the source was derived
   from other material, or a model was pretrained on other data, those must pass the rule too.
2. Add a record to `sources.yml` with `status: pending`, quoting the statement and giving the page and the day
   you read it.
3. Ask for a ruling in a comment on the issue that needs the source. Name the source, the version and what it
   will be used for.
4. When the operator answers, set the status to what was ruled. Fill in `accepted_by`, naming the ruling with its
   date and where it was given, or `rejected_reason`.

Until then the check fails for any config that names the source. That is the intended result.

## What the check reads

The check is `sources/check.py`. It reads two kinds of file:

- **Training configs:** every YAML and JSON file under `training/`.
- **Dataset manifests:** every file named `manifest.yml`, `manifest.yaml`, `manifest.json`, `manifest.jsonl` or
  `manifest.ndjson`, wherever it sits in the repository.

Hidden directories, `node_modules` and `tests` are skipped, so a deliberately bad test fixture cannot fail the
gate.

In either kind of file, a source is named under a `source` key (one id) or a `sources` key (a list of ids),
wherever the key sits in the file. A training config lists every external input it uses:

```yaml
model: asr-en-base
sources:
  - librispeech
  - multilingual-librispeech
```

The check fails on a rejected or pending id, on an id that is not in the register, and on a value that is not an
id. A file that cannot be read fails it too, and so does a repeated key, which would otherwise hide one of two
`sources` lines.

The check only sees what a file declares. A config that names no source passes, so keeping the list complete is
the author's job and the reviewer's.

## Running the check

From the repository root:

```sh
python -m pip install .
python -m sources.check
```

Pass extra files or directories to check them whatever their names, for example a built release. They
still have to be YAML or JSON: a named file that is neither fails the check.

```sh
python -m sources.check build/release
```

The check exits 0 when every named source is accepted, 1 when it found a problem, and 2 when there is no
`sources.yml` to check against.

Other code should call the same check rather than write a second one. `sources.register.load_register` reads the
register. `sources.check.check` runs the gate on a directory, and `sources.check.check_file` returns the problems
in one file. A loader that has already read its file with `sources.datafiles.read_documents` hands what it got to
`sources.check.check_documents`, which judges those documents without reading the file again. A loader that judges
ids one at a time, as the ASR config loader does, calls `sources.check.source_problem` for each: it returns why the
register refuses that id, or `None` when it accepts it.

## Tests

The check and the register format are tested in `tests/sources/`:

```sh
python -m pip install . pytest
python -m pytest tests/sources
```

## CI

[`.github/workflows/licence-gate.yml`](../.github/workflows/licence-gate.yml) runs the check and its tests on
every pull request and on every push to `main`.
