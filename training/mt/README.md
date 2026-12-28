# Machine-translation pipeline

`training/mt` trains the small English–Spanish text translation models that bootstrap Parley: on
sources the licence rule accepts, with the scripts that did it, so a run can be repeated. Run
everything from the repository root.

```sh
python -m pip install --group mt .            # the package and its translation dependencies
python -m training.mt --help
```

`--group` needs pip 25.1 or later (`python -m pip install --upgrade pip`). On a machine without an
NVIDIA GPU, take PyTorch's CPU build instead of the default CUDA one:

```sh
python -m pip install --extra-index-url https://download.pytorch.org/whl/cpu --group mt .
```

## What it builds

| Stage | What it does | Writes (under the run directory) |
|---|---|---|
| `prepare` | Fetches each corpus in `sources`, checks it against a pinned SHA-256, normalises, filters, de-duplicates and splits it | `data/train.tsv`, `data/dev.tsv`, `data/test.tsv`, `data/prepare.json` |
| `vocab` | Learns one byte-level BPE vocabulary from the training pairs | `tokenizer.json` |
| `encode` | Tokenizes the three splits, adding any synthetic pairs to the training split | `data/<split>.pt`, `data/encode.json` |
| `train` | Trains in both directions separately, keeping the best checkpoint by dev loss | `best.pt`, `last.pt`, `run.json` |
| `evaluate` | chrF and BLEU on the test set, CPU latency one sentence at a time | `best.metrics.json`, `best.hypotheses.txt` |
| `card` | Writes the model card from the run record, its front matter naming the dataset version | `card.md` |
| `backtranslate` | Turns accepted monolingual text into synthetic pairs with our own model | `pairs.tsv`, `provenance.json`, `manifest.yml` |
| `quantize` | Writes a checkpoint with 8-bit or 4-bit integer weights beside a float32 one | `best.int8.pt`, `best.int4-g128.pt` |
| `export-ternary` | Packs the weights of a run trained with ternary weights as 2-bit values and their scales | `best.ternary.pt` |
| `results` | Writes the results table from the metrics records of the run directories | stdout |

`all` runs the first five and writes the card. Runs live in `training/mt/.work/<config name>` (not
committed) unless `--work-dir` says otherwise.

## Configurations

`configs/baseline-en-es.yml` and `configs/baseline-es-en.yml` are the two baseline runs;
`configs/ternary-en-es.yml` and `configs/ternary-es-en.yml` train the same model with ternary
weights (see "Ternary weights" below); `configs/smoke-en-es.yml` is a small run for checking that
the pipeline works.

Every config names its external inputs under `sources`. The licence gate (`python -m sources.check`,
run in CI) refuses a config that names a source the register has not accepted, and
`python -m training.mt` runs the same gate before any stage starts.

A config is strict: an unknown key, a wrong type or an out-of-range value stops the run with the
reason. `docs/sources.md` says how to get a new source accepted.

Every config also states its `dataset`: `none` when no Parley release went into its training pairs,
or the `name` and `version` of the release they came from, as its manifest has them. The key is
required, so that a model trained on Parley data cannot be released with a card that says it was
not: the model card starts with a front matter that repeats it, `parley-dataset: none` with the
sources under `parley-sources`, or the release's name and version. A card with neither fails
`release.versioning.card_problems`, the rule every model card follows before it is published
([`docs/releasing.md`](../../docs/releasing.md#model-releases)). The author declares the origin of
the pairs. When `prepare.json` accompanies the TSVs, `encode` checks the split digests and carries over
the prepared sources and dataset declaration. The config must agree with the preparation record.
Older preparation records still bind the sources and use the config for the dataset declaration.
For operator-supplied TSVs, use a work directory without `prepare.json`. When all their pairs come from a named
Parley release, the config may say `sources: []`; then skip `prepare` and start at `vocab`. `prepare` and `encode`
take a lock on the work directory, so a second run of either waits.

Each encoded split stores the dataset declaration and source IDs. Standalone training checks both
the training and development splits against the config before fitting the model. For older splits
without these fields, check the config against the original pairs and run `encode` again with the
same tokenizer.

## Running

A quick check on a CPU, on the Europarl corpus only:

```sh
python -m training.mt all --config training/mt/configs/smoke-en-es.yml --device cpu
```

A baseline run. It downloads about 2.3 GB and wants a GPU; `--device cuda` is the default when one
is present, and the run records its GPU hours in `run.json`:

```sh
python -m training.mt all --config training/mt/configs/baseline-en-es.yml
python -m training.mt all --config training/mt/configs/baseline-es-en.yml
python -m training.mt baseline --run-dir training/mt/.work/baseline-en-es \
    --run-dir training/mt/.work/baseline-es-en
```

`baseline` prints the table of runs so far: parameters, steps, chrF, BLEU, CPU latency and GPU
hours. Put a model card and the table in `models/mt/` when a run is published.

To translate text with a checkpoint:

```sh
printf 'Hello, how are you?\n' | python -m training.mt translate --checkpoint training/mt/.work/smoke-en-es/best.pt
```

## Quantization

`quantize` writes a checkpoint whose 2-D weights are integers, beside the float32 checkpoint it
is made from and named after it. `best.int8.pt` holds one signed 8-bit integer per weight with
one symmetric scale per row. `best.int4-g128.pt` packs two signed 4-bit integers into a byte,
with one scale per group of 128 consecutive weights within a row (`--group-size`). Biases and
layer-normalisation vectors stay float32. The method is round-to-nearest and uses no data: per
group, `scale = max|w| / 127` (or `/ 7`) and `q = round(w / scale)`, clamped to the signed range.
The command prints the file's name, its size in bytes and its SHA-256.

```sh
python -m training.mt quantize --checkpoint training/mt/.work/smoke-en-es/best.pt --bits 8
python -m training.mt quantize --checkpoint training/mt/.work/smoke-en-es/best.pt --bits 4
python -m training.mt evaluate --checkpoint training/mt/.work/smoke-en-es/best.int8.pt
python -m training.mt evaluate --checkpoint training/mt/.work/smoke-en-es/best.int4-g128.pt
python -m training.mt results --run-dir training/mt/.work/smoke-en-es
```

Evaluate the float32 checkpoint first. A quantized checkpoint's record carries its chrF and BLEU
gap to that record, and `evaluate` refuses to score it while the record is missing or was made on
another test set, for another checkpoint, or with other decoding or metric settings; the message
says what to run.

`results` prints one row per evaluated checkpoint in the run directories it is given: precision,
size in bytes, chrF, BLEU, Δ chrF and Δ BLEU against the checkpoint it was quantized from, and
the CPU median latency, all read from the `*.metrics.json` records.

A quantized checkpoint is `parley-mt` version 2. It keeps the configuration, sources, vocabulary
digest and run record of its source, and its `model` section maps each name either to a float32
tensor or to a packed entry with `shape`, `bits`, `group_size`, `values` and `scales`. `values`
is an int8 tensor at 8 bits and, below that, a uint8 tensor holding `8 / bits` two's-complement
integers per byte, the first in the low bits. `scales` is float32 of shape `[rows, groups]`: one
row per weight row, one column per group. The `quantization` section records the method, the
bits, the group size (`null` means one scale per row), the file name and SHA-256 of the
checkpoint it was made from, and the tensors that were quantized. The embedding and output
matrix, one tensor in the model, is stored once. Every file loads with
`torch.load(path, weights_only=True)`.

`load_checkpoint` rebuilds float32 weights from either kind, so `evaluate`, `translate` and
`backtranslate` take a quantized checkpoint as they take a float32 one. Inference then runs in
float32 on the dequantized weights, so CPU latency is not expected to fall with precision; what
shrinks is the file.

## Ternary weights

A config with `model.ternary: true` trains ternary weights, in the style of published 1.58-bit
training. Every attention and feed-forward matrix keeps a full-precision latent weight `w`, which
the optimiser updates, and computes with `s * clip(round(w / s), -1, 1)`: each weight is -1, 0 or
+1 times a scale `s`, the mean absolute value of the latent weights that share it.
`model.ternary_group_size: null` gives one scale per matrix; a number `g` gives one per group of
`g` consecutive weights in a row, and must divide `d_model` and `d_ff`. The rounding passes
gradients unchanged (a straight-through estimator). The token embedding, which is also the output
layer, the position embedding, the layer norms and the biases stay float32, so the embedding,
not the ternary matrices, is most of the packed file. Activations are not quantized.

The two ternary configs are the baseline configs with `ternary: true` and one scale per matrix
added, trained from scratch. A test keeps their sources, data, vocabulary, test set and
architecture equal to the baseline's, so the gap between the two compares like with like.

There are two routes to the weights:

- **From scratch**, as the committed configs do:
  `python -m training.mt all --config training/mt/configs/ternary-en-es.yml`.
- **Quantization-aware training from the baseline.** A config with
  `train.init_from: baseline-en-es` starts from that run's `best.pt`. The ternary layer has the
  parameter names of an ordinary linear layer, so the float32 weights load unchanged as the latent
  weights. As for a fine-tune, copy the baseline's `data/` and `tokenizer.json` into the new run
  directory and run `train`.

`run.json` records, under `ternary`, the route (`from scratch` or `quantization-aware training`,
with the run and checkpoint it started from), the scales, and the names of the ternary tensors
and of the tensors kept in full precision. The model card repeats the route and the scales.

`export-ternary` packs a ternary run's checkpoint beside it, as `best.ternary.pt` (or
`best.ternary-g<g>.pt`), in the quantized checkpoint format above: each ternary matrix as 2-bit
two's-complement integers, four to a byte, with float32 scales per row and group (a matrix with
one scale repeats it on every row), and every other tensor as float32. Its `quantization` section
has the method `trained-ternary`, the scales, the tensors packed and the tensors kept, and
`bytes`: the size of the packed part and of the float32 part. The command prints both with the
file's size and SHA-256. The export's `model_args` build ordinary linear layers, because its
weights already are ternary values times their scales; loaded, it gives the logits of the trained
model. `quantize` refuses a ternary run's checkpoint.

```sh
python -m training.mt export-ternary --checkpoint training/mt/.work/ternary-en-es/best.pt
python -m training.mt evaluate --checkpoint training/mt/.work/ternary-en-es/best.ternary.pt
python -m training.mt results --run-dir training/mt/.work/baseline-en-es \
    --run-dir training/mt/.work/ternary-en-es
```

Report the scores of the export, not of `best.pt`. `evaluate` scores the export like any quantized
checkpoint and takes its gap to the record of `best.pt`, which `all` writes; that gap should be
zero, as it is in the tests on a CPU. `best.pt` ternarizes its latent weights again at every
decoding step, so its CPU latency overstates the model's. The gap to the float32 baseline is the
difference between the export's row and the baseline's row of `results`. `run.json` records GPU
hours but not cost.

## Data

| Source | What is used | Licence |
|---|---|---|
| UN Parallel Corpus v1.0 | Plain-text English–Spanish bitext (about 11 million pairs) and its 4,000-sentence test set | The United Nations' disclaimer: no restrictions, but the United Nations must be acknowledged as the source. |
| Europarl v7 | The Spanish–English bitext (about 2 million pairs) | The source declares no licence; it asks for a citation. |

Both were accepted by the operator (see `sources.yml`). Every model card repeats the acknowledgement.
The corpora are formal text, which is not how people talk; the plan is to fine-tune on Parley's
conversation pairs as they arrive.

Cleaning drops empty, very short, very long and badly matched pairs, and exact repeats. The split is
by document (United Nations) or by block of 200 lines (Europarl), decided by a stable hash, so the
same inputs always give the same splits and a document never appears in two of them.

The default test set is the UN test set (`eval.test_set: un-test`). `heldout` uses the held-out split
of the corpora instead, and `{'manifest': path.yml}` names another test set; that manifest must
pass the licence gate too and lists a file for each language.

## Back-translation

```sh
python -m training.mt backtranslate --checkpoint training/mt/.work/baseline-es-en/best.pt \
    --manifest mono.yml --out training/mt/.work/backtranslated-es
```

`mono.yml` names the text's `source` (an accepted id), its `language` and its `files`, one sentence
per line. The checkpoint has to translate out of the text's language: Spanish text takes the
`es-en` model, which reads it and writes English, so the pairs train `en-es`. A model that
translates into the text's language is refused, since it would read that text as the other
language. Only a checkpoint this pipeline trained is accepted: an outside model's output may never
enter the data (CLAUDE.md rule 3), and the pipeline enforces it rather than trusting the author.
`pairs.tsv` holds each synthetic sentence, a tab, then the original. The output records the source,
the input digests, the checkpoint digest and the decoding settings in `provenance.json`, whose
`synthetic_side` is the language the model wrote, and its `manifest.yml` names the source and the
`direction` the pairs train, so the gate reads it too.

A sentence longer than the model's token limit (`vocab.max_tokens` of its run) is left out of
`pairs.tsv`, since the model would translate only its start. `provenance.json` records the limit
as `max_tokens` and the number left out as `dropped_truncated`.

### Training on the synthetic pairs

Name the output directory under `data.synthetic` in a config whose `direction` is the one the
pairs train, then run the pipeline as usual. The path is relative to the directory you run from:

```yaml
direction: en-es
sources:          # the fetched corpora; the monolingual source is not listed here
  - europarl
data:
  synthetic: training/mt/.work/backtranslated-es
```

```sh
python -m training.mt all --config my-config.yml
```

`encode` adds the pairs to `data/train.pt` and to no other split. They are filtered and
de-duplicated by the same `data` limits as the corpora, and a pair longer than `vocab.max_tokens`
is dropped; `data.max_train_pairs` does not sample them. The vocabulary is still learned from
`data/train.tsv` alone, and `data/*.tsv` are the same as without them, so a run with synthetic
pairs compares like with like and can also continue one with `train.init_from`: run `encode` and
`train` on the copied `data/` and `tokenizer.json`.

`prepare`, `encode` and `train` each refuse the pairs when their source, or any source the
generating model was trained on, is not accepted in `sources.yml`; when the `direction` in their
`manifest.yml` is not the config's; when `pairs.tsv` differs from the digest in
`provenance.json`; or when that record has no token limit. `train` also refuses a `data/train.pt`
whose synthetic pairs are not the config's.

`run.json` records, under `synthetic`, how many pairs training used and dropped, their source and
the generating checkpoint's digest, and the model card states them. The source joins the
checkpoint's `sources` and the card's data and attribution lines.

No monolingual English or Spanish source is accepted yet, so there is nothing to back-translate
until the operator rules on one.

## Fine-tuning on Parley pairs

A fine-tune is a new run whose config sets `train.init_from` to the name of an earlier run and
whose `data/` holds the Parley pairs as `train.tsv`, `dev.tsv` and `test.tsv` (a source sentence, a
tab, a target sentence). Use the vocabulary from the earlier run. If its checkpoint names a Parley
release, the fine-tune must declare the same release in `dataset`. The model card records the
initial checkpoint and the dataset name and version. Before using the checkpoint, training checks
its inherited sources against the current source register. The derived checkpoint and card credit the
sources of the initial weights alongside the fine-tuning sources, including across successive runs.
A checkpoint fine-tuned before runs recorded this lists only its own sources. Reusing it reads each parent's
`best.pt` from the run directory beside it, and is refused when that file is missing or is not the one recorded.

## Tests

```sh
python -m pytest tests/training
```

They run the whole pipeline on a small synthetic corpus and check the rules above: the licence
gate, checksum-pinned downloads, the split, that cached decoding equals uncached decoding, that
two runs of the same inputs give the same weights, and that back-translation hands the text to a
model that translates out of its language and refuses a rejected source, a foreign checkpoint or a
model that translates the other way.
