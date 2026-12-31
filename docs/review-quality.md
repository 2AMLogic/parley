# Review quality and accounting

Reviewers correct the transcripts and translations of each segment in the private review workspace. This page explains
how Parley checks that work and how it counts it: the second pass, the agreement report, the task counts and the active
time. The workspace and its saved versions are described in [`site/README.md`](../site/README.md).

Nothing here holds personal data. Reviewers appear by reviewer code (`R0007`). Only the identity database can map a code
to an email address, and neither the report nor the task counts read it.

## The second pass

A first pass leaves a person's text `unreviewed`. Some segments then get a second pass from a different reviewer, who
sees the first text and corrects it.

- **Who.** Any active reviewer who saved no first-pass version of the segment. Several people may share a first pass,
  and none of them can take its second pass.
- **Which segments.** Every segment has one fixed number between 0 and 1, derived from its session and segment ids. A
  finished segment is selected when its number is below the rate. Segments whose speaker is in the `test` split are
  always selected. The number never changes, so a retry offers the same segments, and raising the rate later also
  selects segments whose first pass finished earlier.
- **The queue.** `/review` shows, for the signed-in reviewer, how many segments in each session wait for a second pass
  they may take, and marks them in the session's segment list.
- **Closing the first pass.** Once a second-pass reviewer has saved a segment, its first-pass reviewers can no longer
  save it. A save they sent earlier still returns its receipt.
- **The review status.** Marking a second pass done sets both the transcript and the translation to `reviewed` by the
  second reviewer, whether or not that pass changed them: two people have then worked on each text. A correction adds
  the second reviewer to the text's provenance after the first reviewer's entry. See
  [`dataset-format.md`](dataset-format.md).
- **Test segments.** A segment whose speaker is in the `test` split gets no model draft. Until a person has saved it,
  the workspace returns both texts empty, and the first save does not inherit a stored draft. Its texts are references,
  written from scratch and checked in the second pass. See [the test set](test-set.md).

Text outside the sample stays `unreviewed`. The release pipeline leaves unreviewed segments out of a release.

### Setting the rate

`SECOND_PASS_RATE` is a variable in `site/wrangler.contributors.jsonc`, in the local configuration and in each
environment. Write it as text, such as `"0.1"`: a number is refused, because every `vars` value must be a string.
The deploy check (`npm run check:deploy`) fails on anything but a value from `"0"` to `"1"`, and the review pages
answer with an error while the variable is missing or outside that range. The committed value is `"0.1"`; the
operator sets the real value. `"0"` selects only test segments and `"1"` selects every finished segment.

## Agreement report

From `site/`, an operator runs:

```sh
node report.js [wrangler-config]
```

The default config reads the local databases. For the deployed data, pass a private Wrangler config whose `DATASET`
binding is marked `"remote": true`, as for [`import.js`](../site/README.md#reviewer-access-and-session-import). The
command reads the dataset database only and prints three tables.

**Task counts** come from the `review_work` view, described below.

**Active time** comes from the seconds stored on saved versions, by reviewer and pass.

**Agreement** compares, for each segment with a finished second pass, the last first-pass version with the first
second-pass version that was marked done. A session with a withdrawn speaker is left out. Each row is one reviewer,
first or second pass, task type and language, with the number of segments compared.

| Task type | Measure | Reference |
|---|---|---|
| Transcript | Word error rate: substitutions, deletions and insertions per reference word | The second-pass text |
| Translation | Character edit similarity: one minus edit distance over the length of the longer text | The second-pass text |
| No usable speech | Agreements and disagreements | Neither |

Errors and lengths are summed over all segments of a row before dividing, as [`training/asr/wer.py`](../training/asr/wer.py)
does for a corpus, so a long segment counts for more than a short one. Before comparing, both texts are normalised:
Unicode NFC, lower case, punctuation and symbols removed, and runs of spaces collapsed. Accents are kept, so a dropped
accent in `señor` or `López` is a difference.

A first-pass row is credited to the last person in the compared text's provenance, or to the reviewer who accepted a
model draft unchanged. A second-pass row is credited to the second reviewer.

If only one pass chose **No usable speech**, there is no text to score. The report counts a disagreement for both
rows. If both passes chose it, it counts an agreement.

A row with nothing to compare prints **no data**. It is not a perfect score.

### What a score does not say

- A score compares two people. It does not say who was right, and the second pass being the reference is a convention.
- The second reviewer sees the first text before correcting it, which probably raises agreement compared with two
  people working independently.
- Two good translations of one sentence can differ widely, so a lower character similarity does not mean a worse
  translation. Punctuation is removed before a comparison. Filler words, dialect and spelling are kept, and a
  transcript that keeps a filler the other pass left out scores as a difference.
- A word error rate can exceed 100 % when the first pass has many extra words.

## Task counts

The dataset view `review_work` has one row per piece of work: session, segment, type, language, reviewer code and
completion time. It reads the saved versions, so a withdrawal changes nothing: a reviewer keeps credit for work on a
session that later leaves the dataset.

| Type | Counted when | Credited to |
|---|---|---|
| `transcription` | The first version of the first pass marked done with text | The last `human:` code in that transcript's provenance, or the reviewer who accepted a model draft unchanged |
| `translation` | The same version | The same rule for that translation |
| `no_speech` | The first version of the first pass marked done as no usable speech | The reviewer who marked it done |
| `second_pass` | The first version of the second pass marked done | The reviewer who marked it done |

Each type counts once per segment. Reopening a segment and finishing it again adds nothing. The language of a
transcription or translation is the language of that text. The other two types carry the language of the segment.

One reviewer may transcribe a segment and another translate it. Each is then credited with their own part. Payment
rates, the month boundary and the payout export are described under [payouts](../site/README.md#payouts), which reads this view.

## Active time

Active time is the time a reviewer spends on a segment before saving it.

- **In the browser.** The editor adds the gaps between actions: typing, starting or ending playback, and saving. A gap
  longer than 60 seconds adds nothing, so a pause is not counted. Segments are at most 30 seconds long
  ([`ingest/vad.py`](../ingest/vad.py)), so listening to one counts.
- **On the server.** The seconds are stored on the saved version. The browser's figure is only a claim, so it is cut to
  the time since that reviewer's previous save on any segment, and to one hour per save. The first cut also stops two
  open tabs from counting the same minutes twice.
- **Retries.** A save that is sent again after a lost reply resends the same key and the same number of seconds, so it
  returns the first receipt and adds no time.

Time is reported per reviewer and pass. One save covers both texts, so it cannot be divided between transcription and
translation. Time spent on a segment that is never saved is not recorded, and neither is work saved before the second
pass was introduced.
