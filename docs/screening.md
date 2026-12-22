# Personal-data screening

Scenarios use invented details, but people slip: a speaker gives a real phone number, or names a real
person. Nothing may be published with personal data in it (`CLAUDE.md` rule 4). Before a release goes
out, every session is screened, a reviewer decides what to do with each thing the screen found, and a
release check refuses any session that is not settled.

| Path | What it holds |
|---|---|
| [`screening/patterns.py`](../screening/patterns.py) | The rules: what the screen looks for, in English and in Spanish |
| [`screening/screen.py`](../screening/screen.py) | Screening a session and keeping what was found |
| [`screening/state.py`](../screening/state.py) | The private review record: flags and the reviewer's dispositions |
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
4. **Check.** The release check fails while any segment is unscreened, any text changed since it was
   screened, any flag is unresolved, or the release copy does not show the decisions. The release
   pipeline (#15) runs it on every build.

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
- each flag's disposition with the reviewer's code and the time;
- any decision to exclude the recording, along with who made it and when. This survives edits,
  changes to the saved fill, and removal of the flag that prompted the decision;
- for each masked or dropped segment, what is known about the same speech on the other track.

It never holds the matched text, a transcript, or anything from the audio. `list` reads the text at
the offsets from the originals when it shows a flag.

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
python -m screening apply ORIGINALS --state STATE --out RELEASE_COPY
python -m screening check RELEASE_COPY --originals ORIGINALS --state STATE [--fills FILLS]
```

`ORIGINALS` is a release directory as [`docs/dataset-format.md`](dataset-format.md) describes. A flag
id is `SE0001/SG0001/transcript#0`: the session, the segment, the field, and the place of the match in
that field. To exclude an entire recording, use its session id even if the screen found no flags.
For each build, give `--out` a new directory outside the originals and private review directories.
The commands exit 0 when all is well, 1 when they found problems, 2 on a usage error.

### What each decision does to the release copy

| `--as` | Text | Audio | Session |
|---|---|---|---|
| `cleared` | Kept as it is. | Kept. | Kept. |
| `masked` | The selected spans become `[redacted]`. Each selection also masks the entire counterpart field because the review record has no alignment between words. Selecting spans in both languages masks both fields in full. | The segment's whole interval is silenced on its own track, and the known span on the other track. Times do not move. | Kept. |
| `dropped` | The segment is removed from the record. | Its interval is cut out of its own track; segments after it on that track move earlier and their new times are written to a millisecond. The known span on the other track is silenced, not cut, so the other speaker's own words keep their place. | Kept. |
| `excluded` | All of the session's text is removed. | Both tracks are removed. | Left out of the manifest: nothing of it ships. |

Segment intervals are used whole, because the format has no word timings. A drop of one flag covers
the other flags of its segment. If drops would remove every segment, `apply` omits the session and
reports an error. Review the drops or explicitly exclude the recording before building again.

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
- a release copy that is not what `apply` would write from the originals and the records: a text put
  back, a dropped segment restored, an excluded session present, audio that differs from the screened
  audio;
- unlisted session records or audio anywhere in the release copy, including files left over from
  a previous manifest.

After a text is corrected, screen the session again, resolve the new flags, apply and check. A
re-screen keeps the dispositions of every field whose text and fill are unchanged. The problems name
the session, segment and field, or the flag, and are printed to standard error; nothing of the text
itself is printed. From Python, `screening.release.check_release(candidate, originals, state_dir,
fills_dir=None)` returns the problems as a list.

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
