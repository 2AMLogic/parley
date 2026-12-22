# Parley Spanish speech recognition, wav2vec 2.0 base (`asr-es-base`)

| | |
|---|---|
| Config | [`../configs/es-base.yml`](../configs/es-base.yml) |
| Model | wav2vec 2.0 base, 95 million parameters, CTC head, greedy decoding, no language model |
| Starting weights | none: random initialisation (see [Why it starts from random weights](#why-it-starts-from-random-weights)) |
| Licence of the weights | CC-BY 4.0 |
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

The vocabulary is the set of characters in the normalised training text: lower-case `a` to `z`
with `á é í ó ú ü ñ`, built by the training script and saved with the checkpoint as `vocab.json`.

## Why it starts from random weights

The issue asks for a starting point that passes the licence rule, including its pretraining data.
The large multilingual checkpoints (XLSR-53, XLS-R) were pretrained partly on BABEL, which is not
an accepted source, and VoxPopuli's own Spanish checkpoints are CC BY-NC 4.0. The one candidate
that passes on its model card, `facebook/wav2vec2-base` (pretrained on LibriSpeech audio alone), is
recorded in `sources.yml` as `pending` for the operator's ruling. Training from random weights
satisfies the rule by construction, so that is what the config does until the ruling comes; it costs
more epochs and scores worse than a fine-tuned pretrained model would. With an accepted checkpoint,
`init` in the config changes to the pretrained form of `en-base.yml`.

## How it is trained

```sh
python -m training.asr.train --config training/asr/configs/es-base.yml --root data
```

The config holds every setting: 30 epochs, learning rate 1.0e-4 with a 10% warm-up, batches of 120
seconds of audio, time and feature masking 0.1 each, nothing frozen, seed 42. The run writes its
report, with the GPU hours, to `runs/asr-es-base/run.json`.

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

- **Trained from random weights** on about 390 hours, against the thousands of hours a pretrained
  encoder has seen. This is the largest limit, and the one an accepted starting checkpoint would
  remove.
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

## Licence

Parley releases the weights it trains under [CC-BY 4.0](../../../LICENSES/CC-BY-4.0.txt). Nothing
of another party's weights is in this model: it starts from random initialisation and trains only
on the two accepted corpora.

## Version

Unversioned until the first full run; the run report names the config, the library versions and the
seed, which together identify a trained model.
