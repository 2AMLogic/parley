# Baseline word error rate

The first scores of Parley's own recognition models on the accepted sources' test sets. Each row
names the model, the test split and the command that produced it.

**No row is filled in yet.** The scripts and configs are complete and pass their smoke runs, but
the full training runs need a GPU and have not been made. A number will be entered here only from
the results file of a real run; nothing below is an estimate or another party's figure.

## How each row is produced

Scoring is word error rate over the whole test set: substitutions, deletions and insertions divided
by reference words, greedy decoding, no language model. Reference and hypothesis pass through the
same normalisation first, which [`normalise.py`](normalise.py) states in words and every results
file repeats. Train the models as [`README.md`](README.md) says, then:

```sh
python -m training.asr.evaluate --checkpoint runs/asr-en-base/best --root data \
    --list "LibriSpeech test-clean=librispeech/test-clean.jsonl" \
    --list "LibriSpeech test-other=librispeech/test-other.jsonl"
python -m training.asr.evaluate --checkpoint runs/asr-es-base/best --root data \
    --list "MLS Spanish test=mls/spanish/test.jsonl" \
    --list "VoxPopuli Spanish test=voxpopuli/es/test.jsonl"
```

Each `--list` writes `<checkpoint>/wer/<name>-wer.json`, which holds the rate, the counts, the
hours, the normalisation and the versions.

## Results

| Model | Test set | Utterances | Hours | WER | Substitutions | Deletions | Insertions | Reference words | Results file | Run |
|---|---|---|---|---|---|---|---|---|---|---|
| `asr-en-base` | LibriSpeech test-clean | | | not yet measured | | | | | | |
| `asr-en-base` | LibriSpeech test-other | | | not yet measured | | | | | | |
| `asr-es-base` | MLS Spanish test | | | not yet measured | | | | | | |
| `asr-es-base` | VoxPopuli Spanish test | | | not yet measured | | | | | | |

The Parley test set (issue #11) gets its rows once it exists.

## What goes into the table

A row is filled in from a run's `run.json` and results files, and the pull request that adds it
reports the GPU hours and cost of the run, as the operator asked on issue #8. The table records the
checkpoint's name and the command, so anyone can produce the same number from the same data and
config; a number without its results file does not go in.

VoxPopuli's test split shares speakers with its training split (55 of 96 in Spanish), so that row is
optimistic for new speakers. LibriSpeech assigns each speaker to exactly one subset, so its test
rows are not. The prepare script prints each corpus's overlap when it runs.
