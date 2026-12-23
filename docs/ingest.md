# Ingest

Ingest takes the two tracks a session uploaded and makes them ready for transcription. For each track it

1. keeps the upload exactly as it arrived,
2. writes a copy as mono 16 kHz FLAC,
3. runs five quality checks and flags the track when one fails, and
4. finds the stretches where someone is speaking.

It then saves one JSON file for the session, the **ingest result**, with the segments and the flags.

The code is in [`ingest/`](../ingest/) and runs on one machine against local files. After a paired session, the
contribution site writes the upload metadata and the two originals with its
[handoff command](../site/README.md#hand-a-session-to-ingest). After ingest, the operator can load the result
and both normalised tracks into the private reviewer workspace with the
[session import command](../site/README.md#reviewer-access-and-session-import).

## Running it

From the repository root:

```sh
python -m pip install --group ingest .        # the package and its ingest dependencies
python -m ingest path/to/upload.json --out path/to/store
```

`--group` needs pip 25.1 or later. The command prints one line for the session and the path of the result:

```
SE0001: 3 segments on 2 tracks, needs review: T0002 clipping
saved path/to/store/ingest/SE0001.json
```

It exits 0 when the session was ingested, flagged or not, and 1 when the upload was refused. An upload is
refused when its metadata is not valid or a file cannot be decoded; each problem is printed with its place, such
as `$.tracks[0].language`, and nothing is written. From Python, `ingest.pipeline.ingest_session` takes the same
two paths and returns the result.

A 15-minute session recorded at 48 kHz takes about half a minute and 1.3 GB of memory.

## The upload metadata

The input is a JSON file that describes one session's upload, kept beside the two audio files or above them.

```json
{
  "session": "SE0001",
  "licence": "CC-BY-4.0",
  "tracks": [
    { "id": "T0001", "speaker": "S0001", "language": "en", "audio": "T0001.flac" },
    { "id": "T0002", "speaker": "S0002", "language": "es", "audio": "T0002.wav", "offset": 0.25 }
  ]
}
```

| Field | What it holds |
|---|---|
| `session` | The session id. |
| `licence` | The licence of the session and of everything in it: one the dataset format accepts. |
| `tracks` | Exactly two tracks, with different ids, different speakers and different files. |
| `tracks[].id`, `speaker` | The track id and the speaker code, as in the [dataset format](dataset-format.md). |
| `tracks[].language` | The language spoken on this track in this session: `en` or `es`. Required. |
| `tracks[].audio` | The uploaded file: a path from the directory of the metadata file, never pointing upward. |
| `tracks[].offset` | Optional. Where the track's first sample falls on the session clock, in seconds. |

The language is stated for each track and never guessed. A speaker's first language does not say what they spoke
in this session.

`offset` is the alignment the [recorder](../site/README.md#record-a-microphone) measures. The recorder also writes
the sample rate it measured in each file, such as 48003 Hz, so that one offset holds for the whole track. Leave
`offset` out when the two files start at the same moment. It is used to order the segments of the session and to
compare the two tracks; it never changes a segment's times, which stay relative to the segment's own track.

Any other field is refused, so a name or an email cannot ride along (`CLAUDE.md` rule 4).

An upload can be in any format libsndfile decodes: WAV, FLAC, Ogg (Vorbis or Opus), MP3, AIFF and others. A
browser's WebM or MP4 recording is not among them. If the recording step uploads one of those, it needs a
decoding step in front of ingest.

## What is stored

```
<store>/
├── audio/
│   └── SE0001/
│       ├── T0001/
│       │   ├── original.flac      the upload, byte for byte
│       │   └── normalised.flac    mono, 16 kHz, 16-bit FLAC
│       └── T0002/
│           ├── original.wav
│           └── normalised.flac
└── ingest/
    └── SE0001.json                the ingest result
```

- **The original and its copy share the prefix of their track**, `audio/<session>/<track>/`, so deleting by
  prefix removes every copy of a track together. This is the layout
  [decision 0001](decisions/0001-stack.md) asks for.
- **The original is never changed.** It is copied byte for byte and the result records its SHA-256. It is named
  `original` with the extension of its container, not with the name it was uploaded under.
- **The copy changes format and sample rate only.** Channels are averaged into one. A higher rate is filtered
  below 8 kHz and resampled to 16 kHz; a lower one is resampled up, which adds nothing above what it had. The
  level is left alone: nothing is amplified or compressed.
- **Running ingest again on the same upload gives the same result.** If the store already holds a different
  original for a track, in the same format or another, ingest stops before writing anything, rather than replace
  it or keep a second one. An original is put in place whole and never over one that is there, and a run reports
  an original only after reading back what the store holds. Concurrent ingests for one session take turns
  checking and storing both tracks and writing the result. Different sessions can be stored at the same time.
- **An ingest that dies does not hold up the next one.** An ingest takes its turn by locking
  `audio/<session>/.ingest.lock`. Before publishing either original, it takes the `.original.lock` beside
  each original it needs to add and checks again for conflicts. A standalone track writer takes the same
  track lock. Ingest releases these locks after publishing the originals and removes each lock file as it
  lets go, whether it stored the session or refused it. On a store that does not remove a file while it is
  open, as on Windows, ingest closes the lock file first and removes it after. Such a store keeps the file
  while another ingest has it open. It is then the lock file of that ingest or, if that ingest was only
  finding the lock held as its wait ran out, a file left behind. The lock belongs to the running process,
  not to the file: the operating system ends it when the process ends, whether it finished, was interrupted
  or was killed. A lock file found after a kill or a crash, or left behind that way, therefore holds nothing
  and never needs deleting by hand. The next ingest that takes that lock removes the file. A killed ingest
  can also leave the copy it was making of an upload, a hidden file ending in `.part` beside the original.
  Nothing reads it, and it can be deleted once no ingest of the session is running. An ingest that finds
  another one still running waits up to 60 seconds for its turn. Then it stops with a message that names
  the lock file, having stored nothing. Run it again when the other has finished.
- **The store is an ordinary directory.** Every stored file, the originals included, has the permissions a new
  file gets from the umask ingest runs with, so an account that can read a result can read the audio it names.
  Ingest publishes a verified original with a hard link or an atomic rename that refuses an occupied name.
  If the store supports neither operation, ingest reports the error and leaves the original path free.
  Taking turns needs a file system with file locks (`flock` on Linux and macOS). On a store without them
  ingest reports that and stores no audio.

Audio never goes into git (`CLAUDE.md` rule 4). The store is a directory outside the repository.

## The ingest result

`ingest/<session>.json` holds what is known about a session before anyone has transcribed it.

| Field | What it holds |
|---|---|
| `ingest_version` | `1`. It changes when a field, the detector or a threshold changes. |
| `session`, `licence` | The session id and its licence, from the upload metadata. |
| `tracks` | The two tracks, in the order of the upload metadata. |
| `segments` | The segments of both tracks, in the order they begin on the session clock. |
| `qc` | The outcome of the quality checks. See [Quality checks](#quality-checks). |

A track:

| Field | What it holds |
|---|---|
| `id`, `speaker`, `language`, `offset` | From the upload metadata. `offset` is 0 when none was given. |
| `audio` | The path of the normalised copy, relative to the store. |
| `codec`, `sample_rate`, `channels` | `flac`, `16000` and `1`. |
| `duration` | The length of the normalised copy in seconds. |
| `provenance` | The track's speaker, as `human:` followed by their code. |
| `original` | The upload: its `audio` path, `sha256`, `sample_rate`, `channels` and `duration`. |

A segment:

| Field | What it holds |
|---|---|
| `id` | The segment id, `SG0001` onward, unique within the session. |
| `track`, `speaker` | The track the segment is on, and that track's speaker. |
| `language` | The language of the track. |
| `start`, `end` | Seconds from the start of the segment's own track, to the millisecond. |

On one track the segments are in order, do not overlap, and lie inside the track. A segment resolves to its audio
through its track: `audio` is the copy to transcribe, `original` the upload it came from, and the session's
`licence` and the track's `provenance` say what it may be used for and who recorded it.

### Why this is not a session record

A session record of the [dataset format](dataset-format.md) needs a transcript and a translation for every
segment, and takes no extra field such as a flag. Ingest has neither text, so it writes its own file. The fields
the two share have the same names and the same meaning: `id`, `speaker`, `audio`, `codec`, `sample_rate`,
`channels`, `duration` and `provenance` on a track, and every field of a segment. A release is made by adding
each segment's `transcript` and `translation` and each track's `recording`, and leaving out what only ingest
uses. `tests/ingest/test_pipeline.py` does this with placeholder text and passes the result through
`python -m schema.check`.

The file is not called `manifest.json` and has no `source` or `sources` key, so the
[licence gate](sources.md) does not read it as a dataset manifest.

## Quality checks

A check never drops anything. A flagged track is stored and segmented like any other, and a reviewer decides
what happens to it.

```json
"qc": {
  "status": "needs-review",
  "tracks": {
    "T0001": {
      "flags": ["clipping"],
      "measurements": {
        "sample_rate": 16000,
        "clipped_runs": 810,
        "speech_seconds": 3.04,
        "longest_silence": 2.38,
        "speech_level_dbfs": -4.9,
        "partner_correlation": -0.502,
        "partner_lag": 0.5
      }
    },
    "T0002": { "flags": [], "measurements": { "sample_rate": 48000, "clipped_runs": 0 } }
  },
  "thresholds": { "min_sample_rate": 16000, "clip_min_runs": 5 }
}
```

The second track and the thresholds are cut short here; a result has every measurement for both tracks and
every threshold.

`status` is `clean` when neither track has a flag and `needs-review` otherwise. Each track has its `flags` and
the `measurements` behind them, flagged or not. `thresholds` records the values in force for the run.

| Flag | Measurement | Flagged when |
|---|---|---|
| `clipping` | `clipped_runs`: runs of 3 or more samples in a row (`clip_run_samples`) at 99.9% of full scale or beyond (`clip_level`), on any channel. | There are 5 or more (`clip_min_runs`). |
| `long-silence` | `longest_silence`: the longest stretch of the track with no segment, in seconds, counting its start and end. `speech_seconds`: the total length of its segments. | The stretch is longer than 30 s (`long_silence_seconds`), or the track has no segment at all. |
| `low-level` | `speech_level_dbfs`: the RMS level of the segments, in dB below full scale. Of the whole track when it has no segment. | It is below −40 dBFS (`low_level_dbfs`). |
| `low-sample-rate` | `sample_rate`: the rate of the upload. | It is below 16000 (`min_sample_rate`). 48 kHz is valid. |
| `second-voice` | `partner_correlation` and `partner_lag`. See below. | The correlation is 0.5 or more (`second_voice_correlation`) and the lag is −0.05 s or later (`alignment_tolerance_seconds`). |

The thresholds are constants in `ingest/quality.py` under the names above in capitals, such as
`CLIP_MIN_RUNS`. `tests/ingest/test_quality.py` has a synthetic bad file for each flag and a test of each
threshold.

Clipping, level and sample rate are measured on the upload as decoded, before the copy is made. Resampling
smears a clipped run so it no longer sits at full scale, and the copy is 16 kHz whatever the upload was.

A full-scale sine is −3 dBFS on this scale, and digital silence is reported as −120.

### The second voice

Each speaker records their own microphone. When a microphone also picks up the partner, through a loudspeaker
for instance, the track holds two voices. Ingest has no model of a voice, so it uses a proxy: **the partner's
voice on this track rises and falls the way it does on the partner's own track**.

- For each track it takes the loudness in the speech band every 10 ms, smoothed over 50 ms.
- It lines the two up with their `offset`s and correlates them at every delay up to half a second either way
  (`second_voice_max_lag_seconds`). `partner_correlation` is the highest value, and it is the same on both
  tracks.
- `partner_lag` is the delay at which it was found, in seconds: positive on the track that has the shared sound
  later. A voice reaches the partner's microphone only after it has crossed the call, so the later track is the
  one that picked it up, and that track is flagged.
- Within 50 ms of zero the delay does not say which microphone was second, since #6 aligns tracks to within
  50 ms. Both tracks are flagged.

Two speakers taking turns give a correlation below zero. A partner's voice as loud as the speaker's own gives
about 0.6, and a track that holds only the partner gives about 1.

What this proxy does not do:

- **A bystander heard on one microphone only is not detected.** A third person in the room, a television or a
  radio appears on one track and has nothing to match on the other. Finding them needs a speaker model, which
  would have to be Parley's own.
- **It needs the offsets to be right.** With no offsets, or wrong ones, the delay can point at the wrong track or
  fall outside the half second searched.
- **It measures loudness over time, not the voice.** Two people who start and stop together for most of a
  session would look like one voice on two microphones.
- **When each microphone picks up the other speaker,** the delay found is that of the stronger leak, and only
  that track is flagged. The session still needs review.
- **It has been tried on synthetic signals only.** The threshold should be looked at again with the first real
  session where a loudspeaker was used.

## Voice activity detection

The detector is signal processing written for this repository, in `ingest/vad.py`. It has **no trained model**,
and uses no detector code from outside. Its code is Apache-2.0 like the rest of the repository, and the only
library it uses is NumPy (BSD-3-Clause). Many published detectors are models whose training data is not
declared, which the licence rule (`CLAUDE.md` rule 2) does not allow. Because nothing external is involved,
there is no entry for it in [`sources.yml`](../sources.yml); an external detector or model would need one, and
an operator ruling, first.

Decoding uses libsndfile through `soundfile`, and resampling uses `scipy.signal.resample_poly`. Neither is a
model.

The method, on the normalised copy:

1. Every 10 ms it takes a 25 ms frame and its spectrum, and looks at the band from 300 to 4000 Hz, where speech
   carries most of its energy and mains hum and rumble do not reach.
2. It measures two things in that band. **Level** is the energy, in dBFS. **Flatness** is the geometric mean of
   the power spectrum over its arithmetic mean: near 0 when the spectrum has peaks, as a voice has, and about
   0.56 for white noise.
3. The **noise floor** of the track is the level it is under for a tenth of its length.
4. A frame is speech when its level is at least 6 dB above the noise floor, not below −65 dBFS, and its flatness
   is at most 0.35.
5. Runs of speech frames shorter than 50 ms are discarded as clicks. Runs less than 0.3 s apart are joined, so
   a pause inside a phrase does not split it. What is left is dropped if it is shorter than 0.15 s.
6. Each segment is widened by 0.1 s on both sides, for the soft start and end of a word, and kept inside the
   track.
7. A segment longer than 30 s is cut at the quietest frame of its second 15 s, and so on, so no segment is
   longer than 30 s and only the last piece can be shorter than 15 s.

| Constant in `ingest/vad.py` | Value | What it sets |
|---|---|---|
| `HOP_SECONDS`, `FRAME_SECONDS` | 0.01, 0.025 | One decision per 10 ms, from 25 ms of audio. |
| `BAND_HZ` | 300–4000 | The band that is measured. |
| `NOISE_PERCENTILE` | 10 | The noise floor: the level the track is under this share of the time. |
| `MARGIN_DB` | 6 | How far above the noise floor speech must be. |
| `MIN_DBFS` | −65 | The quietest level that can be speech. |
| `MAX_FLATNESS` | 0.35 | The flattest spectrum that can be speech. |
| `MIN_RUN_SECONDS` | 0.05 | The shortest run of speech frames that counts. |
| `MERGE_GAP_SECONDS` | 0.3 | The longest pause that stays inside a segment. |
| `MIN_SPEECH_SECONDS` | 0.15 | The shortest segment. |
| `PAD_SECONDS` | 0.1 | The margin kept on each side of a segment. |
| `MAX_SEGMENT_SECONDS` | 30 | The longest segment. |

A boundary is found to within 0.15 s of where speech starts or stops: the 0.1 s margin and the width of a frame.
The tests hold the detector to that on generated tracks whose active intervals are known.

### What was measured

The tests use generated sound, a buzz of harmonics for a voice, because no recording may be committed. To see
how the detector does on voices, it was also run once, by hand, on read speech from LibriSpeech `dev-clean`
(an [accepted source](../sources.yml)): 84 utterances from 7 speakers, 605 s, joined with 1 to 4 s of silence
between them and with noise added at a set level. A frame counted as speech when it was within 30 dB of the
loudest part of its utterance. The utterances were at about −24 dBFS.

| Added noise | Speech frames found | Detected more than 0.2 s from any utterance |
|---|---|---|
| White, −70 dBFS | 100.0% | none |
| White, −50 dBFS | 99.4% | none |
| White, −40 dBFS | 95.6% | none |
| Pink, −40 dBFS | 97.8% | none |
| Pink, −30 dBFS | 86.4% | none |

This says the thresholds suit clean and moderately noisy recordings, and that a loud room costs the quiet parts
of words. It is read speech with steady noise, not conversation in a real room, so the numbers are a first
check and not a guarantee. Nothing from that run is in the repository.

### Limits

- **A track that is speech nearly all the time** has its own quiet speech taken for the noise floor, and loses
  it. The floor assumes at least a tenth of the track is not speech, which holds when two people take turns.
- **Sound with peaks in its spectrum is taken for speech:** music, a television, a tone. A sync tone, if #6
  records one, would become a segment.
- **A consonant with no voicing looks like noise.** Joining and widening keep it when it is next to voiced
  sound; a word that is only such a sound can be missed.
- **Noise that is not steady** and is louder than the floor is kept out by flatness alone.
- **Clipping before lossy encoding is not seen.** An Opus or MP3 upload does not keep samples at full scale, so
  `clipping` works on uploads that were not compressed that way.
- **One language per track.** Every segment of a track gets the track's language. A speaker who changes
  language within a session is not handled here.

## Tests

`tests/ingest/` generates every track it uses in a temporary directory. It ingests the worked example session
of the dataset format and checks the originals, the copies, the segments and their boundaries; raises each flag
with a synthetic defect and checks each threshold; and exercises the detector and the audio handling on their
own.

```sh
python -m pip install --group ingest . "pytest>=8,<9"
python -m pytest tests/ingest
```

[`../.github/workflows/licence-gate.yml`](../.github/workflows/licence-gate.yml) runs these tests, and Ruff on
`ingest` and `tests/ingest`, on every pull request and on every push to `main`.
