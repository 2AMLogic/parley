---
license: cc-by-4.0
parley-dataset: none
parley-sources:
  - wav2vec2-base
  - multilingual-librispeech
  - voxpopuli
---

# Parley Spanish speech recognition, wav2vec 2.0 base (`asr-es-base`)

| | |
|---|---|
| Config | [`../configs/es-base.yml`](../configs/es-base.yml) |
| Model | wav2vec 2.0 base, 95 million parameters, CTC head, greedy decoding, no language model |
| Starting weights | `facebook/wav2vec2-base`, Hugging Face Hub revision `0b5b8e868dd84f03fd87d01f9c4ff0f080fecfe8` |
| Licence of the weights | Parley's fine-tuned weights are CC-BY 4.0 and derive from Meta AI's Apache-2.0 checkpoint |
| Trained by | Parley's own scripts in [`training/asr`](../README.md); no outside model produced any of its data |
| Metrics | Not yet measured on the full training run (see [Metrics](#metrics)) |

## What it is for

Drafting Spanish transcripts of ordinary conversation on the Parley site, for people to correct.
It is a first model, trained on read audiobooks and parliament debate; expect less on conversation
until it is fine-tuned on Parley's recordings.

## Data

| Corpus | Splits | Licence | Register id |
|---|---|---|---|
| Multilingual LibriSpeech, Spanish | train; dev for model selection | CC-BY 4.0 | `multilingual-librispeech` |
| VoxPopuli (transcribed, Spanish) | train; dev for model selection | CC0 | `voxpopuli` |

Both are named under `sources` in the config and accepted in [`sources.yml`](../../../sources.yml).
VoxPopuli Spanish holds, by its annotation file of 2026-12-22: 50,922 training utterances (152
hours, 137 speakers), 1,631 development utterances (5 hours) and 1,528 test utterances (5 hours, 96
speakers). Utterances longer than 30 seconds (under 1% of VoxPopuli) are left out of training.

## Starting weights and vocabulary

Meta AI pretrained the encoder on English LibriSpeech audio. The operator accepted this checkpoint
for Spanish on 2026-12-22. [Operator ruling](https://github.com/2AMLogic/parley/issues/8#issuecomment-7959476554)

Training creates a Spanish CTC output layer with one row per vocabulary entry. The alphabet comes
from the normalised training transcripts, preserving lower-case letters and any `á é í ó ú ü ñ`
that occur. The blank, unknown symbol and word delimiter also have entries in the saved `vocab.json`.

## How it is trained

```sh
python -m training.asr.train --config training/asr/configs/es-base.yml --root data
```

The first full run is configured for 10 epochs at a peak learning rate of 5.0e-5 with a 10%
warm-up, 120 seconds of audio per batch and seed 42. The convolutional feature encoder stays
frozen while the transformer and the new Spanish head train. Time masking is 0.05 and feature
masking is off. The run writes its report, including GPU hours, to `runs/asr-es-base/run.json`.

## Evaluation

```sh
python -m training.asr.evaluate --checkpoint runs/asr-es-base/best --root data \
    --list "MLS Spanish test=mls/spanish/test.jsonl" \
    --list "VoxPopuli Spanish test=voxpopuli/es/test.jsonl"
```

Training labels and test references use the same normalisation. It lower-cases letters, keeps
Spanish accents and spells out numbers. Apostrophes inside words disappear (`O’Brien` becomes
`obrien`), while punctuation such as a hyphen separates words (`no-lo` becomes `no lo`).
Punctuated numeric sequences that are neither valid grouped numbers nor decimals use separate
cardinals, such as `1,2,3`. An omitted accent counts as a word error. Word error rate uses greedy
decoding over each whole test set. [Normalisation rules](../normalise.py)

## Metrics

**Not yet measured.** The scripts are complete and pass their smoke runs, but the full training run
needs a GPU, and a GPU run has not been made. [`BASELINE_WER.md`](../BASELINE_WER.md) holds the
table these results go into and the commands that produce each row. No estimate stands in for a
measurement.

## Known limits

- **English-only pretraining.** The encoder first encounters Spanish during supervised fine-tuning.
  Its accuracy on Spanish conversation still needs measurement.
- **Read and parliamentary speech only.** Multilingual LibriSpeech is read audiobooks; VoxPopuli is
  European Parliament debate, much of it through interpreters' booths. Neither is conversation.
- **No language model.** Decoding is greedy; no text source has been accepted for a language model.
- **VoxPopuli's splits share speakers**: by its annotation file, 55 of the 96 speakers in its
  Spanish test split also speak in its training split. A score on VoxPopuli is therefore optimistic
  for new speakers. Whether Multilingual LibriSpeech's splits share speakers was not checked here;
  the prepare script prints the overlap when the corpus is prepared.
- **Accents are scored.** The normaliser keeps `á é í ó ú`, and stress is hard to hear, so some
  errors are accent-only.
- **VoxPopuli utterances of several pieces** (about 1% of rows) are joined with no pause.
- **Numbers are spelled as cardinal numbers** by the normaliser, which is not always how the
  speaker said them.
- **Up to 30 seconds.** Longer utterances are not trained on; long audio needs segmenting first.

## Licence and attribution

Parley releases its fine-tuned weights under CC-BY 4.0. They are a modified version of Meta AI's
Apache-2.0 checkpoint `facebook/wav2vec2-base`. Include the original checkpoint attribution,
notices and Apache-2.0 licence with any release. [CC-BY 4.0](../../../LICENSES/CC-BY-4.0.txt) ·
[Apache-2.0](../../../LICENSE) · [Original checkpoint](https://huggingface.co/facebook/wav2vec2-base/tree/0b5b8e868dd84f03fd87d01f9c4ff0f080fecfe8)

## Version

Unversioned until the first full run; the run report names the config, the library versions and the
seed, which together identify a trained model.
