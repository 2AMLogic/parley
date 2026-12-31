---
license: cc-by-4.0
parley-dataset: none
parley-sources:
  - wav2vec2-base-960h
  - librispeech
  - voxpopuli
---

# Parley English speech recognition, wav2vec 2.0 base (`asr-en-base`)

| | |
|---|---|
| Config | [`../configs/en-base.yml`](../configs/en-base.yml) |
| Model | wav2vec 2.0 base, 95 million parameters, CTC head, greedy decoding, no language model |
| Starting weights | `facebook/wav2vec2-base-960h`, Hugging Face Hub revision `22aad52d435eb6dbaf354bdad9b0da84ce7d6156` |
| Licence of the weights | CC-BY 4.0 for Parley's fine-tuned weights; derived from Apache-2.0 weights (see below) |
| Trained by | Parley's own scripts in [`training/asr`](../README.md); no outside model produced any of its data |
| Metrics | Not yet measured on the full training run (see [Metrics](#metrics)) |

## What it is for

Drafting English transcripts of ordinary conversation on the Parley site, for people to correct.
It is a first model, trained on read and parliamentary speech, and it has not yet seen Parley's
recordings; expect it to do less well on conversation until it is fine-tuned on them.

## Data

| Corpus | Splits | Licence | Register id |
|---|---|---|---|
| LibriSpeech | train-clean-100, train-clean-360, train-other-500; dev-clean and dev-other for model selection | CC-BY 4.0 | `librispeech` |
| VoxPopuli (transcribed, English) | train; dev for model selection | CC0 | `voxpopuli` |

Both are named under `sources` in the config and accepted in [`sources.yml`](../../../sources.yml).
Utterances longer than 30 seconds are left out of training; a transcript that normalises to nothing
is left out too. The run report (`run.json`) records the hours and the counts actually used.

The checkpoint the model starts from was pretrained and fine-tuned by Meta AI on LibriSpeech
(960 hours) alone, as its model card states.

## How it is trained

```sh
python -m training.asr.train --config training/asr/configs/en-base.yml --root data
```

The config holds every setting: three epochs, learning rate 3.0e-5 with a 10% warm-up, batches of
120 seconds of audio, time masking 0.05, a frozen feature encoder, seed 42. The run writes its
report, with the GPU hours, to `runs/asr-en-base/run.json`.

## Evaluation

```sh
python -m training.asr.evaluate --checkpoint runs/asr-en-base/best --root data \
    --list "LibriSpeech test-clean=librispeech/test-clean.jsonl" \
    --list "LibriSpeech test-other=librispeech/test-other.jsonl"
```

Training labels and test references use the same normalisation. It upper-cases letters, keeps
apostrophes and spells out numbers. It reads `1st`, `2nd` and `3rd` as FIRST, SECOND and THIRD.
Other ordinals use the full cardinal, so `21st` reads TWENTY ONE. Punctuated numeric sequences
that are neither valid grouped numbers nor decimals use separate cardinals, such as `2.18.4`.
Remaining punctuation separates words. Word error rate uses greedy decoding over each whole
test set. The Parley test set is scored once it exists (issue #11). [Normalisation rules](../normalise.py)

## Metrics

**Not yet measured.** The scripts are complete and pass their smoke runs, but the full training run
needs a GPU, and a GPU run has not been made. [`BASELINE_WER.md`](../BASELINE_WER.md) holds the
table these results go into and the commands that produce each row. No estimate stands in for a
measurement.

## Known limits

- **Read and parliamentary speech only.** LibriSpeech is read audiobooks; VoxPopuli is European
  Parliament debate. Neither is conversation: no interruptions, restarts or overlapping speakers.
- **No language model.** Decoding is greedy, which costs a little accuracy next to beam search with
  a language model; no text source has been accepted for one.
- **Numbers are spelled as cardinal numbers** by the normaliser (`1998` reads *one thousand nine
  hundred ninety eight* unless it is a year), which is not always how the speaker said them.
- **VoxPopuli's development and test splits share speakers** with its training split, so a score on
  VoxPopuli is optimistic for new speakers. The LibriSpeech test sets are speaker-disjoint.
- **Up to 30 seconds.** Longer utterances are not trained on; at transcription time long audio
  needs segmenting first.

## Licence and attribution

Parley releases the weights it trains under [CC-BY 4.0](../../../LICENSES/CC-BY-4.0.txt), like the
rest of its data and models. The starting checkpoint is Apache-2.0 (© Meta AI). Section 4 of that
licence lets a modified version carry its own terms, provided the licence text, its notices and the
attribution of the original travel with it, so the [Apache-2.0 licence](../../../LICENSE) and this
attribution stay with any release of these weights, which are a modified version of
`facebook/wav2vec2-base-960h`.

## Version

Unversioned until the first full run; the run report names the config, the pinned revision of the
starting checkpoint and the library versions, which together identify a trained model.
