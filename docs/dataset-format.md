# Dataset format

Parley releases a dataset as a directory of small JSON records and a set of audio files. This page is the
contract for that directory: what is in it, how the records refer to each other, and how to check a release.

The schemas are in [`schema/`](../schema/), the check is `schema/check.py`, and the worked example is
[`schema/examples/release/`](../schema/examples/release/). The example is a validation fixture: every code in it
is invented and every transcript and translation is a placeholder, not something anyone said.

## Layout

A release is a directory with one `manifest.json` at its top:

```
<release>/
├── manifest.json            what the release is, and the sessions it holds
├── speakers/
│   └── S0001.json           one speaker record per speaker
├── sessions/
│   └── SE0001.json          one session record per session
└── audio/
    └── SE0001/
        ├── T0001.flac       the first speaker's recording of the session
        └── T0002.wav        the second speaker's
```

Every path in a record is relative to the directory that holds the manifest, and no path points upward. Audio
is never committed to git (`CLAUDE.md` rule 4): a release may ship it beside the records, or offer it for
download elsewhere, as long as each track's `audio` path says where it sits.

A release built for publication carries three more files at its top: a dataset card, the licence text and an
attribution file. [`releasing.md`](releasing.md) says what writes them and what checks the result.

There are three kinds of record. Each has a schema of its own, and all three take their shared definitions from
`common.schema.json`:

| Record | Schema | What it holds |
|---|---|---|
| Speaker | `speaker.schema.json` | A speaker's code, what they said about themselves, and their split. |
| Session | `session.schema.json` | One conversation: its two speakers, their tracks, and its segments. |
| Manifest | `manifest.schema.json` | The name, version, date and licence of the release, and one item per session. |

Every record carries `"schema_version": 1`. The schemas are JSON Schema draft 2020-12, and each file's `$id` is
under `https://github.com/2AMLogic/parley/schema/`. A record with a field its schema does not list is rejected,
so nothing unspecified can be added to a released record, and a new field means a new schema version.

## Identifiers

An identifier is a letter prefix and four digits. The prefix says what it names, so a record cannot mistake one
kind for another.

| Identifier | Looks like | Unique |
|---|---|---|
| Speaker code | `S0001` | across the release |
| Reviewer code | `R0007` | across the release |
| Session id | `SE0001` | across the release |
| Track id | `T0001` | within its session |
| Segment id | `SG0001` | within its session |

A speaker has a code and nothing else that identifies them: no name, email or any other personal data
(`CLAUDE.md` rule 4). Reviewer codes are separate from speaker codes. A person may hold both; which speaker code
goes with which reviewer code is known to the site and never written into a release.

Records refer to each other by these identifiers:

- A session's `speakers[].code` names a speaker whose record is `speakers/<code>.json`.
- A track's `speaker` names one of the session's two speakers.
- A segment's `track` names one of the session's tracks, and its `speaker` is the speaker of that track.
- A manifest item's `id` is a session id, and its `path` names that session's record.

To name a track or a segment outside its session, write the session id first: `SE0001/SG0001`.

## Time

A track's `duration` and a segment's `start` and `end` are seconds, written as decimal numbers, counted from
the start of the track's audio file. Write them to a precision of a millisecond, such as `2.5` or `4.25`.

Each track is recorded on the speaker's own device and has its own origin. The two tracks of a session do not
share a clock, and nothing in the format says how they line up. A segment's times therefore only mean something
together with its `track`.

## Speaker record

| Field | What it holds |
|---|---|
| `code` | The speaker's code, such as `S0001`. |
| `split` | The split assigned to this speaker: `train`, `dev` or `test`. |
| `first_language` | The language the speaker grew up with, as a BCP 47 tag such as `en`, `es` or `pt-BR`. |
| `region` | Where the speaker grew up, as they described it. |
| `age_band` | One of `under-18`, `18-24`, `25-34`, `35-44`, `45-54`, `55-64`, `65-plus`. |
| `gender` | Optional. The speaker's gender, as they described it. |
| `licence` | The licence of the record. |
| `provenance` | Who produced it: `human:` followed by the speaker's own code. |

## Session record

| Field | What it holds |
|---|---|
| `id` | The session id. |
| `scenario_id` | The scenario the two speakers were asked to act out. |
| `date` | The day of the recording, as `2026-11-03`. No time of day. |
| `split` | The split of the whole session. See [Splits](#splits). |
| `speakers` | Exactly two entries, each a speaker `code` and the `split` assigned to that speaker. The two codes differ. |
| `tracks` | Exactly two tracks, one per speaker. |
| `segments` | The segments cut from the tracks. |
| `licence` | The licence of the session and of everything in it. |
| `provenance` | The two speakers, each as `human:` followed by their code. |

A track describes one audio file:

| Field | What it holds |
|---|---|
| `id`, `speaker` | The track id and the speaker whose voice it holds. |
| `audio` | The path to the audio file, ending in `.flac` or `.wav`. |
| `codec` | `flac`, or `wav` for uncompressed samples. |
| `sample_rate`, `channels` | Samples per second, 16000 or more, and 1 channel. |
| `duration` | The length of the audio in seconds. |
| `recording` | What the speaker says about the recording: `device_class`, one of `phone`, `tablet`, `laptop`, `desktop`, `other`, and `room_noise`, one of `quiet`, `moderate`, `loud`. |
| `provenance` | The track's speaker, as `human:` followed by their code. |

The recording conditions sit on the track rather than on the session because the two speakers record on two
devices in two places, and each reports their own.

A segment is one stretch of speech by one speaker in one language:

| Field | What it holds |
|---|---|
| `id` | The segment id. |
| `track`, `speaker` | The track the segment was cut from, and the speaker on it. |
| `language` | The language spoken: `en` or `es`. A segment never mixes the two. |
| `start`, `end` | Where the segment begins and ends, in seconds from the start of its track. |
| `transcript` | What was said, with its provenance and review status. |
| `translation` | The same in the other language: `language`, then `text`, `provenance` and `review`. |

Segments on one track do not overlap, and each lies inside its track.

## Licence and provenance

Anything a release offers carries a `licence`, and anything a person or a model produced carries a `provenance`:

| Where | `licence` | `provenance` |
|---|---|---|
| Manifest | Yes | No |
| Manifest item | Yes | Yes |
| Session record | Yes | Yes |
| Track | Inherits the session's | Yes |
| Transcript, translation | Inherits the session's | Yes |
| Speaker record | Yes | Yes |

`licence` is one of `CC-BY-4.0`, `CC0-1.0`, `Apache-2.0`, `MIT`, `BSD-2-Clause` or `BSD-3-Clause`, the licences
the rule in `CLAUDE.md` accepts; the schemas reject any other. Everything Parley has collected is released as
`CC-BY-4.0`. A session record and its manifest item must name the same licence.

`provenance` is a list with at least one entry. Each entry names one producer:

- `human:<code>`: a person, by speaker code or reviewer code.
- `model:parley-<name>@<version>`: Parley's own model, such as `model:parley-asr@0.1.0`.

The entries are in order, oldest first, and the last one produced the data as it stands. A transcript drafted by
the recognition model and then corrected by a reviewer is
`["model:parley-asr@0.1.0", "human:R0007"]`. A model from outside Parley can never appear: the schema rejects
any name but `parley-…`, which is `CLAUDE.md` rule 3 written into the format.

A `review` object says whether a text has been checked by a second person. Its `status` is `unreviewed` or
`reviewed`. A reviewed text names the reviewer in `by`; an unreviewed one has no `by`.

The transcript and the translation of a segment each have their own `provenance` and their own `review`. One may
be reviewed while the other is not, and one may come from the model while the other was written by a person. A
consumer that needs checked text looks at each text's own `review.status`.

In the review workspace, a text that a person writes or changes stays `unreviewed` until a second reviewer finishes a
[second pass](review-quality.md#the-second-pass) on its segment. Finishing a second pass sets both the transcript and
the translation to `reviewed`, with the second reviewer in `by`, whether or not that pass changed them: two people have
then worked on each text. A correction in the second pass adds the second reviewer to the `provenance` after the first
reviewer's entry.

The texts of a `test` session are references. The workspace shows no draft for them and a save inherits none, and the
dataset check rejects a model in their `provenance`. [The test set](test-set.md) has the protocol.

## Splits

`split` is `train`, `dev` or `test`, and it is assigned to a **speaker**, never to a session or a segment. A
speaker's split is written in two places that must agree: the speaker's record, and every session the speaker
is in. A manifest item's `split` is the split of its session, and must match the session record.

Splits are speaker-disjoint as published: all of a speaker's sessions are in that speaker's split. So both
speakers of a session have the same split, and it is the session's `split`. No voice is ever on both sides of an
evaluation, which is the guarantee the [test set](test-set.md) relies on.

A session between speakers of different splits is **left out of the release**. Releasing it whole in either split
would publish one of its speakers in two splits, and releasing the two tracks apart would break the
conversation. Pair speakers of the same split when recording. A left-out session can enter a later release only
if splits are reassigned so that its two speakers match, before either has been published in another split.

A consumer takes a split by taking whole sessions whose `split` is that split, and never by taking segments or
tracks on their own.

The dataset check fails as soon as one speaker code is assigned to two different splits anywhere in what it was
given: across the sessions of one manifest, or across several manifests checked together. It also fails when a
session's two speakers have different splits, or its `split` is not theirs.
[`schema/fixtures/speaker-in-two-splits/`](../schema/fixtures/speaker-in-two-splits/) is a release where every
record is well formed on its own and one speaker is `train` in one session and `dev` in another; the check
reports exactly that.

## The licence gate reads the manifest

The licence check in [`docs/sources.md`](sources.md) reads every file named `manifest.json` in the repository
and treats any `source` or `sources` key in it as the id of an external source in `sources.yml`. A Parley
manifest has no such key, and should never grow one: the sessions are Parley's own recordings, not a source
from the register. Keep the two apart by naming an outside source only where the register expects it.

## Checking a dataset

From the repository root:

```sh
python -m pip install . "pytest>=8,<9" "jsonschema>=4.18"
python -m schema.check path/to/release
```

Pass several directories, or several manifest files, to check them together. The command exits 0 when
everything passes, 1 when it found problems, and 2 when a directory has no `manifest.json`.

To check one record against one schema, without checking a dataset:

```sh
python -m schema.check --kind session path/to/release/sessions/SE0001.json
```

Each problem names the file, the place in the record such as `$.segments[0].transcript.review`, and what is
wrong. To run the same checks from Python, `schema.check.validate` takes a record and a kind and returns the
problems with its schema, and `schema.check.check_manifests` takes manifest paths and returns the problems of
the whole dataset.

The schemas are checked with format assertion on, so a `date` that is not a real day is rejected. A repeated
key in a JSON file is an error rather than a silent overwrite.

### What the schemas reject

A record that is not JSON or has a repeated key; a missing or extra field; an identifier of the wrong shape; a
split or language that is not one of the allowed values; a session without exactly two speakers or exactly two
tracks; audio that is not FLAC or WAV, below 16 kHz, or not mono; a `provenance` entry that is not a person or
a Parley model; a licence outside the accepted list; a time or duration that is not a finite number
(`NaN` or infinity); a reviewed text without a reviewer; and an unreviewed text that names one.

### What the dataset check adds

A schema sees one record at a time. The check reads them together and fails on:

- a speaker assigned to two splits, in any of the three places the split is written;
- a session whose two speakers are the same, or whose tracks do not cover each speaker exactly once;
- a session whose speakers have different splits, or whose `split` is not theirs;
- a session whose two tracks name the same audio file;
- a speaker record not named `<code>.json`, or whose `provenance` is not exactly its own speaker;
- a session, or a track, whose `provenance` is not exactly its speakers;
- a speaker with no record in `speakers/`;
- a segment that names a track the session does not have, or a speaker who is not on that track;
- a segment that ends before it starts, runs past the end of its track, or overlaps another segment of the same
  track;
- a segment id used twice in one session;
- a translation in the same language as its segment;
- a session listed twice in one manifest;
- a manifest item whose `id`, `split`, `licence` or `provenance` differs from its session record, or whose
  `path` names no file;
- in a session whose `split` is `test`, a transcript or a translation that names a model in its `provenance`, that is
  not `reviewed`, or that its first author reviewed ([the release check](test-set.md#the-release-check));
- two manifests with the same `name` and `version` whose test sessions or test texts differ
  ([versions](test-set.md#versions)).

A record that fails its schema is reported and takes no further part, so fix schema problems first. The check
does not open audio or look for the files a track names: the example names files that do not exist. The release
pipeline is responsible for the files it ships.

## Tests

`tests/schema/` checks that each schema is itself valid draft 2020-12, that every record of the example
validates, that a record with a missing `licence` or `provenance` is rejected, and that each rule above is
reported when it is broken and not otherwise:

```sh
python -m pytest tests/schema
```

[`../.github/workflows/licence-gate.yml`](../.github/workflows/licence-gate.yml) runs these tests on every
pull request and on every push to `main`.
