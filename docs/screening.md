# Personal-data screening

Scenarios use invented details, but people slip: a speaker gives a real phone number, or names a real
person. Nothing may be published with personal data in it (`CLAUDE.md` rule 4). Before a release goes
out, every session is screened, a reviewer decides what to do with each thing the screen found, and a
release check refuses any session that is not settled.

| Path | What it holds |
|---|---|
| [`screening/patterns.py`](../screening/patterns.py) | The rules: what the screen looks for, in English and in Spanish |
| [`screening/screen.py`](../screening/screen.py) | Screening a session and keeping what was found |
| [`screening/state.py`](../screening/state.py) | The private review record: flags and the reviewer's dispositions, and the lock that guards a change to it |
| [`screening/apply.py`](../screening/apply.py) | Writing a release copy with the decisions applied: masks, drops, exclusions |
| [`screening/release.py`](../screening/release.py) | The release check |
| [`tests/screening/`](../tests/screening/) | The tests, on generated audio |

## How a release passes

A release moves through four steps. The **originals** are the private records and audio as recorded;
they are never changed and never enter git. The **review record** is one private file per session.
The **release copy** is what may be published once the check passes.

1. **Screen** every session. Each segment's transcript is read in its language and its translation in
   the other, and every match becomes a flag in the review record. The names on the session's own cue
   card are allowed; nothing else is.
2. **Review.** A reviewer lists the flags and records a decision on each: it is a false positive
   (`cleared`), it must be hidden (`masked`), the whole segment must go (`dropped`), or it is
   confirmed personal data (`excluded`, which leaves the whole session out).
3. **Apply.** The release copy is written from the originals with every decision carried out: text is
   masked or removed, speech is silenced or cut, an excluded session is absent.
4. **Check.** The release check fails while any segment is unscreened, any text or any segment's
   place changed since it was screened, any flag or held decision is unresolved, the decisions leave
   no valid release, or the release copy does not show the decisions. The release pipeline (#15)
   runs it on every build.

## What the screen looks for

The rules are written in this repository and read text alone; no model is involved (`CLAUDE.md` rule
3). A rule matches a span of text and names its category. A match is a flag, not a finding: a reviewer
decides what it is.

| Category | Matched | Examples |
|---|---|---|
| `phone` | 7, 10 or 11 digits joined by spaces, dots or hyphens, with an optional `+` country code or bracketed area code; the same digits spoken as words | `555-0164`, `(555) 0164`, `+1 555 0164`, "five five five, zero one six four", "five fifty-five, oh one sixty-four" |
| `email` | An address written with `@`, or spoken with "at", "dot", "point", "arroba" or "punto" | `ethan.salazar@example.invalid`, "ethan dot salazar at example dot invalid" |
| `address` | A house number, a street name and a street type, with an optional unit and town; in Spanish the street type comes first and the number last; a PO box | `9923 Alder Lane, Havenbrook`, `Pasaje Alder 9923`, `avenida Juniper número 12` |
| `id_number` | Any other run of 5 or more digits, and a code that mixes letters with 3 or more digits | `400123`, `X4001234`, `PLG-190`, "four zero zero one two three" |
| `name` | Capitalised words that are not the names of the session's own card: two or more together, or one that does not start a sentence; a title such as `Dr` is dropped from the front | "Marcus Thornton", "ask for Ivy", "Dr Whitaker" |

Spoken numbers are read as they are said, in either language: "quinientos cincuenta y cinco, cero uno,
sesenta y cuatro" is 555 01 64 and "fifty-five" is 55. Where two matches overlap, the one higher in
the table is kept, so a street address is not also flagged as a name.

Left alone on purpose: money (`$12.50`, `150.50`), numbers grouped with commas (`1,500`), dates
written with digits (`12.05.2026`, `2026-01-10`), clock times (`10:30`), year ranges (`2025-2026`),
and numbers shorter than five digits, so room numbers, doses and small amounts do not flag.

**Only names are allowed by the card.** A card's own phone number, address or booking code is flagged
like any other, because the screen cannot tell the card's `555-0164` from a real number someone said.
The reviewer clears them.

## Names and the saved fill

The speakers of a session were given names from a filled cue card. The fill a session used is kept
with the session ([`docs/cue-cards.md`](cue-cards.md)), and the screen allows exactly those names,
first and last, in either field of the record: `person_names()` reads them, and a name anywhere else is
flagged. A name from another fill is flagged, and a speaker who gives a real name is flagged.

The screen takes the fills from a directory with one file per session, `<session id>.json`, each
holding the record the session kept. When a session's fill is missing, unreadable, or fills another
card, the names are not screened: the session is left pending, every name the rule finds is flagged,
and the release check fails the session until a fill is given and the session is screened again.

A changed fill also fails the check, since the names it allowed may have changed.

## The review record

`screen` writes one file per session into a private directory, `<session id>.json`. Keep that
directory out of the release copy and out of git, beside the originals (`data/` is ignored). The
record holds:

- a digest of each text field as screened, so a later edit can be told from the text that was screened;
- the flags: the segment, the field, the character offsets of the match and its category;
- how many flag ids each text field has given out, so that an id is never given to a second match
  (see [Flag ids](#flag-ids));
- each flag's disposition with the reviewer's code and the time;
- any decision to exclude the recording, along with who made it and when. This survives edits,
  changes to the saved fill, and removal of the flag that prompted the decision;
- for each masked or dropped segment, what is known about the same speech on the other track;
- the track and the interval each segment had when it was screened, so a later change to either can
  be told;
- each held decision: a mask or a drop that an edit took from its segment, with the track and
  interval it was made on (see [After the record is edited](#after-the-record-is-edited)).

It never holds the matched text, a transcript, or anything from the audio. `list` reads the text at
the offsets from the originals when it shows a flag.

### Flag ids

A reviewer decides by id, from a listing, so an id has to go on meaning what the listing showed. A
flag id is `SE0001/SG0001/transcript#0`: the session, the segment, the field, and a number that
field gives out once. The first screen numbers a field's matches from 0 in text order. A field whose
text and saved fill are unchanged keeps its flags and their ids at the next screen. A field that is
screened afresh, because its text or the fill changed or its segment came back, gets the next
numbers that field has never used, even for a match that looks the same as before.

After upgrading a version 1–4 review record, new flag ids have an `m` before the number, as in
`SE0001/SG0001/transcript#m0`. Older records can lack the history of retired ids. The prefix
keeps an old listing from naming a newly issued flag. Surviving flags keep their ids and decisions.

So after a correction, the id from the earlier listing names no flag, and never the match that took
its place. `resolve` with such an id decides nothing, says that the field was screened afresh, and
exits 1. The new flag stays open and the check fails on it until a reviewer lists the flags again
and decides on the id it has now.

### Two commands at once

`screen` and `resolve` each read a session's record, change it and write all of it back. Each holds
that session's lock, `<session id>.lock` beside the record, from the read to the write, and the
record is replaced in one step. Two reviewers who resolve different flags of one session at the
same moment both keep their decisions, and a recording excluded while a screen runs stays excluded:
the second command waits for the first and then works on the record the first one left.

A command waits up to 30 seconds for the lock. After that it stops with `another command is
changing this review record`, exits 1 and has changed nothing; run it again. The lock is released
when its command ends, also when it is killed. The `.lock` files stay in the directory and hold
nothing. `list`, `apply` and `check` only read, take no lock, and always find a whole record.

On POSIX systems, new review records are readable and writable only by their owner. Updates use
an owner-only temporary file and preserve the existing record's permissions at replacement.

The `review` status of a transcript or translation says that a second person checked the words. The
screen does not read it: a reviewed text is screened like any other, and a reviewed text with an open
flag does not pass the check.

## The other track

Each track of a session is recorded on its own device and has its own time
([`docs/dataset-format.md`](dataset-format.md)). A segment's `start` and `end` place its speech on its
own track. The other speaker's microphone may have picked up the same speech, at another time the
format does not record. A mask or a drop therefore needs to know where that speech sits on the other
track before it can be called complete:

| `resolve` option | Meaning | What `apply` does on the other track |
|---|---|---|
| `--partner-none` | The other track cannot hold this speech: headphones, or a recording setup without pickup. | Nothing. |
| `--partner-offset SECONDS` | The speech sits this many seconds later on the other track than on its own. | Silences the segment interval moved by the offset. |
| `--partner-interval START END` | A verified interval, in the other track's own time. | Silences that interval. |

Without one of these, a mask or a drop stays unresolved and the release check fails the session. The
reviewer can also exclude the recording when the span cannot be established.

Use `list --open --originals ORIGINALS` to verify an interval. The entire interval, including one
calculated from an offset, must cover samples within the actual track. Both `apply` and `check`
read the recording to verify the bounds.

## After the record is edited

A mask or a drop is a decision about speech in the recording: the reviewer decided on what one track
holds over one interval. Editing the session record does not change the recording. So a decision is
kept with the track and interval it was made on, and an edit cannot take it away.

**Before the next screen.** `apply` and `check` compare each segment with the track and interval it
was screened with. A segment that was removed, given another track or given other times is reported
(`removed since screening`, `moved since screening`), and the session is not written until it is
screened again.

**At the next screen.** A mask or a drop stays on its flag while the segment is where it was and the
flag still carries it. Otherwise the decision is **held**:

- the segment is gone from the record;
- the segment has another track or other times. Its masked and dropped flags are open again, to be
  decided where the segment now sits, and what was said about the other track is asked again;
- the text or the saved fill changed, so the field was screened afresh and the flag that carried the
  decision is gone.

A held decision keeps the track and interval the reviewer decided on, and what was known of the
other track. `list` shows it under its session with an id such as `SE0001/SG0001/audio#0`. The
session is not written and the check fails until one of these is true:

| What happens | Effect on the release copy |
|---|---|
| A new mask or drop covers the entire original interval, and its review of the other track covers any pickup recorded there. | The release can proceed while that coverage holds. Later screens keep both original intervals so the check can detect a change to the replacement decision. |
| A reviewer settles it `--as masked`. | The held interval is silenced on its track, and the known span on the other track, on every build from then on. Give `--partner-none`, `--partner-offset` or `--partner-interval` if the other track was never established. |
| A reviewer settles it `--as cleared`. | The decision is withdrawn and the audio is kept. Do this only after listening: for instance when the first timing was wrong and the speech is under a segment that is now masked. |
| A reviewer excludes the recording. | The session is left out. |

A held decision is silenced, never cut: its segment is no longer there to remove, and cutting audio
under other segments would move their times. This holds for a held drop too. Settling a held decision
decides its audio only. The text of the record as it now stands is screened by the rules like any
other.

For older review records that lack intervals, screen the session again and listen to both tracks.
Apply any masks or drops the recording needs, then explicitly clear the held decision once the
original speech has been accounted for. The reviewer can also exclude the recording.

## Commands

Run these from the root of the repository with the package and its screening group installed
(`pip install --group screening .`). The group brings `soundfile` and `numpy`, which reading and
rewriting audio needs; screening text alone needs only the package.

```sh
python -m screening screen ORIGINALS --state STATE [--fills FILLS] [--session SE0001]
python -m screening list --state STATE [--originals ORIGINALS] [--open] [--json]
python -m screening resolve FLAG --as {cleared,masked,dropped,excluded} --reviewer R0007 --state STATE \
       [--partner-none | --partner-offset SECONDS | --partner-interval START END]
python -m screening resolve SE0001 --as excluded --reviewer R0007 --state STATE
python -m screening resolve SE0001/SG0001/audio#0 --as {masked,cleared,excluded} --reviewer R0007 --state STATE \
       [--partner-none | --partner-offset SECONDS | --partner-interval START END]
python -m screening apply ORIGINALS --state STATE --out RELEASE_COPY
python -m screening check RELEASE_COPY --originals ORIGINALS --state STATE [--fills FILLS]
```

`ORIGINALS` is a release directory as [`docs/dataset-format.md`](dataset-format.md) describes. A flag
id is `SE0001/SG0001/transcript#0`: the session, the segment, the field, and a number that names one
match for good (see [Flag ids](#flag-ids)). Take it from `list`, and list again after any screen.
To exclude an entire recording, use its session id even if the screen found no flags.
A held decision is settled by its own id, `SE0001/SG0001/audio#0`, as `list` prints it.
For each build, give `--out` a new directory outside the originals and private review directories.
The commands exit 0 when all is well, 1 when they found problems, 2 on a usage error.

### What each decision does to the release copy

| `--as` | Text | Audio | Session |
|---|---|---|---|
| `cleared` | Kept as it is. | Kept. | Kept. |
| `masked` | The selected spans become `[redacted]`. Each selection also masks the entire counterpart field because the review record has no alignment between words. Selecting spans in both languages masks both fields in full. | The segment's whole interval is silenced on its own track, and the known span on the other track. Times do not move. | Kept. |
| `dropped` | The segment is removed from the record. | Its interval is cut out of its own track; every later time on that track moves earlier by what was cut. The known span on the other track is silenced, not cut, so the other speaker's own words keep their place. | Kept. |
| `excluded` | All of the session's text is removed. | Both tracks are removed. | Left out of the manifest: nothing of it ships. |

Segment intervals are used whole, because the format has no word timings. A drop of one flag covers
the other flags of its segment.

A track is written back in the encoding it was recorded in, and every sample outside a silenced or
cut span is the one that was read. FLAC is read at 8, 16 and 24 bits. WAV is read as unsigned 8-bit,
16, 24 and 32-bit PCM, as 32 and 64-bit float, and as A-law and µ-law. Silence is the encoding's own
zero level. Unsigned 8-bit silence is stored as 128, and A-law silence decodes to +8 in 16-bit
samples. A session with a track in any other encoding, or with more than one channel, is reported
and not written.

A cut removes whole samples, every one the dropped interval touches. Each time on the track, whether
a start, an end or the track's duration, is then carried to its place in the audio that remains and
written in whole milliseconds, rounded down so that it never points past the audio. One rule places
them all, so two segments that met still meet at one time, the segments on each side of a cut meet
at the cut, and none overlaps another. At a sample rate with a fraction of a sample to the
millisecond, such as 44.1 kHz, a time can come out a millisecond earlier than plain subtraction
would give.

### When nothing valid is left

A release copy must be a valid dataset ([`docs/dataset-format.md`](dataset-format.md)). `apply`
reports each of these outcomes and writes nothing of the session, and `check` fails on it. The
reviewer's decision is kept as it was recorded:

- drops that remove every segment of a session, or cut a whole track to nothing. Mask the speech
  instead of dropping it, or exclude the recording;
- a cut that leaves a kept segment no time of its own, which a segment of about a millisecond
  beside a cut can come to;
- a copy with no session in it, because every session was excluded or could not be written. Such a
  copy is not a release: `apply` exits 1 and the check fails on it.

Under `CLAUDE.md` rule 4, a reviewer who confirms real personal data excludes the recording. A mask
or a segment drop is for other flagged content the reviewer wants removed.

## The release check

`check` reads the release copy against the originals and the review records, and fails on:

- a session with no review record (`not screened`), or a segment or field it does not cover;
- a text field whose digest differs from the one recorded when it was screened (`changed since
  screening; screen it again`);
- a session whose names were never screened, or, when `--fills` is given, whose saved fill changed since screening;
- an open flag, or a mask or a drop without the other track (`open flag`, `where the speech sits on the
  other track is unknown`);
- a segment that was removed, moved to another track or given other times since it was screened, and
  a held decision that no reviewer settled and no mask or drop covers;
- decisions that leave no valid release: a session without a segment, a track without audio, or a
  copy without a session;
- a release copy that is not what `apply` would write from the originals and the records: a text put
  back, a dropped segment restored, an excluded session present, audio that differs from the screened
  audio;
- unlisted session records or audio anywhere in the release copy, including files left over from
  a previous manifest.

After a text is corrected, screen the session again, list the flags again, resolve the new ones
by the ids they now have, apply and check. A re-screen keeps the flags, ids and dispositions of every
field whose text and fill are unchanged, gives the flags of any other field new ids, and holds any mask
or drop the correction took from its flag. The problems name the session, segment and field, or the
flag or held decision, and are printed to standard error; nothing of the text itself is printed.
From Python, `screening.release.check_release(candidate, originals, state_dir, fills_dir=None)`
returns the problems as a list.

## Trying it locally

The tests build a session with generated audio and a saved fill. The same helpers write a small
release to try the commands on; everything in it is invented:

```sh
python -m pip install --group screening --group dev .
python - <<'EOF'
from pathlib import Path
from tests.screening.support import kept, session, write_fills, write_release
root = Path("data/screening-tryout")
write_release(root / "originals", [session()])
write_fills(root, {"SE0001": kept()})
EOF
python -m screening screen  data/screening-tryout/originals --state data/screening-tryout/state --fills data/screening-tryout/fills
python -m screening list    --state data/screening-tryout/state --originals data/screening-tryout/originals
python -m screening resolve SE0001/SG0001/transcript#0 --as masked --reviewer R0007 --state data/screening-tryout/state --partner-offset 0.5
python -m screening resolve SE0001/SG0001/translation#0 --as masked --reviewer R0007 --state data/screening-tryout/state --partner-offset 0.5
python -m screening apply   data/screening-tryout/originals --state data/screening-tryout/state --out data/screening-tryout/candidate
python -m screening check   data/screening-tryout/candidate --originals data/screening-tryout/originals --state data/screening-tryout/state --fills data/screening-tryout/fills
```

The session's second track holds a copy of each utterance half a second later, which is what
`--partner-offset 0.5` refers to. Run the tests with `python -m pytest tests/screening`.

## Limits of the rules

The screen reads text and knows nothing of the world. It misses things and flags things that are
fine; the reviewer is the judgement, and these are the limits to keep in view while reviewing.

- **Names.** A single capitalised word that starts a sentence is not flagged, because every sentence
  starts with one. Names written in lower case or in capitals, nicknames, and a name said but written
  as a common word are missed. Two capitalised words anywhere are flagged whether or not they are a
  name, so places and brands ("New York", "Coca Cola") and single capitalised words mid-sentence
  ("Fairholm", a medicine's name) come to the reviewer to be cleared. Weekdays, months, languages,
  nationalities and holidays are left alone. A name the card gives is allowed, so a real person who
  happens to share a card name would not be flagged.
- **Speech that is not in the transcript.** The screen sees only text. An utterance that the
  transcript left out, or speech beyond a segment's end, is never flagged, and nothing silences it. A
  reviewer who hears personal data missing from the text excludes the recording by its session id.
- **Numbers.** A phone number with other than 7, 10 or 11 digits is flagged as an ID-like number
  rather than as a phone; it is flagged either way. A house number spoken as words ("four twelve Alder
  Street") is missed, as is an address without a street type. Numbers of five digits or more are
  flagged whether they are an identifier or not, and the card's codes are flagged with them.
- **Email addresses** need an `at` or an `@`; a domain alone is not flagged.
- **Text that changed.** A corrected transcript must be screened again; the check enforces it but
  cannot say what the correction introduced.
- **Audio that changed.** The screen never reads the audio, and a review record does not identify
  the audio file it was made for. A track that is replaced or re-cut after review keeps its record's
  intervals, which then point at other speech. When a session's audio is replaced, go through its
  masks, drops and held decisions again against the new audio.
