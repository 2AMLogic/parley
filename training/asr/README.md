# Speech recognition: training, evaluation and transcription

Parley's own speech-to-text, in English and in Spanish, so the site can draft transcripts for people
to correct. Parley's scripts fine-tune two accepted checkpoints on human transcripts. The source
register records each starting checkpoint and training corpus.
[Training data rules](../../CLAUDE.md) · [Source register](../../sources.yml)

Two models share one pipeline:

| Config | Language | Starting weights | Training data |
|---|---|---|---|
| [`configs/en-base.yml`](configs/en-base.yml) | English | `facebook/wav2vec2-base-960h` (Apache-2.0, trained on LibriSpeech) | LibriSpeech train-960, VoxPopuli English |
| [`configs/es-base.yml`](configs/es-base.yml) | Spanish | `facebook/wav2vec2-base` (Apache-2.0, pretrained on LibriSpeech audio) | Multilingual LibriSpeech Spanish, VoxPopuli Spanish |

Both are wav2vec 2.0 base models (95 million parameters) with a CTC head, about 360 MB of weights,
which train on one consumer GPU and transcribe on a CPU. Their cards are in
[`model_cards/`](model_cards/); results go in [`BASELINE_WER.md`](BASELINE_WER.md). Each card's
front matter says that no Parley release was trained on yet (`parley-dataset: none`) and lists its
sources; a card for a model fine-tuned on Parley's recordings names that release by `name` and
`version` instead, and `python -m release check-card` checks the rule
([`docs/releasing.md`](../../docs/releasing.md#model-releases)).

**Status:** the scripts and configs are complete and pass their smoke runs. Neither model has been
trained on the full data yet, so there are no word error rates; that needs the GPU run described
below.

## Setup

Training needs Python 3.11 or later (the pinned `torch` and `transformers` need it). From a clean
checkout:

```sh
python -m pip install .                       # the register and its gate
python -m pip install --group asr             # torch, transformers, soundfile, numpy, pinned
```

On a machine without an NVIDIA GPU, take PyTorch's CPU build instead of the default CUDA one:

```sh
python -m pip install --extra-index-url https://download.pytorch.org/whl/cpu --group asr
```

`--group` needs pip 25.1 or later (`python -m pip install --upgrade pip`). The versions pinned in
`pyproject.toml` are the ones the smoke runs were checked with.

## CPU smoke runs

A few utterances of tones, a few training steps, a score, a checkpoint, a transcription, for both
languages, on the CPU in under a minute with no downloads:

```sh
python -m training.asr.smoke --out runs/smoke
```

It proves the code runs on the machine. It says nothing about accuracy: the audio is synthetic and
the models are tiny. `pytest` runs the same path in `tests/training/asr/test_pipeline.py`.

To exercise the two registered checkpoints on the same synthetic audio, run
`python -m training.asr.smoke --pretrained --steps 1 --out runs/smoke-pretrained`.
The first run downloads the pinned weights.

## Preparing the data

Audio and transcripts are downloaded into `data/` and never enter git. Every corpus script writes
utterance lists, one JSON object per line, to `<root>/<corpus>/<split>.jsonl`; a training config
names those lists. All three corpora are 16 kHz mono.

| Corpus | Script | Archives | Size |
|---|---|---|---|
| LibriSpeech (SLR12) | `python -m training.asr.prepare.librispeech` | one `.tar.gz` per split, checked against the published md5 | 60 GB for all seven splits |
| Multilingual LibriSpeech (SLR94) | `python -m training.asr.prepare.mls --language spanish` | `mls_spanish_opus.tar.gz`, checked against the published md5 | 15 GB download, 15 GB unpacked |
| VoxPopuli | `python -m training.asr.prepare.voxpopuli --lang es` | `original_<year>.tar`, 2009 to 2020 | 5 to 7 GB each, 70 GB in all |

```sh
python -m training.asr.prepare.librispeech --root data --download
python -m training.asr.prepare.mls --root data --language spanish --download
python -m training.asr.prepare.voxpopuli --root data --lang es --download --workers 4
python -m training.asr.prepare.voxpopuli --root data --lang en --download --workers 4 --keep-archives
```

Each script prints what each list holds (utterances, hours, speakers) and warns when speakers
appear in more than one split. Pass `--archives DIR` to use archives that were already downloaded;
those are kept, while an archive the script downloaded itself is deleted after unpacking unless
`--keep-archives` is given. VoxPopuli needs all twelve yearly archives for every language, so keep
them when preparing both languages.

Interrupted commands can be rerun with the same arguments. For LibriSpeech and MLS, preparation
records the archive checksum after extraction completes. When recovering an older extraction,
supply the original archive so the command can restore missing chapters or audio. Complete
manually unpacked splits can still be used without an archive. VoxPopuli checks cached annotation
files and yearly archives. With `--download`, it can replace a truncated file in its download cache.

Things to know:

- **VoxPopuli is distributed as whole parliament recordings.** The script downloads the archives,
  copies out the 2,515 recordings that Spanish needs, cuts each utterance out of its recording as
  Ogg Vorbis (as VoxPopuli's own scripts do), and deletes the recordings again unless `--keep-raw`
  is given. Peak disk use is one archive plus the recordings copied out of it, about 60 GB.
- **VoxPopuli's annotation file carries columns written by Meta AI's own recogniser** (`decoded`,
  `cer`, `wer`). The script reads only the columns a list may draw on; that output never reaches a
  list or a model.
- **A small run on real data:** every script takes `--limit N` to keep only the first N utterances
  of each split. It writes `samples/N/<split>.jsonl` beside the full manifest and shares the audio.
  [`configs/smoke-en.yml`](configs/smoke-en.yml) and
  [`configs/smoke-es.yml`](configs/smoke-es.yml) train on the samples produced by these commands.
  ```sh
  python -m training.asr.prepare.librispeech --root data --splits dev-clean dev-other --download --limit 200
  python -m training.asr.prepare.voxpopuli --root data --lang es --splits train --download --limit 20
  python -m training.asr.prepare.mls --root data --language spanish --splits dev --download --limit 40
  python -m training.asr.train --config training/asr/configs/smoke-en.yml --device cpu --max-steps 3
  python -m training.asr.train --config training/asr/configs/smoke-es.yml --device cpu --max-steps 3
  ```
  If an older limited preparation wrote a full manifest path, rerun preparation for that split
  without `--limit` before training or reporting WER.
  MLS and VoxPopuli have no small download: their archives are whole, so this still fetches 15 GB
  for MLS and one yearly archive per recording for VoxPopuli.
- **Long utterances.** Training drops utterances longer than 30 seconds (`data.max_seconds`), which
  is under 1% of VoxPopuli Spanish. Evaluation keeps every utterance.

## Training on a GPU

```sh
python -m training.asr.train --config training/asr/configs/en-base.yml --root data
python -m training.asr.train --config training/asr/configs/es-base.yml --root data
```

A run goes to `runs/<config name>/` (`--out` to change it):

- `best/` and `checkpoint/`: the checkpoint as `evaluate` and `transcribe` read it (weights,
  `vocab.json`, and the config it was trained from, `config.yml`). `best/` has the lowest
  development-set error rate of the evaluated checkpoints; `checkpoint/` is the latest one.
- `last.pt`: the training state at the latest evaluated checkpoint, including the next epoch
  and batch to process with `--resume`, the starting weights the run was trained from, and the
  vocabulary its output layer writes, in ID order.
- `run.json`: what the run used and what it cost: device, precision, versions, seconds spent
  training and evaluating, and **`gpu_hours`**, the figure to report.
- `train-config.yml`: the config the run was started with.

The log line shows the loss, the learning rate and the speed in multiples of real time, which is
how to estimate a run: training hours equal the training data's hours times the epochs, divided by
the speed. `--max-steps N` stops after at most N optimizer updates in total, which is the way
to time one step before committing to a run. The learning-rate schedule covers the configured
epochs, and `--resume` with a higher cap or without a cap continues at the next unprocessed batch.

`--resume` continues only a run that started from the same weights. If the config's `init` mode,
checkpoint or revision differs from what `last.pt` was trained from, the command stops before it
changes anything in the run directory. That is the case for a run of `es-base.yml` made while the
config still started from random weights: start a fresh run with another `--out`.

`--resume` also keeps each output row on the symbol it was trained for. A model with a new output
layer takes its vocabulary from the training transcripts, so correcting a transcript can add or
remove a character and move the others to different IDs. If the vocabulary differs from the one
in `last.pt`, in its symbols or in their order, the command names the difference and stops before
it changes anything in the run directory. Continue with transcripts that give the saved
vocabulary, or start a fresh run with another `--out`.

`--resume` refuses a `last.pt` written before 2026-12-22 18:32 UTC, which lacks these two records:
start a fresh run with another `--out`.

On a GPU the run uses bf16 where the card supports it and fp32 otherwise (`train.precision`).
`--workers` sets how many processes load audio (default 2). On a CPU, `--cpu-threads` bounds the
threads torch uses.

**Report the GPU hours and cost of each run in the pull request that adds its results**, as the
operator asked on issue #8: the hours are in `run.json`, the cost is the hours times the instance's
price. Start with the smallest instance that fits the run and stop it when the run ends.

## Evaluating

```sh
python -m training.asr.evaluate --checkpoint runs/asr-en-base/best \
    --list "LibriSpeech test-clean=librispeech/test-clean.jsonl" \
    --list "LibriSpeech test-other=librispeech/test-other.jsonl" --root data
python -m training.asr.evaluate --checkpoint runs/asr-es-base/best \
    --list "MLS Spanish test=mls/spanish/test.jsonl" \
    --list "VoxPopuli Spanish test=voxpopuli/es/test.jsonl" --root data
```

Each `--list` is scored and written to `<checkpoint>/wer/`: a JSON file with the error rate, the
counts, the hours, the normalisation, the decoding and the versions, and a JSON Lines file with
every reference and hypothesis. The printed line is the one to quote.

Scoring uses word error rate over the whole set (substitutions, deletions and insertions, divided
by reference words), greedy decoding and no language model. Both the reference and the hypothesis
pass through the same normalisation before they are compared, and `normalise.py` states it in words;
the statement is copied into every results file. `--limit N` scores only the first N utterances and
says so in the file, for a quick check that is never to be quoted as a result.

## Transcribing

```sh
python -m training.asr.transcribe --checkpoint runs/asr-es-base/best audio/track1.ogg audio/track2.ogg
python -m training.asr.transcribe --checkpoint runs/asr-en-base/best --root data --list librispeech/test-clean.jsonl --out out.tsv
```

Three tab-separated columns come out: the utterance id, the audio path, the text. It runs on the
CPU by default when there is no GPU (`--device cpu` to force it).

## Configs and the licence gate

A config is one YAML file. The fields a reader needs:

| Field | Holds |
|---|---|
| `init` | `mode: scratch`, or `mode: pretrained` with the register id of the checkpoint (`source`), its name on the Hugging Face Hub (`checkpoint`) and the exact 40-character commit pinned in the register (`revision`) |
| `sources` | every external input, as ids from `sources.yml`: datasets and starting weights alike |
| `data` | the utterance lists, relative to `--root`, and the length limits |
| `model` | the size of a from-scratch model; a pretrained one takes its size from its checkpoint |
| `train` | epochs, learning rate, warm-up, weight decay, `batch_seconds` (audio per batch), masking, precision, seed |

`python -m sources.check` reads every YAML file under `training/` and fails when a `sources` entry
is not accepted in the register. Loading a config repeats that check, so a config naming a pending
or rejected source cannot be run, and the loader also refuses a starting point that is not listed
under `sources`. Write small numbers as `1.0e-4`, not `1e-4`, which YAML reads as text.

### Spanish starting checkpoint

The Spanish run loads the encoder from `facebook/wav2vec2-base`, pretrained on LibriSpeech audio.
It builds its vocabulary from the normalised Spanish training transcripts and gives the new CTC
output layer one row per symbol. The English checkpoint already has a trained CTC layer and keeps
its original token IDs. [Operator ruling on the Spanish checkpoint](https://github.com/2AMLogic/parley/issues/8#issuecomment-7959476554)

## Tests

```sh
python -m pytest tests/training/asr          # includes both registered checkpoints
python -m pytest tests/training/asr -m "not network"
```

Pull requests run the offline ASR tests. Pushes to `main` also run the real-checkpoint smoke test.
ASR tests that require PyTorch skip when it is unavailable. `tests/sources/` covers the register
and the gate.

## Not here yet

- The results of the full runs, and the Parley test set once it exists (issue #11).
- A language model for decoding, and any beam search: both greedy and LM-free on purpose until a
  rule-passing text source is chosen for the LM.
- Fine-tuning on Parley's own recordings, which needs the collection site.
